# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Host flocker contract for the source and deployed test runners and just deps-check."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.deploy.steps.bundle import bundle_dev_tools

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "tools" / "drift_test_run.py"

_FAKE = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FLOCKER_LOG"], "a") as log:
    print(json.dumps(args), file=log)
if "--version" in args:
    print("flocker 9.8.7")
    sys.exit(0)
cmd = args[args.index("--") + 1:]
os.execvp(cmd[0], cmd)
"""


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
	program = tmp_path / "release dir" / "flocker"
	program.parent.mkdir()
	program.write_text(_FAKE)
	program.chmod(0o755)
	monkeypatch.setenv("HOME", str(tmp_path))
	monkeypatch.setenv("FLOCKER", "~/release dir/flocker")
	monkeypatch.setenv("FLOCKER_LOG", str(tmp_path / "calls"))
	monkeypatch.delenv("FLOCKER_DIR", raising=False)
	return program


def _run(tmp_path: Path, runner: Path = RUNNER, *options: str) -> subprocess.CompletedProcess[str]:
	plan = tmp_path / "plan.json"
	jobs = [
		{"id": "compile", "cmd": ["echo", "two words"]},
		{"id": "measure", "cmd": ["true"], "mode": "serial", "group": "bench"},
	]
	plan.write_text(json.dumps({"name": "test", "phases": [{"name": "phase", "jobs": jobs}]}))
	return subprocess.run([sys.executable, str(runner), "--plan", str(plan), "--work-dir", str(tmp_path / "work"), "--jobs", "3", *options], cwd=tmp_path, capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("setting", [None, "", "flocker", "./missing", "./directory", "./nonexec"])
def test_refuse_invalid_flocker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: Path, setting: str | None) -> None:
	(tmp_path / "directory").mkdir()
	(tmp_path / "nonexec").touch()
	monkeypatch.setenv("PATH", f"{host.parent}:{os.environ['PATH']}")
	if setting is None:
		monkeypatch.delenv("FLOCKER")
	else:
		monkeypatch.setenv("FLOCKER", setting)
	runner = _run(tmp_path)
	assert runner.returncode == 2, (runner.stdout, runner.stderr)
	deps = subprocess.run([sys.executable, str(ROOT / "tools" / "deps_check.py")], cwd=tmp_path, capture_output=True, text=True, timeout=30)
	assert deps.returncode == 1
	for result in (runner, deps):
		assert len(result.stderr.splitlines()) == 1, result.stderr
		assert "FLOCKER=" in result.stderr and "/releases/0.4.0/flocker" in result.stderr
	assert not (tmp_path / "calls").exists()
	assert not (tmp_path / "work").exists()


@pytest.mark.parametrize("deployed", [False, True])
def test_flocker_job_argv(tmp_path: Path, host: Path, deployed: bool) -> None:
	runner = RUNNER
	if deployed:
		dist = tmp_path / "dist"
		bundle_dev_tools(ROOT, dist)
		runner = dist / "lib" / "tools" / RUNNER.name
		assert not (dist / "bin" / "flocker").exists()
	result = _run(tmp_path, runner)
	assert result.returncode == 0, (result.stdout, result.stderr)
	assert sorted(json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()) == [
		["--key", "drift-jobs", "-j", "3", "--scope=try", "--pressure-gate", "--", "echo", "two words"],
		["--key", "serial-bench", "-j", "1", "--scope=try", "--pressure-gate", "--", "true"],
	]


def test_local_executable_never_searches_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: Path) -> None:
	(tmp_path / "flocker").symlink_to(host)
	monkeypatch.setenv("FLOCKER", "flocker")
	decoy = tmp_path / "bin" / "flocker"
	decoy.parent.mkdir()
	decoy.write_text("#!/bin/sh\nexit 99\n")
	decoy.chmod(0o755)
	monkeypatch.setenv("PATH", f"{decoy.parent}:{os.environ['PATH']}")
	result = _run(tmp_path)
	assert result.returncode == 0, (result.stdout, result.stderr)
	assert (tmp_path / "calls").exists()


def test_no_flocker_cli_override(tmp_path: Path, host: Path) -> None:
	result = _run(tmp_path, RUNNER, "--flocker", str(host))
	assert result.returncode == 2
	assert "unrecognized arguments: --flocker" in result.stderr


def test_just_deps_check_prints_host_version(tmp_path: Path, host: Path) -> None:
	shutil.copy2(ROOT / "justfile", tmp_path)
	(tmp_path / "tools").symlink_to(ROOT / "tools")
	bindir = tmp_path / ".venv" / "bin"
	bindir.mkdir(parents=True)
	python = bindir / "python3"
	python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
	python.chmod(0o755)
	result = subprocess.run(["just", "deps-check"], cwd=tmp_path, capture_output=True, text=True, timeout=180)
	assert result.returncode == 0, (result.stdout, result.stderr)
	assert "flocker 9.8.7" in result.stdout
	assert json.loads((tmp_path / "calls").read_text()) == ["--scope=try", "--pressure-gate", "--version"]
