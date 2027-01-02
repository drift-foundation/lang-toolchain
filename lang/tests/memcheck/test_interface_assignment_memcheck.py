# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the assignments of `lang/tests/driver/test_interface_assignment.py`: the old value is released once,
the new one is neither leaked nor released twice, whatever the concrete type owns."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import asan_active, sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_interface_assignment import CASES, case_program, compile_program


@pytest.mark.skipif(asan_active(), reason="valgrind cannot run ASan-instrumented binaries")
def test_interface_assignments_are_clean(tmp_path: Path) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	out_bin = compile_program(tmp_path, case_program(list(CASES)))
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(out_bin)),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	assert run.returncode == 42, vg_log.read_text()[-3000:] if vg_log.exists() else run.stderr
