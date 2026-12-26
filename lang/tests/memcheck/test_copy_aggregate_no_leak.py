# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Valgrind carriers: bare reads of a Copy struct or variant that holds a String neither leak nor touch freed memory.

A bare read of such a value duplicates it (spec §4.1) with a `CopyValue`, a retain of the String.  Each duplicate must
have exactly one owner that releases it: a copy without an owner leaks, a read that is not copied leaves two owners and
the String is freed twice.  The carriers are the e2e fixtures, which cover every by-value position (binding, argument,
branch value, match scrutinee, discarded statement, lambda capture), each reading its source again afterwards.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import valgrind_cmd

ROOT = Path(__file__).resolve().parents[3]
E2E = ROOT / "lang" / "tests" / "codegen" / "e2e"

CASES = [
	"copy_aggregate_bare_read",
	"copy_aggregate_branch_value",
	"copy_aggregate_match_twice",
	"discarded_statement_not_dropped",
	"copy_aggregate_captures",
]


@pytest.mark.parametrize("case", CASES)
def test_copy_aggregate_fixture_is_valgrind_clean(tmp_path: Path, case: str) -> None:
	assert shutil.which("valgrind") is not None, "valgrind required"
	expected = json.loads((E2E / case / "expected.json").read_text(encoding="utf-8"))
	out_bin = tmp_path / "bin"
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), "--allow-unsafe", str(E2E / case / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=ROOT, capture_output=True, text=True, timeout=300,
	)
	assert res.returncode == 0, f"[{case}] compile failed: {res.stderr[:1500]}"

	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", "--error-exitcode=97", f"--log-file={vg_log}", str(out_bin)),
		capture_output=True, text=True, errors="replace", timeout=300,
	)
	log = vg_log.read_text(encoding="utf-8", errors="replace") if vg_log.exists() else ""
	lost = re.search(r"definitely lost: (\d[\d,]*) bytes", log)
	assert (int(lost.group(1).replace(",", "")) if lost else 0) == 0, f"[{case}] a copy has no owner (leak):\n{log[-2000:]}"
	assert not re.search(r"Invalid (read|write|free)", log), f"[{case}] a read was not copied (two owners of one String):\n{log[-2000:]}"
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), log[-2000:]
