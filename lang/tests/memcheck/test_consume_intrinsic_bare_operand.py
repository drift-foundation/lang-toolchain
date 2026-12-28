# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the program of `lang/tests/driver/test_consume_intrinsic_bare_operand.py`.

A captured value that the lambda moves into a consume intrinsic must be released once: a stale environment slot reads as
Invalid read / Invalid free here, a value nobody releases as a definite leak.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_consume_intrinsic_bare_operand import cases_source, compile_program, expected_stdout


def test_moved_operand_is_released_once(tmp_path: Path) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	res = compile_program(cases_source(), tmp_path)
	assert res.returncode == 0, res.stderr[-3000:]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(tmp_path / "bin")),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	assert (run.returncode, run.stdout) == (0, expected_stdout()), vg_log.read_text()[-3000:] if vg_log.exists() else run.stderr
