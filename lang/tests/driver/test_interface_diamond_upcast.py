# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An interface value converted to a parent is a complete value of that parent, also in a diamond.

With `M : I`, `L : I` and `J : M, L`, the vtable of `J` held one copy of each
ancestor, in the order J, M, L, I. A value converted to `M` was then used with the
layout of `M` alone, where `I` comes right after `M`: a call of a method of `I` ran
a method of `L`, or the destructor of the value if `L` has no methods. Each
program is compiled, linked and run.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.types_core import InterfaceMethodSchema, TypeId, TypeTable

ROOT = Path(__file__).resolve().parents[3]


def _run(tmp_path: Path, files: dict[str, str]) -> tuple[int, str]:
	"""Build against the stdlib sources and run; return the exit code and stdout."""
	paths: list[str] = []
	for name, text in files.items():
		path = tmp_path / "app" / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
		paths.append(str(path))
	out_bin = tmp_path / "bin"
	built = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(tmp_path / "app"), *paths, "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "-o", str(out_bin), "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert built.stdout.strip(), f"no JSON output; stderr:\n{built.stderr[-1500:]}"
	assert built.returncode == 0, json.loads(built.stdout).get("diagnostics", [])
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	return run.returncode, run.stdout


_DIAMOND = """
pub interface I { fn i(self: &Self) nothrow -> Int }
pub interface M : I { fn m(self: &Self) nothrow -> Int }
pub interface L : I { fn l(self: &Self) nothrow -> Int }
"""
_J = """
pub interface J : M, L { fn j(self: &Self) nothrow -> Int }
pub struct W { pub t: Int }
implement J for W { pub fn i(self: &W) nothrow -> Int { return 42; } pub fn m(self: &W) nothrow -> Int { return 2; } pub fn l(self: &W) nothrow -> Int { return 3; } pub fn j(self: &W) nothrow -> Int { return 4; } }
"""

_CONVERSIONS = {
	"first parent": "val m: M = move b; return m.i();",
	"first parent, then the ancestor": "val m: M = move b; val i: I = move m; return i.i();",
	"last parent": "val l: L = move b; return l.i();",
	"last parent, then the ancestor": "val l: L = move b; val i: I = move l; return i.i();",
	"ancestor": "val i: I = move b; return i.i();",
	"none": "return b.i();",
	"own method of the first parent": "val m: M = move b; return m.m() + 40;",
	"own method of the last parent": "val l: L = move b; return l.l() + 39;",
}


@pytest.mark.parametrize("name", _CONVERSIONS)
def test_diamond(tmp_path: Path, name: str) -> None:
	assert _run(tmp_path, {"main.drift": f"module main;\n{_DIAMOND}{_J}\npub fn main() nothrow -> Int {{ val b: J = W(t = 1); {_CONVERSIONS[name]} }}\n"}) == (42, "")


def test_diamond_with_parents_from_another_module(tmp_path: Path) -> None:
	assert _run(tmp_path, {
		"z.drift": "module z;\nexport { I, M, L };\n" + _DIAMOND,
		"main.drift": "module main;\nimport z as q;\n" + _J.replace(": M, L", ": q.M, q.L") + "\npub fn main() nothrow -> Int { val b: J = W(t = 1); val m: q.M = move b; if m.i() != 42 { return 1; } val i: q.I = move m; return i.i(); }\n",
	}) == (42, "")


@pytest.mark.parametrize("convert", ["val x: M = move b;", "val x: L = move b;", "val m: M = move b; val x: I = move m;"])
def test_call_does_not_run_the_destructor(tmp_path: Path, convert: str) -> None:
	# Without methods of their own, `M` and `L` are a drop slot only. The slot taken for `i` held the destructor.
	assert _run(tmp_path, {"main.drift": """module main;
import std.console as console;
import std.core as core;
pub interface I { fn i(self: &Self) nothrow -> Int }
pub interface M : I { }
pub interface L : I { }
pub interface J : M, L { }
pub struct W { pub t: Int }
implement core.Destructible for W { pub fn destroy(self: W) nothrow -> Void { console.println("destroyed"); } }
implement J for W { pub fn i(self: &W) nothrow -> Int { return 42; } }
pub fn main() nothrow -> Int { val b: J = W(t = 1); %s val n = x.i(); console.println("after call"); return n; }
""" % convert}) == (42, "after call\ndestroyed\n")


def test_nested_diamond_through_every_parent(tmp_path: Path) -> None:
	# `T` reaches `M` directly and through `J`, and `I` by five paths. The methods differ in signature. Exit code: the first wrong check.
	assert _run(tmp_path, {"main.drift": """module main;
pub interface E0 { }
pub interface I { fn i1(self: &Self) nothrow -> Int fn i2(self: &Self, s: &String, k: Int) nothrow -> Int }
pub interface M : I { fn m(self: &Self, a: Int) nothrow -> Int }
pub interface N : I, E0 { fn n(self: &Self) nothrow -> String }
pub interface L : I { }
pub interface J : M, N, L { fn j(self: &Self) nothrow -> Int }
pub interface T : J, M, L { fn t(self: &Self) nothrow -> Int }
pub struct W { pub s: String }
implement T for W {
	pub fn i1(self: &W) nothrow -> Int { return self.s.byte_length(); }
	pub fn i2(self: &W, s: &String, k: Int) nothrow -> Int { return s.byte_length() + k; }
	pub fn m(self: &W, a: Int) nothrow -> Int { return a; }
	pub fn n(self: &W) nothrow -> String { return self.s + "!"; }
	pub fn j(self: &W) nothrow -> Int { return 4; }
	pub fn t(self: &W) nothrow -> Int { return 5; }
}
fn mk() nothrow -> T { val t: T = W(s = "0123456789"); return move t; }
fn mk_j() nothrow -> J { val j: J = mk(); return move j; }
fn is_i(x: I) nothrow -> Bool { return x.i1() == 10 and x.i2("xyz", 4) == 7; }
fn is_m(x: M) nothrow -> Bool { if not (x.m(8) == 8 and x.i1() == 10 and x.i2("xyz", 4) == 7) { return false; } val i: I = move x; return is_i(move i); }
fn is_n(x: N) nothrow -> Bool { if not (x.n().byte_length() == 11 and x.i1() == 10 and x.i2("xyz", 4) == 7) { return false; } val i: I = move x; return is_i(move i); }
fn is_l(x: L) nothrow -> Bool { if not (x.i1() == 10 and x.i2("xyz", 4) == 7) { return false; } val i: I = move x; return is_i(move i); }
fn is_j(x: J) nothrow -> Bool { return x.j() == 4 and x.m(8) == 8 and x.n().byte_length() == 11 and x.i1() == 10 and x.i2("xyz", 4) == 7; }
pub fn main() nothrow -> Int {
	val t = mk();
	if not (t.t() == 5 and t.j() == 4 and t.m(8) == 8 and t.n().byte_length() == 11 and t.i1() == 10 and t.i2("xyz", 4) == 7) { return 1; }
	val v2: J = move t; if not is_j(move v2) { return 2; }
	val v3: M = mk(); if not is_m(move v3) { return 3; }
	val v4: N = mk(); if not is_n(move v4) { return 4; }
	val v5: L = mk(); if not is_l(move v5) { return 5; }
	val v6: I = mk(); if not is_i(move v6) { return 6; }
	val v7: M = mk_j(); if not is_m(move v7) { return 7; }
	val v8: N = mk_j(); if not is_n(move v8) { return 8; }
	val v9: L = mk_j(); if not is_l(move v9) { return 9; }
	val v10: I = mk_j(); if not is_i(move v10) { return 10; }
	val n: N = mk_j();
	val e: E0 = move n;
	return 42;
}
"""}) == (42, "")


def test_generic_mutating_and_throwing_methods(tmp_path: Path) -> None:
	assert _run(tmp_path, {"main.drift": """module main;
pub error Bad { n: Int }
pub interface I<A> { fn add(self: &mut Self, a: A) nothrow -> Int fn get(self: &Self, a: A) -> A }
pub interface M<A> : I<A> { fn m(self: &Self) nothrow -> Int }
pub interface L<A> : I<A> { fn l(self: &Self, s: &String) nothrow -> String }
pub interface J : M<Int>, L<Int> { }
pub struct W { pub t: Int }
implement J for W {
	pub fn add(self: &mut W, a: Int) nothrow -> Int { self.t = self.t + a; return self.t; }
	pub fn get(self: &W, a: Int) -> Int { if a == 0 { throw Bad(n = self.t); } return self.t + a; }
	pub fn m(self: &W) nothrow -> Int { return 2; }
	pub fn l(self: &W, s: &String) nothrow -> String { return "l"; }
}
pub fn main() nothrow -> Int {
	val b: J = W(t = 1);
	var m: M<Int> = move b;
	if m.add(4) != 5 { return 1; }
	try { if m.get(1) != 6 { return 2; } } catch { return 3; }
	var i: I<Int> = move m;
	if i.add(5) != 10 { return 4; }
	try { val x = i.get(0); return 5; } catch { return 42; }
}
"""}) == (42, "")


def test_a_vtable_contains_a_complete_vtable_of_every_ancestor() -> None:
	table = TypeTable()
	ids: dict[str, TypeId] = {}
	for name, parents, methods in [("E", "", 0), ("I", "", 2), ("M", "I", 1), ("N", "IE", 3), ("L", "I", 0), ("J", "MNL", 1), ("T", "JML", 1)]:
		ids[name] = table.declare_interface("m", name, type_params=[])
		table.define_interface_schema_methods(ids[name], [InterfaceMethodSchema(name=f"{name}{k}", type_params=[], params=[], return_type=GenericTypeExpr(name="Void", args=[])) for k in range(methods)], parent_base_ids=[ids[p] for p in parents])
	names = {tid: name for name, tid in ids.items()}

	assert "".join(names[t] for t in table.interface_vtable_segments(ids["J"])) == "JMINIELI"
	assert "".join(names[t] for t in table.interface_vtable_segments(ids["T"])) == "TJMINIELIMILI"
	for base in ids.values():
		slots = [(owner, k) for owner in table.interface_vtable_segments(base) for k in range(1 + len(table.interface_bases[owner].methods))]
		offsets = table.interface_segment_offsets(base)
		assert set(offsets) == set(table.interface_linearization(base))
		for ancestor, offset in offsets.items():
			part = [(owner, k) for owner in table.interface_vtable_segments(ancestor) for k in range(1 + len(table.interface_bases[owner].methods))]
			assert slots[offset:offset + len(part)] == part, (names[base], names[ancestor])
			assert offset == slots.index((ancestor, 0))
