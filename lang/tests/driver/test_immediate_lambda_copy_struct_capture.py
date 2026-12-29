# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`captures(copy w)` of a Copy struct or variant that holds a `String`, in an immediately called lambda (LANGUAGE_BUG regression).

A local of the enclosing function owns the copy, and the environment holds a view of it.  The body took the value over as if
the environment owned it: freed twice, and the program was aborted.

The e2e fixture `imm_capture_copy_with_string` prints a value for every use in the body;
`lang/tests/memcheck/test_immediate_lambda_copy_struct_capture.py` runs the same program under Valgrind.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_nested_lambda_captures import ROOT, build

CASE = ROOT / "lang" / "tests" / "codegen" / "e2e" / "imm_capture_copy_with_string"


def test_a_copied_struct_with_a_string_is_released_once(tmp_path: Path) -> None:
	expected = json.loads((CASE / "expected.json").read_text(encoding="utf-8"))
	rc, _, output = build(tmp_path, (CASE / "main.drift").read_text(encoding="utf-8"))
	assert rc == 0, output[:3000]
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout.splitlines()) == (expected["exit_code"], expected["stdout"].splitlines()), run.stderr[:1500]
