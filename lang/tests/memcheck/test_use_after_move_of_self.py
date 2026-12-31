# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the accepted programs of `lang/tests/driver/test_use_after_move_of_self.py`.

A method may move its receiver, assign it again, and lend it to callbacks: every value is read only while it is alive and
released once.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_borrowcheck_lambda_bodies import _compile
from lang.tests.driver.test_use_after_move_of_self import _ACCEPTED, accepted_source


@pytest.fixture(scope="module")
def accepted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	assert shutil.which("valgrind") is not None, "valgrind required"
	work = tmp_path_factory.mktemp("use_after_move_of_self")
	src = work / "main.drift"
	src.write_text(accepted_source(), encoding="utf-8")
	res = _compile(src, work / "bin")
	assert res.returncode == 0, f"compile failed: {res.stderr[:1500]}"
	return work / "bin"


@pytest.mark.parametrize("case", list(_ACCEPTED))
def test_a_receiver_is_valid_where_used_and_released_once(accepted_bin: Path, tmp_path: Path, case: str) -> None:
	_receiver, _body, exit_code, destroys = _ACCEPTED[case]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(accepted_bin), *["x"] * list(_ACCEPTED).index(case)),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	vg_output = vg_log.read_text() if vg_log.exists() else ""
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), f"exit {run.returncode} under valgrind (97: it reported an error):\n{vg_output[-1500:]}"
