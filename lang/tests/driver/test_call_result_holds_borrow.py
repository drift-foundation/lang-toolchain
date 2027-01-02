# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""What a call returns keeps what it borrows borrowed (LANGUAGE_BUG regression, spec 3.10, and 8.3 for iterators).

With `fn text(self: &B) nothrow -> &String { return &self.s; }`, `val r = b.text(); b = make("2"); .. *r ..` compiled: the
borrow checker dropped the loan of the auto-borrowed receiver when the call ended, although the result carries it.  Assigning
`b` showed the new string through `r`; moving `b` made `r` read a value that was gone.

The mark `@` in a rejected function stands where the error must be: where the same error is reported for `val r = &b.s;`,
so at the `(` of a method call.  All of them are in one program, and so are all valid
functions: one compilation each.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

PRELUDE = """
module main;

import std.console as console;
import std.containers as containers;
import std.concurrent as conc;
import std.core as core;
import std.json as json;
import std.mem as mem;
import std.runtime as rt;
import std.iter as iter;
use trait iter.SinglePassIterator;
use trait iter.RandomAccessReadable;

struct B { pub s: String, pub n: Int }
struct View { pub r: &String }
struct Both { pub v: View, pub own: String }
struct Edit { pub b: &mut B }
struct Guard { pub r: &String }
struct Node { pub n: Int, pub next: Array<Node> }
struct Words { pub xs: &Array<String>, pub i: Int }

interface Text { fn itext(self: &Self) nothrow -> &String; }

implement B {
	pub fn text(self: &B) nothrow -> &String { return &self.s; }
	pub fn num(self: &B) nothrow -> &Int { return &self.n; }
	pub fn at(self: &B, i: Int) nothrow -> &String { return &self.s; }
	pub fn view(self: &B) nothrow -> View { return View(r = &self.s); }
	pub fn maybe(self: &B) nothrow -> Optional<&String> { return Optional::Some(&self.s); }
	pub fn guard(self: &B) nothrow -> Guard { return Guard(r = &self.s); }
	pub fn owned(self: &B) nothrow -> String { return self.s + "!"; }
	pub fn pick(self: &B, other: &String) nothrow -> &String { return other; }
	pub fn touch(self: &mut B) nothrow -> &String { self.n = self.n + 1; return &self.s; }
	pub fn text_mut(self: &mut B) nothrow -> &mut String { return &mut self.s; }
	pub fn edit(self: &mut B) nothrow -> Edit { return Edit(b = self); }
	pub fn set(self: &mut B, n: Int) nothrow -> Void { self.n = n; self.s = "a new string that lives on the heap"; }
}
implement Text for B { pub fn itext(self: &B) nothrow -> &String { return &self.s; } }
implement View { pub fn name(self: &View) nothrow -> &String { return self.r; } }
implement Both {
	pub fn inner(self: &Both) nothrow -> &View { return &self.v; }
	pub fn own_text(self: &Both) nothrow -> &String { return &self.own; }
}
implement core.Destructible for Guard { pub fn destroy(self: Guard) nothrow -> Void { console.println(f"end {self.r.byte_length()}"); } }
implement Node {
	pub fn first(self: &Node) nothrow -> &Node { return &self.next[0]; }
	pub fn first_mut(self: &mut Node) nothrow -> &mut Node { return &mut self.next[0]; }
	pub fn bump(self: &mut Node) nothrow -> Void { self.n = self.n + 1; }
}
implement Words {
	pub fn advance(self: &mut Words) nothrow -> Optional<&String> {
		if self.i >= self.xs.len() { return Optional::None(); }
		val k = self.i;
		self.i = k + 1;
		return Optional::Some(&self.xs[k]);
	}
}

// 6 bytes more than `a`.
fn make(a: String) nothrow -> B { return B(s = a + " owned", n = 1); }
fn id(i: Int) nothrow -> Int { return i; }
fn free_text(b: &B) nothrow -> &String { return &b.s; }
fn free_view(b: &B) nothrow -> View { return View(r = &b.s); }
fn free_mut(b: &mut B) nothrow -> &mut String { return &mut b.s; }
fn second(a: &B, b: &B) nothrow -> &String { return &b.s; }
fn same<T>(x: &T) nothrow -> &T { return x; }
fn through_interface(x: &Text) nothrow -> &String { return x.itext(); }
fn sum(a: &String, n: Int) nothrow -> Int { return a.byte_length() + n; }
fn take(b: B) nothrow -> Int { return b.n; }
fn finish(g: Guard) nothrow -> Int { return g.r.byte_length(); }
fn num_of(b: &B) nothrow -> Int { return b.n; }
fn apply(b: &B, f: Fn(&B) nothrow -> Int) nothrow -> Int { return f(b); }
struct Shelf { pub bs: Array<Sheet>, pub n: Int }
struct Sheet { pub xs: Array<String>, pub n: Int }
implement Shelf {
	pub fn names(self: &Shelf) nothrow -> containers.ArrayBorrowIter<String> { return iter.Iterable::iter(&self.bs[0].xs); }
	pub fn walk(self: &Shelf) nothrow -> Words { return Words(xs = &self.bs[0].xs, i = 0); }
	pub fn grow(self: &mut Shelf) nothrow -> Void { self.bs.push(words()); }
}
fn rows() nothrow -> Array<Array<Int>> { var xs: Array<Array<Int>> = []; xs.push([42, 2]); xs.push([7, 2]); return move xs; }
fn node(i: Int) nothrow -> json.JsonNode { return match json.parse(f"{{\\"a\\": {i}, \\"b\\": 2}}") { Ok(n) => { move n }, Err(e) => { json.JsonNode::Null() } }; }
fn words() nothrow -> Sheet { return Sheet(xs = ["1", "22"], n = 1); }
fn sheets() nothrow -> Array<Sheet> { var bs: Array<Sheet> = []; bs.push(words()); return move bs; }
fn shelf() nothrow -> Shelf { return Shelf(bs = sheets(), n = 1); }
// Runs over an array inside the one it is given; the types do not tell them apart.
fn inner_nodes(xs: &Array<Node>) nothrow -> containers.ArrayBorrowIter<Node> { return iter.Iterable::iter(&xs[0].next); }
interface Anew { fn anew(self: &mut Self) nothrow -> Void; }
implement Anew for Array<String> { pub fn anew(self: &mut Array<String>) nothrow -> Void { *self = ["3"]; } }
fn refill(xs: &mut Array<String>) nothrow -> Int { *xs = ["3"]; return 1; }
fn length(o: Optional<&String>) nothrow -> Int { match o { Some(x) => { return x.byte_length(); }, None => { return 0; } } }
implement iter.Iterable<Words, &String, Words> for Words { pub fn iter(self: Words) nothrow -> Words { return move self; } }
implement iter.SinglePassIterator<&String> for Words { pub fn next(self: &mut Words) nothrow -> Optional<&String> { return self.advance(); } }
// Holds an `&mut`: what it hands out is reached through that.
struct W { pub m: &mut Array<String>, pub seen: &String }
struct Outer { pub w: W }
implement W {
	pub fn cur(self: &W) nothrow -> &String { return &self.m[0]; }
	pub fn cur_mut(self: &mut W) nothrow -> &mut String { return &mut self.m[0]; }
	pub fn opt_mut(self: &mut W) nothrow -> Optional<&mut String> { return Optional::Some(&mut self.m[0]); }
	pub fn arr(self: &W) nothrow -> &Array<String> { return shared(self.m); }
	pub fn last_seen(self: &W) nothrow -> &String { return self.seen; }
	pub fn reset(self: &mut W) nothrow -> Int { *self.m = ["a new string that lives on the heap"]; return 0; }
}
fn shared(xs: &Array<String>) nothrow -> &Array<String> { return xs; }
fn free_opt_mut(w: &mut W) nothrow -> Optional<&mut String> { return w.opt_mut(); }
fn eat_w(w: W) nothrow -> Int { return w.m.len(); }
fn length_mut(o: Optional<&mut String>) nothrow -> Int { match o { Some(x) => { return x.byte_length(); }, None => { return 0; } } }
fn eat_scope(g: rt.ScopeGuard<String>) nothrow -> Int { return g.depth(); }
fn eat_lock(g: conc.MutexGuard<String>) nothrow -> Int { return 0; }
// What a callable in a parameter returns is not known in the function that calls it.
fn length_of(x: &String) nothrow -> Int { return x.byte_length(); }
fn ref_of(x: &String) nothrow -> &String { return x; }
fn view_of(b: &B) nothrow -> View { return b.view(); }
fn num_ref(b: &B, _s: &String) nothrow -> &Int { return &b.n; }
fn apply_ref(b: &B, f: Fn(&B) nothrow -> &String) nothrow -> &String { return f(b); }
fn by_value_first(f: Fn(&String) nothrow -> Int) nothrow -> Int { var a = ["1"]; val n = f(a[0]); a = ["22"]; return n * 100 + a[0].byte_length(); }
fn by_ref_before(f: Fn(&String) nothrow -> &String) nothrow -> Int { var a = ["1"]; val n = f(a[0]).byte_length(); a = ["22"]; return n * 100 + a[0].byte_length(); }
fn by_type(f: Fn(&B, &String) nothrow -> &Int) nothrow -> Int { val b = make("1"); var s = "22"; val r = f(b, s); s = "333"; return *r * 100 + s.byte_length(); }
fn leaf(n: Int) nothrow -> Node { val none: Array<Node> = []; return Node(n = n, next = move none); }
fn wrap(n: Int, c: Node) nothrow -> Node { var one: Array<Node> = []; one.push(move c); return Node(n = n, next = move one); }
""".lstrip()

WRITE, MOVE, MUT, READ = "cannot write to '{}' while it is borrowed", "cannot move '{}' while borrowed", "cannot take mutable borrow while borrow active on '{}'", "cannot read '{}' while it is mutably borrowed"

# name: (body, message, variable).  A body that starts with `fn` is the whole function.
REJECTED: dict[str, tuple[str, str, str]] = {
	# The receiver is a variable.
	"assign": ('var b = make("1"); val r = b.text(); @b = make("2"); return r.byte_length();', WRITE, "b"),
	"assign_field": ('var b = make("1"); val r = b.text(); @b.s = "2"; return r.byte_length();', WRITE, "b"),
	"move_away": ('val b = make("1"); val r = b.text(); val z = @move b; return r.byte_length() + z.n;', MOVE, "b"),
	"mut_method": ('var b = make("1"); val r = b.text(); b.set@(2); return r.byte_length();', MUT, "b"),
	"swapped": ('var b = make("1"); var c = make("2"); val r = b.text(); mem.swap(@b, c); return r.byte_length();', WRITE, "b"),
	"in_loop": ('var b = make("1"); val r = b.text(); var n = 0; while n < 9 { n = n + r.byte_length(); @b = make("2"); } return n;', WRITE, "b"),
	"copied_ref": ('var b = make("1"); val r = b.text(); val k = r; @b = make("2"); return k.byte_length();', WRITE, "b"),
	"never_used": ('var b = make("1"); val r = b.text(); @b = make("2"); return b.n;', WRITE, "b"),  # As for `val r = &b.s;`.
	"later_operand": ('val b = make("1"); return sum(b.text(), take(@move b));', MOVE, "b"),
	# The receiver is an element, with a number and with a leading dot as the argument.
	"element_push": ('var bs = [make("1")]; val r = bs[id(0)].at(1); @bs.push(make("2")); return r.byte_length();', MUT, "bs"),
	"element_assign": ('var bs = [make("1")]; val r = bs[id(0)].at(1); @bs[0] = make("2"); return r.byte_length();', WRITE, "bs"),
	"array_assign": ('var bs = [make("1")]; val r = bs[id(0)].at(1); @bs = [make("2")]; return r.byte_length();', WRITE, "bs"),
	"array_move": ('var bs = [make("1")]; val r = bs[id(0)].at(1); val z = @move bs; return r.byte_length() + z.len();', MOVE, "bs"),
	"dot_push": ('var bs = [make("1")]; val r = bs[id(0)].at(.n); @bs.push(make("2")); return r.byte_length();', MUT, "bs"),
	"dot_element_assign": ('var bs = [make("1")]; val r = bs[id(0)].at(.n); @bs[0] = make("2"); return r.byte_length();', WRITE, "bs"),
	"dot_array_assign": ('var bs = [make("1")]; val r = bs[id(0)].at(.n); @bs = [make("2")]; return r.byte_length();', WRITE, "bs"),
	"dot_array_move": ('var bs = [make("1")]; val r = bs[id(0)].at(.n); val z = @move bs; return r.byte_length() + z.len();', MOVE, "bs"),
	# The receiver is a reference.
	"through_mut_ref": ('var b = make("1"); val p = &mut b; val r = p.text(); @p.set(2); return r.byte_length();', MUT, "p"),
	"behind_ref": ('var b = make("1"); val p = &b; val r = p.text(); @b = make("2"); return r.byte_length();', WRITE, "b"),
	# An `&mut` receiver: a shared result borrows it `&`, an `&mut` in the result borrows it `&mut`.
	"mut_receiver": ('var b = make("1"); val r = b.touch(); @b = make("2"); return r.byte_length();', WRITE, "b"),
	"mut_result": ('var b = make("1"); val r = b.text_mut(); @b = make("2"); *r = "3"; return b.n;', WRITE, "b"),
	"mut_result_read": ('var b = make("1"); val r = b.text_mut(); @val n = b.n; *r = "3"; return n;', READ, "b"),
	"mut_in_struct": ('var b = make("1"); val e = b.edit(); @b = make("2"); e.b.n = 3; return b.n;', WRITE, "b"),
	# The result holds the reference.
	"in_struct": ('var b = make("1"); val v = b.view(); @b = make("2"); return v.r.byte_length();', WRITE, "b"),
	"in_struct_moved": ('val b = make("1"); val v = b.view(); val z = @move b; return v.r.byte_length() + z.n;', MOVE, "b"),
	"out_of_struct": ('var b = make("1"); val v = b.view(); val r = v.name(); @b = make("2"); return r.byte_length();', WRITE, "b"),
	"out_of_field": ('var b = make("1"); val h = Both(v = b.view(), own = "x"); val r = h.v.r; @b = make("2"); return r.byte_length();', WRITE, "b"),
	"chained": ('var b = make("1"); val r = b.view().name(); @b = make("2"); return r.byte_length();', WRITE, "b"),
	"deep": ('var b = make("1"); val h = Both(v = b.view(), own = "x"); val p = &h; val q = p.inner(); val r = q.name(); @b = make("2"); return r.byte_length();', WRITE, "b"),
	"into_field": ('val a = make("0"); var b = make("1"); var v = a.view(); v.r = b.text(); @b = make("2"); return v.r.byte_length();', WRITE, "b"),
	"in_optional": ('var b = make("1"); val o = b.maybe(); @b = make("2"); match o { Some(r) => { return r.byte_length(); }, None => { return 0; } }', WRITE, "b"),
	"matched_optional": ('var b = make("1"); match b.maybe() { Some(r) => { @b = make("2"); return r.byte_length(); }, None => { return 0; } }', WRITE, "b"),
	"in_array": ('var b = make("1"); val rs = [b.text()]; @b = make("2"); return rs[0].byte_length();', WRITE, "b"),
	"in_callback": ('var b = make("1"); val r = b.text(); val f = core.callback0(| | nothrow => r.byte_length()); @b = make("2"); return f.call();', WRITE, "b"),
	"in_struct_without_a_call": ('var xs = ["1"]; val v = View(r = &xs[0]); @xs = ["2"]; return v.r.byte_length();', WRITE, "xs"),
	# What the containers and the owning types of the standard library return.
	"deque_get": ('var d = containers.deque<type String>(); d.push_back("1"); val r = d.get(0); d.push_back@("2"); return length(r);', MUT, "d"),
	"hash_map_get": ('var m = containers.hash_map<type Int, String>(); m.insert(1, "1"); val r = m.get(1); m.insert@(2, "2"); return length(r);', MUT, "m"),
	"box_get": ('var b = core.box("1"); val r = b.get(); @b = core.box("2"); return r.byte_length();', WRITE, "b"),
	"arc_get": ('var b = conc.arc("1"); val r = b.get(); val z = @move b; return r.byte_length();', MOVE, "b"),
	# Free functions and other callees.
	"free_function": ('var b = make("1"); val r = free_text(b); @b = make("2"); return r.byte_length();', WRITE, "b"),
	"free_struct": ('val b = make("1"); val v = free_view(b); val z = @move b; return v.r.byte_length() + z.n;', MOVE, "b"),
	"free_mut": ('var b = make("1"); val r = free_mut(b); @b = make("2"); *r = "3"; return b.n;', WRITE, "b"),
	"second_parameter": ('val a = make("1"); var b = make("2"); val r = second(a, b); @b = make("3"); return r.byte_length();', WRITE, "b"),
	"generic": ('var b = make("1"); val r = same(b); @b = make("2"); return r.n;', WRITE, "b"),
	"behind_interface": ('var b = make("1"); val r = through_interface(&b); @b = make("2"); return r.byte_length();', WRITE, "b"),
	"function_value": ('val f: Fn(&B) nothrow -> &String = free_text; var b = make("1"); val r = f(b); @b = make("2"); return r.byte_length();', WRITE, "b"),
	# The guard of the standard library holds an `&mut` to its stack; use the stack through the guard (`g.depth()`).
	"scope_guard_read": ('var st = rt.scoped_stack<type String>(); val g = st.push("1"); val n = st.depth@(); return n;', "cannot take shared borrow while mutable borrow active on '{}'", "st"),
	"scope_guard_push": ('var st = rt.scoped_stack<type String>(); val g = st.push("1"); val h = st.push@("2"); return g.depth();', MUT, "st"),
	# An iterator of the standard library checks for a change when it is used (spec 8.3); what it handed out does not.
	"iterator_item": ('var m = containers.hash_map<type Int, String>(); m.insert(1, "1"); var it = m.iter(); val e = it.next(); m.insert@(2, "2"); match e { Some(x) => { return x.value.byte_length(); }, None => { return 0; } }', MUT, "m"),
	"iterator_moved": ('var m = containers.hash_map<type Int, String>(); m.insert(1, "1"); var it = m.iter(); val z = @move m; match it.next() { Some(_) => { return z.len(); }, None => { return 0; } }', MOVE, "m"),
	# That check reads the container, so the container must stay: no change of a value around it, and no replacement.
	"iterator_element_push": ('var bs = sheets(); var it = iter.Iterable::iter(&bs[0].xs); @bs.push(words()); return length(it.next());', MUT, "bs"),
	"iterator_element_pop": ('var bs = sheets(); var it = iter.Iterable::iter(&bs[0].xs); val _ = @bs.pop(); return length(it.next());', MUT, "bs"),
	"iterator_element_assign": ('var bs = sheets(); var it = iter.Iterable::iter(&bs[0].xs); @bs[0] = words(); return length(it.next());', WRITE, "bs"),
	"iterator_field_method": ('var s = shelf(); var it = iter.Iterable::iter(&s.bs[0].xs); s.grow@(); return length(it.next());', MUT, "s"),
	"iterator_through_ref": ('var s = shelf(); val p = &mut s; var it = iter.Iterable::iter(&p.bs[0].xs); @p.grow(); return length(it.next());', MUT, "p"),
	"iterator_of_accessor": ('var s = shelf(); var it = s.names(); s.grow@(); return length(it.next());', MUT, "s"),
	"iterator_of_accessor_of_array": ('var t: Array<Node> = []; t.push(wrap(1, leaf(2))); var it = inner_nodes(t); @t.push(leaf(3)); match it.next() { Some(x) => { return x.n; }, None => { return 0; } }', MUT, "t"),
	"iterator_replaced": ('var xs = ["1"]; var it = iter.Iterable::iter(&xs); @xs = ["2"]; return length(it.next());', WRITE, "xs"),
	"iterator_replaced_by_callee": ('var xs = ["1"]; var it = iter.Iterable::iter(&xs); @val n = refill(xs); return length(it.next()) + n;', MUT, "xs"),
	"iterator_replaced_by_own_method": ('var xs = ["1"]; var it = iter.Iterable::iter(&xs); xs.anew@(); return length(it.next());', MUT, "xs"),
	"iterator_replaced_through_ref": ('var xs = ["1"]; var it = iter.Iterable::iter(&xs); val p = @&mut xs; *p = ["2"]; return length(it.next());', MUT, "xs"),
	# Also when the change keeps the container where it is, and for an element write.
	"iterator_push": ('var xs = ["1"]; var it = iter.Iterable::iter(&xs); @xs.push("2"); return length(it.next());', MUT, "xs"),
	"iterator_reserve": ('var xs = ["1"]; var it = iter.Iterable::iter(&xs); @xs.reserve(1); return length(it.next());', MUT, "xs"),
	"iterator_element_write": ('var xs = ["1"]; var it = iter.Iterable::iter(&xs); @xs[0] = "2"; return length(it.next());', WRITE, "xs"),
	"iterator_insert": ('var m = containers.hash_map<type Int, String>(); m.insert(1, "1"); var it = m.iter(); m.insert@(2, "2"); match it.next() { Some(x) => { return x.value.byte_length(); }, None => { return 0; } }', MUT, "m"),
	"iterator_through_ref_reserve": ('var xs = ["1", "22"]; val p = &mut xs; var it = iter.Iterable::iter(p); @p.reserve(1); return length_mut(it.next());', MUT, "p"),
	"range_push": ('var xs = [1]; val v = xs.range(); @xs.push(2); return try v.len() catch { 0 };', MUT, "xs"),
	"loop_push": ('var xs = ["1", "22"]; var n = 0; for x in &xs { n = n + x.byte_length(); @xs.push("3"); } return n;', MUT, "xs"),
	"loop_element_write": ('var xs = [1, 2]; var n = 0; for x in &xs { n = n * 10 + *x; @xs[1] = 7; } return n;', WRITE, "xs"),
	"loop_push_then_maybe_break": ('var xs = ["1", "22"]; var n = 0; for x in &xs { n = n + x.byte_length(); @xs.push("3"); if n > 1 { break; } } return n;', MUT, "xs"),
	"loop_change_in_match_arm": ('var xs = [1, 2]; var n = 0; for x in &xs { match *x { 1 => { @xs.push(3); }, default => { n = n + 1; } } } return n;', MUT, "xs"),
	"loop_over_entries": ('var n = node(1); var s = 0; for e in n.entries() { s = s + e.key.byte_length(); @n = node(2); } return s;', WRITE, "n"),
	# An `&mut` into the container, made before or during the iteration, and used between two items.
	"mut_ref_before_iterator": ('var xs = rows(); val q = &mut xs[0]; var it = iter.Iterable::iter(@&xs); match it.next() { Some(a) => { val e = &a[0]; *q = [1]; return *e; }, None => { return 98; } }', "cannot take shared borrow while mutable borrow active on '{}'", "xs"),
	"mut_ref_under_iterator": ('var xs = rows(); var it = iter.Iterable::iter(&xs); val q = @&mut xs[0]; match it.next() { Some(a) => { val e = &a[0]; *q = [1]; return *e; }, None => { return 98; } }', MUT, "xs"),
	"mut_ref_under_map_iterator": ('var m = containers.hash_map<type Int, String>(); m.insert(1, "1"); var it = m.iter(); val q = m.get_mut@(1); match it.next() { Some(e) => { val n = length_mut(move q); return e.value.byte_length() + n; }, None => { return 98; } }', MUT, "m"),
	"mut_ref_kept_over_rounds": ('var xs = rows(); var ys = rows(); var q = &mut ys[0]; var s = 0; var i = 0; for x in &xs { val e = &x[0]; *q = [1]; s = *e; i = i + 1; if i < 2 { q = @&mut xs[i]; } } return s;', MUT, "xs"),
	"loop_element_push": ('var bs = sheets(); var n = 0; for x in &bs[0].xs { n = n + x.byte_length(); @bs.push(words()); } return n;', MUT, "bs"),
	"loop_replaced": ('var xs = ["1", "22"]; var n = 0; for x in &xs { n = n + x.byte_length(); @xs = ["3"]; } return n;', WRITE, "xs"),
	"loop_over_own_iterable": ('var s = shelf(); var n = 0; for x in s.walk() { n = n + x.byte_length(); s.grow@(); } return n;', MUT, "s"),
	# Lambda bodies.
	"in_immediate_lambda": ('var b = make("1"); return (| | => { val r = b.text(); b.set@(2); return r.byte_length(); })();', MUT, "b"),
	"in_stored_lambda": ('val f: Fn(&mut B) nothrow -> Int = |b: &mut B| nothrow => { val r = b.text(); @b.set(2); return r.byte_length(); }; var b = make("1"); return f(b);', MUT, "b"),
	# Reached through a `&mut` that the operand holds: the operand itself stays borrowed.
	"through_held_mut": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val r = w.cur(); w.reset@(); return r.byte_length();', MUT, "w"),
	"through_held_mut_mut": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val r = w.cur_mut(); w.reset@(); return r.byte_length();', MUT, "w"),
	"through_held_mut_optional": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val r = w.opt_mut(); w.reset@(); return length_mut(move r);', MUT, "w"),
	"through_held_mut_matched": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); match w.opt_mut() { Some(q) => { val z = w.reset@(); return q.byte_length() + z; }, None => { return 99; } }', MUT, "w"),
	"through_held_mut_free": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val r = free_opt_mut(w); w.reset@(); return length_mut(move r);', MUT, "w"),
	"through_held_mut_moved": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val r = w.opt_mut(); val z = eat_w(@move w); return length_mut(move r) + z;', MOVE, "w"),
	"through_held_mut_twice": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val r = w.opt_mut(); val q = w.opt_mut@(); return length_mut(move r) + length_mut(move q);', MUT, "w"),
	"through_held_mut_field": ('val t = "t"; var xs = ["1"]; var o = Outer(w = W(m = &mut xs, seen = &t)); val r = o.w.cur(); o.w.reset@(); return r.byte_length();', MUT, "o"),
	"through_held_mut_element": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val r = &w.arr()[0]; w.reset@(); return r.byte_length();', MUT, "w"),
	"through_held_mut_ref": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val p = &mut w; val r = p.cur(); @p.reset(); return r.byte_length();', MUT, "p"),
	"two_items_of_mut_iterator": ('var xs = [1, 2]; val p = &mut xs; var it = iter.Iterable::iter(p); val a = it.next(); val b = it.next@(); match a { Some(x) => { *x = 5; }, None => { } } match b { Some(x) => { return *x; }, None => { return 0; } }', MUT, "it"),
	"scope_guard_peek_mut_push": ('var st = rt.scoped_stack<type String>(); var g = st.push("1"); val a = g.peek_mut(); val g2 = g.push@("2"); return length_mut(move a);', MUT, "g"),
	"scope_guard_peek_mut_twice": ('var st = rt.scoped_stack<type String>(); var g = st.push("1"); val a = g.peek_mut(); val b = g.peek_mut@(); return length_mut(move a) + length_mut(move b);', MUT, "g"),
	"scope_guard_nested": ('var st = rt.scoped_stack<type String>(); var g1 = st.push("1"); var g2 = g1.push("22"); val a = g2.peek(); val z = eat_scope(@move g1); return length(a) + z;', MOVE, "g1"),
	"lock_guard_moved": ('val mx = conc.mutex("1"); var g = mx.lock(); val r = g.get_mut(); val z = eat_lock(@move g); return r.byte_length() + z;', MOVE, "g"),
	"box_dropped": ('var b = rt.type_box("1"); val r = rt.downcast<type String>(&b); @b = rt.type_box("2"); return length(r);', WRITE, "b"),
	# The called function is a parameter: it may return a reference out of every argument that has one of that type.
	"callable_parameter": ('fn callable_parameter(f: Fn(&String) nothrow -> &String) nothrow -> Int { var a = ["1"]; val r = f(a[0]); @a = ["2"]; return r.byte_length(); }', WRITE, "a"),
	"callable_parameter_struct": ('fn callable_parameter_struct(f: Fn(&B) nothrow -> View) nothrow -> Int { var b = make("1"); val v = f(b); @b = make("2"); return v.r.byte_length(); }', WRITE, "b"),
	"callable_parameter_either": ('fn callable_parameter_either(f: Fn(&B, &String) nothrow -> &String) nothrow -> Int { val b = make("1"); var s = "2"; val r = f(b, s); @s = "3"; return r.byte_length(); }', WRITE, "s"),
	"callable_parameter_callback": ('fn callable_parameter_callback(f: core.Callback1<&B, View>) nothrow -> Int { var b = make("1"); val v = f.call(b); @b = make("2"); return v.r.byte_length(); }', WRITE, "b"),
	"callable_parameter_passed_on": ('fn callable_parameter_passed_on(f: Fn(&B) nothrow -> &String) nothrow -> Int { var b = make("1"); val r = apply_ref(b, f); @b = make("2"); return r.byte_length(); }', WRITE, "b"),
	"callable_parameter_of_ref": ('fn callable_parameter_of_ref(b: &mut B, f: Fn(&B) nothrow -> &String) nothrow -> Int { val r = f(b); @b.set(2); return r.byte_length(); }', MUT, "b"),
	# The destructor of the result reads the reference at the end of the scope, or where the value was moved to.
	"destructor": ('var b = make("1"); val g = b.guard(); val n = g.r.byte_length(); @b = make("2"); return n;', WRITE, "b"),
	"destructor_moved": ('val b = make("1"); val g = b.guard(); val z = @move b; return z.n;', MOVE, "b"),
	"destructor_maybe_moved": ('var b = make("1"); val g = b.guard(); var n = 0; match id(1) { 1 => { n = finish(move g); }, default => { } } @b = make("2"); return n;', WRITE, "b"),
}

# name: (body, result)
VALID: dict[str, tuple[str, int]] = {
	# The last use is before the change.
	"used_before_assign": ('var b = make("1"); val r = b.text(); val n = r.byte_length(); b = make("22"); return n * 100 + b.s.byte_length();', 708),
	"used_before_move": ('val b = make("1"); val r = b.text(); val n = r.byte_length(); val z = move b; return n * 100 + z.n;', 701),
	"used_before_mut_method": ('var b = make("1"); val r = b.text(); val n = r.byte_length(); b.set(2); return n * 100 + b.n;', 702),
	"used_before_push": ('var bs = [make("1")]; val r = bs[id(0)].at(.n); val n = r.byte_length(); bs.push(make("2")); bs[0] = make("3"); bs = [make("4")]; return n * 100 + bs.len();', 701),
	"used_on_other_branch": ('var b = make("1"); val r = b.text(); var n = 0; if id(1) == 1 { n = r.byte_length(); } else { b = make("22"); } return n;', 7),
	"optional_before_assign": ('var b = make("1"); var n = 0; match b.maybe() { Some(r) => { n = r.byte_length(); }, None => { } } b = make("22"); return n * 100 + b.s.byte_length();', 708),
	"struct_before_move": ('val b = make("1"); val v = b.view(); val n = v.name().byte_length(); val z = move b; return n * 100 + z.n;', 701),
	"ref_rebound": ('var b = make("1"); val c = make("22"); var r = b.text(); r = c.text(); b = make("333"); return r.byte_length() * 100 + b.s.byte_length();', 809),
	"last_use_in_f_string": ('var b = make("1"); val e = b.edit(); val s = f"{num_of(e.b)}{b.n}"; return s.byte_length();', 2),
	"operand_then_assign": ('var b = make("1"); val n = sum(b.text(), b.n); b = make("22"); return n * 100 + b.n;', 801),
	# The result does not borrow the receiver.
	"owned_result": ('var b = make("1"); val s = b.owned(); b = make("22"); return s.byte_length() * 100 + b.s.byte_length();', 808),
	"copied_result": ('var b = make("1"); val n = *b.num(); b.set(5); return n * 100 + b.n;', 105),
	"other_parameter": ('val o = "other"; var b = make("1"); val r = b.pick(o); b = make("22"); val z = move b; return r.byte_length() * 100 + z.n;', 501),
	"first_parameter": ('var a = make("1"); val b = make("22"); val r = second(a, b); a = make("333"); return r.byte_length() * 100 + a.s.byte_length();', 809),
	"key_of_map": ('var m = containers.hash_map<type Int, String>(); m.insert(1, "1"); var k = 1; val r = m.get(k); k = 2; return length(r) * 10 + k;', 12),
	"plain_result_of_callable": ('var b = make("1"); val n = apply(b, num_of); b.set(5); return n * 100 + b.n;', 105),
	# Only the view was borrowed or changed, not what it points at.
	"view_reassigned": ('val b = make("1"); val c = make("22"); var v = b.view(); val r = v.name(); v = c.view(); return r.byte_length() * 100 + v.name().byte_length();', 708),
	"view_behind_ref_reassigned": ('val b = make("1"); val c = make("22"); var v = b.view(); val p = &v; val r = p.name(); v = c.view(); return r.byte_length() * 100 + v.r.byte_length();', 708),
	"own_field_of_view": ('var b = make("1"); val h = Both(v = b.view(), own = "own"); val r = h.own_text(); b = make("22"); return r.byte_length() * 100 + b.s.byte_length();', 308),
	"through_temporary_ref": ('val b = make("1"); var h = Both(v = b.view(), own = "own"); val r = h.inner().name(); h.own = "4444"; return r.byte_length() * 100 + h.own.byte_length();', 704),
	# A shared result of an `&mut` method lets the receiver be read.
	"read_after_mut_method": ('var b = make("1"); val r = b.touch(); return r.byte_length() * 100 + b.n;', 702),
	"mut_result_then_method": ('var b = make("1"); val r = b.text_mut(); *r = "4444"; b.n = 5; return b.s.byte_length() * 100 + b.n;', 405),
	# A reference that moves on, and a reference to another place.
	"cursor": ('val t = wrap(1, wrap(2, leaf(3))); var c = &t; while c.next.len() > 0 { c = c.first(); } return c.n;', 3),
	"mut_cursor": ('var t = wrap(1, wrap(2, leaf(3))); var c = &mut t; while c.next.len() > 0 { c = c.first_mut(); c.bump(); } t.bump(); return t.n * 100 + t.next[0].next[0].n;', 204),
	"mut_ref_rebound": ('var b = make("1"); var c = make("22"); var p = &mut b; val r = p.text(); p = &mut c; p.n = 5; return r.byte_length() * 100 + c.n;', 705),
	"ref_rebound_by_call": ('val b = make("1"); val c = make("22"); var p = &b; val r = &p.s; p = same(c); return r.byte_length() * 100 + p.s.byte_length();', 708),
	"items_of_iterator": ('var xs = ["1", "22"]; var it = Words(xs = &xs, i = 0); val a = it.next(); val b = it.next(); var n = 0; match a { Some(x) => { n = x.byte_length(); }, None => { } } match b { Some(x) => { n = n * 10 + x.byte_length(); }, None => { } } xs.push("333"); return n * 100 + xs.len();', 1203),
	"iterator_then_change": ('var xs = [1, 2]; var it = iter.Iterable::iter(&xs); var n = 0; match it.next() { Some(x) => { n = *x; }, None => { } } xs[1] = 7; xs.push(3); return n * 100 + xs[1] * 10 + xs.len();', 173),
	"iterator_and_read": ('val xs = ["1", "22"]; var it = iter.Iterable::iter(&xs); val n = length(it.next()); return n * 100 + xs.len() * 10 + length(it.next());', 122),
	"mut_ref_after_iterator": ('var xs = rows(); var n = 0; { var it = iter.Iterable::iter(&xs); match it.next() { Some(a) => { val e = &a[0]; n = *e; }, None => { } } } val q = &mut xs[0]; *q = [1]; val p = &xs[0]; return n * 100 + p[0];', 4201),
	"range_then_push": ('var xs = [1]; val v = xs.range(); val n = try v.len() catch { 0 }; xs.push(2); return n * 100 + xs.len();', 102),
	# A loop that is left after the change does not use its iterator again.
	"loop_push_and_break": ('var xs = [1, 2]; var n = 0; for x in &xs { n = n * 10 + *x; xs.push(3); break; } return n * 100 + xs.len();', 103),
	"loop_push_and_return": ('var xs = [1, 2]; for x in &xs { if *x == 2 { xs.push(3); return xs.len(); } } return 0;', 3),
	"loop_write_and_break": ('var xs = [1, 2]; for x in &xs { if *x == 1 { xs[1] = 7; break; } } return xs[1];', 7),
	"loop_over_entries_and_break": ('var n = node(1); var s = 0; for e in n.entries() { s = s + e.key.byte_length(); n = node(2); break; } return s;', 1),
	"loop_then_change": ('var xs = [1, 2]; var add = 0; for x in &xs { add = add + *x; } xs.push(add); return xs[2];', 3),
	"loop_by_index_changes": ('var xs = [1, 2]; var i = 0; while i < xs.len() { xs[i] = xs[i] + 1; i = i + 1; } return xs[0] * 10 + xs[1];', 23),
	# Reached through a `&mut` that the operand holds: free again after the last use; a shared reference copied out is free.
	"held_mut_used_before": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val n = w.cur().byte_length(); w.reset(); val m = length_mut(w.opt_mut()); val k = length_mut(w.opt_mut()); return n * 10000 + m * 100 + k;', 13535),
	"held_mut_shared_copied_out": ('val t = "t"; var xs = ["1"]; var w = W(m = &mut xs, seen = &t); val r = w.last_seen(); w.reset(); return r.byte_length() * 100 + w.m.len();', 101),
	"items_of_mut_iterator_in_turn": ('var xs = [1, 2]; val p = &mut xs; var it = iter.Iterable::iter(p); match it.next() { Some(x) => { *x = 5; }, None => { } } match it.next() { Some(x) => { *x = 6; }, None => { } } return xs[0] * 10 + xs[1];', 56),
	"popped_ref_is_free": ('val b = make("1"); var d = containers.deque<type &String>(); d.push_back(b.text()); d.push_back(b.text()); val r = d.pop_front(); d.push_back(b.text()); return length(move r);', 7),
	"scope_guard_peek_then_push": ('var st = rt.scoped_stack<type String>(); var g = st.push("1"); val n = length_mut(g.peek_mut()); val g2 = g.push("22"); return n * 10 + g2.depth();', 12),
	"lock_guard_value_read_again": ('val mx = conc.mutex(3); var g = mx.lock(); while *g.get_mut() > 1 { val v = g.get_mut(); *v = *v - 1; } return *g.get_mut();', 1),
	"box_read_before": ('var b = rt.type_box("1"); val n = length(rt.downcast<type String>(&b)); b = rt.type_box("22"); return n * 10 + length(rt.downcast<type String>(&b));', 12),
	# A callable in a parameter: what it returns is used before the change, holds no reference, or cannot come from there.
	"callable_parameter_value": ('return by_value_first(length_of);', 102),
	"callable_parameter_before": ('return by_ref_before(ref_of);', 102),
	"callable_parameter_other_type": ('return by_type(num_ref);', 103),
	"iterator_of_accessor_before": ('var s = shelf(); var it = s.names(); val n = length(it.next()); s.grow(); return n * 100 + s.bs.len();', 102),
	"iterator_and_other_field": ('var s = shelf(); var it = iter.Iterable::iter(&s.bs[0].xs); s.n = 5; return length(it.next()) * 100 + s.n;', 105),
	"loop_over_own_iterable_then_change": ('var s = shelf(); var n = 0; for x in s.walk() { n = n + x.byte_length(); } s.grow(); return n * 100 + s.bs.len();', 302),
	# The destructor has run, or runs elsewhere.
	"destructor_in_block": ('var b = make("1"); var n = 0; { val g = b.guard(); n = g.r.byte_length(); } b = make("22"); return n * 100 + b.s.byte_length();', 708),
	"destructor_in_loop": ('var b = make("1"); var n = 0; while n < 9 { { val g = b.guard(); n = n + g.r.byte_length(); } b = make("22"); } return n;', 15),
	"destructor_ran_in_callee": ('var b = make("1"); val g = b.guard(); val h = move g; val n = finish(move h); b = make("22"); return n * 100 + b.s.byte_length();', 708),
}


def _driftc(tmp_path: Path, source: str) -> tuple[int, list[dict]]:
	main_file = tmp_path / "main.drift"
	main_file.write_text(source)
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "-M", str(tmp_path), str(main_file), "-o", str(tmp_path / "bin"), "--json"], cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.stdout.strip(), cp.stderr[-3000:]
	return cp.returncode, json.loads(cp.stdout)["diagnostics"]


@pytest.fixture(scope="module")
def rejected(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, tuple[int, int]], dict[str, list[dict]]]:
	"""Where each function has its mark, and the errors found in it."""
	lines = PRELUDE.splitlines()
	marks: dict[str, tuple[int, int]] = {}
	by_line: dict[int, str] = {}
	for name, (body, _message, _var) in REJECTED.items():
		head, tail = (body if body.startswith("fn ") else f"fn {name}() nothrow -> Int {{ {body} }}").split("@")
		lines.append(head + tail)
		marks[name] = (len(lines), len(head) + 1)
		by_line[len(lines)] = name
	lines.append("pub fn main() nothrow -> Int { return " + " + ".join(f"{name}()" for name, (body, _message, _var) in REJECTED.items() if not body.startswith("fn ")) + "; }")
	code, diags = _driftc(tmp_path_factory.mktemp("rejected"), "\n".join(lines) + "\n")
	assert code == 1
	# Another error in one of the functions would hide those of the borrow checker in all of them.
	assert {d["phase"] for d in diags} <= {"borrowcheck"}, diags
	found: dict[str, list[dict]] = {name: [] for name in REJECTED}
	for diag in diags:
		if diag["severity"] == "error":
			assert diag["line"] in by_line, diag
			found[by_line[diag["line"]]].append(diag)
	return marks, found


@pytest.mark.parametrize("name", list(REJECTED))
def test_a_change_while_the_result_is_used_is_rejected(rejected, name: str) -> None:
	marks, found = rejected
	_body, message, var = REJECTED[name]
	assert [(d["phase"], d["message"], d["line"], d["column"]) for d in found[name]] == [("borrowcheck", message.format(var), *marks[name])]


def test_valid_uses_compile_and_run(tmp_path: Path) -> None:
	functions = [f"fn {name}() nothrow -> Int {{ {body} }}" for name, (body, _result) in VALID.items()]
	checks = [f'\tif {name}() != {result} {{ console.println("{name}"); bad = bad + 1; }}' for name, (_body, result) in VALID.items()]
	source = PRELUDE + "\n".join([*functions, "pub fn main() nothrow -> Int {", "\tvar bad = 0;", *checks, "\treturn bad == 0 ? 42 : 1;", "}"]) + "\n"
	code, diags = _driftc(tmp_path, source)
	assert (code, [d for d in diags if d["severity"] == "error"]) == (0, [])
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	# The guards of the last three functions: one, two and one destructor, each while `b` still has the value it borrows.
	assert (run.returncode, run.stdout.split()) == (42, ["end", "7", "end", "7", "end", "8", "end", "7"]), (run.stdout, run.stderr[:1500])


# name: (parameters, body with `@` where the error is, message).  The result of `g.get_mut()` is valid until `g` unlocks.
GUARD_GONE: dict[str, tuple[str, str]] = {
	"guard_returned_from": ('fn guard_returned_from(mx: &conc.Mutex<String>) nothrow -> &mut String { var g = mx.lock(); @return g.get_mut(); }', "reference return must be derived from a reference parameter (MVP escape rule)"),
	"guard_stored_through": ('fn guard_stored_through(mx: &conc.Mutex<String>, o: &mut Optional<&mut String>) nothrow -> Int { var g = mx.lock(); @*o = Optional::Some(g.get_mut()); return 0; }', "cannot store a reference to 'g' through parameter 'o': 'g' does not outlive the call"),
	"guard_in_match_arm": ('fn guard_in_match_arm(mx: &conc.Mutex<String>) nothrow -> Int { val r = match id(1) { default => { var g = mx.lock(); g.get_mut@() } }; return r.byte_length(); }', "the value of this block holds a reference to 'g', which does not outlive the block (MVP escape rule)"),
	"guard_in_inner_block": ('fn guard_in_inner_block(mx: &conc.Mutex<String>) nothrow -> Int { var z = "z"; var r = &mut z; { var g = mx.lock(); @r = g.get_mut(); } return r.byte_length(); }', "cannot store a reference to 'g' in 'r': 'g' does not live as long as 'r'"),
}

GUARD_ALIVE = """
fn in_place(mx: &conc.Mutex<String>) nothrow -> Int { var g = mx.lock(); val r = g.get_mut(); *r = "4444"; return r.byte_length(); }
fn rebound(mx: &conc.Mutex<String>) nothrow -> Int { var z = "z"; var r = &mut z; var g = mx.lock(); r = g.get_mut(); return r.byte_length(); }
fn copied_out(mx: &conc.Mutex<String>) nothrow -> Int { return match id(1) { default => { var g = mx.lock(); g.get_mut().byte_length() } }; }
pub fn main() nothrow -> Int { val mx = conc.mutex("1"); return copied_out(mx) * 100 + in_place(mx) * 10 + rebound(mx); }
"""


def test_a_reference_out_of_a_guard_does_not_outlive_the_guard(tmp_path: Path) -> None:
	lines = PRELUDE.splitlines()
	want: list[tuple] = []
	for body, message in GUARD_GONE.values():
		head, tail = body.split("@")
		lines.append(head + tail)
		want.append(("typecheck", message, len(lines), len(head) + 1))
	code, diags = _driftc(tmp_path, "\n".join([*lines, "pub fn main() nothrow -> Int { return 0; }", ""]))
	assert code == 1 and [(d["phase"], d["message"], d["line"], d["column"]) for d in diags if d["severity"] == "error"] == want, diags


def test_a_reference_out_of_a_guard_is_used_while_the_guard_lives(tmp_path: Path) -> None:
	code, diags = _driftc(tmp_path, PRELUDE + GUARD_ALIVE)
	assert (code, [d for d in diags if d["severity"] == "error"]) == (0, [])
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 144, (run.returncode, run.stderr[:1500])
