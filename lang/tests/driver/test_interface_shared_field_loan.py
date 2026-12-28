# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A mutable receiver loan cannot cross a shared reference, even if its binding is reassignable."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
pub interface Counter {
	fn bump(self: &mut Self) nothrow -> Int;
	fn read(self: &Self) nothrow -> Int;
}
pub struct Cell { pub n: Int }
implement Counter for Cell {
	pub fn bump(self: &mut Cell) nothrow -> Int { self.n += 1; return self.n; }
	pub fn read(self: &Cell) nothrow -> Int { return self.n; }
}
pub struct H { pub c: Counter }
fn peek(c: &Counter) nothrow -> Int { return c.read(); }
"""


@pytest.mark.parametrize("check_only", [True, False], ids=["checker", "full"])
def test_shared_field_rejected_before_lowering(tmp_path: Path, capsys: pytest.CaptureFixture[str], check_only: bool) -> None:
	src = tmp_path / "main.drift"
	source = _PRE + """
pub struct View { pub h: &H }
pub struct Link { pub c: &mut Counter }
fn direct(var h: &H) nothrow -> Int { return h.c.bump(); }
fn alias(h: H) nothrow -> Int { val held = &h.c; var b = &h; val k = b.c.bump(); return peek(held) + k; }
fn nested(v: &mut View) nothrow -> Int { return v.h.c.bump(); }
fn indexed(var xs: &Array<H>) nothrow -> Int { return xs[0].c.bump(); }
fn borrowed_field(var l: &Link) nothrow -> Int { return l.c.bump(); }
pub struct Bag { pub items: Array<Int> }
fn array_field(var a: &Bag) nothrow -> Int { a.items.push(1); return a.items.len; }
pub fn main() nothrow -> Int { return 0; }
"""
	src.write_text(source)
	args = ["--test-build-only"] if check_only else ["--dev", "--entry", "main::main", "-o", str(tmp_path / "out")]
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--json", str(src), *args])
	errors = [d for d in json.loads(capsys.readouterr().out)["diagnostics"] if d["severity"] == "error"]
	assert rc != 0, "mutable dispatch through a shared reference was accepted"
	# Each of the six functions must be rejected at its own call site, including in a full compile.
	sites = [n for n, line in enumerate(source.splitlines(), 1) if ".bump()" in line or ".push(" in line]
	assert len(sites) == 6
	assert sorted(d["line"] for d in errors) == sites, errors
	assert all(d["phase"] == "borrowcheck" and "cannot take mutable borrow through shared reference" in d["message"] for d in errors), errors


def test_mutable_field_and_shared_read_run(tmp_path: Path) -> None:
	src = tmp_path / "main.drift"
	src.write_text(_PRE + """
fn bump(h: &mut H) nothrow -> Int { return h.c.bump(); }
fn read(var h: &H) nothrow -> Int { return h.c.read(); }
pub fn main() nothrow -> Int {
	var h = H(c = Cell(n = 40));
	if read(h) != 40 { return 1; }
	if bump(h) != 41 { return 2; }
	if h.c.bump() != 42 { return 3; }
	return read(h);
}
""")
	exe = tmp_path / "out"
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, cp.stdout + cp.stderr
	run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, run.stderr
