# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Interface dispatch must take the receiver loan declared by &mut Self (spec §§1.3, 3.6)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main

ROOT = Path(__file__).resolve().parents[3]

_COUNTER = """module main;
pub interface Counter {
	fn bump(self: &mut Self) nothrow -> Int;
	fn read(self: &Self) nothrow -> Int;
	fn add(self: &mut Self, other: &Counter) nothrow -> Int;
}
fn peek(c: &Counter) nothrow -> Int { return c.read(); }
"""


@pytest.mark.parametrize("body", [
	"val r = &c; val k = c.bump(); return peek(r) + k;",
	"val r = &c; val k = (| | nothrow => { return c.bump(); })(); return peek(r) + k;",
	"return c.add(c);",
])
def test_interface_mutation_conflicts_with_shared_loan(tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str) -> None:
	src = tmp_path / "main.drift"
	src.write_text(_COUNTER + f"fn f(var c: Counter) nothrow -> Int {{ {body} }}\npub fn main() nothrow -> Int {{ return 0; }}\n")
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	errors = [d for d in json.loads(capsys.readouterr().out)["diagnostics"] if d["severity"] == "error"]
	assert rc != 0, body
	found = [(d["phase"], d["message"]) for d in errors]
	# `c.add(c)` also lets an implementation store `c` in `c`, which the type check reports first.
	assert found == [("borrowcheck", "cannot take mutable borrow while borrow active on 'c'")] or (body == "return c.add(c);" and found == [("typecheck", "cannot store a reference to 'c' in 'c': 'c' has a destructor that can read the reference, and it runs after the value has left its place")]), found


def test_interface_mutation_after_last_use_runs(tmp_path: Path) -> None:
	_compile_and_run(tmp_path, _COUNTER + """
pub struct Cell { pub n: Int }
implement Counter for Cell {
	pub fn bump(self: &mut Cell) nothrow -> Int { self.n += 1; return self.n; }
	pub fn read(self: &Cell) nothrow -> Int { return self.n; }
	pub fn add(self: &mut Cell, other: &Counter) nothrow -> Int { self.n += other.read(); return self.n; }
}
fn update(c: &mut Counter) nothrow -> Int { return c.bump(); }
pub fn main() nothrow -> Int {
	var c: Counter = Cell(n = 40);
	val r = &c;
	val before = c.read();
	if before != peek(r) { return 1; }
	if c.bump() != 41 { return 2; }
	if update(c) != 42 { return 3; }
	return c.read();
}
""")


def test_shared_interface_ref_cannot_mutate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""Even a rebindable variable of type &Counter only has shared access."""
	src = tmp_path / "main.drift"
	src.write_text(_COUNTER + """
fn f(var c: &Counter) nothrow -> Int { return c.bump(); }
pub fn main() nothrow -> Int { return 0; }
""")
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	errors = [d for d in json.loads(capsys.readouterr().out)["diagnostics"] if d["severity"] == "error"]
	assert rc != 0
	assert [d["message"] for d in errors] == ["Counter.bump() requires a mutable receiver"]


def test_inherited_mutation_in_lambda_runs(tmp_path: Path) -> None:
	_compile_and_run(tmp_path, """module main;
pub interface Step { fn bump(self: &mut Self) nothrow -> Int; }
pub interface Counter: Step { fn read(self: &Self) nothrow -> Int; }
pub struct Cell { pub n: Int }
implement Counter for Cell {
	pub fn bump(self: &mut Cell) nothrow -> Int { self.n += 1; return self.n; }
	pub fn read(self: &Cell) nothrow -> Int { return self.n; }
}
pub fn main() nothrow -> Int {
	var c: Counter = Cell(n = 41);
	val k = (| | nothrow => { return c.bump(); })();
	if k != 42 { return 1; }
	return c.read();
}
""")


def _compile_and_run(tmp_path: Path, source: str) -> None:
	src = tmp_path / "main.drift"
	src.write_text(source)
	exe = tmp_path / "out"
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, cp.stdout + cp.stderr
	run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, run.stderr
