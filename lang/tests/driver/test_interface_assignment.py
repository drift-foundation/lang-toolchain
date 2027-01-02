# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An assignment to a place of interface type converts the value, as a declaration does.

`var o: Named = Owns(..);` made an interface value; `o = Owns(..);` did not. The
checker accepted the statement without recording a conversion, and the lowering
stored the struct as it was: it took the local for the concrete type from then
on, so its drops and method calls did not match the interface value in it. The
program ended in a clang error, or in an internal error for a field.

The value that an assignment replaced in a variable of interface type, or of a
type that holds an interface value, was not destroyed at all, also not in the
form that did compile (`o = move w;` with `w: Named`): the pass that drops the
old value of a variable did not count an interface as a type with drop work.

The valid programs are compiled, linked and run. What is destroyed, and when, is
read from the output of `destroy`: the old value once at the assignment, the new
one once at the end of its scope.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

PRELUDE = """\
module main;
import std.console as console;
import std.core as core;
import std.runtime as rt;

interface Named { fn n(self: &Self) nothrow -> Int; }
interface Wide: Named { fn w(self: &Self) nothrow -> Int; }
interface Gen<T> { fn g(self: &Self, x: T) nothrow -> T; }

pub error Failed { n: Int }
pub struct Row { pub n: Int }
pub struct Owns { pub s: String }
pub struct Many { pub xs: Array<String> }
pub struct Noisy { pub tag: String }
pub struct Loud { pub tag: String }
pub struct Tk { pub n: Int }
pub struct Holds { pub g: rt.ScopeGuard<Tk> }
pub variant Either { Text(s: String), Nothing }
pub struct Slot { pub o: Named, pub k: Int }
pub struct Handler { pub f: core.Callback1<Int, Int> }

implement Named for Row { pub fn n(self: &Row) nothrow -> Int { return self.n; } }
implement Named for Owns { pub fn n(self: &Owns) nothrow -> Int { return self.s.byte_length(); } }
implement Named for Many { pub fn n(self: &Many) nothrow -> Int { return self.xs.len; } }
implement Named for Noisy { pub fn n(self: &Noisy) nothrow -> Int { return self.tag.byte_length(); } }
implement Named for Holds { pub fn n(self: &Holds) nothrow -> Int { return 2; } }
implement Named for Either { pub fn n(self: &Either) nothrow -> Int { return match self { Text(s) => { s.byte_length() }, default => { 0 } }; } }
implement Wide for Loud { pub fn n(self: &Loud) nothrow -> Int { return self.tag.byte_length(); } pub fn w(self: &Loud) nothrow -> Int { return 7; } }
implement Gen<Int> for Row { pub fn g(self: &Row, x: Int) nothrow -> Int { return x; } }
implement Gen<Int> for Owns { pub fn g(self: &Owns, x: Int) nothrow -> Int { return x + self.s.byte_length(); } }

implement core.Destructible for Noisy { pub fn destroy(var self: Noisy) nothrow -> Void { console.println("destroy:" + self.tag); } }
implement core.Destructible for Loud { pub fn destroy(var self: Loud) nothrow -> Void { console.println("destroy:" + self.tag); } }
implement core.Destructible for Tk { pub fn destroy(var self: Tk) nothrow -> Void { console.println("destroy:tk"); } }

fn plain() nothrow -> Named { return Row(n = 1); }
fn text(a: String, b: String) nothrow -> String { return a + b; }
fn noisy(tag: String) nothrow -> Noisy { return Noisy(tag = move tag); }
fn say(s: String) nothrow -> Void { console.println(s); }
fn fails(n: Int) -> Noisy { if n == 1 { throw Failed(n = 1); } return noisy("never"); }
fn inc(x: Int) nothrow -> Int { return x + 1; }
"""

# Functions that assign themselves: only in the program of the case that calls them.
HELPERS = {
	"through_a_reference": 'fn replace(r: &mut Named) nothrow -> Void { *r = noisy("deref"); }',
	"parameter": 'fn take(var o: Named) nothrow -> Int { o = noisy("new"); say("after"); return o.n() + 39; }',
	"returned": 'fn swap(var o: Named) nothrow -> Named { o = noisy("new"); return move o; }',
}

# name -> (body of `run`, which returns 42, and the lines it prints)
CASES: dict[str, tuple[str, list[str]]] = {
	"int_field": ("var o = plain(); o = Row(n = 2); return o.n() + 40;", []),
	"string_field": ('var o = plain(); o = Owns(s = "xy"); return o.n() + 40;', []),
	"built_string_field": ('var o = plain(); o = Owns(s = text("a", "b")); o = Owns(s = text("ab", "cd")); return o.n() + 38;', []),
	"array_field": ('var o = plain(); o = Many(xs = [text("a", "b"), text("c", "d")]); return o.n() + 40;', []),
	"destructor": (
		'var o: Named = noisy("old"); say("before"); o = noisy("new"); say("after"); return o.n() + 39;',
		["before", "destroy:old", "after", "destroy:new"],
	),
	"scope_guard_field": (
		'var t = rt.scoped_stack<type Tk>(); var o = plain(); o = Holds(g = t.push(Tk(n = 5))); say("after"); return o.n() + 40;',
		["after", "destroy:tk"],
	),
	"moved_name": (
		'var o: Named = noisy("old"); val w = noisy("new"); o = move w; say("after"); return o.n() + 39;',
		["destroy:old", "after", "destroy:new"],
	),
	"field": (
		'var h = Slot(o = noisy("old"), k = 0); h.o = noisy("new"); say("after"); return h.o.n() + 39;',
		["destroy:old", "after", "destroy:new"],
	),
	"through_a_reference": (
		'var o: Named = noisy("old"); replace(o); say("after"); return o.n() + 37;',
		["destroy:old", "after", "destroy:deref"],
	),
	"array_element": (
		'var xs: Array<Named> = []; val first: Named = noisy("old"); xs.push(move first); xs[0] = noisy("new"); say("after"); val r = &xs[0]; return r.n() + 39;',
		["destroy:old", "after", "destroy:new"],
	),
	"loop": (
		'var o: Named = noisy("0"); var i = 0; while i < 3 { o = noisy("loop"); say("next"); i = i + 1; } say("end"); return o.n() + 38;',
		["destroy:0", "next", "destroy:loop", "next", "destroy:loop", "next", "end", "destroy:loop"],
	),
	"loop_local": (
		'var i = 0; var sum = 0; while i < 2 { var o = plain(); o = noisy("in"); sum = sum + o.n(); i = i + 1; } say("end"); return sum + 38;',
		["destroy:in", "destroy:in", "end"],
	),
	"one_branch": (
		'var o: Named = noisy("old"); if o.n() == 3 { o = noisy("then"); } else { say("else"); } say("after"); return o.n() + 38;',
		["destroy:old", "after", "destroy:then"],
	),
	"after_a_move": (
		'var o: Named = noisy("old"); val w = move o; o = noisy("new"); say("after"); return o.n() + w.n() + 36;',
		["after", "destroy:old", "destroy:new"],
	),
	"captured": (
		'var o: Named = noisy("old"); (| | captures(&mut o) => { o = noisy("new"); return 0; })(); say("after"); return o.n() + 39;',
		["destroy:old", "after", "destroy:new"],
	),
	"variant": ('var o = plain(); o = Either::Text(s = text("a", "b")); return o.n() + 40;', []),
	"match_value": ('var o = plain(); val c = 1; o = match c { 1 => { noisy("ab") }, default => { noisy("c") } }; return o.n() + 40;', ["destroy:ab"]),
	"copied_name": ("var o = plain(); val r = Row(n = 2); o = copy r; return o.n() + r.n() + 38;", []),
	"generic_interface": ('var o: Gen<Int> = Row(n = 1); o = Owns(s = text("a", "b")); return o.g(40);', []),
	"parent_interface": (
		'var o: Named = noisy("old"); val w: Wide = Loud(tag = "new"); o = move w; say("after"); return o.n() + 39;',
		["destroy:old", "after", "destroy:new"],
	),
	"callback_place": (
		"var h = Handler(f = |x: Int| => { return x; }); h.f = inc; val a = h.f.call(1); val k = 38; h.f = |x: Int| captures(copy k) => { return x + k; }; return h.f.call(a) + 2;",
		[],
	),
	"holder_replaced": (
		'var h = Slot(o = noisy("old"), k = 0); h = Slot(o = noisy("new"), k = 1); say("after"); return h.o.n() + 38 + h.k;',
		["destroy:old", "after", "destroy:new"],
	),
	"holder_after_a_partial_path_move": (
		'var h = Slot(o = noisy("old"), k = 1); if h.k == 1 { val gone = move h; say("moved"); } h = Slot(o = noisy("new"), k = 1); say("after"); return h.o.n() + 39;',
		["moved", "destroy:old", "after", "destroy:new"],
	),
	"moved_on_one_path": (
		'var o: Named = noisy("old"); if o.n() == 3 { val gone = move o; say("moved"); } o = noisy("new"); say("after"); return o.n() + 39;',
		["moved", "destroy:old", "after", "destroy:new"],
	),
	"parameter": ('val a: Named = noisy("old"); return take(move a);', ["destroy:old", "after", "destroy:new"]),
	"returned": ('val a: Named = noisy("old"); val r = swap(move a); say("after"); return r.n() + 39;', ["destroy:old", "after", "destroy:new"]),
	"caught": (
		'var o: Named = noisy("old"); try { o = fails(1); } catch e { say("caught"); } say("after"); return o.n() + 39;',
		["caught", "after", "destroy:old"],
	),
	"callback_environment": (
		'val a = noisy("a"); val b = noisy("bb"); var f: core.Callback0<Int> = | | captures(move a) => { return a.tag.byte_length(); }; f = | | captures(move b) => { return b.tag.byte_length(); }; say("after"); return f.call() + 40;',
		["destroy:a", "after", "destroy:bb"],
	),
	"declaration": ('var o: Named = noisy("decl"); say("after"); return o.n() + 38;', ["after", "destroy:decl"]),
	"interface_value": (
		'var o: Named = noisy("old"); val w: Named = noisy("new"); o = move w; say("after"); return o.n() + 39;',
		["destroy:old", "after", "destroy:new"],
	),
}


def compile_program(tmp_path: Path, source: str) -> Path:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(stdlib_root() or ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert res.returncode == 0, f"{res.stdout[-2000:]}\n---\n{res.stderr[-2000:]}"
	return out_bin


def case_program(names: list[str]) -> str:
	"""One program that runs each case; a case that does not return 42 makes the exit code its position."""
	fns = "".join(HELPERS.get(name, "") + f"\nfn run_{name}() nothrow -> Int {{ {CASES[name][0]} }}\n" for name in names)
	calls = "".join(f'\tconsole.println("case:{name}");\n\tif run_{name}() != 42 {{ return {pos}; }}\n' for pos, name in enumerate(names, 1))
	return f"{PRELUDE}{fns}pub fn main() nothrow -> Int {{\n{calls}\treturn 42;\n}}\n"


# The cases named in the bug report have a program each; the others share one, as a compile takes most of a minute.
_ALONE = ["string_field", "array_field", "destructor", "field", "loop"]
_GROUPS = [[name] for name in _ALONE] + [["declaration"], ["interface_value"], [name for name in CASES if name not in (*_ALONE, "declaration", "interface_value")]]


@pytest.mark.parametrize("names", _GROUPS, ids=["string_field", "array_field", "destructor", "field", "loop", "declaration", "interface_value", "other_places_and_values"])
def test_assignment_converts_to_the_interface(tmp_path: Path, names: list[str]) -> None:
	out_bin = compile_program(tmp_path, case_program(names))
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(60))
	expected = [line for name in names for line in (f"case:{name}", *CASES[name][1])]
	assert [line for line in run.stdout.splitlines() if line] == expected
	assert run.returncode == 42, run.stderr[:500]


def test_values_that_do_not_fit_are_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""One error for each statement, by the checker: nothing below may reach the lowering."""
	bodies = [
		("no_impl", "var o = plain(); o = Tk(n = 1);", "'Tk' does not implement interface 'Named'"),
		("no_impl_scalar", "var o = plain(); o = 5;", "'Int' does not implement interface 'Named'"),
		("no_impl_field", "var h = Slot(o = Row(n = 1), k = 0); h.o = Tk(n = 1);", "'Tk' does not implement interface 'Named'"),
		("to_concrete", "var r = Row(n = 1); r = plain();", "assignment type 'Named' does not match declared type 'Row'"),
		("declared_from_a_reference", "val w = Owns(s = \"x\"); val o: Named = &w;", "'Ref<Owns>' does not implement interface 'Named'"),
		("declared_from_a_function", "val o: Named = inc;", "'Fn(Int) nothrow -> Int' does not implement interface 'Named'"),
		("other_interface", "var o = plain(); val g: Gen<Int> = Row(n = 1); o = move g;", "assignment type 'Gen<Int>' does not match declared type 'Named'"),
	]
	src = tmp_path / "main.drift"
	src.write_text(PRELUDE + "".join(f"fn bad_{name}() nothrow -> Void {{ {body} }}\n" for name, body, _msg in bodies) + "pub fn main() nothrow -> Int { return 0; }\n", encoding="utf-8")
	rc = driftc_main([str(src), "--stdlib-root", str(stdlib_root() or ROOT / "stdlib"), "--dev", "--json"])
	errors = [d["message"] for d in json.loads(capsys.readouterr().out)["diagnostics"] if d["severity"] == "error"]
	assert rc != 0
	assert errors == [message for _name, _body, message in bodies]


def test_borrowing_value_cannot_be_stored_through_an_interface_field(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The recorded conversion also shows the assignment to the rule on interface values that hold a reference (spec 6.9)."""
	src = tmp_path / "main.drift"
	src.write_text(PRELUDE + """
pub struct Sees { pub r: &Row }
implement Named for Sees { pub fn n(self: &Sees) nothrow -> Int { return self.r.n; } }
pub fn main() nothrow -> Int { val row = Row(n = 1); var h = Slot(o = Row(n = 1), k = 0); h.o = Sees(r = &row); return h.o.n(); }
""", encoding="utf-8")
	rc = driftc_main([str(src), "--stdlib-root", str(stdlib_root() or ROOT / "stdlib"), "--dev", "--json"])
	errors = [d["message"] for d in json.loads(capsys.readouterr().out)["diagnostics"] if d["severity"] == "error"]
	assert rc != 0
	assert len(errors) == 1 and errors[0].startswith("interface value 'Named' made from 'Sees' leaves the scope it is made in"), errors
