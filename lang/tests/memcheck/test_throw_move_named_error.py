# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An error thrown with `throw move e` has one owner: nothing leaks and nothing is released twice.

The programs of `lang/tests/driver/test_throw_move_named_error.py`, under valgrind and with the address and undefined-behavior
sanitizers.  They throw moved locals, parameters, catch binders on some paths and on all, `match` binders and captured errors, and
duplicates of a ConstShare error whose source is used or thrown afterwards.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd

ROOT = Path(__file__).resolve().parents[3]
CASES = ["throw_move_named_error", "throw_move_captured_error", "throw_const_share_error"]


def _compile(case_name: str, work: Path, *flags: str) -> tuple[Path, dict]:
	case = ROOT / "lang" / "tests" / "codegen" / "e2e" / case_name
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), *flags, str(case / "main.drift"), "--entry", "main::main", "-o", str(work / "bin")],
		cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(600),
	)
	assert res.returncode == 0, f"compile failed:\n{res.stdout[:1500]}\n{res.stderr[:3000]}"
	return work / "bin", json.loads((case / "expected.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case_name", CASES)
def test_moved_error_is_released_once(case_name: str, tmp_path: Path) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	binary, expected = _compile(case_name, tmp_path)
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(binary)),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	vg_output = vg_log.read_text() if vg_log.exists() else ""
	assert (run.returncode, run.stdout) == (0, expected["stdout"]), f"exit {run.returncode} under valgrind (97: it reported an error)\n{run.stderr[-500:]}\n{vg_output[-2500:]}"
	for kind in ("definitely lost", "indirectly lost"):
		lost_match = re.search(rf"{kind}: (\d[\d,]*) bytes", vg_output)
		assert lost_match is None or lost_match.group(1) == "0", vg_output[-2500:]
	assert "ERROR SUMMARY: 0 errors" in vg_output, vg_output[-2500:]


@pytest.mark.parametrize("case_name", CASES)
def test_moved_error_under_asan(case_name: str, tmp_path: Path) -> None:
	binary, expected = _compile(case_name, tmp_path, "--sanitize=address,undefined")
	run = subprocess.run([str(binary)], env={**os.environ, "ASAN_OPTIONS": "detect_leaks=0:halt_on_error=1"}, capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert (run.returncode, run.stdout) == (0, expected["stdout"]), f"exit {run.returncode}\n{run.stderr[-3000:]}"
