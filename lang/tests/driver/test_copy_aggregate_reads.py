# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A bare read of a Copy struct or variant that holds a String duplicates it (spec §4.1, §4.6).

`Tag { text: String }` declared Copy, `Optional<String>` and the stdlib `ErrorParamsView` are Copy, so `val g = t;`,
`eat(t); eat(t);` and `yes ? t : other` are valid and leave `t` usable.  Lowering treated them like a type that is not
Copy: a bare name was moved out of its local, or the loaded value was stored as if owned and the String was freed twice.

The compile-and-run tests are the full-compile companions of the e2e fixtures (Checker / Lowering Rule 3): the driver is
spawned, the binary linked and run.  The negative tests pin what must stay rejected: the fix duplicates Copy values only.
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
pub struct Res { pub n: Int, pub s: String }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { } }
pub error Failed { note: String }
fn res() nothrow -> Res { return Res(n = 1, s = "r"); }
fn may_fail(b: Bool) -> Res { if b { throw Failed(note = "x"); } return res(); }
"""

_USE_MOVE = "cannot copy 'a': type 'Res' is not Copy (use move a)"

# site -> (one-line function, expected message text, phase)
_REJECTED: dict[str, tuple[str, str, str]] = {
	"ternary_branch": ("fn n1(yes: Bool) nothrow -> Int { val a = res(); val g = yes ? a : res(); return g.n; }", _USE_MOVE, "typecheck"),
	"match_arm_result": ("fn n2(k: Int) nothrow -> Int { val a = res(); val g = match k { 1 => { a }, default => { res() } }; return g.n; }", _USE_MOVE, "typecheck"),
	"catch_arm_result": ("fn n3(yes: Bool) nothrow -> Int { val a = res(); val g = try may_fail(yes) catch { a }; return g.n; }", _USE_MOVE, "typecheck"),
	"binding": ("fn n4() nothrow -> Int { val a = res(); val g = a; return g.n; }", _USE_MOVE, "typecheck"),
	"match_twice": ("fn n5() nothrow -> Int { val o: Optional<Res> = Optional::Some(res()); val a = match o { Some(v) => { v.n }, None => { 0 } }; val b = match o { Some(v) => { v.n }, None => { 0 } }; return a + b; }", "use after move of 'o'", "borrowcheck"),
}


def _diagnostics(tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str, *flags: str) -> tuple[int, list[dict]]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), *flags, str(src), "--json"])
	out = capsys.readouterr().out
	payload = json.loads(out) if out.strip() else {}
	return rc, payload.get("diagnostics", [])


@pytest.mark.parametrize("site", sorted(_REJECTED))
def test_bare_non_copy_read_is_still_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str], site: str) -> None:
	"""One compile per site: a type-check error would hide the borrow-check one of another site."""
	code, message, phase = _REJECTED[site]
	rc, diags = _diagnostics(tmp_path, capsys, _PRE + code + "\npub fn main() nothrow -> Int { return 0; }\n", "--test-build-only")
	errs = [d for d in diags if d["severity"] == "error"]
	assert rc != 0, f"{site}: a bare read of a non-Copy value must be rejected"
	assert any(message in e["message"] and e["phase"] == phase for e in errs), errs


def _compile_and_run(tmp_path: Path, case: str) -> None:
	expected = json.loads((E2E / case / "expected.json").read_text(encoding="utf-8"))
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), "--allow-unsafe", str(E2E / case / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, errors="replace", timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), run.stderr[-1500:]


@pytest.mark.parametrize("case", ["copy_aggregate_bare_read", "copy_aggregate_branch_value"])
def test_copy_aggregate_reads_compile_and_run(tmp_path: Path, case: str) -> None:
	"""Every by-value position, and every branch-value position, lowers, links and leaves source and copy intact."""
	_compile_and_run(tmp_path, case)


_REPRO = """module main;
import std.core as core;
pub struct Tag { pub text: String }
implement core.Copy for Tag {}
fn eat(t: Tag) nothrow -> Int { return t.text.byte_length(); }
pub fn main() nothrow -> Int {
	val t = Tag(text = "a" + "b");
	val g = t;
	val yes = eat(t) + eat(t) == 4;
	val k = yes ? t : Tag(text = "c" + "d");
	return g.text.byte_length() + k.text.byte_length() + t.text.byte_length() - 6;
}
"""


def _compile_and_run_source(tmp_path: Path, source: str) -> subprocess.CompletedProcess[str]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	return subprocess.run([str(out_bin)], capture_output=True, text=True, errors="replace", timeout=sanitizer_timeout(30))


def test_binding_two_calls_and_a_ternary_branch_leave_the_source_usable(tmp_path: Path) -> None:
	"""The smallest program of the defect: it aborted with a tombstone / reserved-bit contract failure."""
	run = _compile_and_run_source(tmp_path, _REPRO)
	assert run.returncode == 0, run.stderr[-1500:]


_IMMEDIATE_LAMBDA_REFERENCE_ARGUMENTS = """module main;
import std.core as core;
pub struct Tag { pub text: String }
implement core.Copy for Tag {}
fn mk() nothrow -> Tag { return Tag(text = "a" + "bcdef"); }
fn write_after(mm: &mut Tag) nothrow -> Int {
	val a = (|x: &mut Tag| nothrow => { return x.text.byte_length(); })(mm);
	mm.text = "zz";
	return a;
}
fn read_after() nothrow -> Int {
	var t = mk();
	val mm = &mut t;
	val a = (|x: &mut Tag| nothrow => { return x.text.byte_length(); })(mm);
	return a + mm.text.byte_length();
}
fn twice(mm: &mut Tag) nothrow -> Int {
	val a = (|x: &mut Tag| nothrow => { x.text = x.text + "!"; return x.text.byte_length(); })(mm);
	val b = (|x: &mut Tag| nothrow => { x.text = x.text + "!"; return x.text.byte_length(); })(mm);
	return a + b;
}
fn shared(r: &Tag) nothrow -> Int {
	val a = (|x: &Tag| nothrow => { return x.text.byte_length(); })(r);
	return a + r.text.byte_length();
}
pub fn main() nothrow -> Int {
	var t = mk();
	if write_after(t) != 6 { return 1; }
	if t.text != "zz" { return 2; }
	if read_after() != 12 { return 3; }
	var u = mk();
	if twice(u) != 15 { return 4; }
	if u.text.byte_length() != 8 { return 5; }
	if shared(u) != 16 { return 6; }
	return 0;
}
"""


def test_reference_name_passed_to_an_immediate_lambda_stays_usable(tmp_path: Path) -> None:
	"""A `&mut T` name given to an immediately called lambda is reborrowed, not consumed: the name is read and written
	through afterwards.  Lowering the argument as an owning consume moved the reference out and left it null."""
	run = _compile_and_run_source(tmp_path, _IMMEDIATE_LAMBDA_REFERENCE_ARGUMENTS)
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stderr[-1500:]}"
