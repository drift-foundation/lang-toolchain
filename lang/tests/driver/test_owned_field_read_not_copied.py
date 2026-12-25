# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A by-value read of a non-Copy field of an owned value is rejected (spec §1.3, §4.1, §4.13.1).

`val a = h.res` used to copy the field: the checker let the read through, lowering copied it, and `h` still destroyed
its own.  A type with a destructor was destroyed twice; in a ternary branch, a match arm result or a `h.res;` statement
the copy was missing too and the heap was freed twice.  `match h.opt` cleared the field instead, so a later read of the
still usable `h` saw an empty value.

Each negative group shares one compile; a site is one line, matched by its diagnostic's line.  The compile-and-run
companion checks the accepted forms (borrow, Copy field, `mem.replace`, move of the whole struct) destroy each value
exactly once.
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

_PRE = """module main;
import std.core as core;
import std.mem as mem;
pub struct Res { pub n: Int, pub xs: Array<Int> }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { } }
implement Res { pub fn eat(self: Res) nothrow -> Int { return self.n; } }
pub struct Holder { pub res: Res, pub n: Int }
pub struct Outer { pub h: Holder }
pub struct Slot { pub opt: Optional<Res> }
pub struct Bag { pub items: Array<Res> }
pub struct Text { pub names: Array<String> }
pub struct Gen<T> { pub v: T }
fn mk() nothrow -> Holder { return Holder(res = Res(n = 1, xs = [1]), n = 1); }
fn mk_slot() nothrow -> Slot { return Slot(opt = Optional::Some(Res(n = 1, xs = [1]))); }
fn mk_bag() nothrow -> Bag { return Bag(items = mk_items()); }
fn mk_items() nothrow -> Array<Res> { var xs: Array<Res> = []; xs.push(Res(n = 1, xs = [1])); return move xs; }
fn eat(r: Res) nothrow -> Int { return r.n; }
fn any<T>(r: T) nothrow -> Int { return 1; }
pub struct Count { pub n: Int }
implement Count { pub fn get(self: &Count) nothrow -> Int { return self.n; } }
fn wrap(r: Res) nothrow -> Count { return Count(n = r.n); }
pub error Bad { code: Int }
fn eat_or_throw(r: Res) -> Int { if r.n < 0 { throw Bad(code = 1); } return r.n; }
pub interface Eater { fn take(self: &Self, r: Res) nothrow -> Int; }
"""


def _named(place: str, ty: str) -> str:
	return f"cannot copy field '{place}': type '{ty}' is not Copy (borrow it with &{place}, move the whole struct, or take the field with std.mem.replace({place}, <new value>))"


def _temporary(field: str, ty: str) -> str:
	return f"cannot copy field '{field}': type '{ty}' is not Copy (bind the whole value with var first, then borrow its field or take it with std.mem.replace(value.{field}, <new value>))"


_H = _named("h.res", "Res")
_T = _temporary("res", "Res")

# site -> (one-line function, expected message text)
_READS: dict[str, tuple[str, str]] = {
	"let": ("fn a1() nothrow -> Int { val h = mk(); val a = h.res; return a.n; }", _H),
	"let_with_type": ("fn a2() nothrow -> Int { val h = mk(); val a: Res = h.res; return a.n; }", _H),
	"let_no_destructor": ("fn a3(t: Text) nothrow -> Int { val a = t.names; return a.len; }", _named("t.names", "Array<String>")),
	"assignment": ("fn a4() nothrow -> Int { val h = mk(); var a = Res(n = 2, xs = [1]); a = h.res; return a.n; }", _H),
	"field_assignment": ("fn a5() nothrow -> Int { val h = mk(); var g = mk(); g.res = h.res; return g.res.n; }", _H),
	"return": ("fn a6(h: Holder) nothrow -> Res { return h.res; }", _H),
	"ternary_branch": ("fn a7(b: Bool) nothrow -> Int { val h = mk(); val a = b ? h.res : Res(n = 2, xs = [1]); return a.n; }", _H),
	"match_arm_result": ("fn a8(k: Int) nothrow -> Int { val h = mk(); val a = match k { 0 => { h.res }, default => { Res(n = 2, xs = [1]) } }; return a.n; }", _H),
	"ternary_argument": ("fn a9(b: Bool) nothrow -> Int { val h = mk(); return eat(b ? h.res : Res(n = 2, xs = [1])); }", _H),
	"statement": ("fn a10() nothrow -> Int { val h = mk(); h.res; return 1; }", _H),
	"nested_field": ("fn a11() nothrow -> Int { val o = Outer(h = mk()); val a = o.h.res; return a.n; }", _named("o.h.res", "Res")),
	"field_of_array_element": ("fn a12(var xs: Array<Holder>) nothrow -> Int { val a = xs[0].res; return a.n; }", _named("xs[..].res", "Res")),
	"immediate_lambda": ("fn a13() nothrow -> Int { val h = mk(); return (| | nothrow => { val a = h.res; return a.n; })(); }", _H),
	"boxed_lambda": ("fn a14() nothrow -> Int { val h = mk(); val cb = core.callback0(| | captures(move h) nothrow => { val a = h.res; return a.n; }); return cb.call(); }", _H),
	"match_scrutinee": ("fn a15() nothrow -> Int { val s = mk_slot(); return match s.opt { Some(r) => { r.n }, None => { 0 } }; }", _named("s.opt", "Optional<Res>")),
	"match_arm_binder": ("fn a16() nothrow -> Int { match Optional::Some(mk()) { Some(h) => { val a = h.res; return a.n; }, None => { return 0; } } }", _H),
	"for_over_field_of_temporary": ("fn a17() nothrow -> Int { var s = 0; for r in mk_bag().items { s = s + r.n; } return s; }", _temporary("items", "Array<Res>")),
	"temporary": ("fn a18() nothrow -> Int { val a = mk().res; return a.n; }", _T),
	"temporary_scrutinee": ("fn a19() nothrow -> Int { return match mk_slot().opt { Some(r) => { r.n }, None => { 0 } }; }", _temporary("opt", "Optional<Res>")),
	"temporary_argument": ("fn a20() nothrow -> Int { return eat(mk().res); }", _T),
	"temporary_constructor_argument": ("fn a21() nothrow -> Int { val g = Holder(res = mk().res, n = 2); return g.n; }", _T),
	"temporary_receiver": ("fn a22() nothrow -> Int { return mk().res.eat(); }", _T),
	"temporary_push": ("fn a23() nothrow -> Int { var xs = mk_items(); xs.push(mk().res); return xs.len; }", _T),
	"temporary_replacement": ("fn a24() nothrow -> Int { var g = mk(); val o = mem.replace(g.res, mk().res); return o.n; }", _T),
}

# By-value call operands: judged once the call is resolved, wherever the call sits.
_OPERANDS: dict[str, tuple[str, str]] = {
	"argument": ("fn b1() nothrow -> Int { val h = mk(); return eat(h.res); }", _H),
	"generic_argument": ("fn b2() nothrow -> Int { val h = mk(); return any<type Res>(h.res); }", _H),
	"function_value_argument": ("fn b3() nothrow -> Int { val h = mk(); val f = eat; return f(h.res); }", _H),
	"interface_method_argument": ("fn b4(e: &Eater) nothrow -> Int { val h = mk(); return e.take(h.res); }", _H),
	"constructor_argument": ("fn b5() nothrow -> Int { val h = mk(); val g = Holder(n = 2, res = h.res); return g.n; }", _H),
	"variant_argument": ("fn b6() nothrow -> Int { val h = mk(); val o = Optional::Some(h.res); return 1; }", _H),
	"receiver": ("fn b7() nothrow -> Int { val h = mk(); return h.res.eat(); }", _H),
	"push": ("fn b8() nothrow -> Int { val h = mk(); var xs = mk_items(); xs.push(h.res); return xs.len; }", _H),
	"insert": ("fn b9() nothrow -> Int { val h = mk(); var xs = mk_items(); xs.insert(0, h.res); return xs.len; }", _H),
	"set": ("fn b10() nothrow -> Int { val h = mk(); var xs = mk_items(); xs.set(0, h.res); return xs.len; }", _H),
	"replacement": ("fn b11() nothrow -> Int { val h = mk(); var g = mk(); val o = mem.replace(g.res, h.res); return o.n; }", _H),
	"lambda_argument": ("fn b12() nothrow -> Int { val h = mk(); return (|r: Res| nothrow => { return r.n; })(h.res); }", _H),
	# Inside a lambda body, which the borrow checker does not enter.
	"immediate_lambda_argument": ("fn c1() nothrow -> Int { val h = mk(); return (| | nothrow => { return eat(h.res); })(); }", _H),
	"immediate_lambda_push": ("fn c2() nothrow -> Int { val h = mk(); return (| | nothrow => { var xs = mk_items(); xs.push(h.res); return xs.len; })(); }", _H),
	"immediate_lambda_constructor": ("fn c3() nothrow -> Int { val h = mk(); return (| | nothrow => { val g = Holder(res = h.res, n = 2); return g.n; })(); }", _H),
	"immediate_lambda_receiver": ("fn c4() nothrow -> Int { val h = mk(); return (| | nothrow => { return h.res.eat(); })(); }", _H),
	"boxed_lambda_argument": ("fn c5() nothrow -> Int { val h = mk(); val cb = core.callback0(| | captures(move h) nothrow => { return eat(h.res); }); return cb.call(); }", _H),
	"boxed_lambda_push": ("fn c6() nothrow -> Int { val h = mk(); val cb = core.callback0(| | captures(move h) nothrow => { var xs = mk_items(); xs.push(h.res); return xs.len; }); return cb.call(); }", _H),
	"boxed_lambda_constructor": ("fn c7() nothrow -> Int { val h = mk(); val cb = core.callback0(| | captures(move h) nothrow => { val g = Holder(res = h.res, n = 2); return g.n; }); return cb.call(); }", _H),
	"immediate_lambda_argument_borrow_capture": ("fn c9() nothrow -> Int { val h = mk(); return (| | captures(&h) nothrow => { return eat(h.res); })(); }", _H),
	"boxed_lambda_argument_no_captures": ("fn c10() nothrow -> Int { val h = mk(); val cb = core.callback0(| | nothrow => { return eat(h.res); }); return cb.call(); }", _H),
	"nested_lambda_argument": ("fn c11() nothrow -> Int { val h = mk(); return (| | nothrow => { return (| | nothrow => { return eat(h.res); })(); })(); }", _H),
	"stored_lambda_argument": ("fn c8() nothrow -> Int { val f = | | nothrow => { val h = mk(); return eat(h.res); }; return f(); }", _H),
	# Nested in another expression.
	"under_projection": ("fn d1() nothrow -> Int { val h = mk(); return wrap(h.res).n; }", _H),
	"under_method_chain": ("fn d10() nothrow -> Int { val h = mk(); return wrap(h.res).get(); }", _H),
	"under_catch_arm": ("fn d11() nothrow -> Int { val h = mk(); return try eat_or_throw(Res(n = 1, xs = [1])) catch { eat(h.res) }; }", _H),
	"under_argument": ("fn d12() nothrow -> Int { val h = mk(); return eat(Res(n = eat(h.res), xs = [1])); }", _H),
	"under_condition": ("fn d13() nothrow -> Int { val h = mk(); if eat(h.res) == 1 { return 1; } return 2; }", _H),
	"under_ternary": ("fn d14(b: Bool) nothrow -> Int { val h = mk(); return b ? eat(h.res) : 0; }", _H),
	"under_match_scrutinee": ("fn d15() nothrow -> Int { val h = mk(); return match eat(h.res) { 1 => { 1 }, default => { 0 } }; }", _H),
	"temporary_under_method_chain": ("fn d16() nothrow -> Int { return wrap(mk().res).get(); }", _T),
	"under_try": ("fn d2() nothrow -> Int { val h = mk(); return try eat_or_throw(h.res) catch { 0 }; }", _H),
	"under_cast": ("fn d3() nothrow -> Int { val h = mk(); return cast<Int>(eat(h.res)); }", _H),
	"under_index": ("fn d4() nothrow -> Int { val h = mk(); val a = [5, 6]; return a[eat(h.res)]; }", _H),
	"under_throw": ("fn d5() -> Int { val h = mk(); throw Bad(code = eat(h.res)); }", _H),
	"under_augmented_assignment": ("fn d6() nothrow -> Int { val h = mk(); var u = 1; u += eat(h.res); return u; }", _H),
	"under_assert": ("fn d7() nothrow -> Int { val h = mk(); assert(eat(h.res) == 1); return 1; }", _H),
	"temporary_under_projection": ("fn d8() nothrow -> Int { return wrap(mk().res).n; }", _T),
	"temporary_under_try": ("fn d9() nothrow -> Int { return try eat_or_throw(mk().res) catch { 0 }; }", _T),
}


def _diagnostics(tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str, *flags: str) -> tuple[int, list[dict]]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), *flags, str(src), "--json"])
	out = capsys.readouterr().out
	payload = json.loads(out) if out.strip() else {}
	return rc, payload.get("diagnostics", [])


@pytest.mark.parametrize("sites", [pytest.param(_READS, id="reads"), pytest.param(_OPERANDS, id="operands")])
def test_by_value_read_of_a_non_copy_field_is_rejected_at_every_site(tmp_path: Path, capsys: pytest.CaptureFixture[str], sites: dict[str, tuple[str, str]]) -> None:
	lines = _PRE.splitlines()
	site_by_line: dict[int, str] = {}
	for site, (code, _msg) in sites.items():
		lines.append(code)
		site_by_line[len(lines)] = site
	lines.append("pub fn main() nothrow -> Int { return 0; }")
	rc, diags = _diagnostics(tmp_path, capsys, "\n".join(lines) + "\n", "--test-build-only")
	errs = [d for d in diags if d["severity"] == "error"]
	assert rc != 0, "every site copies a non-Copy field; the program must be rejected"
	by_site: dict[str, list[dict]] = {site: [] for site in sites}
	stray: list[dict] = []
	for err in errs:
		site = site_by_line.get(err.get("line"))
		if site is None:
			stray.append(err)
		else:
			by_site[site].append(err)
	wrong = {site: by_site[site] for site, (_code, msg) in sites.items() if not any(msg in e["message"] and e["phase"] == "typecheck" for e in by_site[site])}
	assert not wrong, f"sites without the expected diagnostic (site -> errors): {wrong}"
	assert not stray, f"errors outside the sites: {stray}"


def test_operand_inside_an_f_string_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""Apart from the others: a diagnostic inside an f-string hole is located relative to the hole, not the file."""
	body = 'val h = mk(); val s = f"{eat(h.res)}{eat(mk().res)}"; return s.byte_length();'
	rc, diags = _diagnostics(tmp_path, capsys, _PRE + f"pub fn main() nothrow -> Int {{ {body} }}\n", "--test-build-only")
	assert rc != 0
	assert {d["message"] for d in diags if d["severity"] == "error"} == {_H, _T}, diags


def test_generic_field_read_is_checked_per_instantiation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""`h.v` of type `T` is undecided in the template: a Copy instantiation is accepted, a non-Copy one is rejected."""
	template = _PRE + "fn take<T>(h: Gen<T>) nothrow -> T { return h.v; }\n"
	emit = ("--emit-ir", str(tmp_path / "out.ll"))
	rc, errs = _diagnostics(tmp_path, capsys, template + "pub fn main() nothrow -> Int { return take<type Int>(Gen(v = 3)); }\n", *emit)
	assert (rc, errs) == (0, [])
	rc, errs = _diagnostics(tmp_path, capsys, template + "pub fn main() nothrow -> Int { return take<type Res>(Gen(v = Res(n = 1, xs = [1]))).n; }\n", *emit)
	assert rc != 0
	assert any(_named("h.v", "Res") in e["message"] for e in errs), errs


def test_accepted_field_uses_destroy_each_value_once(tmp_path: Path) -> None:
	"""Compile-and-run companion over the e2e fixture, so the accepted forms are proven to lower and execute."""
	case = ROOT / "lang" / "tests" / "codegen" / "e2e" / "owned_field_read_destroyed_once"
	expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(case / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), run.stderr
