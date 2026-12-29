# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Memcheck companions of `lang/tests/driver/test_const_share_copy_places.py`.

The e2e cases print each destructor call, which pins the last owner.  Valgrind pins the rest: no owner reads a freed
`ConstArc` box, no reference count is left over, and a literal that an element leaves early frees its buffer and its keys.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import valgrind_cmd

ROOT = Path(__file__).resolve().parents[3]
E2E = ROOT / "lang" / "tests" / "codegen" / "e2e"


@pytest.mark.parametrize("case", ["constshare_copy_places", "constshare_by_value_reads", "literal_element_leaves_early"])
def test_const_share_duplicates_are_balanced(tmp_path: Path, case: str) -> None:
	out_bin = tmp_path / "bin"
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe", "--stdlib-root", str(ROOT / "stdlib"), str(E2E / case / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=ROOT, capture_output=True, text=True, timeout=300,
	)
	assert res.returncode == 0, res.stderr[:1500]
	log = tmp_path / "valgrind.log"
	subprocess.run(
		valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", f"--log-file={log}", str(out_bin)),
		capture_output=True, text=True, timeout=180,
	)
	text = log.read_text()
	summary = re.search(r"ERROR SUMMARY: (\d+) errors", text)
	assert summary is not None and summary.group(1) == "0", text[-3000:]
