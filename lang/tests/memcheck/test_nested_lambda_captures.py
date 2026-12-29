# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the program of `lang/tests/driver/test_nested_lambda_captures.py`.

A value that goes through the environments of two or three lambdas must be released once: a stale environment slot reads as
Invalid read / Invalid free here, a value nobody releases as a definite leak.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_nested_lambda_captures import accepted_source, build


def test_values_captured_through_nested_lambdas_are_released_once(tmp_path: Path) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	rc, _, output = build(tmp_path, accepted_source())
	assert rc == 0, output[-3000:]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(tmp_path / "bin")),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	assert run.returncode == 0, vg_log.read_text()[-3000:] if vg_log.exists() else run.stderr
