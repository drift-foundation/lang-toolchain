# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Every binding has a slot of its own, whatever it is called (LANGUAGE_BUG regressions).

Six e2e fixtures are compiled in full, run, and compared by exit code and whole output (AGENTS.md, Checker / Lowering
Contract rule 3: these are lowering-visible changes, so a checker-only build is not enough).

* `catch_binder_sibling_throw_use`: a catch binder that reuses an earlier arm's name and is used only inside `throw`.
  Lowering found the binder's slot by looking for a read of the name in the arm, and did not look inside `throw`: the
  error was stored in one slot and read from another (`e.n` read 0).  The borrow checker had the same search for
  expression-form arms and reported the binder as uninitialized.
* `catch_binder_unused_shadows_owned_local`: a binder the arm never reads, with the name of an owned local.  The search
  found nothing, so the caught error was stored over the local (internal compiler error).
* `catch_binder_shadows_owned_param`: a catch binder or a nested `val` with the name of an owned parameter got the
  parameter's slot, used or not (internal compiler error).
* `source_names_like_invented_names`: source bindings spelled like the names the compiler invented for its own slots
  shared those slots (internal compiler error, clang type mismatch, Python traceback).
* `param_unread_owner_keeps_its_slot`: an owned parameter that its function never reads, next to catch binders or a
  nested `val` of its name.  The catch binder could be given the parameter's binding id (codegen error), and so the
  parameter's slot.
* `catch_binder_in_lambda_bodies`: a catch binder inside a lambda body, also in a `for` body there, with the name of the
  lambda's own parameter or of a captured one.  It must be neither a capture of the lambda nor in the parameter's slot
  (`param drop disagreement`); and a binder with the name of the receiver of a leading-dot argument.

Each fixture prints the `destroy` of the outer value, so a value stored over another, or destroyed twice, shows in the
output.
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

CASES = [
	"catch_binder_sibling_throw_use",
	"catch_binder_unused_shadows_owned_local",
	"catch_binder_shadows_owned_param",
	"source_names_like_invented_names",
	"param_unread_owner_keeps_its_slot",
	"catch_binder_in_lambda_bodies",
]


@pytest.mark.parametrize("case_name", CASES)
def test_binding_has_its_own_slot(case_name: str, tmp_path: Path) -> None:
	case = ROOT / "lang" / "tests" / "codegen" / "e2e" / case_name
	expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(case / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == expected["exit_code"], f"exit {run.returncode}\nstdout:\n{run.stdout}\nstderr:\n{run.stderr[:1500]}"
	assert run.stdout.splitlines() == expected["stdout"].splitlines()
