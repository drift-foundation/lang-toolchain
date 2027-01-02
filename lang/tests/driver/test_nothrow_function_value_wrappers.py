# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A `nothrow` function used as a value compiles however often, from wherever and with whatever result type.

Code generation makes a can-throw wrapper for each `nothrow` function that is used as a value.  It remembered them per
function but wrote them to the module, so the second function that used the value defined the wrapper again and clang
stopped.  Each program here was an error of clang on its own: the wrapper made twice, a wrapper name that two functions
share or that is not an LLVM name, and a `Bool` result stored as `i1` where the carrier has a byte.  All are compiled and run.
"""
from __future__ import annotations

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

_TWO_FUNCTIONS = """module main;
fn six(x: Int) nothrow -> Int { return x + 6; }
fn a(f: Fn(Int) nothrow -> Int) nothrow -> Int { return f(1); }
fn b(g: Fn(Int) nothrow -> Int) nothrow -> Int { return g(2); }
fn ca() nothrow -> Int { return a(six); }
fn cb() nothrow -> Int { return b(six); }
pub fn main() nothrow -> Int { return ca() * 10 + cb(); }
"""

# The same function as a throwing value, in a throwing field, in a nothrow field and as a generic instance.
_OTHER_USES = """module main;
import std.core as core;
struct H { f: Fn(Int) -> Int }
struct N { f: Fn(Int) nothrow -> Int }
fn six(x: Int) nothrow -> Int { return x + 6; }
fn same<T>(x: T) nothrow -> T require T is core.Copy { return x; }
fn nop(x: Int) nothrow -> Void { return; }
fn ap(f: Fn(Int) nothrow -> Int, x: Int) nothrow -> Int { return f(x); }
fn run(f: Fn(Int) nothrow -> Void) nothrow -> Int { f(1); return 1; }
fn local() -> Int { val f: Fn(Int) -> Int = six; return f(1); }
fn throwing_field() -> Int { val h = H(f = six); val f = h.f; return f(2); }
fn nothrow_field() nothrow -> Int { val h = N(f = six); val f = h.f; return f(3); }
fn twice_here() nothrow -> Int { return ap(six, 4) + ap(six, 5); }
fn instance_a() nothrow -> Int { return ap(same<type Int>, 6); }
fn instance_b() nothrow -> Int { return ap(same<type Int>, 7); }
fn void_a() nothrow -> Int { return run(nop); }
fn void_b() nothrow -> Int { return run(nop); }
pub fn main() nothrow -> Int {
	try {
		if local() != 7 { return 1; }
		if throwing_field() != 8 { return 2; }
		if nothrow_field() != 9 { return 3; }
		if twice_here() != 21 { return 4; }
		if instance_a() * 10 + instance_b() != 67 { return 5; }
		if void_a() + void_b() != 2 { return 6; }
		return 42;
	} catch { return 7; }
}
"""

# `a::b_c` and `a_b::c` had the same wrapper name.
_MODULE_A = """module a;
export { one };
fn b_c(x: Int) nothrow -> Int { return x + 1; }
fn ap(f: Fn(Int) nothrow -> Int, x: Int) nothrow -> Int { return f(x); }
pub fn one() nothrow -> Int { return ap(b_c, 1); }
"""
_MODULE_A_B = """module a_b;
export { two };
fn c(x: Int) nothrow -> Int { return x + 2; }
fn ap(f: Fn(Int) nothrow -> Int, x: Int) nothrow -> Int { return f(x); }
pub fn two() nothrow -> Int { return ap(c, 2); }
"""
_TWO_MODULES = """module main;
import a as a;
import a_b as ab;
pub fn main() nothrow -> Int { return a.one() * 10 + ab.two(); }
"""

_OVERLOADS = """module main;
fn g(x: Int) nothrow -> Int { return x + 1; }
fn g(x: Bool) nothrow -> Int { return x ? 5 : 6; }
pub fn main() nothrow -> Int { val a: Fn(Int) nothrow -> Int = g; val b: Fn(Bool) nothrow -> Int = g; return a(1) * 10 + b(true); }
"""

# `can_throw` makes the carrier type of Bool come from a real can-throw function.
_BOOL = """module main;
fn big(x: Int) nothrow -> Bool { return x > 1; }
fn can_throw(x: Int) throws -> Bool { return x > 1; }
fn ap(f: Fn(Int) nothrow -> Bool, x: Int) nothrow -> Bool { return f(x); }
pub fn main() nothrow -> Int { try { if ap(big, 2) and not ap(big, 1) and can_throw(2) { return 7; } } catch { return 1; } return 2; }
"""

# A named function in a throwing field has an adapter of its own; outside `main` its name was not an LLVM name.
_MODULE_O = """module o;
export { all };
fn six(x: Int) nothrow -> Int { return x + 6; }
struct H { f: Fn(Int) -> Int }
fn call(h: H) -> Int { val f = h.f; return f(1); }
fn first() -> Int { return call(H(f = six)); }
fn second() -> Int { return call(H(f = six)); }
pub fn all() -> Int { return first() * 10 + second(); }
"""
_THROWING_FIELD = """module main;
import o as o;
pub fn main() nothrow -> Int { try { return o.all(); } catch { return 1; } }
"""

# Named functions, and function values that arrive in a parameter, in throwing fields.
_ADAPTERS = """module main;
fn big(x: Int) nothrow -> Bool { return x > 1; }
fn text(x: Int) nothrow -> String { return x > 1 ? "ab" + "cd" : "e"; }
fn nop(x: Int) nothrow -> Void { return; }
struct HB { f: Fn(Int) -> Bool }
struct HV { f: Fn(Int) -> Void }
struct HS { f: Fn(Int) -> String }
fn call_b(h: HB, x: Int) -> Int { val f = h.f; return f(x) ? 1 : 0; }
fn call_v(h: HV) -> Int { val f = h.f; f(1); return 3; }
fn call_s(h: HS, x: Int) -> Int { val f = h.f; return f(x).byte_length(); }
fn param_b(g: Fn(Int) nothrow -> Bool, x: Int) -> Int { return call_b(HB(f = g), x); }
fn param_v(g: Fn(Int) nothrow -> Void) -> Int { return call_v(HV(f = g)); }
fn param_s(g: Fn(Int) nothrow -> String, x: Int) -> Int { return call_s(HS(f = g), x); }
pub fn main() nothrow -> Int {
	try {
		if call_b(HB(f = big), 2) * 10 + call_b(HB(f = big), 1) != 10 { return 1; }
		if param_b(big, 2) * 10 + param_b(big, 1) != 10 { return 2; }
		if call_v(HV(f = nop)) + param_v(nop) != 6 { return 3; }
		if call_s(HS(f = text), 2) * 10 + param_s(text, 1) != 41 { return 4; }
		return 42;
	} catch { return 5; }
}
"""

# The thunk of a can-throw interface method with a nothrow implementation wraps its result the same way.
_INTERFACE_BOOL = """module main;
interface Above { fn above(self: &Self, n: Int) -> Bool }
struct D { pub n: Int }
implement Above for D { pub fn above(self: &D, n: Int) nothrow -> Bool { return n > self.n; } }
pub fn main() nothrow -> Int { val q: Above = D(n = 2); try { if q.above(3) and not q.above(2) { return 42; } } catch { return 1; } return 2; }
"""

_PROGRAMS: dict[str, tuple[dict[str, str], int]] = {
	"two_functions": ({"main.drift": _TWO_FUNCTIONS}, 78),
	"other_uses": ({"main.drift": _OTHER_USES}, 42),
	"two_modules": ({"a.drift": _MODULE_A, "a_b.drift": _MODULE_A_B, "main.drift": _TWO_MODULES}, 24),
	"overloads": ({"main.drift": _OVERLOADS}, 25),
	"bool_result": ({"main.drift": _BOOL}, 7),
	"throwing_field_outside_main": ({"o.drift": _MODULE_O, "main.drift": _THROWING_FIELD}, 77),
	"adapters": ({"main.drift": _ADAPTERS}, 42),
	"interface_method_bool": ({"main.drift": _INTERFACE_BOOL}, 42),
}


def _driftc(root: Path, files: dict[str, str], *args: str) -> None:
	root.mkdir(parents=True, exist_ok=True)
	for name, text in files.items():
		(root / name).write_text(text, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(root), *(str(root / name) for name in files), *args],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[-3000:]}"


def _exit_code(binary: Path) -> int:
	run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.stderr == ""
	return run.returncode


@pytest.mark.parametrize("program", list(_PROGRAMS))
def test_compiles_and_runs(tmp_path: Path, program: str) -> None:
	files, exit_code = _PROGRAMS[program]
	_driftc(tmp_path / "src", files, "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "-o", str(tmp_path / "bin"))
	assert _exit_code(tmp_path / "bin") == exit_code


_LIB = """module lib;
import std.core as core;
export { one, two, pick };
fn six(x: Int) nothrow -> Int { return x + 6; }
fn ap(f: Fn(Int) nothrow -> Int, x: Int) nothrow -> Int { return f(x); }
pub fn one() nothrow -> Int { return ap(six, 1); }
pub fn two() nothrow -> Int { return ap(six, 2); }
pub fn pick<A>(a: A, x: Int) nothrow -> A require A is core.Copy { if ap(six, x) == 9 { return a; } return a; }
"""
_APP = """module main;
import lib as lib;
fn six(x: Int) nothrow -> Int { return x + 60; }
fn ap(f: Fn(Int) nothrow -> Int, x: Int) nothrow -> Int { return f(x); }
fn own_a() nothrow -> Int { return ap(six, 1); }
fn own_b() nothrow -> Int { return ap(six, 2); }
pub fn main() nothrow -> Int {
	if lib.one() * 10 + lib.two() != 78 { return 1; }
	if own_a() + own_b() != 123 { return 2; }
	if lib.pick(4, 3) * 10 + lib.pick("ab", 3).byte_length() != 42 { return 3; }
	return 42;
}
"""


def test_functions_and_a_template_of_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkg = tmp_path / "pkgs" / "lib.dmp"
	pkg.parent.mkdir()
	_driftc(tmp_path / "lib", {"lib.drift": _LIB}, *std, "--emit-package", str(pkg), "--package-id", "lib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	_driftc(tmp_path / "app", {"main.drift": _APP}, *std, "--package-root", str(pkg.parent), "--dep", "lib@0.1.0", "--allow-unsigned-from", str(pkg.parent), "--entry", "main::main", "-o", str(tmp_path / "bin"))
	assert _exit_code(tmp_path / "bin") == 42
