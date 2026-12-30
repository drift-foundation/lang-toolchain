# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A value that holds a reference must not outlive what the reference points at.

Two rules are checked by one origin analysis (`lang/driftc/stage1/ref_origins.py`):

- Return: a returned value may not hold a reference to a local or a temporary
  of the returning function, whatever type carries the reference (`&T`,
  `Optional<&T>`, a variant arm, a struct field at any depth, an array
  element, a type argument, an interface value that erases such a value) and
  however the value reached the `return` (ternary, `match`, re-assignment, a
  callee that hands its argument back).
- Store: a reference may not be written into a place that lives longer than
  its referent: an outer local, or anything reached through a parameter. A
  store made by a callee counts, and so does one made by a built-in array
  method on a local array, through a function value, by an implementation
  behind an interface, and by a lambda where it is called.

The valid programs are compiled, linked and run, so that accepting them is
shown to lower and execute, not only to type-check.

Not covered here: a borrowed view that keeps a raw pointer instead of a `&T`.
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

_RETURN_REF = "reference return must be derived from a reference parameter (MVP escape rule)"
_RETURN_AGGREGATE = "borrowed aggregate return must derive from a reference parameter (MVP escape rule)"
_RETURN_HOLDS = "returned value holds a reference to '{name}', which does not outlive the function (MVP escape rule)"
_STORE_LOCAL = "cannot store a reference to '{name}' in '{target}': '{name}' does not live as long as '{target}'"
_STORE_PARAM = "cannot store a reference to '{name}' through parameter '{target}': '{name}' does not outlive the call"
_STORE_STATIC = "cannot pass a reference to '{name}' to retaining parameter '{target}': '{name}' does not outlive the call"
_STORE_CALLEE_LOCAL = "cannot store a reference to a local of the called function in '{target}': a local of the called function does not live as long as '{target}'"
_CALL_RETURNS_LOCAL = "call result holds a reference to a local of the called function, which does not outlive the call (MVP escape rule)"

_PRELUDE = """\
module main;
import std.core as core;
import std.mem as mem;
import std.containers as containers;
import std.concurrent as conc;
import std.runtime as rt;
import std.iter as iter;
use trait iter.SinglePassIterator;

pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }
pub struct Nest { pub v: View }
pub struct Box<T> { pub v: T }
pub struct OptField { pub o: Optional<&Handle> }
pub variant MaybeRef<T> { Yes(value: T), No }
pub variant Two { Both(h: &Handle, n: Int), Neither }
interface Speaker { fn speak(self: &Self) nothrow -> Int; }
implement Speaker for View { pub fn speak(self: &View) nothrow -> Int { return self.h.tag; } }

fn opt(o: Optional<&Handle>) nothrow -> Int {
	match o { Some(p) => { return p.tag; }, None => { return 1; } }
}
"""


def _stdlib() -> Path:
	return stdlib_root() or (ROOT / "stdlib")


def _error_diags(tmp_path: Path, source: str, *extra_sources: tuple[str, str]) -> list[dict]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	paths = [str(src)]
	for name, text in extra_sources:
		extra = tmp_path / name
		extra.write_text(text, encoding="utf-8")
		paths.append(str(extra))
	out = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), "--test-build-only", *paths, "--json"],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(90),
	)
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	payload = json.loads(out.stdout)
	return [d for d in payload.get("diagnostics", []) if d.get("severity") == "error"]


def _compile_and_run(tmp_path: Path, source: str) -> int:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(_stdlib()), str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120),
	)
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert out_bin.exists(), "binary not produced"
	return subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode


def _position_of(source: str, marker: str) -> tuple[int, int]:
	"""1-based (line, column) of the only occurrence of `marker` in `source`."""
	assert source.count(marker) == 1, f"marker {marker!r} must occur exactly once"
	offset = source.index(marker)
	line = source.count("\n", 0, offset) + 1
	column = offset - (source.rfind("\n", 0, offset) + 1) + 1
	return line, column


def _assert_rejected(tmp_path: Path, body: str, message: str, marker: str) -> None:
	source = _PRELUDE + body
	errors = _error_diags(tmp_path, source)
	assert errors, "program was accepted"
	line, column = _position_of(source, marker)
	hits = [d for d in errors if message in d.get("message", "")]
	assert hits, f"expected {message!r}, got {[d.get('message') for d in errors]}"
	assert any(d.get("line") == line and d.get("column") == column for d in hits), f"expected {line}:{column}, got {[(d.get('line'), d.get('column')) for d in hits]}"
	assert all(d.get("phase") == "typecheck" for d in hits), hits


# Returned value holds a reference to a local. (body, message, text the span starts at)
_RETURN_REJECTED: dict[str, tuple[str, str, str]] = {
	"optional": ("""
fn make() nothrow -> Optional<&Handle> {
	val h = Handle(tag = 42);
	return Optional::Some(&h);
}
pub fn main() nothrow -> Int { val r = make(); return opt(r); }
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"optional_via_local": ("""
fn make() nothrow -> Optional<&Handle> {
	val h = Handle(tag = 42);
	val o: Optional<&Handle> = Optional::Some(&h);
	return o;
}
pub fn main() nothrow -> Int { val r = make(); return opt(r); }
""", _RETURN_HOLDS.format(name="h"), "return o;"),
	"user_variant": ("""
fn make() nothrow -> MaybeRef<&Handle> {
	val h = Handle(tag = 42);
	return MaybeRef::Yes(&h);
}
pub fn main() nothrow -> Int { val r = make(); match r { Yes(p) => { return p.tag; }, No => { return 1; } } }
""", _RETURN_HOLDS.format(name="h"), "return MaybeRef::Yes(&h)"),
	"result": ("""
fn make() nothrow -> core.Result<&Handle, Int> {
	val h = Handle(tag = 42);
	return core.Result::Ok(&h);
}
pub fn main() nothrow -> Int { val r = make(); match r { core.Result::Ok(p) => { return p.tag; }, core.Result::Err(_) => { return 1; } } }
""", _RETURN_HOLDS.format(name="h"), "return core.Result::Ok(&h)"),
	"nested_struct": ("""
fn make() nothrow -> Nest {
	val h = Handle(tag = 42);
	return Nest(v = View(h = &h));
}
pub fn main() nothrow -> Int { val r = make(); return r.v.h.tag; }
""", _RETURN_HOLDS.format(name="h"), "return Nest(v = View(h = &h))"),
	"two_field_arm": ("""
fn make() nothrow -> Two {
	val h = Handle(tag = 42);
	return Two::Both(&h, 0);
}
pub fn main() nothrow -> Int { val r = make(); match r { Both(p, n) => { return p.tag + n; }, Neither => { return 1; } } }
""", _RETURN_HOLDS.format(name="h"), "return Two::Both(&h, 0)"),
	"array_of_refs": ("""
fn make() nothrow -> Array<&Handle> {
	val h = Handle(tag = 42);
	return [&h];
}
pub fn main() nothrow -> Int { val r = make(); val p = r[0]; return p.tag; }
""", _RETURN_HOLDS.format(name="h"), "return [&h]"),
	"generic_struct_of_struct": ("""
fn make() nothrow -> Box<View> {
	val h = Handle(tag = 42);
	return Box<type View>(v = View(h = &h));
}
pub fn main() nothrow -> Int { val r = make(); return r.v.h.tag; }
""", _RETURN_HOLDS.format(name="h"), "return Box<type View>"),
	"struct_with_optional_field": ("""
fn make() nothrow -> OptField {
	val h = Handle(tag = 42);
	return OptField(o = Optional::Some(&h));
}
pub fn main() nothrow -> Int { val r = make(); return opt(r.o); }
""", _RETURN_HOLDS.format(name="h"), "return OptField("),
	"interface_erased": ("""
fn make() nothrow -> Speaker {
	val h = Handle(tag = 42);
	val v = View(h = &h);
	return move v;
}
pub fn main() nothrow -> Int { val r = make(); return r.speak(); }
""", _RETURN_HOLDS.format(name="h"), "return move v;"),
	"arc_of_optional": ("""
fn make() nothrow -> conc.Arc<Optional<&Handle>> {
	val h = Handle(tag = 42);
	val o: Optional<&Handle> = Optional::Some(&h);
	return conc.arc(o);
}
pub fn main() nothrow -> Int { val r = make(); return opt(*r.get()); }
""", _RETURN_HOLDS.format(name="h"), "return conc.arc(o)"),
	"interface_via_callee": ("""
fn make(p: &Handle) nothrow -> Speaker { val v = View(h = p); return move v; }
fn outer() nothrow -> Speaker {
	val h = Handle(tag = 42);
	return make(h);
}
pub fn main() nothrow -> Int { val r = outer(); return r.speak(); }
""", _RETURN_HOLDS.format(name="h"), "return make(h)"),
	# A lambda body is checked where it is written. Before, a `&T` returned by a lambda body was rejected only when the
	# program was compiled, not by a check-only run like this one.
	"lambda_result_ref": ("""
pub fn main() nothrow -> Int {
	val f: core.Callback0<&Handle> = core.callback0(| | nothrow -> &Handle => {
		val h = Handle(tag = 42);
		return &h;
	});
	val r = f.call();
	return r.tag;
}
""", _RETURN_REF, "return &h;"),
	"lambda_result_optional": ("""
pub fn main() nothrow -> Int {
	val f: core.Callback0<Optional<&Handle>> = core.callback0(| | nothrow -> Optional<&Handle> => {
		val h = Handle(tag = 42);
		return Optional::Some(&h);
	});
	val r = f.call();
	return opt(r);
}
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"struct_from_ternary": ("""
fn make(y: Bool) nothrow -> View {
	val h = Handle(tag = 42);
	return y ? View(h = &h) : View(h = &h);
}
pub fn main() nothrow -> Int { val r = make(true); return r.h.tag; }
""", _RETURN_AGGREGATE, "return y ?"),
	"struct_from_match_value": ("""
fn make(k: Int) nothrow -> View {
	val h = Handle(tag = 42);
	val v = match k { 1 => { View(h = &h) }, default => { View(h = &h) } };
	return v;
}
pub fn main() nothrow -> Int { val r = make(1); return r.h.tag; }
""", _RETURN_AGGREGATE, "return v;"),
	"struct_from_free_fn_second_param": ("""
fn mk(n: Int, h: &Handle) nothrow -> View { return View(h = h); }
fn make() nothrow -> View {
	val h = Handle(tag = 42);
	return mk(1, h);
}
pub fn main() nothrow -> Int { val r = make(); return r.h.tag; }
""", _RETURN_AGGREGATE, "return mk(1, h)"),
	"struct_from_method_argument": ("""
implement Handle { pub fn other(self: &Handle, o: &Handle) nothrow -> View { return View(h = o); } }
fn make(p: &Handle) nothrow -> View {
	val h = Handle(tag = 42);
	return p.other(h);
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); return r.h.tag; }
""", _RETURN_AGGREGATE, "return p.other(h)"),
	"ref_from_method_argument": ("""
implement Handle { pub fn pick(self: &Handle, o: &Handle) nothrow -> &Handle { return o; } }
fn make(p: &Handle) nothrow -> &Handle {
	val h = Handle(tag = 42);
	return p.pick(h);
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); return r.tag; }
""", _RETURN_REF, "return p.pick(h)"),
	"ref_reassigned": ("""
fn make(p: &Handle) nothrow -> &Handle {
	val h = Handle(tag = 42);
	var r = p;
	r = &h;
	return r;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); return r.tag; }
""", _RETURN_REF, "return r;"),
	"ref_return_in_match_arm": ("""
fn make(p: &Handle, k: Int) nothrow -> &Handle {
	val h = Handle(tag = 42);
	match k { 1 => { return &h; }, default => { return p; } }
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a, 1); return r.tag; }
""", _RETURN_REF, "return &h;"),
	"ref_return_in_for": ("""
fn make(p: &Handle) nothrow -> &Handle {
	val h = Handle(tag = 42);
	val xs = [1, 2];
	for x in xs { return &h; }
	return p;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); return r.tag; }
""", _RETURN_REF, "return &h;"),
	"ref_return_in_bare_block": ("""
fn make(p: &Handle) nothrow -> &Handle {
	val h = Handle(tag = 42);
	{ return &h; }
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); return r.tag; }
""", _RETURN_REF, "return &h;"),
	"struct_field_reassigned": ("""
fn make(p: &Handle) nothrow -> View {
	val h = Handle(tag = 42);
	var v = View(h = p);
	v.h = &h;
	return v;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); return r.h.tag; }
""", _RETURN_AGGREGATE, "return v;"),
	"optional_through_generic_identity": ("""
fn id<T>(x: T) nothrow -> T { return move x; }
fn make() nothrow -> Optional<&Handle> {
	val h = Handle(tag = 42);
	val o: Optional<&Handle> = Optional::Some(&h);
	return id<type Optional<&Handle>>(o);
}
pub fn main() nothrow -> Int { val r = make(); return opt(r); }
""", _RETURN_HOLDS.format(name="h"), "return id<type Optional<&Handle>>(o)"),
	"ref_assigned_from_local_ref": ("""
fn make(p: &Handle) nothrow -> &Handle {
	val h = Handle(tag = 42);
	val q = &h;
	var r = p;
	r = q;
	return r;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); return r.tag; }
""", _RETURN_REF, "return r;"),
	"struct_reassigned": ("""
fn make(p: &Handle) nothrow -> View {
	val h = Handle(tag = 42);
	var v = View(h = p);
	v = View(h = &h);
	return v;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); return r.h.tag; }
""", _RETURN_AGGREGATE, "return v;"),
	"by_value_parameter_borrowed": ("""
fn make(h: Handle) nothrow -> Optional<&Handle> {
	return Optional::Some(&h);
}
pub fn main() nothrow -> Int { val r = make(Handle(tag = 42)); return opt(r); }
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"interface_callback_capture": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val v = View(h = &h);
	val s: Speaker = move v;
	return core.callback0(| | captures(move s) nothrow => { return s.speak(); });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", _RETURN_HOLDS.format(name="h"), "return core.callback0("),
	"local_array_get": ("""
fn make() nothrow -> Optional<&Handle> {
	val xs = [Handle(tag = 42)];
	return xs.get(0);
}
pub fn main() nothrow -> Int { val r = make(); return opt(r); }
""", _RETURN_HOLDS.format(name="xs"), "return xs.get(0)"),
	"local_array_filled_by_push": ("""
fn make() nothrow -> Array<&Handle> {
	val h = Handle(tag = 42);
	var xs: Array<&Handle> = [];
	val p = &h;
	xs.push(p);
	return move xs;
}
pub fn main() nothrow -> Int { val r = make(); val p = r[0]; return p.tag; }
""", _RETURN_HOLDS.format(name="h"), "return move xs"),
	"function_value_result_behind_interface": ("""
fn mk(p: &Handle) nothrow -> Speaker { val v = View(h = p); return move v; }
fn outer(f: Fn(&Handle) nothrow -> Speaker) nothrow -> Speaker {
	val h = Handle(tag = 42);
	return f(&h);
}
pub fn main() nothrow -> Int { val s = outer(mk); return s.speak(); }
""", _CALL_RETURNS_LOCAL, "(mk); return s.speak()"),
	"generic_function_hands_argument_to_function_value": ("""
fn apply<T, R>(f: Fn(T) nothrow -> R, x: T) nothrow -> R { return f(x); }
fn wrap(p: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(p); }
fn make() nothrow -> Optional<&Handle> {
	val h = Handle(tag = 42);
	return apply<type &Handle, Optional<&Handle>>(wrap, &h);
}
pub fn main() nothrow -> Int { return opt(make()); }
""", _RETURN_HOLDS.format(name="h"), "return apply<"),
	"generic_method_hands_field_to_function_value": ("""
implement<T> Box<T> { pub fn map<R>(self: &Box<T>, f: Fn(&T) nothrow -> R) nothrow -> R { return f(&self.v); } }
fn wrap(p: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(p); }
fn make() nothrow -> Optional<&Handle> {
	val b = Box<type Handle>(v = Handle(tag = 42));
	return b.map<type Optional<&Handle>>(wrap);
}
pub fn main() nothrow -> Int { return opt(make()); }
""", _RETURN_HOLDS.format(name="b"), "return b.map<"),
	"generic_function_hands_argument_to_callback": ("""
fn with_handle<R>(h: &Handle, var body: core.Callback1<&Handle, R>) nothrow -> R { return body.call(h); }
fn make() nothrow -> Optional<&Handle> {
	val h = Handle(tag = 42);
	return with_handle<type Optional<&Handle>>(h, core.callback1(|p: &Handle| nothrow => { Optional::Some(p) }));
}
pub fn main() nothrow -> Int { return opt(make()); }
""", _RETURN_HOLDS.format(name="h"), "return with_handle<"),
}


# A reference stored in a place that outlives its referent.
_STORE_REJECTED: dict[str, tuple[str, str, str]] = {
	"through_mut_optional": ("""
fn fill(o: &mut Optional<&Handle>) nothrow -> Void {
	val h = Handle(tag = 42);
	*o = Optional::Some(&h);
}
pub fn main() nothrow -> Int { var r: Optional<&Handle> = Optional<&Handle>::None(); fill(r); return opt(r); }
""", _STORE_PARAM.format(name="h", target="o"), "*o = Optional::Some(&h)"),
	"through_mut_struct_ref_field": ("""
fn fill(v: &mut View) nothrow -> Void {
	val h = Handle(tag = 42);
	v.h = &h;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); fill(v); return v.h.tag; }
""", _STORE_PARAM.format(name="h", target="v"), "v.h = &h"),
	"through_mut_optional_field": ("""
fn fill(v: &mut OptField) nothrow -> Void {
	val h = Handle(tag = 42);
	v.o = Optional::Some(&h);
}
pub fn main() nothrow -> Int { var v = OptField(o = Optional<&Handle>::None()); fill(v); return opt(v.o); }
""", _STORE_PARAM.format(name="h", target="v"), "v.o = Optional::Some(&h)"),
	"ref_in_inner_scope": ("""
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var r = &a;
	if a.tag == 9 {
		val h = Handle(tag = 42);
		r = &h;
	}
	return r.tag;
}
""", _STORE_LOCAL.format(name="h", target="r"), "r = &h"),
	"optional_in_inner_scope": ("""
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var r: Optional<&Handle> = Optional<&Handle>::None();
	if a.tag == 9 {
		val h = Handle(tag = 42);
		r = Optional::Some(&h);
	}
	return opt(r);
}
""", _STORE_LOCAL.format(name="h", target="r"), "r = Optional::Some(&h)"),
	"array_push_through_parameter": ("""
fn fill(xs: &mut Array<&Handle>) nothrow -> Void {
	val h = Handle(tag = 42);
	val p = &h;
	xs.push(p);
}
pub fn main() nothrow -> Int { var xs: Array<&Handle> = []; fill(xs); val p = xs[0]; return p.tag; }
""", _STORE_PARAM.format(name="h", target="xs"), "(p);"),
	"hashmap_insert_through_parameter": ("""
fn fill(m: &mut containers.HashMap<Int, &Handle>) nothrow -> Void {
	val h = Handle(tag = 42);
	val p = &h;
	m.insert(1, p);
}
pub fn main() nothrow -> Int { var m = containers.hash_map<type Int, &Handle>(); fill(m); match m.get(1) { Some(p) => { return p.tag; }, None => { return 1; } } }
""", _STORE_PARAM.format(name="h", target="m"), "(1, p)"),
	"mem_replace_through_parameter": ("""
fn fill(o: &mut Optional<&Handle>) nothrow -> Void {
	val h = Handle(tag = 42);
	val _ = mem.replace(o, Optional::Some(&h));
}
pub fn main() nothrow -> Int { var r: Optional<&Handle> = Optional<&Handle>::None(); fill(r); return opt(r); }
""", _STORE_PARAM.format(name="h", target="o"), "o, Optional::Some(&h))"),
	"registry_optional": ("""
fn fill() nothrow -> Void {
	val h = Handle(tag = 42);
	val o: Optional<&Handle> = Optional::Some(&h);
	val reg = rt.global_registry();
	val _ = reg.set<type Optional<&Handle>>(o);
}
pub fn main() nothrow -> Int { fill(); return 0; }
""", _STORE_STATIC.format(name="h", target="value"), "<type Optional<&Handle>>(o)"),
	"struct_field_in_inner_scope": ("""
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	if a.tag == 9 {
		val h = Handle(tag = 42);
		v.h = &h;
	}
	return v.h.tag;
}
""", _STORE_LOCAL.format(name="h", target="v"), "v.h = &h"),
	"struct_rebound_in_inner_scope": ("""
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	if a.tag == 9 {
		val h = Handle(tag = 42);
		v = View(h = &h);
	}
	return v.h.tag;
}
""", _STORE_LOCAL.format(name="h", target="v"), "v = View(h = &h)"),
	"heap_ref_in_inner_scope": ("""
pub fn main() nothrow -> Int {
	val a = [9];
	var r = &a;
	if a.len == 1 {
		val b = [42, 1, 2];
		r = &b;
	}
	val c = [7, 7, 7];
	return r[0] + c[0] - 7;
}
""", _STORE_LOCAL.format(name="b", target="r"), "r = &b"),
	"heap_optional_in_inner_scope": ("""
pub fn main() nothrow -> Int {
	val a = [9];
	var r: Optional<&Array<Int>> = Optional::Some(&a);
	if a.len == 1 {
		val b = [42, 1, 2];
		r = Optional::Some(&b);
	}
	val c = [7, 7, 7];
	match r { Some(p) => { return p[0] + c[0] - 7; }, None => { return 1; } }
}
""", _STORE_LOCAL.format(name="b", target="r"), "r = Optional::Some(&b)"),
	"heap_ref_in_bare_block": ("""
pub fn main() nothrow -> Int {
	val a = [9];
	var r = &a;
	{
		val b = [42, 1, 2];
		r = &b;
	}
	val c = [7, 7, 7];
	return r[0] + c[0] - 7;
}
""", _STORE_LOCAL.format(name="b", target="r"), "r = &b"),
	"store_made_by_callee": ("""
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	if a.tag == 9 {
		val h = Handle(tag = 42);
		stash(v, h);
	}
	return v.h.tag;
}
""", _STORE_LOCAL.format(name="h", target="v"), "(v, h);"),
	"store_made_by_callee_of_callee": ("""
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
fn relay(h: &Handle, v: &mut View) nothrow -> Void { stash(v, h); }
fn fill(v: &mut View) nothrow -> Void {
	val h = Handle(tag = 42);
	relay(h, v);
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); fill(v); return v.h.tag; }
""", _STORE_PARAM.format(name="h", target="v"), "(h, v);"),
	"loop_item_into_outer": ("""
fn items() nothrow -> Array<Handle> { return [Handle(tag = 42)]; }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var r = &a;
	var i = 0;
	while i < 1 {
		val xs = items();
		r = &xs[0];
		i = i + 1;
	}
	return r.tag;
}
""", _STORE_LOCAL.format(name="xs", target="r"), "r = &xs[0]"),
	"local_array_push": ("""
pub fn main() nothrow -> Int {
	var xs: Array<&Handle> = [];
	if true {
		val h = Handle(tag = 42);
		val p = &h;
		xs.push(p);
	}
	val q = xs[0];
	return q.tag;
}
""", _STORE_LOCAL.format(name="h", target="xs"), "(p);"),
	"local_array_set": ("""
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var xs: Array<&Handle> = [&a];
	if a.tag == 9 {
		val h = Handle(tag = 42);
		val p = &h;
		xs.set(0, p);
	}
	val q = xs[0];
	return q.tag;
}
""", _STORE_LOCAL.format(name="h", target="xs"), "(0, p);"),
	"local_array_insert": ("""
pub fn main() nothrow -> Int {
	var xs: Array<&Handle> = [];
	if true {
		val h = Handle(tag = 42);
		val p = &h;
		xs.insert(0, p);
	}
	val q = xs[0];
	return q.tag;
}
""", _STORE_LOCAL.format(name="h", target="xs"), "(0, p);"),
	"local_array_extend": ("""
pub fn main() nothrow -> Int {
	var xs: Array<&Handle> = [];
	if true {
		val h = Handle(tag = 42);
		val ys = [&h];
		xs.extend(ys);
	}
	val q = xs[0];
	return q.tag;
}
""", _STORE_LOCAL.format(name="h", target="xs"), "(ys);"),
	"local_array_get_into_outer_variable": ("""
pub fn main() nothrow -> Int {
	var r: Optional<&Handle> = Optional<&Handle>::None();
	if true {
		val xs = [Handle(tag = 42)];
		r = xs.get(0);
	}
	return opt(r);
}
""", _STORE_LOCAL.format(name="xs", target="r"), "r = xs.get(0)"),
	"local_array_range_into_outer_variable": ("""
pub fn main() nothrow -> Int {
	val a = [Handle(tag = 9)];
	var r = a.range();
	if true {
		val xs = [Handle(tag = 42)];
		r = xs.range();
	}
	return 42;
}
""", _STORE_LOCAL.format(name="xs", target="r"), "r = xs.range()"),
	"through_function_value": ("""
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	val f: Fn(&mut View, &Handle) nothrow -> Void = stash;
	if a.tag == 9 {
		val h = Handle(tag = 42);
		f(v, &h);
	}
	return v.h.tag;
}
""", _STORE_LOCAL.format(name="h", target="v"), "(v, &h);"),
	"through_function_value_that_a_call_returned": ("""
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
fn pick() nothrow -> Fn(&mut View, &Handle) nothrow -> Void { return stash; }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	if a.tag == 9 {
		val h = Handle(tag = 42);
		val f = pick();
		f(&mut v, &h);
	}
	return v.h.tag;
}
""", _STORE_LOCAL.format(name="h", target="v"), "(&mut v, &h);"),
	"through_function_value_in_a_struct_field": ("""
pub struct Ops { pub f: Fn(&mut View, &Handle) nothrow -> Void }
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
fn run(o: &Ops, v: &mut View, h: &Handle) nothrow -> Void { val g = o.f; g(v, h); }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	val o = Ops(f = stash);
	if a.tag == 9 {
		val h = Handle(tag = 42);
		run(o, v, h);
	}
	return v.h.tag;
}
""", _STORE_LOCAL.format(name="h", target="v"), "(o, v, h);"),
	"function_value_stores_a_local_of_the_function_that_calls_it": ("""
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
fn run(f: Fn(&mut View, &Handle) nothrow -> Void, v: &mut View) nothrow -> Void { val h = Handle(tag = 42); f(v, &h); }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	run(stash, v);
	return v.h.tag;
}
""", _STORE_CALLEE_LOCAL.format(target="v"), "(stash, v);"),
	"through_interface_method": ("""
interface Sink { fn put(self: &mut Self, h: &Handle) nothrow -> Void; fn tag(self: &Self) nothrow -> Int; }
implement Sink for View { pub fn put(self: &mut View, h: &Handle) nothrow -> Void { self.h = h; } pub fn tag(self: &View) nothrow -> Int { return self.h.tag; } }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	val v = View(h = &a);
	var s: Sink = move v;
	if a.tag == 9 {
		val h = Handle(tag = 42);
		s.put(h);
	}
	return s.tag();
}
""", _STORE_LOCAL.format(name="h", target="s"), "(h);"),
	"through_interface_method_of_another_implementation": ("""
pub struct Count { pub n: Int }
interface Sink { fn put(self: &mut Self, h: &Handle) nothrow -> Void; fn tag(self: &Self) nothrow -> Int; }
implement Sink for Count { pub fn put(self: &mut Count, h: &Handle) nothrow -> Void { self.n = h.tag; } pub fn tag(self: &Count) nothrow -> Int { return self.n; } }
implement Sink for View { pub fn put(self: &mut View, h: &Handle) nothrow -> Void { self.h = h; } pub fn tag(self: &View) nothrow -> Int { return self.h.tag; } }
pub fn main() nothrow -> Int {
	val c = Count(n = 1);
	var s: Sink = move c;
	if true {
		val h = Handle(tag = 42);
		s.put(h);
	}
	return s.tag();
}
""", _STORE_LOCAL.format(name="h", target="s"), "(h);"),
	"lambda_called_where_written_stores_its_argument": ("""
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var r = &a;
	if a.tag == 9 {
		val h = Handle(tag = 42);
		val _ = (|x: &Handle| captures(&mut r) nothrow => { r = x; return 0; })(h);
	}
	return r.tag;
}
""", _STORE_LOCAL.format(name="h", target="r"), "(h);"),
	"callback_handed_to_function_stores_its_argument": ("""
fn each(xs: &Array<Handle>, f: core.Callback1<&Handle, Int>) nothrow -> Int { return f.call(&xs[0]); }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var r = &a;
	if a.tag == 9 {
		val xs = [Handle(tag = 42)];
		val _ = each(xs, |x: &Handle| captures(&mut r) nothrow => { r = x; return 0; });
	}
	return r.tag;
}
""", _STORE_LOCAL.format(name="xs", target="r"), "(xs, |x"),
	"callback_handed_on_by_a_second_function": ("""
fn each(xs: &Array<Handle>, f: core.Callback1<&Handle, Int>) nothrow -> Int { return f.call(&xs[0]); }
fn first(xs: &Array<Handle>, f: core.Callback1<&Handle, Int>) nothrow -> Int { return each(xs, move f); }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var r = &a;
	if a.tag == 9 {
		val xs = [Handle(tag = 42)];
		val _ = first(xs, |x: &Handle| captures(&mut r) nothrow => { r = x; return 0; });
	}
	return r.tag;
}
""", _STORE_LOCAL.format(name="xs", target="r"), "(xs, |x"),
	"callback_kept_in_a_local_stores_through_a_captured_reference": ("""
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	val p = &mut v;
	var cb = core.callback1(|x: &Handle| captures(move p) nothrow => { p.h = x; return 0; });
	if a.tag == 9 {
		val h = Handle(tag = 42);
		val _ = cb.call(&h);
	}
	return 0;
}
""", _STORE_LOCAL.format(name="h", target="v"), "(&h);"),
	"callback_stores_a_local_of_the_function_that_calls_it": ("""
fn with_local(f: core.Callback1<&Handle, Int>) nothrow -> Int { val h = Handle(tag = 42); return f.call(&h); }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var r = &a;
	val _ = with_local(|x: &Handle| captures(&mut r) nothrow => { r = x; return 0; });
	return r.tag;
}
""", _STORE_CALLEE_LOCAL.format(target="r"), "(|x"),
}


@pytest.mark.parametrize("name", sorted(_RETURN_REJECTED))
def test_returned_value_holding_a_reference_to_a_local_is_rejected(tmp_path: Path, name: str) -> None:
	body, message, marker = _RETURN_REJECTED[name]
	_assert_rejected(tmp_path, body, message, marker)


@pytest.mark.parametrize("name", sorted(_STORE_REJECTED))
def test_reference_stored_past_its_referent_is_rejected(tmp_path: Path, name: str) -> None:
	body, message, marker = _STORE_REJECTED[name]
	_assert_rejected(tmp_path, body, message, marker)


# Rejected before this analysis existed; they must stay rejected with the same message.
_CONTROLS: dict[str, tuple[str, str, str]] = {
	"ref": ("""
fn make() nothrow -> &Handle {
	val h = Handle(tag = 42);
	return &h;
}
pub fn main() nothrow -> Int { val r = make(); return r.tag; }
""", _RETURN_REF, "return &h;"),
	"struct_ref_field": ("""
fn make() nothrow -> View {
	val h = Handle(tag = 42);
	return View(h = &h);
}
pub fn main() nothrow -> Int { val r = make(); return r.h.tag; }
""", _RETURN_AGGREGATE, "return View(h = &h)"),
	"optional_of_struct": ("""
fn make() nothrow -> Optional<View> {
	val h = Handle(tag = 42);
	return Optional::Some(View(h = &h));
}
pub fn main() nothrow -> Int { val r = make(); match r { Some(v) => { return v.h.tag; }, None => { return 1; } } }
""", _RETURN_AGGREGATE, "return Optional::Some(View(h = &h))"),
	"generic_struct_of_ref": ("""
fn make() nothrow -> Box<&Handle> {
	val h = Handle(tag = 42);
	return Box<type &Handle>(v = &h);
}
pub fn main() nothrow -> Int { val r = make(); return r.v.tag; }
""", _RETURN_AGGREGATE, "return Box<type &Handle>"),
	"local_array_range": ("""
fn make() nothrow -> containers.ArrayRange<Handle> {
	val xs = [Handle(tag = 42)];
	return xs.range();
}
pub fn main() nothrow -> Int { val r = make(); return 42; }
""", _RETURN_AGGREGATE, "return xs.range()"),
	"ref_return_in_if": ("""
fn make(p: &Handle, y: Bool) nothrow -> &Handle {
	val h = Handle(tag = 42);
	if y { return &h; }
	return p;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a, true); return r.tag; }
""", _RETURN_REF, "return &h;"),
	"two_reference_parameters": ("""
fn longer(a: &Handle, b: &Handle, y: Bool) nothrow -> &Handle {
	if y { return a; }
	return b;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val b = Handle(tag = 9); val r = longer(a, b, true); return r.tag; }
""", "reference return must derive from a single reference parameter (cannot return from different params)", "return b;"),
}


@pytest.mark.parametrize("name", sorted(_CONTROLS))
def test_escapes_rejected_before_stay_rejected(tmp_path: Path, name: str) -> None:
	body, message, marker = _CONTROLS[name]
	_assert_rejected(tmp_path, body, message, marker)


def test_store_made_by_a_callee_in_another_module_is_rejected(tmp_path: Path) -> None:
	helper = """\
module helper;
export { Handle, View, stash };
pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }
pub fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
"""
	source = """\
module main;
import helper as helper;
pub fn main() nothrow -> Int {
	val a = helper.Handle(tag = 9);
	var v = helper.View(h = &a);
	if a.tag == 9 {
		val h = helper.Handle(tag = 42);
		helper.stash(v, h);
	}
	return v.h.tag;
}
"""
	errors = _error_diags(tmp_path, source, ("helper.drift", helper))
	message = _STORE_LOCAL.format(name="h", target="v")
	hits = [d for d in errors if message in d.get("message", "")]
	assert hits, [d.get("message") for d in errors]
	# A call through a module alias has no position of its own: the diagnostic names its first argument.
	assert (hits[0].get("line"), hits[0].get("column")) == _position_of(source, "v, h);")


# Valid programs: every one runs and returns 42.
_ACCEPTED: dict[str, str] = {
	"optional_from_parameter": """
fn first(xs: &Array<Handle>) nothrow -> Optional<&Handle> { return xs.get(0); }
pub fn main() nothrow -> Int { val xs = [Handle(tag = 42)]; val r = first(xs); return opt(r); }
""",
	"optional_projection_of_parameter": """
fn wrap(v: &Nest) nothrow -> Optional<&Handle> { if v.v.h.tag == 0 { return Optional::None(); } return Optional::Some(v.v.h); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val n = Nest(v = View(h = &h)); val r = wrap(n); return opt(r); }
""",
	"by_value_parameter_returned": """
fn same(o: Optional<&Handle>) nothrow -> Optional<&Handle> { return o; }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); val r = same(o); return opt(r); }
""",
	"local_use": """
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); val m: MaybeRef<Optional<&Handle>> = MaybeRef::Yes(o); match m { Yes(p) => { return opt(p); }, No => { return 1; } } }
""",
	"callback_local_variant": """
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val m: MaybeRef<&Handle> = MaybeRef::Yes(&h); val cb = core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } }); return cb.call(); }
""",
	"optional_from_either_of_two_parameters": """
fn longer(a: &Handle, b: &Handle, y: Bool) nothrow -> Optional<&Handle> { if y { return Optional::Some(a); } return Optional::Some(b); }
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val b = Handle(tag = 9); val r = longer(a, b, true); return opt(r); }
""",
	"struct_from_either_of_two_parameters": """
fn longer(a: &Handle, b: &Handle, y: Bool) nothrow -> View { if y { return View(h = a); } return View(h = b); }
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val b = Handle(tag = 9); val r = longer(a, b, true); return r.h.tag; }
""",
	"owned_optional": """
fn make() nothrow -> Optional<Handle> { val h = Handle(tag = 42); return Optional::Some(move h); }
pub fn main() nothrow -> Int { match make() { Some(h) => { return h.tag; }, None => { return 1; } } }
""",
	"lookup_with_local_key": """
fn find(m: &containers.HashMap<Int, Handle>) nothrow -> Optional<&Handle> { val k = 1; return m.get(k); }
pub fn main() nothrow -> Int { var m = containers.hash_map<type Int, Handle>(); m.insert(1, Handle(tag = 42)); val r = find(m); return opt(r); }
""",
	"view_parameter_returned": """
fn same(v: View) nothrow -> View { return v; }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val r = same(View(h = &h)); return r.h.tag; }
""",
	"arm_binder_of_parameter": """
fn pick(o: &MaybeRef<Handle>) nothrow -> Optional<&Handle> { match o { Yes(p) => { return Optional::Some(p); }, No => { return Optional<&Handle>::None(); } } }
pub fn main() nothrow -> Int { val o: MaybeRef<Handle> = MaybeRef::Yes(Handle(tag = 42)); val r = pick(o); return opt(r); }
""",
	"local_array_of_refs": """
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val xs: Array<&Handle> = [&h]; val p = xs[0]; return p.tag; }
""",
	"interface_local": """
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val v = View(h = &h); val s: Speaker = move v; return s.speak(); }
""",
	"owned_interface_returned": """
pub struct Own { pub h: Handle }
implement Speaker for Own { pub fn speak(self: &Own) nothrow -> Int { return self.h.tag; } }
fn make() nothrow -> Speaker { val o = Own(h = Handle(tag = 42)); return move o; }
pub fn main() nothrow -> Int { val s = make(); return s.speak(); }
""",
	"optional_through_generic": """
fn id<T>(x: T) nothrow -> T { return move x; }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); val r = id<type Optional<&Handle>>(o); return opt(r); }
""",
	# A reference may be stored where its referent lives at least as long.
	"store_in_same_scope": """
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	val h = Handle(tag = 42);
	var r = &a;
	if a.tag == 9 { r = &h; }
	return r.tag;
}
""",
	"store_through_parameter_of_parameter": """
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	val h = Handle(tag = 42);
	var v = View(h = &a);
	stash(v, h);
	return v.h.tag;
}
""",
	"array_push_of_outer_referent": """
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	var xs: Array<&Handle> = [];
	if h.tag == 42 { val p = &h; xs.push(p); }
	val q = xs[0];
	return q.tag;
}
""",
	"hash_set_iter": """
pub fn main() nothrow -> Int {
	var s = containers.hash_set<type Int>();
	s.insert(42);
	var it = s.iter();
	match it.next() { Some(p) => { return *p; }, None => { return 1; } }
}
""",
	"loop_keeps_reference_to_outer_array": """
pub fn main() nothrow -> Int {
	val xs = [Handle(tag = 7), Handle(tag = 42), Handle(tag = 9)];
	var best = &xs[0];
	for x in xs { if x.tag > best.tag { best = x; } }
	return best.tag;
}
""",
	"local_array_of_references_pop": """
fn take(h: &Handle) nothrow -> &Handle { var xs: Array<&Handle> = []; xs.push(h); match xs.pop() { Some(p) => { return p; }, None => { return h; } } }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return take(h).tag; }
""",
	"local_array_methods_in_one_scope": """
pub fn main() nothrow -> Int {
	val a = Handle(tag = 2);
	val h = Handle(tag = 40);
	var xs: Array<&Handle> = [];
	val p = &a;
	val q = &h;
	xs.push(p);
	xs.insert(0, p);
	xs.set(0, q);
	var ys: Array<&Handle> = [];
	ys.extend(xs);
	val zs = ys.dup();
	val first = zs[0];
	val last = zs[1];
	val hs = [Handle(tag = 0)];
	var t = 100;
	match hs.get(0) { Some(e) => { t = e.tag; }, None => { } }
	return t + first.tag + last.tag;
}
""",
	"local_array_copy_outlives_the_array": """
fn both(a: &Handle) nothrow -> Array<&Handle> { var xs: Array<&Handle> = []; xs.push(a); return xs.dup(); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val r = both(h); val p = r[0]; return p.tag; }
""",
	"function_value_that_keeps_nothing_gets_a_local_of_its_caller": """
fn look(v: &mut View, h: &Handle) nothrow -> Void { if h.tag == 42 { v.h = v.h; } }
fn run(f: Fn(&mut View, &Handle) nothrow -> Void, v: &mut View) nothrow -> Void { val h = Handle(tag = 42); f(v, &h); }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 42);
	var v = View(h = &a);
	run(look, v);
	return v.h.tag;
}
""",
	"function_value_stores_in_one_scope": """
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	val h = Handle(tag = 42);
	var v = View(h = &a);
	val f: Fn(&mut View, &Handle) nothrow -> Void = stash;
	f(v, &h);
	return v.h.tag;
}
""",
	"interface_method_with_shared_receiver_reads_a_shorter_lived_argument": """
interface Reader { fn read(self: &Self, h: &Handle) nothrow -> Int; }
implement Reader for View { pub fn read(self: &View, h: &Handle) nothrow -> Int { return self.h.tag + h.tag; } }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 2);
	val v = View(h = &a);
	val s: Reader = move v;
	var t = 0;
	if a.tag == 2 {
		val h = Handle(tag = 40);
		t = s.read(h);
	}
	return t;
}
""",
	"interface_method_with_mutable_receiver_that_keeps_nothing": """
interface Adder { fn add(self: &mut Self, h: &Handle) nothrow -> Int; }
implement Adder for View { pub fn add(self: &mut View, h: &Handle) nothrow -> Int { return self.h.tag + h.tag; } }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 2);
	val v = View(h = &a);
	var s: Adder = move v;
	var t = 0;
	if a.tag == 2 {
		val h = Handle(tag = 40);
		t = s.add(h);
	}
	return t;
}
""",
	"lambda_called_where_written_stores_in_one_scope": """
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	val h = Handle(tag = 42);
	var r = &a;
	val _ = (|x: &Handle| captures(&mut r) nothrow => { r = x; return 0; })(h);
	return r.tag;
}
""",
	"callback_stores_what_outlives_its_capture": """
fn each(xs: &Array<Handle>, f: core.Callback1<&Handle, Int>) nothrow -> Int { return f.call(&xs[0]); }
pub fn main() nothrow -> Int {
	val xs = [Handle(tag = 42)];
	var t = 0;
	if xs.len == 1 {
		val a = Handle(tag = 9);
		var r = &a;
		val _ = each(xs, |x: &Handle| captures(&mut r) nothrow => { r = x; return 0; });
		t = r.tag;
	}
	return t;
}
""",
	"callback_reads_a_shorter_lived_argument": """
fn each(xs: &Array<Handle>, f: core.Callback1<&Handle, Int>) nothrow -> Int { return f.call(&xs[0]); }
pub fn main() nothrow -> Int {
	val a = Handle(tag = 2);
	var r = &a;
	var t = 0;
	if a.tag == 2 {
		val xs = [Handle(tag = 40)];
		t = each(xs, |x: &Handle| captures(&mut r) nothrow => { return r.tag + x.tag; });
	}
	return t;
}
""",
	"generic_callback_gets_a_local_and_returns_a_plain_value": """
fn with_local<R>(var body: core.Callback1<&Handle, R>) nothrow -> R { val h = Handle(tag = 42); return body.call(&h); }
pub fn main() nothrow -> Int { return with_local<type Int>(core.callback1(|p: &Handle| nothrow => { p.tag })); }
""",
	"generic_function_value_result_used_in_scope": """
fn apply<T, R>(f: Fn(T) nothrow -> R, x: T) nothrow -> R { return f(x); }
fn wrap(p: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(p); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val o = apply<type &Handle, Optional<&Handle>>(wrap, &h); return opt(o); }
""",
}


_CALLEE_LOCAL_THROUGH_CALLBACK = """
fn with_local<R>(var body: core.Callback1<&Handle, R>) nothrow -> R {
	val h = Handle(tag = 42);
	return body.call(&h);
}
pub fn main() nothrow -> Int {
	val o = with_local<type Optional<&Handle>>(core.callback1(|p: &Handle| nothrow => { Optional::Some(p) }));
	return opt(o);
}
"""


def test_generic_callee_local_handed_back_by_a_callback_is_rejected_at_the_call(tmp_path: Path) -> None:
	"""Whether `R` holds a reference is known only where `with_local` is called, so the call is what is reported."""
	_assert_rejected(tmp_path, _CALLEE_LOCAL_THROUGH_CALLBACK, _CALL_RETURNS_LOCAL, "<type Optional<&Handle>>(core")


def test_generic_callee_local_handed_back_by_a_callback_is_rejected_by_a_compile(tmp_path: Path) -> None:
	"""A compile rejects the program a check rejects, with the same message."""
	source = _PRELUDE + _CALLEE_LOCAL_THROUGH_CALLBACK
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(_stdlib()), str(src), "--entry", "main::main", "-o", str(tmp_path / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120),
	)
	assert cp.returncode != 0, "program was accepted"
	assert _CALL_RETURNS_LOCAL in cp.stdout + cp.stderr, f"{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert not (tmp_path / "bin").exists()


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_valid_program_compiles_and_runs(tmp_path: Path, name: str) -> None:
	assert _compile_and_run(tmp_path, _PRELUDE + _ACCEPTED[name]) == 42


_PACKAGE_STORE = """
pub fn main() nothrow -> Int {
	var d = containers.deque<type &Handle>();
	if true { val h = Handle(tag = 42); val p = &h; d.push_back(p); }
	return d.len();
}
"""

_PACKAGE_RETURN = """
fn make() nothrow -> Optional<&Handle> { var m = containers.hash_map<type Int, Handle>(); m.insert(1, Handle(tag = 42)); return m.get(1); }
pub fn main() nothrow -> Int { return opt(make()); }
"""

_PACKAGE_VALID = """
pub fn main() nothrow -> Int {
	val a = Handle(tag = 40);
	var d = containers.deque<type &Handle>();
	d.push_back(&a);
	var m = containers.hash_map<type Int, Handle>();
	m.insert(1, Handle(tag = 2));
	var n = 0;
	match d.pop_front() { Some(p) => { n = p.tag; }, None => { n = 1; } }
	return n + opt(m.get(1));
}
"""


def test_stdlib_loaded_as_a_package_gives_the_same_answers(tmp_path: Path) -> None:
	"""A deployed toolchain loads the stdlib as a signed package. The bodies of its generic functions are not
	type-checked again there, so the package carries what a call of each function does to references: without it a
	valid program that uses a container is rejected, or an escape through a container is missed."""
	from lang.tests.driver.pkg_test_helpers import STD_VERSION, _build_signed_stdlib
	pkg_root, trust_path, core_trust_path, empty_stdlib = _build_signed_stdlib(tmp_path)
	pkg_args = ["--stdlib-root", str(empty_stdlib), "--package-root", str(pkg_root), "--dep", f"std@{STD_VERSION}", "--trust-store", str(trust_path), "--dev-core-trust-store", str(core_trust_path), "--target-word-bits", "64"]

	def compile_with_package(name: str, body: str) -> tuple[subprocess.CompletedProcess, Path]:
		src = tmp_path / f"{name}.drift"
		src.write_text(_PRELUDE + body, encoding="utf-8")
		out_bin = tmp_path / f"{name}_bin"
		cp = subprocess.run(
			[sys.executable, "-m", "lang.driftc.driftc", "--dev", *pkg_args, str(src), "--entry", "main::main", "-o", str(out_bin)],
			cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
		)
		return cp, out_bin

	for name, body, message, marker in (
		("store", _PACKAGE_STORE, _STORE_LOCAL.format(name="h", target="d"), "(p); }"),
		("ret", _PACKAGE_RETURN, _RETURN_HOLDS.format(name="m"), "return m.get(1)"),
	):
		cp, out_bin = compile_with_package(name, body)
		line, column = _position_of(_PRELUDE + body, marker)
		assert cp.returncode != 0, f"{name}: program was accepted"
		assert f"{name}.drift:{line}:{column}: error: {message}" in cp.stderr, f"{name}:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
		assert not out_bin.exists()

	cp, out_bin = compile_with_package("valid", _PACKAGE_VALID)
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


# ── No iteration of the analysis may stop early and accept ───────────────────

_CALL_KEEPS_LOCAL = "the callable passed to this call hands back or stores a reference to its argument, and the called function keeps that reference longer than the local it points at (MVP escape rule)"
_CHAIN = 48


def _chain_of_calls(first: str, last: str) -> str:
	"""`f1` .. `f48`: each calls the next one (`first`, with `{i}` and `{next}`), the last one is `last`."""
	lines = [first.format(i=i, next=i + 1) for i in range(1, _CHAIN)]
	lines.append(last.format(i=_CHAIN))
	return "\n" + "\n".join(lines) + "\n"


# (body, message, text the span starts at). One round of the summary iteration moves a fact one call up, so these need
# as many rounds as the chain is long; four callables feeding each other need four rounds at the call that names them.
_LONG_ITERATIONS: dict[str, tuple[str, str, str]] = {
	"store_through_a_chain_of_48_calls": (_chain_of_calls(
		"fn f{i}(v: &mut View, h: &Handle) nothrow -> Void {{ f{next}(v, h); }}",
		"fn f{i}(v: &mut View, h: &Handle) nothrow -> Void {{ v.h = h; }}",
	) + """
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var top = View(h = &a);
	if a.tag == 9 { val inner = Handle(tag = 42); f1(top, inner); }
	return top.h.tag;
}
""", _STORE_LOCAL.format(name="inner", target="top"), "(top, inner);"),
	"return_through_a_chain_of_48_calls": (_chain_of_calls(
		"fn f{i}(h: &Handle) nothrow -> Optional<&Handle> {{ return f{next}(h); }}",
		"fn f{i}(h: &Handle) nothrow -> Optional<&Handle> {{ return Optional::Some(h); }}",
	) + """
fn make() nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return f1(h); }
pub fn main() nothrow -> Int { return opt(make()); }
""", _RETURN_HOLDS.format(name="h"), "return f1(h);"),
	"four_callables_feeding_each_other": ("""
fn w(h: Optional<&Handle>) nothrow -> Optional<&Handle> { return h; }
fn chain(f1: Fn(Optional<&Handle>) nothrow -> Optional<&Handle>, f2: Fn(Optional<&Handle>) nothrow -> Optional<&Handle>, f3: Fn(Optional<&Handle>) nothrow -> Optional<&Handle>, f4: Fn(Optional<&Handle>) nothrow -> Optional<&Handle>, x: Optional<&Handle>) nothrow -> Optional<&Handle> {
	return f1(f2(f3(f4(x))));
}
fn make() nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return chain(w, w, w, w, Optional::Some(&h)); }
pub fn main() nothrow -> Int { return opt(make()); }
""", _RETURN_HOLDS.format(name="h"), "return chain(w, w, w, w"),
}


@pytest.mark.parametrize("name", sorted(_LONG_ITERATIONS))
def test_long_call_chains_and_chained_callables_are_followed_to_the_end(tmp_path: Path, name: str) -> None:
	body, message, marker = _LONG_ITERATIONS[name]
	_assert_rejected(tmp_path, body, message, marker)


# ── A function that keeps what a callable parameter gives it ─────────────────

# The function calls the callable with a local of its own and keeps the result, or what the callable stored, longer
# than that local. Only the caller knows the callable: the call that hands over one that gives its argument back is
# reported. (body, text the span starts at)
_KEPT_BY_THE_CALLEE: dict[str, tuple[str, str]] = {
	"result_kept_in_an_outer_local": ("""
fn mk(h: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(h); }
fn keepit(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int {
	var keep: Optional<&Handle> = Optional<&Handle>::None();
	if true { val h = Handle(tag = 42); keep = f(&h); }
	return opt(keep);
}
pub fn main() nothrow -> Int { return keepit(mk); }
""", "(mk);"),
	"result_kept_in_an_outer_local_heap_referent": ("""
fn mk(a: &Array<Int>) nothrow -> Optional<&Array<Int>> { return Optional::Some(a); }
fn keepit(f: Fn(&Array<Int>) nothrow -> Optional<&Array<Int>>) nothrow -> Int {
	val a = [9];
	var keep: Optional<&Array<Int>> = Optional::Some(&a);
	if a.len == 1 { val b = [42, 1, 2]; keep = f(&b); }
	match keep { Some(p) => { return p[0]; }, None => { return 1; } }
}
pub fn main() nothrow -> Int { return keepit(mk); }
""", "(mk);"),
	"generic_callback_result_kept": ("""
fn keepit<R>(f: core.Callback1<&Handle, R>, g: core.Callback1<R, Int>) nothrow -> Int {
	val a = Handle(tag = 1);
	var keep = f.call(&a);
	if true { val h = Handle(tag = 42); keep = f.call(&h); }
	return g.call(move keep);
}
pub fn main() nothrow -> Int { return keepit<type Optional<&Handle>>(core.callback1(|p: &Handle| nothrow => { Optional::Some(p) }), core.callback1(|o: Optional<&Handle>| nothrow => { opt(o) })); }
""", "<type Optional<&Handle>>(core"),
	"callable_known_two_calls_up": ("""
fn mk(h: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(h); }
fn keepit(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int {
	var keep: Optional<&Handle> = Optional<&Handle>::None();
	if true { val h = Handle(tag = 42); keep = f(&h); }
	return opt(keep);
}
fn mid(g: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { return keepit(g); }
pub fn main() nothrow -> Int { return mid(mk); }
""", "(mk);"),
	"callable_stores_one_argument_through_another": ("""
fn setter(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
fn run(f: Fn(&mut View, &Handle) nothrow -> Void) nothrow -> Int {
	val a = Handle(tag = 9);
	var v = View(h = &a);
	if a.tag == 9 { val b = Handle(tag = 42); f(&mut v, &b); }
	return v.h.tag;
}
pub fn main() nothrow -> Int { return run(setter); }
""", "(setter);"),
}


@pytest.mark.parametrize("name", sorted(_KEPT_BY_THE_CALLEE))
def test_callee_keeping_what_a_callable_parameter_hands_back_is_rejected_at_the_call(tmp_path: Path, name: str) -> None:
	body, marker = _KEPT_BY_THE_CALLEE[name]
	_assert_rejected(tmp_path, body, _CALL_KEEPS_LOCAL, marker)


# What the callable may have done to a local of the function that called it leaves with that function's result.
_THROUGH_A_CALLEE_LOCAL: dict[str, tuple[str, str, str]] = {
	"callable_returns_what_a_local_of_the_callee_holds": ("""
fn get_h(v: &View) nothrow -> &Handle { return v.h; }
fn outer(f: Fn(&View) nothrow -> &Handle, h: &Handle) nothrow -> &Handle { val v = View(h = h); return f(&v); }
fn make() nothrow -> Optional<&Handle> { val l = Handle(tag = 42); return Optional::Some(outer(get_h, l)); }
pub fn main() nothrow -> Int { return opt(make()); }
""", _RETURN_HOLDS.format(name="l"), "return Optional::Some(outer("),
	"callable_stores_a_parameter_into_a_local_that_is_returned": ("""
fn setter(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
fn pick(f: Fn(&mut View, &Handle) nothrow -> Void, h: &Handle, d: &Handle) nothrow -> Optional<&Handle> { var v = View(h = d); f(&mut v, h); return Optional::Some(v.h); }
fn make(d: &Handle) nothrow -> Optional<&Handle> { val l = Handle(tag = 42); return pick(setter, l, d); }
pub fn main() nothrow -> Int { val d = Handle(tag = 1); return opt(make(d)); }
""", _RETURN_HOLDS.format(name="l"), "return pick("),
}


@pytest.mark.parametrize("name", sorted(_THROUGH_A_CALLEE_LOCAL))
def test_reference_that_passed_through_a_local_of_the_callee_is_followed(tmp_path: Path, name: str) -> None:
	body, message, marker = _THROUGH_A_CALLEE_LOCAL[name]
	_assert_rejected(tmp_path, body, message, marker)


# Valid companions: every one compiles, runs and returns 42.
_CALLABLE_PARAMETER_VALID: dict[str, str] = {
	"result_used_inside_the_scope_of_the_argument": """
fn mk(a: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(a); }
fn useit(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int {
	var total = 0;
	if total == 0 { val b = Handle(tag = 42); val keep = f(&b); total = opt(keep); }
	return total;
}
pub fn main() nothrow -> Int { return useit(mk); }
""",
	"result_kept_when_the_callable_gives_nothing_back": """
fn none(h: &Handle) nothrow -> Optional<&Handle> { return Optional<&Handle>::None(); }
fn keepit(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int {
	var keep: Optional<&Handle> = Optional<&Handle>::None();
	if true { val h = Handle(tag = 7); keep = f(&h); }
	match keep { Some(p) => { return p.tag; }, None => { return 42; } }
}
pub fn main() nothrow -> Int { return keepit(none); }
""",
	"callable_takes_a_local_by_mut_and_stores_nothing": """
fn peek(v: &mut View, h: &Handle) nothrow -> Void { val _ = v.h.tag + h.tag; }
fn run(f: Fn(&mut View, &Handle) nothrow -> Void) nothrow -> Int {
	val a = Handle(tag = 42);
	var v = View(h = &a);
	if a.tag == 42 { val b = Handle(tag = 7); f(&mut v, &b); }
	return v.h.tag;
}
pub fn main() nothrow -> Int { return run(peek); }
""",
	"callable_returns_what_a_local_of_the_callee_holds": """
fn get_h(v: &View) nothrow -> &Handle { return v.h; }
fn outer(f: Fn(&View) nothrow -> &Handle, h: &Handle) nothrow -> &Handle { val v = View(h = h); return f(&v); }
pub fn main() nothrow -> Int { val l = Handle(tag = 42); val r = outer(get_h, l); return r.tag; }
""",
}


@pytest.mark.parametrize("name", sorted(_CALLABLE_PARAMETER_VALID))
def test_valid_use_of_a_callable_parameter_compiles_and_runs(tmp_path: Path, name: str) -> None:
	assert _compile_and_run(tmp_path, _PRELUDE + _CALLABLE_PARAMETER_VALID[name]) == 42


# ── Callables that reach themselves, and the one limit of the analysis ───────

_CALL_DEPTH_LIMIT = 512
_CALL_TOO_DEEP = f"this call applies callables inside callables more than {_CALL_DEPTH_LIMIT} levels deep; the compiler cannot follow references through it (MVP escape rule)"


def _higher_order_chain(levels: int) -> str:
	"""`c1` takes `c0`, `c2` takes `c1` and `c0`, and so on: each level calls the function below it with the rest."""
	types = ["Fn(&Handle) nothrow -> Int"]
	lines = ["fn c0(h: &Handle) nothrow -> Int { return h.tag; }"]
	for i in range(1, levels + 1):
		params = ", ".join(f"f{j}: {types[j]}" for j in range(i - 1, -1, -1))
		rest = "".join(f"f{j}, " for j in range(i - 2, -1, -1))
		lines.append(f"fn c{i}({params}, h: &Handle) nothrow -> Int {{ return f{i - 1}({rest}h); }}")
		types.append("Fn(" + ", ".join(types[j] for j in range(i - 1, -1, -1)) + ", &Handle) nothrow -> Int")
	passed = ", ".join(f"c{j}" for j in range(levels - 1, -1, -1))
	lines.append(f"pub fn main() nothrow -> Int {{ val h = Handle(tag = 42); return c{levels}({passed}, h); }}")
	return "\n" + "\n".join(lines) + "\n"


def _table_of_handlers(count: int, *, returns_local: bool = False) -> str:
	"""A struct of `count` function values; handler `i` calls handler `i + 1` through the struct, the last one hands its argument back."""
	handler = "Fn(&Table, &Handle) nothrow -> Optional<&Handle>"
	lines = ["pub struct Table { " + ", ".join(f"pub f{i}: {handler}" for i in range(count)) + " }"]
	for i in range(count - 1):
		lines.append(f"fn s{i}(t: &Table, h: &Handle) nothrow -> Optional<&Handle> {{ val f = t.f{i + 1}; return f(t, h); }}")
	lines.append(f"fn s{count - 1}(t: &Table, h: &Handle) nothrow -> Optional<&Handle> {{ return Optional::Some(h); }}")
	table = "val t = Table(" + ", ".join(f"f{i} = s{i}" for i in range(count)) + ");"
	if returns_local:
		lines.append("fn make(t: &Table) nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return s0(t, h); }")
		lines.append(f"pub fn main() nothrow -> Int {{ {table} val r = make(t); return opt(r); }}")
	else:
		lines.append("fn make(t: &Table, h: &Handle) nothrow -> Optional<&Handle> { return s0(t, h); }")
		lines.append(f"pub fn main() nothrow -> Int {{ {table} val h = Handle(tag = 42); val r = make(t, h); return opt(r); }}")
	return "\n" + "\n".join(lines) + "\n"


# Valid programs in which following a call through a callable comes back to the same callable, or goes many levels down.
_CALLABLES_THAT_REACH_THEMSELVES: dict[str, str] = {
	"closure_in_a_struct_calls_itself_through_the_struct": """
pub struct Rec { pub cb: core.Callback1<&Rec, Int>, pub n: Int }
pub fn main() nothrow -> Int {
	val r = Rec(cb = core.callback1(|x: &Rec| nothrow -> Int => { if x.n > 0 { return 42; } return x.cb.call(x); }), n = 1);
	return r.cb.call(&r);
}
""",
	"named_function_in_a_struct_calls_itself_through_the_struct": """
pub struct Rec { pub cb: core.Callback1<&Rec, Int>, pub n: Int }
fn step(x: &Rec) nothrow -> Int { if x.n > 0 { return 42; } return x.cb.call(x); }
pub fn main() nothrow -> Int {
	val r = Rec(cb = core.callback1(step), n = 1);
	return r.cb.call(&r);
}
""",
	"visitor_whose_callback_walks_on_with_the_same_context": """
pub struct Ctx { pub visit: core.Callback2<&Ctx, Int, Int> }
fn walk(c: &Ctx, depth: Int) nothrow -> Int { return c.visit.call(c, depth); }
pub fn main() nothrow -> Int {
	val c = Ctx(visit = core.callback2(|x: &Ctx, d: Int| nothrow -> Int => { if d >= 3 { return 42; } return walk(x, d + 1); }));
	return walk(c, 0);
}
""",
	"recursive_closure_that_hands_its_argument_back": """
pub struct Rec { pub cb: core.Callback2<&Rec, &Handle, Optional<&Handle>>, pub n: Int }
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val r = Rec(cb = core.callback2(|x: &Rec, p: &Handle| nothrow -> Optional<&Handle> => { if x.n > 0 { return Optional::Some(p); } return x.cb.call(x, p); }), n = 1);
	val q = r.cb.call(&r, &h);
	return opt(q);
}
""",
	"eight_functions_each_taking_the_ones_below_it": _higher_order_chain(8),
	"seventy_handlers_each_calling_the_next_through_a_table": _table_of_handlers(70),
}


@pytest.mark.parametrize("name", sorted(_CALLABLES_THAT_REACH_THEMSELVES))
def test_callable_that_reaches_itself_compiles_and_runs(tmp_path: Path, name: str) -> None:
	"""The analysis applies each callable to each set of arguments once per walk; meeting the same application again ends the path."""
	assert _compile_and_run(tmp_path, _PRELUDE + _CALLABLES_THAT_REACH_THEMSELVES[name]) == 42


_RECURSIVE_CLOSURE_RETURNS_LOCAL = """
pub struct Rec { pub cb: core.Callback2<&Rec, &Handle, Optional<&Handle>>, pub n: Int }
fn make(r: &Rec) nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return r.cb.call(r, &h); }
pub fn main() nothrow -> Int {
	val r = Rec(cb = core.callback2(|x: &Rec, p: &Handle| nothrow -> Optional<&Handle> => { if x.n > 0 { return Optional::Some(p); } return x.cb.call(x, p); }), n = 1);
	val q = make(r);
	return opt(q);
}
"""


def test_escape_through_a_callable_that_reaches_itself_is_rejected(tmp_path: Path) -> None:
	"""Ending the path where the callable meets itself must not lose what the callable hands back."""
	_assert_rejected(tmp_path, _RECURSIVE_CLOSURE_RETURNS_LOCAL, _CALL_RETURNS_LOCAL, "(r);\n\treturn opt(q)")


def test_escape_through_seventy_handlers_is_rejected(tmp_path: Path) -> None:
	_assert_rejected(tmp_path, _table_of_handlers(70, returns_local=True), _CALL_RETURNS_LOCAL, "(t); return opt(r)")


def test_callables_nested_deeper_than_the_limit_are_rejected_not_accepted(tmp_path: Path) -> None:
	"""The one limit: past it the compiler says that it cannot follow the call. It neither accepts nor crashes.

	The program is valid; a program this deep is rejected whether or not a reference escapes in it."""
	_assert_rejected(tmp_path, _table_of_handlers(_CALL_DEPTH_LIMIT + 8), _CALL_TOO_DEEP, "(t, h); return opt(r)")


# ── A generic function that keeps a reference only for some type arguments ────

_CALL_GENERIC_KEEPS = "the called generic function keeps a reference to a local of its own longer than that local when a type argument holds a reference, as one does at this call (MVP escape rule)"

# `combine` builds a `Self` from a handle. For `View` the result holds the handle; for `Plain` it holds nothing.
_COMBINER = """
pub struct Plain { pub n: Int }
pub trait Combiner { fn combine(self: &Self, h: &Handle) nothrow -> Self; fn tag(self: &Self) nothrow -> Int; }
implement Combiner for View { pub fn combine(self: &View, h: &Handle) nothrow -> View { return View(h = h); } pub fn tag(self: &View) nothrow -> Int { return self.h.tag; } }
implement Combiner for Plain { pub fn combine(self: &Plain, h: &Handle) nothrow -> Plain { return Plain(n = h.tag); } pub fn tag(self: &Plain) nothrow -> Int { return self.n; } }
fn store<T>(out: &mut T, x: &T) nothrow -> Void require T is Combiner { val h = Handle(tag = 42); *out = Combiner::combine(x, h); }
fn keep<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var kept = Combiner::combine(x, a); if a.tag == 9 { val h = Handle(tag = 42); kept = Combiner::combine(x, h); } return Combiner::tag(kept); }
fn through<T>(x: &T, f: Fn(T) nothrow -> T) nothrow -> T require T is Combiner { val h = Handle(tag = 42); return f(Combiner::combine(x, h)); }
fn store_forwarded<T>(out: &mut T, x: &T) nothrow -> Void require T is Combiner { store(out, x); }
fn keep_forwarded<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { return keep<type T>(x, a); }
fn same_view(v: View) nothrow -> View { return v; }
fn same_plain(p: Plain) nothrow -> Plain { return p; }
"""

# A local of the generic function, behind a value of type-variable type. (body, message, text the span starts at)
_GENERIC_KEEPS_REJECTED: dict[str, tuple[str, str, str]] = {
	"stored_through_a_parameter": ("""
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); val w = View(h = &a); store<type View>(v, w); return v.h.tag; }
""", _STORE_CALLEE_LOCAL.format(target="v"), "<type View>(v, w)"),
	"stored_through_a_parameter_type_argument_inferred": ("""
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); val w = View(h = &a); store(v, w); return v.h.tag; }
""", _STORE_CALLEE_LOCAL.format(target="v"), "(v, w); return v.h.tag"),
	"kept_in_a_longer_lived_local_of_the_generic_function": ("""
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return keep<type View>(w, a); }
""", _CALL_GENERIC_KEEPS, "<type View>(w, a)"),
	"handed_to_a_callable_parameter_that_returns_it": ("""
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); val v = through<type View>(w, same_view); return v.h.tag; }
""", _CALL_RETURNS_LOCAL, "<type View>(w, same_view)"),
	"stored_by_a_generic_function_the_type_variable_is_passed_on_to": ("""
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); val w = View(h = &a); store_forwarded<type View>(v, w); return v.h.tag; }
""", _STORE_CALLEE_LOCAL.format(target="v"), "<type View>(v, w)"),
	"kept_by_a_generic_function_the_type_variable_is_passed_on_to": ("""
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return keep_forwarded<type View>(w, a); }
""", _CALL_GENERIC_KEEPS, "<type View>(w, a)"),
	"stored_by_a_generic_function_called_with_a_type_that_holds_a_reference": ("""
fn fixed<T>(out: &mut View, x: &View, y: &T) nothrow -> Int require T is Combiner { store(out, x); return Combiner::tag(y); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); val w = View(h = &a); val p = Plain(n = 1); return fixed<type Plain>(v, w, p); }
""", "cannot store a reference to a local of the called function through parameter 'out': a local of the called function does not outlive the call", "(out, x); return Combiner::tag(y)"),
}


@pytest.mark.parametrize("name", sorted(_GENERIC_KEEPS_REJECTED))
def test_generic_function_keeping_its_local_behind_a_type_variable_is_rejected_by_a_check(tmp_path: Path, name: str) -> None:
	"""Whether a `T` holds a reference is known where the type argument is: that call is rejected, from what the
	summary of the generic function says, so a check without a build gives the answer a build gives."""
	body, message, marker = _GENERIC_KEEPS_REJECTED[name]
	_assert_rejected(tmp_path, _COMBINER + body, message, marker)


@pytest.mark.parametrize("name", sorted(_GENERIC_KEEPS_REJECTED))
def test_generic_function_keeping_its_local_behind_a_type_variable_is_rejected_by_a_compile(tmp_path: Path, name: str) -> None:
	"""The same message at the same position as the check."""
	body, message, marker = _GENERIC_KEEPS_REJECTED[name]
	source = _PRELUDE + _COMBINER + body
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(_stdlib()), str(src), "--entry", "main::main", "-o", str(tmp_path / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120),
	)
	line, column = _position_of(source, marker)
	assert cp.returncode != 0, "program was accepted"
	assert f"main.drift:{line}:{column}: error: {message}" in cp.stderr, f"{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert not (tmp_path / "bin").exists()


# The same generic functions with a type argument that holds no reference: nothing is kept, the programs are valid.
_GENERIC_KEEPS_NOTHING: dict[str, str] = {
	"type_argument_without_a_reference": """
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = Plain(n = 1);
	val w = Plain(n = 2);
	store<type Plain>(v, w);
	val k = keep<type Plain>(w, a);
	val s = through<type Plain>(w, same_plain);
	return v.n + k + s.n - 84;
}
""",
	"type_variable_passed_on_and_type_argument_without_a_reference": """
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	var v = Plain(n = 1);
	val w = Plain(n = 2);
	store_forwarded(v, w);
	return v.n + keep_forwarded<type Plain>(w, a) - 42;
}
""",
	"reference_holding_type_argument_and_only_what_the_caller_passed_is_kept": """
fn store_from<T>(out: &mut T, x: &T, a: &Handle) nothrow -> Void require T is Combiner { *out = Combiner::combine(x, a); }
fn tag_of<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { val k = Combiner::combine(x, a); return Combiner::tag(k); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val b = Handle(tag = 21); var v = View(h = &a); val w = View(h = &a); store_from<type View>(v, w, b); return v.h.tag + tag_of<type View>(w, b); }
""",
}


@pytest.mark.parametrize("name", sorted(_GENERIC_KEEPS_NOTHING))
def test_generic_function_that_keeps_nothing_for_its_type_argument_compiles_and_runs(tmp_path: Path, name: str) -> None:
	assert _compile_and_run(tmp_path, _PRELUDE + _COMBINER + _GENERIC_KEEPS_NOTHING[name]) == 42


_GENERIC_LIBRARY = """\
module acme.lib;

export { Handle, View, Plain, Combiner, store, keep, through };

pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }
pub struct Plain { pub n: Int }
pub trait Combiner { fn combine(self: &Self, h: &Handle) nothrow -> Self; fn tag(self: &Self) nothrow -> Int; }
implement Combiner for View { pub fn combine(self: &View, h: &Handle) nothrow -> View { return View(h = h); } pub fn tag(self: &View) nothrow -> Int { return self.h.tag; } }
implement Combiner for Plain { pub fn combine(self: &Plain, h: &Handle) nothrow -> Plain { return Plain(n = h.tag); } pub fn tag(self: &Plain) nothrow -> Int { return self.n; } }
pub fn store<T>(out: &mut T, x: &T) nothrow -> Void require T is Combiner { val h = Handle(tag = 42); *out = Combiner::combine(x, h); }
pub fn keep<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var kept = Combiner::combine(x, a); if a.tag == 9 { val h = Handle(tag = 42); kept = Combiner::combine(x, h); } return Combiner::tag(kept); }
pub fn through<T>(x: &T, f: Fn(T) nothrow -> T) nothrow -> T require T is Combiner { val h = Handle(tag = 42); return f(Combiner::combine(x, h)); }
"""

_GENERIC_LIBRARY_CONSUMERS: dict[str, tuple[str, str, str]] = {
	"store": ("""module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { val a = lib.Handle(tag = 9); var v = lib.View(h = &a); val w = lib.View(h = &a); lib.store<type lib.View>(v, w); return v.h.tag; }
""", _STORE_CALLEE_LOCAL.format(target="v"), "v, w); return v.h.tag"),
	"keep": ("""module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { val a = lib.Handle(tag = 9); val w = lib.View(h = &a); return lib.keep<type lib.View>(w, a); }
""", _CALL_GENERIC_KEEPS, "w, a); }"),
	"through": ("""module main;
import acme.lib as lib;
fn same(v: lib.View) nothrow -> lib.View { return v; }
pub fn main() nothrow -> Int { val a = lib.Handle(tag = 9); val w = lib.View(h = &a); val v = lib.through<type lib.View>(w, same); return v.h.tag; }
""", _CALL_RETURNS_LOCAL, "w, same); return v.h.tag"),
}

_GENERIC_LIBRARY_VALID_CONSUMER = """module main;
import acme.lib as lib;
fn same(p: lib.Plain) nothrow -> lib.Plain { return p; }
pub fn main() nothrow -> Int {
	val a = lib.Handle(tag = 9);
	var v = lib.Plain(n = 1);
	val w = lib.Plain(n = 2);
	lib.store<type lib.Plain>(v, w);
	val k = lib.keep<type lib.Plain>(w, a);
	val s = lib.through<type lib.Plain>(w, same);
	return v.n + k + s.n - 84;
}
"""


def test_generic_function_in_a_package_tells_its_caller_what_it_keeps(tmp_path: Path) -> None:
	"""The body of a generic function in a package is not checked where the package is used; no call in the package
	gives it a type argument that holds a reference, so building the package rejects nothing. The summary the package
	carries is what rejects the call in the program that uses it."""
	lib_src = tmp_path / "src" / "acme" / "lib" / "lib.drift"
	lib_src.parent.mkdir(parents=True)
	lib_src.write_text(_GENERIC_LIBRARY, encoding="utf-8")
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	built = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), "-M", str(tmp_path / "src"), str(lib_src), "--package-id", "acme.lib", "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(pkgs / "lib.dmp")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"

	def compile_consumer(name: str, source: str) -> tuple[subprocess.CompletedProcess, Path]:
		src = tmp_path / f"{name}.drift"
		src.write_text(source, encoding="utf-8")
		out_bin = tmp_path / f"{name}_bin"
		cp = subprocess.run(
			[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(_stdlib()), str(src), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", "acme.lib@0.0.0", "--entry", "main::main", "-o", str(out_bin)],
			cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
		)
		return cp, out_bin

	for name, (source, message, marker) in sorted(_GENERIC_LIBRARY_CONSUMERS.items()):
		cp, out_bin = compile_consumer(name, source)
		line, column = _position_of(source, marker)
		assert cp.returncode != 0, f"{name}: program was accepted"
		assert f"{name}.drift:{line}:{column}: error: {message}" in cp.stderr, f"{name}:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
		assert not out_bin.exists()

	cp, out_bin = compile_consumer("valid", _GENERIC_LIBRARY_VALID_CONSUMER)
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


# ── A type variable passed on, and the store received by the function that passes it on ─────────────

# `store<T>` writes a value that holds a local of its own through `out`. `mid` hands it a local of `mid`: the dead
# reference lands in storage of the forwarding function, and only a call of `mid` knows what `T` is.
_FORWARDED_STORE_RECEIVED: dict[str, tuple[str, str, str]] = {
	"in_a_local_of_the_forwarding_function": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var v = Combiner::combine(x, a); store<type T>(v, x); return Combiner::tag(v); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", _CALL_GENERIC_KEEPS, "<type View>(w, a)"),
	"in_a_local_of_the_forwarding_function_type_arguments_inferred": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var v = Combiner::combine(x, a); store(v, x); return Combiner::tag(v); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid(w, a); }
""", _CALL_GENERIC_KEEPS, "(w, a); }"),
	"in_a_field_of_a_local_of_the_forwarding_function": ("""
pub struct Pair<T> { pub a: T, pub n: Int }
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var p = Pair<type T>(a = Combiner::combine(x, a), n = 1); store<type T>(p.a, x); return Combiner::tag(p.a); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", _CALL_GENERIC_KEEPS, "<type View>(w, a)"),
	"two_generic_functions_above_the_storing_one": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var v = Combiner::combine(x, a); store<type T>(v, x); return Combiner::tag(v); }
fn top<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { return mid<type T>(x, a); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return top<type View>(w, a); }
""", _CALL_GENERIC_KEEPS, "<type View>(w, a)"),
	"by_a_lambda_into_a_variable_it_captured": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner {
	var v = Combiner::combine(x, a);
	val _ = (| | captures(&mut v, copy x) nothrow -> Int => { val h = Handle(tag = 42); v = Combiner::combine(x, h); return 0; })();
	return Combiner::tag(v);
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", _CALL_GENERIC_KEEPS, "<type View>(w, a)"),
}


def _assert_compile_rejected(tmp_path: Path, source: str, message: str, marker: str) -> None:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(_stdlib()), str(src), "--entry", "main::main", "-o", str(tmp_path / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120),
	)
	line, column = _position_of(source, marker)
	assert cp.returncode != 0, "program was accepted"
	assert f"main.drift:{line}:{column}: error: {message}" in cp.stderr, f"{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert not (tmp_path / "bin").exists()


@pytest.mark.parametrize("name", sorted(_FORWARDED_STORE_RECEIVED))
def test_store_received_by_the_generic_function_that_passes_its_type_variable_on_is_rejected_by_a_check(tmp_path: Path, name: str) -> None:
	"""The summary of the forwarding function has to say that it keeps the reference: the walks that make the summary
	look at what reaches a local, as the walk that reports does."""
	body, message, marker = _FORWARDED_STORE_RECEIVED[name]
	_assert_rejected(tmp_path, _COMBINER + body, message, marker)


@pytest.mark.parametrize("name", sorted(_FORWARDED_STORE_RECEIVED))
def test_store_received_by_the_generic_function_that_passes_its_type_variable_on_is_rejected_by_a_compile(tmp_path: Path, name: str) -> None:
	"""The same message at the same position as the check: at the call that names the type, not inside the callee."""
	body, message, marker = _FORWARDED_STORE_RECEIVED[name]
	_assert_compile_rejected(tmp_path, _PRELUDE + _COMBINER + body, message, marker)


_FORWARDED_STORE_VALID: dict[str, str] = {
	"received_in_a_local_and_the_type_argument_holds_no_reference": """
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var v = Combiner::combine(x, a); store<type T>(v, x); return Combiner::tag(v); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = Plain(n = 1); return mid<type Plain>(w, a); }
""",
	"stored_by_a_lambda_and_the_type_argument_holds_no_reference": """
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner {
	var v = Combiner::combine(x, a);
	val _ = (| | captures(&mut v, copy x) nothrow -> Int => { val h = Handle(tag = 42); v = Combiner::combine(x, h); return 0; })();
	return Combiner::tag(v);
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = Plain(n = 1); return mid<type Plain>(w, a); }
""",
}


@pytest.mark.parametrize("name", sorted(_FORWARDED_STORE_VALID))
def test_store_received_by_the_forwarding_generic_function_is_valid_without_a_reference_compiles_and_runs(tmp_path: Path, name: str) -> None:
	assert _compile_and_run(tmp_path, _PRELUDE + _COMBINER + _FORWARDED_STORE_VALID[name]) == 42


_FORWARDING_LIBRARY = """\
module acme.lib;

export { Handle, View, Plain, Combiner, store, mid };

pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }
pub struct Plain { pub n: Int }
pub trait Combiner { fn combine(self: &Self, h: &Handle) nothrow -> Self; fn tag(self: &Self) nothrow -> Int; }
implement Combiner for View { pub fn combine(self: &View, h: &Handle) nothrow -> View { return View(h = h); } pub fn tag(self: &View) nothrow -> Int { return self.h.tag; } }
implement Combiner for Plain { pub fn combine(self: &Plain, h: &Handle) nothrow -> Plain { return Plain(n = h.tag); } pub fn tag(self: &Plain) nothrow -> Int { return self.n; } }
pub fn store<T>(out: &mut T, x: &T) nothrow -> Void require T is Combiner { val h = Handle(tag = 42); *out = Combiner::combine(x, h); }
pub fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var v = Combiner::combine(x, a); store<type T>(v, x); return Combiner::tag(v); }
"""

_FORWARDING_CONSUMER = """module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { val a = lib.Handle(tag = 9); val w = lib.View(h = &a); return lib.mid<type lib.View>(w, a); }
"""

_FORWARDING_CONSUMER_VALID = """module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { val a = lib.Handle(tag = 9); val w = lib.Plain(n = 1); return lib.mid<type lib.Plain>(w, a); }
"""


def test_forwarding_generic_function_in_a_package_tells_its_caller_what_it_keeps(tmp_path: Path) -> None:
	"""Both generic functions are in the package, and no instance of either is checked where the package is used:
	only the summary of the forwarding function can reject the call. A check and a compile give the same answer."""
	lib_src = tmp_path / "src" / "acme" / "lib" / "lib.drift"
	lib_src.parent.mkdir(parents=True)
	lib_src.write_text(_FORWARDING_LIBRARY, encoding="utf-8")
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	built = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), "-M", str(tmp_path / "src"), str(lib_src), "--package-id", "acme.lib", "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(pkgs / "lib.dmp")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	pkg_args = ["--stdlib-root", str(_stdlib()), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", "acme.lib@0.0.0"]

	def run_driver(name: str, source: str, *, check_only: bool) -> tuple[subprocess.CompletedProcess, Path]:
		src = tmp_path / f"{name}.drift"
		src.write_text(source, encoding="utf-8")
		out_bin = tmp_path / f"{name}_bin"
		mode = ["--test-build-only", str(src), *pkg_args] if check_only else ["--dev", str(src), *pkg_args, "--entry", "main::main", "-o", str(out_bin)]
		cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *mode], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
		return cp, out_bin

	line, column = _position_of(_FORWARDING_CONSUMER, "w, a); }")
	for check_only in (True, False):
		cp, out_bin = run_driver("app", _FORWARDING_CONSUMER, check_only=check_only)
		assert cp.returncode != 0, f"check_only={check_only}: program was accepted"
		assert f"app.drift:{line}:{column}: error: {_CALL_GENERIC_KEEPS}" in cp.stderr, f"check_only={check_only}:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
		assert not out_bin.exists()

	cp, out_bin = run_driver("valid", _FORWARDING_CONSUMER_VALID, check_only=True)
	assert cp.returncode == 0, f"check failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	cp, out_bin = run_driver("valid", _FORWARDING_CONSUMER_VALID, check_only=False)
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


# ── The summaries are a required part of a package ───────────────────────────

_PLAIN_LIBRARY = """\
module acme.lib;

export { Handle, first };

pub struct Handle { pub tag: Int }
pub fn first<T>(a: T, b: T) nothrow -> T { return a; }
"""

_PLAIN_LIBRARY_CONSUMER = """module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { val a = lib.Handle(tag = 42); val b = lib.Handle(tag = 1); val r = lib.first<type &lib.Handle>(&a, &b); return r.tag; }
"""


def _rewrite_module_payload(pkg_path: Path, module_id: str, edit) -> None:
	"""Write the package again with the payload of one module changed by `edit` (the container hashes are redone)."""
	from lang.driftc.packages.dmir_pkg_v0 import canonical_json_bytes, load_dmir_pkg_v0, sha256_hex, write_dmir_pkg_v0
	pkg = load_dmir_pkg_v0(pkg_path)
	manifest = json.loads(json.dumps(pkg.manifest))
	entry = next(m for m in manifest["modules"] if m["module_id"] == module_id)
	old_sha = entry["payload_blob"].split(":", 1)[1]
	payload = json.loads(pkg.blobs_by_sha256[old_sha].decode("utf-8"))
	edit(payload)
	new_bytes = canonical_json_bytes(payload)
	new_sha = sha256_hex(new_bytes)
	blobs = dict(pkg.blobs_by_sha256)
	blob_types = {t.sha256: t.type for t in pkg.toc}
	blob_names = {t.sha256: t.name for t in pkg.toc}
	blob_types[new_sha], blob_names[new_sha] = blob_types.pop(old_sha), blob_names.pop(old_sha)
	del blobs[old_sha]
	blobs[new_sha] = new_bytes
	entry["payload_blob"] = f"sha256:{new_sha}"
	described = manifest["blobs"].pop(f"sha256:{old_sha}")
	manifest["blobs"][f"sha256:{new_sha}"] = {**described, "length": len(new_bytes)}
	write_dmir_pkg_v0(pkg_path, manifest_obj=manifest, blobs=blobs, blob_types=blob_types, blob_names=blob_names)


def _drop_summaries(payload: dict) -> None:
	assert isinstance(payload.get("origin_summaries"), list) and payload["origin_summaries"], "the compiler wrote no summaries"
	del payload["origin_summaries"]


def _add_unknown_atom(payload: dict) -> None:
	entry = next(e for e in payload["origin_summaries"] if "first" in e["fn_id"]["name"])
	entry["ret"].append(["ZZ", 0])


@pytest.mark.parametrize("name, edit, problem", [
	("no_list", _drop_summaries, "has no `origin_summaries` list"),
	("unknown_atom", _add_unknown_atom, "an atom of kind 'ZZ', which this compiler does not know"),
])
def test_package_without_readable_origin_summaries_is_refused(tmp_path: Path, name: str, edit, problem: str) -> None:
	"""The list is required in a module payload, and every atom in it must be known. A package that fails either is
	refused with a message that says to rebuild it; the calls into it are not judged by their types instead. The
	same package as the compiler wrote it is accepted, compiled and run."""
	lib_src = tmp_path / "src" / "acme" / "lib" / "lib.drift"
	lib_src.parent.mkdir(parents=True)
	lib_src.write_text(_PLAIN_LIBRARY, encoding="utf-8")
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	built = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), "-M", str(tmp_path / "src"), str(lib_src), "--package-id", "acme.lib", "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(pkgs / "lib.dmp")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	src = tmp_path / "app.drift"
	src.write_text(_PLAIN_LIBRARY_CONSUMER, encoding="utf-8")
	out_bin = tmp_path / "app_bin"
	pkg_args = ["--stdlib-root", str(_stdlib()), str(src), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", "acme.lib@0.0.0"]

	def run_driver(*mode: str) -> subprocess.CompletedProcess:
		return subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *mode, *pkg_args], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))

	cp = run_driver("--dev", "--entry", "main::main", "-o", str(out_bin))
	assert cp.returncode == 0, f"compile against the package as built failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42
	out_bin.unlink()

	_rewrite_module_payload(pkgs / "lib.dmp", "acme.lib", edit)
	message = "package 'acme.lib', module 'acme.lib' ("
	for mode in (("--test-build-only",), ("--dev", "--entry", "main::main", "-o", str(out_bin))):
		cp = run_driver(*mode)
		assert cp.returncode != 0, f"{mode[0]}: the package was read"
		assert message in cp.stderr and problem in cp.stderr and "rebuild the package with this compiler" in cp.stderr, f"{mode[0]}:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
		assert "Traceback" not in cp.stderr
		assert not out_bin.exists()

	cp = run_driver("--test-build-only", "--json")
	diags = json.loads(cp.stdout).get("diagnostics", [])
	assert cp.returncode != 0 and len(diags) == 1 and diags[0]["phase"] == "package" and problem in diags[0]["message"], cp.stdout[-1500:]


# ── A callable parameter or a type variable passed on, and the result kept by the function that passes it on ──

# `gk` calls its callable with a local of its own and hands the result back, or stores it through `out`; `gs` lets the
# callable store that local through `out`. A function that passes its own callable parameter on to one of them does
# not know the callable either, and when the callee has returned, the local is gone: whatever the forwarding function
# then does with the value, it holds a reference past its referent if the callable gave its argument back. Its
# summary has to say so, for the call that knows the callable.
_FORWARDED_CALLABLE = """
fn pick(h: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(h); }
fn none(h: &Handle) nothrow -> Optional<&Handle> { return Optional<&Handle>::None(); }
fn stash(out: &mut Optional<&Handle>, h: &Handle) nothrow -> Void { *out = Optional::Some(h); }
fn peek(out: &mut Optional<&Handle>, h: &Handle) nothrow -> Void { val _ = h.tag; }
fn clobber(n: Int) nothrow -> Int { var a = [n, n, n, n]; if n > 0 { return clobber(n - 1) + a[0]; } return 0; }
fn gk(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return f(&h); }
fn gk_out(out: &mut Optional<&Handle>, f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Void { val h = Handle(tag = 42); *out = f(&h); }
fn gs(f: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Void, out: &mut Optional<&Handle>) nothrow -> Void { val h = Handle(tag = 42); f(out, &h); }
"""

# Rejected with the callable that gives its argument back (`pick`, `stash`); the same program with the callable that
# gives nothing back (`none`, `peek`) is valid and runs 42. (body, text the span starts at)
_FORWARDED_CALLABLE_KEPT: dict[str, tuple[str, str]] = {
	"result_declared_into_a_local": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { val v = gk(f); val _ = clobber(20); return opt(v) + 41; }
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"result_used_as_a_temporary": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { return opt(gk(f)) + 41; }
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"result_assigned_to_a_local": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { var v: Optional<&Handle> = Optional<&Handle>::None(); v = gk(f); val _ = clobber(20); return opt(v) + 41; }
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"result_put_in_a_field_by_a_constructor": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { val b = OptField(o = gk(f)); val _ = clobber(20); return opt(b.o) + 41; }
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"result_assigned_to_a_field": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { var b = OptField(o = Optional<&Handle>::None()); b.o = gk(f); val _ = clobber(20); return opt(b.o) + 41; }
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"result_kept_two_functions_above": ("""
fn mid1(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Optional<&Handle> { return gk(f); }
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { val v = mid1(f); val _ = clobber(20); return opt(v) + 41; }
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"result_kept_in_a_lambda_body": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int {
	var r = 0;
	val _ = (| | captures(&mut r, copy f) nothrow -> Int => { val v = gk(f); val _ = clobber(20); r = opt(v); return 0; })();
	return r + 41;
}
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"result_stored_by_the_callee_into_a_local": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { var v: Optional<&Handle> = Optional<&Handle>::None(); gk_out(v, f); val _ = clobber(20); return opt(v) + 41; }
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"result_stored_by_the_callee_into_a_field": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { var b = OptField(o = Optional<&Handle>::None()); gk_out(b.o, f); val _ = clobber(20); return opt(b.o) + 41; }
pub fn main() nothrow -> Int { return mid(pick); }
""", "(pick);"),
	"callback_passed_on_by_reference": ("""
fn gkc(f: &core.Callback1<&Handle, Optional<&Handle>>) nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return f.call(&h); }
fn mid(f: &core.Callback1<&Handle, Optional<&Handle>>) nothrow -> Int { val v = gkc(f); val _ = clobber(20); return opt(v) + 41; }
pub fn main() nothrow -> Int { val cb = core.callback1(pick); return mid(cb); }
""", "(cb);"),
	"argument_stored_by_the_callable_into_a_local": ("""
fn mid(f: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Void) nothrow -> Int { var v: Optional<&Handle> = Optional<&Handle>::None(); gs(f, v); val _ = clobber(20); return opt(v) + 41; }
pub fn main() nothrow -> Int { return mid(stash); }
""", "(stash);"),
	"argument_stored_by_the_callable_into_a_field": ("""
fn mid(f: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Void) nothrow -> Int { var b = OptField(o = Optional<&Handle>::None()); gs(f, b.o); val _ = clobber(20); return opt(b.o) + 41; }
pub fn main() nothrow -> Int { return mid(stash); }
""", "(stash);"),
	"argument_stored_by_the_callable_into_a_local_that_is_returned": ("""
fn mid(f: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Void) nothrow -> Optional<&Handle> { var v: Optional<&Handle> = Optional<&Handle>::None(); gs(f, v); return v; }
pub fn main() nothrow -> Int { return opt(mid(stash)) + 41; }
""", "(stash)"),
}

_FORWARDED_LAMBDA_KEPT = """
fn gkc(f: &core.Callback1<&Handle, Optional<&Handle>>) nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return f.call(&h); }
fn mid(f: &core.Callback1<&Handle, Optional<&Handle>>) nothrow -> Int { val v = gkc(f); val _ = clobber(20); return opt(v) + 41; }
pub fn main() nothrow -> Int { val cb: core.Callback1<&Handle, Optional<&Handle>> = core.callback1(|p: &Handle| nothrow -> Optional<&Handle> => { return Optional::Some(p); }); return mid(cb); }
"""


def _gives_nothing_back(body: str) -> str:
	return body.replace("(pick)", "(none)").replace("(stash)", "(peek)")


@pytest.mark.parametrize("name", sorted(_FORWARDED_CALLABLE_KEPT))
def test_result_of_a_callable_parameter_passed_on_and_kept_is_rejected_by_a_check(tmp_path: Path, name: str) -> None:
	body, marker = _FORWARDED_CALLABLE_KEPT[name]
	_assert_rejected(tmp_path, _FORWARDED_CALLABLE + body, _CALL_KEEPS_LOCAL, marker)


@pytest.mark.parametrize("name", sorted(_FORWARDED_CALLABLE_KEPT))
def test_result_of_a_callable_parameter_passed_on_and_kept_is_rejected_by_a_compile(tmp_path: Path, name: str) -> None:
	"""No generic function is involved: before, a full build accepted these too and the program read freed memory."""
	body, marker = _FORWARDED_CALLABLE_KEPT[name]
	_assert_compile_rejected(tmp_path, _PRELUDE + _FORWARDED_CALLABLE + body, _CALL_KEEPS_LOCAL, marker)


def test_result_of_a_lambda_passed_on_and_kept_is_rejected(tmp_path: Path) -> None:
	_assert_rejected(tmp_path, _FORWARDED_CALLABLE + _FORWARDED_LAMBDA_KEPT, _CALL_KEEPS_LOCAL, "(cb); }")
	_assert_compile_rejected(tmp_path, _PRELUDE + _FORWARDED_CALLABLE + _FORWARDED_LAMBDA_KEPT, _CALL_KEEPS_LOCAL, "(cb); }")


@pytest.mark.parametrize("name", sorted(_FORWARDED_CALLABLE_KEPT))
def test_callable_parameter_passed_on_is_valid_when_the_callable_gives_nothing_back(tmp_path: Path, name: str) -> None:
	"""The fact is conditional: with a callable that neither hands its argument back nor stores it, the same forwarding
	function is valid. That includes the callable that takes a local of the forwarding function by `&mut` next to a
	local of the callee, which was rejected inside the forwarding function whatever the callable did."""
	body = _gives_nothing_back(_FORWARDED_CALLABLE_KEPT[name][0])
	assert body != _FORWARDED_CALLABLE_KEPT[name][0]
	assert _compile_and_run(tmp_path, _PRELUDE + _FORWARDED_CALLABLE + body) == 42


# The forwarding function hands the value straight to its own caller: the caller is told what the result holds, or
# what its place receives, and that one message is the whole report. (body, message, text the span starts at)
_FORWARDED_CALLABLE_TAKEN_OVER: dict[str, tuple[str, str, str]] = {
	"result_returned_as_it_is": ("""
fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Optional<&Handle> { return gk(f); }
pub fn main() nothrow -> Int { return opt(mid(pick)) + 41; }
""", _CALL_RETURNS_LOCAL, "(pick)"),
	"result_stored_by_the_callee_through_a_parameter_of_the_forwarding_function": ("""
fn mid(out: &mut Optional<&Handle>, f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Void { gk_out(out, f); }
pub fn main() nothrow -> Int { var v: Optional<&Handle> = Optional<&Handle>::None(); mid(v, pick); return opt(v) + 41; }
""", _STORE_CALLEE_LOCAL.format(target="v"), "(v, pick)"),
	"argument_stored_by_the_callable_through_a_parameter_of_the_forwarding_function": ("""
fn mid(f: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Void, out: &mut Optional<&Handle>) nothrow -> Void { gs(f, out); }
pub fn main() nothrow -> Int { var v: Optional<&Handle> = Optional<&Handle>::None(); mid(stash, v); return opt(v) + 41; }
""", _STORE_CALLEE_LOCAL.format(target="v"), "(stash, v)"),
}


@pytest.mark.parametrize("name", sorted(_FORWARDED_CALLABLE_TAKEN_OVER))
def test_result_of_a_callable_parameter_passed_on_to_the_caller_is_rejected_once(tmp_path: Path, name: str) -> None:
	body, message, marker = _FORWARDED_CALLABLE_TAKEN_OVER[name]
	_assert_rejected(tmp_path, _FORWARDED_CALLABLE + body, message, marker)
	assert len(_error_diags(tmp_path, _PRELUDE + _FORWARDED_CALLABLE + body)) == 1
	valid = body.replace("(pick)", "(none)").replace(", pick)", ", none)").replace("(stash, ", "(peek, ")
	assert valid != body
	assert _compile_and_run(tmp_path, _PRELUDE + _FORWARDED_CALLABLE + valid) == 42


# `made<T>` returns a value that holds a local of its own when `T` holds a reference. A generic function that passes
# its type variable on and does anything with the result but return it holds that value past its referent.
_FORWARDED_TYPE_VARIABLE = """
pub struct Pair<T> { pub a: T, pub n: Int }
fn clobber(n: Int) nothrow -> Int { var a = [n, n, n, n]; if n > 0 { return clobber(n - 1) + a[0]; } return 0; }
fn made<T>(x: &T) nothrow -> T require T is Combiner { val h = Handle(tag = 42); return Combiner::combine(x, h); }
"""

# Rejected for `View`; valid for `Plain`, and then runs 42. (body, text the span starts at)
_FORWARDED_RESULT_KEPT: dict[str, tuple[str, str]] = {
	"declared_into_a_local": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { val v = made<type T>(x); val _ = clobber(20); return Combiner::tag(v); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", "<type View>(w, a)"),
	"declared_into_a_local_type_arguments_inferred": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { val v = made(x); val _ = clobber(20); return Combiner::tag(v); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid(w, a); }
""", "(w, a); }"),
	"used_as_a_temporary": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { return Combiner::tag(made<type T>(x)); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", "<type View>(w, a)"),
	"assigned_to_a_local": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var v = Combiner::combine(x, a); v = made<type T>(x); val _ = clobber(20); return Combiner::tag(v); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", "<type View>(w, a)"),
	"put_in_a_field_by_a_constructor": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { val p = Pair<type T>(a = made<type T>(x), n = 1); val _ = clobber(20); return Combiner::tag(p.a); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", "<type View>(w, a)"),
	"assigned_to_a_field": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { var p = Pair<type T>(a = Combiner::combine(x, a), n = 1); p.a = made<type T>(x); val _ = clobber(20); return Combiner::tag(p.a); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", "<type View>(w, a)"),
	"kept_two_generic_functions_above": ("""
fn mid1<T>(x: &T) nothrow -> T require T is Combiner { return made<type T>(x); }
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner { val v = mid1<type T>(x); val _ = clobber(20); return Combiner::tag(v); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", "<type View>(w, a)"),
	"kept_in_a_lambda_body": ("""
fn mid<T>(x: &T, a: &Handle) nothrow -> Int require T is Combiner {
	var r = 0;
	val _ = (| | captures(&mut r, copy x) nothrow -> Int => { val v = made<type T>(x); val _ = clobber(20); r = Combiner::tag(v); return 0; })();
	return r;
}
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return mid<type View>(w, a); }
""", "<type View>(w, a)"),
}


def _without_a_reference(body: str) -> str:
	return body.replace("View(h = &a)", "Plain(n = 1)").replace("<type View>", "<type Plain>")


@pytest.mark.parametrize("name", sorted(_FORWARDED_RESULT_KEPT))
def test_result_kept_by_the_generic_function_that_passes_its_type_variable_on_is_rejected_by_a_check(tmp_path: Path, name: str) -> None:
	"""A check without a build sees only the templates: the summary of the forwarding function has to carry the fact."""
	body, marker = _FORWARDED_RESULT_KEPT[name]
	_assert_rejected(tmp_path, _COMBINER + _FORWARDED_TYPE_VARIABLE + body, _CALL_GENERIC_KEEPS, marker)


@pytest.mark.parametrize("name", sorted(_FORWARDED_RESULT_KEPT))
def test_result_kept_by_the_generic_function_that_passes_its_type_variable_on_is_rejected_by_a_compile(tmp_path: Path, name: str) -> None:
	"""The message is at the call that names the type argument, not inside the instance of the callee."""
	body, marker = _FORWARDED_RESULT_KEPT[name]
	_assert_compile_rejected(tmp_path, _PRELUDE + _COMBINER + _FORWARDED_TYPE_VARIABLE + body, _CALL_GENERIC_KEEPS, marker)


@pytest.mark.parametrize("name", sorted(_FORWARDED_RESULT_KEPT))
def test_result_kept_by_the_forwarding_generic_function_is_valid_without_a_reference(tmp_path: Path, name: str) -> None:
	body = _without_a_reference(_FORWARDED_RESULT_KEPT[name][0])
	assert body != _FORWARDED_RESULT_KEPT[name][0]
	assert _compile_and_run(tmp_path, _PRELUDE + _COMBINER + _FORWARDED_TYPE_VARIABLE + body) == 42


_FORWARDED_RESULT_RETURNED = """
fn mid<T>(x: &T) nothrow -> T require T is Combiner { return made<type T>(x); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); val v = mid<type View>(w); return v.h.tag; }
"""


def test_result_returned_as_it_is_by_the_forwarding_generic_function_is_rejected_once(tmp_path: Path) -> None:
	"""The forwarding function keeps nothing: its caller is told that the result holds a local of a called function."""
	_assert_rejected(tmp_path, _COMBINER + _FORWARDED_TYPE_VARIABLE + _FORWARDED_RESULT_RETURNED, _CALL_RETURNS_LOCAL, "<type View>(w)")
	assert len(_error_diags(tmp_path, _PRELUDE + _COMBINER + _FORWARDED_TYPE_VARIABLE + _FORWARDED_RESULT_RETURNED)) == 1


_KEEPING_LIBRARY = """\
module acme.lib;

export { Handle, View, Plain, Combiner, pick, none, gk, midk, made, mid };

pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }
pub struct Plain { pub n: Int }
pub trait Combiner { fn combine(self: &Self, h: &Handle) nothrow -> Self; fn tag(self: &Self) nothrow -> Int; }
implement Combiner for View { pub fn combine(self: &View, h: &Handle) nothrow -> View { return View(h = h); } pub fn tag(self: &View) nothrow -> Int { return self.h.tag; } }
implement Combiner for Plain { pub fn combine(self: &Plain, h: &Handle) nothrow -> Plain { return Plain(n = h.tag); } pub fn tag(self: &Plain) nothrow -> Int { return self.n; } }
fn clobber(n: Int) nothrow -> Int { var a = [n, n, n, n]; if n > 0 { return clobber(n - 1) + a[0]; } return 0; }
fn tag_of(o: Optional<&Handle>) nothrow -> Int { match o { Some(p) => { return p.tag; }, None => { return 42; } } }
pub fn pick(h: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(h); }
pub fn none(h: &Handle) nothrow -> Optional<&Handle> { return Optional<&Handle>::None(); }
pub fn gk(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Optional<&Handle> { val h = Handle(tag = 7); return f(&h); }
pub fn midk(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { val v = gk(f); val _ = clobber(20); return tag_of(move v); }
pub fn made<T>(x: &T) nothrow -> T require T is Combiner { val h = Handle(tag = 42); return Combiner::combine(x, h); }
pub fn mid<T>(x: &T) nothrow -> Int require T is Combiner { val v = made<type T>(x); val _ = clobber(20); return Combiner::tag(v); }
"""

# (consumer, message, text the span starts at: a call through a module alias has no position of its own, so the
# message is at its first argument, or at the statement when the argument is a qualified name)
_KEEPING_CONSUMERS: dict[str, tuple[str, str, str]] = {
	"callable": ("""module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { return lib.midk(lib.pick); }
""", _CALL_KEEPS_LOCAL, "return lib.midk(lib.pick)"),
	"type_variable": ("""module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { val a = lib.Handle(tag = 9); val w = lib.View(h = &a); return lib.mid<type lib.View>(w); }
""", _CALL_GENERIC_KEEPS, "w); }"),
}

_KEEPING_CONSUMERS_VALID: dict[str, str] = {
	"callable": """module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { return lib.midk(lib.none); }
""",
	"type_variable": """module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { val w = lib.Plain(n = 1); return lib.mid<type lib.Plain>(w); }
""",
}


def test_forwarding_function_in_a_package_tells_its_caller_that_it_keeps_the_result(tmp_path: Path) -> None:
	"""The forwarding functions and their callees are in the package. Where the package is used, only the summary of
	the forwarding function can reject the call that hands over the callable or names the type argument."""
	lib_src = tmp_path / "src" / "acme" / "lib" / "lib.drift"
	lib_src.parent.mkdir(parents=True)
	lib_src.write_text(_KEEPING_LIBRARY, encoding="utf-8")
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	built = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), "-M", str(tmp_path / "src"), str(lib_src), "--package-id", "acme.lib", "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(pkgs / "lib.dmp")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	pkg_args = ["--stdlib-root", str(_stdlib()), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", "acme.lib@0.0.0"]

	def run_driver(name: str, source: str, *, check_only: bool) -> tuple[subprocess.CompletedProcess, Path]:
		src = tmp_path / f"{name}.drift"
		src.write_text(source, encoding="utf-8")
		out_bin = tmp_path / f"{name}_bin"
		mode = ["--test-build-only", str(src), *pkg_args] if check_only else ["--dev", str(src), *pkg_args, "--entry", "main::main", "-o", str(out_bin)]
		cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *mode], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
		return cp, out_bin

	for name in sorted(_KEEPING_CONSUMERS):
		source, message, marker = _KEEPING_CONSUMERS[name]
		line, column = _position_of(source, marker)
		for check_only in (True, False):
			cp, out_bin = run_driver(name, source, check_only=check_only)
			assert cp.returncode != 0, f"{name}, check_only={check_only}: program was accepted"
			assert f"{name}.drift:{line}:{column}: error: {message}" in cp.stderr, f"{name}, check_only={check_only}:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
			assert not out_bin.exists()
		cp, out_bin = run_driver(name + "_valid", _KEEPING_CONSUMERS_VALID[name], check_only=True)
		assert cp.returncode == 0, f"{name}: check failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
		cp, out_bin = run_driver(name + "_valid", _KEEPING_CONSUMERS_VALID[name], check_only=False)
		assert cp.returncode == 0, f"{name}: compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
		assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


# ── The value of a block ─────────────────────────────────────────────────────

_BLOCK_VALUE = "the value of this block holds a reference to '{name}', which does not outlive the block (MVP escape rule)"

_BLOCK_HELPERS = """
fn first(a: &Array<Int>) nothrow -> Optional<&Array<Int>> { return Optional::Some(a); }
fn head(o: Optional<&Array<Int>>) nothrow -> Int { match o { Some(p) => { return p[0]; }, None => { return 1; } } }
fn pick(h: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(h); }
fn none(h: &Handle) nothrow -> Optional<&Handle> { return Optional<&Handle>::None(); }
fn stash(out: &mut Optional<&Handle>, h: &Handle) nothrow -> Void { *out = Optional::Some(h); }
fn peek(out: &mut Optional<&Handle>, h: &Handle) nothrow -> Void { val _ = h.tag; }
"""

# A match arm ends with a value that holds a reference to a local of the arm. The local is gone when the arm ends,
# whatever the value is then used for: declared into a local (no store is made, so the store rule never saw it),
# handed straight to a call, or read. (body, message, text the span starts at)
_BLOCK_VALUE_REJECTED: dict[str, tuple[str, str, str]] = {
	"plain_reference_declared_into_a_local": ("""
fn f1(o: Optional<Int>, a: &Handle) nothrow -> Int { val r: &Handle = match o { Some(n) => { val h = Handle(tag = n); &h }, None => { a } }; return r.tag; }
pub fn main() nothrow -> Int { val a = Handle(tag = 1); return f1(Optional::Some(42), a); }
""", _BLOCK_VALUE.format(name="h"), "&h }, None"),
	"optional_of_a_heap_referent_declared_into_a_local": ("""
fn f1(o: Optional<Int>) nothrow -> Int { val r: Optional<&Array<Int>> = match o { Some(n) => { val b = [n, 1, 2]; Optional::Some(&b) }, None => { Optional<&Array<Int>>::None() } }; val c = [7, 7, 7]; return head(r) + c[0] - 7; }
pub fn main() nothrow -> Int { return f1(Optional::Some(42)); }
""", _BLOCK_VALUE.format(name="b"), "(&b) }, None"),
	"handed_straight_to_a_call": ("""
fn f1(o: Optional<Int>) nothrow -> Int { return head(match o { Some(n) => { val b = [n, 1, 2]; Optional::Some(&b) }, None => { Optional<&Array<Int>>::None() } }); }
pub fn main() nothrow -> Int { return f1(Optional::Some(42)); }
""", _BLOCK_VALUE.format(name="b"), "(&b) }, None"),
	"struct_field_declared_into_a_local": ("""
fn f1(o: Optional<Int>, a: &Handle) nothrow -> Int { val r = match o { Some(n) => { val h = Handle(tag = n); View(h = &h) }, None => { View(h = a) } }; return r.h.tag; }
pub fn main() nothrow -> Int { val a = Handle(tag = 1); return f1(Optional::Some(42), a); }
""", _BLOCK_VALUE.format(name="h"), "(h = &h) }, None"),
	"handed_back_by_a_callable_parameter": ("""
fn f1(f: Fn(&Handle) nothrow -> Optional<&Handle>, o: Optional<Int>) nothrow -> Int { val r: Optional<&Handle> = match o { Some(n) => { val h = Handle(tag = n); f(&h) }, None => { Optional<&Handle>::None() } }; return opt(r) + 41; }
pub fn main() nothrow -> Int { return f1(pick, Optional::Some(42)); }
""", _CALL_KEEPS_LOCAL, "(pick, "),
	"stored_by_a_callable_parameter": ("""
fn f1(f: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Void, o: Optional<Int>) nothrow -> Int { val r: Optional<&Handle> = match o { Some(n) => { val h = Handle(tag = n); var t: Optional<&Handle> = Optional<&Handle>::None(); f(&mut t, &h); t }, None => { Optional<&Handle>::None() } }; return opt(r) + 41; }
pub fn main() nothrow -> Int { return f1(stash, Optional::Some(42)); }
""", _CALL_KEEPS_LOCAL, "(stash, "),
	"behind_a_type_variable": ("""
fn f1<T>(x: &T, a: &Handle, o: Optional<Int>) nothrow -> Int require T is Combiner { val r = match o { Some(n) => { val h = Handle(tag = n); Combiner::combine(x, h) }, None => { Combiner::combine(x, a) } }; return Combiner::tag(r); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = View(h = &a); return f1<type View>(w, a, Optional::Some(42)); }
""", _CALL_GENERIC_KEEPS, "<type View>(w, a, "),
}


@pytest.mark.parametrize("name", sorted(_BLOCK_VALUE_REJECTED))
def test_value_of_a_block_holding_a_reference_to_a_local_of_the_block_is_rejected(tmp_path: Path, name: str) -> None:
	body, message, marker = _BLOCK_VALUE_REJECTED[name]
	_assert_rejected(tmp_path, _COMBINER + _BLOCK_HELPERS + body, message, marker)


@pytest.mark.parametrize("name", ["optional_of_a_heap_referent_declared_into_a_local", "handed_back_by_a_callable_parameter"])
def test_value_of_a_block_holding_a_reference_to_a_local_of_the_block_is_rejected_by_a_compile(tmp_path: Path, name: str) -> None:
	"""Before, the first program was built and aborted when it ran: the array was freed at the end of the arm."""
	body, message, marker = _BLOCK_VALUE_REJECTED[name]
	_assert_compile_rejected(tmp_path, _PRELUDE + _COMBINER + _BLOCK_HELPERS + body, message, marker)


# Valid companions: every one compiles, runs and returns 42.
_BLOCK_VALUE_VALID: dict[str, str] = {
	"reference_to_a_local_outside_the_block": """
fn f1(o: Optional<Int>, a: &Handle) nothrow -> Int { val x = Handle(tag = 42); val r: &Handle = match o { Some(n) => { val k = Handle(tag = n); val _ = k.tag; &x }, None => { a } }; return r.tag; }
pub fn main() nothrow -> Int { val a = Handle(tag = 1); return f1(Optional::Some(1), a); }
""",
	"value_used_inside_the_block": """
fn f1(o: Optional<Int>) nothrow -> Int { val r = match o { Some(n) => { val b = [n, 1, 2]; head(Optional::Some(&b)) }, None => { 1 } }; return r; }
pub fn main() nothrow -> Int { return f1(Optional::Some(42)); }
""",
	"binder_of_a_scrutinee_that_is_a_call_result": """
fn f1(a: &Handle) nothrow -> Int { val r: &Handle = match pick(a) { Some(p) => { p }, None => { a } }; return r.tag; }
pub fn main() nothrow -> Int { val a = Handle(tag = 42); return f1(a); }
""",
	"binder_into_a_scrutinee_that_is_a_local": """
fn f1(a: &Handle) nothrow -> Int { val m = MaybeRef<View>::Yes(value = View(h = a)); val r: &Handle = match &m { Yes(v) => { v.h }, No => { a } }; return r.tag; }
pub fn main() nothrow -> Int { val a = Handle(tag = 42); return f1(a); }
""",
	"callable_parameter_that_gives_nothing_back": """
fn f1(f: Fn(&Handle) nothrow -> Optional<&Handle>, o: Optional<Int>) nothrow -> Int { val r: Optional<&Handle> = match o { Some(n) => { val h = Handle(tag = n); f(&h) }, None => { Optional<&Handle>::None() } }; return opt(r) + 41; }
pub fn main() nothrow -> Int { return f1(none, Optional::Some(42)); }
""",
	"callable_parameter_that_stores_nothing": """
fn f1(f: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Void, o: Optional<Int>) nothrow -> Int { val r: Optional<&Handle> = match o { Some(n) => { val h = Handle(tag = n); var t: Optional<&Handle> = Optional<&Handle>::None(); f(&mut t, &h); t }, None => { Optional<&Handle>::None() } }; return opt(r) + 41; }
pub fn main() nothrow -> Int { return f1(peek, Optional::Some(42)); }
""",
	"type_variable_that_holds_no_reference": """
fn f1<T>(x: &T, a: &Handle, o: Optional<Int>) nothrow -> Int require T is Combiner { val r = match o { Some(n) => { val h = Handle(tag = n); Combiner::combine(x, h) }, None => { Combiner::combine(x, a) } }; return Combiner::tag(r); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val w = Plain(n = 1); return f1<type Plain>(w, a, Optional::Some(42)); }
""",
}


@pytest.mark.parametrize("name", sorted(_BLOCK_VALUE_VALID))
def test_value_of_a_block_that_holds_no_local_of_the_block_compiles_and_runs(tmp_path: Path, name: str) -> None:
	assert _compile_and_run(tmp_path, _PRELUDE + _COMBINER + _BLOCK_HELPERS + _BLOCK_VALUE_VALID[name]) == 42


_BLOCK_TEMPORARY = "the value of this block holds a reference to a temporary, which does not outlive the block (MVP escape rule)"

_ARRAY_HELPERS = """
pub error Failed { note: String }
fn mk(n: Int) nothrow -> Array<Int> { return [n, 1, 2]; }
fn boom(b: Bool) -> Optional<&Array<Int>> { if b { throw Failed(note = "x"); } return Optional<&Array<Int>>::None(); }
"""

_NO_ARRAY = "Optional<&Array<Int>>::None()"
_READ_G = "val c = [7, 7, 7]; return head(g) + c[0] - 7;"

# A temporary made inside a match arm ends with the arm, also one made by the value of the arm itself: the value may
# not refer to it. (body, text the span starts at)
_ARM_TEMPORARY_REJECTED: dict[str, tuple[str, str]] = {
	"declared_into_a_local": (f"""
fn f1(o: Optional<Int>) nothrow -> Int {{ val g: Optional<&Array<Int>> = match o {{ Some(n) => {{ first([n, 1, 2]) }}, None => {{ {_NO_ARRAY} }} }}; {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(Optional::Some(42)); }}
""", "([n, 1, 2]) }, None"),
	"handed_straight_to_a_call": (f"""
fn f1(o: Optional<Int>) nothrow -> Int {{ return head(match o {{ Some(n) => {{ first(mk(n)) }}, None => {{ {_NO_ARRAY} }} }}); }}
pub fn main() nothrow -> Int {{ return f1(Optional::Some(42)); }}
""", "(mk(n)) }, None"),
	"made_by_a_statement_of_the_arm": (f"""
fn f1(o: Optional<Int>) nothrow -> Int {{ val g = match o {{ Some(n) => {{ val r = first([n, 1, 2]); r }}, None => {{ {_NO_ARRAY} }} }}; {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(Optional::Some(42)); }}
""", "r }, None"),
	"borrow_of_a_call_result": ("""
fn f1(o: Optional<Int>, d: &Array<Int>) nothrow -> Int { val g: &Array<Int> = match o { Some(n) => { &mk(n) }, None => { d } }; val c = [7, 7, 7]; return g[0] + c[0] - 7; }
pub fn main() nothrow -> Int { val d = [1, 1, 2]; return f1(Optional::Some(42), d); }
""", "&mk(n) }, None"),
	"made_by_the_value_of_a_catch_arm_inside_the_arm": (f"""
fn f1(o: Optional<Int>) nothrow -> Int {{ val g = match o {{ Some(n) => {{ try boom(true) catch {{ first(mk(n)) }} }}, None => {{ {_NO_ARRAY} }} }}; {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(Optional::Some(42)); }}
""", "try boom(true) catch { first(mk(n)) }"),
}


@pytest.mark.parametrize("name", sorted(_ARM_TEMPORARY_REJECTED))
def test_value_of_a_match_arm_referring_to_a_temporary_of_the_arm_is_rejected(tmp_path: Path, name: str) -> None:
	body, marker = _ARM_TEMPORARY_REJECTED[name]
	source = _PRELUDE + _BLOCK_HELPERS + _ARRAY_HELPERS + body
	errors = _error_diags(tmp_path, source)
	assert [(d.get("line"), d.get("column"), d.get("phase")) for d in errors] == [(*_position_of(source, marker), "typecheck")], errors
	assert _BLOCK_TEMPORARY in errors[0].get("message", ""), errors


@pytest.mark.parametrize("name", ["declared_into_a_local", "handed_straight_to_a_call"])
def test_value_of_a_match_arm_referring_to_a_temporary_of_the_arm_is_rejected_by_a_compile(tmp_path: Path, name: str) -> None:
	"""Before, both programs were built and aborted when they ran: the array was freed at the end of the arm."""
	body, marker = _ARM_TEMPORARY_REJECTED[name]
	_assert_compile_rejected(tmp_path, _PRELUDE + _BLOCK_HELPERS + _ARRAY_HELPERS + body, _BLOCK_TEMPORARY, marker)


# Valid companions: the temporary does not end with the arm. Every one compiles, runs and returns 42.
_ARM_TEMPORARY_VALID: dict[str, str] = {
	"same_call_as_a_statement_of_the_function": f"""
fn f1(n: Int) nothrow -> Int {{ val g: Optional<&Array<Int>> = first([n, 1, 2]); {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(42); }}
""",
	"temporary_of_the_scrutinee": f"""
fn f1(n: Int) nothrow -> Int {{ val g = match first(mk(n)) {{ Some(p) => {{ first(p) }}, None => {{ {_NO_ARRAY} }} }}; {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(42); }}
""",
	"temporary_of_the_surrounding_scope": f"""
fn f1(o: Optional<Int>) nothrow -> Int {{ val t = first([42, 1, 2]); val g = match o {{ Some(n) => {{ t }}, None => {{ {_NO_ARRAY} }} }}; {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(Optional::Some(1)); }}
""",
	"temporary_used_inside_the_arm": """
fn f1(o: Optional<Int>) nothrow -> Int { val n = match o { Some(n) => { head(first([n, 1, 2])) }, None => { 1 } }; return n; }
pub fn main() nothrow -> Int { return f1(Optional::Some(42)); }
""",
}


@pytest.mark.parametrize("name", sorted(_ARM_TEMPORARY_VALID))
def test_value_of_a_match_arm_referring_to_a_temporary_that_outlives_the_arm_compiles_and_runs(tmp_path: Path, name: str) -> None:
	assert _compile_and_run(tmp_path, _PRELUDE + _BLOCK_HELPERS + _ARRAY_HELPERS + _ARM_TEMPORARY_VALID[name]) == 42


def _driver_allowing_unsafe(tmp_path: Path, source: str, *flags: str) -> subprocess.CompletedProcess[str]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), "--allow-unsafe", str(src), *flags],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120),
	)


def _assert_one_error(cp: subprocess.CompletedProcess[str], source: str, message: str, marker: str) -> None:
	line, column = _position_of(source, marker)
	errors = [err for err in cp.stderr.splitlines() if " error: " in err]
	assert cp.returncode != 0, "program was accepted"
	assert len(errors) == 1 and f"main.drift:{line}:{column}: error: {message}" in errors[0], f"expected {line}:{column} {message!r}\n{cp.stderr[-1500:]}"


# The value of a `catch` arm and of an `unsafe` expression leaves its block as the value of a match arm does: it may not
# hold a reference to a local of the block, also when a call hands the reference back, nor to a temporary that a
# statement of the block made. One error each. (body, message, text the span starts at)
_UNSAFE_OR_CATCH_VALUE_REJECTED: dict[str, tuple[str, str, str]] = {
	"catch_local_handed_back_by_a_call": (f"""
pub fn main() nothrow -> Int {{ val g = try boom(true) catch {{ val b = [42, 1, 2]; first(b) }}; {_READ_G} }}
""", _BLOCK_VALUE.format(name="b"), "(b) };"),
	"unsafe_local_handed_back_by_a_call": (f"""
pub fn main() nothrow -> Int {{ val g = unsafe {{ val b = [42, 1, 2]; first(b) }}; {_READ_G} }}
""", _BLOCK_VALUE.format(name="b"), "(b) };"),
	"catch_value_handed_straight_to_a_call": ("""
pub fn main() nothrow -> Int { return head(try boom(true) catch { val b = [42, 1, 2]; first(b) }); }
""", _BLOCK_VALUE.format(name="b"), "(b) });"),
	"unsafe_value_handed_straight_to_a_call": ("""
pub fn main() nothrow -> Int { return head(unsafe { val b = [42, 1, 2]; first(b) }); }
""", _BLOCK_VALUE.format(name="b"), "(b) });"),
	"catch_struct_field": ("""
fn boomv(a: &Handle, b: Bool) -> View { if b { throw Failed(note = "x"); } return View(h = a); }
pub fn main() nothrow -> Int { val a = Handle(tag = 1); val v = try boomv(a, true) catch { val h = Handle(tag = 42); View(h = &h) }; return v.h.tag; }
""", _BLOCK_VALUE.format(name="h"), "(h = &h) };"),
	"catch_temporary_of_a_statement": (f"""
pub fn main() nothrow -> Int {{ val g = try boom(true) catch {{ val r = first([42, 1, 2]); r }}; {_READ_G} }}
""", _BLOCK_TEMPORARY, "r };"),
	"unsafe_temporary_of_a_statement": (f"""
pub fn main() nothrow -> Int {{ val g = unsafe {{ val r = first([42, 1, 2]); r }}; {_READ_G} }}
""", _BLOCK_TEMPORARY, "r };"),
	"temporary_of_a_match_arm_inside_unsafe": (f"""
fn f1(o: Optional<Int>) nothrow -> Int {{ val g = unsafe {{ match o {{ Some(n) => {{ first(mk(n)) }}, None => {{ {_NO_ARRAY} }} }} }}; {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(Optional::Some(42)); }}
""", _BLOCK_TEMPORARY, "(mk(n)) }, None"),
	"temporary_of_unsafe_inside_a_match_arm": (f"""
fn f1(o: Optional<Int>) nothrow -> Int {{ val g = match o {{ Some(n) => {{ unsafe {{ first(mk(n)) }} }}, None => {{ {_NO_ARRAY} }} }}; {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(Optional::Some(42)); }}
""", _BLOCK_TEMPORARY, "unsafe { first(mk(n)) }"),
	"local_of_an_arm_inside_an_arm_is_reported_once": (f"""
fn f1(a: Optional<Int>, b: Optional<Int>) nothrow -> Int {{ val g = match a {{ Some(x) => {{ match b {{ Some(y) => {{ val h = [x, y, 2]; first(h) }}, None => {{ {_NO_ARRAY} }} }} }}, None => {{ {_NO_ARRAY} }} }}; {_READ_G} }}
pub fn main() nothrow -> Int {{ return f1(Optional::Some(42), Optional::Some(1)); }}
""", _BLOCK_VALUE.format(name="h"), "(h) }, None"),
	"store_inside_the_block_is_reported_once_by_the_store_rule": (f"""
pub fn main() nothrow -> Int {{ val o = [42, 1, 2]; val g = unsafe {{ var r = first(o); if o[1] == 1 {{ val z = [1, 1, 2]; r = first(z); }} r }}; {_READ_G} }}
""", "cannot store a reference to 'z' in 'r': 'z' does not live as long as 'r'", "r = first(z);"),
}


@pytest.mark.parametrize("name", sorted(_UNSAFE_OR_CATCH_VALUE_REJECTED))
def test_value_of_a_catch_arm_or_an_unsafe_expression_holding_a_local_of_the_block_is_rejected(tmp_path: Path, name: str) -> None:
	body, message, marker = _UNSAFE_OR_CATCH_VALUE_REJECTED[name]
	source = _PRELUDE + _BLOCK_HELPERS + _ARRAY_HELPERS + body
	_assert_one_error(_driver_allowing_unsafe(tmp_path, source, "--test-build-only"), source, message, marker)


@pytest.mark.parametrize("name", ["catch_local_handed_back_by_a_call", "unsafe_local_handed_back_by_a_call"])
def test_value_of_a_catch_arm_or_an_unsafe_expression_holding_a_local_of_the_block_is_rejected_by_a_compile(tmp_path: Path, name: str) -> None:
	"""Before, both programs were built and aborted when they ran: the array was freed at the end of the block."""
	body, message, marker = _UNSAFE_OR_CATCH_VALUE_REJECTED[name]
	source = _PRELUDE + _BLOCK_HELPERS + _ARRAY_HELPERS + body
	_assert_one_error(_driver_allowing_unsafe(tmp_path, source, "--dev", "--entry", "main::main", "-o", str(tmp_path / "bin")), source, message, marker)
	assert not (tmp_path / "bin").exists()


# Valid companions: every one compiles, runs and returns 42. A temporary that the value itself makes lives on in the
# scope around the block.
_UNSAFE_OR_CATCH_VALUE_VALID: dict[str, str] = {
	"catch_temporary_of_the_value": f"""
pub fn main() nothrow -> Int {{ val g = try boom(true) catch {{ first([42, 1, 2]) }}; {_READ_G} }}
""",
	"unsafe_temporary_of_the_value": f"""
pub fn main() nothrow -> Int {{ val g = unsafe {{ first([42, 1, 2]) }}; {_READ_G} }}
""",
	"catch_temporary_of_the_value_after_a_statement": f"""
pub fn main() nothrow -> Int {{ val g = try boom(true) catch {{ val k = 42; first(mk(k)) }}; {_READ_G} }}
""",
	"unsafe_temporary_of_the_value_after_a_statement": f"""
pub fn main() nothrow -> Int {{ val g = unsafe {{ val k = 42; first(mk(k)) }}; {_READ_G} }}
""",
	"catch_reference_to_a_local_outside_the_block": f"""
pub fn main() nothrow -> Int {{ val o = [42, 1, 2]; val g = try boom(true) catch {{ val k = 1; first(o) }}; {_READ_G} }}
""",
	"unsafe_reference_to_a_local_outside_the_block": f"""
pub fn main() nothrow -> Int {{ val o = [42, 1, 2]; val g = unsafe {{ val k = 1; first(o) }}; {_READ_G} }}
""",
	"catch_value_used_inside_the_block": """
pub fn main() nothrow -> Int { val n = try head(boom(true)) catch { val b = [42, 1, 2]; head(first(b)) }; return n; }
""",
	"unsafe_value_dropped_where_it_is_made": """
pub fn main() nothrow -> Int { unsafe { val b = [42, 1, 2]; first(b) }; return 42; }
""",
	"unsafe_temporary_of_the_value_assigned_to_an_outer_variable": f"""
pub fn main() nothrow -> Int {{ var g: Optional<&Array<Int>> = Optional::None(); g = unsafe {{ first([42, 1, 2]) }}; {_READ_G} }}
""",
}


@pytest.mark.parametrize("name", sorted(_UNSAFE_OR_CATCH_VALUE_VALID))
def test_value_of_a_catch_arm_or_an_unsafe_expression_that_holds_no_local_of_the_block_compiles_and_runs(tmp_path: Path, name: str) -> None:
	source = _PRELUDE + _BLOCK_HELPERS + _ARRAY_HELPERS + _UNSAFE_OR_CATCH_VALUE_VALID[name]
	cp = _driver_allowing_unsafe(tmp_path, source, "--dev", "--entry", "main::main", "-o", str(tmp_path / "bin"))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


# ── The binder of an expression-form `catch` arm is a local of the arm ───────

_BINDER_HELPERS = """
fn wrap(e: &Error) nothrow -> Optional<&Error> { return Optional::Some(e); }
fn boomo(b: Bool) -> Optional<&Error> { if b { throw Failed(note = "x"); } return Optional<&Error>::None(); }
fn boomi(b: Bool) -> Int { if b { throw Failed(note = "x"); } return 3; }
fn booms(s: &String, b: Bool) -> &String { if b { throw Failed(note = "x"); } return s; }
fn sames(s: &String) nothrow -> &String { return s; }
fn show(e: &Error) nothrow -> Int { val p = e.params; if p.encode_compact().byte_length() > 0 { return 42; } return 1; }
fn usee(o: Optional<&Error>) nothrow -> Int { match o { Some(x) => { return show(x); }, None => { return 1; } } }
"""

_STORE_E_IN_R = _STORE_LOCAL.format(name="e", target="r")

# `catch e { .. }` and `catch Failed(e) { .. }` in a `try` expression bind the caught error for the arm and drop it when
# the arm ends. A value that holds a reference to it may not leave the arm, and a statement of the arm may not store
# such a reference in a variable that outlives the arm. (body, the errors in the order they are reported: message and
# the text the span starts at)
_CATCH_BINDER_REJECTED: dict[str, tuple[str, list[tuple[str, str]]]] = {
	"handed_back_by_a_call_and_declared_into_a_local": ("""
pub fn main() nothrow -> Int { val g = try boomo(true) catch e { wrap(e) }; val c = [7, 7, 7]; return usee(g) + c[0] - 7; }
""", [(_BLOCK_VALUE.format(name="e"), "(e) };")]),
	"handed_back_by_a_call_and_handed_straight_to_a_call": ("""
pub fn main() nothrow -> Int { return usee(try boomo(true) catch e { wrap(e) }); }
""", [(_BLOCK_VALUE.format(name="e"), "(e) });")]),
	"handed_back_by_a_call_and_assigned_to_an_outer_variable": ("""
pub fn main() nothrow -> Int { var r: Optional<&Error> = Optional<&Error>::None(); r = try boomo(true) catch e { wrap(e) }; val c = [7, 7, 7]; return usee(r) + c[0] - 7; }
""", [(_BLOCK_VALUE.format(name="e"), "(e) };"), (_STORE_E_IN_R, "r = try boomo")]),
	"stored_in_an_outer_variable_by_a_statement_of_the_arm": ("""
pub fn main() nothrow -> Int { var r: Optional<&Error> = Optional<&Error>::None(); val n = try boomi(true) catch e { r = wrap(e); 5 }; val c = [7, 7, 7]; return usee(r) + n + c[0] - 12; }
""", [(_STORE_E_IN_R, "r = wrap(e);")]),
	"returned_from_the_function": ("""
fn f() nothrow -> Optional<&Error> { return try boomo(true) catch e { wrap(e) }; }
pub fn main() nothrow -> Int { return usee(f()); }
""", [(_BLOCK_VALUE.format(name="e"), "(e) }; }"), (_RETURN_HOLDS.format(name="e"), "return try boomo")]),
	"field_of_a_typed_binder_handed_back_by_a_call": ("""
pub fn main() nothrow -> Int { val o = "o"; val g = try booms(o, true) catch Failed(e) { sames(e.note) } catch { sames(o) }; val c = [7, 7, 7]; return g.byte_length() + c[0] + 34; }
""", [(_BLOCK_VALUE.format(name="e"), "(e.note) }")]),
	"in_the_body_of_a_lambda": ("""
pub fn main() nothrow -> Int { val cb = core.callback0(| | nothrow -> Int => { val g = try boomo(true) catch e { wrap(e) }; val c = [7, 7, 7]; return usee(g) + c[0] - 7; }); return cb.call(); }
""", [(_BLOCK_VALUE.format(name="e"), "(e) };")]),
	"stored_by_a_statement_of_the_arm_in_the_body_of_a_lambda": ("""
pub fn main() nothrow -> Int { val cb = core.callback0(| | nothrow -> Int => { var r: Optional<&Error> = Optional<&Error>::None(); val n = try boomi(true) catch e { r = wrap(e); 5 }; return usee(r) + n - 5; }); return cb.call(); }
""", [(_STORE_E_IN_R, "r = wrap(e);")]),
}


def _assert_errors(cp: subprocess.CompletedProcess[str], source: str, expected: list[tuple[str, str]]) -> None:
	errors = [err for err in cp.stderr.splitlines() if " error: " in err]
	assert cp.returncode != 0, "program was accepted"
	wanted = []
	for message, marker in expected:
		line, column = _position_of(source, marker)
		wanted.append(f"main.drift:{line}:{column}: error: {message}")
	assert len(errors) == len(wanted) and all(w in err for w, err in zip(wanted, errors)), f"expected {wanted}\n{cp.stderr[-1500:]}"


@pytest.mark.parametrize("name", sorted(_CATCH_BINDER_REJECTED))
def test_reference_to_the_binder_of_a_catch_arm_that_leaves_the_arm_is_rejected(tmp_path: Path, name: str) -> None:
	body, expected = _CATCH_BINDER_REJECTED[name]
	source = _PRELUDE + _ARRAY_HELPERS + _BINDER_HELPERS + body
	_assert_errors(_driver_allowing_unsafe(tmp_path, source, "--test-build-only"), source, expected)


@pytest.mark.parametrize("name", sorted(_CATCH_BINDER_REJECTED))
def test_reference_to_the_binder_of_a_catch_arm_that_leaves_the_arm_is_rejected_by_a_compile(tmp_path: Path, name: str) -> None:
	"""Before, these programs were built: the error was dropped at the end of the arm and read after that."""
	body, expected = _CATCH_BINDER_REJECTED[name]
	source = _PRELUDE + _ARRAY_HELPERS + _BINDER_HELPERS + body
	_assert_errors(_driver_allowing_unsafe(tmp_path, source, "--dev", "--entry", "main::main", "-o", str(tmp_path / "bin")), source, expected)
	assert not (tmp_path / "bin").exists()


# Valid companions: every one compiles, runs and returns 42. What is read from the binder inside the arm, or copied out
# of it, does not hold a reference to it.
_CATCH_BINDER_VALID: dict[str, str] = {
	"binder_read_by_a_call_inside_the_arm": """
pub fn main() nothrow -> Int { val g = try boomi(true) catch e { show(e) }; val c = [7, 7, 7]; return g + c[0] - 7; }
""",
	"field_of_a_typed_binder_copied_out": """
fn boomstr(b: Bool) -> String { if b { throw Failed(note = "caught"); } return "no"; }
pub fn main() nothrow -> Int { val s = try boomstr(true) catch Failed(e) { e.note } catch { "other" }; val c = [7, 7, 7]; return s.byte_length() + c[0] + 29; }
""",
	"reference_to_a_local_outside_the_arm_next_to_a_binder": """
pub fn main() nothrow -> Int { val o = "o"; val g = try booms(o, true) catch e { sames(o) }; val c = [7, 7, 7]; return g.byte_length() + c[0] + 34; }
""",
	"binder_read_inside_the_arm_in_the_body_of_a_lambda": """
pub fn main() nothrow -> Int { val cb = core.callback0(| | nothrow -> Int => { val g = try boomi(true) catch e { show(e) }; return g; }); return cb.call(); }
""",
	"arm_with_a_binder_inside_an_arm_with_a_binder": """
pub fn main() nothrow -> Int { val g = try boomi(true) catch e { val k = try boomi(true) catch f { show(f) }; show(e) + k - 42 }; return g; }
""",
}


@pytest.mark.parametrize("name", sorted(_CATCH_BINDER_VALID))
def test_binder_of_a_catch_arm_used_inside_the_arm_compiles_and_runs(tmp_path: Path, name: str) -> None:
	source = _PRELUDE + _ARRAY_HELPERS + _BINDER_HELPERS + _CATCH_BINDER_VALID[name]
	cp = _driver_allowing_unsafe(tmp_path, source, "--dev", "--entry", "main::main", "-o", str(tmp_path / "bin"))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


# ── A generic function of a package that the package has no summary for ─────

def _drop_summary_of_first(payload: dict) -> None:
	kept = [e for e in payload["origin_summaries"] if "first" not in e["fn_id"]["name"]]
	assert len(kept) < len(payload["origin_summaries"]), "the compiler wrote no summary of `first`"
	payload["origin_summaries"] = kept


def test_call_of_a_package_function_without_an_origin_summary_is_an_error(tmp_path: Path) -> None:
	"""The list can be read, but it does not say what a call of the generic function `first` does. The body is not in
	the consumer's compilation, so the call is an error that says to rebuild the package; it is not judged by its
	parameter types instead."""
	lib_src = tmp_path / "src" / "acme" / "lib" / "lib.drift"
	lib_src.parent.mkdir(parents=True)
	lib_src.write_text(_PLAIN_LIBRARY, encoding="utf-8")
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	built = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), "-M", str(tmp_path / "src"), str(lib_src), "--package-id", "acme.lib", "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(pkgs / "lib.dmp")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	_rewrite_module_payload(pkgs / "lib.dmp", "acme.lib", _drop_summary_of_first)
	src = tmp_path / "app.drift"
	src.write_text(_PLAIN_LIBRARY_CONSUMER, encoding="utf-8")
	out_bin = tmp_path / "app_bin"
	pkg_args = ["--stdlib-root", str(_stdlib()), str(src), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", "acme.lib@0.0.0"]
	message = "error: the package of the called function 'first' carries no origin summary for it; rebuild the package with this compiler (MVP escape rule)"
	for mode in (("--test-build-only",), ("--dev", "--entry", "main::main", "-o", str(out_bin))):
		cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *mode, *pkg_args], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
		assert cp.returncode != 0, f"{mode[0]}: the call was accepted"
		assert message in cp.stderr and "app.drift:3:" in cp.stderr, f"{mode[0]}:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
		assert "Traceback" not in cp.stderr
		assert not out_bin.exists()
