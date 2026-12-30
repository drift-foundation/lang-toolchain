# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Memcheck companion of `lang/tests/driver/test_operand_through_reference_not_copied.py`.

The e2e case prints each destructor call; valgrind pins that no call operand or constructor field read through a
reference frees a payload that its owner still holds, that every duplicate is released, and that a consumed
`LoggerConfigBuilder` / `ExecutorPolicyBuilder` leaks and double-frees nothing.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from lang.codegen.llvm.test_utils import valgrind_cmd

ROOT = Path(__file__).resolve().parents[3]
CASE = ROOT / "lang" / "tests" / "codegen" / "e2e" / "operand_through_reference_destroyed_once"


def test_operands_through_a_reference_are_balanced(tmp_path: Path) -> None:
	out_bin = tmp_path / "bin"
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe", "--stdlib-root", str(ROOT / "stdlib"), str(CASE / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=ROOT, capture_output=True, text=True, timeout=300,
	)
	assert res.returncode == 0, res.stderr[:1500]
	log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", f"--log-file={log}", str(out_bin)),
		capture_output=True, text=True, timeout=180,
	)
	text = log.read_text()
	expected = json.loads((CASE / "expected.json").read_text(encoding="utf-8"))
	# A crash or an early exit can end with zero reported errors.
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), (run.returncode, run.stdout, text[-3000:])
	summary = re.search(r"ERROR SUMMARY: (\d+) errors", text)
	assert summary is not None and summary.group(1) == "0", text[-3000:]
