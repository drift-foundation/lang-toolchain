# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A callback that stays local keeps what its lambda borrows borrowed up to its last use (spec §1.3, §22.2.1, §22.3).

`val cb = core.callback0(| | nothrow => d.s.byte_length());` borrows `d.s`.  The borrow checker took no loan for it, so
`eat(move d)` before `cb.call()` compiled, and the call read the emptied value ("String tombstone observed").  The same
held for a write to, or a `&mut` borrow of, what the callback borrows, for a lambda that writes what it captures, and for
a callback created after the move.  A callback is now a holder of loans like a reference: moves, conflicting writes and
conflicting borrows are rejected while it is used later, and allowed after its last use.

A callback that captures a reference (`val p = &d;`, then `peek(p)` in the lambda) holds the loan of `p` in the same way.
A `&mut` reference that the lambda uses is moved into the callback, which empties `p`: `*p = 3` afterwards, also after the
last use of the callback, compiled to a store through a null pointer.  It is a use after move, as `*p += 3` was.
"""
from __future__ import annotations

import fcntl
import os
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_borrowcheck_lambda_bodies import _PRE, _assert_each_site_rejected, _compile, _errors, _fn

_HELPERS = {
	"run": "fn run(f: core.Callback0<Int>) nothrow -> Int { return f.call(); }",
	"run_with": "fn run_with(f: core.Callback0<Int>, n: Int) nothrow -> Int { return f.call() * 10 + n; }",
	"size": "fn size(s: &String) nothrow -> Int { return s.byte_length(); }",
	"get": "fn get(p: &Int) nothrow -> Int { return *p; }",
	"first": "fn first(xs: &Array<Int>) nothrow -> Int { return xs[0]; }",
	"put": "fn put(d: &mut D, n: Int) nothrow -> Int { d.n = n; return n; }",
	"eat_text": "fn eat_text(s: String) nothrow -> Int { return s.byte_length(); }",
	"star_then_write": "fn star_then_write(p: &mut Int) nothrow -> Int { val k = (| | nothrow => *p)(); *p = 3; return k; }",
	"write_then_star": "fn write_then_star(p: &mut Int) nothrow -> Int { *p = 3; val g = core.callback0(| | nothrow => *p); return g.call(); }",
	"write_in_callback": "fn write_in_callback(p: &mut Int) nothrow -> Int { val g = core.callback0(| | nothrow => { *p = 5; return 5; }); val k = g.call(); return k; }",
	"write_in_loop": "fn write_in_loop(p: &mut Int) nothrow -> Int { var i = 0; while i < 9 { *p = i; if i == 2 { return run(| | => *p); } i = i + 1; } return i; }",
	"write_field_and_whole": "fn write_field_and_whole(p: &mut D) nothrow -> Int { p.n = 2; val k = p.n; *p = mk(6); p.n = p.n + 1; return k; }",
	"host": "implement S { pub fn run_with(self: &S, f: core.Callback0<Int>, n: Int) nothrow -> Int { return f.call() * 10 + n + self.n; } }",
}

_MOVE = "cannot move 'd' while borrowed"
_GONE = "cannot borrow from moved or uninitialized 'd'"
_WRITE = "cannot write to '{}' while it is borrowed"
_MUT = "cannot take mutable borrow while borrow active on '{}'"
_READ = "cannot read '{}' while it is mutably borrowed"
_SHARED = "cannot take shared borrow while mutable borrow active on '{}'"
_MOVED_P = "use after move of 'p'"
_LEN = "core.callback0(| | nothrow => d.s.byte_length())"

# case -> (body, message of the one expected error).
_REJECTED: dict[str, tuple[str, str]] = {
	# Moved between the creation of the callback and a call of it.
	"moved_method_call_on_a_field": (f"val d = mk(4); val cb = {_LEN}; val a = eat(move d); return a * 10 + cb.call();", _MOVE),
	"moved_method_call_on_the_value": ("val d = \"aa\" + \"bb\"; val cb = core.callback0(| | nothrow => d.byte_length()); val a = eat_text(move d); return a * 10 + cb.call();", _MOVE),
	"moved_passed_to_a_reference_parameter": ("val d = mk(4); val cb = core.callback0(| | nothrow => peek(d)); val a = eat(move d); return a * 10 + cb.call();", _MOVE),
	"moved_field_passed_to_a_reference_parameter": ("val d = mk(4); val cb = core.callback0(| | nothrow => size(d.s)); val a = eat(move d); return a * 10 + cb.call();", _MOVE),
	"moved_borrowed_in_the_body": ("val d = mk(4); val cb = core.callback0(| | nothrow => { val p = &d; return p.n; }); val a = eat(move d); return a * 10 + cb.call();", _MOVE),
	"moved_with_a_throwing_callback": ("val d = mk(4); val cb = core.callback_throw0(| | => thr(d.s.byte_length())); val a = eat(move d); return a * 10 + (try cb.call() catch { 9 });", _MOVE),
	"moved_with_a_callback_slot": ("val d = mk(4); val cb: core.Callback0<Int> = | | nothrow => d.s.byte_length(); val a = eat(move d); return a * 10 + cb.call();", _MOVE),
	"moved_with_parameters": ("val d = mk(4); val cb = core.callback2(|x: Int, y: Int| nothrow => d.s.byte_length() + x + y); val a = eat(move d); return a * 10 + cb.call(1, 2);", _MOVE),
	"moved_then_passed_on": (f"val d = mk(4); val cb = {_LEN}; val a = eat(move d); return a * 10 + run(move cb);", _MOVE),
	"moved_between_two_calls": (f"val d = mk(4); val cb = {_LEN}; val k = cb.call(); val a = eat(move d); return a * 10 + k + cb.call();", _MOVE),
	"moved_on_one_path": (f"val d = mk(4); val cb = {_LEN}; var a = 0; if yes(cb.call()) {{ a = eat(move d); }} return a * 10 + cb.call();", _MOVE),
	"moved_and_called_in_a_catch_arm": (f"val d = mk(4); val cb = {_LEN}; var a = 0; try {{ a = eat(move d); a = a + thr(6); }} catch {{ a = a + cb.call(); }} return a;", _MOVE),
	"moved_in_a_match_arm": (f"return match mki() {{ Some(k) => {{ val d = mk(4); val cb = {_LEN}; val a = eat(move d); a * k + cb.call() }}, None => {{ 9 }} }};", _MOVE),
	"moved_while_never_called": (f"val d = mk(4); val cb = {_LEN}; return eat(move d);", _MOVE),
	# Moved while the callback is an operand of the same call.
	"moved_by_a_later_argument": (f"val d = mk(4); val cb = {_LEN}; return run_with(move cb, eat(move d));", _MOVE),
	"moved_beside_a_callback_made_in_the_call": (f"val d = mk(4); return run_with({_LEN}, eat(move d));", _MOVE),
	"moved_beside_a_lambda_that_is_boxed": ("val d = mk(4); return run_with(| | => d.s.byte_length(), eat(move d));", _MOVE),
	"moved_beside_a_lambda_given_to_a_method": ("val d = mk(4); val h = S(n = 0); return h.run_with(| | => d.s.byte_length(), eat(move d));", _MOVE),
	"moved_in_the_argument_of_the_call_in_place": ("val d = mk(4); return core.callback1(|k: Int| nothrow => d.s.byte_length() + k).call(eat(move d));", _MOVE),
	# Created after the move.
	"created_after_the_move": (f"val d = mk(4); val a = eat(move d); val cb = {_LEN}; return a * 10 + cb.call();", _GONE),
	"created_after_the_move_on_one_path": (f"val d = mk(4); var a = 0; if yes(d.n) {{ a = eat(move d); }} val cb = {_LEN}; return a * 10 + cb.call();", _GONE),
	"created_and_called_after_the_move": (f"val d = mk(4); val a = eat(move d); return a * 10 + {_LEN}.call();", _GONE),
	"created_while_mutably_borrowed": (f"var d = mk(4); val r = &mut d; val cb = {_LEN}; val a = put(r, 2); return a * 10 + cb.call();", _SHARED.format("d")),
	# Written, or borrowed `&mut`, while the callback borrows it.
	"assigned": ("var c = 1; val cb = core.callback0(| | nothrow => get(c)); c = 2; return cb.call();", _WRITE.format("c")),
	"assigned_owner": (f"var d = mk(4); val cb = {_LEN}; d = mk(2); return cb.call();", _WRITE.format("d")),
	"assigned_field": (f"var d = mk(4); val cb = {_LEN}; d.s = \"x\" + \"y\"; return cb.call();", _WRITE.format("d")),
	"augmented": ("var c = 1; val cb = core.callback0(| | nothrow => get(c)); c += 2; return cb.call();", _WRITE.format("c")),
	"array_assigned": ("var xs = mka(); val cb = core.callback0(| | nothrow => first(xs)); xs = [7]; return cb.call();", _WRITE.format("xs")),
	"array_grown": ("var xs = mka(); val cb = core.callback0(| | nothrow => first(xs)); xs.push(7); return cb.call();", _MUT.format("xs")),
	"borrowed_by_a_mut_parameter": ("var xs = mka(); val cb = core.callback0(| | nothrow => first(xs)); val n = grow(xs); return n * 10 + cb.call();", _MUT.format("xs")),
	"mut_borrow_bound": (f"var d = mk(4); val cb = {_LEN}; val r = &mut d; val a = put(r, 2); return a * 10 + cb.call();", _MUT.format("d")),
	# The callback writes what it captured: it holds an exclusive borrow.
	"read_beside_a_writing_callback": ("var c = 1; val cb = core.callback0(| | nothrow => { c = c + 1; return c; }); val k = c; return k * 10 + cb.call();", _READ.format("c")),
	"written_beside_a_writing_callback": ("var c = 1; val cb = core.callback0(| | nothrow => { c = c + 1; return c; }); c = 5; return cb.call();", _WRITE.format("c")),
	"borrowed_beside_a_writing_callback": ("var xs = mka(); val cb = core.callback0(| | nothrow => { return grow(xs); }); val r = &xs[0]; val k = cb.call(); return *r + k;", _SHARED.format("xs")),
	"two_writing_callbacks": ("var c = 1; val f = core.callback0(| | nothrow => { c = c + 1; return c; }); val g = core.callback0(| | nothrow => { c = c + 2; return c; }); return f.call() * 10 + g.call();", _MUT.format("c")),
	# The callback captured a reference by value: it is used after the last use of the reference itself.
	"moved_behind_a_captured_reference": ("val d = mk(4); val p = &d; val cb = core.callback0(| | nothrow => peek(p)); val a = eat(move d); return a * 10 + cb.call();", _MOVE),
	"moved_behind_a_copied_reference": ("val d = mk(4); val p = &d; val cb = core.callback0(| | captures(copy p) nothrow => peek(p)); val a = eat(move d); return a * 10 + cb.call();", _MOVE),
	"written_behind_a_captured_reference": ("var c = 1; val p = &c; val cb = core.callback0(| | nothrow => *p); c = 2; return cb.call();", _WRITE.format("c")),
	"read_behind_a_moved_exclusive_reference": ("var c = 1; val p = &mut c; val cb = core.callback0(| | captures(move p) nothrow => { *p = 7; return *p; }); val k = c; return k * 10 + cb.call();", _READ.format("c")),
}

# Inside the body of another lambda, which is checked when it is lowered.
_REJECTED_IN_BODY: dict[str, tuple[str, str]] = {
	"in_a_boxed_body": (f"val f = core.callback0(| | nothrow => {{ val d = mk(4); val cb = {_LEN}; val a = eat(move d); return a * 10 + cb.call(); }}); return f.call();", _MOVE),
	"in_an_immediate_body": (f"return (| | nothrow => {{ val d = mk(4); val cb = {_LEN}; val a = eat(move d); return a * 10 + cb.call(); }})();", _MOVE),
	"captured_by_the_outer_lambda": (f"val d = mk(4); val f = core.callback0(| | captures(move d) nothrow => {{ val cb = {_LEN}; val a = eat(move d); return a * 10 + cb.call(); }}); return f.call();", _MOVE),
	"written_capture_of_an_immediate_lambda": ("var c = 1; return (| | nothrow => { val cb = core.callback0(| | nothrow => get(c)); c = 2; return cb.call(); })();", _WRITE.format("c")),
}


@pytest.mark.parametrize("cases", [_REJECTED, _REJECTED_IN_BODY], ids=["in_function", "in_lambda_body"])
def test_a_use_that_conflicts_with_a_live_callback_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str], cases: dict[str, tuple[str, str]]) -> None:
	sites = {case: (_fn(f"case_{case}", body), message) for case, (body, message) in cases.items()}
	sites["in_generic_function"] = (f"fn in_generic_function<T>(t: T) nothrow -> Int {{ val d = mk(4); val cb = {_LEN}; val a = eat(move d); return a * 10 + cb.call(); }}", _MOVE)
	if cases is _REJECTED_IN_BODY:
		del sites["in_generic_function"]
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {**_HELPERS, **{site: code for site, (code, _message) in sites.items()}})
	helper_errors = [error for name in _HELPERS for error in by_site.pop(name)]
	assert {site: [e["message"] for e in errors] for site, errors in by_site.items()} == {site: [message] for site, (_code, message) in sites.items()}
	_assert_each_site_rejected(rc, by_site, elsewhere + helper_errors, sites)


# A write through a `&mut` reference that a boxed lambda took: site -> (one-line declaration, message of the one expected error).
_REJECTED_WRITES_THROUGH_A_TAKEN_REFERENCE: dict[str, tuple[str, str]] = {
	"parameter_live": ("fn parameter_live(p: &mut Int) nothrow -> Int { val g = core.callback0(| | nothrow => *p); *p = 3; return g.call(); }", _MOVED_P),
	"parameter_after_the_last_call": ("fn parameter_after_the_last_call(p: &mut Int) nothrow -> Int { val g = core.callback0(| | nothrow => *p); val k = g.call(); *p = 3; return k; }", _MOVED_P),
	"parameter_after_passing_the_lambda": ("fn parameter_after_passing_the_lambda(p: &mut Int) nothrow -> Int { val k = run(| | => *p); *p = 3; return k; }", _MOVED_P),
	"parameter_in_the_assigned_value": ("fn parameter_in_the_assigned_value(p: &mut Int) nothrow -> Int { *p = run(| | => *p); return 0; }", _MOVED_P),
	"parameter_whole_value": ("fn parameter_whole_value(p: &mut D) nothrow -> Int { val g = core.callback0(| | nothrow => peek(p)); *p = mk(3); return g.call(); }", _MOVED_P),
	"parameter_field": ("fn parameter_field(p: &mut D) nothrow -> Int { val g = core.callback0(| | nothrow => peek(p)); p.n = 3; return g.call(); }", _MOVED_P),
	"parameter_field_after_the_last_call": ("fn parameter_field_after_the_last_call(p: &mut D) nothrow -> Int { val g = core.callback0(| | nothrow => peek(p)); val k = g.call(); p.n = 3; return k; }", _MOVED_P),
	"parameter_element": ("fn parameter_element(p: &mut Array<Int>) nothrow -> Int { val g = core.callback0(| | nothrow => first(p)); p[0] = 3; return g.call(); }", _MOVED_P),
	"parameter_on_one_path": ("fn parameter_on_one_path(p: &mut Int, n: Int) nothrow -> Int { var k = 0; if yes(n) { k = run(| | => *p); } *p = 3; return k; }", _MOVED_P),
	"local_live": (_fn("local_live", "var c = 1; val p = &mut c; val g = core.callback0(| | nothrow => *p); *p = 3; return g.call();"), _MOVED_P),
	"local_after_the_last_call": (_fn("local_after_the_last_call", "var c = 1; val p = &mut c; val g = core.callback0(| | nothrow => *p); val k = g.call(); *p = 3; return k;"), _MOVED_P),
	"local_after_passing_the_lambda": (_fn("local_after_passing_the_lambda", "var c = 1; val p = &mut c; val k = run(| | => *p); *p = 3; return k;"), _MOVED_P),
	"local_field": (_fn("local_field", "var d = mk(4); val p = &mut d; val g = core.callback0(| | nothrow => peek(p)); p.n = 3; return g.call();"), _MOVED_P),
	# An earlier write through the reference does not hide the move.
	"written_before_and_after": ("fn written_before_and_after(p: &mut Int) nothrow -> Int { *p = 1; val k = run(| | => *p); *p = 3; return k; }", _MOVED_P),
	"written_before_and_read_after": ("fn written_before_and_read_after(p: &mut Int) nothrow -> Int { *p = 1; val k = run(| | => *p); return k + *p; }", _MOVED_P),
	"field_written_before_and_read_after": ("fn field_written_before_and_read_after(p: &mut D) nothrow -> Int { p.n = 1; val k = run(| | => peek(p)); return k + p.n; }", _MOVED_P),
	"added_to_before_and_after": ("fn added_to_before_and_after(p: &mut Int) nothrow -> Int { *p += 1; val k = run(| | => *p); *p += 1; return k; }", _MOVED_P),
}


def test_a_write_through_a_reference_that_a_callback_took_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	sites = _REJECTED_WRITES_THROUGH_A_TAKEN_REFERENCE
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {**_HELPERS, **{site: code for site, (code, _message) in sites.items()}})
	helper_errors = [error for name in _HELPERS for error in by_site.pop(name)]
	assert {site: [e["message"] for e in errors] for site, errors in by_site.items()} == {site: [message] for site, (_code, message) in sites.items()}
	_assert_each_site_rejected(rc, by_site, elsewhere + helper_errors, sites)


# Valid: case -> (body of the case function, exit code, times `destroy` is printed).
_ACCEPTED: dict[str, tuple[str, int, int]] = {
	"moved_after_the_last_call": (f"val d = mk(4); val cb = {_LEN}; val k = cb.call() + cb.call(); return k * 10 + eat(move d);", 84, 1),
	"moved_after_the_callback_was_passed_on": (f"val d = mk(4); val cb = {_LEN}; val k = run(move cb); return k * 10 + eat(move d);", 44, 1),
	"moved_after_a_call_in_place": (f"val d = mk(4); val k = {_LEN}.call(); return k * 10 + eat(move d);", 44, 1),
	"moved_after_the_last_call_on_each_path": (f"val d = mk(4); val cb = {_LEN}; if yes(d.n) {{ val k = cb.call(); return k * 10 + eat(move d); }} return cb.call();", 44, 1),
	"moved_after_the_loop": (f"val d = mk(4); var t = 0; var i = 0; while i < 3 {{ val cb = {_LEN}; t = t + cb.call(); i = i + 1; }} return t * 10 + eat(move d);", 124, 1),
	"moved_and_assigned_again": (f"var d = mk(4); val a = eat(move d); d = mk(2); val cb = {_LEN}; return a * 10 + cb.call();", 44, 2),
	"read_and_borrowed_beside_it": (f"val d = mk(4); val cb = {_LEN}; val r = &d; val k = peek(r) + d.n; return k * 10 + cb.call();", 84, 1),
	"two_callbacks_borrow_one_value": (f"val d = mk(4); val f = {_LEN}; val g = core.callback0(| | nothrow => peek(d)); return f.call() * 10 + g.call();", 44, 1),
	"field_written_beside_a_borrow_of_another": (f"var d = mk(4); val cb = {_LEN}; d.n = 2; val k = cb.call(); return k * 10 + d.n;", 42, 1),
	"written_after_the_last_call": ("var c = 1; val cb = core.callback0(| | nothrow => get(c)); val k = cb.call(); c = 2; return k * 10 + c;", 12, 0),
	"grown_after_the_last_call": ("var xs = mka(); val cb = core.callback0(| | nothrow => first(xs)); val k = cb.call(); return k + grow(xs);", 45, 0),
	"written_each_round_before_the_callback": ("var c = 0; var t = 0; while c < 3 { c = c + 1; val cb = core.callback0(| | nothrow => get(c)); t = t * 10 + cb.call(); } return t;", 123, 0),
	"writing_callback": ("var c = 1; val cb = core.callback0(| | nothrow => { c = c + 1; return c; }); val k = cb.call() * 10 + cb.call(); return k + c;", 26, 0),
	"writing_callbacks_one_after_the_other": ("var c = 1; val f = core.callback0(| | nothrow => { c = c + 1; return c; }); val a = f.call(); val g = core.callback0(| | nothrow => { c = c + 2; return c; }); val b = g.call(); return a * 10 + b;", 24, 0),
	"writing_callback_passed_to_a_call": ("var c = 1; val k = run(| | => { c = c + 1; return c; }); return k * 10 + c;", 22, 0),
	"writing_callback_grows_an_array": ("var xs = mka(); val cb = core.callback0(| | nothrow => { return grow(xs); }); val a = cb.call(); val b = cb.call(); return a * 10 + b + xs.len;", 50, 0),
	"writing_callback_in_a_lambda_body": ("var c = 1; val k = (| | nothrow => { val cb = core.callback0(| | nothrow => { c = c + 1; return c; }); val a = cb.call(); return a + cb.call(); })(); return k * 10 + c;", 53, 0),
	"captured_reference_then_moved": ("val d = mk(4); val p = &d; val cb = core.callback0(| | nothrow => peek(p)); val k = cb.call(); return k * 10 + eat(move d);", 44, 1),
	"captured_exclusive_reference_then_read": ("var c = 1; val p = &mut c; val cb = core.callback0(| | captures(move p) nothrow => { *p = 7; return *p; }); val k = cb.call(); return k * 10 + c;", 77, 0),
	"parameter_behind_a_reference": ("val d = mk(4); val k = with_d(d, |q: &D| => { val cb = core.callback0(| | nothrow => size(q.s)); return cb.call() + q.n; }); return k * 10 + eat(move d);", 84, 1),
	"reference_written_after_an_immediate_lambda": ("var c = 1; val k = star_then_write(c); return k * 10 + c;", 13, 0),
	"reference_written_before_the_callback_takes_it": ("var c = 1; val k = write_then_star(c); return k * 10 + c;", 33, 0),
	"reference_written_by_the_callback": ("var c = 1; val k = write_in_callback(c); return k * 10 + c;", 55, 0),
	"reference_written_in_a_loop_until_the_callback_takes_it": ("var c = 1; val k = write_in_loop(c); return k * 10 + c;", 22, 0),
	"field_and_whole_written_through_a_reference": ("var d = mk(4); val k = write_field_and_whole(d); return k * 10 + d.n;", 27, 2),
	"reference_bound_again_after_the_callback_took_it": ("var c = 1; var e = 2; var p = &mut c; val k = run(| | captures(move p) => *p); p = &mut e; *p = 5; return k * 10 + e;", 15, 0),
	"value_owned_by_the_callback": ("val d = mk(4); val cb = core.callback0(| | captures(move d) nothrow => d.s.byte_length()); return cb.call();", 4, 1),
	"value_moved_out_of_scope_of_an_underscore_name": (f"val d = mk(4); val _cb = {_LEN}; return eat(move d);", 4, 1),
}


def accepted_source() -> str:
	"""One program with every accepted case; case number i (from 1) runs when the program gets i - 1 arguments."""
	functions = "".join(f"fn case_{name}() nothrow -> Int {{ {body} }}\n" for name, (body, _exit_code, _destroys) in _ACCEPTED.items())
	picks = "".join(f"\tif argv.len == {i} {{ return case_{name}(); }}\n" for i, name in enumerate(_ACCEPTED, start=1))
	helpers = "\n".join(_HELPERS.values())
	return f"{_PRE}{helpers}\n{functions}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 99;\n}}\n"


@pytest.fixture(scope="session")
def accepted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""The program with every accepted case, compiled once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "local_callback_borrow_loans"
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
def test_a_use_after_the_last_use_of_the_callback_compiles_and_runs(accepted_bin: Path, case: str) -> None:
	_body, exit_code, destroys = _ACCEPTED[case]
	run = subprocess.run([str(accepted_bin), *["x"] * list(_ACCEPTED).index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), run.stderr
