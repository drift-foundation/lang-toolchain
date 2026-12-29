# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An implicit nested capture preserves the binding from an explicit outer borrow (§22.2.2)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_lambda_borrowed_captures import _compile


@pytest.mark.parametrize(("body", "expected"), [
	pytest.param("val x = 3; return (| | captures(&x) nothrow => { return (| | nothrow => { return *x; })(); })();", 3, id="shared_read"),
	pytest.param("var x = 3; (| | captures(&mut x) nothrow => { (| | nothrow => { *x = 4; })(); })(); return x;", 4, id="mutable_write"),
	pytest.param("var x = 3; return (| | captures(&mut x) nothrow => { return (| | nothrow => { return *x; })(); })();", 3, id="mutable_read"),
	pytest.param("val x = 3; return (| | captures(&x) nothrow => { return (| | nothrow => { val n = *x; return n + (| | nothrow => { return *x; })(); })(); })();", 6, id="two_implicit_levels"),
])
def test_nested_capture(tmp_path: Path, body: str, expected: int) -> None:
	src = tmp_path / "main.drift"
	src.write_text(f"module main;\npub fn main() nothrow -> Int {{ {body} }}\n", encoding="utf-8")
	binary = tmp_path / "bin"
	cp = _compile(src, binary)
	assert cp.returncode == 0, cp.stderr
	run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == expected, run.stderr


def test_nested_write_through_shared_capture_rejected(tmp_path: Path) -> None:
	src = tmp_path / "main.drift"
	src.write_text("""module main;
pub fn main() nothrow -> Int {
	var x = 3;
	(| | captures(&x) nothrow => { (| | nothrow => { *x = 4; })(); })();
	return x;
}
""", encoding="utf-8")
	binary = tmp_path / "bin"
	cp = _compile(src, binary)
	assert cp.returncode != 0 and "cannot take mutable borrow while borrow active on 'x'" in cp.stderr, cp.stderr
	assert not binary.exists()
