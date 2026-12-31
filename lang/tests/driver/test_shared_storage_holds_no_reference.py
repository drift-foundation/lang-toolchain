# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Shared and type-erased storage holds no reference (spec 5.14.1, 5.10.1, 6.9, 19.9).

An `Arc` can outlive any one scope and its owners see each other's writes, so a
reference that one owner puts in can be read by another after the referent is
gone: rc 134 / 139 from safe code. `Arc<T>` and `ConstArc<T>`, everything built
on them, `type_box<T>` and `set<T>` of the registries reject a `T` that stores a
reference, and an interface value made from such a value may not be returned or
stored (`E_SHARED_HOLDS_REFERENCE`).

What a callback or another interface *takes* is not stored: an `Arc` of a table
of `Callback2<&Request, &mut Context, Int>` stays valid.

Every negative is a full build, because an error in a generic instance does not
exist without one. Every accepted program is compiled, linked and run.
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
CODE = "E_SHARED_HOLDS_REFERENCE"

_IMPORTS = """\
import std.core as core;
import std.concurrent as conc;
import std.runtime as rt;
import std.mem as mem;
import std.sync as sync;
import std.containers as containers;
"""

_PRELUDE = "module main;\n" + _IMPORTS + """\
struct Slot { v: Optional<&Array<Int>> }
struct Nest { inner: Slot, n: Int }
struct View { r: &Array<Int> }
variant Pick { One(v: &Array<Int>), Zero }
interface Src { fn first(self: &Self) nothrow -> Int; fn bump(self: &mut Self) nothrow -> Int; }
implement Src for Slot { pub fn first(self: &Slot) nothrow -> Int { return head(self.v); } pub fn bump(self: &mut Slot) nothrow -> Int { return head(self.v); } }
struct Owned { v: Array<Int> }
implement Src for Owned { pub fn first(self: &Owned) nothrow -> Int { return self.v[0]; } pub fn bump(self: &mut Owned) nothrow -> Int { return self.v[0]; } }
struct Request { path: String }
struct Context { n: Int }
struct Router<A> { h: Array<core.Callback1<A, Int>> }
fn head(o: Optional<&Array<Int>>) nothrow -> Int { match o { Some(a) => { return a[0]; }, None => { return 2; } } }
fn clobber(n: Int) nothrow -> Int { val x = [n, n + 1, n + 2, n + 3]; return x[1]; }
"""


def _driftc(args: list[str]) -> tuple[int, list[dict]]:
	out = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *args, "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	return out.returncode, json.loads(out.stdout).get("diagnostics", [])


def build(tmp_path: Path, source: str, *extra: str) -> tuple[int, list[dict], Path]:
	"""Full build of `source` against the stdlib sources (or, with `extra`, whatever that selects)."""
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	std = [] if "--stdlib-root" in extra else ["--stdlib-root", str(stdlib_root() or (ROOT / "stdlib"))]
	rc, diags = _driftc(["--dev", *std, *extra, str(src), "--entry", "main::main", "-o", str(out_bin)])
	return rc, diags, out_bin


def _assert_runs_42(built: tuple[int, list[dict], Path]) -> None:
	rc, diags, out_bin = built
	assert rc == 0, diags
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


def _line_of(source: str, marker: str) -> int:
	assert source.count(marker) == 1, f"marker {marker!r} must occur exactly once"
	return source.count("\n", 0, source.index(marker)) + 1


def _assert_rejected(built: tuple[int, list[dict], Path], source: str, *, at: str, says: str, notes: int = 0) -> None:
	"""Exactly one error, on the line of `at`, whose message has `says`; then the notes of the generic instance."""
	rc, diags, out_bin = built
	assert rc != 0
	assert not out_bin.exists()
	assert [d["severity"] for d in diags] == ["error"] + ["note"] * notes, diags
	assert (diags[0]["code"], diags[0]["phase"]) == (CODE, "typecheck"), diags
	assert says in diags[0]["message"], diags
	assert diags[0]["line"] == _line_of(source, at), diags


def _in_main(body: str) -> str:
	return "pub fn main() nothrow -> Int {\n\tval b = [42, 1, 2];\n\t" + body + "\n\treturn 0;\n}\n"


# name: (functions after the prelude, text on the line of the error, text in the message)
_REJECTED: dict[str, tuple[str, str, str]] = {
	# The two halves of a channel are two handles to one `Arc`.
	"channel_program": ("""
pub fn main() nothrow -> Int {
	var halves = conc.channel<type Optional<&Array<Int>>>();
	var rx = halves.take_receiver();
	{ val tx = halves.take_sender(); val b = [42, 1, 2]; val _ = tx.send(Optional::Some(&b)); }
	val _c = clobber(7);
	match rx.recv() { Ok(o) => { return head(o); }, Err(_) => { return 1; } }
}
""", "conc.channel<", "'ChannelHalves<Optional<&Array<Int>>>' keeps its value in shared storage (Arc), and that value holds a reference: Optional<&Array<Int>> -> &Array<Int>."),
	# The second handle leaves the callee through a parameter.
	"arc_out_parameter_program": ("""
fn two(out: &mut Optional<core.Arc<Slot>>) nothrow -> core.Arc<Slot> {
	val a = core.arc(Slot(v = Optional<&Array<Int>>::None()));
	*out = Optional::Some(a.clone());
	return move a;
}
pub fn main() nothrow -> Int { return 0; }
""", "fn two(", "'Arc<Slot>' cannot hold a reference: Slot -> field 'v' -> Optional<&Array<Int>> -> &Array<Int>."),
	"arc_pair_program": ("""
struct Pair { keep: core.Arc<core.Cell<Optional<&Array<Int>>>>, spare: Int }
pub fn main() nothrow -> Int { return 0; }
""", "struct Pair", "field 'keep' of 'Pair': 'Arc<Cell<Optional<&Array<Int>>>>' cannot hold a reference"),
	"channel_of_a_plain_reference": (_in_main("var halves = conc.channel<type &Array<Int>>();"), "conc.channel<", "ChannelHalves<&Array<Int>>"),
	"channel_of_a_view": (_in_main("var halves = conc.channel<type View>();"), "conc.channel<", "View -> field 'r' -> &Array<Int>"),
	"arc_of_a_direct_view": (_in_main("val v = View(r = &b); val a = core.arc(v);"), "core.arc(", "'Arc<View>' cannot hold a reference: View -> field 'r' -> &Array<Int>"),
	"arc_of_a_struct": (_in_main("val a = core.arc(Slot(v = Optional::Some(&b)));"), "core.arc(", "'Arc<Slot>' cannot hold a reference"),
	"arc_of_a_nested_struct": (_in_main("val a = core.arc(Nest(inner = Slot(v = Optional::Some(&b)), n = 1));"), "core.arc(", "Nest -> field 'inner' -> Slot -> field 'v' -> Optional<&Array<Int>> -> &Array<Int>"),
	"arc_of_a_variant": (_in_main("val a = core.arc(Pick::One(&b));"), "core.arc(", "Pick -> field 'v' of 'One' -> &Array<Int>"),
	"arc_of_a_mutex": (_in_main("val a = core.arc(conc.mutex(Slot(v = Optional::Some(&b))));"), "core.arc(", "'Arc<Mutex<Slot>>' cannot hold a reference: Mutex<Slot> -> Slot -> field 'v'"),
	"arc_of_an_array": (_in_main("var xs: Array<&Array<Int>> = []; val r = &b; xs.push(r); val a = core.arc(move xs);"), "core.arc(", "Array<&Array<Int>> -> &Array<Int>"),
	"arc_of_a_hash_map": (_in_main("var m = containers.hash_map<type Int, &Array<Int>>(); val a = core.arc(move m);"), "core.arc(", "-> &Array<Int>"),
	"arc_of_a_box": (_in_main("val a = core.arc(core.box(Slot(v = Optional::Some(&b))));"), "core.arc(", "Box<Slot> -> Slot -> field 'v'"),
	"arc_of_an_arc": (_in_main("val o: Optional<core.Arc<core.Arc<Optional<&Int>>>> = Optional::None();"), "val o:", "'Arc<Arc<Optional<&Int>>>' cannot hold a reference: Arc<Optional<&Int>> -> Optional<&Int> -> &Int"),
	"arc_of_a_mut_reference": (_in_main("var n = 1; val a = core.arc<type Optional<&mut Int>>(Optional::Some(&mut n));"), "core.arc<", "Optional<&mut Int> -> &mut Int"),
	"arc_of_a_mutex_guard": ("""
fn keep(g: conc.MutexGuard<Int>) nothrow -> core.Arc<conc.MutexGuard<Int>> { return core.arc(move g); }
pub fn main() nothrow -> Int { return 0; }
""", "fn keep(", "'Arc<MutexGuard<Int>>' cannot hold a reference"),
	"arc_only_in_an_annotation": (_in_main("var a: Optional<core.Arc<&Int>> = Optional::None();"), "var a:", "'Arc<&Int>' cannot hold a reference: &Int"),
	"const_arc_only_in_an_annotation": (_in_main("var a: Optional<core.ConstArc<&Int>> = Optional::None();"), "var a:", "'ConstArc<&Int>' cannot hold a reference: &Int"),
	"virtual_thread_result": ("""
fn join(var t: conc.VirtualThread<&Int>) nothrow -> Int { return 0; }
pub fn main() nothrow -> Int { return 0; }
""", "fn join(", "'VirtualThread<&Int>' keeps its value in shared storage (Arc), and that value holds a reference: &Int."),
	"inside_a_lambda": (_in_main("val f = (| | captures(&b) nothrow => { val a = core.arc(Slot(v = Optional::Some(&b))); return 1; })();"), "core.arc(", "'Arc<Slot>' cannot hold a reference"),
	"concrete_arc_in_a_generic_function": ("""
fn f<T>(t: T, r: &Int) nothrow -> Int { val a = core.arc<type Optional<&Int>>(Optional::Some(r)); return 1; }
pub fn main() nothrow -> Int { return 0; }
""", "fn f<T>", "'Arc<Optional<&Int>>' cannot hold a reference"),
	# A reference to a registry entry never dies, but its type does not say so.
	"reference_to_a_registry_entry": ("""
struct Cfg { n: Int }
pub fn main() nothrow -> Int {
	val reg = rt.global_registry();
	match rt.get<type Cfg>(reg) { Some(c) => { val s = core.arc<type Optional<&Cfg>>(Optional::Some(c)); return 1; }, None => { return 4; } }
}
""", "core.arc<", "'Arc<Optional<&Cfg>>' cannot hold a reference"),
	# Declarations that no function uses.
	"declared_struct_field": ("struct Unused { a: core.Arc<Optional<&Int>> }\n" + _in_main(""), "struct Unused", "field 'a' of 'Unused': 'Arc<Optional<&Int>>' cannot hold a reference: Optional<&Int> -> &Int."),
	"declared_const_arc_field": ("struct Unused { a: core.ConstArc<Optional<&Int>> }\n" + _in_main(""), "struct Unused", "field 'a' of 'Unused': 'ConstArc<Optional<&Int>>' cannot hold a reference"),
	"declared_channel_field": ("struct Unused { a: Array<conc.Sender<&Int>> }\n" + _in_main(""), "struct Unused", "field 'a' of 'Unused': 'Sender<&Int>' keeps its value in shared storage (Arc)"),
	"declared_variant_arm": ("variant Unused { One(a: core.Arc<Optional<&Int>>), Two }\n" + _in_main(""), "variant Unused", "field 'a' of 'One' of variant 'Unused': 'Arc<Optional<&Int>>' cannot hold a reference"),
	"declared_generic_struct": ("struct Pr<A, B> { x: A, y: B }\nstruct Unused<T> { a: core.Arc<Pr<T, &Int>> }\n" + _in_main(""), "struct Unused", "field 'a' of 'Unused': 'Arc<Pr<T, &Int>>' cannot hold a reference: Pr<T, &Int> -> field 'y' -> &Int"),
	"declared_generic_variant": ("variant Unused<T> { One(a: core.Arc<Optional<&Int>>, t: T), Two }\n" + _in_main(""), "variant Unused", "field 'a' of 'One' of variant 'Unused'"),
	"declared_interface_result": ("interface Unused { fn get(self: &Self) nothrow -> core.Arc<Optional<&Int>>; }\n" + _in_main(""), "interface Unused", "result of interface method 'Unused.get'"),
	"declared_interface_parameter": ("interface Unused<T> { fn put(self: &Self, t: T, a: core.Arc<Optional<&Int>>) nothrow -> Void; }\n" + _in_main(""), "interface Unused", "parameter 'a' of interface method 'Unused.put'"),
	# Storage that hides the type of what it holds.
	"type_box": (_in_main("val o: Optional<&Array<Int>> = Optional::Some(&b); val t = rt.type_box(o);"), "rt.type_box(", "'type_box' hides the type of its value, which cannot hold a reference: Optional<&Array<Int>> -> &Array<Int>."),
	"type_box_as_a_function_value": (_in_main("val f = rt.type_box<type Optional<&Array<Int>>>; val t = f(Optional::Some(&b));"), "rt.type_box<", "'type_box' hides the type of its value"),
	"type_box_of_a_direct_view": (_in_main("val v = View(r = &b); val t = rt.type_box(v);"), "rt.type_box(", "'type_box' hides the type of its value, which cannot hold a reference: View -> field 'r' -> &Array<Int>."),
	"global_registry": ("fn keep(p: Optional<&Int>) nothrow -> Bool { val reg = rt.global_registry(); return reg.set(p); }\npub fn main() nothrow -> Int { return 0; }\n", "reg.set(", "'GlobalRegistry.set' keeps its value for as long as the program runs, which cannot hold a reference: Optional<&Int> -> &Int."),
	"thread_registry": ("fn keep(p: Optional<&Int>) nothrow -> Bool { val reg = rt.thread_registry(); return reg.set(p); }\npub fn main() nothrow -> Int { return 0; }\n", "reg.set(", "'ThreadRegistry.set' keeps its value for as long as the thread runs, which cannot hold a reference: Optional<&Int> -> &Int."),
}


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_reference_in_shared_storage_is_rejected(tmp_path: Path, name: str) -> None:
	body, at, says = _REJECTED[name]
	source = _PRELUDE + body
	_assert_rejected(build(tmp_path, source), source, at=at, says=says)


# ── Interface values ───────────────────────────────────────────────

_IFACE = "interface value 'Src' made from 'Slot' leaves the scope it is made in, and the value holds a reference: Slot -> field 'v' -> Optional<&Array<Int>> -> &Array<Int>."

# name: (functions after the prelude, text on the line of the error). The reference is to a parameter or to an outer
# local, so no rule about dead locals applies.
_IFACE_REJECTED: dict[str, tuple[str, str]] = {
	"returned": ("fn mk(p: &Array<Int>) nothrow -> Src { return Slot(v = Optional::Some(p)); }\n" + _in_main(""), "return Slot("),
	"bound_then_returned": ("fn mk(p: &Array<Int>) nothrow -> Src { val s: Src = Slot(v = Optional::Some(p)); return move s; }\n" + _in_main(""), "val s: Src"),
	"moved_twice_then_returned": ("fn mk(p: &Array<Int>) nothrow -> Src { val s: Src = Slot(v = Optional::Some(p)); val t = move s; return move t; }\n" + _in_main(""), "val s: Src"),
	"returned_from_a_match": ("fn mk(p: &Array<Int>, n: Optional<Int>, t: Src) nothrow -> Src { val s: Src = Slot(v = Optional::Some(p)); return match n { Some(_k) => { move s }, None => { move t } }; }\n" + _in_main(""), "val s: Src"),
	"stored_in_a_field": ("struct Keep { s: Src }\n" + _in_main("val k = Keep(s = Slot(v = Optional::Some(&b)));"), "Keep(s = "),
	"stored_in_a_variant": (_in_main("val s: Src = Slot(v = Optional::Some(&b)); val k: Optional<Src> = Optional::Some(move s);"), "val s: Src"),
	"stored_in_an_array": (_in_main("var xs: Array<Src> = []; val s: Src = Slot(v = Optional::Some(&b)); xs.push(move s);"), "val s: Src"),
	"stored_in_an_arc": (_in_main("val s: Src = Slot(v = Optional::Some(&b)); val a = core.arc(conc.mutex(Optional<Src>::Some(move s)));"), "val s: Src"),
	"sent_through_a_channel": ("""
pub fn main() nothrow -> Int {
	var halves = conc.channel<type Src>();
	var rx = halves.take_receiver();
	{
		val tx = halves.take_sender();
		val b = [42, 1, 2];
		val s: Src = Slot(v = Optional::Some(&b));
		val _ = tx.send(move s);
	}
	val _c = clobber(7);
	match rx.recv() { Ok(s) => { return s.first(); }, Err(_) => { return 1; } }
}
""", "val s: Src"),
	"keeping_parameter": ("struct Keep { s: Src }\nfn keep(s: Src) nothrow -> Int { val k = Keep(s = move s); return 1; }\n" + _in_main("val s: Src = Slot(v = Optional::Some(&b)); val n = keep(move s);"), "val s: Src"),
	"keeping_parameter_through_a_helper": ("fn give(s: Src) nothrow -> Src { return move s; }\nfn pass(s: Src) nothrow -> Int { val t = give(move s); return t.first(); }\n" + _in_main("val s: Src = Slot(v = Optional::Some(&b)); val n = pass(move s);"), "val s: Src"),
	"keeping_method_parameter": ("struct Keep { s: Optional<Src> }\nimplement Keep { fn keep(self: &mut Keep, s: Src) nothrow -> Int { self.s = Optional::Some(move s); return 1; } }\n" + _in_main("var k = Keep(s = Optional<Src>::None()); val n = k.keep(Slot(v = Optional::Some(&b)));"), "val n = k.keep("),
	# A function that has it by `&mut` can put another value in its place and keep it.
	"taken_out_through_mut": ("fn steal(s: &mut Src) nothrow -> Src { val o: Src = Owned(v = [1]); return mem.replace(s, move o); }\n" + _in_main("var s: Src = Slot(v = Optional::Some(&b)); val t = steal(s);"), "var s: Src"),
	# Dereferences only name the same value again.
	"taken_out_through_a_mut_reborrow": ("fn steal(s: &mut Src) nothrow -> Src { val o: Src = Owned(v = [1]); return mem.replace(s, move o); }\n" + _in_main("var s: Src = Slot(v = Optional::Some(&b)); val p = &mut s; val q = &mut *p; val t = steal(q);"), "var s: Src"),
	"taken_out_through_two_mut_reborrows": ("fn steal(s: &mut Src) nothrow -> Src { val o: Src = Owned(v = [1]); return mem.replace(s, move o); }\n" + _in_main("var s: Src = Slot(v = Optional::Some(&b)); val p = &mut s; val q = &mut *p; val r = &mut *q; val t = steal(r);"), "var s: Src"),
	"moved_to_a_local_by_the_callee_then_returned": ("fn give(s: Src) nothrow -> Src { val t = move s; return move t; }\n" + _in_main("val s: Src = Slot(v = Optional::Some(&b)); val t = give(move s);"), "val s: Src"),
	"taken_out_by_a_local_closure": ("fn steal(s: &mut Src) nothrow -> Src { val o: Src = Owned(v = [1]); return mem.replace(s, move o); }\n" + _in_main("var s: Src = Slot(v = Optional::Some(&b)); val t = (| | captures(&mut s) nothrow => { return steal(s); })();"), "var s: Src"),
	# The parameter's only use is in a statement or an expression without a rule of its own.
	"kept_inside_an_assert": ("fn relay(s: Src) nothrow -> Void { val reg = rt.global_registry(); assert(reg.set<type Src>(move s)); return; }\nfn submit(p: &Array<Int>) nothrow -> Void { val s: Src = Slot(v = Optional::Some(p)); relay(move s); return; }\n" + _in_main(""), "val s: Src"),
	"kept_inside_an_assert_message": ("fn keep(s: Src) nothrow -> String { val reg = rt.global_registry(); val _ = reg.set<type Src>(move s); return \"kept\"; }\nfn relay(s: Src, n: Int) nothrow -> Void { assert(n > 0, keep(move s)); return; }\nfn submit(p: &Array<Int>) nothrow -> Void { val s: Src = Slot(v = Optional::Some(p)); relay(move s, 0); return; }\n" + _in_main(""), "val s: Src = Slot"),
	"kept_inside_an_f_string": ("fn relay(s: Src) nothrow -> String { val reg = rt.global_registry(); return f\"kept {reg.set<type Src>(move s)}\"; }\nfn submit(p: &Array<Int>) nothrow -> Void { val s: Src = Slot(v = Optional::Some(p)); val t = relay(move s); return; }\n" + _in_main(""), "val s: Src"),
	"captured_by_an_escaping_callback": (_in_main("val s: Src = Slot(v = Optional::Some(&b)); val f = core.callback0(| | captures(move s) nothrow => { return s.first(); }); val k: Optional<core.Callback0<Int>> = Optional::Some(move f);"), "val s: Src"),
}


@pytest.mark.parametrize("name", sorted(_IFACE_REJECTED))
def test_interface_value_that_holds_a_reference_does_not_escape(tmp_path: Path, name: str) -> None:
	body, at = _IFACE_REJECTED[name]
	source = _PRELUDE + body
	_assert_rejected(build(tmp_path, source), source, at=at, says=_IFACE)


# `&mut Concrete` becomes a view for a `&mut Interface` parameter: an interface value that borrows the caller's storage,
# whatever the concrete type stores. name: (functions, text on the line of the error, the type the view is made from)
_STEAL = "fn steal(s: &mut Src) nothrow -> Src { val o: Src = Owned(v = [1]); return mem.replace(s, move o); }\n"
_VIEW_REJECTED: dict[str, tuple[str, str, str]] = {
	"value_with_a_reference": (_STEAL + "fn escape(p: &mut Slot) nothrow -> Src { return steal(p); }\n" + _in_main(""), "return steal(p)", "&mut Slot"),
	"owned_value": (_STEAL + """
fn escape(p: &mut Owned) nothrow -> Src { return steal(p); }
pub fn main() nothrow -> Int {
	var k: Optional<Src> = Optional::None();
	{ var o = Owned(v = [42, 1, 2]); k = Optional::Some(escape(o)); }
	val _c = clobber(7);
	match &k { Some(s) => { return s.first(); }, None => { return 3; } }
}
""", "return steal(p)", "&mut Owned"),
	"through_a_helper": (_STEAL + "fn pass(s: &mut Src) nothrow -> Src { val q = &mut *s; return steal(q); }\nfn escape(p: &mut Slot) nothrow -> Src { return pass(p); }\n" + _in_main(""), "return pass(p)", "&mut Slot"),
	"method_argument": ("struct K { n: Int }\nimplement K { fn take(self: &K, s: &mut Src) nothrow -> Src { val o: Src = Owned(v = [1]); return mem.replace(s, move o); } }\nfn escape(k: &K, p: &mut Slot) nothrow -> Src { return k.take(p); }\n" + _in_main(""), "return k.take(p)", "&mut Slot"),
	"in_a_generic_function": (_STEAL + "fn hide<T>(t: &T, p: &mut Slot) nothrow -> Src { return steal(p); }\nfn escape(p: &mut Slot) nothrow -> Src { val n = 1; return hide(n, p); }\n" + _in_main(""), "return steal(p)", "&mut Slot"),
}


@pytest.mark.parametrize("name", sorted(_VIEW_REJECTED))
def test_mutable_interface_view_is_not_handed_to_a_parameter_that_lets_it_out(tmp_path: Path, name: str) -> None:
	body, at, made_from = _VIEW_REJECTED[name]
	source = _PRELUDE + body
	_assert_rejected(build(tmp_path, source), source, at=at, says=f"interface value 'Src' made from '{made_from}' leaves the scope it is made in, and the value holds a reference: {made_from}.")


def test_callback_kept_inside_an_assert_is_rejected(tmp_path: Path) -> None:
	"""The same analysis decides which parameters keep a callback that captured a reference."""
	source = _PRELUDE + """
fn keep(f: core.Callback0<Int>) nothrow -> Bool { val k: Optional<core.Callback0<Int>> = Optional::Some(move f); return true; }
fn relay(f: core.Callback0<Int>) nothrow -> Void { assert(keep(move f)); return; }
""" + _in_main("val r = &b; relay(core.callback0(| | captures(copy r) nothrow => { return r[0]; }));")
	rc, diags, out_bin = build(tmp_path, source)
	assert rc != 0 and not out_bin.exists()
	assert [(d["code"], d["line"]) for d in diags] == [("E_ESCAPE_REF_CAPTURE", _line_of(source, "relay(core.callback0("))], diags


# ── Accepted: compiled, linked and run, exit 42 ────────────────────

_OWNED_ROUTE = "val rq = Request(path = \"ab\"); val hr = &app.get().h; val h = &hr[0]; return h.call(&rq);"
_ACCEPTED: dict[str, str] = {
	# A web framework's application value: handlers that take the request by reference, shared by all connections.
	"app_of_callbacks_that_take_references": """
struct App { h: Array<core.Callback2<&Request, &mut Context, Int>>, filt: Optional<core.Callback1<&Request, Bool>>, thrown: Optional<core.CallbackThrow2<&Request, &mut Context, Int>> }
pub fn main() nothrow -> Int {
	var hs: Array<core.Callback2<&Request, &mut Context, Int>> = [];
	hs.push(core.callback2(|r: &Request, c: &mut Context| nothrow => { return r.path.byte_length() + c.n; }));
	val app = core.arc(App(h = move hs, filt = Optional<core.Callback1<&Request, Bool>>::None(), thrown = Optional<core.CallbackThrow2<&Request, &mut Context, Int>>::None()));
	val second = app.clone();
	var t = conc.spawn(| | captures(share second) nothrow => { val rq = Request(path = "ab"); var cx = Context(n = 40); val hr = &second.get().h; val h = &hr[0]; return h.call(&rq, &mut cx); });
	match t.join() { Ok(n) => { return n; }, Err(_) => { return 9; } }
}
""",
	"router_over_a_reference_type": """
pub fn main() nothrow -> Int {
	var hs: Array<core.Callback1<&Request, Int>> = [];
	hs.push(core.callback1(|r: &Request| nothrow => { return r.path.byte_length() + 40; }));
	val app = core.arc(Router<type &Request>(h = move hs));
	""" + _OWNED_ROUTE + "\n}\n",
	"owned_channel": """
pub fn main() nothrow -> Int {
	var halves = conc.channel<type Optional<Array<Int>>>();
	var rx = halves.take_receiver();
	{ val tx = halves.take_sender(); var b = [42, 1, 2]; val _ = tx.send(Optional::Some(move b)); }
	val _c = clobber(7);
	match rx.recv() { Ok(o) => { match o { Some(a) => { return a[0]; }, None => { return 2; } } }, Err(_) => { return 1; } }
}
""",
	"arc_of_a_function_that_takes_a_reference": """
fn first(a: &Array<Int>) nothrow -> Int { return a[0]; }
pub fn main() nothrow -> Int { val f: Fn(&Array<Int>) nothrow -> Int = first; val a = core.arc(f); val b = [42]; val g = *a.get(); return g(&b); }
""",
	"arc_of_an_interface_view": "pub fn main() nothrow -> Int { val a = core.arc(Owned(v = [42])); val s = a.as_interface<type Src>(); return s.get().first(); }\n",
	"references_outside_shared_storage": """
pub fn main() nothrow -> Int {
	val b = [42, 1];
	var xs: Array<&Array<Int>> = []; val r = &b; xs.push(r);
	val o: Optional<&Array<Int>> = Optional::Some(xs[0]);
	val x = core.box(o);
	return head(*x.get());
}
""",
	"label_that_nothing_stores": """
struct Tag<T> { n: Int }
pub fn main() nothrow -> Int { val a = core.arc(Tag<type &Int>(n = 42)); return a.get().n; }
""",
	"queue_handle_of_references": """
pub fn main() nothrow -> Int { var q: Optional<core.Arc<sync.MpscQueue<&Int>>> = Optional::None(); match q { Some(_q) => { return 1; }, None => { return 42; } } }
""",
	"unrelated_raw_pointer_field": """
struct Raw<A> { p: Optional<mem.Ptr<Byte>>, h: Array<core.Callback1<A, Int>> }
struct App<T> { r: core.Arc<Raw<&Request>>, t: core.Arc<Optional<T>>, f: core.Arc<Fn(&Request) nothrow -> Int> }
pub fn main() nothrow -> Int {
	var hs: Array<core.Callback1<&Request, Int>> = [];
	hs.push(core.callback1(|r: &Request| nothrow => { return r.path.byte_length() + 40; }));
	val app = core.arc(Raw<type &Request>(p = Optional<mem.Ptr<Byte>>::None(), h = move hs));
	""" + _OWNED_ROUTE + "\n}\n",
	"unused_generic_declaration": "struct Unused<T> { a: core.Arc<Optional<T>> }\ninterface Get<T> { fn get(self: &Self) nothrow -> core.Arc<T>; }\npub fn main() nothrow -> Int { return 42; }\n",
	"generic_helper_over_owned": """
fn shared<T>(var x: T) nothrow -> core.Arc<T> { return core.arc(move x); }
pub fn main() nothrow -> Int { val a = shared(Owned(v = [42])); return a.get().v[0]; }
""",
	"erased_storage_of_owned": """
pub fn main() nothrow -> Int {
	val t = rt.type_box(Optional<Int>::Some(40));
	val reg = rt.global_registry(); val _ = reg.set(Owned(v = [1]));
	val tr = rt.thread_registry(); val _ = tr.set(Context(n = 1));
	var n = 0;
	match rt.downcast<type Optional<Int>>(t) { Some(o) => { match *o { Some(k) => { n = k; }, None => { return 3; } } }, None => { return 4; } }
	match rt.get<type Owned>(reg) { Some(o) => { n = n + o.v[0]; }, None => { return 5; } }
	match rt.get<type Context>(tr) { Some(c) => { n = n + c.n; }, None => { return 6; } }
	return n;
}
""",
	"interface_value_used_where_it_is_made": "pub fn main() nothrow -> Int { val b = [42]; val s: Src = Slot(v = Optional::Some(&b)); return s.first(); }\n",
	"interface_value_moved_to_another_local": "pub fn main() nothrow -> Int { val b = [42]; val s: Src = Slot(v = Optional::Some(&b)); var t = move s; return t.bump(); }\n",
	"interface_value_passed_to_non_keeping_parameters": """
fn by_value(s: Src) nothrow -> Int { return s.first(); }
fn forward(s: Src) nothrow -> Int { return by_value(move s); }
fn by_ref(s: &Src) nothrow -> Int { return s.first(); }
fn by_mut(s: &mut Src) nothrow -> Int { return s.bump() + s.first(); }
fn by_mut_forward(s: &mut Src) nothrow -> Int { return by_mut(s); }
pub fn main() nothrow -> Int {
	val b = [7];
	var s: Src = Slot(v = Optional::Some(&b));
	val i = by_ref(s);
	val j = by_mut(s);
	val k = by_mut_forward(s);
	return i + j + k + forward(move s);
}
""",
	"interface_value_reborrowed_for_a_non_keeping_parameter": """
fn by_mut(s: &mut Src) nothrow -> Int { return s.bump(); }
pub fn main() nothrow -> Int { val b = [42]; var s: Src = Slot(v = Optional::Some(&b)); val p = &mut s; val q = &mut *p; return by_mut(q); }
""",
	"interface_value_moved_to_a_local_by_the_callee": """
fn read_local(s: Src) nothrow -> Int { val t = move s; return t.first(); }
fn read_either(s: Src, o: Src, n: Int) nothrow -> Int { var t = move o; if n > 0 { t = move s; } return t.first(); }
pub fn main() nothrow -> Int {
	val b = [21];
	val s: Src = Slot(v = Optional::Some(&b)); val t: Src = Slot(v = Optional::Some(&b)); val o: Src = Owned(v = [1]);
	return read_local(move s) + read_either(move t, move o, 1);
}
""",
	"mutable_interface_view_of_a_value_with_a_reference": """
fn by_mut(s: &mut Src) nothrow -> Int { return s.bump(); }
fn by_mut_reborrow(s: &mut Src, n: Int) nothrow -> Int { val q = &mut *s; if n > 0 { return by_mut_reborrow(q, n - 1); } return by_mut(q); }
fn go(p: &mut Slot) nothrow -> Int { val n = by_mut(p); val m = by_mut_reborrow(p, 2); return n + m; }
pub fn main() nothrow -> Int { val b = [14]; var s = Slot(v = Optional::Some(&b)); val n = go(s); return n + s.first(); }
""",
	"interface_method_called_in_an_assert_and_an_f_string": """
fn relay(s: Src) nothrow -> Int { assert(s.first() == 42, "first"); val t = f"{s.first()}"; return t.byte_length(); }
pub fn main() nothrow -> Int { val b = [42]; val s: Src = Slot(v = Optional::Some(&b)); return 40 + relay(move s); }
""",
	"interface_value_made_at_a_method_call": "struct K { n: Int }\nimplement K { fn take(self: &K, s: Src) nothrow -> Int { return s.first(); } }\npub fn main() nothrow -> Int { val b = [42]; val k = K(n = 1); return k.take(Slot(v = Optional::Some(&b))); }\n",
	"interface_value_borrowed_by_a_local_closure": "pub fn main() nothrow -> Int { val b = [42]; val s: Src = Slot(v = Optional::Some(&b)); return (| | captures(&s) nothrow => { return s.first(); })(); }\n",
	"generic_helper_makes_an_owned_interface_value": "fn wrap<T>(var x: T) nothrow -> Src { val s: Src = move x; return move s; }\npub fn main() nothrow -> Int { val o = wrap(Owned(v = [42])); return o.first(); }\n",
	"owned_interface_value_escapes": """
struct Keep { s: Src }
fn mk() nothrow -> Src { return Owned(v = [42]); }
pub fn main() nothrow -> Int { val k = core.arc(Keep(s = mk())); val _c = clobber(7); return k.get().s.first(); }
""",
}


def accepted_source(name: str) -> str:
	return _PRELUDE + _ACCEPTED[name]


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_sound_programs_compile_and_run(tmp_path: Path, name: str) -> None:
	_assert_runs_42(build(tmp_path, accepted_source(name)))


# ── Generic functions ──────────────────────────────────────────────

_SHARED = "fn shared<T>(var x: T) nothrow -> core.Arc<T> { return core.arc(move x); }\n"

# name: (functions after the prelude, text on the line of the error, text in the message, texts on the lines of the notes)
_GENERIC: dict[str, tuple[str, str, str, list[str]]] = {
	# The call shows the `Arc` it gets back: the error is there.
	"helper_returns_the_arc": (_SHARED + _in_main("val a = shared<type &Array<Int>>(&b);"), "shared<type", "'Arc<&Array<Int>>' cannot hold a reference: &Array<Int>.", []),
	"helper_with_inferred_type": (_SHARED + _in_main("val a = shared(Slot(v = Optional::Some(&b)));"), "= shared(", "'Arc<Slot>' cannot hold a reference", []),
	# Only the body of the helper names it: the error is in the helper, with a note at the call.
	"arc_only_inside": ("fn hide<T>(var x: T) nothrow -> Int {\n\tval a = core.arc(move x);\n\treturn 1;\n}\n" + _in_main("val n = hide(Slot(v = Optional::Some(&b)));"), "core.arc(move x)", "'Arc<Slot>' cannot hold a reference", ["hide(Slot("]),
	"arc_two_helpers_down": ("fn hide<T>(var x: T) nothrow -> Int {\n\tval a = core.arc(move x);\n\treturn 1;\n}\nfn outer<T>(var x: T) nothrow -> Int {\n\treturn hide(move x);\n}\n" + _in_main("val n = outer(Slot(v = Optional::Some(&b)));"), "core.arc(move x)", "'Arc<Slot>' cannot hold a reference", ["return hide(", "outer(Slot("]),
	"channel_only_inside": ("fn hide<T>(var x: T) nothrow -> Int {\n\tvar h = conc.channel<type T>();\n\tval tx = h.take_sender();\n\tval _ = tx.send(move x);\n\treturn 1;\n}\n" + _in_main("val n = hide(Slot(v = Optional::Some(&b)));"), "conc.channel<", "'ChannelHalves<Slot>' keeps its value in shared storage (Arc), and that value holds a reference: Slot -> field 'v'", ["hide(Slot("]),
	"type_box_inside": ("fn hide<T>(x: T) nothrow -> rt.TypeBox {\n\treturn rt.type_box(move x);\n}\n" + _in_main("val n = hide(Slot(v = Optional::Some(&b)));"), "rt.type_box(", "'type_box' hides the type of its value", ["hide(Slot("]),
	"interface_value_of_the_type_argument": ("fn wrap<T>(var x: T) nothrow -> Src {\n\tval s: Src = move x;\n\treturn move s;\n}\n" + _in_main("val o = wrap(Slot(v = Optional::Some(&b)));"), "val s: Src", "interface value 'Src' made from 'Slot' leaves the scope", ["wrap(Slot("]),
	"interface_value_inside": ("struct Keep { s: Src }\nfn hide<T>(p: &T, q: Optional<&Array<Int>>) nothrow -> Int {\n\tval s: Src = Slot(v = q);\n\tval k = Keep(s = move s);\n\treturn 1;\n}\n" + _in_main("val n = hide(b, Optional::Some(&b));"), "val s: Src", "interface value 'Src' made from 'Slot' leaves the scope", []),
}


@pytest.mark.parametrize("name", sorted(_GENERIC))
def test_generic_functions_are_checked_in_each_instance(tmp_path: Path, name: str) -> None:
	body, at, says, notes = _GENERIC[name]
	source = _PRELUDE + body
	built = build(tmp_path, source)
	_assert_rejected(built, source, at=at, says=says, notes=len(notes))
	assert [d["line"] for d in built[1][1:]] == [_line_of(source, text) for text in notes], built[1]


# ── The known use-after-free programs ──────────────────────────────

# A store through one handle, read through a second one that a callee made. Each compiled, and read `h` after its scope.
_SECOND_HANDLE: dict[str, tuple[str, list[str]]] = {
	"channel_halves": ("""
pub fn main() nothrow -> Int {
	var halves = conc.channel<type Optional<&Array<Int>>>();
	if true { val h = [42, 1]; val tx = halves.take_sender(); val _ = tx.send(Optional::Some(&h)); }
	var rx = halves.take_receiver();
	val _c = clobber(7);
	match rx.recv() { Ok(o) => { return head(o); }, Err(_) => { return 1; } }
}
""", ["conc.channel<"]),
	"receiver_returned": ("""
fn make() nothrow -> conc.Receiver<Optional<&Array<Int>>> {
	var halves = conc.channel<type Optional<&Array<Int>>>();
	return halves.take_receiver();
}
pub fn main() nothrow -> Int { return 0; }
""", ["fn make("]),
	"arc_out_parameter": ("""
fn two(out: &mut Optional<core.Arc<Slot>>) nothrow -> core.Arc<Slot> {
	val a = core.arc(Slot(v = Optional<&Array<Int>>::None()));
	*out = Optional::Some(a.clone());
	return move a;
}
pub fn main() nothrow -> Int {
	var second: Optional<core.Arc<Slot>> = Optional::None();
	val outer = two(second);
	{
		val b = [42, 1, 2];
		var inner = core.arc(Slot(v = Optional<&Array<Int>>::None()));
		match mem.replace(second, Optional<core.Arc<Slot>>::None()) { Some(m) => { inner = move m; }, None => {} }
		val s = inner.get_mut();
		s.v = Optional::Some(&b);
	}
	val _c = clobber(7);
	val o = outer.get();
	return head(o.v);
}
""", ["fn two(", "var second:"]),
	"arc_pair": ("""
struct Pair { keep: core.Arc<core.Cell<Optional<&Array<Int>>>>, spare: Optional<core.Arc<core.Cell<Optional<&Array<Int>>>>> }
fn pair() nothrow -> Pair { val a = core.arc(core.cell<type Optional<&Array<Int>>>(Optional<&Array<Int>>::None())); val c = a.clone(); return Pair(keep = move a, spare = Optional::Some(move c)); }
pub fn main() nothrow -> Int { return 0; }
""", ["struct Pair", "struct Pair"]),
}


@pytest.mark.parametrize("name", sorted(_SECOND_HANDLE))
@pytest.mark.parametrize("mode", ["source", "check_only", "stdlib_package"])
def test_second_handle_programs_are_rejected_in_every_mode(stdlib_package: "StdlibPackage", tmp_path: Path, name: str, mode: str) -> None:
	body, places = _SECOND_HANDLE[name]
	source = _PRELUDE + body
	if mode == "check_only":
		src = tmp_path / "main.drift"
		src.write_text(source, encoding="utf-8")
		rc, diags = _driftc(["--dev", "--stdlib-root", str(stdlib_root() or (ROOT / "stdlib")), "--test-build-only", str(src), "--entry", "main::main"])
	else:
		rc, diags, _bin = build(tmp_path, source, *(_std_args(tmp_path, stdlib_package) if mode == "stdlib_package" else []))
	assert rc != 0
	assert [(d["severity"], d["code"], d["line"]) for d in diags] == [("error", CODE, _line_of(source, text)) for text in places], diags


# ── Several places ─────────────────────────────────────────────────


def test_one_error_per_type_and_function(tmp_path: Path) -> None:
	source = _PRELUDE + _in_main("val a = core.arc(Slot(v = Optional::Some(&b))); val c = a.clone(); val d = &c;\n\tval e = core.arc(Pick::One(&b));") + "fn again(a: core.Arc<Slot>) nothrow -> Int { val c = a.clone(); return 1; }\n"
	rc, diags, _bin = build(tmp_path, source)
	assert rc != 0
	assert [(d["code"], d["line"]) for d in diags] == [(CODE, _line_of(source, "Slot(v = Optional::Some(&b))")), (CODE, _line_of(source, "Pick::One(&b)")), (CODE, _line_of(source, "fn again("))], diags


@pytest.mark.parametrize("fields, errors", [
	# The reference in the other field is not in an `Arc`.
	("other: A, inner: core.Arc<B>", ["'Arc<&String>' in '{}' cannot hold a reference: &String."]),
	("other: core.Arc<A>, inner: core.Arc<B>", ["'Arc<&Int>' in '{}' cannot hold a reference: &Int.", "'Arc<&String>' in '{}' cannot hold a reference: &String."]),
	("other: core.Arc<A>, inner: conc.Sender<B>", ["'Arc<&Int>' in '{}' cannot hold a reference: &Int.", "'Sender<&String>' in '{}' keeps its value in shared storage (Arc), and that value holds a reference: &String."]),
	# Two types over the same reference, and one type twice.
	("direct: core.Arc<B>, wrapped: core.Arc<Optional<B>>, other: A", ["'Arc<&String>' in '{}' cannot hold a reference: &String.", "'Arc<Optional<&String>>' in '{}' cannot hold a reference: Optional<&String> -> &String."]),
	("other: core.Arc<B>, inner: core.Arc<B>, more: A", ["'Arc<&String>' in '{}' cannot hold a reference: &String."]),
])
def test_each_arc_of_one_parameter_is_reported_with_what_it_holds(tmp_path: Path, fields: str, errors: list[str]) -> None:
	source = _PRELUDE + "struct Wrapped<A, B> { " + fields + " }\nfn inspect(x: Wrapped<&Int, &String>) nothrow -> Int { return 0; }\n" + _in_main("")
	rc, diags, _bin = build(tmp_path, source)
	assert rc != 0
	assert [(d["code"], d["line"]) for d in diags] == [(CODE, _line_of(source, "fn inspect("))] * len(errors), diags
	for diag, text in zip(diags, errors):
		assert diag["message"].startswith(text.format("Wrapped<&Int, &String>")), diags


def test_const_arc_value_keeps_its_frozen_error(tmp_path: Path) -> None:
	rc, diags, _bin = build(tmp_path, _PRELUDE + _in_main("val a = core.const_arc(Slot(v = Optional::Some(&b)));"))
	assert rc != 0
	assert len(diags) == 1 and "Frozen" in diags[0]["message"], diags


# ── Across a package boundary ──────────────────────────────────────

_LIB = """\
module klib;
import std.core as core;
import std.runtime as rt;
export { hide, shared, Cell2, cell2 };
pub fn hide<T>(var x: T) nothrow -> Int {
	val a = core.arc(move x);
	return 42;
}
pub fn shared<T>(var x: T) nothrow -> core.Arc<T> { return core.arc(move x); }
pub struct Cell2<T> { inner: core.Arc<Optional<T>>, pub n: Int }
pub fn cell2<T>(var x: T) nothrow -> Cell2<T> { return Cell2<type T>(inner = core.arc(Optional<T>::Some(move x)), n = 42); }
"""

_APP = "module main;\nimport klib as klib;\n" + _IMPORTS + "struct Slot { v: Optional<&Array<Int>> }\nstruct Owned { v: Array<Int> }\n"


def _std_args(tmp_path: Path, stdlib_package: "StdlibPackage") -> list[str]:
	"""Take the stdlib from its package, not from its sources."""
	empty = tmp_path / "_empty_stdlib"
	empty.mkdir()
	return [
		"--stdlib-root", str(empty), "--target-word-bits", "64",
		"--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}",
		"--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path),
	]


def _emit_lib(tmp_path: Path, std: list[str], source: str) -> tuple[int, list[dict], Path]:
	lib = tmp_path / "lib" / "klib.drift"
	lib.parent.mkdir()
	lib.write_text(source, encoding="utf-8")
	pkg = tmp_path / "pkgs" / "klib.dmp"
	pkg.parent.mkdir()
	rc, diags = _driftc(["--dev", "-M", str(lib.parent), str(lib), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev"])
	return rc, diags, pkg


def _build_consumer(tmp_path: Path, stdlib_package: "StdlibPackage", body: str) -> tuple[int, list[dict], Path]:
	std = _std_args(tmp_path, stdlib_package)
	rc, diags, pkg = _emit_lib(tmp_path, std, _LIB)
	assert rc == 0, diags
	return build(tmp_path, _APP + body, *std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent))


def test_package_helper_is_checked_in_the_consumer(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	"""The error is in the package's source; the note is at the consumer's call."""
	built = _build_consumer(tmp_path, stdlib_package, _in_main("val n = klib.hide(Slot(v = Optional::Some(&b)));"))
	_assert_rejected(built, _LIB, at="val a = core.arc(move x)", says="'Arc<Slot>' cannot hold a reference", notes=1)
	assert [Path(d["file"]).name for d in built[1]] == ["klib.drift", "main.drift"], built[1]


@pytest.mark.parametrize("body, says", [
	("val a = klib.shared(Slot(v = Optional::Some(&b)));", "'Arc<Slot>' cannot hold a reference"),
	# The `Arc` is a private field of the package's struct.
	("val a = klib.cell2(Slot(v = Optional::Some(&b)));", "'Arc<Optional<Slot>>' in 'Cell2<Slot>' cannot hold a reference: Optional<Slot> -> Slot -> field 'v'"),
	("var h = conc.channel<type Slot>();", "'ChannelHalves<Slot>' keeps its value in shared storage (Arc)"),
	("val t = rt.type_box(Slot(v = Optional::Some(&b)));", "'type_box' hides the type of its value"),
	("val reg = rt.global_registry(); val _ = reg.set(Optional<&Array<Int>>::Some(&b));", "'GlobalRegistry.set' keeps its value"),
])
def test_package_types_are_judged_at_the_consumers_use(stdlib_package: "StdlibPackage", tmp_path: Path, body: str, says: str) -> None:
	source = _APP + _in_main(body)
	if "reg.set" in body:
		# A parameter: a reference to a local would be reported by the store rule first.
		source = _APP + "fn keep(p: Optional<&Array<Int>>) nothrow -> Int { val reg = rt.global_registry(); val _ = reg.set(p); return 0; }\npub fn main() nothrow -> Int { return 0; }\n"
	built = _build_consumer(tmp_path, stdlib_package, source.removeprefix(_APP))
	marker = "reg.set(" if "reg.set" in body else body
	_assert_rejected(built, source, at=marker, says=says)


def test_owned_values_through_a_package_run(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	_assert_runs_42(_build_consumer(tmp_path, stdlib_package, """
pub fn main() nothrow -> Int {
	val a = klib.shared(Owned(v = [42]));
	val c = klib.cell2(Owned(v = [1]));
	val f = klib.cell2<type core.Callback1<&Int, Int>>(core.callback1(|n: &Int| nothrow => { return *n; }));
	if klib.hide(Owned(v = [1])) != 42 or c.n != 42 or f.n != 42 { return 1; }
	return a.get().v[0];
}
"""))


@pytest.mark.parametrize("bad", [
	"struct Unused { a: core.Arc<Optional<&Int>> }",
	"variant Unused { One(a: core.Arc<Optional<&Int>>), Two }",
	"struct Unused<T> { a: core.Arc<Optional<&Int>>, t: T }",
	"interface Unused { fn get(self: &Self) nothrow -> core.Arc<Optional<&Int>>; }",
	"fn unused(p: &Int) nothrow -> Int { val a = core.arc(Optional<&Int>::Some(p)); return 1; }",
])
def test_package_with_a_reference_in_an_arc_is_not_written(stdlib_package: "StdlibPackage", tmp_path: Path, bad: str) -> None:
	source = "module klib;\nimport std.core as core;\nexport { nothing };\n" + bad + "\npub fn nothing(n: Int) nothrow -> Int { return n; }\n"
	rc, diags, pkg = _emit_lib(tmp_path, _std_args(tmp_path, stdlib_package), source)
	assert rc != 0
	assert [(d["code"], d["line"]) for d in diags] == [(CODE, 4)], diags
	assert "'Arc<Optional<&Int>>' cannot hold a reference: Optional<&Int> -> &Int." in diags[0]["message"], diags
	assert not pkg.exists()
