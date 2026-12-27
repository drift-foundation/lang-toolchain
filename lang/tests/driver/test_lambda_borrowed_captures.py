# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A borrowed capture of a lambda is a reference to the captured value, never a second value (spec §22.2, §4.13).

An implicitly captured value that the body only reads is captured `&`, one that it changes `&mut`; `captures(&x)` and
`captures(&mut x)` spell the same.  The lambda body loaded such a capture into a local of its own and destroyed it on
return: a valid program ran a destructor twice or freed an array twice, and `captures(&x)` did not build.  A captured
binding that is itself a reference (`p: &mut Array<Int>`) was read one level short, and `p.len` stopped the compiler.
Capture inference took `bump(p)`, with `p: &mut Int`, for a read of `p`; it reborrows `p` mutably.

Every value must be destroyed exactly once, by its owner, and a change made in the body must be visible to the owner.
"""
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
import std.console as console;
// `R` has no other drop work than its destructor; `D` also frees a string and an array.
pub struct R { pub n: Int }
implement core.Destructible for R { pub fn destroy(self: R) nothrow -> Void { console.println("destroy"); } }
pub struct D { pub n: Int, pub s: String, pub xs: Array<Int> }
implement core.Destructible for D { pub fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
pub struct N { pub n: Int, pub s: String }
pub struct W { pub d: D, pub k: Int }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb", xs = [n, 2]); }
fn mkn(n: Int) nothrow -> N { return N(n = n, s = "aa" + "bb"); }
fn read(r: &R) nothrow -> Int { return r.n; }
fn peek(d: &D) nothrow -> Int { return d.n + d.s.byte_length() + d.xs.len; }
fn peekn(d: &N) nothrow -> Int { return d.n + d.s.byte_length(); }
fn setd(d: &mut D) nothrow -> Void { d.n = d.n + 1; d.xs.push(5); }
fn sum(xs: &Array<Int>) nothrow -> Int { var t = 0; for x in xs { t = t + *x; } return t; }
fn slen(xs: &Array<String>) nothrow -> Int { return xs[0].byte_length() + xs.len; }
fn bump(x: &mut Int) nothrow -> Void { *x = *x + 1; }
fn grow(xs: &mut Array<Int>) nothrow -> Void { xs.push(9); }
fn apf<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return f.call(); }
"""

# case -> (declarations, body of the case function, exit code, times `destroy` is printed).
_CASES: dict[str, tuple[str, str, int, int]] = {
	"implicit_struct": ('', 'val d = mk(3); return (| | nothrow => { return peek(d); })();', 9, 1),
	"implicit_scalar_dtor": ('', 'val r = R(n = 3); return (| | nothrow => { return read(r); })();', 3, 1),
	"explicit_ref": ('', 'val d = mk(3); return (| | captures(&d) nothrow => { return peek(d); })();', 9, 1),
	"explicit_ref_field": ('', 'val d = mk(3); return (| | captures(&d) nothrow => { return d.n + d.s.byte_length(); })();', 7, 1),
	"explicit_mut": ('', 'var d = mk(3); (| | captures(&mut d) nothrow => { setd(d); })(); return peek(d);', 11, 1),
	"explicit_mut_replace": ('', 'var d = mk(3); (| | captures(&mut d) nothrow => { d = mk(5); })(); return peek(d);', 11, 2),
	"implicit_mut_bare": ('', 'var d = mk(3); (| | nothrow => { setd(d); })(); return peek(d);', 11, 1),
	"implicit_replace": ('', 'var d = mk(3); (| | nothrow => { d = mk(5); })(); return peek(d);', 11, 2),
	"implicit_array": ('', 'val v: Array<Int> = [4, 5]; return (| | nothrow => { return sum(v); })();', 9, 0),
	"explicit_array": ('', 'val v: Array<Int> = [4, 5]; return (| | captures(&v) nothrow => { return sum(v); })();', 9, 0),
	"implicit_string_array": ('', 'val v: Array<String> = ["ab" + "c", "d"]; return (| | nothrow => { return slen(v); })();', 5, 0),
	"explicit_string_array": ('', 'val v: Array<String> = ["ab" + "c", "d"]; return (| | captures(&v) nothrow => { return slen(v); })();', 5, 0),
	"implicit_struct_with_string": ('', 'val v: N = mkn(2); return (| | nothrow => { return peekn(v); })();', 6, 0),
	"explicit_struct_with_string": ('', 'val v: N = mkn(2); return (| | captures(&v) nothrow => { return peekn(v); })();', 6, 0),
	"implicit_string": ('', 'val v: String = "ab" + "c"; return (| | nothrow => { return v.byte_length(); })();', 3, 0),
	"explicit_string": ('', 'val v: String = "ab" + "c"; return (| | captures(&v) nothrow => { return v.byte_length(); })();', 3, 0),
	"implicit_array_len_idx": ('', 'val v: Array<Int> = [4, 5]; return (| | nothrow => { return v.len + v[1]; })();', 7, 0),
	"explicit_array_push": ('', 'var v: Array<Int> = [4, 5]; (| | captures(&mut v) nothrow => { v.push(9); })(); return v.len;', 3, 0),
	"implicit_array_push": ('', 'var v: Array<Int> = [4, 5]; (| | nothrow => { v.push(9); })(); return v.len;', 3, 0),
	"reference_parameter_implicit_push": ('fn helper(p: &mut Array<Int>) nothrow -> Int { return (| | nothrow -> Int => { p.push(9); return p.len; })(); }', 'var v: Array<Int> = [1]; val k = helper(v); return v.len * 10 + k;', 22, 0),
	"reference_local_implicit_push": ('', 'var v: Array<Int> = [1]; var k = 0; if true { val p = &mut v; k = (| | nothrow -> Int => {  p.push(9); return p.len;  })(); } return v.len * 10 + k;', 22, 0),
	"reference_parameter_explicit_push": ('fn helper(p: &mut Array<Int>) nothrow -> Int { return (| | captures(&mut p) nothrow -> Int => { (*p).push(9); return p.len; })(); }', 'var v: Array<Int> = [1]; val k = helper(v); return v.len * 10 + k;', 22, 0),
	"reference_local_explicit_push": ('', 'var v: Array<Int> = [1]; var k = 0; if true { val p = &mut v; k = (| | captures(&mut p) nothrow -> Int => {  (*p).push(9); return p.len;  })(); } return v.len * 10 + k;', 22, 0),
	"reference_parameter_implicit_array_reborrowed": ('fn helper(p: &mut Array<Int>) nothrow -> Int { return (| | nothrow -> Int => { grow(p); return p.len; })(); }', 'var v: Array<Int> = [1]; val k = helper(v); return v.len * 10 + k;', 22, 0),
	"reference_local_implicit_array_reborrowed": ('', 'var v: Array<Int> = [1]; var k = 0; if true { val p = &mut v; k = (| | nothrow -> Int => {  grow(p); return p.len;  })(); } return v.len * 10 + k;', 22, 0),
	"reference_parameter_explicit_array_reborrowed": ('fn helper(p: &mut Array<Int>) nothrow -> Int { return (| | captures(&mut p) nothrow -> Int => { grow(*p); return p.len; })(); }', 'var v: Array<Int> = [1]; val k = helper(v); return v.len * 10 + k;', 22, 0),
	"reference_local_explicit_array_reborrowed": ('', 'var v: Array<Int> = [1]; var k = 0; if true { val p = &mut v; k = (| | captures(&mut p) nothrow -> Int => {  grow(*p); return p.len;  })(); } return v.len * 10 + k;', 22, 0),
	# `.len` is the only use, so nothing else captures the binding.
	"reference_parameter_only_len": ('fn helper(p: &Array<String>) nothrow -> Int { return (| | nothrow => { return p.len; })(); }', 'val v: Array<String> = ["a" + "b", "c"]; return helper(v);', 2, 0),
	"reference_local_only_len": ('', 'val v: Array<String> = ["a" + "b", "c"]; var k = 0; if true { val p = &v; k = (| | nothrow => { return p.len; })(); } return k;', 2, 0),
	"reference_parameter_implicit_string_array": ('fn helper(p: &Array<String>) nothrow -> Int { return (| | nothrow -> Int => { return p.len + slen(p); })(); }', 'val v: Array<String> = ["a" + "b"]; val k = helper(v); return k;', 4, 0),
	"reference_local_implicit_string_array": ('', 'val v: Array<String> = ["a" + "b"]; var k = 0; if true { val p = &v; k = (| | nothrow -> Int => {  return p.len + slen(p);  })(); } return k;', 4, 0),
	"reference_parameter_explicit_string_array": ('fn helper(p: &Array<String>) nothrow -> Int { return (| | captures(&p) nothrow -> Int => { return p.len + slen(*p); })(); }', 'val v: Array<String> = ["a" + "b"]; val k = helper(v); return k;', 4, 0),
	"reference_local_explicit_string_array": ('', 'val v: Array<String> = ["a" + "b"]; var k = 0; if true { val p = &v; k = (| | captures(&p) nothrow -> Int => {  return p.len + slen(*p);  })(); } return k;', 4, 0),
	"reference_parameter_implicit_struct_fields": ('fn helper(p: &D) nothrow -> Int { return (| | nothrow -> Int => { return p.n + p.s.byte_length() + p.xs.len; })(); }', 'val v: D = mk(3); val k = helper(v); return k;', 9, 1),
	"reference_local_implicit_struct_fields": ('', 'val v: D = mk(3); var k = 0; if true { val p = &v; k = (| | nothrow -> Int => {  return p.n + p.s.byte_length() + p.xs.len;  })(); } return k;', 9, 1),
	"reference_parameter_explicit_struct_fields": ('fn helper(p: &D) nothrow -> Int { return (| | captures(&p) nothrow -> Int => { return (*p).n + (*p).s.byte_length() + (*p).xs.len; })(); }', 'val v: D = mk(3); val k = helper(v); return k;', 9, 1),
	"reference_local_explicit_struct_fields": ('', 'val v: D = mk(3); var k = 0; if true { val p = &v; k = (| | captures(&p) nothrow -> Int => {  return (*p).n + (*p).s.byte_length() + (*p).xs.len;  })(); } return k;', 9, 1),
	"reference_parameter_implicit_struct_passed": ('fn helper(p: &D) nothrow -> Int { return (| | nothrow -> Int => { return peek(p); })(); }', 'val v: D = mk(3); val k = helper(v); return k;', 9, 1),
	"reference_local_implicit_struct_passed": ('', 'val v: D = mk(3); var k = 0; if true { val p = &v; k = (| | nothrow -> Int => {  return peek(p);  })(); } return k;', 9, 1),
	"reference_parameter_explicit_struct_passed": ('fn helper(p: &D) nothrow -> Int { return (| | captures(&p) nothrow -> Int => { return peek(*p); })(); }', 'val v: D = mk(3); val k = helper(v); return k;', 9, 1),
	"reference_local_explicit_struct_passed": ('', 'val v: D = mk(3); var k = 0; if true { val p = &v; k = (| | captures(&p) nothrow -> Int => {  return peek(*p);  })(); } return k;', 9, 1),
	"reference_parameter_implicit_struct_written": ('fn helper(p: &mut D) nothrow -> Int { return (| | nothrow -> Int => { p.n = 7; p.xs.push(1); return p.n; })(); }', 'var v: D = mk(3); val k = helper(v); return k + v.n + v.xs.len;', 17, 1),
	"reference_local_implicit_struct_written": ('', 'var v: D = mk(3); var k = 0; if true { val p = &mut v; k = (| | nothrow -> Int => {  p.n = 7; p.xs.push(1); return p.n;  })(); } return k + v.n + v.xs.len;', 17, 1),
	"reference_parameter_implicit_struct_reborrowed": ('fn helper(p: &mut D) nothrow -> Int { return (| | nothrow -> Int => { setd(p); return p.n; })(); }', 'var v: D = mk(3); val k = helper(v); return k + v.n + v.xs.len;', 11, 1),
	"reference_local_implicit_struct_reborrowed": ('', 'var v: D = mk(3); var k = 0; if true { val p = &mut v; k = (| | nothrow -> Int => {  setd(p); return p.n;  })(); } return k + v.n + v.xs.len;', 11, 1),
	"reference_parameter_explicit_struct_reborrowed": ('fn helper(p: &mut D) nothrow -> Int { return (| | captures(&mut p) nothrow -> Int => { setd(*p); return (*p).n; })(); }', 'var v: D = mk(3); val k = helper(v); return k + v.n + v.xs.len;', 11, 1),
	"reference_local_explicit_struct_reborrowed": ('', 'var v: D = mk(3); var k = 0; if true { val p = &mut v; k = (| | captures(&mut p) nothrow -> Int => {  setd(*p); return (*p).n;  })(); } return k + v.n + v.xs.len;', 11, 1),
	"reference_parameter_implicit_struct_replaced": ('fn helper(p: &mut D) nothrow -> Int { return (| | nothrow -> Int => { *p = mk(5); return p.n; })(); }', 'var v: D = mk(3); val k = helper(v); return k + v.n;', 10, 2),
	"reference_local_implicit_struct_replaced": ('', 'var v: D = mk(3); var k = 0; if true { val p = &mut v; k = (| | nothrow -> Int => {  *p = mk(5); return p.n;  })(); } return k + v.n;', 10, 2),
	"reference_parameter_implicit_int_reborrowed": ('fn helper(p: &mut Int) nothrow -> Int { return (| | nothrow -> Int => { bump(p); return *p; })(); }', 'var v: Int = 3; val k = helper(v); return k + v;', 8, 0),
	"reference_local_implicit_int_reborrowed": ('', 'var v: Int = 3; var k = 0; if true { val p = &mut v; k = (| | nothrow -> Int => {  bump(p); return *p;  })(); } return k + v;', 8, 0),
	"reference_parameter_explicit_int_reborrowed": ('fn helper(p: &mut Int) nothrow -> Int { return (| | captures(&mut p) nothrow -> Int => { bump(*p); return 1; })(); }', 'var v: Int = 3; val k = helper(v); return k + v;', 5, 0),
	"reference_local_explicit_int_reborrowed": ('', 'var v: Int = 3; var k = 0; if true { val p = &mut v; k = (| | captures(&mut p) nothrow -> Int => {  bump(*p); return 1;  })(); } return k + v;', 5, 0),
	"reference_parameter_implicit_copied": ('fn helper(p: &D) nothrow -> Int { return (| | nothrow -> Int => { val q = p; return peek(q) + peek(q); })(); }', 'val v: D = mk(3); val k = helper(v); return k;', 18, 1),
	"reference_local_implicit_copied": ('', 'val v: D = mk(3); var k = 0; if true { val p = &v; k = (| | nothrow -> Int => {  val q = p; return peek(q) + peek(q);  })(); } return k;', 18, 1),
	"reference_parameter_implicit_match": ('fn helper(p: &Optional<D>) nothrow -> Int { return (| | nothrow -> Int => { match p { Some(d) => { return d.n; }, None => { return 0; } } })(); }', 'val v: Optional<D> = Optional::Some(mk(3)); val k = helper(v); return k;', 3, 1),
	"reference_local_implicit_match": ('', 'val v: Optional<D> = Optional::Some(mk(3)); var k = 0; if true { val p = &v; k = (| | nothrow -> Int => {  match p { Some(d) => { return d.n; }, None => { return 0; } }  })(); } return k;', 3, 1),
	"reference_parameter_implicit_loop": ('fn helper(p: &Array<Int>) nothrow -> Int { return (| | nothrow -> Int => { var t = 0; for x in p { t = t + *x; } return t; })(); }', 'val v: Array<Int> = [1, 4]; val k = helper(v); return k;', 5, 0),
	"reference_local_implicit_loop": ('', 'val v: Array<Int> = [1, 4]; var k = 0; if true { val p = &v; k = (| | nothrow -> Int => {  var t = 0; for x in p { t = t + *x; } return t;  })(); } return k;', 5, 0),
	"fn_bounded_explicit": ('', 'val d = mk(3); return apf(| | captures(&d) nothrow => { return peek(d); });', 9, 1),
	"callback_struct": ('', 'val d = mk(3); val cb = core.callback0(| | nothrow => { return peek(d); }); return cb.call();', 9, 1),
	"nested": ('', 'val d = mk(3); return (| | nothrow => { return (| | nothrow => { return peek(d); })() + peek(d); })();', 18, 1),
	"nested_explicit": ('', 'val d = mk(3); return (| | captures(&d) nothrow => { return (| | captures(&d) nothrow => { return peek(d); })(); })();', 9, 1),
	"fields_of_struct": ('', 'val w = W(d = mk(3), k = 1); return (| | nothrow => { return peek(w.d) + w.k; })();', 10, 1),
	"fields_of_reference_parameter": ('fn helper(p: &W) nothrow -> Int { return (| | nothrow => { return peek(p.d) + p.k; })(); }', 'val w = W(d = mk(3), k = 1); return helper(w);', 10, 1),
	"with_parameter": ('', 'val d = mk(3); val m = 2; return (| q: &D | nothrow => { return peek(d) * m + q.n; })(d);', 21, 1),
	"expression_body": ('', 'val d = mk(3); return (| | nothrow => peek(d))();', 9, 1),
	"throwing": ('pub error Boom { n: Int }', 'val d = mk(3); try { val k = (| | => { if d.n > 1 { throw Boom(n = 1); } return peek(d); })(); return k; } catch { return 5; }', 5, 1),
	"loop": ('', 'val d = mk(3); var t = 0; var i = 0; while i < 3 { t = t + (| | nothrow => { return peek(d); })(); i = i + 1; } return t;', 27, 1),
	"augmented_assignment": ('', 'var x = 3; (| | nothrow => { x += 4; })(); return x;', 7, 0),
	"augmented_assignment_to_field": ('', 'var d = mk(3); (| | nothrow => { d.n += 4; })(); return d.n;', 7, 1),
	"element_write_after_push": ('', 'var v: Array<Int> = [1, 2]; (| | nothrow => { v.push(3); v[0] = 5; })(); return v[0] * 10 + v.len;', 53, 0),
	"string_element_write_after_push": ('', 'var v: Array<String> = ["a" + "b", "c"]; (| | nothrow => { v.push("d" + "e"); v[0] = "x" + "yz"; })(); return v[0].byte_length() * 10 + v.len;', 33, 0),
	"write_then_read": ('', 'var x = 3; return (| | nothrow => { x = 5; return x * 10 + x; })();', 55, 0),
	"push_then_len": ('', 'var v: Array<Int> = [1]; return (| | nothrow => { v.push(3); return v.len * 10 + v[1]; })() + v.len;', 25, 0),
	"match_copy": ('', 'val o: Optional<Int> = Optional::Some(3); val k = (| | nothrow -> Int => { match o { Some(x) => { return x; }, None => { return 0; } } })(); return k;', 3, 0),
	"match_copy_string": ('', 'val o: Optional<String> = Optional::Some("a" + "bc"); val k = (| | nothrow -> Int => { match o { Some(x) => { return x.byte_length(); }, None => { return 0; } } })(); match o { Some(x) => { return k * 10 + x.byte_length(); }, None => { return 0; } }', 33, 0),
	"returned_copy_struct": ('', 'val v = mkn(2); val w = (| | nothrow => { return v; })(); return peekn(w) + peekn(v);', 12, 0),
	"returned_string": ('', 'val v = "ab" + "c"; val w = (| | nothrow => { return v; })(); return w.byte_length() + v.byte_length();', 6, 0),
	"bound_copy_struct": ('', 'val v = mkn(2); return (| | nothrow => { val w = v; val u = v; return peekn(w) + peekn(u); })() + peekn(v);', 18, 0),
	"string_replace": ('', 'var v = "ab" + "c"; (| | nothrow => { v = v + "x"; v = v + "y"; })(); return v.byte_length();', 5, 0),
	"early_return": ('', 'val d = mk(3); return (| j: Int | nothrow -> Int => { if j > 0 { return peek(d); } return d.n; })(1);', 9, 1),
	"borrowed_and_moved": ('', 'val a = mk(1); val b = mk(2); return (| | captures(&a, move b) nothrow => { return peek(a) + peek(b); })();', 15, 2),
	"shared_and_mutable": ('', 'val a = mk(1); var b = mk(2); (| | nothrow => { val q = peek(a); setd(b); })(); return b.n;', 3, 2),
	"explicit_mut_replace2": ('', 'var d = mk(3); (| | captures(&mut d) nothrow => { d = mk(5); setd(d); })(); return d.n;', 6, 2),
	"mutating_method_of_reference": ('pub struct Ctr { pub n: Int } implement Ctr { pub fn inc(self: &mut Ctr) nothrow -> Void { self.n = self.n + 1; } pub fn get(self: &Ctr) nothrow -> Int { return self.n; } } fn helper(p: &mut Ctr) nothrow -> Void { (| | nothrow => { p.inc(); val q = p.get(); p.inc(); })(); }', 'var v = Ctr(n = 1); helper(v); return v.n;', 3, 0),
	"shared_use_while_owner_borrows": ('fn helper(p: &mut Array<Int>) nothrow -> Int { val r = &p[0]; val k = (| | nothrow => { return sum(p); })(); return k + *r; }', 'var v: Array<Int> = [1]; return helper(v);', 2, 0),
	"nested_and_outer_reborrow": ('fn helper(p: &mut Int) nothrow -> Void { (| | nothrow => { (| | nothrow => { bump(p); })(); bump(p); })(); }', 'var x = 1; helper(x); return x;', 3, 0),
	"fn_bounded_explicit_mut": ('', 'var d = mk(3); val k = apf(| | captures(&mut d) nothrow => { setd(d); return d.n; }); return k + d.n;', 8, 1),
	"callback_string_array": ('', 'val v: Array<String> = ["ab" + "c"]; val cb = core.callback0(| | nothrow => { return slen(v) + slen(v); }); return cb.call();', 8, 0),
	"callback_mutable_reference_read": ('fn pcb(d: &mut D) nothrow -> Int { val cb = core.callback0(| | nothrow => { return peek(d); }); return cb.call(); }', 'var d = mk(3); val k = pcb(d); return k + d.n;', 12, 1),
	"callback_array_reference": ('fn helper(p: &Array<String>) nothrow -> Int { val cb = core.callback0(| | nothrow => { return slen(p) + slen(p); }); return cb.call(); }', 'val v: Array<String> = ["ab" + "c"]; return helper(v);', 8, 0),
	"callback_mutable_array_reference": ('fn helper(p: &mut Array<Int>) nothrow -> Int { val cb = core.callback0(| | nothrow => { p.push(9); return sum(p); }); val a = cb.call(); return cb.call(); }', 'var v: Array<Int> = [1]; val k = helper(v); return k * 10 + v.len;', 193, 0),
	"callback_moved_array": ('', 'var v: Array<Int> = [1]; val cb = core.callback0(| | nothrow => { v.push(9); return sum(v); }); val a = cb.call(); return cb.call();', 19, 0),
	"callback_reborrow": ('fn helper(p: &mut Int) nothrow -> Int { val cb = core.callback0(| | nothrow => { bump(p); return *p; }); return cb.call(); }', 'var x = 1; val k = helper(x); return k * 10 + x;', 22, 0),
	"explicit_method": ('pub struct Ctq { pub n: Int } implement Ctq { pub fn inc(self: &mut Ctq) nothrow -> Void { self.n = self.n + 1; } pub fn get(self: &Ctq) nothrow -> Int { return self.n; } }', 'var v = Ctq(n = 1); (| | captures(&mut v) nothrow => { v.inc(); val q = v.get(); })(); return (| | captures(&v) nothrow => { return v.get() + v.n; })();', 4, 0),
	"explicit_for": ('', 'val v: Array<Int> = [1, 4]; return (| | captures(&v) nothrow => { var t = 0; for x in v { t = t + *x; } return t; })();', 5, 0),
	"explicit_match": ('fn helper(n: Int) nothrow -> Optional<D> { return Optional::Some(mk(n)); }', 'val o = helper(3); return (| | captures(&o) nothrow -> Int => { match &o { Some(d) => { return d.n; }, None => { return 0; } } })();', 3, 1),
	"reborrow_for_function_value": ('fn helper(p: &mut Int) nothrow -> Void { val h: Fn(&mut Int) nothrow -> Void = |x: &mut Int| nothrow => { *x = *x + 1; }; (| | nothrow => { h(p); })(); }', 'var a = 1; helper(a); return a;', 2, 0),
	"reborrow_for_callback": ('fn helper(p: &mut Int) nothrow -> Void { val h = core.callback1(|x: &mut Int| nothrow => { *x = *x + 1; return 0; }); val z = (| | nothrow => { return h.call(p); })(); }', 'var a = 1; helper(a); return a;', 2, 0),
	"only_written_through_reference": ('fn helper(p: &mut Int) nothrow -> Void { (| | nothrow => { *p = 4; })(); }', 'var a = 1; helper(a); return a;', 4, 0),
	"only_element_written": ('', 'var a: Array<Int> = [1]; (| | nothrow => { a[0] = 4; })(); return a[0];', 4, 0),
	"only_element_written_through_reference": ('fn helper(p: &mut Array<Int>) nothrow -> Void { (| | nothrow => { p[0] = 5; })(); }', 'var a: Array<Int> = [1]; helper(a); return a[0];', 5, 0),
	"augmented_assignment_through_reference": ('fn helper(p: &mut Int) nothrow -> Void { (| | nothrow => { *p += 3; })(); }', 'var a = 1; helper(a); return a;', 4, 0),
	"reference_in_generic_function": ('fn rd<T>(v: &T) nothrow -> Int { return 9; } fn helper<T>(v: &T, k: Int) nothrow -> Int { return (| | nothrow => { return rd(v); })() + (| | captures(&v) nothrow => { return rd(*v); })(); }', 'val v = mk(3); return helper(v, 4);', 18, 1),
	"value_in_generic_function": ('fn rd2<T>(v: &T) nothrow -> Int { return 9; } fn helper<T>(v: T) nothrow -> Int { return (| | nothrow => { return rd2(v); })(); }', 'return helper(mk(3));', 9, 1),
	"string_reference": ('fn helper(s: &String) nothrow -> Int { return (| | nothrow => { return s.byte_length(); })(); }', 'val s = "ab" + "c"; return helper(s);', 3, 0),
	"len_of_field_before_and_after_push": ('fn helper(d: &mut D) nothrow -> Int { return (| | nothrow => { val a = d.xs.len; d.xs.push(1); return a + d.xs.len * 10 + d.n; })(); }', 'var d = mk(3); return helper(d);', 35, 1),
	"implicit_match": ('fn helper(n: Int) nothrow -> Optional<D> { return Optional::Some(mk(n)); }', 'val o = helper(3); return (| | nothrow -> Int => { match &o { Some(d) => { return d.n; }, None => { return 0; } } })();', 3, 1),
}


def cases_source() -> str:
	"""One program with every case; case number i (from 1) runs when the program gets i - 1 arguments."""
	functions = ""
	picks = ""
	for i, (name, (declarations, body, _exit_code, _destroys)) in enumerate(_CASES.items(), start=1):
		functions += f"{declarations}\nfn case_{name}() nothrow -> Int {{ {body} }}\n".replace("helper", f"helper_{name}")
		picks += f"\tif argv.len == {i} {{ return case_{name}(); }}\n"
	return f"{_PRE}{functions}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 99;\n}}\n"


def _compile(src: Path, out_bin: Path) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


@pytest.fixture(scope="session")
def cases_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""The program with every case, compiled once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "lambda_borrowed_captures"
	work.mkdir(exist_ok=True)
	with open(work / "lock", "w", encoding="utf-8") as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		if not (work / "compiled").exists():
			src = work / "main.drift"
			src.write_text(cases_source(), encoding="utf-8")
			cp = _compile(src, work / "bin")
			assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[:3000]}"
			(work / "compiled").write_text("", encoding="utf-8")
	return work / "bin"


@pytest.mark.parametrize("case", list(_CASES))
def test_borrowed_capture_refers_to_the_owners_value(cases_bin: Path, case: str) -> None:
	_declarations, _body, exit_code, destroys = _CASES[case]
	run = subprocess.run([str(cases_bin), *["x"] * list(_CASES).index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), run.stderr


# The programs of the two reports, each on its own: exit code and output.
_REPORTED: dict[str, tuple[str, int, str]] = {
	"destroyed_twice": ("val r = R(n = 3); val k = (| | nothrow => { return read(r); })(); return k;", 3, "destroy\n"),
	"array_reference_out_of_memory": ("var xs: Array<Int> = [1]; add(xs); return xs.len;", 2, ""),
}


@pytest.mark.parametrize("name", list(_REPORTED))
def test_reported_program(tmp_path: Path, name: str) -> None:
	main_body, exit_code, stdout = _REPORTED[name]
	src = tmp_path / "main.drift"
	src.write_text(f"{_PRE}fn add(p: &mut Array<Int>) nothrow -> Void {{ (| | nothrow => {{ p.push(9); }})(); }}\npub fn main() nothrow -> Int {{ {main_body} }}\n", encoding="utf-8")
	cp = _compile(src, tmp_path / "bin")
	assert cp.returncode == 0, cp.stderr[:3000]
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (exit_code, stdout), run.stderr


# Still rejected: a `&mut` use of a shared capture, and one that conflicts with a live borrow of the owner or of the body.
_REJECTED: dict[str, tuple[str, str]] = {
	"mutable_use_of_shared_capture": ("fn site() nothrow -> Int { var d = mk(1); (| | captures(&d) nothrow => { setd(d); })(); return d.n; }", "capture 'd' is shared; capture &mut d to mutate"),
	"reborrow_through_shared_capture": ("fn site(p: &mut Int) nothrow -> Void { (| | captures(&p) nothrow => { bump(*p); })(); }", "cannot take mutable borrow while borrow active on 'p'"),
	"reborrow_while_owner_borrows": ("fn site(p: &mut Int) nothrow -> Int { val r = &*p; (| | nothrow => { bump(p); })(); return *r; }", "cannot take mutable borrow while borrow active on 'p'"),
	"reborrow_while_body_borrows": ("fn site(p: &mut Int) nothrow -> Int { return (| | nothrow => { val r = &*p; bump(p); return *r; })(); }", "cannot take mutable borrow while borrow active on 'p'"),
}


@pytest.mark.parametrize("name", list(_REJECTED))
def test_conflicting_use_is_rejected(tmp_path: Path, name: str) -> None:
	code, message = _REJECTED[name]
	src = tmp_path / "main.drift"
	src.write_text(f"{_PRE}{code}\npub fn main() nothrow -> Int {{ return 0; }}\n", encoding="utf-8")
	cp = _compile(src, tmp_path / "bin")
	assert cp.returncode != 0 and f"error: {message}" in cp.stderr, cp.stderr[:3000]
	assert not (tmp_path / "bin").exists()
