# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A temporary made in one branch of an expression only is destroyed once, at the end of the scope around the expression.

HIR→MIR registers a temporary for that scope but stores it where the expression is evaluated.  In a ternary branch, the
right operand of `and` / `or`, a `try` attempt or a `catch` arm that is one path only, so at the end of the scope the
temporary may or may not exist.  `drop_flags` gave it no flag, and `cleanup_authoring` then dropped it on no path.

The fixtures go through the e2e runner, which compiles them in full, runs them against the allocation-tracking runtime
and fails if an allocation is left.  Two of them print from `destroy`, so their output also pins when it runs.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("case", ["branch_only_temporary_destroyed", "branch_only_temporary_in_loop_condition", "branch_only_temporary_matrix"])
def test_branch_only_temporary(case: str, tmp_path: Path) -> None:
	run = subprocess.run(
		[sys.executable, "lang/tests/codegen/e2e/runner.py", "--timeout", "600", "--summarize", case],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT), "DRIFT_TMP_ROOT": str(tmp_path)}, capture_output=True, text=True, timeout=sanitizer_timeout(600),
	)
	assert run.returncode == 0 and f"{case}: ok" in run.stdout, run.stdout[-3000:] + run.stderr[-3000:]
