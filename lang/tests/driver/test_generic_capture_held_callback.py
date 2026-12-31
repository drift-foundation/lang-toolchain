# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""What only the per-instance capture check rejects.

A boxed callback that leaves the function that makes it may not capture a
reference (`E_ESCAPE_REF_CAPTURE`). For a generic function this is known only in
an instance, so `_validate_instance_captures` (`lang/driftc/driftc.py`) checks
every instance. Two other rules see part of the same programs and report first:

- the origin analysis (`lang/driftc/stage1/ref_origins.py`) reports a callback
  that is returned or stored past the scope of what it refers to;
- the borrow checker reports a callback written directly as an argument of a
  function that keeps it (`conc.spawn(core.callback0(..))`).

Neither replaces the check. The origin analysis compares scopes. It does not
know that a referent was moved or assigned while a callback still points at it,
nor that the two halves of a channel are one storage. In the cases under
`_UNSOUND` it accepts the program, and without the check the callback is called
with a referent that is freed or replaced. The cases under `_HELD` are valid by its rules and are rejected
because plain code is: such a callback takes no loan of what it refers to, so
the capture is refused wherever the callback is kept.

Each case expects the check's error as the only error. The other rules report
under other codes, so a case that one of them starts to reject fails here.
Instances exist only in a full build, so every case is one.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from lang.tests.driver.test_generic_capture_escape import _DIRECT, _HOLDS, _LIB, _assert_rejected, _assert_runs_42, _build, _build_consumer, _emit_package

_PRELUDE = """\
module main;
import std.core as core;
import std.concurrent as conc;
pub struct Handle { pub tag: Int }
pub struct Hold { pub cb: core.Callback0<Int> }
trait Val { fn v(self: &Self) nothrow -> Int }
pub variant View { Of(a: &Array<Int>) }
implement Val for View { fn v(self: &View) nothrow -> Int { match self { Of(a) => { return (*a)[0]; } } } }
implement Val for Handle { fn v(self: &Handle) nothrow -> Int { return self.tag; } }
fn eat(a: Array<Int>) nothrow -> Int { return a[1]; }
fn keep<T>(x: T) nothrow -> core.Callback0<Int> { return core.callback0(| | captures(move x) nothrow => { return 42; }); }
fn keepv<T>(y: T) nothrow -> core.Callback0<Int> require T is Val { return core.callback0(| | captures(move y) nothrow => { return Val::v(&y); }); }
"""

_SEND = """
fn put<T>(tx: &conc.Sender<core.Callback0<Int> >, w: T) nothrow -> Void require T is Val { val _ = tx.send(core.callback0(| | captures(move w) nothrow => { return Val::v(&w); })); return; }
"""
_SPAWN = """
fn go<T>(w: T) nothrow -> Void require T is Val {
	val cb = core.callback0(| | captures(move w) nothrow => { val _ = conc.sleep(conc.Duration(millis = 5)); return Val::v(&w); });
	val _t = conc.spawn(move cb);
	return;
}
"""
_PUSH = """
fn push<T>(out: &mut Array<core.Callback0<Int> >, w: T) nothrow -> Void { out.push(core.callback0(| | captures(move w) nothrow => { return 42; })); return; }
"""
_ASSIGN_FIELD = """
fn put<T>(out: &mut Hold, w: T) nothrow -> Void { out.cb = core.callback0(| | captures(move w) nothrow => { return 42; }); return; }
"""

# name: (program after the prelude, error text, text at the error, texts at the notes)
_Case = tuple[str, str, str, list[str]]

# Without the check each of these is accepted, and the callback is called with a referent that is freed or replaced.
_UNSOUND: dict[str, _Case] = {
	"referent_moved_while_held": ("""
pub fn main() nothrow -> Int { val h = [42, 1, 2]; val cb = keepv<type View>(View::Of(&h)); val _e = eat(move h); return cb.call(); }
""", _HOLDS, "move y)", ["keepv<type View>"]),
	"referent_assigned_while_held": ("""
pub fn main() nothrow -> Int { var h = [42, 1, 2]; val cb = keepv<type View>(View::Of(&h)); h = [9, 9, 9]; return cb.call(); }
""", _HOLDS, "move y)", ["keepv<type View>"]),
	"sent_through_a_channel": (_SEND + """
pub fn main() nothrow -> Int {
	var halves = conc.channel<type core.Callback0<Int> >();
	var rx = halves.take_receiver();
	if true { val tx = halves.take_sender(); val h = [42, 1, 2]; put<type View>(tx, View::Of(&h)); }
	match rx.recv() { Ok(cb) => { return cb.call(); }, Err(_) => { return 1; } }
}
""", _HOLDS, "move w)", ["put<type View>"]),
	"bound_then_spawned": (_SPAWN + """
fn start() nothrow -> Void { val h = [42, 1, 2]; go<type View>(View::Of(&h)); return; }
pub fn main() nothrow -> Int { start(); val _ = conc.sleep(conc.Duration(millis = 50)); return 42; }
""", _HOLDS, "move w)", ["go<type View>"]),
}

# The referent outlives the callback. The capture is refused as in plain code, whatever keeps the callback and
# however the instance is asked for.
_HELD: dict[str, _Case] = {
	"returned_and_held_by_the_caller": ("""
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val cb = keep<type &Handle>(&h); return cb.call(); }
""", _DIRECT, "move x)", ["keep<type &Handle>"]),
	"mutable_reference": ("""
pub fn main() nothrow -> Int { var h = Handle(tag = 42); val cb = keep<type &mut Handle>(&mut h); return cb.call(); }
""", _DIRECT, "move x)", ["keep<type &mut Handle>"]),
	"callback_with_a_parameter": ("""
fn keep1<T>(w: T) nothrow -> core.Callback1<Int, Int> { return core.callback1(|n: Int| captures(move w) nothrow => { return n; }); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val cb = keep1<type &Handle>(&h); return cb.call(42); }
""", _DIRECT, "move w)", ["keep1<type &Handle>"]),
	"made_from_a_reference_parameter": ("""
fn make(h: &Handle) nothrow -> core.Callback0<Int> { return keep(h); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val cb = make(h); return cb.call(); }
""", _DIRECT, "move x)", ["keep(h)"]),
	"implicit_capture": ("""
fn imp<T>(w: T) nothrow -> core.Callback0<Int> require T is core.Copy { return core.callback0(| | nothrow => { val z = w; return 42; }); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val cb = imp<type &Handle>(&h); return cb.call(); }
""", _DIRECT, "| | nothrow", ["imp<type &Handle>"]),
	"implicit_capture_by_a_match": ("""
fn imp<T>(o: Optional<T>) nothrow -> core.Callback0<Int> { return core.callback0(| | nothrow => { match o { Some(_) => { return 42; }, None => { return 1; } } }); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val cb = imp<type &Handle>(Optional::Some(&h)); return cb.call(); }
""", _HOLDS, "o { Some(_)", ["imp<type &Handle>"]),
	"in_a_struct_field": ("""
fn f<T>(w: T) nothrow -> Int { val s = Hold(cb = core.callback0(| | captures(move w) nothrow => { return 42; })); return s.cb.call(); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return f<type &Handle>(&h); }
""", _DIRECT, "move w)", ["f<type &Handle>"]),
	"in_a_variant_arm": ("""
fn f<T>(w: T) nothrow -> Int {
	val o: Optional<core.Callback0<Int> > = Optional::Some(core.callback0(| | captures(move w) nothrow => { return 42; }));
	match o { Some(cb) => { return cb.call(); }, None => { return 1; } }
}
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return f<type &Handle>(&h); }
""", _DIRECT, "move w)", ["f<type &Handle>"]),
	"assigned_to_a_local": ("""
fn f<T>(w: T) nothrow -> Int { var cb = core.callback0(| | nothrow => { return 1; }); cb = core.callback0(| | captures(move w) nothrow => { return 42; }); return cb.call(); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return f<type &Handle>(&h); }
""", _DIRECT, "move w)", ["f<type &Handle>"]),
	"assigned_through_a_parameter": (_ASSIGN_FIELD + """
pub fn main() nothrow -> Int { val h = Handle(tag = 42); var s = Hold(cb = core.callback0(| | nothrow => { return 1; })); put<type &Handle>(s, &h); return s.cb.call(); }
""", _DIRECT, "move w)", ["put<type &Handle>"]),
	"pushed_through_a_parameter": (_PUSH + """
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	var xs: Array<core.Callback0<Int> > = [];
	push<type &Handle>(xs, &h);
	match xs.pop() { Some(cb) => { return cb.call(); }, None => { return 1; } }
}
""", _DIRECT, "move w)", ["push<type &Handle>"]),
	"captured_by_another_callback": ("""
fn f<T>(w: T) nothrow -> Int {
	val a = core.callback0(| | captures(move w) nothrow => { return 42; });
	val b = core.callback0(| | captures(move a) nothrow => { return a.call(); });
	return b.call();
}
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return f<type &Handle>(&h); }
""", _DIRECT, "move w)", ["f<type &Handle>"]),
	"stored_by_a_method_in_its_receiver": ("""
pub struct Bus<T> { pub cbs: Array<core.Callback0<Int> >, pub seed: Optional<T> }
implement<T> Bus<T> { pub fn on(self: &mut Bus<T>, w: T) nothrow -> Void { self.cbs.push(core.callback0(| | captures(move w) nothrow => { return 42; })); return; } }
pub fn main() nothrow -> Int {
	val h = Handle(tag = 42);
	val none: Array<core.Callback0<Int> > = [];
	val seed: Optional<&Handle> = Optional::None();
	var b = Bus<type &Handle>(cbs = move none, seed = seed);
	b.on(&h);
	match b.cbs.pop() { Some(cb) => { return cb.call(); }, None => { return 1; } }
}
""", _DIRECT, "move w)", ["on(&h)"]),
	# One error for the template, and the calls of both instances (in the order of the calling functions' names).
	"two_instances_through_a_generic_caller": ("""
fn outer<U>(u: U) nothrow -> Int { val cb = keep<type U>(u); return cb.call(); }
fn other() nothrow -> Int { val n = 1; val safe = keep<type Int>(1); val cb = keep<type &Int>(&n); return cb.call() + safe.call(); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return outer<type &Handle>(&h) + other(); }
""", _DIRECT, "move x)", ["keep<type &Int>", "keep<type U>", "outer<type &Handle>"]),
	"function_reference": ("""
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val f: Fn(&Handle) nothrow -> core.Callback0<Int> = keep<type &Handle>; val cb = f(&h); return cb.call(); }
""", _DIRECT, "move x)", ["fn main()"]),
	# The instance is checked because it is made, not because it is called.
	"function_reference_never_called": ("""
pub fn main() nothrow -> Int { val f: Fn(&Handle) nothrow -> core.Callback0<Int> = keep<type &Handle>; return 42; }
""", _DIRECT, "move x)", ["fn main()"]),
	"called_in_a_function_never_called": ("""
fn unused() nothrow -> Int { val h = Handle(tag = 42); val cb = keep<type &Handle>(&h); return cb.call(); }
pub fn main() nothrow -> Int { return 42; }
""", _DIRECT, "move x)", ["keep<type &Handle>"]),
	# An instance first asked for by a lambda body is made late, after the main check.
	"called_in_a_boxed_callback": ("""
pub fn main() nothrow -> Int {
	val f = core.callback0(| | nothrow => { val h = Handle(tag = 42); val cb = keep<type &Handle>(&h); return cb.call(); });
	return f.call();
}
""", _DIRECT, "move x)", ["keep<type &Handle>"]),
}

_CASES = {**_UNSOUND, **_HELD}


@pytest.mark.parametrize("name", sorted(_CASES))
def test_only_the_instance_check_rejects(tmp_path: Path, name: str) -> None:
	body, message, at, notes = _CASES[name]
	source = _PRELUDE + body
	built = _build(tmp_path, source)
	if name == "sent_through_a_channel" and [d["message"] for d in built[1]] == ["cannot store a reference to 'h' in 'tx': 'h' does not live as long as 'tx'"]:
		# The store into the channel's sender is rejected in `main` before the instance is checked.
		assert built[0] != 0 and built[1][0]["line"] == source.splitlines().index(next(l for l in source.splitlines() if "put<type View>(tx" in l)) + 1, built[1]
		return
	_assert_rejected(built, source, message=message, at=at, instantiated_at=notes)


def test_the_same_shapes_with_owned_values_run(tmp_path: Path) -> None:
	"""The ways of keeping a callback used above are fine when it captures owned values."""
	_assert_runs_42(_build(tmp_path, _PRELUDE + _SEND + _SPAWN + _PUSH + _ASSIGN_FIELD.replace("put<T>", "assign<T>") + """
pub fn main() nothrow -> Int {
	val held = keepv<type Handle>(Handle(tag = 42));
	if held.call() != 42 { return 1; }
	go<type Handle>(Handle(tag = 42));
	var xs: Array<core.Callback0<Int> > = [];
	push<type Handle>(xs, Handle(tag = 42));
	match xs.pop() { Some(cb) => { if cb.call() != 42 { return 2; } }, None => { return 3; } }
	var s = Hold(cb = core.callback0(| | nothrow => { return 1; }));
	assign<type Handle>(s, Handle(tag = 42));
	if s.cb.call() != 42 { return 4; }
	var halves = conc.channel<type core.Callback0<Int> >();
	var rx = halves.take_receiver();
	if true { val tx = halves.take_sender(); put<type Handle>(tx, Handle(tag = 42)); }
	match rx.recv() { Ok(cb) => { return cb.call(); }, Err(_) => { return 5; } }
}
"""))


def test_template_from_a_package_held_by_the_consumer_is_rejected(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	"""The error is in the package's source, the note at the consumer's call."""
	rc, diags, out_bin = _build_consumer(tmp_path, stdlib_package, "pub fn main() nothrow -> Int { val h = Handle(tag = 42); val cb = klib.keep<type &Handle>(&h); return cb.call(); }\n")
	assert rc != 0
	assert not out_bin.exists()
	assert [(d["severity"], d["code"]) for d in diags if d["severity"] == "error"] == [("error", "E_ESCAPE_REF_CAPTURE")], diags
	assert [d["severity"] for d in diags] == ["error", "note"], diags
	assert Path(diags[0]["file"]).name == "klib.drift", diags
	assert Path(diags[1]["file"]).name == "main.drift", diags


def test_instance_held_inside_an_emitted_package_is_rejected(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	source = _LIB + "fn bad() nothrow -> Int { val n = 1; val cb = keep<type &Int>(&n); return cb.call(); }\n"
	_assert_rejected(_emit_package(tmp_path, stdlib_package, source), source, instantiated_at=["keep<type &Int>"])
