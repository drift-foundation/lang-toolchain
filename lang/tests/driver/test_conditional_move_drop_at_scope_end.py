# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A value moved on some paths only is destroyed, on the others, when its scope ends (spec §4.12).

If every candidate of a scope's `CleanupHook` was such a value, `cleanup_authoring` put the drops on the edges into the
hook's block.  The statements that follow the `if` are in that block, before the hook, so `destroy` ran before them: a
lock or a lease was released before the code it protects.  No leak or double-free check can see that, so these two e2e
fixtures are compiled in full, run, and compared by their whole output.

The controls are shapes whose order was right before the fix as well.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("case_name", ["conditional_move_drop_at_scope_end", "conditional_move_drop_at_scope_end_controls"])
def test_destroy_runs_after_the_statements_of_the_scope(case_name: str, tmp_path: Path) -> None:
	case = ROOT / "lang" / "tests" / "codegen" / "e2e" / case_name
	expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(case / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == expected["exit_code"], run.stderr
	assert run.stdout.splitlines() == expected["stdout"].splitlines()
