# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An escaping callback must not capture a value whose type contains a reference.

A boxed callback that leaves its defining frame (returned, stored, or handed to
`conc.spawn`) keeps its captures in a heap environment. A captured `&T` would
then outlive the frame it points into, and so does a reference held anywhere
inside the captured value: in a variant arm, a nested struct field, a type
argument or an array element. The capture checks ask one transitive question,
`TypeTable.contains_ref`, so every such shape is rejected the same way as a
plain `&T` capture.

The checks stay use-aware: a callback that is only called where it was made, or
is passed to a parameter proven not to retain it, may capture such a value.
Those programs are compiled, linked and run here, so that accepting them is
shown to lower and execute, not only to type-check.

Not covered here: a reference hidden behind an interface value. No type test
can see it, so `contains_ref` answers "unknown" for an interface and the
capture checks do not reject on "unknown".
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

_ESCAPES = "and escapes its defining scope; the closure would carry the raw pointer past the frame that supplied it"
_DIRECT_REF = "boxed callback captures a reference value " + _ESCAPES
_HOLDS_REF = "boxed callback captures a value that holds a reference " + _ESCAPES
_BORROWED_AGGREGATE = "lambda capturing borrowed aggregate cannot escape through retaining parameter"

_PRELUDE = """\
module main;
import std.core as core;
import std.concurrent as conc;

pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }
pub struct Nest { pub v: View }
pub struct OptField { pub o: Optional<&Handle> }
pub struct Tagged<T> { pub n: Int }
pub variant MaybeRef<T> { Yes(value: T), No }
pub variant Two { Both(h: &Handle, n: Int), Neither }
pub struct Wide { pub m: MaybeRef<&Handle>, pub n: Int }

fn opt(o: Optional<&Handle>) nothrow -> Int {
	match o { Some(p) => { return p.tag; }, None => { return 1; } }
}
fn run(cb: core.Callback0<Int>) nothrow -> Int { return cb.call(); }
"""


def _stdlib() -> Path:
	return stdlib_root() or (ROOT / "stdlib")


def _error_diags(tmp_path: Path, source: str) -> list[dict]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), "--test-build-only", str(src), "--json"],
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


# Each negative: (body after the prelude, text the diagnostic span starts at).
# The span is the capture itself: its entry in the `captures(...)` clause, or
# the first use in the body for an implicit capture.
_REJECTED: dict[str, tuple[str, str]] = {
	"variant_returned": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	return core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "copy m)"),
	"variant_into_spawn": ("""
fn make() nothrow -> conc.VirtualThread<Int> {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	return conc.spawn(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } });
}
pub fn main() nothrow -> Int { var t = make(); match t.join() { core.Result::Ok(n) => { return n; }, core.Result::Err(_) => { return 2; } } }
""", "copy m)"),
	"nested_struct": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val v = Nest(v = View(h = &h));
	return core.callback0(| | captures(copy v) nothrow => { return v.v.h.tag; });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "copy v)"),
	"optional_of_struct": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val v: Optional<View> = Optional::Some(View(h = &h));
	return core.callback0(| | captures(move v) nothrow => { match v { Some(w) => { return w.h.tag; }, None => { return 1; } } });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "move v)"),
	"array_of_refs": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val xs: Array<&Handle> = [&h];
	return core.callback0(| | captures(move xs) nothrow => { val p = xs[0]; return p.tag; });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "move xs)"),
	"two_field_arm": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val t = Two::Both(&h, 0);
	return core.callback0(| | captures(copy t) nothrow => { match t { Both(p, n) => { return p.tag + n; }, Neither => { return 1; } } });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "copy t)"),
	"struct_with_optional_ref_field": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val f = OptField(o = Optional::Some(&h));
	return core.callback0(| | captures(copy f) nothrow => { return opt(f.o); });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "copy f)"),
	"reference_only_in_a_type_argument": ("""
fn make(h: &Handle) nothrow -> core.Callback0<Int> {
	val g = Tagged<type &Handle>(n = h.tag);
	return core.callback0(| | captures(copy g) nothrow => { return g.n; });
}
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val cb = make(h); return cb.call(); }
""", "copy g)"),
	"implicit_capture": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	return core.callback0(| | nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "m { Yes"),
	"stored_in_a_struct": ("""
pub struct Holder { pub cb: core.Callback0<Int> }
fn make() nothrow -> Holder {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	return Holder(cb = core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } }));
}
pub fn main() nothrow -> Int { val k = make(); return k.cb.call(); }
""", "copy m)"),
	"local_callback_then_returned": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	val cb = core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } });
	return move cb;
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "copy m)"),
}


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_escaping_callback_capturing_a_value_that_holds_a_reference_is_rejected(tmp_path: Path, name: str) -> None:
	body, marker = _REJECTED[name]
	source = _PRELUDE + body
	diags = _error_diags(tmp_path, source)
	hits = [d for d in diags if d.get("code") == "E_ESCAPE_REF_CAPTURE"]
	assert hits, f"expected E_ESCAPE_REF_CAPTURE, got {[(d.get('code'), d.get('message')) for d in diags]}"
	diag = hits[0]
	assert _HOLDS_REF in diag["message"], diag["message"]
	assert diag.get("phase") == "typecheck", diag
	assert (diag.get("line"), diag.get("column")) == _position_of(source, marker), diag
	assert len(diags) == 1, f"expected exactly one error, got {[(d.get('code'), d.get('message')) for d in diags]}"


# Controls: shapes the shallow tests already rejected. They must stay rejected,
# with the diagnostic they had.
_CONTROLS: dict[str, tuple[str, str, str]] = {
	"plain_ref": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val r = &h;
	return core.callback0(| | captures(copy r) nothrow => { return r.tag; });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", _DIRECT_REF, "copy r)"),
	"plain_ref_into_spawn": ("""
fn make() nothrow -> conc.VirtualThread<Int> {
	val h = Handle(tag = 42);
	val r = &h;
	return conc.spawn(| | captures(copy r) nothrow => { return r.tag; });
}
pub fn main() nothrow -> Int { var t = make(); match t.join() { core.Result::Ok(n) => { return n; }, core.Result::Err(_) => { return 2; } } }
""", _DIRECT_REF, "copy r)"),
	"optional_ref": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val o: Optional<&Handle> = Optional::Some(&h);
	return core.callback0(| | captures(copy o) nothrow => { return opt(o); });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", "E_ESCAPE_REF_CAPTURE", "copy o)"),
	"struct_with_ref_field": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val v = View(h = &h);
	return core.callback0(| | captures(copy v) nothrow => { return v.h.tag; });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""", _BORROWED_AGGREGATE, "| | captures(copy v)"),
	# Pinned rejection, deliberately not relaxed: a struct with a direct `&T`
	# field may not be captured even by a callback that stays local.
	"struct_with_ref_field_local_callback": ("""
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val v = View(h = &h);
	val cb = core.callback0(| | captures(copy v) nothrow => { return v.h.tag; });
	return cb.call();
}
""", _BORROWED_AGGREGATE, "| | captures(copy v)"),
}


@pytest.mark.parametrize("name", sorted(_CONTROLS))
def test_control_shapes_stay_rejected(tmp_path: Path, name: str) -> None:
	body, expected, marker = _CONTROLS[name]
	source = _PRELUDE + body
	diags = _error_diags(tmp_path, source)
	hits = [d for d in diags if expected in d.get("message", "") or expected == d.get("code")]
	assert hits, f"expected {expected!r}, got {[(d.get('code'), d.get('message')) for d in diags]}"
	assert (hits[0].get("line"), hits[0].get("column")) == _position_of(source, marker), hits[0]


# Valid programs: every one must compile, link and run to 42.
_ACCEPTED: dict[str, str] = {
	# The callback never leaves the frame that owns the referent.
	"local_callback_variant": """
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	val cb = core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } });
	return cb.call();
}
""",
	"local_callback_nested_struct": """
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val v = Nest(v = View(h = &h));
	val cb = core.callback0(| | captures(copy v) nothrow => { return v.v.h.tag; });
	return cb.call();
}
""",
	"local_callback_array_of_refs": """
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val xs: Array<&Handle> = [&h];
	val cb = core.callback0(| | captures(move xs) nothrow => { val p = xs[0]; return p.tag; });
	return cb.call();
}
""",
	"local_callback_struct_with_optional_ref_field": """
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val f = OptField(o = Optional::Some(&h));
	val cb = core.callback0(| | captures(copy f) nothrow => { return opt(f.o); });
	return cb.call();
}
""",
	"callback_called_in_place": """
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	return core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } }).call();
}
""",
	"callback_passed_to_a_non_retaining_parameter": """
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	return run(core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } }));
}
""",
	# Escaping callbacks whose captures own everything they hold.
	"returned_callback_owned_variant": """
fn make() nothrow -> core.Callback0<Int> {
	val m: MaybeRef<Handle> = MaybeRef::Yes(Handle(tag = 42));
	return core.callback0(| | captures(move m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""",
	"returned_callback_owned_array": """
fn make() nothrow -> core.Callback0<Int> {
	val xs: Array<Handle> = [Handle(tag = 42)];
	return core.callback0(| | captures(move xs) nothrow => { return xs[0].tag; });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""",
	"returned_callback_owned_generic_struct": """
fn make() nothrow -> core.Callback0<Int> {
	val g = Tagged<type Handle>(n = 42);
	return core.callback0(| | captures(copy g) nothrow => { return g.n; });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""",
	"spawn_owned_variant": """
fn make() nothrow -> conc.VirtualThread<Int> {
	val m: MaybeRef<Handle> = MaybeRef::Yes(Handle(tag = 42));
	return conc.spawn(| | captures(move m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } });
}
pub fn main() nothrow -> Int { var t = make(); match t.join() { core.Result::Ok(n) => { return n; }, core.Result::Err(_) => { return 2; } } }
""",
	# An interface value answers "unknown"; the capture checks do not reject it,
	# or no callback could capture another callback.
	"returned_callback_capturing_a_callback": """
fn make() nothrow -> core.Callback0<Int> {
	val inner: core.Callback0<Int> = core.callback0(| | nothrow => { return 42; });
	return core.callback0(| | captures(move inner) nothrow => { return inner.call(); });
}
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
""",
}


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_valid_capture_shapes_compile_and_run(tmp_path: Path, name: str) -> None:
	assert _compile_and_run(tmp_path, _PRELUDE + _ACCEPTED[name]) == 42
