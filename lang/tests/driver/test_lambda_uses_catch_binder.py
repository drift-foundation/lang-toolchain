# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A lambda in a `catch` arm captures the binder of the arm like any other binding around it (spec §22.2.1).

`catch Odd(e) { return (| | nothrow => { return e.n; })(); }` was rejected with "unknown name 'e'", and inside another
lambda with "Typed catch field projection is only supported on the immediate catch binder": the binder had no binding
id when captures were discovered, and the body of the lambda did not know the error that the arm catches.

The accepted sites share one compile; a site is a function that returns 0.  `lang/tests/memcheck/test_lambda_uses_catch_binder.py`
runs the same program under Valgrind.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

if TYPE_CHECKING:
	from lang.tests.driver.conftest import StdlibPackage

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
pub error Odd { n: Int, tag: String }
pub error Even { n: Int }
struct Owned { pub n: Int, pub s: String }
fn mk() nothrow -> Array<Int> { var a: Array<Int> = []; a.push(1); return move a; }
fn size(s: &String) nothrow -> Int { return s.byte_length(); }
fn get(p: &Int) nothrow -> Int { return *p; }
fn odd(n: Int) -> Int { if n >= 0 { throw Odd(n = n, tag = "ab" + "cde"); } return n; }
fn even(n: Int) -> Int { if n >= 0 { throw Even(n = n); } return n; }
fn run(f: core.Callback0<Int>) nothrow -> Int { return f.call() + f.call(); }
fn run_with(f: core.Callback0<Int>, n: Int) nothrow -> Int { return f.call() + n; }
fn eat(e: Error) nothrow -> Int { return 1; }
fn run_once(f: core.Callback0<Int>) nothrow -> Int { return f.call(); }
fn show<T>(v: T) nothrow -> Int require T is core.Copy { try { odd(6); } catch Odd(e) { val k = v; return (| | nothrow => { val w = k; return e.n + e.tag.byte_length(); })(); } catch { } return 0; }
fn show_boxed<T>(v: T) nothrow -> Int require T is core.Copy { try { odd(6); } catch Odd(e) { return run(| | => e.n); } catch { } return 0; }
fn branch_in_lambda(n: Int) nothrow -> Int { try { odd(n); } catch Odd(e) { return (| | nothrow => { var r = 0; if e.n > 5 { r = size(e.tag); } return r + size(e.tag); })(); } catch { } return 0; }
fn branch_in_boxed(n: Int) nothrow -> Int { try { odd(n); } catch Odd(e) { return run(| | => { var r = 0; if e.n > 5 { r = size(e.tag); } return r + size(e.tag); }); } catch { } return 0; }
fn branch_with_list(n: Int) nothrow -> Int { try { odd(n); } catch Odd(e) { return (| | captures(move e) nothrow => { var r = 0; if e.n > 5 { r = size(e.tag); } return r + size(e.tag); })(); } catch { } return 0; }
fn branch_in_arm(n: Int) nothrow -> Int { try { odd(n); } catch Odd(e) { var r = 0; if e.n > 5 { r = size(e.tag); } return r + size(e.tag); } catch { } return 0; }
fn branch_in_nested(n: Int) nothrow -> Int { try { odd(n); } catch Odd(e) { return (| | nothrow => { var r = 0; if e.n > 5 { r = size(e.tag); } return r + (| | nothrow => { return size(e.tag); })(); })(); } catch { } return 0; }
fn branch_in_both(n: Int) nothrow -> Int { try { odd(n); } catch Odd(e) { var r = 0; if e.n > 5 { r = size(e.tag); } return r + (| | nothrow => { return size(e.tag); })(); } catch { } return 0; }
fn rethrown_after_boxed() -> Void { try { odd(6); } catch Odd(e) { val f = core.callback0(| | => e.n); val k = f.call(); if k == 6 { rethrow; } } }
fn moved_or_rethrown(n: Int) -> Int { try { odd(n); } catch Odd(e) { if e.n > 5 { return run(| | captures(move e) => e.n); } rethrow; } return 0; }
fn rethrown_in_a_loop() -> Int { var r = 0; for x in [1, 2, 3] { try { odd(*x); } catch Odd(e) { val k = size(e.tag); try { if *x > 1 { rethrow; } r += k; } catch Odd(g) { r += g.n; } } } return r; }
fn some_callback() nothrow -> core.Callback0<Int> { return core.callback0(| | => 7); }
fn call3(f: core.Callback3<Int, Int, Int, Int>) nothrow -> Int { return f.call(1, 2, 3); }
fn keep0(f: core.Callback0<Int>) nothrow -> core.Callback0<Int> { return move f; }
fn keep3(f: core.Callback3<Int, Int, Int, Int>) nothrow -> core.Callback3<Int, Int, Int, Int> { return move f; }
fn keep_throw3(f: core.CallbackThrow3<Int, Int, Int, Int>) nothrow -> core.CallbackThrow3<Int, Int, Int, Int> { return move f; }
struct Host { pub n: Int }
implement Host {
	pub fn call3(self: &Host, f: core.Callback3<Int, Int, Int, Int>) nothrow -> Int { return self.n + f.call(1, 2, 3); }
	pub fn keep0(self: &Host, f: core.Callback0<Int>) nothrow -> core.Callback0<Int> { return move f; }
	pub fn keep3(self: &Host, f: core.Callback3<Int, Int, Int, Int>) nothrow -> core.Callback3<Int, Int, Int, Int> { return move f; }
}
fn rethrown() -> Void { try { odd(6); } catch Odd(e) { val k = (| | nothrow => { return e.n; })(); if k == 6 { rethrow; } } }
fn thrown_again() -> Void { try { odd(6); } catch Odd(e) { (| | captures(move e) => { if e.n == 6 { throw move e; } })(); } }
fn thrown_as_even() -> Void { try { odd(6); } catch Odd(e) { (| | => { if e.n > 0 { throw Even(n = e.n); } })(); } }
"""


def _in(body: str, head: str = "| | nothrow") -> str:
	"""`body` in an immediately called lambda."""
	return f"({head} => {{ {body} }})()"


def _arm(body: str, pattern: str = "Odd(e)") -> str:
	"""A site whose `body` is the arm of a `try` statement that caught `Odd(n = 6, tag = "abcde")`."""
	return f"try {{ odd(6); }} catch {pattern} {{ {body} }}{' catch { }' if '(' in pattern else ''} return 1;"


# site -> body
_ACCEPTED: dict[str, str] = {
	"field": _arm(f"return {_in('return e.n;')} - 6;"),
	"field_as_expression_body": _arm("return (| | nothrow => e.n)() - 6;"),
	"two_fields": _arm(f"return {_in('return e.n + e.tag.byte_length();')} - 11;"),
	"string_field": _arm(f"val t = {_in('return e.tag;')}; return t.byte_length() - 5;"),
	"borrowed_field": _arm(f"return {_in('return size(e.tag) + get(e.n);')} - 11;"),
	"borrowed_field_written": _arm(f"return {_in('val p = &e.tag; return p.byte_length();')} - 5;"),
	"with_another_capture": _arm(f"return {_in('ys.push(e.n); return ys[1] + b;')} - 11;"),
	"in_f_string": _arm(f"val t = {_in('return f' + chr(34) + '{e.n}-{e.tag}' + chr(34) + ';')}; return t.byte_length() - 7;"),
	"envelope": _arm(f"return {_in('return e.encode_compact().byte_length();')} - e.encode_compact().byte_length();"),
	"two_lambdas": _arm(f"return {_in('return e.n;')} + {_in('return e.n;')} + e.n - 18;"),
	"untyped": _arm(f"val k = {_in('return e.encode_compact().byte_length();')}; if k > 10 {{ return 0; }} return 2;", "e"),
	"untyped_parameters": _arm(f"val k = {_in('return e.params.encode_compact().byte_length();')}; return k - e.params.encode_compact().byte_length();", "e"),
	"untyped_parameter": _arm(f"return {_in('return match e.params.get(' + chr(34) + 'n' + chr(34) + ').as_int() { Some(n) => { n }, None => { 0 } };')} - 6;", "e"),
	"untyped_boxed": _arm("val k = run(| | => e.encode_compact().byte_length()); if k > 20 { return 0; } return 2;", "e"),
	# A boxed lambda borrows the caught error, unless its list moves it, and may be called more than once.
	"boxed": _arm("return run(| | => e.n) - 12;"),
	"boxed_string_field": _arm("return run(| | => { val t = e.tag; return t.byte_length() + e.n; }) - 22;"),
	"boxed_borrowed_field": _arm("return run(| | => size(e.tag)) - 10;"),
	"boxed_stored": _arm("val f = core.callback0(| | => e.n); return f.call() - 6;"),
	"boxed_returned": f"val f = {_in('try { odd(6); } catch Odd(e) { return core.callback0(| | captures(move e) => e.n); } catch { } return core.callback0(| | => 0);')}; return f.call() - 6;",
	"boxed_with_another_capture": _arm("return run(| | => { ys.push(e.n); return ys.len; }) - 5;"),
	"boxed_used_before_the_move": _arm("val f = core.callback0(| | => e.n); val k = f.call() + run(move f); val g = move e; return k + g.encode_compact().byte_length() - g.encode_compact().byte_length() - 18;"),
	"boxed_used_before_the_move_on_each_path": _arm("val f = core.callback0(| | => e.n); var k = 0; if b == 5 { k = f.call(); val g = move e; } else { k = f.call(); } return k - 6;"),
	"boxed_in_a_loop_then_moved": _arm("var r = 0; for x in [1, 2] { val f = core.callback0(| | => e.n + *x); r += f.call(); } val g = move e; return r - 15;"),
	"boxed_called_in_place_then_moved": _arm("val k = core.callback0(| | => e.n).call(); val g = move e; return k - 6;"),
	"boxed_with_3_parameters_called_in_place": _arm("val k = core.callback3(|x: Int, y: Int, z: Int| => e.n + x + y + z).call(1, 2, 3); return k + e.n - 18;"),
	"boxed_with_3_parameters": _arm("val f = core.callback3(|p0: Int, p1: Int, p2: Int| => e.n + p0 + p1 + p2); val k = f.call(1, 1, 1); return k + e.n - 15;"),
	"boxed_throwing_with_3_parameters": _arm("val f = core.callback_throw3(|p0: Int, p1: Int, p2: Int| => { if p0 > 5 { throw Even(n = p0); } return e.n + p0 + p1 + p2; }); val k = try f.call(1, 1, 1) catch { 0 }; return k + e.n - 15;"),
	"boxed_with_4_parameters": _arm("val f = core.callback4(|p0: Int, p1: Int, p2: Int, p3: Int| => e.n + p0 + p1 + p2 + p3); val k = f.call(1, 1, 1, 1); return k + e.n - 16;"),
	"boxed_throwing_with_4_parameters": _arm("val f = core.callback_throw4(|p0: Int, p1: Int, p2: Int, p3: Int| => { if p0 > 5 { throw Even(n = p0); } return e.n + p0 + p1 + p2 + p3; }); val k = try f.call(1, 1, 1, 1) catch { 0 }; return k + e.n - 16;"),
	"boxed_with_5_parameters": _arm("val f = core.callback5(|p0: Int, p1: Int, p2: Int, p3: Int, p4: Int| => e.n + p0 + p1 + p2 + p3 + p4); val k = f.call(1, 1, 1, 1, 1); return k + e.n - 17;"),
	"boxed_throwing_with_5_parameters": _arm("val f = core.callback_throw5(|p0: Int, p1: Int, p2: Int, p3: Int, p4: Int| => { if p0 > 5 { throw Even(n = p0); } return e.n + p0 + p1 + p2 + p3 + p4; }); val k = try f.call(1, 1, 1, 1, 1) catch { 0 }; return k + e.n - 17;"),
	"boxed_with_6_parameters": _arm("val f = core.callback6(|p0: Int, p1: Int, p2: Int, p3: Int, p4: Int, p5: Int| => e.n + p0 + p1 + p2 + p3 + p4 + p5); val k = f.call(1, 1, 1, 1, 1, 1); return k + e.n - 18;"),
	"boxed_throwing_with_6_parameters": _arm("val f = core.callback_throw6(|p0: Int, p1: Int, p2: Int, p3: Int, p4: Int, p5: Int| => { if p0 > 5 { throw Even(n = p0); } return e.n + p0 + p1 + p2 + p3 + p4 + p5; }); val k = try f.call(1, 1, 1, 1, 1, 1) catch { 0 }; return k + e.n - 18;"),
	"list_ref_with_3_parameters_passed_on": _arm("val k = call3(|x: Int, y: Int, z: Int| captures(&e) => e.n + x + y + z); val g = move e; return k - 12;"),
	"list_ref_with_3_parameters_passed_to_a_method": _arm("val h = Host(n = 1); val k = h.call3(|x: Int, y: Int, z: Int| captures(&e) => e.n + x + y + z); return k + e.n - 19;"),
	"boxed_reads_through_a_reference_then_moved": _arm("val p = &e; val f = core.callback0(| | => p.encode_compact().byte_length()); val k = f.call(); val g = move e; return k - g.encode_compact().byte_length();"),
	"boxed_with_3_parameters_reads_through_a_reference_then_moved": _arm("val p = &e; val f = core.callback3(|x: Int, y: Int, z: Int| => p.encode_compact().byte_length()); val k = f.call(1, 2, 3); val g = move e; return k - g.encode_compact().byte_length();"),
	"list_move_boxed_with_3_parameters": _arm("val f = core.callback3(|x: Int, y: Int, z: Int| captures(move e) => e.n + x + y + z); return f.call(1, 2, 3) - 12;"),
	# A `captures(..)` list.
	"list_ref": _arm(f"return {_in('return e.n + e.tag.byte_length();', '| | captures(&e) nothrow')} + e.n - 17;"),
	"list_move": _arm(f"return {_in('return e.n + e.tag.byte_length();', '| | captures(move e) nothrow')} - 11;"),
	"list_move_borrowed_field": _arm(f"return {_in('return size(e.tag);', '| | captures(move e) nothrow')} - 5;"),
	"list_ref_borrowed_field": _arm(f"return {_in('return size(e.tag);', '| | captures(&e) nothrow')} - 5;"),
	"list_move_boxed_borrowed_field": _arm("return run(| | captures(move e) => size(e.tag)) - 10;"),
	"boxed_leaves_it_usable": _arm("val f = core.callback0(| | => e.n); val k = f.call(); return k + e.n + f.call() - 18;"),
	"list_move_boxed": _arm("return run(| | captures(move e) => e.n + e.tag.byte_length()) - 22;"),
	# A field is borrowed first on one of two paths, in a loop, and again after it.
	"first_borrow_in_a_branch": "return branch_in_lambda(1) + branch_in_lambda(6) - 15;",
	"first_borrow_in_a_branch_of_boxed": "return branch_in_boxed(1) + branch_in_boxed(6) - 30;",
	"first_borrow_in_a_branch_with_list": "return branch_with_list(1) + branch_with_list(6) - 15;",
	"first_borrow_in_a_branch_of_the_arm": "return branch_in_arm(1) + branch_in_arm(6) - 15;",
	"first_borrow_in_a_branch_of_nested": "return branch_in_nested(1) + branch_in_nested(6) - 15;",
	"first_borrow_in_the_arm_then_in_a_lambda": "return branch_in_both(1) + branch_in_both(6) - 15;",
	"borrow_in_a_loop": _arm(f"return {_in('var r = 0; for x in [1, 2, 3] { if *x > 1 { r += size(e.tag); } } return r + size(e.tag);')} - 15;"),
	"borrow_kept_out_of_a_branch": _arm(f"return {_in('val s = t; val other = f' + chr(34) + 'z' + chr(34) + '; var p = &other; if s == 7 { p = &e.tag; } return p.byte_length();')} - 5;"),
	"borrow_in_an_expression_arm": "return (try odd(6) catch Odd(e) { size(e.tag) + (match b == 6 { true => { size(e.tag) }, false => { 1 } }) } catch { 0 }) - 6;",
	# More than one lambda deep, and the `try` in a lambda itself.
	"nested": _arm(f"return {_in('return ' + _in('return e.n;') + ';')} - 6;"),
	"three_deep": _arm(f"return {_in('return ' + _in('return ' + _in('return e.tag.byte_length() + e.n;') + ';') + ';')} - 11;"),
	"nested_with_another_capture": _arm(f"return {_in('val q = b; return q + ' + _in('return e.n + t;') + ';')} - 18;"),
	"boxed_in_immediate": _arm(f"return {_in('return run(| | => e.n);')} - 12;"),
	"immediate_in_boxed": _arm(f"return run(| | => {_in('return e.n;')}) - 12;"),
	"boxed_in_boxed": _arm("return run_once(| | => { return run(| | => e.n); }) - 12;"),
	"try_in_lambda": f"return {_in(_arm('return ' + _in('return e.n;') + ' - 6;'))};",
	"try_in_lambda_with_captures": f"return {_in('ys.push(b); ' + _arm('return ' + _in('return e.n + b + ys.len;') + ' - 13;'))};",
	"try_in_lambda_with_list": f"return {_in(_arm('return ' + _in('return e.n + b;') + ' - 11;'), '| | captures(copy b) nothrow')};",
	"try_in_boxed_lambda": f"return run(| | => {{ {_arm('return ' + _in('return e.n;') + ' - 6;')} }});",
	"boxed_try_in_boxed_lambda": f"return run(| | => {{ {_arm('return run(| | => e.n) - 12;')} }});",
	# The arm of a `try` expression.
	"expression": f"return (try odd(6) catch Odd(e) {{ {_in('return e.n;')} }} catch {{ 0 }}) - 6;",
	"expression_with_statements": f"return (try odd(6) catch Odd(e) {{ val k = {_in('return e.n;')}; k + e.n }} catch {{ 0 }}) - 12;",
	"expression_borrowed_field": f"return (try odd(6) catch Odd(e) {{ {_in('return size(e.tag);')} }} catch {{ 0 }}) - 5;",
	"expression_boxed": "return (try odd(6) catch Odd(e) { run(| | => e.n) } catch { 0 }) - 12;",
	"expression_moved_into_an_outer_callback": "var f = core.callback0(| | => 0); val k = try odd(6) catch Odd(e) { f = core.callback0(| | captures(move e) => e.n); 0 } catch { 0 }; return f.call() + k - 6;",
	"expression_untyped": f"val k = try odd(6) catch e {{ {_in('return e.encode_compact().byte_length();')} }}; if k > 10 {{ return 0; }} return 2;",
	"expression_nested": f"return (try odd(6) catch Odd(e) {{ {_in('return ' + _in('return e.n + b;') + ';')} }} catch {{ 0 }}) - 11;",
	"expression_in_lambda": f"return {_in('return try odd(6) catch Odd(e) { ' + _in('return e.n + b;') + ' } catch { 0 };')} - 11;",
	"expression_as_statement": f"var r = 0; try odd(6) catch Odd(e) {{ r = {_in('return e.n;')}; }} catch {{ }} return r - 6;",
	# Which binding the name is.
	"sibling_arms": f"var r = 0; for x in [1, 2] {{ try {{ if *x == 1 {{ even(3); }} odd(6); }} catch Even(e) {{ r += {_in('return e.n;')}; }} catch Odd(e) {{ r += {_in('return e.n + e.tag.byte_length();')}; }} catch {{ }} }} return r - 14;",
	"shadows_a_local": f"val e = Owned(n = 40, s = \"x\"); var r = 0; try {{ odd(6); }} catch Odd(e) {{ r = {_in('return e.n;')}; }} catch {{ }} return r + {_in('return e.n;')} - 46;",
	"shadows_a_local_boxed": f"val e = Owned(n = 40, s = \"x\"); var r = 0; try {{ odd(6); }} catch Odd(e) {{ r = run(| | => e.n); }} catch {{ }} return r + run(| | => e.n) - 92;",
	"shadows_a_local_in_lambda": "val e = Owned(n = 40, s = \"x\"); return " + _in("var r = e.n; try { odd(6); } catch Odd(e) { r += " + _in("return e.n;") + "; } catch { } return r;") + " - 46;",
	"shadows_a_local_expression": f"val e = 40; return e + (try odd(6) catch Odd(e) {{ {_in('return e.n;')} }} catch {{ 0 }}) - 46;",
	"shadows_a_parameter_of_the_outer_lambda": "return (|e: Int| nothrow => { var r = e; try { odd(6); } catch Odd(e) { r += " + _in("return e.n + b;") + "; } catch { } return r + " + _in("return e;") + "; })(40) - 91;",
	"local_shadows_a_local": f"val e = get(40); var r = 0; if b == 5 {{ val e = get(6); r = {_in('return e;')}; r += run(| | => e); }} return r + {_in('return e;')} - 58;",
	"local_shadows_the_binder": _arm(f"var r = e.n; if b == 5 {{ val e = get(40); r += {_in('return e;')}; }} return r + {_in('return e.n;')} - 52;"),
	"shadowed_by_a_local": _arm(f"val e = Owned(n = 7, s = {chr(34)}x{chr(34)}); return {_in('return e.n;')} - 7;"),
	"shadowed_by_a_parameter": _arm("return (|e: Int| nothrow => { return e; })(7) - 7;"),
	"shadowed_by_an_inner_arm": _arm(f"var r = e.n; try {{ even(3); }} catch Even(e) {{ r += {_in('return e.n;')}; }} catch {{ }} return r + {_in('return e.n;')} - 15;"),
	"outer_and_inner_arm": _arm(f"try {{ even(3); }} catch Even(g) {{ return {_in('return e.n + g.n;')} - 9; }} catch {{ }} return 2;"),
	# The lambda is part of a larger body.
	"in_match_arm": _arm(f"val o = Optional::Some(4); val k = match o {{ Some(v) => {{ {_in('return e.n + v;')} }}, None => {{ 0 }} }}; return k - 10;"),
	"match_in_lambda": _arm(f"val o = Optional::Some(4); return {_in('return match o { Some(v) => { e.n + v }, None => { 0 } };')} - 10;"),
	"arm_in_match_arm": f"val o = Optional::Some(4); match o {{ Some(v) => {{ {_arm('return ' + _in('return e.n + v;') + ' - 10;')} }}, None => {{ return 3; }} }}",
	"in_for": _arm(f"var r = 0; for x in [1, 2] {{ r += {_in('return *x + e.n;')}; }} return r - 15;"),
	"on_one_path": _arm(f"if b == 5 {{ return {_in('return e.n;')} - 6; }} return 2;"),
	"moved_on_one_path": _arm("if b == 6 { return run(| | => e.n); } return 0;"),
	# The caught error goes on.
	"rethrown_after_a_read": "try { rethrown(); } catch Odd(g) { return g.n + g.tag.byte_length() - 11; } catch { } return 1;",
	"rethrown_after_a_boxed_read": "try { rethrown_after_boxed(); } catch Odd(g) { return g.n + g.tag.byte_length() - 11; } catch { } return 1;",
	"moved_on_one_path_rethrown_on_the_other": "val k = try moved_or_rethrown(6) catch { 0 }; val j = try moved_or_rethrown(2) catch Odd(g) { g.n } catch { 0 }; return k + j - 14;",
	"rethrown_to_an_inner_try": "return (try rethrown_in_a_loop() catch { 0 }) - 10;",
	"thrown_by_the_lambda": "try { thrown_again(); } catch Odd(g) { return g.n + g.tag.byte_length() - 11; } catch { } return 1;",
	"field_thrown_by_the_lambda": "try { thrown_as_even(); } catch Even(g) { return g.n - 6; } catch { } return 1;",
	"generic_function": "return show(3) + show(true) - 22;",
	"generic_function_boxed": "return show_boxed(3) + show_boxed(true) - 24;",
}

_VARS = "val b = 5; val t = 7; var ys = mk(); "


def _source(functions: dict[str, str], main_body: str) -> str:
	return _PRE + "".join(f"fn {site}() nothrow -> Int {{ {_VARS}{body} }}\n" for site, body in functions.items()) + f"pub fn main() nothrow -> Int {{ {main_body} }}\n"


def accepted_source() -> str:
	"""The exit code is the number of the first site with a wrong value."""
	return _source(_ACCEPTED, " ".join(f"if {site}() != 0 {{ return {i}; }}" for i, site in enumerate(_ACCEPTED, 1)) + " return 0;")


def driftc(*args: str) -> tuple[int, list[dict], str]:
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *args, "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(400))
	diags = json.loads(cp.stdout)["diagnostics"] if cp.stdout.strip().startswith("{") else []
	return cp.returncode, [d for d in diags if d["severity"] == "error"], cp.stdout + cp.stderr


def build(tmp_path: Path, source: str) -> tuple[int, list[dict], str]:
	"""Compile `source` to `tmp_path / "bin"`."""
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	return driftc("--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(tmp_path / "bin"))


def _run(tmp_path: Path) -> int:
	return subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode


_REPRO = """module main;
pub error Odd { n: Int }
pub fn main() nothrow -> Int {
	try { throw Odd(n = 6); } catch Odd(e) { return (| | nothrow => { return e.n; })(); } catch { }
	return 0;
}
"""
# Compiled before, and returned 40: the lambda read the outer `e`.
_REPRO_SHADOWED = """module main;
struct Owned { pub n: Int }
pub error Odd { n: Int }
pub fn main() nothrow -> Int {
	val e = Owned(n = 40);
	try { throw Odd(n = 6); } catch Odd(e) { return (| | nothrow => { return e.n; })(); } catch { }
	return e.n;
}
"""
_REPRO_SHADOWED_BY_A_LOCAL = """module main;
fn same(n: Int) nothrow -> Int { return n; }
pub fn main() nothrow -> Int {
	val e = same(40);
	if e > 1 { val e = same(6); return (| | nothrow => { return e; })(); }
	return e;
}
"""


@pytest.mark.parametrize("source", [_REPRO, _REPRO_SHADOWED, _REPRO_SHADOWED_BY_A_LOCAL], ids=["reported", "binder_shadows_a_local", "local_shadows_a_local"])
def test_the_lambda_reads_the_innermost_binding(tmp_path: Path, source: str) -> None:
	rc, _, output = build(tmp_path, source)
	assert rc == 0, output[:3000]
	assert _run(tmp_path) == 6


def test_the_binder_is_captured(tmp_path: Path) -> None:
	rc, _, output = build(tmp_path, accepted_source())
	assert rc == 0, output[-3000:]
	code = _run(tmp_path)
	assert code == 0, f"wrong value from {[*_ACCEPTED][code - 1] if 0 < code <= len(_ACCEPTED) else code}"


# site -> (body, the messages of its errors)
_NON_ESCAPING = "closures with borrowed captures are non-escaping in v0; only immediate invocation or proven non-retaining params are supported"


def _outer(body: str) -> str:
	"""A site whose `body` is the arm that caught `Odd`, inside a `try` that catches what it throws."""
	return f"try {{ try {{ odd(6); }} catch Odd(e) {{ {body} }} catch {{ }} }} catch {{ }} return 1;"


_REJECTED: dict[str, tuple[str, list[str]]] = {
	"used_after_boxed": (_arm("val f = core.callback0(| | captures(move e) => e.n); return e.n + f.call();"), ["use after move of 'e'"]),
	"used_after_list_move": (_arm(f"val k = {_in('return e.n;', '| | captures(move e) nothrow')}; return k + e.n;"), ["use after move of 'e'"]),
	"boxed_while_borrowed": (_arm("val p = &e.tag; val k = run(| | captures(move e) => e.n); return p.byte_length() + k;"), ["cannot move 'e' while borrowed"]),
	"expression_used_after_boxed": ("return try odd(6) catch Odd(e) { val k = run(| | captures(move e) => e.n); k + e.n } catch { 0 };", ["use after move of 'e'"]),
	# A callback that borrows the binder needs it up to the last call.
	"moved_before_the_last_call": (_arm("val f = core.callback0(| | => e.n); val taken = move e; return f.call();"), ["cannot move 'e' while borrowed"]),
	"moved_before_a_later_argument_use": (_arm("val f = core.callback0(| | => e.n); val k = f.call(); val taken = move e; return k + run(move f);"), ["cannot move 'e' while borrowed"]),
	"rethrown_before_the_last_call": (_outer("val f = core.callback0(| | => e.n); try { rethrow; } catch { } val k = f.call();"), ["cannot move 'e' while borrowed"]),
	"moved_on_one_path_before_the_last_call": (_arm("val f = core.callback0(| | => e.n); if b == 5 { val taken = move e; } return f.call();"), ["cannot move 'e' while borrowed"]),
	"moved_in_a_loop_before_the_next_call": (_arm("val f = core.callback0(| | => e.n); var r = 0; for x in [1, 2] { r += f.call(); if *x == 1 { val taken = move e; } } return r;"), ["cannot move 'e' while borrowed"]),
	"moved_by_an_argument_of_the_call": (_arm("return core.callback1(|x: Int| => e.n + x).call(eat(move e));"), ["cannot move 'e' while borrowed"]),
	"moved_by_an_argument_after_the_box": (_arm("return run_with(core.callback0(| | => e.n), eat(move e));"), ["cannot move 'e' while borrowed"]),
	"moved_before_the_last_call_with_3_parameters": (_arm("val f = core.callback3(|x: Int, y: Int, z: Int| => e.n + x + y + z); val taken = move e; return f.call(1, 2, 3);"), ["cannot move 'e' while borrowed"]),
	"moved_before_the_last_call_with_6_throwing_parameters": (_arm("val f = core.callback_throw6(|a: Int, c: Int, d: Int, g: Int, h: Int, i: Int| => { if a > 5 { throw Even(n = a); } return e.n; }); val taken = move e; return try f.call(1, 2, 3, 4, 5, 6) catch { 0 };"), ["cannot move 'e' while borrowed"]),
	"boxed_with_3_parameters_borrows_another_value_too": (_arm("val o = Owned(n = 1, s = \"x\"); val f = core.callback3(|x: Int, y: Int, z: Int| => e.n + size(o.s)); return f.call(1, 2, 3);"), [_NON_ESCAPING]),
	"moved_behind_a_reference_before_the_last_call": (_arm("val p = &e; val f = core.callback0(| | => p.encode_compact().byte_length()); val taken = move e; return f.call();"), ["cannot move 'e' while borrowed"]),
	"moved_behind_a_reference_before_the_last_call_with_3_parameters": (_arm("val p = &e; val f = core.callback3(|x: Int, y: Int, z: Int| => p.encode_compact().byte_length()); val taken = move e; return f.call(1, 2, 3);"), ["cannot move 'e' while borrowed"]),
	"rethrown_behind_a_reference_before_the_last_call": (_outer("val p = &e; val f = core.callback3(|x: Int, y: Int, z: Int| => p.encode_compact().byte_length()); try { rethrow; } catch { } val k = f.call(1, 2, 3);"), ["cannot move 'e' while borrowed"]),
	"moved_behind_a_copied_reference_before_the_last_call": (_arm("val p = &e; val f = core.callback0(| | captures(copy p) => p.encode_compact().byte_length()); val taken = move e; return f.call();"), ["cannot move 'e' while borrowed"]),
	"moved_behind_a_second_reference_before_the_last_call": (_arm("val p = &e; val q = p; val f = core.callback0(| | => q.encode_compact().byte_length()); val taken = move e; return f.call();"), ["cannot move 'e' while borrowed"]),
	"boxed_after_move": (_arm("val taken = move e; val f = core.callback0(| | => e.n); return f.call();"), ["cannot borrow from moved or uninitialized 'e'"]),
	"expression_moved_before_the_last_call": ("return try odd(6) catch Odd(e) { val f = core.callback0(| | => e.n); val taken = move e; f.call() } catch { 0 };", ["cannot move 'e' while borrowed"]),
	"moved_in_a_lambda_before_the_last_call": (_arm(f"return {_in('val f = core.callback0(| | => e.n); val taken = move e; return f.call();')};"), ["cannot move 'e' while borrowed"]),
	# `rethrow` moves the caught error out of the arm, so it needs one that is still there on every path.
	"rethrown_after_boxed_move": (_outer("val f = core.callback0(| | captures(move e) => e.n); rethrow;"), ["use after move of 'e'"]),
	"rethrown_after_immediate_move": (_outer(f"val k = {_in('return e.n;', '| | captures(move e) nothrow')}; rethrow;"), ["use after move of 'e'"]),
	"rethrown_after_move": (_outer("val f = move e; rethrow;"), ["use after move of 'e'"]),
	"rethrown_after_move_on_one_path": (_outer("if b == 5 { val k = run(| | captures(move e) => e.n); } rethrow;"), ["use after move of 'e'"]),
	"rethrown_after_move_in_a_match_arm": (_outer("val f = move e; match Optional::Some(1) { Some(v) => { rethrow; }, None => { } }"), ["use after move of 'e'"]),
	"used_after_rethrow": (_outer("try { rethrow; } catch { } val k = e.n;"), ["use after move of 'e'"]),
	"rethrown_twice": (_outer("try { rethrow; } catch { } rethrow;"), ["use after move of 'e'"]),
	"rethrown_twice_without_a_binder": ("try { try { odd(6); } catch { try { rethrow; } catch { } rethrow; } } catch { } return 1;", ["use after move of 'the caught error'"]),
	"rethrown_while_borrowed": (_outer("val p = &e.tag; try { rethrow; } catch { } val k = p.byte_length();"), ["cannot move 'e' while borrowed"]),
}
_BORROWED = "boxed callback implicitly borrows a captured binding and escapes its defining scope; closures with borrowed captures are non-escaping in v0. Take ownership instead: `captures(move <name>)` (or `captures(copy <name>)` for a Copy value), or keep the callback local (only call it, do not store/return/pass it)"
_ESCAPES = "closure captures borrowed value which cannot be sent to a detached virtual thread"
_STORED_PAST_BINDER = "cannot store a reference to 'e' in 'f': 'e' does not live as long as 'f'"
_NOT_LISTED = "value used in closure body is not listed in captures(...)"
# site -> (body, the message)
_ONE_ERROR: dict[str, tuple[str, str]] = {
	"list_omits_the_binder": (_arm(f"return {_in('return e.n + b;', '| | captures(copy b) nothrow')};"), _NOT_LISTED),
	"list_omits_the_untyped_binder": (_arm(f"return {_in('return e.encode_compact().byte_length() + b;', '| | captures(copy b) nothrow')};", "e"), _NOT_LISTED),
	"boxed_reader_returned": ("val f = " + _in("try { odd(6); } catch Odd(e) { return core.callback0(| | => e.n); } catch { } return core.callback0(| | => 0);") + "; return f.call();", _BORROWED),
	"boxed_reader_stored_outside": ("var f = core.callback0(| | => 0); try { odd(6); } catch Odd(e) { f = core.callback0(| | => e.n); } catch { } return f.call();", _BORROWED),
	"boxed_reader_stored_outside_an_expression_arm": ("var f = core.callback0(| | => 0); val k = try odd(6) catch Odd(e) { f = core.callback0(| | => e.n); 0 } catch { 0 }; return f.call() + k;", _BORROWED),
	"boxed_reader_with_3_parameters_stored_outside": ("var f = core.callback3(|x: Int, y: Int, z: Int| => 0); try { odd(6); } catch Odd(e) { f = core.callback3(|x: Int, y: Int, z: Int| => e.n); } catch { } return f.call(1, 2, 3);", _BORROWED),
	"list_ref_kept_by_a_function": ("val h = Host(n = 1); var f = core.callback0(| | => 0); try { odd(6); } catch Odd(e) { f = keep0(| | captures(&e) => e.n); } catch { } return 0;", _STORED_PAST_BINDER),
	"list_ref_kept_by_a_method": ("val h = Host(n = 1); var f = core.callback0(| | => 0); try { odd(6); } catch Odd(e) { f = h.keep0(| | captures(&e) => e.n); } catch { } return 0;", _STORED_PAST_BINDER),
	"list_ref_with_3_parameters_kept_by_a_function": ("val h = Host(n = 1); var f = core.callback3(|x: Int, y: Int, z: Int| => 0); try { odd(6); } catch Odd(e) { f = keep3(|x: Int, y: Int, z: Int| captures(&e) => e.n); } catch { } return 0;", _STORED_PAST_BINDER),
	"list_ref_with_3_parameters_kept_by_a_method": ("val h = Host(n = 1); var f = core.callback3(|x: Int, y: Int, z: Int| => 0); try { odd(6); } catch Odd(e) { f = h.keep3(|x: Int, y: Int, z: Int| captures(&e) => e.n); } catch { } return 0;", _STORED_PAST_BINDER),
	"list_ref_with_3_throwing_parameters_kept_by_a_function": ("val h = Host(n = 1); var f = core.callback_throw3(|x: Int, y: Int, z: Int| => { if x > 5 { throw Even(n = x); } return 0; }); try { odd(6); } catch Odd(e) { f = keep_throw3(|x: Int, y: Int, z: Int| captures(&e) => { if x > 5 { throw Even(n = x); } return e.n; }); } catch { } return 0;", _STORED_PAST_BINDER),
	"boxed_reader_stored_in_a_nested_arm": ("var f = core.callback0(| | => 0); val k = try odd(6) catch Odd(e) { match Optional::Some(1) { Some(v) => { f = core.callback0(| | => e.n); 0 }, None => { 0 } } } catch { 0 }; return f.call() + k;", _BORROWED),
	"boxed_reader_is_the_value_of_an_expression_arm": ("val f = try some_callback() catch Odd(e) { core.callback0(| | => e.n) } catch { core.callback0(| | => 0) }; return f.call();", _BORROWED),
	"local_boxed_reader_leaves_an_expression_arm": ("val f = try some_callback() catch Odd(e) { val g = core.callback0(| | => e.n); move g } catch { core.callback0(| | => 0) }; return f.call();", _BORROWED),
	"copied": (_arm(f"return {_in('return e.n;', '| | captures(copy e) nothrow')};"), "cannot copy 'e': type is not Copy"),
	"undeclared_field": (_arm(f"return {_in('return e.nope;')};"), "field 'nope' is not declared on `pub error` type 'main:Odd' and is not an Error envelope method/field"),
	"after_the_arm": (f"try {{ odd(6); }} catch Odd(e) {{ }} catch {{ }} return {_in('return e.n;')};", "unknown name 'e'"),
}


def test_the_binder_follows_the_move_and_borrow_rules(tmp_path: Path) -> None:
	source = _source({site: body for site, (body, _) in _REJECTED.items()}, "return 0;")
	first = source[:source.index("fn " + next(iter(_REJECTED)))].count("\n") + 1
	rc, errors, output = build(tmp_path, source)
	assert rc != 0
	found: dict[str, list[str]] = {site: [] for site in _REJECTED}
	for d in errors:
		found[[*_REJECTED][d["line"] - first]].append(d["message"])
	assert found == {site: messages for site, (_, messages) in _REJECTED.items()}, output[:3000]


@pytest.mark.parametrize("site", list(_ONE_ERROR))
def test_rejected_uses(tmp_path: Path, site: str) -> None:
	body, message = _ONE_ERROR[site]
	rc, errors, output = build(tmp_path, _source({site: body}, "return 0;"))
	assert (rc != 0, {d["message"] for d in errors}) == (True, {message}), output[:3000]


_LIB = """module klib;
import std.core as core;
export { Odd, plain, boxed, generic, moved };
pub error Odd { n: Int, tag: String }
fn odd(n: Int) -> Int { if n >= 0 { throw Odd(n = n, tag = "ab" + "c"); } return n; }
pub fn plain() nothrow -> Int { val e = 40; try { odd(6); } catch Odd(e) { return (| | nothrow => { return e.n; })(); } catch { } return e; }
pub fn boxed() nothrow -> core.Callback0<Int> { try { odd(6); } catch Odd(e) { return core.callback0(| | captures(move e) => { val t = e.tag; return e.n + t.byte_length(); }); } catch { } return core.callback0(| | => 0); }
pub fn generic<T>(v: T) nothrow -> Int require T is core.Copy { val k = v; return try odd(6) catch Odd(e) { (| | nothrow => { val w = k; return e.n + e.tag.byte_length(); })() } catch { 0 }; }
pub fn moved<T>(v: T) nothrow -> Int require T is core.Copy { try { odd(6); } catch Odd(e) { return (| | nothrow => { val n = e.n; val g = move e; return n; })(); } catch { } return 0; }
"""
_APP = """module main;
import klib;
pub fn main() nothrow -> Int { val f = klib.boxed(); return klib.plain() + f.call() + klib.generic(5) + klib.moved(true); }
"""


def test_functions_from_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	"""A package carries its functions before type checking; the consumer finds the captures again."""
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	lib, pkg, app = tmp_path / "lib" / "klib.drift", tmp_path / "pkgs" / "klib.dmp", tmp_path / "app" / "main.drift"
	for p in (lib, pkg, app):
		p.parent.mkdir()
	lib.write_text(_LIB, encoding="utf-8")
	app.write_text(_APP, encoding="utf-8")
	rc, _, output = driftc("--dev", "-M", str(lib.parent), str(lib), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, output[:3000]
	rc, _, output = driftc("--dev", "-M", str(app.parent), str(app), *std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent), "--entry", "main::main", "-o", str(tmp_path / "bin"))
	assert rc == 0, output[:3000]
	assert _run(tmp_path) == 30
