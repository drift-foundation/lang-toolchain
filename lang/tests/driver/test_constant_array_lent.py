# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A constant array can be lent like any other array (spec §3.9: each use is a header that points at a read-only global).

`see(T)` with `const T: Array<Int>` and `xs: &Array<Int>` put that header into a temporary that the end of the scope
released, so the program freed read-only memory: `free(): invalid pointer`.  Every way to take a reference to a constant
array is here, compiled and run.  A reference to one element (`&T[1]`) of a module constant crashed the compiler, and for a
block constant it was the address of the header.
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

_OTHER = "module other;\nexport { X };\npub const X: Array<Int> = [4, 7];\n"

_PRE = """module main;
import std.core as core;
import other as o;
use trait main.Tot;
const T: Array<Int> = [4, 7];
const U: Array<Int> = [1, 2, 3];
const MU: Array<Uint> = [1u, 7u];
const M64: Array<Uint64> = [1u64, 7u64];
struct W { pub xs: &Array<Int> }
error Bm { k: Int }
trait Tot { fn tot(self: &Self) nothrow -> Int; }
implement Tot for Array<Int> { pub fn tot(self: &Array<Int>) nothrow -> Int { return self[0] + self.len + 1; } }
fn see(xs: &Array<Int>) nothrow -> Int { return xs[1]; }
fn eat(xs: Array<Int>) nothrow -> Int { return xs[1]; }
fn see_bool(xs: &Array<Bool>) nothrow -> Int { return xs[0] and not xs[1] ? 7 : 0; }
fn see_float(xs: &Array<Float>) nothrow -> Int { return xs[1] > 6.5 ? 7 : 0; }
fn see_byte(xs: &Array<Byte>) nothrow -> Int { return cast<Int>(xs[1]); }
fn see_uint(xs: &Array<Uint>) nothrow -> Int { return cast<Int>(xs[1]); }
fn see_uint64(xs: &Array<Uint64>) nothrow -> Int { return cast<Int>(xs[1]); }
fn see_string(s: &String) nothrow -> Int { return s.byte_length(); }
fn see_int(x: &Int) nothrow -> Int { return *x; }
fn both(a: &Array<Int>, b: &Array<Int>) nothrow -> Int { return a[0] + b[2]; }
fn same(a: &Array<Int>) nothrow -> &Array<Int> { return a; }
fn generic<A>(x: &Array<A>) nothrow -> Int { const Q: Array<Int> = [1, 2]; return see(Q) * 10 + x.len + see(T); }
fn through(f: &core.Callback1<&Array<Int>, Int>) nothrow -> Int { return f.call(T); }
fn thr(k: Int) throws -> Int { if k > 0 { throw Bm(k = k); } return k; }
"""

_N = "const N: Array<Int> = [4, 7]; "

# case -> (body of the case function, exit code)
_CASES: dict[str, tuple[str, int]] = {
	"module_constant": ("return see(T);", 7),
	"module_constant_twice": ("return see(T) + see(T);", 14),
	"module_constant_in_a_loop": ("var i = 0; var t = 0; while i < 3 { t = t + see(T); i = i + 1; } return t;", 21),
	"two_constants": ("return both(T, U);", 7),
	"constant_of_another_module": ("return see(o.X);", 7),
	"block_constant": (_N + "return see(N);", 7),
	"block_constant_lent_and_moved": (_N + "return eat(move N) + see(N) + eat(move N);", 21),
	"bound_reference": ("val r: &Array<Int> = &T; return r[1];", 7),
	"bound_reference_replaced": ("var r: &Array<Int> = &T; r = &U; return r[2];", 3),
	"reference_in_a_struct": ("val w = W(xs = &T); return w.xs[1];", 7),
	"reference_in_a_variant": ("return match Optional::Some(&T) { Some(x) => { x[1] }, None => { 0 } };", 7),
	"reference_passed_through": ("val r = same(T); return r[1];", 7),
	"for_over_a_reference": ("var t = 0; for x in &T { t = t + *x; } return t;", 11),
	"generic_function": ("return generic(MU);", 29),
	"method_receiver": (_N + "return T.tot() * 10 + N.tot();", 77),
	"callback_argument": ("val f = core.callback1(|a: &Array<Int>| nothrow => a[1]); return through(f);", 7),
	"in_one_arm_of_an_expression": ("return T.len == 2 ? see(T) : see(U);", 7),
	"behind_a_condition": ("if T.len == 2 and see(T) == 7 { return 7; } return 0;", 7),
	"early_return": ("if see(T) == 7 { return see(T); } return see(U);", 7),
	"left_by_a_throw": ("var t = 0; try { t = see(T) + thr(1); } catch { t = 9; } return t;", 9),
	"read_by_an_immediate_lambda": (_N + "return (| | nothrow => N.len)() * 10 + (| | nothrow => N[1])();", 27),
	"lent_by_an_immediate_lambda": (_N + "return (| | nothrow => see(N))() + (| | nothrow => see(T))();", 14),
	"captured_by_reference": (_N + "return (| | captures(&N) nothrow => N[1])();", 7),
	"captured_by_a_nested_immediate_lambda": (_N + "return (| | nothrow => (| | nothrow => see(N) + N.len)())();", 9),
	"lent_by_a_callback_called_twice": (_N + "val f = core.callback0(| | nothrow => see(N) + see(T)); return f.call() + f.call();", 28),
	"lent_by_a_nested_callback_called_twice": (_N + "val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => see(N)); return g.call() + see(N); }); return f.call() + f.call();", 28),
	"bool_array": ("const B: Array<Bool> = [true, false]; return see_bool(B);", 7),
	"float_array": ("const B: Array<Float> = [1.0, 7.0]; return see_float(B);", 7),
	"byte_array": ("const B: Array<Byte> = [1, 7]; return see_byte(B);", 7),
	"uint_arrays": ("return see_uint(MU) * 10 + see_uint64(M64);", 77),
	"element_of_a_module_constant": ("val r = &T[1]; return *r * 10 + see_int(T[0]) + see_int(o.X[1]);", 81),
	"element_of_a_block_constant": (_N + "val r = &N[1]; return *r * 10 + see_int(N[0]);", 74),
	# These worked before.
	"read_in_place": (_N + "return T[1] * 10 + T.len + N[0];", 76),
	"string_constant": ('const S: String = "abcdefg"; return see_string(S);', 7),
}


def _source() -> str:
	"""One program with every case; case number i (from 1) runs when the program gets i - 1 arguments."""
	functions = "".join(f"fn case_{name}() nothrow -> Int {{ {body} }}\n" for name, (body, _exit_code) in _CASES.items())
	picks = "".join(f"\tif argv.len == {i} {{ return case_{name}(); }}\n" for i, name in enumerate(_CASES, start=1))
	return f"{_PRE}{functions}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 199;\n}}\n"


def _driftc(root: Path, files: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
	root.mkdir(parents=True, exist_ok=True)
	for name, text in files.items():
		(root / name).write_text(text, encoding="utf-8")
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(root), *(str(root / name) for name in files), *args],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


def _compiled(root: Path, files: dict[str, str], *args: str) -> None:
	cp = _driftc(root, files, *args)
	assert cp.returncode == 0, f"compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[-3000:]}"


@pytest.fixture(scope="session")
def binary(tmp_path_factory: pytest.TempPathFactory):
	"""Compile the program once per test session: parallel workers share it."""
	base = tmp_path_factory.getbasetemp()
	root = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "constant_array_lent"

	def get() -> Path:
		root.mkdir(parents=True, exist_ok=True)
		with open(root / "lock", "w", encoding="utf-8") as lock:
			fcntl.flock(lock, fcntl.LOCK_EX)
			if (root / "failed").exists():
				pytest.fail("the program did not compile; the first case that ran has the output")
			if not (root / "compiled").exists():
				(root / "failed").write_text("", encoding="utf-8")
				_compiled(root / "src", {"other.drift": _OTHER, "main.drift": _source()}, "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "-o", str(root / "bin"))
				(root / "failed").unlink()
				(root / "compiled").write_text("", encoding="utf-8")
		return root / "bin"

	return get


@pytest.mark.parametrize("case", _CASES)
def test_a_lent_constant_array_is_read_and_not_released(binary, case: str) -> None:
	run = subprocess.run([str(binary()), *["x"] * list(_CASES).index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == _CASES[case][1], (run.returncode, run.stderr[-1000:])


_WRITTEN = """module main;
const T: Array<Int> = [4, 7];
fn put(xs: &mut Array<Int>) nothrow -> Void { xs[0] = 1; }
fn module_constant() nothrow -> Void { put(T); }
fn block_constant() nothrow -> Void { const N: Array<Int> = [4, 7]; put(N); }
fn bound() nothrow -> Void { const N: Array<Int> = [4, 7]; val r = &mut N; }
fn pushed() nothrow -> Void { const N: Array<Int> = [4, 7]; N.push(1); }
pub fn main() nothrow -> Int { return 0; }
"""

# The borrow checker reports this one, so it only runs when the type checker found nothing.
_WRITTEN_IN_A_LAMBDA = """module main;
pub fn main() nothrow -> Int { const N: Array<Int> = [4, 7]; (| | captures(&mut N) nothrow => { N.push(1); })(); return 0; }
"""


@pytest.mark.parametrize(("source", "expected"), [
	(_WRITTEN, {
		(4, "cannot auto-borrow as &mut; argument is not mutable"),
		(5, "cannot auto-borrow 'N' as &mut: 'N' is an immutable binding; declare it with `var`"),
		(6, "cannot take &mut of an immutable binding; declare it with `var`"),
		(7, "Array.push() requires a mutable Array receiver"),
	}),
	(_WRITTEN_IN_A_LAMBDA, {(2, "cannot take mutable borrow of immutable binding 'N'")}),
], ids=["lent", "captured"])
def test_a_constant_array_cannot_be_lent_for_writing(tmp_path: Path, source: str, expected: set[tuple[int, str]]) -> None:
	"""The reference points at read-only memory, so there must be no way to write through it."""
	cp = _driftc(tmp_path, {"main.drift": source}, "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "--emit-ir", str(tmp_path / "main.ll"), "--json")
	assert cp.returncode != 0
	assert {(d["line"], d["message"]) for d in json.loads(cp.stdout)["diagnostics"] if d["severity"] == "error"} == expected


_LIB = """module lib;
export { inside, generic };
const X: Array<Int> = [4, 7];
fn see(xs: &Array<Int>) nothrow -> Int { return xs[1]; }
pub fn inside() nothrow -> Int { return see(X); }
pub fn generic<A>(x: &Array<A>) nothrow -> Int { return see(X) + x.len; }
"""

_APP = """module main;
import lib as lib;
const B: Array<Bool> = [true, false];
pub fn main() nothrow -> Int {
	if lib.inside() != 7 { return 1; }
	if lib.generic(B) != 9 { return 2; }
	return 42;
}
"""


def test_the_constant_array_of_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkg = tmp_path / "pkgs" / "lib.dmp"
	pkg.parent.mkdir()
	_compiled(tmp_path / "lib", {"lib.drift": _LIB}, *std, "--emit-package", str(pkg), "--package-id", "lib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	_compiled(tmp_path / "app", {"main.drift": _APP}, *std, "--package-root", str(pkg.parent), "--dep", "lib@0.1.0", "--allow-unsigned-from", str(pkg.parent), "--entry", "main::main", "-o", str(tmp_path / "bin"))
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1000:])
