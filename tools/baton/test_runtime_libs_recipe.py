"""`just runtime-libs` builds with the Python RUNTIME_LIBS_PYTHON names.

The Baton gate (tools/baton/verify.sh) calls the recipe with
RUNTIME_LIBS_PYTHON set to the image venv Python, from a checkout that has
no `.venv`.  A stand-in interpreter records how it was invoked, so this test
checks the recipe's command without building the archives.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_STAND_IN = """#!{python}
import json, os, sys
with open({record!r}, "w") as f:
\tjson.dump({{"argv": sys.argv[1:], "cwd": os.getcwd(), "clang": os.environ.get("DRIFT_RUNTIME_CLANG"), "pythonpath": os.environ.get("PYTHONPATH")}}, f)
"""


def test_runtime_libs_runs_the_python_the_variable_names(tmp_path: Path) -> None:
	just = shutil.which("just")
	assert just is not None, "just is required (tools/baton/verify.sh prerequisite)"
	checkout = tmp_path / "checkout"
	checkout.mkdir()
	shutil.copy2(ROOT / "justfile", checkout / "justfile")
	record = tmp_path / "record.json"
	bindir = tmp_path / "py dir"
	bindir.mkdir()
	stand_in = bindir / "python3"
	stand_in.write_text(_STAND_IN.format(python=sys.executable, record=str(record)))
	stand_in.chmod(0o755)
	clang = tmp_path / "clang"
	clang.write_text("#!/bin/sh\nexit 0\n")
	clang.chmod(0o755)

	env = dict(os.environ)
	result = subprocess.run([just, f"RUNTIME_LIBS_PYTHON={stand_in}", "runtime-libs", str(clang)], cwd=checkout, env=env, text=True, capture_output=True, timeout=120)
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert not (checkout / ".venv").exists()
	assert record.is_file(), "the stand-in interpreter was not run"
	got = json.loads(record.read_text())
	assert Path(got["cwd"]).resolve() == checkout.resolve()
	assert got["clang"] == str(clang)
	assert got["pythonpath"] == "."
	assert got["argv"][0] == "-c"
	code = got["argv"][1]
	assert "from lang.language_runtime import build_runtime_archive" in code
	assert "('default','debug','asan','alloc_track')" in code


def test_runtime_libs_python_defaults_to_checkout_venv() -> None:
	just = shutil.which("just")
	assert just is not None, "just is required (tools/baton/verify.sh prerequisite)"
	result = subprocess.run([just, "--justfile", str(ROOT / "justfile"), "--evaluate", "RUNTIME_LIBS_PYTHON"], cwd=ROOT, text=True, capture_output=True, timeout=60)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "./.venv/bin/python3"
