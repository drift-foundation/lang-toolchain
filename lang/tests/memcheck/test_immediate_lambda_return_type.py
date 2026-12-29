# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the programs of `lang/tests/driver/test_immediate_lambda_return_type.py`.

A value with a destructor or a heap buffer that a `match` arm or an `if` branch of an immediate lambda returns is owned by
the caller: released once, and not lost."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_immediate_lambda_return_type import _CAPTURE_CASES, _RETURN_CASES, cases_source, expected_output
from lang.tests.driver.test_lambda_borrowed_captures import _compile


@pytest.mark.parametrize("cases", [_RETURN_CASES, _CAPTURE_CASES], ids=["returns", "captures"])
def test_immediate_lambda_values_are_released_once(tmp_path: Path, cases: dict[str, tuple[str, int]]) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	src = tmp_path / "main.drift"
	src.write_text(cases_source(cases), encoding="utf-8")
	cp = _compile(src, tmp_path / "bin")
	assert cp.returncode == 0, cp.stderr[:3000]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(tmp_path / "bin")),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	report = vg_log.read_text() if vg_log.exists() else ""
	assert (run.returncode, run.stdout) == (0, expected_output(cases)), f"exit {run.returncode} under valgrind (97: it reported an error):\n{report[-1500:]}"
