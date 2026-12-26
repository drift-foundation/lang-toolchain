# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the valid lambda bodies of `lang/tests/driver/test_borrowcheck_lambda_bodies.py`.

The bodies move, borrow and match what the lambda captured.  One case group changed its lowering with the borrow check
of lambda bodies: an immediately invoked lambda whose body matches a captured value by value now captures it by move
(before: by borrow, and the value was destroyed by the lambda and again by its owner).  A double release reads as
Invalid read / Invalid free here, a capture that nobody releases as a definite leak.

The rejected shapes are not here: they do not compile.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_borrowcheck_lambda_bodies import _ACCEPTED, accepted_source

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def accepted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	assert shutil.which("valgrind") is not None, "valgrind required"
	work = tmp_path_factory.mktemp("lambda_body_moves")
	src = work / "main.drift"
	src.write_text(accepted_source(), encoding="utf-8")
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(work / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert res.returncode == 0, f"compile failed: {res.stderr[:1500]}"
	return work / "bin"


@pytest.mark.parametrize("case", list(_ACCEPTED))
def test_lambda_body_releases_each_value_once(accepted_bin: Path, tmp_path: Path, case: str) -> None:
	_body, exit_code, destroys = _ACCEPTED[case]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd(
			"--leak-check=full",
			"--show-leak-kinds=definite,indirect",
			"--errors-for-leak-kinds=definite,indirect",
			"--error-exitcode=97",
			f"--log-file={vg_log}",
			str(accepted_bin),
			*["x"] * list(_ACCEPTED).index(case),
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
