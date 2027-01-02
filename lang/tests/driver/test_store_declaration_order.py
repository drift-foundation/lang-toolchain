# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Everything that a value with a destructor reaches must outlive the value.

The locals of a scope are destroyed in reverse order of declaration (language
specification, 4.12). When that happens only destructors still run in the
scope. A reference to a local that is stored in a local declared before it is
therefore an error exactly when a destructor can read it: the destructor of
the variable written to, or of an earlier one that reaches it through other
locals (`lang/driftc/stage1/ref_origins.py`). Each rejected program below read
a dead value in a destructor before the rule existed.

Also here: the other ways a destructor could read a referent that was gone (a
value that holds a reference to itself, a temporary that outlives the block
its referent is in, a guard that holds a raw pointer to its stack), and stores
that the body of a lambda makes between two variables it captured.

The valid programs are compiled, linked and run.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

_PRELUDE = """\
module main;
import std.core as core;
import std.runtime as rt;
import std.concurrent as conc;
import std.containers as containers;

pub struct Guard { pub a: &Array<Int> }
implement core.Destructible for Guard { pub fn destroy(var self: Guard) nothrow -> Void { val n = self.a[0]; if n == 12345 { return; } } }
pub struct Far { pub r: & &Array<Int> }
implement core.Destructible for Far { pub fn destroy(var self: Far) nothrow -> Void { val p = *self.r; val n = p[0]; if n == 12345 { return; } } }
pub error Failed { n: Int }
pub struct Row { pub n: Int }
pub struct Plain { pub a: &Array<Int> }
pub struct Whole { pub arr: Array<Int>, pub g: Guard }
interface Speaker { fn speak(self: &Self) nothrow -> Int; }
implement Speaker for Guard { pub fn speak(self: &Guard) nothrow -> Int { return self.a[0]; } }

fn mk(n: Int) nothrow -> Array<Int> { return [n, 1, 2]; }
fn first(a: &Array<Int>) nothrow -> &Array<Int> { return a; }
fn keep(o: &Array<Int>, g: &Guard) nothrow -> &Array<Int> { if g.a[0] == 12345 { return o; } return o; }
fn put(g: &mut Guard, b: &Array<Int>) nothrow -> Void { g.a = b; }
"""

_FAR2 = """
pub struct Far2 { pub r: & & &Array<Int> }
implement core.Destructible for Far2 { pub fn destroy(var self: Far2) nothrow -> Void { val q = *self.r; val p = *q; val n = p[0]; if n == 12345 { return; } } }
"""
_KEEP = """
pub struct Keep<T> { pub v: T }
implement<T> core.Destructible for Keep<T> { pub fn destroy(var self: Keep<T>) nothrow -> Void { return; } }
"""
_HOLDER = """
interface Holder { fn n(self: &Self) nothrow -> Int; }
implement Holder for Far { pub fn n(self: &Far) nothrow -> Int { return 1; } }
"""
_CALLS = """
pub struct Calls { pub r: & &Array<Int>, pub f: Fn(& &Array<Int>) nothrow -> Void }
fn look(r: & &Array<Int>) nothrow -> Void { val p = *r; if p[0] == 12345 { return; } }
implement core.Destructible for Calls { pub fn destroy(var self: Calls) nothrow -> Void { val f = self.f; f(self.r); } }
"""
_PAIR = """
pub struct Pair { pub n: Int, pub f: Far }
fn pair(r: & &Array<Int>) nothrow -> Pair { return Pair(n = 42, f = Far(r = r)); }
"""

_TK = """
pub struct Tk { pub n: Int }
implement core.Destructible for Tk { pub fn destroy(var self: Tk) nothrow -> Void { return; } }
pub struct St { pub s: rt.ScopedStack<Tk> }
"""
_POINT_AT = """
fn point_at(o: &mut Optional<rt.ScopeGuard<Tk>>, t: &mut rt.ScopedStack<Tk>) nothrow -> Void { *o = Optional::Some(t.push(Tk(n = 5))); }
"""
_NAMED = """
interface Named { fn n(self: &Self) nothrow -> Int; }
pub struct Holds { pub g: rt.ScopeGuard<Tk> }
implement Named for Holds { pub fn n(self: &Holds) nothrow -> Int { return 1; } }
implement Named for Row { pub fn n(self: &Row) nothrow -> Int { return 1; } }
fn wrap(var g: rt.ScopeGuard<Tk>) nothrow -> Named { val x = Holds(g = move g); return move x; }
fn plain() nothrow -> Named { val x = Row(n = 1); return move x; }
"""
_VIEW = """
pub struct Rows { pub xs: Array<Int> }
implement Rows { pub fn view(self: &Rows) nothrow -> &Array<Int> { return &self.xs; } }
"""


def _store(name: str, target: str) -> str:
	return f"cannot store a reference to {name} in '{target}': {name} does not live as long as '{target}'"


def _param(name: str, target: str) -> str:
	return f"cannot store a reference to {name} through parameter '{target}': {name} does not outlive the call"


def _through(name: str, target: str, holder: str) -> str:
	return f"cannot store a reference to {name} in '{target}': {holder} has a destructor that can read it through '{target}', and {name} does not live as long as {holder}"


_ITSELF = "cannot store a reference to 's' in 's': 's' has a destructor that can read the reference, and it runs after the value has left its place"
_TEMP = "this temporary holds a reference to 'a', which does not live as long as the temporary, and has a destructor that can read it"

# (body, message, text the span starts at)
_REJECTED: dict[str, tuple[str, str, str]] = {
	"field": ("""
pub fn main() nothrow -> Int { val a = [9]; var g = Guard(a = &a); val b = [42, 1, 2]; g.a = &b; return 42; }
""", _store("'b'", "g"), "g.a = &b"),
	"whole_value": ("""
pub fn main() nothrow -> Int { val a = [9]; var g = Guard(a = &a); val b = [42, 1, 2]; g = Guard(a = &b); return 42; }
""", _store("'b'", "g"), "g = Guard(a = &b)"),
	"temporary": ("""
pub fn main() nothrow -> Int { val a = [9]; var g = Guard(a = &a); g.a = &mk(42); return 42; }
""", _store("a temporary", "g"), "g.a = &mk"),
	"through_a_callee": ("""
pub fn main() nothrow -> Int { val a = [9]; var g = Guard(a = &a); val b = [42, 1, 2]; put(g, b); return 42; }
""", _store("'b'", "g"), "(g, b); return 42"),
	"behind_an_interface": ("""
pub fn main() nothrow -> Int { val a = [9]; var s: Speaker = Guard(a = &a); val b = [42, 1, 2]; s = Guard(a = &b); return 42; }
""", _store("'b'", "s"), "s = Guard(a = &b)"),
	# The holder has no destructor; a value declared between the two reaches it and has one.
	"through_a_plain_reference": ("""
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val f = Far(r = &r); val b = [42, 1, 2]; r = &b; return 42; }
""", _through("'b'", "r", "'f'"), "r = &b"),
	"through_two_references": (_FAR2 + """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; var s = &r; val g = Far2(r = &s); val b = [42, 1, 2]; r = &b; return 42; }
""", _through("'b'", "r", "'g'"), "r = &b"),
	"holder_inside_an_optional": ("""
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val o = Optional::Some(Far(r = &r)); val b = [42, 1, 2]; r = &b; return 42; }
""", _through("'b'", "r", "'o'"), "r = &b"),
	"holder_is_a_generic_struct": (_KEEP + """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val k = Keep<type Far>(v = Far(r = &r)); val b = [42, 1, 2]; r = &b; return 42; }
""", _through("'b'", "r", "'k'"), "r = &b"),
	"holder_is_an_interface_value": (_HOLDER + """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val h: Holder = Far(r = &r); val b = [42, 1, 2]; r = &b; return 42; }
""", _through("'b'", "r", "'h'"), "r = &b"),
	"guard_that_calls_a_function_with_the_reference": (_CALLS + """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val d = Calls(r = &r, f = look); val b = [42, 1, 2]; r = &b; return 42; }
""", _through("'b'", "r", "'d'"), "r = &b"),
	"temporary_holder": ("""
fn one(f: &Far) nothrow -> Int { return 1; }
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val n = one(Far(r = &r)); val b = [42, 1, 2]; r = &b; return 41 + n; }
""", _through("'b'", "r", "a temporary"), "r = &b"),
	"temporary_holder_whose_field_is_read": (_PAIR + """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val n = pair(r).n; val b = [42, 1, 2]; r = &b; return n; }
""", _through("'b'", "r", "a temporary"), "r = &b"),
	"exit_by_throw": ("""
fn f(x: Int) -> Int { val a = [9]; var g = Guard(a = &a); val b = [42, 1, 2]; g.a = &b; if x == 1 { throw Failed(n = 1); } return 1; }
pub fn main() nothrow -> Int { return try f(1) catch { 42 }; }
""", _store("'b'", "g"), "g.a = &b"),
	"exit_by_throw_through_a_plain_reference": ("""
fn f(x: Int) -> Int { val a = [9]; var r = &a; val g = Far(r = &r); val b = [42, 1, 2]; r = &b; if x == 1 { throw Failed(n = 1); } return 1; }
pub fn main() nothrow -> Int { return try f(1) catch { 42 }; }
""", _through("'b'", "r", "'g'"), "r = &b"),
	"exit_by_early_return": ("""
fn f(x: Int) nothrow -> Int { val a = [9]; var r = &a; val g = Far(r = &r); val b = [42, 1, 2]; r = &b; if x == 1 { return r[0]; } return 1; }
pub fn main() nothrow -> Int { return f(1); }
""", _through("'b'", "r", "'g'"), "r = &b"),
	"exit_by_break": ("""
pub fn main() nothrow -> Int { val a = [9]; var i = 0; while i < 2 { var g = Guard(a = &a); val b = [42, 1, 2]; g.a = &b; i = i + 1; if i == 1 { break; } } return 42; }
""", _store("'b'", "g"), "g.a = &b"),
	"exit_by_continue": ("""
pub fn main() nothrow -> Int { val a = [9]; var i = 0; while i < 2 { i = i + 1; var r = &a; val g = Far(r = &r); val b = [42, 1, 2]; r = &b; if i == 1 { continue; } } return 42; }
""", _through("'b'", "r", "'g'"), "r = &b"),
	"lambda_stores_into_a_reference_that_a_holder_reaches": ("""
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val f = Far(r = &r); val b = [42, 1, 2]; val _ = (| | captures(&mut r, &b) nothrow => { r = &b; return 0; })(); return 42; }
""", _through("'b'", "r", "'f'"), "(); return 42; }"),
	"value_refers_to_itself_through_a_reference": ("""
pub struct WholeFar { pub arr: Array<Int>, pub f: Far }
pub fn main() nothrow -> Int { val a = [9]; var r = &a; var s = WholeFar(arr = [42, 1, 2], f = Far(r = &r)); r = &s.arr; return 42; }
""", _ITSELF.replace("in 's'", "in 'r'"), "r = &s.arr"),
	# The guard holds a raw pointer to the stack and pops it when it is destroyed.
	"scope_guard_declared_before_its_stack": ("""
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<String>> = Optional::None(); var s = rt.scoped_stack<type String>(); o = Optional::Some(s.push("x")); return 42; }
""", _store("'s'", "o"), "o = Optional::Some(s"),
	"scope_guard_re_pointed_at_a_later_stack": ("""
pub fn main() nothrow -> Int { var s = rt.scoped_stack<type String>(); var g = s.push("a"); var t = rt.scoped_stack<type String>(); g = t.push("x"); return 42; }
""", _store("'t'", "g"), "g = t.push"),
	"scope_guard_outside_the_scope_of_its_stack": ("""
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<String>> = Optional::None(); if true { var s = rt.scoped_stack<type String>(); o = Optional::Some(s.push("x")); } return 42; }
""", _store("'s'", "o"), "o = Optional::Some(s"),
	# The stack is a part of a local, or the guard goes where the type of the variable is not `ScopeGuard`.
	"scope_guard_of_a_stack_in_a_later_struct": (_TK + """
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); var t = St(s = rt.scoped_stack<type Tk>()); o = Optional::Some(t.s.push(Tk(n = 5))); return 42; }
""", _store("'t'", "o"), "o = Optional::Some(t"),
	"scope_guard_of_a_stack_in_a_struct_of_an_inner_scope": (_TK + """
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); if true { var t = St(s = rt.scoped_stack<type Tk>()); o = Optional::Some(t.s.push(Tk(n = 5))); } return 42; }
""", _store("'t'", "o"), "o = Optional::Some(t"),
	"scope_guard_of_a_stack_in_a_later_optional": (_TK + """
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); var t = Optional::Some(rt.scoped_stack<type Tk>()); match &mut t { Some(s) => { o = Optional::Some(s.push(Tk(n = 5))); }, None => { } } return 42; }
""", _store("'t'", "o"), "o = Optional::Some(s"),
	"scope_guard_stored_through_a_parameter": (_TK + """
fn round(o: &mut Optional<rt.ScopeGuard<Tk>>) nothrow -> Void { var t = rt.scoped_stack<type Tk>(); *o = Optional::Some(t.push(Tk(n = 5))); }
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); round(o); return 42; }
""", _param("'t'", "o"), "*o = "),
	"scope_guard_stored_in_a_field_of_a_parameter": (_TK + """
pub struct Hd { pub o: Optional<rt.ScopeGuard<Tk>> }
fn round(h: &mut Hd) nothrow -> Void { var t = St(s = rt.scoped_stack<type Tk>()); h.o = Optional::Some(t.s.push(Tk(n = 5))); }
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); var h = Hd(o = move o); round(h); return 42; }
""", _param("'t'", "h"), "h.o = "),
	"scope_guard_stored_by_a_callee": (_TK + _POINT_AT + """
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); var t = rt.scoped_stack<type Tk>(); point_at(o, t); return 42; }
""", _store("'t'", "o"), "(o, t); return"),
	"scope_guard_stored_in_an_earlier_array": (_TK + """
pub fn main() nothrow -> Int { var xs: Array<rt.ScopeGuard<Tk>> = []; var t = rt.scoped_stack<type Tk>(); xs.push(t.push(Tk(n = 5))); return 42; }
""", _store("'t'", "xs"), "(t.push("),
	"scope_guard_stored_in_an_earlier_map": (_TK + """
pub fn main() nothrow -> Int { var m = containers.hash_map<type Int, rt.ScopeGuard<Tk>>(); var t = rt.scoped_stack<type Tk>(); val _ = m.insert(1, t.push(Tk(n = 5))); return 42; }
""", _store("'t'", "m"), "(1, t.push"),
	"scope_guard_behind_an_interface": (_TK + _NAMED + """
pub fn main() nothrow -> Int { var o = plain(); var t = rt.scoped_stack<type Tk>(); o = wrap(t.push(Tk(n = 5))); return 42; }
""", _store("'t'", "o"), "o = wrap"),
	"scope_guard_behind_an_interface_stored_through_a_parameter": (_TK + _NAMED + """
fn round(o: &mut Named) nothrow -> Void { var t = rt.scoped_stack<type Tk>(); *o = wrap(t.push(Tk(n = 5))); }
pub fn main() nothrow -> Int { var o = plain(); round(o); return 42; }
""", _param("'t'", "o"), "*o = wrap"),
	"scope_guard_stored_by_a_lambda": (_TK + """
pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); var t = rt.scoped_stack<type Tk>(); val _ = (| | captures(&mut o, &mut t) nothrow => { o = Optional::Some(t.push(Tk(n = 5))); return 0; })(); return 42; }
""", _store("'t'", "o"), "(); return 42; }"),
	"scope_guard_of_a_stack_the_lambda_captured_by_value": (_TK + """
pub fn main() nothrow -> Int { var t = rt.scoped_stack<type Tk>(); var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); val _ = (| | captures(&mut o, move t) nothrow => { o = Optional::Some(t.push(Tk(n = 5))); return 0; })(); return 42; }
""", _store("'t'", "o"), "o = Optional::Some(t"),
	"lambda_stores_what_a_method_of_a_captured_variable_returns": (_VIEW + """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; if a[0] == 9 { val b = Rows(xs = [42, 1, 2]); val _ = (| | captures(&mut r, &b) nothrow => { r = b.view(); return 0; })(); } val c = [7, 7, 7]; return r[0] + c[0] - 7; }
""", _store("'b'", "r"), "(); } val c"),
	"parameter_and_later_parameter": ("""
fn f(var g: Guard, b: Array<Int>) nothrow -> Void { g.a = &b; }
pub fn main() nothrow -> Int { val a = [9]; f(Guard(a = &a), [42, 1, 2]); return 42; }
""", _store("'b'", "g"), "g.a = &b"),
	"parameter_and_local": ("""
fn f(var g: Guard) nothrow -> Void { val b = [42, 1, 2]; g.a = &b; }
pub fn main() nothrow -> Int { val a = [9]; f(Guard(a = &a)); return 42; }
""", _store("'b'", "g"), "g.a = &b"),
	"match_binder_and_local_of_the_arm": ("""
pub fn main() nothrow -> Int { val a = [9]; val o: Optional<Guard> = Optional::Some(Guard(a = &a)); match move o { Some(var g) => { val b = [42, 1, 2]; g.a = &b; }, None => { } } return 42; }
""", _store("'b'", "g"), "g.a = &b"),
	"inner_scope": ("""
pub fn main() nothrow -> Int { val a = [9]; if a[0] == 9 { var g = Guard(a = &a); val b = [42, 1, 2]; g.a = &b; } return 42; }
""", _store("'b'", "g"), "g.a = &b"),
	"lambda_stores_a_later_captured_variable": ("""
pub fn main() nothrow -> Int { val a = [9]; var g = Guard(a = &a); val b = [42, 1, 2]; val _ = (| | captures(&mut g, &b) nothrow => { g.a = &b; return 0; })(); return 42; }
""", _store("'b'", "g"), "(); return 42; }"),
	"lambda_stores_a_captured_variable_of_an_inner_scope": ("""
pub fn main() nothrow -> Int { val a = [9]; var r = &a; if a[0] == 9 { val b = [42, 1, 2]; val _ = (| | captures(&mut r, &b) nothrow => { r = &b; return 0; })(); } val c = [7, 7, 7]; return r[0] + c[0] - 7; }
""", _store("'b'", "r"), "(); } val c"),
	"lambda_stores_a_variable_it_captured_by_value": ("""
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; if a[0] == 9 { val _ = (| | captures(&mut r, move b) nothrow => { r = &b; return 0; })(); } val c = [7, 7, 7]; return r[0] + c[0] - 7; }
""", _store("'b'", "r"), "r = &b"),
	"value_refers_to_itself": ("""
pub fn main() nothrow -> Int { val a = [9]; var s = Whole(arr = [42, 1, 2], g = Guard(a = &a)); s.g.a = &s.arr; return 42; }
""", _ITSELF, "s.g.a = &s.arr"),
	"catch_value_temporary_with_destructor": ("""
fn boom(o: &Array<Int>) -> &Array<Int> { if o[0] == 42 { throw Failed(n = 1); } return o; }
pub fn main() nothrow -> Int { val o = [42]; val g = try boom(o) catch { val a = mk(7); keep(o, Guard(a = &a)) }; return g[0]; }
""", _TEMP, "(a = &a)) }"),
}


def _driver(tmp_path: Path, body: str, *flags: str) -> tuple[subprocess.CompletedProcess[str], str]:
	source = _PRELUDE + body
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	std = stdlib_root() or (ROOT / "stdlib")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(std), str(src), *flags],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	return cp, source


def _assert_rejected(tmp_path: Path, body: str, message: str, marker: str, *flags: str, also: str = "") -> None:
	cp, source = _driver(tmp_path, body, *flags, "--json")
	assert cp.stdout.strip(), f"no JSON output; stderr:\n{cp.stderr[-1500:]}"
	errors = [d for d in json.loads(cp.stdout).get("diagnostics", []) if d.get("severity") == "error"]
	assert source.count(marker) == 1, f"marker {marker!r} must occur exactly once"
	offset = source.index(marker)
	line = source.count("\n", 0, offset) + 1
	column = offset - source.rfind("\n", 0, offset)
	found = [(d["message"], d["line"], d["column"]) for d in errors]
	if also:
		# A guard holds a reference to its stack: the rule of the container that keeps it reports too.
		assert sorted(found, key=lambda d: d[0] != message) == [(message, line, column), *[d for d in found if d[0].startswith(also)]] and len(found) == 2, found
		return
	assert found == [(message, line, column)]


# Cases where the container's own rule on borrowed elements reports as well.
_ALSO_REPORTED = {
	"scope_guard_stored_in_an_earlier_array": "owning Array cannot contain borrowed aggregate element type",
	"scope_guard_stored_in_an_earlier_map": "borrowed aggregate argument cannot flow through retaining parameter",
}


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_reference_to_what_is_destroyed_first_is_rejected(tmp_path: Path, name: str) -> None:
	body, message, marker = _REJECTED[name]
	_assert_rejected(tmp_path, body, message, marker, "--test-build-only", also=_ALSO_REPORTED.get(name, ""))


def test_reference_to_what_is_destroyed_first_is_rejected_by_a_compile(tmp_path: Path) -> None:
	body, message, marker = _REJECTED["field"]
	out_bin = tmp_path / "bin"
	_assert_rejected(tmp_path, body, message, marker, "--entry", "main::main", "-o", str(out_bin))
	assert not out_bin.exists()


def test_unsafe_value_temporary_with_destructor_is_rejected(tmp_path: Path) -> None:
	_assert_rejected(tmp_path, """
pub fn main() nothrow -> Int { val o = [42]; val g = unsafe { val a = mk(7); keep(o, Guard(a = &a)) }; return g[0]; }
""", _TEMP, "(a = &a)) }", "--allow-unsafe", "--test-build-only")


def test_guard_whose_callback_captures_a_reference_by_borrow_is_rejected(tmp_path: Path) -> None:
	"""A callback cannot keep a borrowed capture at all; the destructor rule reports the later store as well."""
	cp, _source = _driver(tmp_path, """
pub struct Defer { pub f: core.Callback0<Void> }
implement core.Destructible for Defer { pub fn destroy(var self: Defer) nothrow -> Void { self.f.call(); } }
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val d = Defer(f = core.callback0(| | captures(&r) nothrow => { val p = r; if p[0] == 12345 { return; } })); val b = [42, 1, 2]; r = &b; return 42; }
""", "--test-build-only", "--json")
	messages = [d["message"] for d in json.loads(cp.stdout).get("diagnostics", []) if d.get("severity") == "error"]
	assert messages == [
		"closures with borrowed captures are non-escaping in v0; only immediate invocation or proven non-retaining params are supported",
		_through("'b'", "r", "'d'"),
	]


_GENERIC = """
trait Maker { fn make(x: &Self, h: &Array<Int>) nothrow -> Self; }
implement Maker for Guard { pub fn make(x: &Guard, h: &Array<Int>) nothrow -> Guard { return Guard(a = h); } }
implement Maker for Int { pub fn make(x: &Int, h: &Array<Int>) nothrow -> Int { return *x + h[0]; } }
fn remake<T>(x: &T, y: &T) nothrow -> Int require T is Maker { var v = Maker::make(x, [1]); val h = [40]; v = Maker::make(y, h); return 0; }
"""


def test_generic_function_is_judged_by_its_type_argument(tmp_path: Path) -> None:
	"""Only the call knows whether the value of type-variable type holds a reference."""
	keeps = "the called generic function keeps a reference to a local of its own longer than that local when a type argument holds a reference, as one does at this call (MVP escape rule)"
	_assert_rejected(tmp_path, _GENERIC + """
pub fn main() nothrow -> Int { val a = [9]; val g = Guard(a = &a); val h = Guard(a = &a); return remake<type Guard>(g, h); }
""", keeps, "<type Guard>(g, h)", "--test-build-only")


# Valid programs; each exits with 42.
_VALID: dict[str, str] = {
	"referent_declared_first": """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var g = Guard(a = &a); g.a = &b; return g.a[0]; }
""",
	"referent_declared_first_whole_value_and_callee": """
pub fn main() nothrow -> Int { val a = [9]; val b = [40, 1, 2]; val c = [2, 1, 2]; var g = Guard(a = &a); g = Guard(a = &b); val n = g.a[0]; put(g, c); return n + g.a[0]; }
""",
	"referent_in_an_outer_scope": """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var n = 0; if a[0] == 9 { var g = Guard(a = &a); g.a = &b; n = g.a[0]; } return n; }
""",
	"reference_without_destructor": """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; val p = Plain(a = r); r = &b; return r[0] + p.a[0] - 9; }
""",
	# Nothing reads the reference after the array is gone.
	"no_destructor": """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val b = [42, 1, 2]; r = &b; return r[0]; }
""",
	"no_destructor_through_another_holder": """
pub struct PlainFar { pub r: & &Array<Int> }
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val p = PlainFar(r = &r); val b = [42, 1, 2]; r = &b; val q = *p.r; return q[0]; }
""",
	"no_destructor_exit_by_break": """
pub fn main() nothrow -> Int { val a = [9]; var n = 0; while true { var r = &a; val b = [42, 1, 2]; r = &b; n = r[0]; if n == 42 { break; } } return n; }
""",
	"lambda_stores_a_later_captured_variable_without_destructor": """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val b = [42, 1, 2]; val _ = (| | captures(&mut r, &b) nothrow => { r = &b; return 0; })(); return r[0]; }
""",
	# The guard copied the reference before it was re-pointed.
	"holder_made_from_a_reference_that_is_re_pointed_later": """
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val g = Guard(a = r); val b = [42, 1, 2]; r = &b; return r[0] + g.a[0] - 9; }
""",
	"holder_moved_into_a_call": """
fn eat(f: Far) nothrow -> Int { val p = *f.r; return p[0] + 33; }
pub fn main() nothrow -> Int { val a = [9]; var r = &a; val n = eat(Far(r = &r)); val b = [42, 1, 2]; r = &b; return n; }
""",
	# The rejected shapes with the referent declared first.
	"through_a_plain_reference_referent_first": """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; val f = Far(r = &r); r = &b; return r[0]; }
""",
	"through_two_references_referent_first": _FAR2 + """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; var s = &r; val g = Far2(r = &s); r = &b; return r[0]; }
""",
	"generic_struct_referent_first": _KEEP + """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; val k = Keep<type Far>(v = Far(r = &r)); r = &b; return r[0]; }
""",
	"interface_value_referent_first": _HOLDER + """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; val h: Holder = Far(r = &r); r = &b; return r[0]; }
""",
	"guard_that_calls_a_function_referent_first": _CALLS + """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; val d = Calls(r = &r, f = look); r = &b; return r[0]; }
""",
	"temporary_holder_referent_first": _PAIR + """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; val n = pair(r).n; r = &b; return n; }
""",
	"temporary_with_destructor_whose_field_is_the_value_of_a_catch_arm": """
pub struct Half { pub n: Int, pub g: Guard }
fn half(a: &Array<Int>) nothrow -> Half { return Half(n = 42, g = Guard(a = a)); }
fn boom(o: &Array<Int>) -> Int { if o[0] == 42 { throw Failed(n = 1); } return 1; }
pub fn main() nothrow -> Int { val o = [42]; return try boom(o) catch { val a = mk(7); half(a).n }; }
""",
	"exit_by_throw_referent_first": """
fn f(x: Int) -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; val g = Far(r = &r); r = &b; if x == 1 { throw Failed(n = 1); } return 1; }
pub fn main() nothrow -> Int { return try f(1) catch { 42 }; }
""",
	"exit_by_early_return_referent_first": """
fn f(x: Int) nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var r = &a; val g = Far(r = &r); r = &b; if x == 1 { return r[0]; } return 1; }
pub fn main() nothrow -> Int { return f(1); }
""",
	"scope_guard_declared_after_its_stack": """
pub fn main() nothrow -> Int { var s = rt.scoped_stack<type String>(); var o: Optional<rt.ScopeGuard<String>> = Optional::None(); o = Optional::Some(s.push("x")); match o { Some(g) => { return g.depth() + 41; }, None => { return 1; } } }
""",
	"scope_guard_of_a_stack_in_an_earlier_struct": _TK + """
pub fn main() nothrow -> Int { var t = St(s = rt.scoped_stack<type Tk>()); var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); o = Optional::Some(t.s.push(Tk(n = 5))); match o { Some(g) => { return g.depth() + 41; }, None => { return 1; } } }
""",
	"scope_guard_stored_by_a_callee_in_a_later_variable": _TK + _POINT_AT + """
pub fn main() nothrow -> Int { var t = rt.scoped_stack<type Tk>(); var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); point_at(o, t); return t.depth() + 41; }
""",
	# `wrap` returns an interface value made from a guard, which holds a reference to its stack (spec 6.9): not here.
	"scope_guard_behind_an_interface_declared_after_its_stack": _TK + _NAMED.replace("fn wrap(var g: rt.ScopeGuard<Tk>) nothrow -> Named { val x = Holds(g = move g); return move x; }\n", "") + """
pub fn main() nothrow -> Int { var t = rt.scoped_stack<type Tk>(); var o: Named = Holds(g = t.push(Tk(n = 5))); return t.depth() + 41; }
""",
	"scope_guard_stored_by_a_lambda_in_a_later_variable": _TK + """
pub fn main() nothrow -> Int { var t = rt.scoped_stack<type Tk>(); var o: Optional<rt.ScopeGuard<Tk>> = Optional::None(); val _ = (| | captures(&mut o, &mut t) nothrow => { o = Optional::Some(t.push(Tk(n = 5))); return 0; })(); return t.depth() + 41; }
""",
	"lambda_stores_what_a_method_of_an_earlier_captured_variable_returns": _VIEW + """
pub fn main() nothrow -> Int { val a = [9]; val b = Rows(xs = [42, 1, 2]); var r = &a; val _ = (| | captures(&mut r, &b) nothrow => { r = b.view(); return 0; })(); return r[0]; }
""",
	# The callback keeps its own handle; no destructor in it reads `a`, `s` only makes guards part of the program.
	"callback_made_from_a_handle_declared_later": """
pub struct Bag { pub n: Int }
fn one() nothrow -> core.Callback0<Int> { return core.callback0(| | nothrow => { return 1; }); }
fn hold(a: core.Arc<conc.Mutex<Bag>>) nothrow -> core.Callback0<Int> { return core.callback0(| | captures(move a) nothrow => { return 42; }); }
pub fn main() nothrow -> Int { var c = one(); val s = rt.scoped_stack<type Int>(); val a = core.arc(conc.mutex(Bag(n = 1))); c = hold(a.clone()); return c.call(); }
""",
	"parameter_declared_before_its_holder": """
fn f(b: Array<Int>, var g: Guard) nothrow -> Int { g.a = &b; return g.a[0]; }
pub fn main() nothrow -> Int { val a = [9]; return f([42, 1, 2], Guard(a = &a)); }
""",
	"temporary_of_the_initializer": """
pub fn main() nothrow -> Int { val g = Guard(a = first(mk(42))); return g.a[0]; }
""",
	"lambda_stores_an_earlier_captured_variable": """
pub fn main() nothrow -> Int { val a = [9]; val b = [42, 1, 2]; var g = Guard(a = &a); val _ = (| | captures(&mut g, &b) nothrow => { g.a = &b; return 0; })(); return g.a[0]; }
""",
	"catch_value_temporary_refers_to_an_outer_local": """
fn boom(o: &Array<Int>) -> &Array<Int> { if o[0] == 42 { throw Failed(n = 1); } return o; }
pub fn main() nothrow -> Int { val o = [42]; val a = mk(7); val g = try boom(o) catch { keep(o, Guard(a = &a)) }; return g[0]; }
""",
	"temporary_without_destructor_in_a_catch_value": """
fn boom(o: &Array<Int>) -> &Array<Int> { if o[0] == 42 { throw Failed(n = 1); } return o; }
fn same(o: &Array<Int>, p: &Plain) nothrow -> &Array<Int> { if p.a[0] == 12345 { return o; } return o; }
pub fn main() nothrow -> Int { val o = [42]; val g = try boom(o) catch { val a = mk(7); same(o, Plain(a = &a)) }; return g[0]; }
""",
	"loop_re_points_a_reference_declared_after_the_array": """
pub fn main() nothrow -> Int { val xs = [Row(n = 1), Row(n = 42), Row(n = 3)]; var best = &xs[0]; for x in xs { val n = x.n; if n > best.n { best = x; } } return best.n; }
""",
	"generic_function_with_a_type_that_holds_no_reference": _GENERIC + """
pub fn main() nothrow -> Int { val n = 1; val m = 2; return remake<type Int>(n, m) + 42; }
""",
}


@pytest.mark.parametrize("name", sorted(_VALID))
def test_reference_to_what_is_destroyed_later_compiles_and_runs(tmp_path: Path, name: str) -> None:
	out_bin = tmp_path / "bin"
	cp, _source = _driver(tmp_path, _VALID[name], "--entry", "main::main", "-o", str(out_bin))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42
