# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Exercise native builds with fake scratch buckets and no ambient test root."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from lang.driftc import driftc
from lang.test_support import drift_tmp
from tools.drift_deploy import drift_build, drift_deploy


@pytest.mark.parametrize("setting", [None, "", "/tmp", "team", "override", "rebuild", "debug"])
def test_clang_scratch(tmp_path, tmp_path_factory, monkeypatch, setting):
	"""Observe the actual clang environment before letting it write anything."""
	clang = shutil.which("clang")
	assert clang
	default = tmp_path / "drift" / "ttl" / "1d"
	team = tmp_path / "team" / "ttl" / "4h"
	override = tmp_path / "caller"
	monkeypatch.setattr(drift_tmp, "_DEFAULT_BASE", default)
	monkeypatch.delenv("DRIFT_TMP_ROOT", raising=False)
	monkeypatch.delenv("TMPDIR", raising=False)
	if not os.getenv("DRIFT_RUNTIME_LIB_CACHE_DIR"):
		monkeypatch.setenv("DRIFT_RUNTIME_LIB_CACHE_DIR", str(tmp_path_factory.getbasetemp() / "clang-runtime"))
	if setting == "override":
		monkeypatch.setenv("DRIFT_TMP_ROOT", str(override))
		monkeypatch.setenv("TMPDIR", "/tmp")
	elif setting == "rebuild":
		monkeypatch.setenv("DRIFT_RUNTIME_LIB_CACHE_DIR", str(tmp_path / "runtime"))
	elif setting is not None and setting != "debug":
		monkeypatch.setenv("TMPDIR", str(team) if setting == "team" else setting)
	before = (os.getenv("TMPDIR"), os.getenv("DRIFT_TMP_ROOT"))
	run = subprocess.run
	observed = []

	def observe(cmd, *args, **kwargs):
		if cmd[0] == clang:
			env = kwargs.get("env", os.environ)
			root = Path(env.get("TMPDIR", ""))
			if setting == "override":
				assert root == override
			else:
				assert root.parent == (team if setting == "team" else default), cmd
				assert root.name.startswith("drift-session-" if setting == "team" else "session-")
			assert root.is_dir()
			observed.append(cmd)
		return run(cmd, *args, **kwargs)

	monkeypatch.setattr(subprocess, "run", observe)
	src = tmp_path / "main.drift"
	src.write_text("module main;\npub fn main() nothrow -> Int { return 7; }\n")
	stdlib = tmp_path / "empty-stdlib"
	stdlib.mkdir()
	out = tmp_path / "program"
	flags = ["--debug-info"] if setting == "debug" else ["--no-debug-info"]
	assert driftc.main([*flags, "--dev", "--stdlib-root", str(stdlib), str(src), "--entry", "main::main", "-o", str(out)]) == 0
	assert any("-c" not in cmd and str(out) in cmd for cmd in observed)
	if setting == "debug":
		assert any("-c" in cmd and "ir" in cmd for cmd in observed)
	if setting == "rebuild":
		assert any("assembler-with-cpp" in cmd for cmd in observed)
	assert (os.getenv("TMPDIR"), os.getenv("DRIFT_TMP_ROOT")) == before
	if setting == "override":
		assert override.is_dir()
	else:
		assert not list((team if setting == "team" else default).iterdir())
	assert run([out], timeout=30).returncode == 7


@pytest.mark.parametrize("tool", [drift_build, drift_deploy])
def test_timed_command_releases_empty_scratch(tmp_path, monkeypatch, tool):
	monkeypatch.delenv("DRIFT_TMP_ROOT", raising=False)
	monkeypatch.setenv("TMPDIR", str(tmp_path))

	def timed_build(args, *rest):
		fd, name = tool.drift_mkstemp(suffix=".timing.json")
		os.close(fd)
		assert Path(name).parent.parent == tmp_path
		Path(name).unlink()
		return 0

	monkeypatch.setattr(tool, "_run_impl", timed_build)
	assert tool.run(["--timing"]) == 0
	assert os.getenv("DRIFT_TMP_ROOT") is None
	assert os.environ["TMPDIR"] == str(tmp_path)
	assert not list(tmp_path.iterdir())


def test_tool_scratch_preserves_evidence_on_error(tmp_path, monkeypatch):
	monkeypatch.setenv("TMPDIR", "/tmp")
	monkeypatch.setenv("DRIFT_TMP_ROOT", "")
	base = tmp_path / "build" / "tmp"
	with pytest.raises(RuntimeError, match="interrupted"):
		with drift_tmp.tool_scratch(base) as root:
			assert root.parent == base
			with drift_tmp.tool_scratch() as nested:
				assert nested == root
			assert root.is_dir()
			(root / "evidence").touch()
			raise RuntimeError("interrupted")
	assert (root / "evidence").is_file()
	assert os.getenv("TMPDIR") == "/tmp"
	assert os.getenv("DRIFT_TMP_ROOT") == ""


@pytest.mark.parametrize("builder", ["deploy", "corpus"])
def test_repo_archive_builds_use_repo_scratch(tmp_path, monkeypatch, builder):
	from lang import language_runtime
	from tools import drift_corpus_fingerprint
	from tools.deploy import deploy

	monkeypatch.delenv("DRIFT_TMP_ROOT", raising=False)
	monkeypatch.setenv("TMPDIR", "/tmp")
	base = tmp_path / "build" / "tmp"
	seen = []

	def fake_archive(root, *, clang, variant):
		scratch = Path(os.environ["TMPDIR"])
		assert scratch.parent == base and scratch.is_dir()
		seen.append(variant)
		archive = root / "runtime.a"
		archive.touch()
		return archive

	monkeypatch.setattr(language_runtime, "build_runtime_archive", fake_archive)
	if builder == "deploy":
		deploy._build_runtime_archives(tmp_path, "clang")
	else:
		drift_corpus_fingerprint.prebuild_runtime(tmp_path)
	assert seen and not list(base.iterdir())
	assert os.getenv("TMPDIR") == "/tmp"
	assert os.getenv("DRIFT_TMP_ROOT") is None
