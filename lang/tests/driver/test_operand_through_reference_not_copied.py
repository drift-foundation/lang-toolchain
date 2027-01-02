# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A call operand or constructor field read by value through a reference never duplicates a value that is neither Copy
nor ConstShare (spec §1.3, §4.1).

`eat(h.res)` and `Optional::Some(h.res)` with `h: &Holder` had no check: the callee (or the new value) destroyed the
field, and its owner destroyed it again.  `std.log` did it with the sink of a `LoggerConfigBuilder`; its `build` and that
of `ExecutorPolicyBuilder` consume the builder now.  A field that holds a `&mut T` was duplicated in the same
places, which gave two holders of one exclusive reference.

The e2e case is the compile-and-run companion (Checker / Lowering Rule 3): every accepted way to use a field behind a
reference as an operand, each value destroyed once.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main

ROOT = Path(__file__).resolve().parents[3]
E2E = ROOT / "lang" / "tests" / "codegen" / "e2e"

_PRE = """module main;
import std.core as core;
import std.mem as mem;
pub struct Res { pub n: Int }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { } }
implement Res { pub fn consume(self: Res) nothrow -> Int { return self.n; } pub fn peek(self: &Res) nothrow -> Int { return self.n; } }
pub struct Tag { pub label: String, pub n: Int }
implement core.Copy for Tag {}
pub interface Eater { fn take(self: &Self, r: Res) nothrow -> Int; }
pub struct Holder { pub res: Res, pub items: Array<Res>, pub ints: Array<Int>, pub text: String, pub tag: Tag, pub shared: core.ConstArc<Int>, pub counted: core.Arc<Int>, pub opt: Optional<Res>, pub face: Eater }
pub struct Outer { pub h: Holder, pub hs: Array<Holder> }
pub struct RefBox { pub h: &Holder }
pub struct One { pub res: Res }
pub struct Gen<T> { pub v: T }
pub variant Slot { Full(res: Res, n: Int), Empty }
fn eat(r: Res) nothrow -> Int { return r.n; }
fn eat_ints(r: Array<Int>) nothrow -> Int { return r.len; }
fn eat_counted(r: core.Arc<Int>) nothrow -> Int { return 1; }
fn eat_shared(r: core.ConstArc<Int>) nothrow -> Int { return 1; }
fn eat_text(r: String) nothrow -> Int { return 1; }
fn eat_tag(r: Tag) nothrow -> Int { return 1; }
fn eat_opt(r: Optional<Res>) nothrow -> Int { return 1; }
fn eat_face(r: Eater) nothrow -> Int { return 1; }
fn eat_any<T>(var r: T) nothrow -> Int { return 1; }
fn look(r: &Res) nothrow -> Int { return r.n; }
fn get(h: &Holder) nothrow -> &Holder { return h; }
fn same<T>(r: &T) nothrow -> &T { return r; }
fn same_mut(r: &mut Res) nothrow -> &mut Res { return &mut *r; }
pub interface Keeper { fn keep(self: &Self, s: String, t: Tag) nothrow -> Int; fn see(self: &Self, r: &Res) nothrow -> Int; }
pub struct Refs { pub r: &Res, pub rs: Array<&Res>, pub t: &Tag, pub s: &core.ConstArc<Int> }
"""


_MOVE_OF_A_PLACE = ("E_USE_AFTER_MOVE", "move of a projected place is not supported in v1; move a local/param or use swap/replace")


def _compile(tmp_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe", "--stdlib-root", str(ROOT / "stdlib"), *args, "--entry", "main::main", "-o", str(tmp_path / "bin")],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


def _errors(tmp_path: Path, capsys: pytest.CaptureFixture[str], functions: list[str], pre: str = _PRE) -> list[tuple[int, str, str]]:
	"""(index into `functions`, code, message) of each error; every function is one line."""
	src = tmp_path / "main.drift"
	src.write_text(pre + "\n".join(functions) + "\npub fn main() nothrow -> Int { return 0; }\n", encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	out = capsys.readouterr().out
	errors = [d for d in (json.loads(out) if out.strip() else {}).get("diagnostics", []) if d["severity"] == "error"]
	assert (rc != 0) == bool(errors), (rc, errors)
	first = pre.count("\n") + 1
	return [((d["line"] or 0) - first, d["code"], d["message"]) for d in errors]


def _message(place: str, ty: str = "Res") -> str:
	return f"cannot copy field '{place}' through a reference: type '{ty}' is not Copy (borrow it with &{place}, or take the field through a &mut with std.mem.replace({place}, <new value>))"


def test_operand_read_through_a_reference_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""One error per read, whatever the call is and wherever it stands."""
	sites = [
		("fn f0(h: &Holder) nothrow -> Int { return eat(h.res); }", _message("h.res")),
		("fn f1(h: &mut Holder) nothrow -> Int { return eat(h.res); }", _message("h.res")),
		("fn f2(h: &Holder) nothrow -> Int { val q = Optional::Some(h.res); return 1; }", _message("h.res")),
		("fn f3(h: &Holder) nothrow -> Int { val q = One(res = h.res); return 1; }", _message("h.res")),
		("fn f4(h: &Holder) nothrow -> Int { val q = One(h.res); return 1; }", _message("h.res")),
		("fn f5(h: &Holder) nothrow -> Int { val q = Slot::Full(n = 1, res = h.res); return 1; }", _message("h.res")),
		("fn f6(h: &Holder) nothrow -> Int { val q = Gen(v = h.res); return 1; }", _message("h.res")),
		("fn f7(o: &Outer) nothrow -> Int { return eat(o.h.res); }", _message("o.h.res")),
		("fn f8(h: &Holder) nothrow -> Int { return eat((*h).res); }", _message("(*h).res")),
		("fn f9(b: RefBox) nothrow -> Int { return eat(b.h.res); }", _message("b.h.res")),
		("fn f10(h: &Holder) nothrow -> Int { return eat_any(h.res); }", _message("h.res")),
		("fn f11(h: &Holder) nothrow -> Int { return eat_any<type Res>(h.res); }", _message("h.res")),
		("fn f12(h: &Holder) nothrow -> Int { var xs: Array<Res> = []; xs.push(h.res); return 1; }", _message("h.res")),
		("fn f13(h: &Holder) nothrow -> Int { var x = Res(n = 1); val old = mem.replace(x, h.res); return 1; }", _message("h.res")),
		("fn f14(h: &Holder, e: &Eater) nothrow -> Int { return e.take(h.res); }", _message("h.res")),
		("fn f15(h: &Holder) nothrow -> Int { val f: Fn(Res) nothrow -> Int = eat; return f(h.res); }", _message("h.res")),
		("fn f16(h: &Holder) nothrow -> Int { return (| | nothrow => { return eat(h.res); })(); }", _message("h.res")),
		("fn f17(h: &Holder) nothrow -> Int { return 1 + look(One(res = h.res).res); }", _message("h.res")),
		("fn f18(h: &Holder) nothrow -> Int { return eat_ints(h.ints); }", _message("h.ints", "Array<Int>")),
		("fn f19(h: &Holder) nothrow -> Int { return eat_counted(h.counted); }", _message("h.counted", "std.core.arc.Arc<Int>")),
		("fn f20(h: &Holder) nothrow -> Int { return eat_opt(h.opt); }", _message("h.opt", "Optional<Res>")),
		("fn f21(h: &Holder) nothrow -> Int { return eat_face(h.face); }", _message("h.face", "Eater")),
		("fn f22(o: &Outer) nothrow -> Int { return eat(o.hs[0].res); }", _message("o.hs[..].res")),
		("fn f23(h: &Holder) nothrow -> Int { return eat(get(h).res); }", "cannot copy field 'res' through a reference: type 'Res' is not Copy (borrow it with & instead)"),
	]
	errors = _errors(tmp_path, capsys, [line for line, _message in sites])
	assert errors == [(i, "E_FIELD_COPY_THROUGH_REF", message) for i, (_line, message) in enumerate(sites)]


_REF_PRE = """module main;
import std.core as core;
use trait main.Take;
use trait main.Go;
pub struct Cell { pub n: Int }
pub struct Link { pub r: &mut Cell }
pub struct Ro { pub r: &Cell }
pub struct Deep { pub l: Link, pub ls: Array<Link> }
pub struct Gen<T> { pub v: T }
pub variant Slot { Full(r: &mut Cell, n: Int), Empty }
implement<T> Gen<T> { pub fn put(self: &Gen<T>, v: T) nothrow -> Int { return 1; } pub fn both<U>(self: &Gen<T>, u: U) nothrow -> Int { return 1; } }
implement Cell { pub fn bump(self: &mut Cell) nothrow -> Int { self.n = self.n + 1; return self.n; } }
pub trait Take<V> { fn take(self: &Self, v: V) nothrow -> Int; }
implement Take<&mut Cell> for Ro { pub fn take(self: &Ro, v: &mut Cell) nothrow -> Int { return v.n; } }
pub interface Keep<T> { fn keep(self: &Self, v: T) nothrow -> Int; fn edit(self: &Self, c: &mut Cell) nothrow -> Int; }
pub trait Go { fn go(self: Self) nothrow -> Int; }
implement Go for &mut Cell { pub fn go(self: &mut Cell) nothrow -> Int { return self.n; } }
fn eat_any<T>(var x: T) nothrow -> Int { return 1; }
fn eat_self<T>(var self: T) nothrow -> Int { return 1; }
fn edit_self(self: &mut Cell) nothrow -> Int { return self.n; }
fn edit_self_any<T>(self: &mut T) nothrow -> Int { return 1; }
fn edit(c: &mut Cell) nothrow -> Int { c.n = c.n + 1; return c.n; }
fn edit_any<T>(c: &mut T) nothrow -> Int { return 1; }
fn look(c: &Cell) nothrow -> Int { return c.n; }
"""


def test_exclusive_reference_in_a_field_is_not_duplicated(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""A `&mut T` field is not Copy either.  A constructor field, an array element and a parameter that is a bare type
	variable take the reference itself (spec §3.6), so the source and the new holder would both have it.  The name of the
	parameter does not matter, and a method of a trait implementation is called by what the trait declares."""
	def through(place: str, reborrow: str = "&mut ") -> tuple[str, str]:
		return "E_FIELD_COPY_THROUGH_REF", f"cannot copy field '{place}' through a reference: type 'RefMut<Cell>' is not Copy (reborrow it with {reborrow}*{place})"
	owned = ("E_OWNED_FIELD_COPY", "cannot copy field 'h.r': type 'RefMut<Cell>' is not Copy (reborrow it with &mut *h.r, or move the whole struct)")
	sites = [
		("fn f0(h: &mut Link) nothrow -> Int { val a = Link(r = h.r); return a.r.n; }", through("h.r")),
		("fn f1(h: &mut Link) nothrow -> Int { val a = Link(h.r); return a.r.n; }", through("h.r")),
		("fn f2(h: &mut Link) nothrow -> Int { val a = Optional::Some(h.r); return 1; }", through("h.r")),
		("fn f3(d: &mut Deep) nothrow -> Int { val a = Slot::Full(n = 1, r = d.l.r); return 1; }", through("d.l.r")),
		("fn f4(d: &mut Deep) nothrow -> Int { val a = Link(r = d.ls[0].r); return 1; }", through("d.ls[..].r")),
		("fn f5(h: &mut Link) nothrow -> Int { return eat_any<type &mut Cell>(h.r); }", through("h.r")),
		("fn f6(h: &mut Link) nothrow -> Int { return eat_any(h.r); }", through("h.r")),
		("fn f7(h: &mut Link, g: &Gen<&mut Cell>) nothrow -> Int { return g.put(h.r); }", through("h.r")),
		("fn f8(h: &mut Link, g: &Gen<Int>) nothrow -> Int { return g.both<type &mut Cell>(h.r); }", through("h.r")),
		("fn f9<T>(t: &T, h: &mut Link) nothrow -> Int require T is Take<&mut Cell> { return t.take(h.r); }", through("h.r")),
		("fn f10(t: &Ro, h: &mut Link) nothrow -> Int { return Take::take(t, h.r); }", through("h.r")),
		("fn f11(k: &Keep<&mut Cell>, h: &mut Link) nothrow -> Int { return k.keep(h.r); }", through("h.r")),
		("fn f12(k: &core.Callback1<&mut Cell, Int>, h: &mut Link) nothrow -> Int { return k.call(h.r); }", through("h.r")),
		("fn f13(h: &mut Link, var xs: Array<&mut Cell>) nothrow -> Int { xs.push(h.r); return 1; }", through("h.r")),
		("fn f14(h: &mut Link, var xs: Array<&mut Cell>) nothrow -> Int { xs.insert(0, h.r); return 1; }", through("h.r")),
		("fn f15(h: &mut Link, var xs: Array<&mut Cell>) nothrow -> Int { xs.set(0, h.r); return 1; }", through("h.r")),
		("fn f16(h: &mut Link) nothrow -> Int { return (| | nothrow => { val a = Link(r = h.r); return a.r.n; })(); }", through("h.r")),
		("fn f17(h: &Link) nothrow -> Int { val a = Link(r = h.r); return a.r.n; }", through("h.r", "&")),
		("fn f18(h: Link) nothrow -> Int { val a = Link(r = h.r); return a.r.n; }", owned),
		("fn f19(h: Link) nothrow -> Int { return eat_any(h.r); }", owned),
		("fn f20(rr: &mut &mut Cell) nothrow -> Int { val a = Link(r = *rr); return a.r.n; }", _MOVE_OF_A_PLACE),
		("fn f21(h: &mut Link) nothrow -> Int { return eat_self<type &mut Cell>(h.r); }", through("h.r")),
		("fn f22(h: &mut Link) nothrow -> Int { return eat_self(h.r); }", through("h.r")),
		("fn f23(t: &Ro, h: &mut Link) nothrow -> Int { return t.take(h.r); }", through("h.r")),
		("fn f24(h: &mut Link) nothrow -> Int { return h.r.go(); }", through("h.r")),
		("fn f25(h: &mut Link) nothrow -> Int { val a = Link(r = (*h).r); return a.r.n; }", through("(*h).r")),
		("fn f26(h: &Link) nothrow -> Int { val a = Link(r = (*h).r); return a.r.n; }", through("(*h).r", "&")),
		("fn f27(h: & &mut Link) nothrow -> Int { val a = Link(r = (**h).r); return a.r.n; }", through("(*(*h)).r", "&")),
		("fn f28(xs: &mut Array<&mut Cell>) nothrow -> Int { val a = Link(r = xs[0]); return a.r.n; }", (None, "cannot copy value of type 'RefMut<Cell>' (use move <expr>)")),
	]
	errors = _errors(tmp_path, capsys, [line for line, _expected in sites], pre=_REF_PRE)
	assert [(i, code if expected[0] else None, message) for (i, code, message), (_line, expected) in zip(errors, sites, strict=True)] == [(i, *expected) for i, (_line, expected) in enumerate(sites)]


def test_exclusive_reference_in_a_field_is_reborrowed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""A parameter declared `&mut T` / `&T` reborrows the field, an explicit reborrow makes a new reference, and a `&T`
	field is Copy."""
	assert _errors(tmp_path, capsys, [
		"fn f0(h: &mut Link) nothrow -> Int { return edit(h.r) + edit(h.r) + look(h.r) + edit_any(h.r) + h.r.bump(); }",
		"fn f1(h: Link) nothrow -> Int { return edit(h.r) + look(h.r) + h.r.bump(); }",
		"fn f2(k: &Keep<Int>, h: &mut Link) nothrow -> Int { return k.edit(h.r); }",
		"fn f3(h: &mut Link) nothrow -> Int { val f: Fn(&mut Cell) nothrow -> Int = edit; return f(h.r); }",
		"fn f4(h: &mut Link) nothrow -> Int { return (|c: &mut Cell| nothrow => { return edit(c); })(h.r); }",
		"fn f5(var c: Cell) nothrow -> Int { val a = Link(r = &mut c); return edit(a.r); }",
		"fn f6(h: &mut Link) nothrow -> Int { val a = Link(r = &mut *h.r); return edit(a.r); }",
		"fn f7(h: &mut Link) nothrow -> Int { val a = Optional::Some(&mut *h.r); return 1; }",
		"fn f8(h: &mut Link) nothrow -> Int { return eat_any(&mut *h.r); }",
		"fn f9(h: &mut Link) nothrow -> Link { return Link(r = &mut *h.r); }",
		"fn f10(h: Link) nothrow -> Link { val r = &mut *h.r; return Link(r = r); }",
		"fn f11(h: &Ro) nothrow -> Int { val a = Ro(r = h.r); val b = Optional::Some(h.r); return a.r.n + eat_any(h.r) + eat_any<type &Cell>(h.r); }",
		"fn f12(h: &Link) nothrow -> Int { val a = Ro(r = &*h.r); return a.r.n; }",
		"fn f13(rr: &mut &mut Cell) nothrow -> Int { val a = Link(r = &mut **rr); return a.r.n; }",
		"fn f14(h: &mut Link) nothrow -> Int { return edit_self(h.r) + edit_self_any(h.r) + eat_self(&mut *h.r); }",
		"fn f15(t: &Ro, h: &mut Link) nothrow -> Int { return t.take(&mut *h.r); }",
		"fn f16(t: &Ro, h: &mut Link) nothrow -> Int { return Take::take(t, &mut *h.r); }",
		"fn f17(t: &Ro, var c: Cell) nothrow -> Int { val a = t.take(c); val b = t.take(&mut c); return a + b; }",
		"fn f18(h: &mut Link) nothrow -> Int { return (&mut *h.r).go(); }",
		"fn f19(h: &mut Link) nothrow -> Int { val a = Link(r = &mut *(*h).r); return edit(a.r); }",
	], pre=_REF_PRE) == []


def test_reads_that_other_rules_reject_are_reported_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""A by-value receiver, the operand of a stored lambda and an array element have errors of their own.  The element
	read inside a lambda body stopped the compiler with an internal error."""
	general = "cannot copy value of type 'Res' (use move <expr>)"
	errors = _errors(tmp_path, capsys, [
		"fn f0(h: &Holder) nothrow -> Int { return h.res.consume(); }",
		"fn f1(h: &Holder) nothrow -> Int { val f = |r: Res| nothrow => { return 1; }; return f(h.res); }",
		"fn f2(h: &Holder) nothrow -> Int { return eat(h.items[0]); }",
		"fn f3(xs: &Array<Res>) nothrow -> Int { return eat(xs[0]); }",
		"fn f4(h: &Holder) nothrow -> Int { return (| | nothrow => { return eat(h.items[0]); })(); }",
	])
	assert [i for i, _code, _message in errors] == [0, 1, 2, 3, 4], errors
	assert errors[0][1] == "E_CONSUME_THROUGH_BORROWED_PROJECTION"
	assert [message for _i, _code, message in errors[1:]] == [general] * 4


def test_referent_that_the_borrow_checker_cannot_name_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The borrow checker must know the place and its type to reject `f(*r)`.  It has no place for the result of a call and
	no type for `*h.r` with `h: &Refs`, so those operands duplicated the referent."""
	def message(ty: str | None) -> str:
		return _MOVE_OF_A_PLACE[1] if ty is None else f"cannot copy value of type '{ty}' (use move <expr>)"
	sites = [
		("fn f0(h: &Holder) nothrow -> Int { return eat(*same(h.res)); }", "Res"),
		("fn f1(h: &Holder) nothrow -> Int { val q = Optional::Some(*same(h.res)); return 1; }", "Res"),
		("fn f2(h: &Holder) nothrow -> Int { val q = One(res = *same(h.res)); return 1; }", "Res"),
		("fn f3(h: &mut Holder) nothrow -> Int { return eat(*same_mut(h.res)); }", "Res"),
		("fn f4(h: &Holder) nothrow -> Int { return eat_any(*same(h.res)); }", "Res"),
		("fn f5(h: &Holder) nothrow -> Int { return (*same(h.res)).consume(); }", "Res"),
		("fn f6(h: &Holder) nothrow -> Int { return eat_ints(*same(h.ints)); }", "Array<Int>"),
		("fn f7(h: &Holder) nothrow -> Int { return eat_face(*same(h.face)); }", "Eater"),
		("fn f8(r: &Res) nothrow -> Int { return eat(*&*r); }", "Res"),
		("fn f9(h: &Holder) nothrow -> Int { return (| | nothrow => { return eat(*same(h.res)); })(); }", "Res"),
		("fn f10(h: &Refs) nothrow -> Int { return eat(*h.r); }", None),
		("fn f11(h: &Refs) nothrow -> Int { return eat(*h.rs[0]); }", None),
		("fn f12(xs: &Array<&Res>) nothrow -> Int { val q = Optional::Some(*xs[0]); return 1; }", None),
		("fn f13(h: &Refs, var xs: Array<Res>) nothrow -> Int { xs.push(*h.r); return 1; }", None),
		("fn f14(h: &Refs, var x: Res) nothrow -> Int { val old = mem.replace(x, *h.r); return 1; }", None),
	]
	errors = _errors(tmp_path, capsys, [line for line, _ty in sites])
	assert [(i, text) for i, _code, text in errors] == [(i, message(ty)) for i, (_line, ty) in enumerate(sites)]


def test_whole_referent_as_operand_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	errors = _errors(tmp_path, capsys, [
		"fn f0(r: &Res) nothrow -> Int { return eat(*r); }",
		"fn f1(r: &Res) nothrow -> Int { val q = Optional::Some(*r); return 1; }",
		"fn f2(r: &Res) nothrow -> Int { return (| | nothrow => { return eat(*r); })(); }",
		"fn f3(h: Refs) nothrow -> Int { return eat(*h.r); }",
		"fn f4(xs: Array<&Res>) nothrow -> Int { return eat(*xs[0]); }",
		"fn f5(r: & &Res) nothrow -> Int { return eat(**r); }",
		"fn f6(r: &Res) nothrow -> Int { return (*r).consume(); }",
	])
	assert errors == [(i, *_MOVE_OF_A_PLACE) for i in range(7)]


# Every way to hand a value to a call; `@` is the operand.
_BY_VALUE_CALLS = [
	"eat(@)",
	"eat_any(@)",
	"One(@)",
	"One(res = @)",
	"Optional::Some(@)",
	"mem.replace(x, @)",
	"mem.replace(m, @)",
	"(|v: Res| nothrow => { return v.n; })(@)",
	"f(@)",
	"cb.call(@)",
	"e.take(@)",
	"xs.push(@)",
	"xs.insert(0, @)",
	"xs.set(0, @)",
	"o.keep(@)",
	"o.give(@)",
	"Give::give(o, @)",
	"(@).consume()",
]


def test_every_call_judges_its_operands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""`mem.replace`, an immediate lambda, an interface method and the built-in array methods accepted `*r`: the borrow
	checker visits their operands in another way than those of an ordinary call."""
	pre = _PRE.replace("import std.mem as mem;\n", "import std.mem as mem;\nuse trait main.Give;\n") + """pub trait Give<V> { fn give(self: &Self, v: V) nothrow -> Int; }
implement Give<Res> for One { pub fn give(self: &One, v: Res) nothrow -> Int { return v.n; } }
implement One { pub fn keep(self: &One, v: Res) nothrow -> Int { return v.n; } }
"""
	params = "r: &Res, h: &Holder, refs: &Refs, o: &One, e: &Eater, m: &mut Res, var x: Res, var xs: Array<Res>, f: Fn(Res) nothrow -> Int, cb: &core.Callback1<Res, Int>"
	field = ("E_FIELD_COPY_THROUGH_REF", _message("h.res"))
	functions, expected = [], []
	for operand, error in (("*r", _MOVE_OF_A_PLACE), ("*refs.r", _MOVE_OF_A_PLACE), ("h.res", field), ("h.items[0]", (None, "cannot copy value of type 'Res' (use move <expr>)")), ("*same(r)", (None, "cannot copy value of type 'Res' (use move <expr>)"))):
		for call in _BY_VALUE_CALLS:
			if operand in ("h.res", "h.items[0]") and call == "(@).consume()":
				# `E_CONSUME_THROUGH_BORROWED_PROJECTION`, see test_reads_that_other_rules_reject_are_reported_once.
				continue
			expected.append((len(functions), *error))
			functions.append(f"fn f{len(functions)}({params}) nothrow -> Int {{ {call.replace('@', operand)}; return 1; }}")
	errors = _errors(tmp_path, capsys, functions, pre=pre)
	assert [(i, code if code in (_MOVE_OF_A_PLACE[0], field[0]) else None, message) for i, code, message in errors] == expected


def test_operand_that_borrows_duplicates_or_takes_stays_accepted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	assert _errors(tmp_path, capsys, [
		"fn f0(h: &Holder) nothrow -> Int { return eat_text(h.text) + eat_tag(h.tag) + eat_shared(h.shared) + look(h.res) + h.res.peek() + h.ints.len; }",
		"fn f1(h: &Holder) nothrow -> Int { val a = Optional::Some(h.text); val b = Optional::Some(h.tag); val c = Optional::Some(h.shared); val d = Optional::Some(&h.res); return 1; }",
		"fn f2(h: &Holder) nothrow -> Int { return eat_counted(h.counted.clone()) + eat_ints(h.ints.dup()) + eat_any(h.tag) + eat_any(h.ints[0]); }",
		"fn f3(h: &mut Holder) nothrow -> Int { return eat(mem.replace(h.res, Res(n = 9))); }",
		"fn f4(b: RefBox) nothrow -> Int { val c = RefBox(h = b.h); return look(b.h.res); }",
		"fn f5(o: &Outer) nothrow -> Int { return eat_tag(o.hs[0].tag) + look(o.hs[0].res); }",
		"fn f6<T>(g: &Gen<T>) nothrow -> Int { return eat_any(g.v); }",
		"fn f7(g: &Gen<Int>, s: &Gen<String>, c: &Gen<core.ConstArc<Int>>, r: &Gen<&Res>) nothrow -> Int { return f6(g) + f6(s) + f6(c) + f6(r); }",
		"fn f8(h: &Holder) nothrow -> Int { return eat_tag(*same(h.tag)) + eat_text(*same(h.text)) + eat_shared(*same(h.shared)) + look(*same(h.res)) + (*same(h.res)).peek(); }",
		"fn f9(s: &String, i: &Int, c: &core.ConstArc<Int>, t: &Tag, k: &Keeper, var x: String, var y: core.ConstArc<Int>, var xs: Array<Int>) nothrow -> Int { val a = mem.replace(x, *s); val b = mem.replace(y, *c); xs.push(*i); return k.keep(*s, *t) + (|v: String, w: core.ConstArc<Int>, n: Int| nothrow => { return n; })(*s, *c, *i); }",
		"fn f10(r: &Res, k: &Keeper) nothrow -> Int { return k.see(*r) + (|v: &Res| nothrow => { return v.n; })(*r); }",
		"fn f11(h: &Refs) nothrow -> Int { val a = Optional::Some(*h.t); return eat_tag(*h.t) + eat_shared(*h.s) + look(*h.r) + look(h.r); }",
	]) == []


def test_operand_of_a_type_parameter_is_checked_per_instantiation(tmp_path: Path) -> None:
	src = tmp_path / "main.drift"
	src.write_text(_PRE + "fn use_it<T>(g: &Gen<T>) nothrow -> Int { return eat_any(g.v); }\npub fn main() nothrow -> Int { val a = Gen(v = 1); val b = Gen(v = Res(n = 0)); return use_it(a) + use_it(b); }\n", encoding="utf-8")
	res = _compile(tmp_path, [str(src)])
	assert res.returncode == 1 and res.stderr.count(_message("g.v")) == 1, (res.returncode, res.stdout[-1500:], res.stderr[-1500:])
	src.write_text(_PRE + "fn swap_in<T>(r: &T, var x: T) nothrow -> Int { val old = mem.replace(x, *r); return 1; }\npub fn main() nothrow -> Int { val a = 1; val b = Res(n = 0); return swap_in(a, 2) + swap_in(b, Res(n = 1)); }\n", encoding="utf-8")
	res = _compile(tmp_path, [str(src)])
	assert res.returncode == 1 and res.stderr.count(_MOVE_OF_A_PLACE[1]) == 1, (res.returncode, res.stdout[-1500:], res.stderr[-1500:])
	src.write_text(_REF_PRE + "fn use_it<T>(g: &Gen<T>) nothrow -> Int { return eat_any(g.v); }\npub fn main() nothrow -> Int { val c = Cell(n = 0); var d = Cell(n = 0); val a = Gen(v = &c); val b = Gen(v = &mut d); return use_it(a) + use_it(b); }\n", encoding="utf-8")
	res = _compile(tmp_path, [str(src)])
	assert res.returncode == 1 and res.stderr.count("cannot copy field 'g.v' through a reference: type 'RefMut<Cell>' is not Copy (reborrow it with &*g.v)") == 1, (res.returncode, res.stdout[-1500:], res.stderr[-1500:])


_BUILDER_PRE = """module main;
import std.concurrent as conc;
import std.log as log;
"""


def test_config_and_policy_builders_are_consumed_by_build(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	assert _errors(tmp_path, capsys, [
		"fn f0() nothrow -> Int { var b = log.config_builder(); b.min_level(log.Level::Info()).queue_capacity(4); val c = b.build(); val d = log.config_builder().build(); return 1; }",
		"fn f1() nothrow -> Int { var b = conc.executor_policy_builder(); b.max_threads(2).queue_limit(3); val p = b.build(); val q = p; val r = conc.executor_policy_builder().build(); return 1; }",
		"fn f2() nothrow -> Int { var b = conc.executor_policy_builder(); val e = b.max_threads(2).build_executor(); val f = b.build_executor(); val p = b.build(); return 1; }",
	], pre=_BUILDER_PRE) == []
	errors = _errors(tmp_path, capsys, [
		"fn f0() nothrow -> Int { var b = log.config_builder(); val c = b.build(); val d = b.build(); return 1; }",
		"fn f1() nothrow -> Int { var b = conc.executor_policy_builder(); val p = b.build(); val q = b.build(); return 1; }",
	], pre=_BUILDER_PRE)
	assert errors == [(0, "E_USE_AFTER_MOVE", "use after move of 'b'"), (1, "E_USE_AFTER_MOVE", "use after move of 'b'")]
	errors = _errors(tmp_path, capsys, [
		"fn f0(b: &log.LoggerConfigBuilder) nothrow -> Int { val c = b.build(); return 1; }",
		"fn f1() nothrow -> Int { var b = log.config_builder(); val c = b.min_level(log.Level::Info()).build(); return 1; }",
		"fn f2(b: &conc.ExecutorPolicyBuilder) nothrow -> Int { val p = b.build(); return 1; }",
		"fn f3() nothrow -> Int { var b = conc.executor_policy_builder(); val p = b.max_threads(2).build(); return 1; }",
	], pre=_BUILDER_PRE)
	assert [i for i, _code, _message in errors] == [0, 1, 2, 3] and all("no matching method 'build' for receiver Ref" in message for _i, _code, message in errors), errors


_SATURATION = """module main;
import std.concurrent as conc;
import std.console as console;
import std.core as core;
import std.time as time;

fn busy_ms(ms: Int) nothrow -> Int {
	val start = time.now_monotonic();
	var spins = 0;
	while time.elapsed_ms(start) < ms { spins = spins + 1; }
	return spins;
}

// One slot, held by a busy task: a second submission is refused under ReturnBusy and waits under Block.
fn second(ex: conc.Executor) nothrow -> String {
	return match conc.spawn_on(ex, core.callback0(| | => { val _ = busy_ms(300); return 0; })) {
		core.Result::Ok(started) => {
			var held = move started;
			val outcome = match conc.spawn_on(ex, core.callback0(| | => { return 0; })) {
				core.Result::Ok(next) => { var vt = move next; val _ = vt.join(); "waits" },
				core.Result::Err(_) => { "refused" },
			};
			val _ = held.join();
			outcome
		},
		core.Result::Err(_) => { "not started" },
	};
}

fn builder(block: Bool) nothrow -> conc.ExecutorPolicyBuilder {
	var b = conc.executor_policy_builder();
	b.queue_limit(1).timeout(conc.Duration(millis = 20000));
	if block { b.on_saturation(conc.SaturationPolicy::Block()); } else { b.on_saturation(conc.SaturationPolicy::ReturnBusy()); }
	return move b;
}

pub fn main() nothrow -> Int {
	val block = builder(true);
	val busy = builder(false);
	console.println("build_executor: " + second(block.build_executor()) + ", " + second(busy.build_executor()));
	console.println("build: " + second(conc.build_executor(block.build())) + ", " + second(conc.build_executor(busy.build())));
	return 0;
}
"""


def test_policy_builder_keeps_the_saturation_policy(tmp_path: Path) -> None:
	"""`build` moves the policy out of the builder; `build_executor` still borrows the builder and reads it there."""
	src = tmp_path / "main.drift"
	src.write_text(_SATURATION, encoding="utf-8")
	res = _compile(tmp_path, [str(src)])
	assert res.returncode == 0, res.stderr[-1500:]
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, errors="replace", timeout=sanitizer_timeout(60))
	assert (run.returncode, run.stdout) == (0, "build_executor: waits, refused\nbuild: waits, refused\n"), run.stderr[-1500:]


def test_each_value_is_destroyed_once(tmp_path: Path) -> None:
	case = E2E / "operand_through_reference_destroyed_once"
	expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
	res = _compile(tmp_path, [str(case / "main.drift")])
	assert res.returncode == 0, res.stderr[-1500:]
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, errors="replace", timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), run.stderr[-1500:]
