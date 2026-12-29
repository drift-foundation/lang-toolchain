# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Explicit capture references in immediate lambda bodies (§22.2.2 and §8.6)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_lambda_borrowed_captures import _compile


@pytest.mark.parametrize(("body", "expected"), [
	("val x = 3; return (| | captures(&x) nothrow => { return *x; })();", 3),
	("var x = 3; (| | captures(&mut x) nothrow => { *x = 4; })(); return x;", 4),
	("var x = 3; (| | captures(&mut x) nothrow => { *x += 4; })(); return x;", 7),
	("var x = 3; (| | captures(&mut x) nothrow => { x += 4; })(); return x;", 7),
	("var x = 3; (| | captures(&mut x) nothrow => { x = x + 1; *x += *x; })(); return x;", 8),
	("val x = 3; val p = &x; return (| | captures(&p) nothrow => { return **p; })();", 3),
	("val x = 3; return (| | captures(&x) nothrow => { val p: &Int = x; return *p; })();", 3),
])
def test_explicit_borrow_capture(tmp_path: Path, body: str, expected: int) -> None:
	src = tmp_path / "main.drift"
	src.write_text(f"module main;\npub fn main() nothrow -> Int {{ {body} }}\n", encoding="utf-8")
	binary = tmp_path / "bin"
	cp = _compile(src, binary)
	assert cp.returncode == 0, cp.stderr
	run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == expected, run.stderr


@pytest.mark.parametrize(("capture", "statement", "message"), [
	("&x", "*x = 4;", "capture &mut x to mutate"),
	("&x", "x += 4;", "capture &mut x to mutate"),
	("copy x", "return *x;", "deref requires a reference value"),
])
def test_invalid_capture_access(tmp_path: Path, capture: str, statement: str, message: str) -> None:
	src = tmp_path / "main.drift"
	src.write_text(f"module main;\npub fn main() nothrow -> Int {{ var x = 3; (| | captures({capture}) nothrow => {{ {statement} }})(); return x; }}\n", encoding="utf-8")
	binary = tmp_path / "bin"
	cp = _compile(src, binary)
	assert cp.returncode != 0 and message in cp.stderr, cp.stderr
	assert not binary.exists()
