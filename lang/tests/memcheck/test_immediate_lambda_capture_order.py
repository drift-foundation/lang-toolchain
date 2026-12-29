# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the e2e fixture `imm_capture_destruction_order`: a captured value is released once, also when the body moves
it on one path only.  `lang/tests/driver/test_immediate_lambda_capture_order.py` compares the order in the normal lane."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_immediate_lambda_capture_order import CASE
from lang.tests.driver.test_nested_lambda_captures import build


def test_captures_are_released_once(tmp_path: Path) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	rc, _, output = build(tmp_path, (CASE / "main.drift").read_text(encoding="utf-8"))
	assert rc == 0, output[-3000:]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(tmp_path / "bin")),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	assert run.returncode == 0, vg_log.read_text()[-3000:] if vg_log.exists() else run.stderr
	assert run.stdout.splitlines() == json.loads((CASE / "expected.json").read_text(encoding="utf-8"))["stdout"].splitlines()
