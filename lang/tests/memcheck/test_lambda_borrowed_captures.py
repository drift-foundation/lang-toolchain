# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the programs of `lang/tests/driver/test_lambda_borrowed_captures.py`.

A lambda that borrows a captured value must not release it, and must release what it replaces in the owner's place.  A
double release reads as Invalid read / Invalid free here, a replaced value that nobody releases as a definite leak.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_lambda_borrowed_captures import _CASES, cases_source

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def cases_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	assert shutil.which("valgrind") is not None, "valgrind required"
	work = tmp_path_factory.mktemp("lambda_borrowed_captures")
	src = work / "main.drift"
	src.write_text(cases_source(), encoding="utf-8")
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(work / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert res.returncode == 0, f"compile failed: {res.stderr[:1500]}"
	return work / "bin"


@pytest.mark.parametrize("case", list(_CASES))
def test_borrowed_capture_is_released_once_by_its_owner(cases_bin: Path, tmp_path: Path, case: str) -> None:
	_declarations, _body, exit_code, destroys = _CASES[case]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd(
			"--leak-check=full",
			"--show-leak-kinds=definite,indirect",
			"--errors-for-leak-kinds=definite,indirect",
			"--error-exitcode=97",
			f"--log-file={vg_log}",
			str(cases_bin),
			*["x"] * list(_CASES).index(case),
		),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	vg_output = vg_log.read_text() if vg_log.exists() else ""
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), f"exit {run.returncode} under valgrind (97: it reported an error):\n{vg_output[-1500:]}"
	lost_match = re.search(r"definitely lost: (\d[\d,]*) bytes", vg_output)
	lost = int(lost_match.group(1).replace(",", "")) if lost_match else 0
	assert lost == 0, f"{lost} bytes definitely lost:\n{vg_output[-1500:]}"
	for bad in ("Invalid read", "Invalid write", "Invalid free"):
		assert bad not in vg_output, f"{bad} under valgrind:\n{vg_output[-1500:]}"
