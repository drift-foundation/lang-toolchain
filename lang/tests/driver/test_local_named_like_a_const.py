# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A name that is bound in the function is that binding, also when a module constant has the same name (spec §3.9).

The type checker resolved the name to the local, but lowering looked it up among the constants first.  With `const n: Int = 3`
and `fn f(n: Int) -> Int { return n; }`, `f(7)` was 3; with another type for the local, the compiler crashed.  Every way
to bind a name is here, with the type of the constant and with another type, compiled and run.

Other lookups that went by the name alone: the element type of an indexed local that shadows another array, a call through a
parameter named like a struct or a variant arm, and `other.N` beside a local or a capture `N`.  A callback could not capture a
block constant at all, and another lambda that captured one read the module constant of that name.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

if TYPE_CHECKING:
	from lang.tests.driver.conftest import StdlibPackage

ROOT = Path(__file__).resolve().parents[3]

_OTHER = "module other;\nexport { N, twice };\npub const N: Int = 5;\npub fn twice(x: Int) nothrow -> Int { return x * 2; }\n"

_PRE = """module main;
import std.core as core;
import other as o;
use trait main.Scale;
const n: Int = 3;
const N: Int = 3;
const W: Uint = 3u;
const B: Bool = false;
const F: Float = 3.0;
const S: String = "zzz";
const T: Array<Int> = [3, 3];
const d: Int = 3;
const e: Int = 3;
struct D { pub n: Int, pub s: String }
struct Named { pub a: Int }
error Boom { k: Int }
fn mk(k: Int) nothrow -> D { return D(n = k, s = "aa" + "bb"); }
fn eat(v: D) nothrow -> Int { return v.n; }
fn some(k: Int) nothrow -> Optional<Int> { return Optional::Some(k); }
fn six(x: Int) nothrow -> Int { return x + 6; }
fn six_more(x: Int) nothrow -> Int { return x + 6; }
fn some_six(x: Int) nothrow -> Optional<Int> { return Optional::Some(x + 6); }
fn thr(k: Int) throws -> Int { if k > 0 { throw Boom(k = k); } return k; }
fn bump(x: &mut Int) nothrow -> Void { *x = *x + 1; }
fn same<A>(n: A) nothrow -> A require A is core.Copy { return n; }
fn par(n: Int) nothrow -> Int { return n; }
fn par_borrowed(n: Int) nothrow -> Int { val r = &n; return *r; }
fn par_written(var n: Int) nothrow -> Int { bump(n); n = n + 1; n += 1; return n; }
fn par_uint(W: Uint) nothrow -> Int { return cast<Int>(W); }
fn par_bool(B: Bool) nothrow -> Int { if B { return 1; } return 2; }
fn par_float(F: Float) nothrow -> Int { return F > 5.0 ? 7 : 3; }
fn par_string(S: String) nothrow -> Int { val t = S + "c"; return S.byte_length() * 10 + t.byte_length(); }
fn par_array(T: Array<Int>) nothrow -> Int { return T[1] * 10 + T.len; }
trait Scale { fn scale(self: &Self, n: Int) nothrow -> Int; }
interface Show { fn show(self: &Self, n: Int) nothrow -> Int }
implement Scale for D { pub fn scale(self: &D, n: Int) nothrow -> Int { return self.n * n; } }
implement Show for D { pub fn show(self: &D, n: Int) nothrow -> Int { return self.n * 10 + n; } }
implement D { pub fn plus(self: &D, n: Int) nothrow -> Int { return self.n + n; } }
"""

# Functions that crashed the compiler on their own; only the second program has them.
_PRE_CRASHED = """fn par_struct(d: D) nothrow -> Int { return d.s.byte_length() * 10 + d.n; }
fn par_ref(d: &D) nothrow -> Int { return d.s.byte_length() * 10 + d.n; }
fn par_mut(d: &mut D) nothrow -> Int { d.n = d.n + 1; return d.n; }
fn par_moved(d: D) nothrow -> Int { return eat(move d); }
fn par_fn(n: Fn(Int) nothrow -> Int) nothrow -> Int { val g = n; return n(1) * 10 + g(0); }
fn par_like_struct(Named: Fn(Int) nothrow -> Int) nothrow -> Int { return Named(1); }
fn par_like_arm(Some: Fn(Int) nothrow -> Optional<Int>) nothrow -> Optional<Int> { return Some(1); }
"""

# case -> (body of the case function, exit code).  Here the binding has the type of the constant, and most cases had a silent wrong value.
_WRONG_VALUE: dict[str, tuple[str, int]] = {
	"parameter": ("return par(7) * 10 + par_borrowed(8);", 78),
	"parameter_written": ("return par_written(7);", 10),
	"parameter_uint": ("return par_uint(7u);", 7),
	"parameter_bool": ("return par_bool(true);", 1),
	"parameter_float": ("return par_float(7.0);", 7),
	"parameter_string": ('return par_string("ab");', 23),
	"parameter_array": ("return par_array([4, 7, 9]);", 73),
	"parameter_of_a_method": ("val v = mk(7); return v.plus(1) * 10 + v.scale(2);", 94),
	"parameter_of_an_interface_method": ("val v: Show = mk(7); return v.show(8);", 78),
	"parameter_of_a_generic_function": ("return same(7);", 7),
	"local": ("val n = 7; return n;", 7),
	"local_written": ("var n = 7; n = n + 1; n += 1; bump(n); return n;", 10),
	"local_borrowed": ("val n = 7; val r = &n; return *r;", 7),
	"local_in_an_fstring": ('val n = 1234; val t = f"{n}"; return t.byte_length();', 4),
	"local_in_a_condition": ("val B = true; return B ? 1 : 2;", 1),
	"local_as_an_index_and_a_loop_bound": ("val xs = [1, 2, 7]; val n = 2; var t = xs[n]; var i = 0; while i < n { t = t + 1; i = i + 1; } return t;", 9),
	"local_as_a_scrutinee": ("val n = 7; return match n { 3 => { 1 }, 7 => { 2 }, default => { 9 } };", 2),
	"match_binder": ("return match some(7) { Some(n) => { n }, None => { 0 } };", 7),
	"lambda_parameter": ("val f = core.callback1(|n: Int| nothrow => { return n; }); return f.call(7) * 10 + (|n: Int| nothrow => n)(8);", 78),
	"function_pointer_parameter": ("val f: Fn(Int) nothrow -> Int = |n: Int| nothrow => { return n; }; return f(7);", 7),
	"captured": ("val n = 7; val t = (| | nothrow => n)(); val f = core.callback0(| | nothrow => n); return t * 10 + f.call();", 77),
	"captured_with_a_list": ("val n = 7; val f = core.callback0(| | captures(copy n) nothrow => n); return f.call() * 10 + (| | captures(&n) nothrow => n)();", 77),
	"captured_and_written": ("var n = 7; (| | nothrow => { n = n + 1; })(); return n;", 8),
	"captured_by_a_nested_lambda": ("val n = 7; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => n); return g.call(); }); return f.call();", 7),
	"local_of_a_lambda": ("val f = core.callback0(| | nothrow => { val n = 7; return n; }); return f.call();", 7),
	"block_constant": ("const N: Int = 7; val r = &N; return N * 10 + *r;", 77),
	"block_constant_captured_by_an_immediate_lambda": ("const N: Int = 7; return (| | nothrow => N)() * 10 + (| | captures(copy N) nothrow => N)();", 77),
	# `captures(&K)` binds a reference: some uses want it, others the value.  No other constant is called `K`; these always worked.
	"block_constant_captured_by_reference_and_dereferenced": ("const K: Int = 7; return (| | captures(&K) nothrow => *K)() * 10 + (| | captures(&K) nothrow => K)();", 77),
	"block_constant_captured_by_reference_and_bound": ("const K: Int = 7; return (| | captures(&K) nothrow => { val r: &Int = K; val t = &K; return *r * 10 + *t; })();", 77),
	"block_constant_captured_by_reference_twice": ("const K: Int = 7; return (| | captures(&K) nothrow => (| | captures(&K) nothrow => *K + K)())();", 14),
	"block_constant_string_captured_by_reference": ('const K: String = "abcd"; return (| | captures(&K) nothrow => { val r: &String = K; val t = *K; return r.byte_length() * 10 + t.byte_length() + K.byte_length(); })();', 48),
	"block_constant_after_a_local": ("val N = 6; if N == 6 { const N: Int = 7; return N; } return N;", 7),
	"local_after_a_block_constant": ("const N: Int = 6; if N == 6 { val N = 7; return N; } return N;", 7),
	# The constant is meant before the local exists and after its scope.
	"constant_around_the_scope_of_a_local": ("var t = N; if t == 3 { val N = 7; t = t * 10 + N; } return t + N;", 40),
	"constant_after_a_lambda_parameter": ("val f = core.callback1(|N: Int| nothrow => { return N; }); return f.call(7) * 10 + N;", 73),
	"constant_in_a_lambda": ("val f = core.callback0(| | nothrow => { return N * 10 + S.byte_length(); }); return f.call();", 33),
	"constant_borrowed": ("val r = &S; return r.byte_length() * 10 + T[1];", 33),
	# `o.N` names its module: not the local, the parameter or the capture `N`.
	"constant_of_another_module": ("val N = 7; return N * 10 + o.N;", 75),
	"constant_of_another_module_in_a_capturing_lambda": ("val N = 7; val f = core.callback0(| | captures(copy N) nothrow => { return N * 10 + o.N; }); return f.call();", 75),
	"constant_of_another_module_in_a_capturing_immediate_lambda": ("val N = 7; return (| | captures(copy N) nothrow => { val r = &o.N; return N * 10 + *r; })();", 75),
}

# The compiler stopped with a traceback, an internal error or an error of clang, mostly because the binding has another type
# than the constant.
_CRASHED: dict[str, tuple[str, int]] = {
	"parameter": ("val v = mk(7); return par_struct(mk(7)) + par_ref(v);", 94),
	"parameter_written": ("var v = mk(7); return par_mut(v) * 10 + v.n;", 88),
	"parameter_moved": ("return par_moved(mk(7));", 7),
	"parameter_of_a_generic_function": ('val t = same("abcd"); return t.byte_length();', 4),
	"local": ("val d = mk(7); return d.s.byte_length() * 10 + d.n;", 47),
	"local_written": ('var d = mk(6); d.n = 7; d.s = "a" + "b"; return d.s.byte_length() * 10 + d.n;', 27),
	"local_string": ('val n = "ab" + "cde"; val m = n; return n.byte_length() * 10 + m.byte_length();', 55),
	"local_array": ("var n = [4, 7]; n.push(9); n[0] = 1; return n[1] * 10 + n.len + n[0];", 74),
	"match_binder": ("return match Optional::Some(mk(7)) { Some(d) => { d.s.byte_length() * 10 + d.n }, None => { 0 } };", 47),
	"for_binder": ('var t = 0; for n in ["a", "bcd"] { t = t * 10 + n.byte_length(); } return t;', 13),
	"catch_binder": ("var t = 0; try { t = thr(7); } catch main:Boom(e) { t = e.k; } catch { t = 1; } return t;", 7),
	"lambda_parameter": ("val v = mk(7); val f = core.callback1(|d: &D| nothrow => { return d.n; }); return f.call(v);", 7),
	"captured": ("val d = mk(7); val f = core.callback0(| | captures(move d) nothrow => { return d.s.byte_length() * 10 + d.n; }); return f.call();", 47),
	"captured_by_an_immediate_lambda": ("val d = mk(7); return (| | nothrow => d.s.byte_length() * 10 + d.n)();", 47),
	"constant_of_another_module_beside_an_owned_local": ("val N = mk(7); val f = core.callback0(| | nothrow => o.N + 1); val k = o.N * 10 + f.call(); return k + eat(move N);", 63),
	"called": ("return par_fn(six);", 76),
	"called_with_the_name_of_a_struct": ("return par_like_struct(six_more);", 7),
	"called_with_the_name_of_a_variant_arm": ("return match par_like_arm(some_six) { Some(v) => { v }, None => { 0 } };", 7),
	"block_constant_captured_by_a_callback": ("const N: Int = 7; val f = core.callback0(| | nothrow => N); val g = core.callback0(| | captures(copy N) nothrow => N); return f.call() * 10 + g.call();", 77),
	"block_constant_captured_by_a_nested_lambda": ("const N: Int = 7; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => N); return g.call(); }); return f.call() * 10 + N;", 77),
	"function_of_another_module": ("val twice = 7; return o.twice(twice) * 10 + o.N;", 145),
	"array_that_shadows_an_array": ("val xs = [1, 2]; var t = xs[1]; if t == 2 { val xs = [\"ab\", \"cde\"]; val y = xs[1]; t = t * 10 + y.byte_length(); } return t;", 23),
	"match_binder_of_a_borrow": ("val v = some(7); return match &v { Some(n) => { *n }, None => { 0 } };", 7),
	"for_binder_of_integers": ("var t = 0; for n in [1, 2, 4] { t = t * 10 + *n; } return t;", 124),
	"block_constant": ('const N: String = "abcd"; return N.byte_length();', 4),
	"block_constant_captured": ('const N: String = "abcd"; val f = core.callback0(| | nothrow => N.byte_length()); val k = f.call() + f.call(); return k * 10 + (| | nothrow => N.byte_length())();', 84),
	# No use consumes a constant, not even a nested capture by value: the callback around it is called twice.
	"block_constant_captured_by_a_nested_callback_called_twice": ("const N: Int = 7; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => N); return g.call(); }); return f.call() * 10 + f.call();", 77),
	"block_constant_array_captured_by_a_nested_callback_called_twice": ("const A: Array<Int> = [4, 7]; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => A[1] * 10 + A.len); return g.call(); }); return f.call() + f.call();", 144),
	"block_constant_string_captured_by_a_nested_callback_called_twice": ('const S: String = "abcd"; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => S.byte_length()); return g.call(); }); return f.call() * 10 + f.call();', 44),
	"block_constant_captured_through_three_callbacks": ("const N: Int = 7; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => { val h = core.callback0(| | nothrow => N); return h.call() + h.call(); }); return g.call() + g.call(); }); return f.call() + f.call();", 56),
	"block_constant_captured_through_an_immediate_lambda": ("const N: Int = 7; val f = core.callback0(| | nothrow => (| | nothrow => { val h = core.callback0(| | nothrow => N); return h.call(); })()); return f.call() * 10 + f.call();", 77),
	"block_constant_captured_with_nested_lists": ("const N: Int = 7; val f = core.callback0(| | captures(move N) nothrow => { val g = core.callback0(| | captures(move N) nothrow => N); return g.call(); }); return f.call() * 10 + f.call();", 77),
	"block_constant_used_after_a_nested_capture": ("const N: Int = 7; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => N); return g.call() + N; }); return f.call() + f.call();", 28),
	"block_constant_moved_in_a_callback": ("const A: Array<Int> = [4, 7]; val f = core.callback0(| | nothrow => { val a = move A; val b = move A; return a[1] * 10 + b.len; }); return f.call() + f.call();", 144),
	"block_constant_moved": ("const A: Array<Int> = [4, 7]; var a = move A; a.push(9); val b = move A; return a.len * 10 + b.len;", 32),
	"block_constant_array_captured": ("const N: Array<Int> = [4, 7]; val f = core.callback0(| | nothrow => N[1]); return f.call() * 10 + f.call();", 77),
}

_PROGRAMS = {"wrong_value": _WRONG_VALUE, "crashed": _CRASHED}
_PREAMBLES = {"wrong_value": _PRE, "crashed": _PRE + _PRE_CRASHED}
_CASES = [(program, case) for program, cases in _PROGRAMS.items() for case in cases]


def _source(program: str) -> str:
	"""One program with every case of the table; case number i (from 1) runs when the program gets i - 1 arguments."""
	cases = _PROGRAMS[program]
	functions = "".join(f"fn case_{name}() nothrow -> Int {{ {body} }}\n" for name, (body, _exit_code) in cases.items())
	picks = "".join(f"\tif argv.len == {i} {{ return case_{name}(); }}\n" for i, name in enumerate(cases, start=1))
	return f"{_PREAMBLES[program]}{functions}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 199;\n}}\n"


def _driftc(root: Path, files: dict[str, str], *args: str) -> None:
	for name, text in files.items():
		(root / name).parent.mkdir(parents=True, exist_ok=True)
		(root / name).write_text(text, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(root), *(str(root / name) for name in files), *args],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[-3000:]}"


@pytest.fixture(scope="session")
def binaries(tmp_path_factory: pytest.TempPathFactory):
	"""Compile each program once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "local_named_like_a_const"

	def get(program: str) -> Path:
		root = work / program
		root.mkdir(parents=True, exist_ok=True)
		with open(root / "lock", "w", encoding="utf-8") as lock:
			fcntl.flock(lock, fcntl.LOCK_EX)
			if (root / "failed").exists():
				pytest.fail(f"the program '{program}' did not compile; the first case that ran has the output")
			if not (root / "compiled").exists():
				(root / "failed").write_text("", encoding="utf-8")
				_driftc(root / "src", {"other.drift": _OTHER, "main.drift": _source(program)}, "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "-o", str(root / "bin"))
				(root / "failed").unlink()
				(root / "compiled").write_text("", encoding="utf-8")
		return root / "bin"

	return get


@pytest.mark.parametrize(("program", "case"), _CASES, ids=[f"{program}-{case}" for program, case in _CASES])
def test_the_binding_is_used(binaries, program: str, case: str) -> None:
	cases = _PROGRAMS[program]
	run = subprocess.run([str(binaries(program)), *["x"] * list(cases).index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == cases[case][1], (run.returncode, run.stderr[-1000:])


def test_a_move_of_another_modules_constant_does_not_move_the_local(tmp_path: Path) -> None:
	source = "module main;\nimport other as o;\npub fn main() nothrow -> Int { val N = 7; val k = move o.N; return k * 10 + N; }\n"
	(tmp_path / "other.drift").write_text(_OTHER, encoding="utf-8")
	(tmp_path / "main.drift").write_text(source, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(tmp_path), str(tmp_path / "other.drift"), str(tmp_path / "main.drift"), "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "--emit-ir", str(tmp_path / "main.ll"), "--json"],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode != 0
	assert [d["message"] for d in json.loads(cp.stdout)["diagnostics"]] == ["move operand must be an addressable place in v1 (local/param)"]


_LIB = """module lib;
import std.core as core;
export { N, d, own, first, pick, boxed };
pub const N: Int = 3;
pub const d: Int = 3;
pub fn own(N: Int) nothrow -> Int { return N; }
pub fn first<A>(N: &A, d: &Array<A>) nothrow -> A require A is core.Copy { if d.len == 9 { return *N; } return d[0]; }
pub fn pick<A>(N: A, k: Int) nothrow -> A require A is core.Copy { if k == lib_n() { return N; } val d = N; return d; }
pub fn boxed<A>(a: A, N: Int) nothrow -> Int require A is core.Copy { val f = core.callback0(| | captures(copy N) nothrow => { return N; }); return f.call(); }
fn lib_n() nothrow -> Int { return N; }
"""

# The program has constants with the names of the parameters as well, and shadows the constants of the package.
_APP = """module main;
import lib as lib;
const N: Int = 4;
const k: Int = 4;
fn shadow(N: Int, k: String) nothrow -> Int { return N * 10 + k.byte_length() + lib.N; }
pub fn main() nothrow -> Int {
	val s = lib.pick("abc", 3);
	val t = lib.first(s, ["ab"]);
	if lib.own(7) != 7 { return 1; }
	if s.byte_length() * 10 + t.byte_length() != 32 { return 2; }
	if lib.pick(7, 3) * 10 + lib.pick(8, 1) != 78 { return 3; }
	if lib.boxed(true, 7) != 7 { return 4; }
	if shadow(7, "ab") != 75 { return 5; }
	if N * 10 + lib.N != 43 { return 6; }
	return 42;
}
"""


def test_functions_and_templates_of_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkg = tmp_path / "pkgs" / "lib.dmp"
	pkg.parent.mkdir()
	_driftc(tmp_path / "lib", {"lib.drift": _LIB}, *std, "--emit-package", str(pkg), "--package-id", "lib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	_driftc(tmp_path / "app", {"main.drift": _APP}, *std, "--package-root", str(pkg.parent), "--dep", "lib@0.1.0", "--allow-unsigned-from", str(pkg.parent), "--entry", "main::main", "-o", str(tmp_path / "bin"))
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1000:])
