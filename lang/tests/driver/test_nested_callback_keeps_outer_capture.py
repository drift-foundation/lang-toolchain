# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A callback that is nested in a callback and only reads what the outer one captured leaves it there (spec §22.2.1).

The nested callback took the value out of the environment of the outer one.  The second call of the outer callback then read 0,
an empty `String`, or an array without elements.  Now the nested callback copies a Copy value and borrows any other, so it may
not leave the outer callback with a borrowed one.

Nearly every case calls the outer callback twice; the expected exit code is the value of both calls.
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

_PREAMBLE = """module main;
import std.core as core;
import std.core.cmp as cmp;
import std.concurrent as conc;
import std.console as console;
struct Tag { label: String, n: Int }
implement core.Copy for Tag { }
struct Res { n: Int }
implement core.Destructible for Res { fn destroy(self: Res) nothrow -> Void { console.println("destroyed"); } }
struct Bag { items: Array<Int>, n: Int }
fn run(cb: core.Callback0<Int>) nothrow -> Int { return cb.call() * 10 + cb.call(); }
fn made(n: Int, xs: Array<Int>) nothrow -> core.Callback0<Int> { return core.callback0(| | captures(copy n, move xs) nothrow => { val g = core.callback0(| | nothrow => n + xs[0]); return g.call(); }); }
fn named(s: String) nothrow -> core.Callback0<Int> { return core.callback0(| | nothrow => { val n = s.byte_length(); val g = core.callback0(| | nothrow => s); val t = g.call(); return n * 10 + t.byte_length(); }); }
fn behind(n: &Int) nothrow -> Int { val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => *n); return g.call(); }); return f.call() * 10 + f.call(); }
fn behind_mut(n: &mut Int) nothrow -> Int { val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => *n); return g.call(); }); return f.call() * 10 + f.call(); }
fn constant_in<T>(v: T) nothrow -> Int { const A: Array<Int> = [4, 7]; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => { return core.callback0(| | nothrow => A[1]); }); val h = g.call(); return h.call(); }); return f.call() * 10 + f.call(); }
fn joined(var t: conc.VirtualThread<Int>) nothrow -> Int { return match t.join() { core.Result::Ok(v) => { v }, core.Result::Err(e) => { 0 } }; }
"""


def _twice(captured: str, nested: str, after: str = "return g.call();", lambda_: str = "| |") -> str:
	"""`captured` declares the values, `nested` is the body of the callback in the callback."""
	return f"{captured} val f = core.callback0({lambda_} nothrow => {{ val g = core.callback0(| | nothrow => {nested}); {after} }}); return f.call() * 10 + f.call();"


# Body of the case, exit code.  All of these compiled before: those of `_WRONG` to a wrong value or an abort.
_WRONG: dict[str, tuple[str, int]] = {
	"int": (_twice("val N: Int = 7;", "N"), 77),
	"string": (_twice('val s: String = "abc" + "d";', "s", "val t = g.call(); return t.byte_length();"), 44),
	"copy_struct_with_a_string": (_twice('val t = Tag(label = "ab" + "c", n = 4);', "{ val u = t; return u.label.byte_length() + u.n; }"), 77),
	"array_element": (_twice("val a: Array<Int> = [1, 2, 7];", "a[2]"), 77),
	"array_length": (_twice("val a: Array<Int> = [1, 2, 7];", "a.len"), 33),
	"array_of_strings": (_twice('val a = ["ab" + "c", "d"];', "{ val x = a[0]; return x.byte_length(); }"), 33),
	"array_pushed": (_twice("var a = [1, 2];", "{ a.push(9); return a.len; }"), 34),
	"copy_value_matched": (_twice("val o: Optional<Int> = Optional::Some(7);", "match o { Some(v) => { v }, None => { 0 } }"), 77),
	"written_before_an_immediate_lambda": ("var n = 1; val f = core.callback0(| | nothrow => { n = n + 3; return (| | nothrow => { val g = core.callback0(| | nothrow => n); return g.call(); })(); }); return f.call() * 10 + f.call();", 47),
	"written_before_two_immediate_lambdas": ("var n = 1; val f = core.callback0(| | nothrow => { n = n + 3; return (| | nothrow => (| | nothrow => { val g = core.callback0(| | nothrow => n); return g.call(); })())(); }); return f.call() * 10 + f.call();", 47),
	"written_in_an_immediate_lambda": ("var n = 1; val f = core.callback0(| | nothrow => { return (| | nothrow => { n = n + 3; val g = core.callback0(| | nothrow => n); return g.call(); })(); }); return f.call() * 10 + f.call();", 47),
	"written_by_the_outer_one": ("var n = 1; val f = core.callback0(| | nothrow => { n = n + 3; val g = core.callback0(| | nothrow => n); return g.call(); }); return f.call() * 10 + f.call();", 47),
	# The outer callback takes the value, although it also borrows it: it can be returned.
	"outer_one_borrows_too_and_is_returned": ('val f = named("ab" + "c"); return f.call();', 33),
	"reference": ("val k = 7; return behind(k);", 77),
	"mutable_reference": ("var k = 7; return behind_mut(k);", 77),
	"moved_into_the_outer_one": (_twice("val N = 7; val a = [1];", "N + a[0]", lambda_="| | captures(move N, move a)"), 88),
	"outer_one_returned": ("val f = made(3, [4]); return f.call() * 10 + f.call();", 77),
	"three_levels": (_twice("val N = 3; val a = [1];", "{ val h = core.callback0(| | nothrow => N + a[0]); return h.call(); }", "return g.call() + g.call();"), 88),
	"through_an_immediate_lambda": ("val N = 7; val a = [1]; val f = core.callback0(| | nothrow => (| | nothrow => { val g = core.callback0(| | nothrow => N + a[0]); return g.call(); })()); return f.call() * 10 + f.call();", 88),
	"callback_argument": ("val N = 1; val a = [1]; return run(| | => run(| | => N + a[0]) - 15);", 77),
	"with_parameters": ("val k = 3; val a = [4]; val f = core.callback1(|x: Int| nothrow => { val g = core.callback2(|y: Int, z: Int| nothrow => k * y + a[0] * z + x); return g.call(1, 1); }); return f.call(0) * 10 + f.call(0);", 77),
	"throwing": ("val k = 3; val a = [4]; val f = core.callback_throw0(| | => { val g = core.callback_throw0(| | => k + a[0]); return g.call(); }); return try f.call() * 10 + f.call() catch { 0 };", 77),
	"copy_value_returned_in_a_callback": ('val s = "ab" + "cd"; val f = core.callback0(| | nothrow => { return core.callback0(| | nothrow => s); }); val g = f.call(); val h = f.call(); val x = g.call(); val y = h.call(); return x.byte_length() * 10 + y.byte_length();', 44),
	"copy_value_in_a_spawned_task": ("val k = 7; val f = core.callback0(| | nothrow => joined(conc.spawn(| | nothrow => k))); return f.call() * 10 + f.call();", 77),
	"elements_destroyed_once": (_twice("var rs: Array<Res> = []; rs.push(Res(n = 3));", "rs[0].n"), 33),
}
# These did not compile: the outer callback uses or writes the value after it made the nested one.
_REJECTED_BEFORE: dict[str, tuple[str, int]] = {
	"used_after": (_twice("val N = 3;", "N", "return g.call() + N;"), 66),
	"made_in_a_loop": ("val N = 2; val f = core.callback0(| | nothrow => { var t = 0; for i in [1, 2] { val g = core.callback0(| | nothrow => N); t = t + g.call(); } return t; }); return f.call() * 10 + f.call();", 44),
	"written_by_the_outer_one_and_read_after": ("var n = 1; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => n); n = n + 2; return g.call() + n; }); val k = f.call() * 10 + f.call(); return k + n;", 53),
	# The write reaches the variable outside, which is 7 after two calls.
	"written_before_an_immediate_lambda_and_read_outside": ("var n = 1; val f = core.callback0(| | nothrow => { n = n + 3; return (| | nothrow => { val g = core.callback0(| | nothrow => n); return g.call(); })(); }); val k = f.call() * 10 + f.call(); return k + n;", 54),
	"written_in_an_immediate_lambda_and_read_outside": ("var n = 1; val f = core.callback0(| | nothrow => { return (| | nothrow => { n = n + 3; val g = core.callback0(| | nothrow => n); return g.call(); })(); }); val k = f.call() * 10 + f.call(); return k + n;", 54),
	"written_in_an_immediate_lambda_beside_the_nested_one": ("var n = 1; val f = core.callback0(| | nothrow => { (| | nothrow => { n = n + 3; })(); val g = core.callback0(| | nothrow => n); return g.call(); }); val k = f.call() * 10 + f.call(); return k + n;", 54),
	# The callback around the innermost one holds a copy.
	"written_in_a_nested_callback_around_another": ("var n = 1; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => { n = n + 3; val h = core.callback0(| | nothrow => n); return h.call(); }); return g.call(); }); val k = f.call() * 10 + f.call(); return k + n;", 54),
	"copy_used_after_at_the_third_level": ("val N = 2; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => { val h = core.callback0(| | nothrow => N); return h.call() + N; }); return g.call() + N; }); return f.call() * 10 + f.call();", 66),
	"copy_of_a_list_used_after": (_twice("val N = 3; val s = \"ab\" + \"c\";", "{ val t = s; return N + t.byte_length(); }", "return g.call() + N + s.byte_length() - 6;", lambda_="| | captures(copy N, copy s)"), 66),
	"changed_after_the_nested_capture": ("var n = 7; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => n); n = n + 1; return g.call(); }); return f.call();", 7),
	"two_nested_callbacks": (_twice("val n = 2; val a = [1];", "n + a[0]", "val h = core.callback0(| | nothrow => n + a[0]); return g.call() + h.call();"), 66),
	"generic_function": ('return generic("ab" + "c", "abc") + generic(3, 3);', 22),
	"in_a_stored_function": ("val p: Fn() nothrow -> Int = | | nothrow => { val N = 3; val a = [1]; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => N + a[0]); return g.call() + N; }); return f.call() * 10 + f.call(); }; return p();", 77),
}
_UNCHANGED: dict[str, tuple[str, int]] = {
	"copied_by_a_list": ("val N = 7; val f = core.callback0(| | nothrow => { val g = core.callback0(| | captures(copy N) nothrow => N); return g.call(); }); return f.call() * 10 + f.call();", 77),
	"shared_into_the_outer_one": (_twice("val a = conc.arc(7);", "{ val r = a.get(); return *r; }", lambda_="| | captures(share a)"), 77),
	"field_of_a_captured_struct": (_twice("val b = Bag(items = [4], n = 3);", "b.n", lambda_="| | captures(move b)"), 33),
	"block_constant": (_twice("const N: Int = 7; const A: Array<Int> = [1];", "N + A[0]"), 88),
	# `Array` is not Copy, but each use of a constant makes its own, so the innermost callback borrows nothing.
	"block_constant_returned_at_the_third_level": ("const A: Array<Int> = [4, 7]; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => { return core.callback0(| | nothrow => A[1]); }); val h = g.call(); return h.call(); }); return f.call() * 10 + f.call();", 77),
	"block_constant_returned_at_the_fourth_level": ("const A: Array<Int> = [4, 7]; val f = core.callback0(| | nothrow => { val k = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => { return core.callback0(| | nothrow => A[1]); }); val h = g.call(); return h.call(); }); return k.call(); }); return f.call() * 10 + f.call();", 77),
	"block_constant_of_the_outer_one_returned": ("val f = core.callback0(| | nothrow => { const A: Array<Int> = [4, 7]; val k = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => { return core.callback0(| | nothrow => A[1]); }); val h = g.call(); return h.call(); }); return k.call(); }); return f.call() * 10 + f.call();", 77),
	"block_constant_returned_through_an_immediate_lambda": ("const A: Array<Int> = [4, 7]; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => { return (| | nothrow => { return core.callback0(| | nothrow => A[1]); })(); }); val h = g.call(); return h.call(); }); return f.call() * 10 + f.call();", 77),
	"block_constant_spawned_at_the_third_level": ("const A: Array<Int> = [4, 7]; val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => joined(conc.spawn(| | nothrow => A[1]))); return g.call(); }); return f.call() * 10 + f.call();", 77),
	"block_constant_of_a_generic_function": ("return constant_in(1);", 77),
	# The nested callback owns what it takes with `move`, so it can leave the outer one.  That one is called once.
	"moved_by_a_list_and_returned": ("val a = [1, 2, 7]; val f = core.callback0(| | nothrow => { return core.callback0(| | captures(move a) nothrow => a[2]); }); val g = f.call(); return g.call();", 7),
	"local_of_the_outer_one_returned": ("val f = core.callback0(| | nothrow => { val a = [7]; return core.callback0(| | nothrow => a[0]); }); val g = f.call(); val h = f.call(); return g.call() * 10 + h.call();", 77),
	"taken_by_an_immediate_lambda": ("val a = [7]; val g = (| | nothrow => { return core.callback0(| | nothrow => a[0]); })(); return g.call() * 10 + g.call();", 77),
}
_GENERIC = """fn generic<T>(v: T, w: T) nothrow -> Int require T is core.Copy, T is cmp.Equatable { val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => v); val x = g.call(); return x == w and v == w ? 1 : 0; }); return f.call() * 10 + f.call(); }
"""
# A program of its own for the cases that do not compile without the fix, so that the others show the wrong values.
_PROGRAMS = {"values": {**_WRONG, **_UNCHANGED}, "accepted": _REJECTED_BEFORE}
_CASES = [(program, case) for program, cases in _PROGRAMS.items() for case in cases]


def _source(program: str) -> str:
	"""One program with every case of the table; case number i (from 1) runs when the program gets i - 1 arguments."""
	cases = _PROGRAMS[program]
	functions = "".join(f"fn case_{name}() nothrow -> Int {{ {body} }}\n" for name, (body, _exit_code) in cases.items())
	picks = "".join(f"\tif argv.len == {i} {{ return case_{name}(); }}\n" for i, name in enumerate(cases, start=1))
	return f"{_PREAMBLE}{_GENERIC if program == 'accepted' else ''}{functions}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 199;\n}}\n"


def _driftc(root: Path, name: str, source: str, *args: str) -> subprocess.CompletedProcess[str]:
	root.mkdir(parents=True, exist_ok=True)
	(root / name).write_text(source, encoding="utf-8")
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(root), str(root / name), *args],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


def _compile(root: Path, name: str, source: str, *args: str) -> None:
	cp = _driftc(root, name, source, *args)
	assert cp.returncode == 0, f"compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[-3000:]}"


@pytest.fixture(scope="session")
def binaries(tmp_path_factory: pytest.TempPathFactory):
	"""Compile each program once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "nested_callback_keeps_outer_capture"

	def get(program: str) -> Path:
		root = work / program
		root.mkdir(parents=True, exist_ok=True)
		with open(root / "lock", "w", encoding="utf-8") as lock:
			fcntl.flock(lock, fcntl.LOCK_EX)
			if (root / "failed").exists():
				pytest.fail(f"the program '{program}' did not compile; the first case that ran has the output")
			if not (root / "compiled").exists():
				(root / "failed").write_text("", encoding="utf-8")
				_compile(root / "src", "main.drift", _source(program), "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "-o", str(root / "bin"))
				(root / "failed").unlink()
				(root / "compiled").write_text("", encoding="utf-8")
		return root / "bin"

	return get


@pytest.mark.parametrize(("program", "case"), _CASES, ids=[f"{program}-{case}" for program, case in _CASES])
def test_the_outer_callback_keeps_its_capture(binaries, program: str, case: str) -> None:
	cases = _PROGRAMS[program]
	run = subprocess.run([str(binaries(program)), *["x"] * list(cases).index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (cases[case][1], "destroyed\n" if case == "elements_destroyed_once" else ""), run.stderr[-1000:]


def test_a_nested_callback_does_not_leave_with_what_it_borrows(tmp_path: Path) -> None:
	source = """module main;
import std.core as core;
import std.concurrent as conc;
fn keep(cb: core.Callback0<Int>) nothrow -> core.Callback0<Int> { return move cb; }
fn returned() nothrow -> Int { val a = [7]; val f = core.callback0(| | nothrow => {
	return core.callback0(| | nothrow => a[0]); }); val g = f.call(); return g.call(); }
fn kept() nothrow -> Int { val a = [7]; val f = core.callback0(| | nothrow => {
	val g = keep(core.callback0(| | nothrow => a[0])); return g.call(); }); return f.call(); }
fn spawned() nothrow -> Int { val a = [7]; val f = core.callback0(| | nothrow => {
	var t = conc.spawn(| | nothrow => a[0]); val r = t.join(); return 1; }); return f.call(); }
fn pushed() nothrow -> Int { var a = [7]; val f = core.callback0(| | nothrow => {
	return core.callback0(| | nothrow => { a.push(1); return a.len; }); }); val g = f.call(); return g.call(); }
pub fn main() nothrow -> Int { return returned() + kept() + spawned() + pushed(); }
"""
	cp = _driftc(tmp_path, "main.drift", source, "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "--emit-ir", str(tmp_path / "main.ll"), "--json")
	assert cp.returncode != 0
	assert [(d["line"], d["code"]) for d in json.loads(cp.stdout)["diagnostics"]] == [(line, "E_CALLBACK_BORROWED_CAPTURE") for line in (6, 8, 10, 12)]


_LIB = """module lib;
import std.core as core;
import std.core.cmp as cmp;
export { plain, generic };
pub fn plain(n: Int, xs: Array<Int>) nothrow -> core.Callback0<Int> { return core.callback0(| | captures(copy n, move xs) nothrow => { val g = core.callback0(| | nothrow => n + xs[0]); return g.call(); }); }
pub fn generic<T>(v: T, xs: Array<T>) nothrow -> Int require T is core.Copy, T is cmp.Equatable { val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => v); val h = core.callback0(| | nothrow => xs[0]); return g.call() == h.call() ? 1 : 0; }); return f.call() * 10 + f.call(); }
"""
_APP = """module main;
import lib as lib;
pub fn main() nothrow -> Int { val f = lib.plain(3, [4]); return f.call() * 10 + f.call() + lib.generic("ab" + "c", ["abc"]) + lib.generic(3, [3]); }
"""


def test_functions_and_templates_of_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkg = tmp_path / "pkgs" / "lib.dmp"
	pkg.parent.mkdir()
	_compile(tmp_path / "lib", "lib.drift", _LIB, *std, "--emit-package", str(pkg), "--package-id", "lib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	_compile(tmp_path / "app", "main.drift", _APP, *std, "--package-root", str(pkg.parent), "--dep", "lib@0.1.0", "--allow-unsigned-from", str(pkg.parent), "--entry", "main::main", "-o", str(tmp_path / "bin"))
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 99, (run.returncode, run.stderr[-1000:])
