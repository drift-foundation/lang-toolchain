# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A by-value read through a reference never duplicates a value that is neither Copy nor ConstShare (spec §4.1, §4.4).

`copy r` with `r: &T` duplicates the `T`, but the check looked at `&T`, which is always Copy: a type with a destructor
was destroyed by the reader and again by its owner, and an `Array` was deep-copied.  `match *r` and `match h.slot`
through `h: &Holder` had no check: the match consumed a second value, whatever its arms bound (§10.4, §11.5).

The e2e case is the compile-and-run companion (Checker / Lowering Rule 3): every accepted way to read through a
reference, each value destroyed once.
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
pub struct Res { pub n: Int }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { } }
pub struct RefBox { pub r: &Res }
pub struct Tag { pub label: String, pub n: Int }
implement core.Copy for Tag {}
pub variant Slot { Full(res: Res, n: Int), Empty }
pub struct Holder { pub slot: Slot, pub slots: Array<Slot> }
pub variant Shared { Has(c: core.ConstArc<Int>), Nothing }
pub struct Outer { pub h: Holder }
pub struct Pair<T> { pub a: T, pub b: T }
implement<T> core.Copy for Pair<T> require T is core.Copy {}
pub interface Named { fn id(self: &Self) nothrow -> Int; }
"""


def _compile(tmp_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe", "--stdlib-root", str(ROOT / "stdlib"), *args, "--entry", "main::main", "-o", str(tmp_path / "bin")],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


def _errors(tmp_path: Path, capsys: pytest.CaptureFixture[str], functions: list[str]) -> list[tuple[int, str]]:
	"""(index into `functions`, message) of each error; every function is one line."""
	src = tmp_path / "main.drift"
	src.write_text(_PRE + "\n".join(functions) + "\npub fn main() nothrow -> Int { return 0; }\n", encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	out = capsys.readouterr().out
	errors = [d for d in (json.loads(out) if out.strip() else {}).get("diagnostics", []) if d["severity"] == "error"]
	assert (rc != 0) == bool(errors), (rc, errors)
	first = _PRE.count("\n") + 1
	return [(d["line"] - first, d["message"]) for d in errors]


def _not_copy(ty: str) -> str:
	return f"cannot copy value of type '{ty}': type is not Copy"


def test_copy_of_a_reference_checks_the_value_it_duplicates(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	sites = [
		("fn f0(r: &Res) nothrow -> Int { val b = copy r; return 0; }", "Res"),
		("fn f1(r: &mut Res) nothrow -> Int { val b = copy r; return 0; }", "Res"),
		("fn f2(r: &Array<Int>) nothrow -> Int { val b = copy r; return 0; }", "Array<Int>"),
		("fn f3(r: &core.Arc<Int>) nothrow -> Int { val b = copy r; return 0; }", "std.core.arc.Arc<Int>"),
		("fn f4(r: &Optional<Res>) nothrow -> Int { val b = copy r; return 0; }", "Optional<Res>"),
		("fn f5(r: &Named) nothrow -> Int { val b = copy r; return 0; }", "Named"),
		("fn f6(b: RefBox) nothrow -> Int { val c = copy b.r; return 0; }", "Res"),
		("fn f7(r: &Res) nothrow -> Int { return (| | nothrow => { val b = copy r; return 0; })(); }", "Res"),
	]
	errors = _errors(tmp_path, capsys, [line for line, _ty in sites])
	assert errors == [(i, _not_copy(ty)) for i, (_line, ty) in enumerate(sites)]


def test_copy_of_a_reference_to_a_copy_value_stays_accepted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""`captures(copy r)` copies the reference itself, whatever it refers to."""
	assert _errors(tmp_path, capsys, [
		"fn f(a: &Int, b: &String, c: &Tag, d: &Optional<Int>, e: &core.ConstArc<Int>) nothrow -> Int { val x = copy b; val y = copy c; val z = copy d; val w = copy e; return copy a; }",
		"fn g<T>(r: &T) nothrow -> T { return copy r; }",
		"fn g2<U>(r: &Optional<U>) nothrow -> Optional<U> require U is core.Copy { return copy r; }",
		"fn g3<U>(r: &Pair<U>) nothrow -> Pair<U> require U is core.Copy { return copy r; }",
		"fn h(r: &Res) nothrow -> Int { return (| | captures(copy r) nothrow => { return r.n; })(); }",
	]) == []


@pytest.mark.parametrize(("referent", "value", "ty"), [("T", "Res(n = 0)", "Res"), ("Optional<T>", "Optional::Some(Res(n = 0))", "Optional<Res>")])
def test_copy_of_a_type_parameter_is_checked_per_instantiation(tmp_path: Path, referent: str, value: str, ty: str) -> None:
	src = tmp_path / "main.drift"
	src.write_text(_PRE + f"fn dup<T>(r: &{referent}) nothrow -> {referent} {{ return copy r; }}\nfn use_it(r: &{ty}) nothrow -> Int {{ val a = dup(r); return 0; }}\npub fn main() nothrow -> Int {{ val a = {value}; return use_it(a); }}\n", encoding="utf-8")
	res = _compile(tmp_path, [str(src)])
	assert res.returncode == 1 and _not_copy(ty) in res.stdout + res.stderr, (res.returncode, res.stdout[-1500:], res.stderr[-1500:])


def test_copy_of_a_generic_aggregate_compiles_and_runs(tmp_path: Path) -> None:
	"""`Optional<U>` cannot be judged in the template: whether it is Copy depends on `U`."""
	src = tmp_path / "main.drift"
	src.write_text(_PRE + """fn copy_opt<U>(r: &Optional<U>) nothrow -> Optional<U> require U is core.Copy { return copy r; }
fn copy_pair<U>(r: &Pair<U>) nothrow -> Pair<U> require U is core.Copy { return copy r; }
pub fn main() nothrow -> Int {
	val number: Optional<Int> = Optional::Some(7);
	val text: Optional<String> = Optional::Some("ab" + "c");
	val pair = Pair(a = "d" + "e", b = "f" + "g");
	val n = match copy_opt(number) { Some(x) => { x }, None => { 100 } };
	val t = match copy_opt(text) { Some(x) => { x.byte_length() }, None => { 100 } };
	val kept = match &text { Some(x) => { x.byte_length() }, None => { 100 } };
	val p = copy_pair(pair);
	return n + t + kept + p.a.byte_length() + pair.b.byte_length() - 17;
}
""", encoding="utf-8")
	res = _compile(tmp_path, [str(src)])
	assert res.returncode == 0, res.stdout[-1500:] + res.stderr[-1500:]
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, errors="replace", timeout=sanitizer_timeout(30))
	assert run.returncode == 0, (run.returncode, run.stderr[-1500:])


def test_match_by_value_through_a_reference_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""With or without a binder, as an expression and as a statement; the message names the borrowing form."""
	arms = "{ Full(x, _) => { x.n }, Empty => { 0 } }"
	statement = "{ Full(_, _) => { return 1; }, Empty => { return 0; } }"
	sites = [
		(f"fn f0(r: &Slot) nothrow -> Int {{ return match *r {arms}; }}", "*r", "match on the reference: match r"),
		(f"fn f1(r: &mut Slot) nothrow -> Int {{ return match *r {arms}; }}", "*r", "match on the reference: match r"),
		(f"fn f2(h: &Holder) nothrow -> Int {{ return match h.slot {arms}; }}", "h.slot", "borrow the field: match &h.slot"),
		(f"fn f3(h: &mut Holder) nothrow -> Int {{ return match h.slot {arms}; }}", "h.slot", "borrow the field: match &h.slot"),
		(f"fn f4(o: &Outer) nothrow -> Int {{ return match o.h.slot {arms}; }}", "o.h.slot", "borrow the field: match &o.h.slot"),
		(f"fn f5(h: &Holder) nothrow -> Int {{ return match (*h).slot {arms}; }}", "(*h).slot", "borrow the field: match &(*h).slot"),
		("fn f6(h: &Holder) nothrow -> Int { return match h.slot { Full(_, _) => { 1 }, Empty => { 0 } }; }", "h.slot", "borrow the field: match &h.slot"),
		("fn f7(r: &Slot) nothrow -> Int { return match *r { Full(_, n) => { n }, default => { 0 } }; }", "*r", "match on the reference: match r"),
		("fn f8(r: &Slot) nothrow -> Int { return match *r { default => { 0 } }; }", "*r", "match on the reference: match r"),
		(f"fn f9(r: &Slot) nothrow -> Int {{ match *r {statement} }}", "*r", "match on the reference: match r"),
		(f"fn f10(h: &Holder) nothrow -> Int {{ match h.slot {statement} }}", "h.slot", "borrow the field: match &h.slot"),
		(f"fn f11(h: &Holder) nothrow -> Int {{ return (| | nothrow => match h.slot {arms})(); }}", "h.slot", "borrow the field: match &h.slot"),
		(f"fn f12(a: &core.Arc<Holder>) nothrow -> Int {{ return match a.get().slot {arms}; }}", "slot", "borrow the field: match on & of it"),
		(f"fn f13(a: &core.Arc<Slot>) nothrow -> Int {{ return match *a.get() {arms}; }}", "*<reference>", "match on the reference, without the *"),
	]
	errors = _errors(tmp_path, capsys, [line for line, _subject, _hint in sites])
	assert errors == [(i, f"cannot match '{subject}' by value through a reference: type 'Slot' is not Copy ({hint})") for i, (_line, subject, hint) in enumerate(sites)]


def test_match_on_an_element_through_a_reference_stays_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	assert _errors(tmp_path, capsys, [
		"fn f(h: &Holder) nothrow -> Int { return match h.slots[0] { Full(x, _) => { x.n }, Empty => { 0 } }; }",
	]) == [(0, "cannot copy value of type 'Slot' (use move <expr>)")]


def test_match_through_a_reference_that_borrows_or_copies_stays_accepted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	arms = "{ Full(x, _) => { x.n }, Empty => { 0 } }"
	assert _errors(tmp_path, capsys, [
		f"fn f0(r: &Slot, h: &Holder, rr: &&Slot) nothrow -> Int {{ return (match r {arms}) + (match &h.slot {arms}) + (match &h.slots[0] {arms}) + (match *rr {arms}); }}",
		f"fn f1(a: &core.Arc<Holder>) nothrow -> Int {{ return match &a.get().slot {arms}; }}",
		f"fn f2(a: &core.Arc<Slot>) nothrow -> Int {{ return match a.get() {arms}; }}",
		"fn f3(r: &Optional<String>) nothrow -> Int { return match *r { Some(s) => { s.byte_length() }, None => { 0 } }; }",
		"fn f4(r: &Shared) nothrow -> Int { return match *r { Has(_) => { 1 }, Nothing => { 0 } }; }",
		"fn f5(r: &Optional<&Res>) nothrow -> Int { return match *r { Some(x) => { x.n }, None => { 0 } }; }",
		"fn f6<T>(r: &Optional<T>) nothrow -> Int { return match *r { Some(_) => { 1 }, None => { 0 } }; }",
		"fn f7(r: &Optional<Int>) nothrow -> Int { return f6(r); }",
	]) == []


def test_match_on_a_type_parameter_is_checked_per_instantiation(tmp_path: Path) -> None:
	src = tmp_path / "main.drift"
	src.write_text(_PRE + "fn has<T>(r: &Optional<T>) nothrow -> Int { return match *r { Some(_) => { 1 }, None => { 0 } }; }\nfn use_it(r: &Optional<Res>) nothrow -> Int { return has(r); }\npub fn main() nothrow -> Int { val a = Optional::Some(Res(n = 0)); return use_it(a); }\n", encoding="utf-8")
	res = _compile(tmp_path, [str(src)])
	assert res.returncode == 1 and "cannot match '*r' by value through a reference: type 'Optional<Res>' is not Copy" in res.stdout + res.stderr, (res.returncode, res.stdout[-1500:], res.stderr[-1500:])


def test_optional_reference_is_copy_in_a_package_build(tmp_path: Path) -> None:
	"""`implement<T> Copy for &T` was registered under the package being built, so no reference matched it there and
	`Optional<&T>` was not Copy: valid code (`std.json` too) would fail the checks above only in a package build."""
	src = tmp_path / "helper.drift"
	src.write_text("module helper;\nexport { f };\npub fn f(x: Optional<&Int>, r: &Optional<&String>) nothrow -> Int { val a = x; val b = x; val c = copy r; return 0; }\n", encoding="utf-8")
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--target-word-bits", "64", "--stdlib-root", str(ROOT / "stdlib"), "-M", str(tmp_path), str(src), "--emit-package", str(tmp_path / "helper.dmp"), "--package-id", "helper", "--package-version", "0.1.0", "--package-target", "test-target"],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert res.returncode == 0, res.stdout[-1500:] + res.stderr[-1500:]


def test_each_value_is_destroyed_once(tmp_path: Path) -> None:
	case = E2E / "read_through_reference_destroyed_once"
	expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
	res = _compile(tmp_path, [str(case / "main.drift")])
	assert res.returncode == 0, res.stderr[-1500:]
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, errors="replace", timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), run.stderr[-1500:]
