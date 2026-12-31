# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind over accepted programs of `lang/tests/driver/test_shared_storage_holds_no_reference.py`.

What the rule lets through must not read a dead value or leak: shared tables of callbacks that take references, and
interface values that hold a reference and stay where they are made.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_shared_storage_holds_no_reference import accepted_source, build


@pytest.mark.parametrize("name", ["app_of_callbacks_that_take_references", "router_over_a_reference_type", "owned_channel", "erased_storage_of_owned", "interface_value_moved_to_another_local", "interface_value_passed_to_non_keeping_parameters", "interface_value_moved_to_a_local_by_the_callee", "mutable_interface_view_of_a_value_with_a_reference", "owned_interface_value_escapes"])
def test_accepted_program_is_clean(tmp_path: Path, name: str) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	rc, diags, out_bin = build(tmp_path, accepted_source(name))
	assert rc == 0, diags
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(out_bin)),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	assert run.returncode == 42, vg_log.read_text()[-3000:] if vg_log.exists() else run.stderr
