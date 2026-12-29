# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""When an immediately called lambda destroys the values it captured (LANGUAGE_BUG regressions).

They are destroyed after the locals and the parameters of the body, in reverse order of the capture list: a captured lock
guard must outlive what the body does under it.  They were registered for scope exit after the parameters and so destroyed
before them.

A capture that the body moves on one path only (`if k { eat(move z); }`) was never destroyed on the other path when its type
needs a drop flag: the flag was set by a `StoreLocal`, and the capture gets its value by a `MoveFromRef`.

The e2e fixture `imm_capture_destruction_order` prints every `destroy`; `lang/tests/memcheck/test_immediate_lambda_capture_order.py`
runs the same program under Valgrind.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_nested_lambda_captures import ROOT, build

CASE = ROOT / "lang" / "tests" / "codegen" / "e2e" / "imm_capture_destruction_order"


def test_captures_are_destroyed_after_locals_and_parameters(tmp_path: Path) -> None:
	expected = json.loads((CASE / "expected.json").read_text(encoding="utf-8"))
	rc, _, output = build(tmp_path, (CASE / "main.drift").read_text(encoding="utf-8"))
	assert rc == 0, output[:3000]
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout.splitlines()) == (expected["exit_code"], expected["stdout"].splitlines()), run.stderr[:1500]
