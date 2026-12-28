# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the programs of `lang/tests/driver/test_block_value_ownership.py`.

A block's locals must be alive while the block's value is computed and released exactly once after it.  A value that
depends on a dropped local reads as Invalid read / Invalid free here, a value nobody releases as a definite leak.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_block_value_ownership import _ARM_TEMPORARIES, _CASES, ALL_CASES, cases_source, compile_program


@pytest.fixture(scope="module")
def cases_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	assert shutil.which("valgrind") is not None, "valgrind required"
	work = tmp_path_factory.mktemp("block_value_ownership")
	res = compile_program(cases_source(), work)
	assert res.returncode == 0, f"compile failed: {res.stderr[:1500]}"
	return work / "bin"


@pytest.mark.parametrize("case", list(_CASES))
def test_block_value_is_released_once(cases_bin: Path, tmp_path: Path, case: str) -> None:
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd(
			"--leak-check=full",
			"--show-leak-kinds=definite,indirect",
			"--errors-for-leak-kinds=definite,indirect",
			"--error-exitcode=97",
			f"--log-file={vg_log}",
			str(cases_bin),
			*["x"] * ALL_CASES.index(case),
		),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	vg_output = vg_log.read_text() if vg_log.exists() else ""
	assert (run.returncode, run.stdout) == (0, _CASES[case][1]), f"exit {run.returncode} under valgrind (97: it reported an error):\n{vg_output[-1500:]}"
	lost_match = re.search(r"definitely lost: (\d[\d,]*) bytes", vg_output)
	lost = int(lost_match.group(1).replace(",", "")) if lost_match else 0
	assert lost == 0, f"{lost} bytes definitely lost:\n{vg_output[-1500:]}"
	for bad in ("Invalid read", "Invalid write", "Invalid free"):
		assert bad not in vg_output, f"{bad} under valgrind:\n{vg_output[-1500:]}"


@pytest.mark.parametrize("case", list(_ARM_TEMPORARIES))
def test_temporary_of_catch_arm_is_alive_when_read(cases_bin: Path, tmp_path: Path, case: str) -> None:
	"""No leak check: a temporary that exists on one path only is not released yet."""
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=no", "--error-exitcode=97", f"--log-file={vg_log}", str(cases_bin), *["x"] * ALL_CASES.index(case)),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	assert run.returncode == 0, vg_log.read_text()[-1500:] if vg_log.exists() else run.stderr
