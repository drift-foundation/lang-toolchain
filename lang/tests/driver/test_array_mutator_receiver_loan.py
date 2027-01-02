# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A built-in container method that mutates its receiver takes a `&mut` loan of it (spec §1.3).

`val r = &xs[0]; xs.push(9); return *r;` used to compile and read freed memory: the borrow checker saw the receiver of a
built-in Array method as a read.  Such a call is now rejected while the array, or anything in it, is borrowed, and
accepted once the borrow has ended.  The borrow may come from `&xs[0]`, from `xs.get(0)`, from `for x in xs`, through another
reference or from an earlier operand of the same call, and the call may sit anywhere in the function: a match arm, a loop,
an assertion, an index.

Each group shares one compile; a site is one line, matched by its diagnostic's line.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.call_contract import ARRAY_METHOD_ARITY_TABLE, ARRAY_MUTATING_METHODS
from lang.driftc.driftc import main as driftc_main
from lang.driftc.packages.provisional_dmir_v0 import _to_jsonable
from lang.driftc.stage1 import hir_nodes as H

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.containers as containers;
import std.core as core;
import std.mem as mem;
pub error Odd { n: Int }
pub struct Bag { pub items: Array<Int>, pub other: Array<Int> }
pub struct View { pub r: &mut Array<Int> }
fn mk() nothrow -> Array<Int> { return [42, 2, 3]; }
fn mk_bag() nothrow -> Bag { return Bag(items = mk(), other = mk()); }
fn mk_deque() nothrow -> containers.Deque<Int> { var d = containers.deque<type Int>(); d.push_back(1); d.push_back(2); return move d; }
fn read(xs: &Array<Int>) nothrow -> Int { return xs[0]; }
fn total(b: &Bag) nothrow -> Int { return b.items.len + b.other.len; }
fn keep<T>(x: &T) nothrow -> Int { return 1; }
fn odd(n: Int) -> Int { if n == 1 { throw Odd(n = n); } return n; }
fn deref(r: &Int) nothrow -> Int { return *r; }
pub struct Of<T> { pub items: Array<T> }
pub struct Held { pub o: Optional<&Int>, pub n: Int }
fn with_ref(r: &Int, n: Int) nothrow -> Int { return *r + n; }
fn with_get(o: Optional<&Int>, n: Int) nothrow -> Int { return match o { Some(p) => { *p + n }, None => { n } }; }
fn with_held(h: Held, n: Int) nothrow -> Int { return n; }
fn with_list(a: Array<Optional<&Int>>, n: Int) nothrow -> Int { return n; }
fn add(a: Int, b: Int) nothrow -> Int { return a + b; }
fn get_last(n: Int, o: Optional<&Int>) nothrow -> Int { return n; }
implement Bag {
	pub fn count(self: &Bag, n: Int) nothrow -> Int { return self.items.len + n; }
	pub fn count_get(self: &Bag, o: Optional<&Int>, n: Int) nothrow -> Int { return n; }
	pub fn fill(self: &mut Bag, n: Int) nothrow -> Int { self.items.push(n); return n; }
}
fn mk_bags() nothrow -> Array<Bag> { var a: Array<Bag> = []; a.push(mk_bag()); a.push(mk_bag()); return move a; }
fn more_bags(bs: &mut Array<Bag>) nothrow -> Int { bs.reserve(100); return 0; }
fn more(xs: &mut Array<Int>) nothrow -> Int { xs.reserve(100); return 0; }
"""

# Every built-in Array method that mutates, as a statement on `xs`.
_MUTATIONS: dict[str, str] = {
	"push": "xs.push(9);",
	"pop": "val o = xs.pop();",
	"insert": "xs.insert(0, 9);",
	"remove": "val o = xs.remove(0);",
	"swap_remove": "val o = xs.swap_remove(0);",
	"swap": "xs.swap(0, 1);",
	"set": "xs.set(0, 9);",
	"clear": "xs.clear();",
	"reserve": "xs.reserve(100);",
	"shrink_to_fit": "xs.shrink_to_fit();",
	"extend": "xs.extend(ys);",
	"truncate": "xs.truncate(1);",
	"remove_range": "xs.remove_range(0, 1);",
	"range_mut": "val o = xs.range_mut();",
}

_XS = "var xs = mk(); var ys = mk(); "
_READ_O = "return match o { Some(p) => { *p }, None => { 0 } };"

# Where the borrow or the call sits.  site -> body
_REJECTED_SHAPES: dict[str, str] = {
	"mutable_element_borrow": _XS + "val r = &mut xs[0]; xs.push(9); return *r;",
	"mutable_borrow": _XS + "val r = &mut xs; xs.push(9); return r.len;",
	"alias_of_the_borrow": _XS + "val r = &xs[0]; val q = r; xs.push(9); return *q;",
	"self_extend": _XS + "xs.extend(xs); return 0;",
	"field": "var b = mk_bag(); val r = &b.items[0]; b.items.push(9); return *r;",
	"field_of_borrowed_struct": "var b = mk_bag(); val r = &b; b.items.push(9); return r.items.len;",
	"through_mutable_reference": _XS + "var p = &mut xs; val r = &p[0]; p.push(9); return *r;",
	"nested_element": "var a: Array<Array<Int>> = []; a.push(mk()); val r = &a[0]; a.push(mk()); return r.len;",
	"in_expression": _XS + "val r = &xs[0]; val k = 1 + xs.remove(1); return *r + k;",
	"in_condition": _XS + "val r = &xs[0]; if xs.remove(1) == 1 { return 1; } return *r;",
	"in_branch": _XS + "val r = &xs[0]; if ys.len == 3 { xs.push(9); } return *r;",
	"in_loop": _XS + "val r = &xs[0]; var i = 0; while i < 3 { xs.push(9); i += 1; } return *r;",
	"live_around_a_loop": _XS + "var r = &ys[0]; var i = 0; while i < 3 { i += *r; xs.push(9); r = &xs[0]; } xs.push(9); return i + *r;",
	"in_match_arm": _XS + "val r = &xs[0]; match ys.pop() { Some(v) => { ys.push(v); xs.push(v); }, None => { } } return *r;",
	"within_match_arm": _XS + "match ys.pop() { Some(v) => { val r = &xs[0]; xs.push(v); return *r; }, None => { return 0; } }",
	"rebound_before_match_in_loop": _XS + "var r = &ys[0]; var i = 0; while i < 3 { r = &xs[0]; match ys.pop() { Some(v) => { xs.push(v); }, None => { } } i += *r; } return i;",
	"then_used_in_nested_block_of_arm": _XS + "match ys.pop() { Some(v) => { val r = &xs[0]; xs.push(v); if v == 1 { return *r; } return 0; }, None => { return 0; } }",
	"in_lambda": _XS + "val r = &xs[0]; (| | nothrow => { xs.push(9); })(); return *r;",
	"in_lambda_with_mutable_capture": _XS + "val r = &xs[0]; (| | captures(&mut xs) nothrow => { xs.push(9); })(); return *r;",
	"field_in_lambda": "var b = mk_bag(); val r = &b.items[0]; (| | nothrow => { b.items.push(9); })(); return *r;",
	"then_used_in_f_string": _XS + 'val r = &xs[0]; val k = *r; xs.push(k); val s = f"{*r}"; return s.byte_length();',
	"then_used_in_lambda": _XS + "val r = &xs[0]; val k = *r; xs.push(k); return (| | nothrow => { return *r; })();",
	"then_used_in_cast": _XS + "val r = &xs[0]; val k = *r; xs.push(k); return cast<Int>(*r);",
	"then_used_in_assert": _XS + "val r = &xs[0]; val k = *r; xs.push(k); assert(*r == k); return 0;",
	"argument_reads_a_reference_used_later": _XS + "val r = &xs[0]; xs.push(*r); return *r;",
	"argument_reads_a_reference_used_in_the_next_iteration": _XS + "val r = &xs[0]; var i = 0; while i < 3 { xs.push(*r); i += 1; } return xs.len;",
	"argument_is_a_reference_into_the_array": _XS + "val r = &xs; xs.extend(r); return xs.len;",
	# The call sits in an operand or in control flow nested in an expression.
	"in_assert": _XS + "val r = &xs[0]; assert(xs.remove(0) == 42); return *r;",
	"in_index": _XS + "val r = &xs[0]; val k = ys[xs.remove(1)]; return *r + k;",
	"in_borrowed_index": _XS + "val r = &xs[0]; val q = &ys[xs.remove(1)]; return *r + *q;",
	"in_assigned_index": _XS + "val r = &xs[0]; ys[xs.remove(1)] = 1; return *r;",
	"in_array_literal": _XS + "val r = &xs[0]; val q = [xs.remove(1)]; return *r + q[0];",
	"in_cast": _XS + "val r = &xs[0]; val k = cast<Int>(xs.remove(1)); return *r + k;",
	"in_unsafe_block": _XS + "val r = &xs[0]; unsafe { xs.push(9); } return *r;",
	"in_if_in_match_arm": _XS + "val r = &xs[0]; match ys.pop() { Some(v) => { if v == 1 { xs.push(9); } }, None => { } } return *r;",
	"in_loop_in_match_arm": _XS + "val r = &xs[0]; match ys.pop() { Some(v) => { var i = 0; while i < v { xs.push(9); i += 1; } }, None => { } } return *r;",
	"in_match_in_match_arm": _XS + "val r = &xs[0]; match ys.pop() { Some(v) => { match ys.pop() { Some(w) => { xs.push(w); }, None => { } } }, None => { } } return *r;",
	"in_default_arm": _XS + "val r = &xs[0]; match ys.pop() { Some(v) => { }, default => { if ys.len == 0 { xs.push(9); } } } return *r;",
	"in_first_block_of_function": "if true { var xs = mk(); val r = &xs[0]; xs.push(9); return *r; } return 0;",
	# The borrow goes through another reference.
	"reborrow_then_owner": _XS + "var p = &mut xs; val r = &p[0]; xs.push(9); return *r;",
	"reborrow_of_reborrow_then_owner": _XS + "val p = &mut xs; val q = &mut *p; val r = &q[0]; xs.push(9); return *r;",
	"reborrow_of_reborrow_then_reference": _XS + "val p = &mut xs; val q = &mut *p; val r = &q[0]; p.push(9); return *r;",
	"reborrow_of_field_then_owner": "var b = mk_bag(); val p = &mut b; val f = &p.items; val r = &f[0]; b.items.push(9); return *r;",
	# The reference gets the borrow on one path only.
	"rebound_in_match_arm": _XS + "var r = &ys[0]; match Optional::Some(1) { Some(v) => { r = &xs[0]; }, None => { } } xs.push(9); return *r;",
	"rebound_in_if_in_match_arm": _XS + "var zs = mk(); var r = &zs[0]; match ys.pop() { Some(v) => { if v == 1 { r = &xs[0]; } }, None => { } } xs.push(9); return *r;",
	"rebound_to_alias_in_match_arm": _XS + "var zs = mk(); val q = &xs[0]; var r = &zs[0]; match ys.pop() { Some(v) => { r = q; }, None => { } } xs.push(9); return *r;",
	"rebound_to_reborrow_in_match_arm": _XS + "var zs = mk(); val p = &mut xs; var r = &zs[0]; match ys.pop() { Some(v) => { r = &p[0]; }, None => { } } xs.push(9); return *r;",
	"rebound_in_match_arm_that_breaks": _XS + "var zs = mk(); var r = &zs[0]; while true { match ys.pop() { Some(v) => { r = &xs[0]; break; }, None => { break; } } r = &zs[1]; } xs.push(9); return *r;",
	"rebound_in_match_arm_that_continues": _XS + "var zs = mk(); var r = &zs[0]; while ys.len > 0 { match ys.pop() { Some(v) => { r = &xs[0]; continue; }, None => { } } r = &zs[1]; } xs.push(9); return *r;",
	"rebound_before_break": _XS + "var r = &ys[0]; var i = 0; while i < 3 { i += 1; if i == 1 { r = &xs[0]; break; } r = &ys[0]; } xs.push(9); return *r;",
	"value_of_match": _XS + "val r = match ys.pop() { Some(v) => { &xs[0] }, None => { &xs[1] } }; xs.push(9); return *r;",
	"value_of_ternary": _XS + "val r = ys.len == 3 ? &xs[0] : &ys[0]; xs.push(9); return *r;",
	# The reference comes out of `Array.get`.
	"get_through_reference": _XS + "val p = &mut xs; val o = p.get(0); xs.push(9); " + _READ_O,
	"get_from_field": "var b = mk_bag(); val o = b.items.get(0); b.items.push(9); " + _READ_O,
	"get_stored_then_in_arm": _XS + "val o = xs.get(0); return match o { Some(p) => { xs.push(9); *p }, None => { 0 } };",
	"get_payload_kept": _XS + "val r = match xs.get(0) { Some(p) => { p }, None => { &ys[0] } }; xs.push(9); return *r;",
	"get_payload_then_branch": _XS + "match xs.get(0) { Some(p) => { if ys.len == 1 { return *p; } xs.push(9); if ys.len == 2 { return *p; } }, None => { } } return 0;",
	"get_payload_in_argument": _XS + "return deref(match xs.get(0) { Some(p) => { xs.push(9); p }, None => { &ys[0] } });",
	"get_stored_in_match_arm": _XS + "var o = ys.get(0); match ys.pop() { Some(v) => { }, None => { o = xs.get(0); } } xs.push(9); " + _READ_O,
	"get_stored_around_a_loop": _XS + "var zs = mk(); var o = zs.get(0); var i = 0; while i < 3 { xs.push(9); match o { Some(p) => { i += *p; }, None => { } } o = xs.get(0); } return i;",
	"get_exchanged_by_replace": _XS + "var o = ys.get(0); val old = mem.replace(o, xs.get(0)); xs.push(9); " + _READ_O,
	"get_exchanged_by_swap": _XS + "var o = ys.get(0); var q = xs.get(0); mem.swap(o, q); xs.push(9); " + _READ_O,
	# The variable of a `for` loop refers into the array.
	"for_item_after_the_loop": _XS + "var r = &ys[0]; for x in xs { r = x; } xs.push(9); return *r;",
	"for_item_after_break": _XS + "var r = &ys[0]; for x in xs { r = x; break; } xs.push(9); return *r;",
	"for_item_alias": _XS + "for x in xs { val q = x; xs.push(9); return *q; } return 0;",
	"for_item_in_optional": _XS + "var o: Optional<&Int> = Optional::None(); for x in xs { o = Optional::Some(x); } xs.push(9); " + _READ_O,
	"for_item_then_branch": _XS + "for x in xs { if *x == 42 { xs.clear(); } if *x == 1 { return 1; } } return 0;",
	"for_item_in_next_statement": _XS + "var n = 0; for x in xs { xs.push(9); n += *x; if n > 100 { break; } } return n;",
	"for_item_passed_as_argument": _XS + "for x in xs { return with_ref(x, xs.remove(0)); } return 0;",
	"for_item_of_nested_loop": _XS + "var n = 0; for y in ys { for x in xs { xs.push(*y); n += *x; } } return n;",
	"for_item_in_match_arm": _XS + "match ys.pop() { Some(v) => { for x in xs { xs.push(v); return *x; } }, None => { } } return 0;",
	"for_item_of_explicit_borrow": _XS + "for x in &xs { xs.push(9); return *x; } return 0;",
	"for_mutable_item": _XS + "for x in &mut xs { xs.push(9); *x = 1; } return 0;",
	"for_item_through_reference": _XS + "val p = &xs; for x in p { xs.push(9); return *x; } return 0;",
	"for_item_of_field": "var b = mk_bag(); for x in b.items { b.items.push(9); return *x; } return 0;",
	"for_element_of_item": "var a: Array<Array<Int>> = []; a.push(mk()); for x in a { val e = &x[0]; a.push(mk()); return *e; } return 0;",
	# An earlier operand of the same call or literal holds the borrow.
	"argument_get": _XS + "return with_get(xs.get(0), xs.remove(0));",
	"argument_get_then_match": _XS + "return with_get(xs.get(2), match xs.pop() { Some(v) => { v }, None => { 0 } });",
	"argument_get_through_reference": _XS + "val p = &mut xs; return with_get(p.get(0), p.remove(0));",
	"argument_place": _XS + "return with_ref(xs[0], xs.remove(0));",
	"argument_some_of_borrow": _XS + "return with_get(Optional::Some(&xs[0]), xs.remove(0));",
	"argument_value_of_match": _XS + "return with_ref(match ys.pop() { Some(v) => { &xs[0] }, None => { &ys[0] } }, xs.remove(0));",
	"argument_value_of_unsafe": _XS + "return with_ref(unsafe { &xs[0] }, xs.remove(0));",
	"argument_value_of_ternary": _XS + "return with_ref(ys.len == 3 ? &xs[0] : &ys[0], xs.remove(0));",
	"argument_reference_rebound_by_a_later_one": _XS + "var r = &xs[0]; return with_ref(r, unsafe { r = &ys[0]; xs.push(9); *r });",
	"argument_optional_rebound_by_a_later_one": _XS + "var o = xs.get(0); return with_get(o, unsafe { o = ys.get(0); xs.push(9); 1 });",
	"argument_struct_holding_get": _XS + "return with_held(Held(o = xs.get(0), n = 1), xs.remove(0));",
	"argument_list_holding_get": _XS + "return with_list([xs.get(0)], xs.remove(0));",
	"argument_of_method": _XS + "val b = mk_bag(); return b.count_get(xs.get(0), xs.remove(0));",
	"argument_of_lambda_call": _XS + "return (| o: Optional<&Int>, n: Int | nothrow => { return with_get(o, n); })(xs.get(0), xs.remove(0));",
	"argument_of_function_value": _XS + "val f: Fn(Optional<&Int>, Int) nothrow -> Int = with_get; return f(xs.get(0), xs.remove(0));",
	"argument_of_boxed_lambda": _XS + "val f = core.callback2(| o: Optional<&Int>, n: Int | nothrow => { return with_get(o, n); }); return f.call(xs.get(0), xs.remove(0));",
	"operand_of_constructor": _XS + "val h = Held(o = xs.get(0), n = xs.remove(0)); return h.n;",
	"operand_of_positional_constructor": _XS + "val h = Held(xs.get(0), xs.remove(0)); return h.n;",
	"operand_of_array_literal": _XS + "val a = [xs.get(0), xs.remove(0) == 1 ? ys.get(0) : ys.get(1)]; return a.len;",
	"place_of_replace": _XS + "return mem.replace(xs[0], xs.remove(1));",
	"array_of_index": _XS + "return xs[xs.remove(0) - 41];",
	"array_of_assigned_index": _XS + "xs[unsafe { xs.push(9); 0 }] = 8; return xs[0];",
	"receiver_element": "var bs = mk_bags(); return bs[0].count(bs.remove(1).items.len);",
	"mutable_receiver_element": "var bs = mk_bags(); return bs[0].fill(unsafe { bs.clear(); 1 });",
	"built_in_receiver_in_element": "var bs = mk_bags(); bs[0].items.push(bs.remove(1).items.len); return bs.len;",
	"built_in_get_receiver_in_element": "var bs = mk_bags(); return match bs[0].items.get(unsafe { bs.reserve(100); 0 }) { Some(p) => { *p }, None => { 0 } };",
	"built_in_get_receiver_in_element_call": "var bs = mk_bags(); return match bs[0].items.get(more_bags(bs)) { Some(p) => { *p }, None => { 0 } };",
	"built_in_get_receiver_in_element_through_reference": "var bs = mk_bags(); val b = &mut bs; return match b[0].items.get(more_bags(b)) { Some(p) => { *p }, None => { 0 } };",
	"built_in_get_receiver_in_element_stored": "var bs = mk_bags(); val o = bs[0].items.get(more_bags(bs)); return bs.len;",
	"some_of_borrow": _XS + "var o: Optional<&Int> = Optional::None(); o = Optional::Some(&xs[0]); xs.push(9); " + _READ_O,
}

_REJECTED_FUNCTIONS: dict[str, str] = {
	"parameter": "fn p1(xs: &mut Array<Int>) nothrow -> Int { val r = &xs[0]; xs.push(9); return *r; }",
	"field_of_parameter": "fn p2(b: &mut Bag) nothrow -> Int { val r = &b.items[0]; b.items.push(9); return *r; }",
	"through_reference_field": "fn p4(v: View) nothrow -> Int { val r = &v.r[0]; v.r.push(9); return *r; }",
	"in_try_in_match_arm": "fn p5() -> Int { var xs = mk(); var ys = mk(); val r = &xs[0]; match ys.pop() { Some(v) => { try { xs.push(odd(v)); } catch { } }, None => { } } return *r; }",
	"in_try_expression": "fn p6() -> Int { var xs = mk(); val r = &xs[0]; val k = try odd(xs.remove(1)) catch { 1 }; return *r + k; }",
	"in_arm_of_try_expression": "fn p7() -> Int { var xs = mk(); val r = &xs[0]; val k = try odd(1) catch { xs.push(9); 1 }; return *r + k; }",
	"in_error_argument": "fn p8() -> Int { var xs = mk(); val r = &xs[0]; try { throw Odd(n = xs.remove(1)); } catch { return *r; } return 0; }",
	"borrowed_in_try_then_in_catch": "fn p9() -> Int { var xs = mk(); var ys = mk(); var r = &ys[0]; try { r = &xs[0]; val k = odd(1); r = &ys[0]; } catch { xs.push(9); return *r; } return 0; }",
	"for_item_of_generic_field": "fn p10<T>(h: &mut Of<T>, var v: T) nothrow -> Int { for x in h.items { h.items.push(move v); return keep(x); } return 0; }",
	"generic_element": "fn p3<T>(xs: &mut Array<T>, var v: T) nothrow -> Int { val r = &xs[0]; xs.push(move v); return keep(r); }",
}

# The containers written in Drift already took the loan; their mutators are declared `self: &mut ...`.
_HM = "var m = containers.hash_map<type Int, Int>(); val k = 1; "
_TM = "var m = containers.tree_map<type Int, Int>(); val k = 1; "
_HS = "var m = containers.hash_set<type Int>(); val k = 1; "
_TS = "var m = containers.tree_set<type Int>(); val k = 1; "
_REJECTED_LIBRARY: dict[str, str] = {
	name: f"{ctor}val r = &m; {call} return r.len();"
	for ctor, calls in (
		("var m = mk_deque(); ", {"deque_push_back": "m.push_back(3);", "deque_push_front": "m.push_front(3);", "deque_pop_back": "val o = m.pop_back();", "deque_pop_front": "val o = m.pop_front();", "deque_swap": "m.swap(0, 1);", "deque_range_mut": "val o = m.range_mut();", "deque_at_mut": "val o = m.at_mut(0);"}),
		(_HM, {"hash_map_insert": "val o = m.insert(3, 4);", "hash_map_insert_if_absent": "val o = m.insert_if_absent(3, 4);", "hash_map_remove": "val o = m.remove(k);", "hash_map_clear": "m.clear();", "hash_map_get_mut": "val o = m.get_mut(k);"}),
		(_TM, {"tree_map_insert": "val o = m.insert(3, 4);", "tree_map_remove": "val o = m.remove(k);", "tree_map_clear": "m.clear();", "tree_map_get_mut": "val o = m.get_mut(k);", "tree_map_entry_mut": "val o = m.entry_mut(k);"}),
		(_HS, {"hash_set_insert": "val o = m.insert(3);", "hash_set_remove": "val o = m.remove(k);", "hash_set_clear": "m.clear();"}),
		(_TS, {"tree_set_insert": "val o = m.insert(3);", "tree_set_remove": "val o = m.remove(k);", "tree_set_clear": "m.clear();"}),
	)
	for name, call in calls.items()
}

_ACCEPTED_SHAPES: dict[str, str] = {
	"other_array": _XS + "val r = &xs[0]; ys.push(*r); return *r;",
	"other_field": "var b = mk_bag(); val r = &b.items[0]; b.other.push(*r); return *r;",
	"arguments_read_the_receiver": _XS + "xs.push(xs[0]); xs.push(xs.len); xs.push(read(xs)); xs.insert(xs.len - 1, xs[0]); xs.swap(0, xs.len - 1); xs.set(xs.len - 1, xs[0]); return xs.len;",
	"argument_is_the_last_use_of_the_reference": _XS + "val r = &xs[0]; xs.push(*r); match xs.get(1) { Some(p) => { xs.insert(0, *p); }, None => { } } return xs.len;",
	"argument_is_the_last_use_for_a_library_container": "var d = mk_deque(); val r = &d; d.push_back(r.len()); return d.len();",
	"through_mutable_reference": _XS + "val p = &mut xs; p.push(1); p.push(p.len); p.clear(); xs.push(2); return xs.len;",
	"rebound_before_use_in_loop": _XS + "var r = &ys[0]; var i = 0; while i < 3 { xs.push(9); r = &xs[0]; i += *r; } return i;",
	"rebound_elsewhere": _XS + "var r = &xs[0]; val k = *r; r = &ys[0]; xs.push(k); return *r;",
	"borrowed_per_iteration": _XS + "var i = 0; while i < 3 { val r = &xs[i]; val k = *r; xs.push(k); i += 1; } return xs.len;",
	"borrowed_within_match_arm": _XS + "match ys.pop() { Some(v) => { val r = &xs[0]; val k = *r; xs.push(k + v); }, None => { } } return xs.len;",
	"payload_of_the_same_array": _XS + "match xs.pop() { Some(v) => { xs.push(v); }, None => { xs.push(0); } } return xs.len;",
	"payload_binder": "var o: Optional<Array<Int>> = Optional::Some(mk()); match &mut o { Some(v) => { v.push(1); v.push(v.len); }, None => { } } return 0;",
	"value_of_a_map": "var m = containers.hash_map<type Int, Array<Int>>(); val o = m.insert(1, mk()); val k = 1; match m.get_mut(k) { Some(v) => { v.push(1); }, None => { } } return 0;",
	"element_loop": "var a: Array<Array<Int>> = []; a.push(mk()); for x in &mut a { x.push(2); } return a[0].len;",
	"loop_over_another_array": _XS + "for x in xs { ys.push(*x); } return ys.len;",
	"immediate_lambda": _XS + "(| | nothrow => { xs.push(1); })(); return xs.len;",
	"lambda_that_also_reads": _XS + "(| | nothrow => { xs.push(1); xs.push(xs.len); xs.push(read(xs)); for x in xs { ys.push(*x); } })(); return xs.len;",
	"lambda_that_also_borrows_the_struct": "var b = mk_bag(); (| | nothrow => { b.items.push(1); val k = total(b); })(); return b.items.len;",
	"boxed_lambda": _XS + "val cb = core.callback0(| | nothrow => { xs.push(1); return 1; }); return cb.call();",
	"boxed_lambda_with_move_capture": _XS + "val cb = core.callback0(| | captures(move xs) nothrow => { xs.push(1); return read(xs); }); return cb.call();",
	"in_assert": _XS + "val r = &xs[0]; val k = *r; assert(xs.remove(0) == k); return k;",
	"in_if_in_match_arm": _XS + "val r = &xs[0]; match ys.pop() { Some(v) => { if v == *r { xs.push(9); } }, None => { } } return xs.len;",
	"in_for_in_match_arm": _XS + "match ys.pop() { Some(v) => { for x in ys { if *x == 2 { continue; } xs.push(*x); } }, None => { } } return xs.len;",
	"reborrow_ended": _XS + "val p = &mut xs; val r = &p[0]; val k = *r; xs.push(k); return k;",
	"reborrow_of_another_field": "var b = mk_bag(); val p = &mut b; val r = &p.items[0]; b.other.push(1); return *r;",
	"owner_read_during_shared_reborrow": _XS + "val p = &mut xs; val r = &p[0]; val k = xs.len; return *r + k;",
	"rebound_in_match_arm_then_ended": _XS + "var r = &ys[0]; match Optional::Some(1) { Some(v) => { r = &xs[0]; }, None => { } } val k = *r; xs.push(k); return k;",
	"rebound_in_match_arm_that_returns": _XS + "var zs = mk(); var r = &zs[0]; match ys.pop() { Some(v) => { r = &xs[0]; return *r; }, None => { } } xs.push(9); return *r;",
	"borrowed_again_in_match_arm": _XS + "var r = &ys[0]; val k = *r; ys.push(k); match ys.pop() { Some(v) => { r = &xs[0]; val z = *r; xs.push(z); }, None => { } } return k;",
	"value_of_ternary_ended": _XS + "val r = ys.len == 3 ? &xs[0] : &ys[0]; val k = *r; xs.push(k); return k;",
	"get_payload_ended": _XS + "match xs.get(0) { Some(p) => { val k = *p; xs.push(k); }, None => { } } return xs.len;",
	"get_payload_unused": _XS + "match xs.get(0) { Some(p) => { xs.push(9); }, None => { } } return xs.len;",
	"get_none_arm": _XS + "match xs.get(0) { Some(p) => { return *p; }, None => { xs.push(9); } } return xs.len;",
	"get_per_iteration": _XS + "var i = 0; while i < 3 { xs.push(9); match xs.get(i) { Some(p) => { i += *p; }, None => { break; } } } return i;",
	"get_mut_payload_then_insert": "var m = containers.hash_map<type Int, Int>(); val k = 1; match m.get_mut(k) { Some(v) => { *v = 2; }, None => { val o = m.insert(k, 1); } } return 0;",
	"payload_passed_to_a_call_that_keeps_nothing": _XS + "var o = Optional::Some(mk()); val k = match &o { Some(p) => { read(p) }, None => { 0 } }; o = Optional::Some(mk()); return k;",
	"moved_then_break": _XS + "while true { if ys.len == 3 { val z = move xs; break; } } return ys.len;",
	"moved_then_assigned_in_match_arm": _XS + "match ys.pop() { Some(v) => { val z = move xs; xs = mk(); }, None => { } } return xs.len;",
	"constant_in_match_arm": _XS + "match ys.pop() { Some(v) => { const K: Int = 3; if v == K { return K; } }, None => { } } return 0;",
	"for_item_read_before": _XS + "for x in xs { val k = *x; xs.push(k); break; } return xs.len;",
	"for_item_read_by_the_argument": _XS + "for x in xs { xs.push(*x); break; } return xs.len;",
	"for_item_unused": _XS + "for x in xs { xs.push(9); break; } return xs.len;",
	"for_item_copied_out_of_the_loop": _XS + "var last = 0; for x in xs { last = *x; } xs.push(last); return last;",
	"for_item_reference_ended": _XS + "var r = &ys[0]; for x in xs { r = x; } val k = *r; xs.push(k); return k;",
	"for_item_moved_array": _XS + "for x in xs { val k = *x; val z = move xs; return k + z.len; } return 0;",
	"for_same_array_twice": _XS + "var n = 0; for x in xs { for y in xs { n += *x * *y; } } xs.push(n); return n;",
	"for_in_match_arm": _XS + "match ys.pop() { Some(v) => { var n = 0; for x in xs { n += *x; } xs.push(n); }, None => { } } return 0;",
	"for_mutable_item_mutated": "var a: Array<Array<Int>> = []; a.push(mk()); for x in &mut a { x.push(2); } a.push(mk()); return a[0].len;",
	"for_loop_repeated": _XS + "var n = 0; while n < 3 { for x in xs { n += *x; } xs.push(n); } return n;",
	"arguments_read_the_array_twice": _XS + "val k = with_get(xs.get(0), xs.len) + with_ref(xs[0], xs[1]) + with_get(xs.get(0), read(xs)); xs.push(k); return k;",
	"argument_mutates_before_the_borrow": _XS + "return get_last(xs.remove(0), xs.get(0));",
	"argument_payload_value": _XS + "xs.set(0, match xs.get(1) { Some(p) => { *p }, None => { 0 } }); return add(match xs.get(0) { Some(p) => { *p }, None => { 0 } }, xs.remove(0));",
	"argument_borrow_ends_with_the_call": _XS + "return with_get(xs.get(0), 1) + xs.remove(0) + with_ref(unsafe { &xs[0] }, 1) + xs.remove(0);",
	"constructor_reads_the_array": _XS + "val h = Held(o = xs.get(0), n = xs.len); val n = h.n; xs.push(n); return n;",
	"replace_reads_the_array": _XS + "val a = mem.replace(xs[0], xs[1]); val b = mem.replace(xs[0], xs.len); mem.swap(xs[0], xs[1]); return a + b;",
	"index_reads_the_array": _XS + "xs[xs.len - 1] = xs[xs[1] - 1]; xs[0] = xs.remove(1); xs[0] += xs.remove(1); return xs[read(xs) - xs[0]];",
	"receiver_element_reads_the_array": "var bs = mk_bags(); val k = bs[0].count(bs.len) + bs[0].count(bs[1].items.len); bs[0].items.push(bs[1].items.len); bs.clear(); return k;",
	"get_index_changes_the_array": _XS + "var b = mk_bag(); val k = match xs.get(more(xs)) { Some(p) => { *p }, None => { 0 } }; return match b.items.get(b.items.remove(0)) { Some(p) => { *p + k }, None => { k } };",
	"get_receiver_element_reads_the_array": "var bs = mk_bags(); val k = match bs[0].items.get(bs.len) { Some(p) => { *p }, None => { 0 } }; val n = match bs[0].items.get(bs[1].items.len - 1) { Some(p) => { *p }, None => { 0 } }; bs.clear(); return k + n;",
	"reading_methods": _XS + "val r = &xs[0]; val a = xs.len() + xs.cap() + xs.capacity(); val d = xs.dup(); val g = xs.range(); val o = xs.get(1); return *r + a + d.len;",
}


_ACCEPTED_FUNCTIONS: dict[str, str] = {
	# The array is reached through `&mut`, so the binding that holds the reference need not be mutable.
	"reference_field_of_a_parameter": "fn a1(v: View) nothrow -> Int { v.r.push(1); v.r.push(2); return 0; }",
	"reference_field_in_lambda": "fn a2(v: View) nothrow -> Int { (| | nothrow => { v.r.push(1); })(); return 0; }",
	"argument_borrow_ends_with_a_throw": "fn a5() -> Int { var xs = mk(); try { val k = with_get(xs.get(0), unsafe { odd(1) }) + with_ref(xs[0], unsafe { odd(1) }); } catch { xs.push(1); } return xs.len; }",
	"generic_payload_value": "fn a6<T>(xs: &mut Array<T>, d: T) nothrow -> Int require T is core.Copy { xs.set(0, match xs.get(1) { Some(p) => { *p }, None => { d } }); return 0; }",
	"copy_parameter_in_unsafe_block": "fn a4<T>(r: &T) nothrow -> Optional<T> require T is core.Copy { unsafe { return Optional::Some(*r); } }",
	"payload_of_optional_reference": "fn a3(o: Optional<&mut Array<Int>>) nothrow -> Int { match o { Some(p) => { p.push(1); p.push(2); }, None => { } } return 0; }",
}


def _fn(site: str, body: str, throws: str = "nothrow ") -> str:
	return f"fn {site}() {throws}-> Int {{ {body} }}"


def _errors(tmp_path: Path, capsys: pytest.CaptureFixture[str], functions: dict[str, str]) -> tuple[int, dict[str, list[dict]], list[dict]]:
	"""Compile the one-line functions together; return the exit code, the errors per site and the errors elsewhere."""
	lines = _PRE.splitlines()
	site_by_line: dict[int, str] = {}
	for site, code in functions.items():
		lines.append(code)
		site_by_line[len(lines)] = site
	lines.append("pub fn main() nothrow -> Int { return 0; }")
	src = tmp_path / "main.drift"
	src.write_text("\n".join(lines) + "\n", encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", "--allow-unsafe", str(src), "--json"])
	out = capsys.readouterr().out
	by_site: dict[str, list[dict]] = {site: [] for site in functions}
	elsewhere: list[dict] = []
	for diag in json.loads(out)["diagnostics"] if out.strip() else []:
		if diag["severity"] == "error":
			by_site.get(site_by_line.get(diag.get("line"), ""), elsewhere).append(diag)
	return rc, by_site, elsewhere


def test_every_builtin_array_method_is_classified() -> None:
	assert set(_MUTATIONS) == ARRAY_MUTATING_METHODS, "a mutating built-in Array method needs a site here"
	assert set(ARRAY_METHOD_ARITY_TABLE) - ARRAY_MUTATING_METHODS == {"get", "ref_at"}, "decide whether the new built-in Array method mutates"


_REJECTED = {
	"element_borrow": {f"element_{m}": _fn(f"element_{m}", f"{_XS}val r = &xs[0]; {code} return *r;") for m, code in _MUTATIONS.items()},
	"whole_borrow": {f"whole_{m}": _fn(f"whole_{m}", f"{_XS}val r = &xs; {code} return r.len;") for m, code in _MUTATIONS.items()},
	"get_stored": {f"get_{m}": _fn(f"get_{m}", f"{_XS}val o = xs.get(0); {code.replace('val o', 'val z')} {_READ_O}") for m, code in _MUTATIONS.items()},
	"get_matched": {f"match_get_{m}": _fn(f"match_get_{m}", f"{_XS}return match xs.get(0) {{ Some(p) => {{ {code} *p }}, None => {{ 0 }} }};") for m, code in _MUTATIONS.items()},
	"for_item": {f"for_{m}": _fn(f"for_{m}", f"{_XS}for x in xs {{ {code} return *x; }} return 0;") for m, code in _MUTATIONS.items()},
	"get_argument": {f"arg_get_{m}": _fn(f"arg_get_{m}", f"{_XS}return with_get(xs.get(0), unsafe {{ {code} 1 }});") for m, code in _MUTATIONS.items()},
	"shapes": {**{site: _fn(site, body) for site, body in _REJECTED_SHAPES.items()}, **_REJECTED_FUNCTIONS},
	"library_containers": {site: _fn(site, body, throws="") for site, body in _REJECTED_LIBRARY.items()},
}


@pytest.mark.parametrize("group", list(_REJECTED))
def test_mutation_is_rejected_while_borrowed(tmp_path: Path, capsys: pytest.CaptureFixture[str], group: str) -> None:
	rc, by_site, elsewhere = _errors(tmp_path, capsys, _REJECTED[group])
	assert rc != 0
	wrong = {site: errs for site, errs in by_site.items() if not errs or any(e["phase"] != "borrowcheck" or "cannot take mutable borrow while borrow active on" not in e["message"] for e in errs)}
	assert not wrong, f"sites without the expected borrow conflict (site -> errors): {wrong}"
	assert not elsewhere, f"errors outside the sites (or without a line): {elsewhere}"


def test_mutation_is_accepted_without_a_live_borrow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# `range_mut()` borrows `xs`; a binding that is never used does so to the end of its scope, unless it is named `_..` (spec 3.10).
	functions = {
		**{f"unborrowed_{m}": _fn(f"unborrowed_{m}", f"{_XS}{code.replace('val o', 'val _o')} return xs.len;") for m, code in _MUTATIONS.items()},
		**{f"ended_{m}": _fn(f"ended_{m}", f"{_XS}val r = &xs[0]; val k = *r; {code} return k;") for m, code in _MUTATIONS.items()},
		**{f"get_ended_{m}": _fn(f"get_ended_{m}", f"{_XS}val q = xs.get(0); val k = match q {{ Some(p) => {{ *p }}, None => {{ 0 }} }}; {code} return k;") for m, code in _MUTATIONS.items()},
		**{site: _fn(site, body) for site, body in _ACCEPTED_SHAPES.items()},
		**_ACCEPTED_FUNCTIONS,
	}
	rc, by_site, elsewhere = _errors(tmp_path, capsys, functions)
	assert (rc, {site: errs for site, errs in by_site.items() if errs}, elsewhere) == (0, {}, [])


def test_shared_capture_cannot_be_mutated(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""`captures(&xs)` binds `xs: &Array<Int>` in the body (spec §22.2.2)."""
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {"shared": _fn("shared", _XS + "(| | captures(&xs) nothrow => { xs.push(1); })(); return xs.len;")})
	assert rc != 0
	assert "capture 'xs' is shared; capture &mut xs to mutate" in {e["message"] for e in by_site["shared"] + elsewhere}


def test_mutation_through_a_shared_reference_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""`v: &View` gives read access only, also to the array its `&mut` field points at."""
	_rc, by_site, elsewhere = _errors(tmp_path, capsys, {"shared": "fn shared(v: &View) nothrow -> Int { v.r.push(1); return 0; }"})
	assert ([e["message"] for e in by_site["shared"]], elsewhere) == (["cannot take mutable borrow of immutable binding 'v'"], [])


def test_mutating_a_moved_array_is_a_use_after_move(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	_rc, by_site, _elsewhere = _errors(tmp_path, capsys, {
		"moved": _fn("moved", _XS + "val z = move xs; xs.push(1); return z.len;"),
		"moved_in_match_arm": _fn("moved_in_match_arm", _XS + "match ys.pop() { Some(v) => { val z = move xs; }, None => { } } xs.push(1); return 0;"),
	})
	assert {site: [(e["code"], e["message"]) for e in errs] for site, errs in by_site.items()} == dict.fromkeys(by_site, [("E_USE_AFTER_MOVE", "use after move of 'xs'")])


def test_mutation_in_an_f_string_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""Apart from the others: a diagnostic in an f-string hole has a line counted from the hole."""
	_rc, by_site, elsewhere = _errors(tmp_path, capsys, {"hole": _fn("hole", _XS + 'val r = &xs[0]; val s = f"{xs.remove(0)}"; return *r;')})
	assert [e["message"] for e in by_site["hole"] + elsewhere] == ["cannot take mutable borrow while borrow active on 'xs'"]


def test_a_conflict_in_a_loop_is_reported_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	_rc, by_site, _elsewhere = _errors(tmp_path, capsys, {"loop": _fn("loop", _XS + "val r = &xs[0]; var i = 0; while i < 3 { match ys.pop() { Some(v) => { while i < v { xs.push(9); i += 1; } }, None => { } } } return *r;")})
	assert len(by_site["loop"]) == 1


def test_the_checker_marks_are_not_packaged() -> None:
	"""The consumer type-checks a packaged body again and marks its calls itself."""
	call = H.HMethodCall(receiver=H.HVar("xs"), method_name="push", args=[], mutates_receiver=True, borrows_receiver=True)
	assert not {"mutates_receiver", "borrows_receiver"} & set(_to_jsonable(call))


@pytest.mark.parametrize("fixture", ["array_mutate_after_borrow_ends", "array_mutate_across_control_flow"])
def test_mutation_after_the_borrow_ended_runs(tmp_path: Path, fixture: str) -> None:
	"""Compile-and-run companion over the e2e fixtures: the accepted forms lower and execute."""
	case = ROOT / "lang" / "tests" / "codegen" / "e2e" / fixture
	expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(case / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), run.stderr
