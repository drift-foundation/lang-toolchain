# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the accepted programs of `lang/tests/driver/test_lambda_by_value_capture_reads.py`.

A lambda that captured a copy of a field, or a second owner, keeps it after the captured value was moved and destroyed:
reading freed memory shows as Invalid read here, a copy that nobody releases as a definite leak.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_borrowcheck_lambda_bodies import _compile
from lang.tests.driver.test_lambda_by_value_capture_reads import _ACCEPTED, accepted_source


@pytest.fixture(scope="module")
def accepted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	assert shutil.which("valgrind") is not None, "valgrind required"
	work = tmp_path_factory.mktemp("lambda_by_value_capture_reads")
	src = work / "main.drift"
	src.write_text(accepted_source(), encoding="utf-8")
	res = _compile(src, work / "bin")
	assert res.returncode == 0, f"compile failed: {res.stderr[:1500]}"
	return work / "bin"


@pytest.mark.parametrize("case", list(_ACCEPTED))
def test_by_value_capture_is_valid_and_released_once(accepted_bin: Path, tmp_path: Path, case: str) -> None:
	_body, exit_code, destroys = _ACCEPTED[case]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(accepted_bin), *["x"] * list(_ACCEPTED).index(case)),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	vg_output = vg_log.read_text() if vg_log.exists() else ""
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), f"exit {run.returncode} under valgrind (97: it reported an error):\n{vg_output[-1500:]}"
