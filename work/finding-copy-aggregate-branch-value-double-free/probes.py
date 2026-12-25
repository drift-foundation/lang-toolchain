# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Probe matrix for this finding.  Each probe reads an owned value at one expression position, then checks that every
value involved still has its text.  The accepted probes are compiled into one program, twice (normal and
`--sanitize address`); every probe runs in its own process, and under valgrind when it looks correct.

	PYTHONPATH=. DRIFT_TMP_ROOT=$TMPDIR/drift-tmp /opt/drift-venv/bin/python3 \
		work/finding-copy-aggregate-branch-value-double-free/probes.py [--src NAME... | NAME-PREFIX...]

Exit code of a probe: 0 correct, 1 a value lost its text.  Verdicts: ok / rejected (compile error) /
ICE (compiler crash) /
wrong value (cleared text, or the runtime's tombstone abort) / uaf (ASAN report) / leak (valgrind).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ["TMPDIR"]) / "copy-aggregate-probes"

PRE = """module main;
import std.core as core;
import std.mem as mem;
import std.console as console;
import std.containers as containers;
pub struct Tag { pub text: String }
implement core.Copy for Tag {}
implement Tag { pub fn eat(self: Tag) nothrow -> Int { return self.text.byte_length(); } }
pub variant Name { Plain(text: String), Anon }
implement core.Copy for Name {}
pub struct H { pub tag: Tag, pub opt: Optional<String>, pub name: Name, pub s: String }
pub struct Outer { pub h: H }
pub struct Two { pub a: Tag, pub b: Tag }
implement core.Copy for Two {}
pub struct Point { pub x: Int, pub y: Int }
implement core.Copy for Point {}
pub struct Res { pub n: Int, pub s: String }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { console.println(f"destroy {self.s}"); } }
pub struct Hold { pub res: Res }
pub struct Plain { pub s: String, pub xs: Array<Int> }
pub error Failed { note: String }
pub interface Show { fn show(self: &Self) nothrow -> String; }
implement Show for Tag { pub fn show(self: &Tag) nothrow -> String { return self.text; } }
fn mk(s: String) nothrow -> Tag { return Tag(text = s + "-heap"); }
fn some(s: String) nothrow -> Optional<String> { return Optional::Some(s + "-heap"); }
fn mkh(s: String) nothrow -> H { return H(tag = mk(s), opt = some(s), name = Name::Plain(s + "-heap"), s = s + "-heap"); }
fn res(s: String) nothrow -> Res { return Res(n = 1, s = s + "-heap"); }
fn tis(t: &Tag, s: String) nothrow -> Bool { return t.text == s + "-heap"; }
fn iss(t: String, s: String) nothrow -> Bool { return t == s + "-heap"; }
fn iso(o: &Optional<String>, s: String) nothrow -> Bool { return match o { Some(v) => { *v == s + "-heap" }, None => { false } }; }
fn isn(o: &Name, s: String) nothrow -> Bool { return match o { Plain(v) => { *v == s + "-heap" }, Anon => { false } }; }
fn eat(t: Tag) nothrow -> Int { return t.text.byte_length(); }
fn eato(o: Optional<String>) nothrow -> Int { return match move o { Some(v) => { v.byte_length() }, None => { 0 } }; }
fn boom(b: Bool) -> Tag { if b { throw Failed(note = "x"); } return mk("made"); }
fn id<T>(x: T) nothrow -> T require T is core.Copy { return x; }
fn pick<T>(b: Bool, x: T, y: T) nothrow -> T require T is core.Copy { return b ? x : y; }
fn rc(ok: Bool) nothrow -> Int { return ok ? 0 : 1; }
implement core.Diagnostic for Tag { pub fn to_json_text(self: &Tag) nothrow -> String { return core.diagnostic_json_int(1); } }
pub error TagErr { tag: Tag }
pub error CopyErr { tag: Tag }
implement core.Copy for CopyErr {}
fn booms(b: Bool) -> String { if b { throw Failed(note = "x"); } return "made"; }
fn fst(b: Bool) nothrow -> String { return "made" + "-heap"; }
fn boomr(b: Bool) -> Res { if b { throw Failed(note = "x"); } return res("made"); }
fn boomh(b: Bool) -> H { if b { throw Failed(note = "x"); } return mkh("h"); }
"""

T = 'val t = mk("t"); '
H = 'val h = mkh("h"); '
R = 'val h = mkh("h"); val r = &h; '
O = 'val o = some("o"); '
YES = 'val yes = rc(true) == 0; '

# name -> (body, helper function `f` or "")
P: dict[str, tuple[str, str]] = {}


def p(name: str, body: str, decl: str = "") -> None:
	P[name] = (YES + body, decl)


# --- ternary branch
p("ternary.local.then", T + 'val g = yes ? t : mk("u"); return rc(tis(g, "t") and tis(t, "t"));')
p("ternary.local.else", T + 'val g = !yes ? mk("u") : t; return rc(tis(g, "t") and tis(t, "t"));')
p("ternary.local.var", 'var t = mk("t"); val g = yes ? t : mk("u"); return rc(tis(g, "t") and tis(t, "t"));')
p("ternary.local.moved", T + 'val g = yes ? move t : mk("u"); return rc(tis(g, "t"));')
p("ternary.local.copy", T + 'val g = yes ? copy t : mk("u"); return rc(tis(g, "t") and tis(t, "t"));')
p("ternary.param", T + 'return f(yes, t);', 'fn f(yes: Bool, t: Tag) nothrow -> Int { val g = yes ? t : mk("u"); return rc(tis(g, "t") and tis(t, "t")); }')
p("ternary.field", H + 'val g = yes ? h.tag : mk("u"); return rc(tis(g, "h") and tis(h.tag, "h"));')
p("ternary.field.optional", H + 'val g = yes ? h.opt : some("u"); return rc(iso(g, "h") and iso(h.opt, "h"));')
p("ternary.field.variant", H + 'val g = yes ? h.name : Name::Anon(); return rc(isn(g, "h") and isn(h.name, "h"));')
p("ternary.field.nested", 'val o = Outer(h = mkh("h")); val g = yes ? o.h.tag : mk("u"); return rc(tis(g, "h") and tis(o.h.tag, "h"));')
p("ternary.field.temporary", 'val g = yes ? mkh("h").tag : mk("u"); return rc(tis(g, "h"));')
p("ternary.ref_field", R + 'val g = yes ? r.tag : mk("u"); return rc(tis(g, "h") and tis(h.tag, "h"));')
p("ternary.deref", T + 'val r = &t; val g = yes ? *r : mk("u"); return rc(tis(g, "t") and tis(t, "t"));')
p("ternary.ref_coerced", T + 'val r = &t; val g: Tag = yes ? r : mk("u"); return rc(tis(g, "t") and tis(t, "t"));')
p("ternary.index", 'var xs: Array<Tag> = []; xs.push(mk("t")); val g = yes ? xs[0] : mk("u"); return rc(tis(g, "t") and tis(xs[0], "t"));')
p("ternary.nested", T + 'val g = yes ? (yes ? t : mk("u")) : mk("w"); return rc(tis(g, "t") and tis(t, "t"));')
p("ternary.as_argument", T + 'val n = eat(yes ? t : mk("u")); return rc(n == 6 and tis(t, "t"));')
p("ternary.as_scrutinee", O + 'val n = match (yes ? o : some("u")) { Some(v) => { v.byte_length() }, None => { 0 } }; return rc(n == 6 and iso(o, "o"));')
p("ternary.as_field_base", T + 'val n = (yes ? t : mk("u")).text; return rc(iss(n, "t") and tis(t, "t"));')
p("ternary.as_return", T + 'val g = f(yes, t); return rc(tis(g, "t") and tis(t, "t"));', 'fn f(yes: Bool, t: &Tag) nothrow -> Tag { val u = mk("t"); return yes ? u : t.eat() > 0 ? mk("v") : mk("w"); }')
p("ternary.as_statement", T + '(yes ? t : mk("u")); return rc(tis(t, "t"));')
p("ternary.as_fstring_hole", T + 'val u = mk("u"); val s = f"{(yes ? t : u).text}"; return rc(iss(s, "t") and tis(t, "t"));')
p("ternary.generic", T + 'val g = pick<type Tag>(yes, t, t); return rc(tis(g, "t") and tis(t, "t"));')
p("ternary.string", H + 'val s = "s" + "-heap"; val g = yes ? s : "u"; val k = yes ? h.s : "u"; return rc(iss(g, "s") and iss(s, "s") and iss(k, "h") and iss(h.s, "h"));')
p("ternary.bitcopy", 'val a = Point(x = 1, y = 2); val g = yes ? a : Point(x = 3, y = 4); return rc(g.x + a.y == 3);')
p("ternary.noncopy", 'val a = res("a"); val g = yes ? a : res("b"); return g.n - 1;')
p("ternary.two_strings", 'val a = Two(a = mk("a"), b = mk("b")); val g = yes ? a : Two(a = mk("c"), b = mk("d")); return rc(tis(g.b, "b") and tis(a.a, "a"));')

# --- match arm result
p("match_arm.int.local", T + 'val k = 1; val g = match k { 1 => { t }, default => { mk("u") } }; return rc(tis(g, "t") and tis(t, "t"));')
p("match_arm.int.field", H + 'val k = 1; val g = match k { 1 => { h.tag }, default => { mk("u") } }; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("match_arm.int.field.optional", H + 'val k = 1; val g = match k { 1 => { h.opt }, default => { some("u") } }; return rc(iso(g, "h") and iso(h.opt, "h"));')
p("match_arm.int.ref_field", R + 'val k = 1; val g = match k { 1 => { r.tag }, default => { mk("u") } }; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("match_arm.default.field", H + 'val k = 2; val g = match k { 1 => { mk("u") }, default => { h.tag } }; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("match_arm.bool.local", T + 'val g = match yes { true => { t }, false => { mk("u") } }; return rc(tis(g, "t") and tis(t, "t"));')
p("match_arm.bool.field", H + 'val g = match yes { true => { h.tag }, false => { mk("u") } }; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("match_arm.variant.local", T + O + 'val g = match &o { Some(v) => { t }, None => { mk("u") } }; return rc(tis(g, "t") and tis(t, "t"));')
p("match_arm.variant.field", H + O + 'val g = match &o { Some(v) => { h.tag }, None => { mk("u") } }; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("match_arm.variant.ref_binder_field", 'val o: Optional<Tag> = Optional::Some(mk("t")); val g = match &o { Some(v) => { *v }, None => { mk("u") } }; val k = match &o { Some(v) => { *v }, None => { mk("u") } }; return rc(tis(g, "t") and tis(k, "t"));')
p("match_arm.variant.owned_binder", 'val g = match Optional::Some(mk("t")) { Some(v) => { v }, None => { mk("u") } }; return rc(tis(g, "t"));')
p("match_arm.variant.binder_field", 'val g = match Optional::Some(mkh("h")) { Some(v) => { v.tag }, None => { mk("u") } }; return rc(tis(g, "h"));')
p("match_arm.block_local", 'val k = 1; val g = match k { 1 => { val a = mk("a"); a }, default => { mk("u") } }; return rc(tis(g, "a"));')
p("match_arm.block_local_field", 'val k = 1; val g = match k { 1 => { val a = mkh("a"); a.tag }, default => { mk("u") } }; return rc(tis(g, "a"));')
p("match_arm.string", H + 'val k = 1; val g = match k { 1 => { h.s }, default => { "u" } }; return rc(iss(g, "h") and iss(h.s, "h"));')
p("match_arm.statement.local", T + 'val k = 1; match k { 1 => { t; }, default => { } } return rc(tis(t, "t"));')
p("match_arm.statement.field", H + 'val k = 1; match k { 1 => { h.tag; }, default => { } } return rc(tis(h.tag, "h"));')

# --- match scrutinee
_M = '{ Some(v) => { v.byte_length() }, None => { 0 } }'
p("scrutinee.local.value_twice", O + f'val a = match o {_M}; val b = match o {_M}; return rc(a == 6 and b == 6 and iso(o, "o"));')
p("scrutinee.local.value_then_use", O + f'val a = match o {_M}; return rc(a == 6 and iso(o, "o"));')
p("scrutinee.local.statement_twice", O + 'var n = 0; match o { Some(v) => { n = n + v.byte_length(); }, None => { } } match o { Some(v) => { n = n + v.byte_length(); }, None => { } } return rc(n == 12);')
p("scrutinee.local.statement_then_use", O + 'var n = 0; match o { Some(v) => { n = n + v.byte_length(); }, None => { } } return rc(n == 6 and iso(o, "o"));')
p("scrutinee.local.loop", O + f'var n = 0; var i = 0; while i < 3 {{ n = n + (match o {_M}); i = i + 1; }} return rc(n == 18);')
p("scrutinee.local.no_binder_twice", O + 'val a = match o { Some(_) => { 1 }, None => { 0 } }; val b = match o { Some(_) => { 1 }, None => { 0 } }; return rc(a + b == 2 and iso(o, "o"));')
p("scrutinee.local.name_twice", 'val o = Name::Plain("o" + "-heap"); val a = match o { Plain(v) => { v.byte_length() }, Anon => { 0 } }; val b = match o { Plain(v) => { v.byte_length() }, Anon => { 0 } }; return rc(a == 6 and b == 6);')
p("scrutinee.local.tag_payload_twice", 'val o: Optional<Tag> = Optional::Some(mk("t")); val a = match o { Some(v) => { tis(v, "t") }, None => { false } }; val b = match o { Some(v) => { tis(v, "t") }, None => { false } }; return rc(a and b);')
p("scrutinee.param.value_twice", O + 'return f(o);', f'fn f(o: Optional<String>) nothrow -> Int {{ val a = match o {_M}; val b = match o {_M}; return rc(a == 6 and b == 6); }}')
p("scrutinee.capture.value_twice", O + f'val cb = core.callback0(| | captures(copy o) nothrow => {{ return match o {_M}; }}); return rc(cb.call() == 6 and cb.call() == 6 and iso(o, "o"));')
p("scrutinee.field.value_twice", H + f'val a = match h.opt {_M}; val b = match h.opt {_M}; return rc(a == 6 and b == 6 and iso(h.opt, "h"));')
p("scrutinee.ref_field.value_twice", R + f'val a = match r.opt {_M}; val b = match r.opt {_M}; return rc(a == 6 and b == 6 and iso(h.opt, "h"));')
p("scrutinee.deref.value_twice", O + f'val r = &o; val a = match *r {_M}; val b = match *r {_M}; return rc(a == 6 and b == 6 and iso(o, "o"));')
p("scrutinee.copy.value_twice", O + f'val a = match copy o {_M}; val b = match copy o {_M}; return rc(a == 6 and b == 6 and iso(o, "o"));')
p("scrutinee.borrow.value_twice", O + f'val a = match &o {_M}; val b = match &o {_M}; return rc(a == 6 and b == 6 and iso(o, "o"));')
p("scrutinee.index.value_twice", 'var xs: Array<Optional<String>> = []; xs.push(some("o")); ' + f'val a = match xs[0] {_M}; val b = match xs[0] {_M}; return rc(a == 6 and b == 6);')
p("scrutinee.bitcopy.value_twice", 'val o: Optional<Int> = Optional::Some(6); val a = match o { Some(v) => { v }, None => { 0 } }; val b = match o { Some(v) => { v }, None => { 0 } }; return rc(a == 6 and b == 6);')
p("scrutinee.noncopy.value_twice", 'val o: Optional<Res> = Optional::Some(res("a")); val a = match o { Some(v) => { v.n }, None => { 0 } }; val b = match o { Some(v) => { v.n }, None => { 0 } }; return a + b - 2;')

p("scrutinee.field.no_binder_twice", H + 'val a = match h.opt { Some(_) => { 1 }, None => { 0 } }; val b = match h.opt { Some(_) => { 1 }, None => { 0 } }; return rc(a + b == 2 and iso(h.opt, "h"));')
p("scrutinee.field.default_arm", H + 'val a = match h.opt { None => { 0 }, default => { 1 } }; return rc(a == 1 and iso(h.opt, "h"));')
p("scrutinee.copy.no_binder", O + 'val a = match copy o { Some(_) => { 1 }, None => { 0 } }; return rc(a == 1 and iso(o, "o"));')
p("scrutinee.temporary.no_binder", 'val a = match some("o") { Some(_) => { 1 }, None => { 0 } }; return rc(a == 1);')
p("scrutinee.temporary.value", f'val a = match some("o") {_M}; return rc(a == 6);')

# --- discarded statement
p("statement.local", T + 't; return rc(tis(t, "t"));')
p("statement.local.optional", O + 'o; return rc(iso(o, "o"));')
p("statement.local.string", 'val s = "s" + "-heap"; s; return rc(iss(s, "s"));')
p("statement.param", T + 'return f(t);', 'fn f(t: Tag) nothrow -> Int { t; return rc(tis(t, "t")); }')
p("statement.field", H + 'h.tag; return rc(tis(h.tag, "h"));')
p("statement.field.optional", H + 'h.opt; return rc(iso(h.opt, "h"));')
p("statement.field.string", H + 'h.s; return rc(iss(h.s, "h"));')
p("statement.ref_field", R + 'r.tag; return rc(tis(h.tag, "h"));')
p("statement.deref", T + 'val r = &t; *r; return rc(tis(t, "t"));')
p("statement.index", 'var xs: Array<Tag> = []; xs.push(mk("t")); xs[0]; return rc(tis(xs[0], "t"));')
p("statement.temporary_field", 'mkh("h").tag; return 0;')
p("statement.call", 'mk("t"); return 0;')
p("statement.call.string", 'fst(yes); return 0;')
p("statement.call.throwing", 'try { boom(false); } catch { return 1; } return 0;')
p("statement.call.throwing_string", 'try { booms(false); } catch { return 1; } return 0;')
p("statement.call.noncopy", 'res("a"); return 0;')
p("statement.move", T + 'move t; return 0;')
p("statement.noncopy.destructor", 'val a = res("a"); a; return 0;')
p("statement.noncopy.destructor_then_use", 'val a = res("a"); a; return a.n - 1;')
p("statement.noncopy.no_destructor", 'val a = Plain(s = "a" + "-heap", xs = [1, 2]); a; return 0;')
p("statement.noncopy.array", 'var a: Array<String> = []; a.push("a" + "-heap"); a; return 0;')
p("statement.noncopy.array_then_use", 'var a: Array<String> = []; a.push("a" + "-heap"); a; return rc(a.len == 1);')
p("statement.noncopy.arc", 'val a = core.arc(res("a")); a; return 0;')
p("statement.noncopy.const_arc_then_use", 'val a = core.const_arc("a" + "-heap"); a; return rc(*a.get() == "a-heap");')
p("statement.noncopy.callback", H + 'val cb = core.callback0(| | captures(move h) nothrow => { return h.s.byte_length(); }); cb; return 0;')
p("statement.noncopy.param", 'return f(res("a"));', 'fn f(a: Res) nothrow -> Int { a; return 0; }')
p("statement.noncopy.ref_field", 'val o: Optional<Res> = Optional::Some(res("a")); match &o { Some(v) => { v.s; }, None => { } } return 0;')
p("statement.noncopy.field_of_borrow", 'val a = Hold(res = res("a")); val r = &a; r.res; return a.res.n - 1;')
p("statement.noncopy.index", 'var xs: Array<Res> = []; xs.push(res("a")); xs[0]; return 0;')
p("statement.unsafe_result", T + 'unsafe { t }; return rc(tis(t, "t"));')

# --- mem intrinsics
p("replace.local", T + 'var g = mk("g"); val old = mem.replace(g, t); return rc(tis(old, "g") and tis(g, "t") and tis(t, "t"));')
p("replace.local_twice", T + 'var g = mk("g"); val a = mem.replace(g, t); val b = mem.replace(g, t); return rc(tis(a, "g") and tis(b, "t") and tis(g, "t") and tis(t, "t"));')
p("replace.field", H + 'var g = mk("g"); val old = mem.replace(g, h.tag); return rc(tis(old, "g") and tis(g, "h") and tis(h.tag, "h"));')
p("replace.field.optional", H + 'var g = some("g"); val old = mem.replace(g, h.opt); return rc(iso(old, "g") and iso(g, "h") and iso(h.opt, "h"));')
p("replace.ref_field", R + 'var g = mk("g"); val old = mem.replace(g, r.tag); return rc(tis(old, "g") and tis(g, "h") and tis(h.tag, "h"));')
p("replace.deref", T + 'val r = &t; var g = mk("g"); val old = mem.replace(g, *r); return rc(tis(old, "g") and tis(g, "t") and tis(t, "t"));')
p("replace.string", H + 'val s = "s" + "-heap"; var g = "g" + "-heap"; val a = mem.replace(g, s); val b = mem.replace(g, h.s); return rc(iss(a, "g") and iss(b, "s") and iss(g, "h") and iss(s, "s") and iss(h.s, "h"));')
p("replace.noncopy.local", 'val a = res("a"); var g = res("g"); val old = mem.replace(g, a); return old.n + g.n - 2;')
p("replace.noncopy.local_then_use", 'val a = res("a"); var g = res("g"); val old = mem.replace(g, a); return old.n + g.n + a.n - 3;')
p("replace.noncopy.boxed_capture", 'val a = res("a"); val cb = core.callback0(| | captures(move a) nothrow => { var g = res("g"); val old = mem.replace(g, a); return rc(iss(g.s, "a")); }); return cb.call();')
p("drop_value.noncopy.boxed_capture", 'val a = res("a"); val cb = core.callback0(| | captures(move a) nothrow => { core.drop_value(a); return 0; }); return cb.call();')
p("drop_value.noncopy.local", 'val a = res("a"); core.drop_value(a); return 0;')
p("drop_value.local", T + 'core.drop_value(t); return rc(tis(t, "t"));')
p("drop_value.field", H + 'core.drop_value(h.tag); return rc(tis(h.tag, "h"));')
p("drop_value.string.local", 'val s = "s" + "-heap"; core.drop_value(s); return rc(iss(s, "s"));')
p("drop_value.string.field", H + 'core.drop_value(h.s); return rc(iss(h.s, "h"));')
p("drop_value.string.ref_field", R + 'core.drop_value(r.s); return rc(iss(h.s, "h"));')
_BUF = 'unsafe { var b = mem.alloc_uninit<type %s>(1); mem.write(b, 0, %s); val g = mem.read(b, 0); mem.dealloc(move b); return %s; }'
p("raw_write.temporary", _BUF % ("Tag", 'mk("t")', 'rc(tis(g, "t"))'))
p("raw_write.moved", T + _BUF % ("Tag", "move t", 'rc(tis(g, "t"))'))
p("raw_write.string.temporary", _BUF % ("String", '"s" + "-heap"', 'rc(iss(g, "s"))'))
p("raw_write.local", T + _BUF % ("Tag", "t", 'rc(tis(g, "t") and tis(t, "t"))'))
p("raw_write.field", H + _BUF % ("Tag", "h.tag", 'rc(tis(g, "h") and tis(h.tag, "h"))'))
p("raw_write.string.local", 'val s = "s" + "-heap"; ' + _BUF % ("String", "s", 'rc(iss(g, "s") and iss(s, "s"))'))
p("raw_write.string.field", H + _BUF % ("String", "h.s", 'rc(iss(g, "h") and iss(h.s, "h"))'))
_PTR = 'unsafe { var b = mem.alloc_uninit<type %s>(1); mem.ptr_write(mem.ptr_from_ref_mut(mem.ptr_at_mut(b, 0)), %s); val g = mem.read(b, 0); mem.dealloc(move b); return %s; }'
p("ptr_write.local", T + _PTR % ("Tag", "t", 'rc(tis(g, "t") and tis(t, "t"))'))
p("ptr_write.field", H + _PTR % ("Tag", "h.tag", 'rc(tis(g, "h") and tis(h.tag, "h"))'))
p("ptr_write.string.field", H + _PTR % ("String", "h.s", 'rc(iss(g, "h") and iss(h.s, "h"))'))
_MU = 'unsafe { var m = mem.maybe_uninit<type %s>(); mem.maybe_write(m, %s); val g = mem.maybe_assume_init_read(m); return %s; }'
p("maybe_write.temporary", _MU % ("Tag", 'mk("t")', 'rc(tis(g, "t"))'))
p("control.leak", 'var n = 0; var i = 0; while i < 20 { n = n + f(); i = i + 1; } return n;', 'fn f() nothrow -> Int { unsafe { var m = mem.maybe_uninit<type Tag>(); mem.maybe_write(m, mk("t")); } return 0; }')
p("unsafe.tail_uses_block_local", 'return unsafe { val g = mk("t"); rc(tis(g, "t")) };')
p("maybe_write.local", T + _MU % ("Tag", "t", 'rc(tis(g, "t") and tis(t, "t"))'))
p("maybe_write.field", H + _MU % ("Tag", "h.tag", 'rc(tis(g, "h") and tis(h.tag, "h"))'))
p("maybe_write.string.field", H + _MU % ("String", "h.s", 'rc(iss(g, "h") and iss(h.s, "h"))'))

# --- binding, assignment, return
p("let.local", T + 'val g = t; return rc(tis(g, "t") and tis(t, "t"));')
p("let.local_typed", T + 'val g: Tag = t; return rc(tis(g, "t") and tis(t, "t"));')
p("let.field", H + 'val g = h.tag; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("let.optional", O + 'val g = o; return rc(iso(g, "o") and iso(o, "o"));')
p("let.error_params_view", 'try { throw Failed(note = "x"); } catch e { val a = e.params; val b = a; return 0; }')
p("let.deref", T + 'val r = &t; val g = *r; return rc(tis(g, "t") and tis(t, "t"));')
p("let.unsafe", T + 'val g = unsafe { t }; return rc(tis(g, "t") and tis(t, "t"));')
p("let.unsafe_field", H + 'val g = unsafe { h.tag }; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("let.unsafe_block_local", 'val g = unsafe { val a = mk("a"); a }; return rc(tis(g, "a"));')
p("let.throwing_call", 'val g = try boom(false) catch { mk("u") }; return rc(tis(g, "made"));')
p("assign.local", T + 'var g = mk("g"); g = t; return rc(tis(g, "t") and tis(t, "t"));')
p("assign.field", H + 'var g = mk("g"); g = h.tag; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("assign.into_field.local", T + 'var h = mkh("h"); h.tag = t; return rc(tis(h.tag, "t") and tis(t, "t"));')
p("assign.into_field.field", H + 'var g = mkh("g"); g.tag = h.tag; return rc(tis(g.tag, "h") and tis(h.tag, "h"));')
p("assign.into_index.local", T + 'var xs: Array<Tag> = []; xs.push(mk("a")); xs[0] = t; return rc(tis(xs[0], "t") and tis(t, "t"));')
p("assign.into_index.field", H + 'var xs: Array<Tag> = []; xs.push(mk("a")); xs[0] = h.tag; return rc(tis(xs[0], "h") and tis(h.tag, "h"));')
p("assign.through_ref.local", T + 'var g = mk("g"); { val r = &mut g; *r = t; } return rc(tis(g, "t") and tis(t, "t"));')
p("assign.self", 'var t = mk("t"); t = t; return rc(tis(t, "t"));')
p("return.local", T + 'val g = f(t); return rc(tis(g, "t") and tis(t, "t"));', 'fn f(t: Tag) nothrow -> Tag { return t; }')
p("return.field", 'val g = f(mkh("h")); return rc(tis(g, "h"));', 'fn f(h: H) nothrow -> Tag { return h.tag; }')
p("return.ref_field", H + 'val g = f(h); return rc(tis(g, "h") and tis(h.tag, "h"));', 'fn f(h: &H) nothrow -> Tag { return h.tag; }')
p("return.throwing_fn", T + 'val g = try f(t) catch { mk("u") }; return rc(tis(g, "t") and tis(t, "t"));', 'fn f(t: Tag) -> Tag { if t.text.byte_length() == 0 { throw Failed(note = "x"); } return t; }')

# --- call operands
p("argument.local_twice", T + 'val a = eat(t); val b = eat(t); return rc(a == 6 and b == 6 and tis(t, "t"));')
p("argument.field_twice", H + 'val a = eat(h.tag); val b = eat(h.tag); return rc(a == 6 and b == 6 and tis(h.tag, "h"));')
p("argument.optional_twice", O + 'val a = eato(o); val b = eato(o); return rc(a == 6 and b == 6 and iso(o, "o"));')
p("argument.same_call", T + 'val a = f(t, t); return rc(a == 12 and tis(t, "t"));', 'fn f(a: Tag, b: Tag) nothrow -> Int { return eat(a) + eat(b); }')
p("argument.generic", T + 'val a = id<type Tag>(t); return rc(tis(a, "t") and tis(t, "t"));')
p("argument.function_value", T + 'val g = eat; val a = g(t); return rc(a == 6 and tis(t, "t"));')
p("argument.lambda", T + 'val a = (|x: Tag| nothrow => { return x.text.byte_length(); })(t); return rc(a == 6 and tis(t, "t"));')
p("argument.lambda_field", H + 'val a = (|x: Tag| nothrow => { return x.text.byte_length(); })(h.tag); return rc(a == 6 and tis(h.tag, "h"));')
p("argument.callback", T + 'val cb = core.callback1(|x: Tag| nothrow => { return x.text.byte_length(); }); val a = cb.call(t); return rc(a == 6 and tis(t, "t"));')
p("argument.pipeline", T + 'val a = t |> eat(); return rc(a == 6 and tis(t, "t"));')
p("receiver.local", T + 'val a = t.eat(); val b = t.eat(); return rc(a == 6 and b == 6 and tis(t, "t"));')
p("receiver.field", H + 'val a = h.tag.eat(); val b = h.tag.eat(); return rc(a == 6 and b == 6 and tis(h.tag, "h"));')
p("ctor.struct.local", T + 'val g = Two(a = t, b = t); return rc(tis(g.a, "t") and tis(g.b, "t") and tis(t, "t"));')
p("ctor.struct.field", H + 'val g = Two(a = h.tag, b = h.tag); return rc(tis(g.a, "h") and tis(g.b, "h") and tis(h.tag, "h"));')
p("ctor.variant.local", T + 'val g: Optional<Tag> = Optional::Some(t); val k = match &g { Some(v) => { tis(v, "t") }, None => { false } }; return rc(k and tis(t, "t"));')
p("ctor.variant.field", H + 'val g: Optional<Tag> = Optional::Some(h.tag); val k = match &g { Some(v) => { tis(v, "h") }, None => { false } }; return rc(k and tis(h.tag, "h"));')
p("push.local", T + 'var xs: Array<Tag> = []; xs.push(t); xs.push(t); return rc(tis(xs[0], "t") and tis(xs[1], "t") and tis(t, "t"));')
p("push.field", H + 'var xs: Array<Tag> = []; xs.push(h.tag); xs.push(h.tag); return rc(tis(xs[0], "h") and tis(xs[1], "h") and tis(h.tag, "h"));')
p("insert.local", T + 'var xs: Array<Tag> = []; xs.insert(0, t); xs.insert(0, t); return rc(tis(xs[0], "t") and tis(xs[1], "t") and tis(t, "t"));')
p("set.local", T + 'var xs: Array<Tag> = []; xs.push(mk("a")); xs.set(0, t); return rc(tis(xs[0], "t") and tis(t, "t"));')
p("set.field", H + 'var xs: Array<Tag> = []; xs.push(mk("a")); xs.set(0, h.tag); return rc(tis(xs[0], "h") and tis(h.tag, "h"));')
p("array_literal.local", T + 'val xs = [t, t]; return rc(tis(xs[0], "t") and tis(xs[1], "t") and tis(t, "t"));')
p("array_literal.field", H + 'val xs = [h.tag, h.tag]; return rc(tis(xs[0], "h") and tis(xs[1], "h") and tis(h.tag, "h"));')
p("map_literal.local", T + 'val m: containers.HashMap<String, Tag> = {"a": t}; return rc(tis(t, "t"));')
p("map_literal.field", H + 'val m: containers.HashMap<String, Tag> = {"a": h.tag}; return rc(tis(h.tag, "h"));')

# --- interface value, throw, try
p("interface.local", T + 'val i: Show = t; return rc(iss(i.show(), "t") and tis(t, "t"));')
p("interface.field", H + 'val i: Show = h.tag; return rc(iss(i.show(), "h") and tis(h.tag, "h"));')
p("interface.ternary", T + 'val i: Show = yes ? t : mk("u"); return rc(iss(i.show(), "t") and tis(t, "t"));')
p("throw.local", T + 'val k = f(t); return rc(k and tis(t, "t"));', 'fn f(t: Tag) nothrow -> Bool { try { throw TagErr(tag = t); } catch { return tis(t, "t"); } }')
p("throw.field", H + 'val k = f(h); return rc(k and tis(h.tag, "h"));', 'fn f(h: &H) nothrow -> Bool { try { throw TagErr(tag = h.tag); } catch { return tis(h.tag, "h"); } }')
p("throw.copy_error_value", 'val e = CopyErr(tag = mk("t")); val k = f(e); return rc(k and tis(e.tag, "t"));', 'fn f(e: CopyErr) nothrow -> Bool { try { throw e; } catch { return tis(e.tag, "t"); } }')
p("throw.copy_error_local", 'val e = CopyErr(tag = mk("t")); try { throw e; } catch { return rc(tis(e.tag, "t")); }')
p("throw.noncopy_error_local", 'val e = TagErr(tag = mk("t")); try { throw e; } catch { return 0; }')
p("try.catch_arm.local", T + 'val g = try boom(yes) catch { t }; return rc(tis(g, "t") and tis(t, "t"));')
p("try.catch_arm.field", H + 'val g = try boom(yes) catch { h.tag }; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("try.catch_arm.ref_field", R + 'val g = try boom(yes) catch { r.tag }; return rc(tis(g, "h") and tis(h.tag, "h"));')
p("try.catch_arm.block_local", 'val g = try boom(yes) catch { val a = mk("a"); a }; return rc(tis(g, "a"));')
p("try.catch_arm.string", H + 'val g = try booms(yes) catch { h.s }; return rc(iss(g, "h") and iss(h.s, "h"));')
p("try.catch_arm.noncopy_local", 'val a = res("a"); val g = try boomr(yes) catch { a }; return g.n - 1;')
p("try.attempt.ternary", T + 'val g = try (yes ? t : boom(false)) catch { mk("u") }; return rc(tis(g, "t") and tis(t, "t"));')
p("try.attempt.field", 'val g = try boomh(false).tag catch { mk("u") }; return rc(tis(g, "h"));')

# --- lambdas
p("lambda.immediate.return_capture", T + 'val g = (| | nothrow => { return t; })(); return rc(tis(g, "t") and tis(t, "t"));')
p("lambda.immediate.return_field", H + 'val g = (| | nothrow => { return h.tag; })(); return rc(tis(g, "h") and tis(h.tag, "h"));')
p("lambda.immediate.tail_capture", T + 'val g = (| | nothrow => t)(); return rc(tis(g, "t") and tis(t, "t"));')
p("lambda.immediate.tail_field", H + 'val g = (| | nothrow => h.tag)(); return rc(tis(g, "h") and tis(h.tag, "h"));')
p("lambda.immediate.tail_param", T + 'val g = (|x: Tag| nothrow => x)(t); return rc(tis(g, "t") and tis(t, "t"));')
p("lambda.immediate.block_tail_field", H + 'val g = (| | nothrow => { h.tag })(); return rc(tis(g, "h") and tis(h.tag, "h"));')
p("lambda.immediate.copy_capture", T + 'val g = (| | captures(copy t) nothrow => { return t; })(); return rc(tis(g, "t") and tis(t, "t"));')
p("lambda.immediate.string_copy_capture", 'val s = "s" + "-heap"; val g = (| | captures(copy s) nothrow => { return s; })(); return rc(iss(g, "s") and iss(s, "s"));')
p("lambda.immediate.move_capture", T + 'val g = (| | captures(move t) nothrow => { return t; })(); return rc(tis(g, "t"));')
p("lambda.immediate.ternary", T + 'val g = (| | nothrow => { return rc(true) == 0 ? t : mk("u"); })(); return rc(tis(g, "t") and tis(t, "t"));')
p("lambda.immediate.bool_capture", 'val g = (| | nothrow => { return yes ? 0 : 1; })(); return g;')
p("lambda.immediate.borrow_only_capture", T + 'val g = (| | nothrow => { return t.text.byte_length(); })(); return rc(g == 6 and tis(t, "t"));')
p("lambda.immediate.unused_copy_capture", T + 'val g = (| | captures(copy t) nothrow => { return 6; })(); return rc(g == 6 and tis(t, "t"));')
p("lambda.immediate.borrow_capture", T + 'val g = (| | captures(&t) nothrow => { return t.text.byte_length(); })(); return rc(g == 6 and tis(t, "t"));')
p("lambda.boxed.borrow_only_capture", T + 'val cb = core.callback0(| | captures(copy t) nothrow => { return t.text.byte_length(); }); return rc(cb.call() == 6 and cb.call() == 6 and tis(t, "t"));')
p("lambda.boxed.unused_copy_capture", T + 'val cb = core.callback0(| | captures(copy t) nothrow => { return 6; }); return rc(cb.call() == 6 and tis(t, "t"));')
p("lambda.boxed.string_copy_capture", 'val s = "s" + "-heap"; val cb = core.callback0(| | captures(copy s) nothrow => { return s; }); val a = cb.call(); val b = cb.call(); return rc(iss(a, "s") and iss(b, "s") and iss(s, "s"));')
p("lambda.boxed.move_capture", T + 'val cb = core.callback0(| | captures(move t) nothrow => { return t; }); val a = cb.call(); val b = cb.call(); return rc(tis(a, "t") and tis(b, "t"));')
p("lambda.immediate.statement", T + 'val g = (| | nothrow => { t; return 0; })(); return rc(tis(t, "t"));')
p("lambda.boxed.return_capture", T + 'val cb = core.callback0(| | captures(copy t) nothrow => { return t; }); val a = cb.call(); val b = cb.call(); return rc(tis(a, "t") and tis(b, "t") and tis(t, "t"));')
p("lambda.boxed.return_field", H + 'val cb = core.callback0(| | captures(move h) nothrow => { return h.tag; }); val a = cb.call(); val b = cb.call(); return rc(tis(a, "h") and tis(b, "h"));')
p("lambda.boxed.tail_field", H + 'val cb = core.callback0(| | captures(move h) nothrow => h.tag); val a = cb.call(); val b = cb.call(); return rc(tis(a, "h") and tis(b, "h"));')
p("lambda.boxed.ternary", T + 'val cb = core.callback0(| | captures(copy t) nothrow => { return rc(true) == 0 ? t : mk("u"); }); val a = cb.call(); val b = cb.call(); return rc(tis(a, "t") and tis(b, "t") and tis(t, "t"));')
p("lambda.boxed.ternary_local", 'val cb = core.callback0(| | nothrow => { val t = mk("t"); val g = rc(true) == 0 ? t : mk("u"); return rc(tis(g, "t") and tis(t, "t")); }); return cb.call();')
p("lambda.boxed.statement", T + 'val cb = core.callback0(| | captures(copy t) nothrow => { t; return rc(tis(t, "t")); }); return cb.call() + cb.call();')
p("lambda.boxed.argument_twice", T + 'val cb = core.callback0(| | captures(copy t) nothrow => { return eat(t); }); return rc(cb.call() == 6 and cb.call() == 6 and tis(t, "t"));')

# --- iteration, f-string, copy
p("for.array_twice", T + 'var xs: Array<Tag> = []; xs.push(mk("t")); xs.push(mk("t")); var n = 0; for x in xs { if tis(x, "t") { n = n + 1; } } for x in xs { if tis(x, "t") { n = n + 1; } } return rc(n == 4);')
p("fstring.field", H + 'val s = f"{h.tag.text}"; return rc(iss(s, "h") and tis(h.tag, "h"));')
p("copy.local", T + 'val g = copy t; return rc(tis(g, "t") and tis(t, "t"));')
p("copy.field", H + 'val g = copy h.tag; return rc(tis(g, "h") and tis(h.tag, "h"));')


# Probes that crash the compiler: compiled alone.
CRASHES = {"replace.noncopy.boxed_capture", "drop_value.noncopy.boxed_capture", "ternary.ref_coerced", "lambda.immediate.bool_capture", "lambda.immediate.borrow_capture"}


def program(names: list[str]) -> str:
	"""One program holding `names`, one probe per line; the first argument picks the probe to run."""
	lines, arms = [], []
	for name in names:
		i = list(P).index(name)
		body, decl = (re.sub(r"\bf\(", f"f{i}(", part) for part in P[name])
		lines.append(f"{decl} fn probe{i}() nothrow -> Int {{ {body} }}")
		arms.append(f'\tif argv[1] == "{i}" {{ return probe{i}(); }}\n')
	return PRE + "\n".join(lines) + "\npub fn main(argv: Array<String>) nothrow -> Int {\n" + "".join(arms) + "\treturn 99;\n}\n"


def driftc(src: Path, *flags: str) -> subprocess.CompletedProcess[str]:
	cmd = [sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", "stdlib", "--allow-unsafe", *flags, str(src), "--entry", "main::main"]
	return subprocess.run(cmd, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True)


def rejected(src: Path, names: list[str]) -> tuple[dict[str, str], str]:
	"""Diagnostics of a failed compile per probe, by line; the raw output of the compile when it failed."""
	cp = driftc(src, "--json", "-o", str(OUT / "unused"))
	if cp.returncode == 0:
		return {}, ""
	try:
		diags = json.loads(cp.stdout).get("diagnostics", [])
	except ValueError:
		return {}, cp.stdout + cp.stderr
	first = PRE.count("\n") + 1
	out: dict[str, str] = {}
	for d in diags:
		at = (d.get("line") or 0) - first
		if d.get("severity") == "error" and 0 <= at < len(names):
			out.setdefault(names[at], f"{d['message']} [{d.get('code')}, {d.get('phase')}]")
	return out, cp.stdout + cp.stderr


def run(name: str, exes: dict[str, Path]) -> tuple[str, str]:
	i = str(list(P).index(name))
	normal = subprocess.run([str(exes["normal"]), i], capture_output=True, text=True, errors="replace")
	san = subprocess.run([str(exes["asan"]), i], capture_output=True, text=True, errors="replace", env={**os.environ, "ASAN_OPTIONS": "detect_leaks=0"})
	(OUT / f"{name}.asan.txt").write_text(san.stderr, encoding="utf-8")
	bad = re.search(r"ERROR: AddressSanitizer: ([\w-]+)", san.stderr)
	asan = bad.group(1) if bad else f"exit {san.returncode}"
	verdict = "uaf" if bad else "ok" if (normal.returncode, san.returncode) == (0, 0) else "wrong value"
	if verdict == "ok":
		# LeakSanitizer cannot attach to its own threads in the worker container, so leaks are read from valgrind.
		vg = subprocess.run(["valgrind", "--leak-check=full", str(exes["normal"]), i], capture_output=True, text=True, errors="replace")
		(OUT / f"{name}.valgrind.txt").write_text(vg.stderr, encoding="utf-8")
		lost = re.search(r"definitely lost: ([1-9][\d,]* bytes in [\d,]+ blocks)", vg.stderr)
		if lost:
			verdict = "leak"
			asan += f"; valgrind lost {lost.group(1)}"
		elif re.search(r"Invalid (read|write|free)", vg.stderr):
			verdict = "uaf"
			asan += "; valgrind invalid access"
	said = [ln for ln in (normal.stdout + normal.stderr).splitlines() if ln.startswith(("destroy", "[drift"))]
	return verdict, f"normal exit {normal.returncode}{' [' + '; '.join(said) + ']' if said else ''}; asan {asan}"


def main(argv: list[str]) -> int:
	if argv[:1] == ["--src"]:
		print(program(argv[1:]))
		return 0
	names = [n for n in P if not argv or any(n.startswith(a) for a in argv)]
	OUT.mkdir(parents=True, exist_ok=True)
	src = OUT / "main.drift"
	result: dict[str, tuple[str, str]] = {}
	for name in (n for n in names if n in CRASHES):
		src.write_text(program([name]), encoding="utf-8")
		errs, raw = rejected(src, [name])
		result[name] = ("rejected", errs[name]) if errs else ("ICE", raw.strip().splitlines()[-1]) if raw else ("compiles", "remove it from CRASHES")
	while True:
		live = [n for n in names if n not in result]
		src.write_text(program(live), encoding="utf-8")
		errs, raw = rejected(src, live)
		if not raw:
			break
		if not errs:
			print("\n".join(f"{n} {r}" for n, r in result.items()), raw[-3000:], sep="\n")
			return 1
		result.update({n: ("rejected", msg) for n, msg in errs.items()})
	exes = {"normal": OUT / "normal", "asan": OUT / "asan"}
	for kind, exe in exes.items():
		cp = driftc(src, *(["--sanitize", "address"] if kind == "asan" else []), "-o", str(exe))
		if cp.returncode != 0:
			print(cp.stdout[-3000:] + cp.stderr[-3000:])
			return 1
	with ThreadPoolExecutor(4) as pool:
		result.update(zip(live, pool.map(lambda n: run(n, exes), live)))
	for name in names:
		print(f"{name:40} {result[name][0]:12} {result[name][1]}")
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
