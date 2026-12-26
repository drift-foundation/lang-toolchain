# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Lambda bodies are borrow-checked (spec §1.3, §4.13, §22.2).

The borrow checker treats a lambda as opaque inside the function that builds it; the body was checked nowhere.  Use
after move and write-while-borrowed in a body compiled, and ran: a destructor ran twice, freed memory was read.  Every
body is now checked when it is type-checked as a function of its own, right before it is lowered: boxed callbacks,
immediately invoked lambdas, lambdas nested in either, and lambdas stored as function pointers.  What the lambda
captured starts initialised; a place captured `&` or `&mut` cannot be moved out of.

A by-value `match` in the body of an immediately invoked lambda consumes its scrutinee, so an implicit capture of it is
by move (spec §22.2.1); before, it was by borrow and the value was destroyed by the lambda and by its owner.

The check runs during lowering, so these tests emit IR (`--test-build-only` alone stops before lambda bodies are
lowered).  Each group of rejected sites shares one compile; a site is one line, matched by its diagnostic's line.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;
struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
error Boom { n: Int }
struct P { pub a: Int, pub b: String, pub xs: Array<Int> }
struct S { n: Int }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn mka() nothrow -> Array<Int> { return [41, 2, 3]; }
fn mko() nothrow -> Optional<D> { return Optional::Some(mk(3)); }
fn mki() nothrow -> Optional<Int> { return Optional::Some(4); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn eat_arc(a: conc.Arc<Int>) nothrow -> Int { return *a.get(); }
fn peek(d: &D) nothrow -> Int { return d.n; }
fn peek_o(o: &Optional<D>) nothrow -> Int { match o { Some(d) => { return d.n; }, None => { return 0; } } }
fn bump(x: &mut Int) nothrow -> Void { *x = *x + 1; }
fn grow(xs: &mut Array<Int>) nothrow -> Int { xs.push(9); return xs.len; }
fn two(a: &mut Int, b: &mut Int) nothrow -> Int { *a = 1; *b = 2; return *a; }
fn both(a: Int, b: D) nothrow -> Int { return a * 10 + b.n; }
fn yes(n: Int) nothrow -> Bool { return n > 0; }
fn thr(n: Int) throws -> Int { if n > 5 { throw Boom(n = n); } return n; }
fn apg<F>(f: F) nothrow -> Int require F is core.Fn1<Int, Int> { return f.call(1); }
fn with_d(d: &D, body: core.Callback1<&D, Int>) nothrow -> Int { return body.call(d); }
"""

# A body that moves `d` and then reads it.
_BAD = "val d = mk(1); val a = eat(move d); return a * 10 + d.n;"
_MOVED_D = "use after move of 'd'"


def _fn(site: str, body: str) -> str:
	return f"fn {site}() nothrow -> Int {{ {body} }}"


# site -> (one-line declaration, message of the one expected error).  Each body is the body of a lambda that has captures
# or is boxed or immediately invoked, so it is checked by the first of the two lowering worklists.
_REJECTED_BODIES: dict[str, tuple[str, str]] = {
	# The three shapes of the finding.
	"boxed_borrow_after_move": (_fn("boxed_borrow_after_move", "val cb = core.callback0(| | nothrow => { val d = mk(1); val x = eat(move d); return x * 10 + d.s.byte_length(); }); return cb.call();"), "cannot borrow from moved or uninitialized 'd'"),
	"boxed_write_while_borrowed": (_fn("boxed_write_while_borrowed", "val cb = core.callback0(| | nothrow => { var xs: Array<Int> = [41, 2, 3]; val r = &xs[0]; xs = [7]; return *r + 1; }); return cb.call();"), "cannot write to 'xs' while it is borrowed"),
	"immediate_use_after_move": (_fn("immediate_use_after_move", "return (| | nothrow => { val a = mk(5); val b = move a; return b.n * 10 + a.n; })();"), "use after move of 'a'"),
	# Where the lambda sits.
	"boxed_in_boxed": (_fn("boxed_in_boxed", f"val cb = core.callback0(| | nothrow => {{ val inner = core.callback0(| | nothrow => {{ {_BAD} }}); return inner.call(); }}); return cb.call();"), _MOVED_D),
	"immediate_in_boxed": (_fn("immediate_in_boxed", f"val cb = core.callback0(| | nothrow => {{ return (| | nothrow => {{ {_BAD} }})(); }}); return cb.call();"), _MOVED_D),
	"boxed_in_immediate": (_fn("boxed_in_immediate", f"return (| | nothrow => {{ val cb = core.callback0(| | nothrow => {{ {_BAD} }}); return cb.call(); }})();"), _MOVED_D),
	"immediate_in_immediate": (_fn("immediate_in_immediate", f"return (| | nothrow => {{ return (| | nothrow => {{ {_BAD} }})(); }})();"), _MOVED_D),
	"three_levels": (_fn("three_levels", f"val cb = core.callback0(| | nothrow => {{ return (| | nothrow => {{ val inner = core.callback0(| | nothrow => {{ {_BAD} }}); return inner.call(); }})(); }}); return cb.call();"), _MOVED_D),
	"fn_bounded_argument": (_fn("fn_bounded_argument", "val z = 3; return apg(|k: Int| captures(copy z) nothrow => { val d = mk(k); val a = eat(move d); return a * 10 + d.n + z; });"), _MOVED_D),
	"throwing_callback": (_fn("throwing_callback", f"val cb = core.callback_throw0(| | => {{ {_BAD} }}); return try cb.call() catch {{ 9 }};"), _MOVED_D),
	"spawned": (_fn("spawned", f"var vt = conc.spawn(| | nothrow => {{ {_BAD} }}); match vt.join() {{ Ok(v) => {{ return v; }}, Err(e) => {{ return 1; }} }}"), _MOVED_D),
	"in_method": (f"implement S {{ pub fn go(self: &S) nothrow -> Int {{ val cb = core.callback0(| | nothrow => {{ {_BAD} }}); return cb.call(); }} }}", _MOVED_D),
	"in_generic_function": (f"fn in_generic_function<T>(t: T) nothrow -> Int {{ val cb = core.callback0(| | nothrow => {{ {_BAD} }}); return cb.call(); }}", _MOVED_D),
	# What is moved or borrowed.
	"parameter": (_fn("parameter", "val cb = core.callback1(|d: D| nothrow => { val a = eat(move d); return a * 10 + d.n; }); return cb.call(mk(1));"), _MOVED_D),
	"move_capture_moved_twice": (_fn("move_capture_moved_twice", "val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { val a = eat(move d); val b = eat(move d); return a * 10 + b; }); return cb.call();"), _MOVED_D),
	"move_capture_moved_twice_immediate": (_fn("move_capture_moved_twice_immediate", "val d = mk(1); return (| | captures(move d) nothrow => { val a = eat(move d); return a * 10 + eat(move d); })();"), _MOVED_D),
	"move_capture_moved_twice_in_expression_body": (_fn("move_capture_moved_twice_in_expression_body", "val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => both(eat(move d), move d)); return cb.call();"), _MOVED_D),
	"share_capture_moved_twice": (_fn("share_capture_moved_twice", "val d = conc.arc(4); val cb = core.callback0(| | captures(share d) nothrow => { val a = eat_arc(move d); return a * 10 + eat_arc(move d); }); return cb.call();"), _MOVED_D),
	"implicit_move_capture_moved_twice": (_fn("implicit_move_capture_moved_twice", "val d = mk(1); val cb = core.callback0(| | nothrow => { val a = eat(move d); return a * 10 + eat(move d); }); return cb.call();"), _MOVED_D),
	"moved_into_two_nested_lambdas": (_fn("moved_into_two_nested_lambdas", "val cb = core.callback0(| | nothrow => { val d = mk(1); val c1 = core.callback0(| | captures(move d) nothrow => { return d.n; }); val c2 = core.callback0(| | captures(move d) nothrow => { return d.n; }); return c1.call() * 10 + c2.call(); }); return cb.call();"), _MOVED_D),
	"moved_on_one_branch": (_fn("moved_on_one_branch", "val cb = core.callback1(|k: Int| nothrow => { val d = mk(k); var t = 0; if yes(k) { t = eat(move d); } return t * 10 + d.n; }); return cb.call(1);"), _MOVED_D),
	"moved_in_loop": (_fn("moved_in_loop", "val cb = core.callback0(| | nothrow => { val d = mk(1); var t = 0; var i = 0; while i < 2 { t = t * 10 + eat(move d); i = i + 1; } return t; }); return cb.call();"), _MOVED_D),
	"matched_twice": (_fn("matched_twice", "val cb = core.callback0(| | nothrow => { val o = mko(); var t = 0; match o { Some(d) => { t = d.n; }, None => { t = 7; } } match o { Some(d) => { t = t * 10 + d.n; }, None => { t = t * 10 + 8; } } return t; }); return cb.call();"), "use after move of 'o'"),
	"two_mutable_borrows": (_fn("two_mutable_borrows", "val cb = core.callback0(| | nothrow => { var x = 5; val r = &mut x; val q = &mut x; return two(r, q); }); return cb.call();"), "cannot take mutable borrow while borrow active on 'x'"),
	"move_capture_overwritten_while_borrowed": (_fn("move_capture_overwritten_while_borrowed", "var xs = mka(); val cb = core.callback0(| | captures(move xs) nothrow => { val r = &xs[0]; xs = [7]; return *r + 1; }); return cb.call();"), "cannot write to 'xs' while it is borrowed"),
	"mutable_capture_grown_while_borrowed": (_fn("mutable_capture_grown_while_borrowed", "var xs = mka(); return (| | nothrow => { val r = &xs[0]; xs.push(9); return *r; })();"), "cannot take mutable borrow while borrow active on 'xs'"),
	"mutable_capture_passed_while_borrowed": (_fn("mutable_capture_passed_while_borrowed", "var xs = mka(); return (| | nothrow => { val r = &xs[0]; val n = grow(xs); return *r + n; })();"), "cannot take mutable borrow while borrow active on 'xs'"),
	"moved_while_borrowed": (_fn("moved_while_borrowed", "val cb = core.callback0(| | nothrow => { val d = mk(1); val r = &d; val a = eat(move d); return a + peek(r); }); return cb.call();"), "cannot move 'd' while borrowed"),
	# A place captured `&` or `&mut` belongs to the enclosing function: the body cannot move out of it.
	"mutable_capture_consumed_by_match": (_fn("mutable_capture_consumed_by_match", "var o = mko(); return (| | captures(&mut o) nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })();"), "cannot move 'o': the closure captures it by reference"),
	"shared_capture_consumed_by_match": (_fn("shared_capture_consumed_by_match", "val o = mko(); return (| | captures(&o) nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })();"), "cannot move 'o': the closure captures it by reference"),
}

# Lambdas without captures that become function pointers: the second lowering worklist.  It runs only when the first one
# found no error, hence a compile of their own.
_REJECTED_FUNCTION_POINTERS: dict[str, tuple[str, str]] = {
	"stored": (_fn("stored", f"val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => {{ {_BAD} }}; return f(1);"), _MOVED_D),
	"immediate_in_stored": (_fn("immediate_in_stored", f"val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => {{ return (| | nothrow => {{ {_BAD} }})(); }}; return f(1);"), _MOVED_D),
	"stored_in_stored": (_fn("stored_in_stored", f"val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => {{ val g: Fn(Int) nothrow -> Int = |j: Int| nothrow => {{ {_BAD} }}; return g(k); }}; return f(1);"), _MOVED_D),
	"write_while_borrowed": (_fn("write_while_borrowed", "val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => { var xs = mka(); val r = &xs[0]; xs = [k]; return *r; }; return f(1);"), "cannot write to 'xs' while it is borrowed"),
}

# An immediately invoked lambda whose body consumes `o` by a by-value `match` captures it by move; the enclosing function
# then rejects a later use of `o`.  (Errors of the enclosing function end the build before any body is lowered.)
_REJECTED_OWNER_USES: dict[str, tuple[str, str]] = {
	"matched_again_by_owner": (_fn("matched_again_by_owner", "val o = mko(); val x = (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })(); match o { Some(d) => { return x * 10 + d.n; }, None => { return x * 10 + 8; } }"), "use after move of 'o'"),
	"borrowed_by_owner": (_fn("borrowed_by_owner", "val o = mko(); val x = (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })(); return x * 10 + peek_o(o);"), "cannot borrow from moved or uninitialized 'o'"),
	"matched_in_two_lambdas": (_fn("matched_in_two_lambdas", "val o = mko(); val x = (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })(); return x + (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })();"), "use after move of 'o'"),
	"in_generic_function": ("fn in_generic_function<T>(t: T) nothrow -> Int { val o = mko(); val x = (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })(); return x * 10 + peek_o(o); }", "cannot borrow from moved or uninitialized 'o'"),
}


def _errors(tmp_path: Path, capsys: pytest.CaptureFixture[str], functions: dict[str, str], main_body: str = "return 0;") -> tuple[int, dict[str, list[dict]], list[dict]]:
	"""Compile the one-line declarations together, down to IR; return the exit code, the errors per site and the errors elsewhere."""
	lines = _PRE.splitlines()
	site_by_line: dict[int, str] = {}
	for site, code in functions.items():
		lines.append(code)
		site_by_line[len(lines)] = site
	lines.append(f"pub fn main() nothrow -> Int {{ {main_body} }}")
	src = tmp_path / "main.drift"
	src.write_text("\n".join(lines) + "\n", encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "--emit-ir", str(tmp_path / "main.ll"), "--json"])
	out = capsys.readouterr().out
	by_site: dict[str, list[dict]] = {site: [] for site in functions}
	elsewhere: list[dict] = []
	for diag in json.loads(out)["diagnostics"] if out.strip() else []:
		if diag["severity"] == "error":
			by_site.get(site_by_line.get(diag.get("line"), ""), elsewhere).append(diag)
	return rc, by_site, elsewhere


def _assert_each_site_rejected(rc: int, by_site: dict[str, list[dict]], elsewhere: list[dict], expected: dict[str, tuple[str, str]]) -> None:
	assert rc != 0
	wrong = {site: errs for site, errs in by_site.items() if not errs or any(e["phase"] != "borrowcheck" or e["message"] != expected[site][1] for e in errs)}
	assert not wrong, f"sites without exactly the expected borrow-check error (site -> errors): {wrong}"
	assert not elsewhere, f"errors outside the sites (or without a line): {elsewhere}"


def test_errors_in_lambda_bodies_are_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {site: code for site, (code, _msg) in _REJECTED_BODIES.items()}, main_body="return in_generic_function(1);")
	_assert_each_site_rejected(rc, by_site, elsewhere, _REJECTED_BODIES)


def test_errors_in_function_pointer_lambda_bodies_are_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {site: code for site, (code, _msg) in _REJECTED_FUNCTION_POINTERS.items()})
	_assert_each_site_rejected(rc, by_site, elsewhere, _REJECTED_FUNCTION_POINTERS)


def test_owner_cannot_use_a_value_that_a_lambda_matched_by_value(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {site: code for site, (code, _msg) in _REJECTED_OWNER_USES.items()}, main_body="return in_generic_function(1);")
	assert rc != 0
	wrong = {site: errs for site, errs in by_site.items() if not errs or any(e["phase"] != "borrowcheck" or e["message"] != _REJECTED_OWNER_USES[site][1] for e in errs)}
	assert not wrong, f"sites without the expected borrow-check error (site -> errors): {wrong}"
	assert not elsewhere, f"errors outside the sites (or without a line): {elsewhere}"


def test_an_error_in_a_generic_function_is_reported_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The body is checked once per instantiation of the enclosing function."""
	site = f"fn twice<T>(t: T) nothrow -> Int {{ val cb = core.callback0(| | nothrow => {{ {_BAD} }}); return cb.call(); }}"
	_rc, by_site, elsewhere = _errors(tmp_path, capsys, {"twice": site}, main_body="return twice(1) + twice(true) + twice(\"s\");")
	assert ([(e["code"], e["message"]) for e in by_site["twice"]], elsewhere) == ([("E_USE_AFTER_MOVE", _MOVED_D)], [])


def test_move_out_of_a_borrowed_capture_names_the_capture(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	_rc, by_site, _elsewhere = _errors(tmp_path, capsys, {"site": _REJECTED_BODIES["mutable_capture_consumed_by_match"][0]})
	assert [(e["code"], e["message"]) for e in by_site["site"]] == [("E_MOVE_OF_BORROWED_CAPTURE", "cannot move 'o': the closure captures it by reference")]


# Valid bodies: case -> (body of the case function, exit code, times `destroy` is printed).
# Not here: a value with a destructor that an immediately invoked lambda captures by borrow.  The lambda destroys it too,
# which is a separate defect of lowering.
_ACCEPTED: dict[str, tuple[str, int, int]] = {
	"mutable_capture_written_and_borrowed": ("var x = 1; (| | nothrow => { x = 2; bump(x); })(); return x;", 3, 0),
	"shared_capture_read_and_borrowed": ("val x = 3; return (| | nothrow => { val r = &x; return *r * 10 + x; })();", 33, 0),
	"fields_of_shared_capture": ('val p = P(a = 3, b = "q" + "r", xs = [1, 2]); return (| | nothrow => { return p.a * 10 + p.b.byte_length(); })();', 32, 0),
	"move_capture_borrowed_called_twice": ('val p = P(a = 3, b = "q" + "r", xs = [1, 2]); val cb = core.callback0(| | captures(move p) nothrow => { val r = &p.xs; val s = &p.b; return r.len * 10 + s.byte_length() + p.a; }); return cb.call() + cb.call();', 50, 0),
	"share_capture": ("val a = conc.arc(4); val cb = core.callback0(| | captures(share a) nothrow => { val r = a.get(); return *r + *a.get(); }); return cb.call() + *a.get();", 12, 0),
	"copy_capture_and_moves_in_loop": ("val k = 7; val cb = core.callback1(|y: Int| captures(copy k) nothrow => { var t = k; var i = 0; while i < 3 { val d = mk(i); t = t + eat(move d) + y; i = i + 1; } return t; }); return cb.call(1);", 13, 3),
	"moved_then_assigned": ("val cb = core.callback1(|y: Int| nothrow => { var d = mk(1); val a = eat(move d); d = mk(5); return a * 10 + d.n + y; }); return cb.call(1);", 16, 2),
	"move_capture_matched_by_reference_twice": ("val o = mko(); val cb = core.callback0(| | captures(move o) nothrow => { match &o { Some(d) => { return d.n; }, None => { return 0; } } }); return cb.call() * 10 + cb.call();", 33, 1),
	"local_matched_by_value": ("val cb = core.callback1(|y: Int| nothrow => { val o = mko(); match o { Some(d) => { val e = d.n; return e + y; }, None => { return 0; } } }); return cb.call(1);", 4, 1),
	"try_catch": ("val cb = core.callback1(|y: Int| nothrow => { var t = 0; try { t = thr(y); } catch e { t = 40; } return t + 1; }); return cb.call(9);", 41, 0),
	"move_capture_moved_on_into_nested": ("val d = mk(2); val cb = core.callback0(| | captures(move d) nothrow => { val inner = core.callback0(| | captures(move d) nothrow => { return d.n; }); return inner.call(); }); return cb.call();", 2, 1),
	"reference_parameter_copied_into_nested": ("val cb = core.callback1(|r: &D| nothrow => { return with_d(r, core.callback1(|x: &D| captures(copy r) nothrow => { return x.n * 10 + r.n; })); }); val d = mk(2); return cb.call(&d);", 22, 1),
	"for_loop": ("val cb = core.callback0(| | nothrow => { val xs: Array<Int> = [3, 4]; var t = 0; for x in &xs { t = t + *x; } return t; }); return cb.call();", 7, 0),
	"mutable_borrow_after_the_first_ended": ("val cb = core.callback0(| | nothrow => { var x = 5; val r = &mut x; *r = 6; val q = &mut x; *q = *q + 1; return x; }); return cb.call();", 7, 0),
	"moved_on_the_returning_branch": ("val cb = core.callback1(|y: Int| nothrow => { val d = mk(8); if y > 0 { return eat(move d); } return d.n; }); return cb.call(1);", 8, 1),
	"move_capture_moved_once_immediate": ("val d = mk(6); return (| | captures(move d) nothrow => { return eat(move d); })();", 6, 1),
	"move_capture_moved_once_boxed": ("val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); return cb.call();", 1, 1),
	"reference_parameter": ("val cb = core.callback1(|r: &D| nothrow => { return r.n + peek(r); }); val d = mk(2); return cb.call(&d);", 4, 1),
	"explicit_shared_and_copy_captures_in_nested": ("val cb = core.callback0(| | nothrow => { val x = 3; val w = 4; return (| | captures(&x, copy w) nothrow => { return x + w; })(); }); return cb.call();", 7, 0),
	"explicit_mutable_capture": ("var x = 3; return (| | captures(&mut x) nothrow => { x = x + 1; return 4; })() + x;", 8, 0),
	"implicit_move_capture_read": ("val d = mk(3); val cb = core.callback0(| | nothrow => { return d.n; }); return cb.call();", 3, 1),
	"function_pointer": ("val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => { val d = mk(k); val r = &d; val a = peek(r); return a * 10 + eat(move d); }; return f(2);", 22, 1),
	"move_capture_borrowed_then_grown": ("var xs = mka(); val cb = core.callback0(| | captures(move xs) nothrow => { val r = &xs[0]; val k = *r; xs.push(k); return k + xs.len; }); return cb.call();", 45, 0),
	# A by-value `match` consumes `o`: it moves into the lambda and is destroyed once.
	"matched_by_value_in_immediate": ("val o = mko(); return (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })();", 3, 1),
	"borrowed_then_matched_by_value": ("val o = mko(); return (| | nothrow -> Int => { val k = peek_o(o); match o { Some(d) => { return k * 10 + d.n; }, None => { return 9; } } })();", 33, 1),
	"matched_by_value_in_generic_function": ("return matched_in_generic(1);", 3, 1),
	# Matched on one path only: the lambda still owns `o` and destroys it on the other path.
	"matched_by_value_on_the_path_taken": ("val o = mko(); return (| j: Int | nothrow -> Int => { if j > 0 { match o { Some(d) => { return d.n; }, None => { return 9; } } } return 7; })(1);", 3, 1),
	"matched_by_value_on_the_path_not_taken": ("val o = mko(); return (| j: Int | nothrow -> Int => { if j > 0 { match o { Some(d) => { return d.n; }, None => { return 9; } } } return 7; })(0);", 7, 1),
	# A Copy scrutinee is not consumed: it is still captured by borrow and its owner can use it afterwards.
	"copy_scrutinee_stays_with_owner": ("val o = mki(); val x = (| | nothrow -> Int => { match o { Some(d) => { return d; }, None => { return 9; } } })(); match o { Some(d) => { return x * 10 + d; }, None => { return 8; } }", 44, 0),
}

_ACCEPTED_EXTRA = "fn matched_in_generic<T>(t: T) nothrow -> Int { val o = mko(); return (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })(); }\n"


def accepted_source() -> str:
	"""One program with every accepted case; case number i (from 1) runs when the program gets i - 1 arguments."""
	cases = "".join(f"fn case_{name}() nothrow -> Int {{ {body} }}\n" for name, (body, _rc, _destroys) in _ACCEPTED.items())
	picks = "".join(f"\tif argv.len == {i} {{ return case_{name}(); }}\n" for i, name in enumerate(_ACCEPTED, start=1))
	return f"{_PRE}{_ACCEPTED_EXTRA}{cases}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 99;\n}}\n"


def _compile(src: Path, out_bin: Path, *driftc_args: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", *(driftc_args or ("--stdlib-root", str(ROOT / "stdlib"))), str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


@pytest.fixture(scope="session")
def accepted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""The program with every accepted case, compiled once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "lambda_bodies_accepted"
	work.mkdir(exist_ok=True)
	with open(work / "lock", "w", encoding="utf-8") as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		if not (work / "compiled").exists():
			src = work / "main.drift"
			src.write_text(accepted_source(), encoding="utf-8")
			cp = _compile(src, work / "bin")
			assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[:3000]}"
			(work / "compiled").write_text("", encoding="utf-8")
	return work / "bin"


@pytest.mark.parametrize("case", list(_ACCEPTED))
def test_valid_lambda_body_compiles_and_runs(accepted_bin: Path, case: str) -> None:
	"""Compile-and-run companion: the accepted bodies lower and execute, and every value is destroyed exactly once."""
	_body, exit_code, destroys = _ACCEPTED[case]
	run = subprocess.run([str(accepted_bin), *["x"] * list(_ACCEPTED).index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), run.stderr


_USE_AFTER_MOVE_PROGRAM = """module main;
struct H { pub n: Int }
pub fn main() nothrow -> Int { return (| | nothrow => { val a = H(n = 5); val b = move a; return b.n * 10 + a.n; })(); }
"""

# Valid: the inner callback copies the reference parameter of the outer one and is passed to a parameter that only calls
# it.  That `with_d` keeps nothing is known from its body; a build that loads the stdlib as a package forgot it when it
# type-checked the outer body again.
_NESTED_NON_RETAINING_PROGRAM = """module main;
import std.core as core;
struct D { pub n: Int, pub s: String }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn with_d(d: &D, body: core.Callback1<&D, Int>) nothrow -> Int { return body.call(d); }
fn run_nested() nothrow -> Int { val cb = core.callback1(|r: &D| nothrow => { return with_d(r, core.callback1(|x: &D| captures(copy r) nothrow => { return x.n * 10 + r.n; })); }); val d = mk(2); return cb.call(&d); }
pub fn main() nothrow -> Int { return run_nested(); }
"""


def test_lambda_bodies_are_checked_when_the_stdlib_is_a_package(tmp_path: Path) -> None:
	"""A deployed toolchain loads the stdlib as a signed package, which is another build path in the driver."""
	from lang.tests.driver.pkg_test_helpers import STD_VERSION, _build_signed_stdlib
	pkg_root, trust_path, core_trust_path, empty_stdlib = _build_signed_stdlib(tmp_path)
	pkg_args = ("--stdlib-root", str(empty_stdlib), "--package-root", str(pkg_root), "--dep", f"std@{STD_VERSION}", "--trust-store", str(trust_path), "--dev-core-trust-store", str(core_trust_path), "--target-word-bits", "64")

	bad = tmp_path / "bad.drift"
	bad.write_text(_USE_AFTER_MOVE_PROGRAM, encoding="utf-8")
	cp = _compile(bad, tmp_path / "bad_bin", *pkg_args)
	assert cp.returncode != 0 and "error: use after move of 'a' [E_USE_AFTER_MOVE]" in cp.stderr, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	assert not (tmp_path / "bad_bin").exists()

	good = tmp_path / "good.drift"
	good.write_text(_NESTED_NON_RETAINING_PROGRAM, encoding="utf-8")
	cp = _compile(good, tmp_path / "good_bin", *pkg_args)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	run = subprocess.run([str(tmp_path / "good_bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 22, run.stderr
