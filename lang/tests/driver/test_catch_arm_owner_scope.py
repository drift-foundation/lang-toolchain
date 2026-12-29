# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The error that a catch arm caught belongs to the arm: it is there until control leaves the arm, and then released once.

The arm used to release its error where it fell through and at every `throw` written in it.  A `throw` that an inner `try`
of the arm caught therefore released an error that the arm still used (a wrong value, or SIGSEGV on `rethrow`), and
`break`, a throwing call under an outer `try` of the same function and a `rethrow` or `move e` on one of two paths left it
behind (LANGUAGE_BUG).

The fixtures go through the e2e runner, which compiles them in full, runs them against the allocation-tracking runtime
and fails if an allocation is left.  `lang/tests/memcheck/test_catch_arm_error_lifetime.py` has the full table of exits
and binders under valgrind.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

CASES = [
	"catch_arm_inner_try_keeps_error",
	"catch_arm_inner_try_then_rethrow",
	"catch_arm_exits_release_error",
	"catch_arm_rethrow_caught_inside",
	"catch_binder_conditional_discard",
	"try_expr_arm_throwing_call",
	"try_expr_arm_result_moves_binder",
	"try_expr_arm_result_temporary",
]


@pytest.mark.parametrize("case", CASES)
def test_caught_error_ends_with_its_arm(case: str, tmp_path: Path) -> None:
	run = subprocess.run(
		[sys.executable, "lang/tests/codegen/e2e/runner.py", "--timeout", "600", "--summarize", case],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT), "DRIFT_TMP_ROOT": str(tmp_path)}, capture_output=True, text=True, timeout=sanitizer_timeout(600),
	)
	assert run.returncode == 0 and f"{case}: ok" in run.stdout, run.stdout[-3000:] + run.stderr[-3000:]
