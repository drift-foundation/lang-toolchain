# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over the program of `lang/tests/driver/test_array_methods_on_temporaries.py`.

An array that an expression makes and a method, an index or `.len` reads must be released once: no release is a definite leak
here, a second one an Invalid free.  A constant array is static storage: a release of it is an Invalid free too.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_array_methods_on_temporaries import accepted_source, build, build_with_imported_constant


def _valgrind(tmp_path: Path, expected: int) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(tmp_path / "bin")),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	assert run.returncode == expected, vg_log.read_text()[-3000:] if vg_log.exists() else run.stderr


def test_temporary_arrays_are_released_once_and_constants_never(tmp_path: Path) -> None:
	rc, _, output = build(tmp_path, accepted_source())
	assert rc == 0, output[-3000:]
	_valgrind(tmp_path, 0)


def test_imported_constant_is_not_released(tmp_path: Path) -> None:
	rc, output = build_with_imported_constant(tmp_path)
	assert rc == 0, output[-3000:]
	_valgrind(tmp_path, 42)
