# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Direct tooling and manual cleanup share the same session namespaces."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.test_support import drift_tmp

_REPO = Path(__file__).resolve().parents[3]
_JANITOR = _REPO / "tools" / "drift_janitor.sh"


@pytest.mark.parametrize("setting", ["team", None, "", "/tmp", "/tmp/."])  # drift-tmp-root-audit: allow plain tmp spelling, redirected to fake base
def test_direct_scratch(tmp_path, monkeypatch, setting):
	assert drift_tmp._DEFAULT_BASE == Path("/tmp/drift/ttl/1d")  # drift-tmp-root-audit: allow check namespace origin before redirect
	base = tmp_path / "drift" / "ttl" / "1d"
	team = tmp_path / "team" / "ttl" / "4h"
	monkeypatch.setattr(drift_tmp, "_DEFAULT_BASE", base)
	monkeypatch.delenv("DRIFT_TMP_ROOT", raising=False)
	if setting is None:
		monkeypatch.delenv("TMPDIR", raising=False)
	else:
		monkeypatch.setenv("TMPDIR", str(team) if setting == "team" else setting)

	with drift_tmp.drift_tempdir() as child:
		root = Path(child).parent
		assert root.parent == (team if setting == "team" else base)
		assert root.name.startswith("drift-session-" if setting == "team" else "session-")
		assert os.environ["DRIFT_TMP_ROOT"] == str(root)
		monkeypatch.setenv("TMPDIR", str(tmp_path / "other"))
		assert drift_tmp.session_root() == root

	override = tmp_path / "override"
	monkeypatch.setenv("DRIFT_TMP_ROOT", str(override))
	assert drift_tmp.session_root() == override
	assert override.is_dir()


@pytest.mark.parametrize("mode", ["shared", "shared-explicit", "dedicated"])
def test_janitor_sweeps_only_stale_sessions(tmp_path, monkeypatch, mode):
	bucket = tmp_path / "team scratch"
	bucket.mkdir()
	monkeypatch.setenv("TMPDIR", str(bucket))
	base = tmp_path / "dedicated" if mode == "dedicated" else bucket
	base.mkdir(exist_ok=True)
	args = [] if mode == "shared" else ["--base", str(base)]
	prefix = "session" if mode == "dedicated" else "drift-session"
	stale = base / f"{prefix}-12-34"
	other = base / ("session-not-drift" if mode == "dedicated" else "session-12-34")
	for path in (stale, other, base / "drift-session-other"):
		path.mkdir()
		os.utime(path, (1, 1))
	fresh = base / f"{prefix}-12-35"
	fresh.mkdir()
	link = base / f"{prefix}-12-36"
	link.symlink_to(other)
	os.utime(link, (1, 1), follow_symlinks=False)
	preview = subprocess.check_output([_JANITOR, *args], text=True)
	assert str(stale) in preview and str(other) not in preview
	assert stale.is_dir()
	subprocess.run([_JANITOR, *args, "--apply"], check=True)
	assert not stale.exists()
	assert other.is_dir() and fresh.is_dir() and (base / "drift-session-other").is_dir()
	assert link.is_symlink()


def test_bundled_timing_scratch(tmp_path, monkeypatch):
	"""Run the deploy timing path with bundled lang modules and a fake compiler."""
	from tools.deploy.steps.bundle import bundle_compiler

	(tmp_path / "bin").mkdir()
	for name in ("drift", "driftc"):
		(tmp_path / "bin" / name).touch()
	bundle_compiler(_REPO, tmp_path)
	monkeypatch.delenv("DRIFT_TMP_ROOT", raising=False)
	monkeypatch.setenv("TMPDIR", str(tmp_path))
	code = """
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path[:0] = ['lib/compiler', sys.argv[1]]
from tools.drift_deploy import drift_deploy

def fake_compile(cmd, **kwargs):
    path = Path(cmd[cmd.index("--timing-out") + 1])
    assert path.is_file()
    assert path.parent == Path(kwargs["env"]["DRIFT_TMP_ROOT"])
    print(path)
    return SimpleNamespace(returncode=0)

with patch.object(drift_deploy, 'build_app_cmd', side_effect=lambda art, **kw: kw['extra_flags']), patch.object(drift_deploy.subprocess, 'run', fake_compile):
    drift_deploy._build_app(SimpleNamespace(name='example'), driftc=Path('driftc'), target='test', resolved={}, staged_install=Path('stage'), manifest_dir=Path('.'), package_roots=[], timing=True)
"""
	path = Path(subprocess.check_output([sys.executable, "-I", "-B", "-c", code, str(_REPO)], cwd=tmp_path, text=True).strip())
	assert path.parent.parent == tmp_path and path.parent.name.startswith("drift-session-")
	assert not path.exists()  # Consumed and removed after compilation.


@pytest.mark.parametrize("setting", [None, "/tmp"])
def test_janitor_default_base(monkeypatch, setting):
	if setting is None:
		monkeypatch.delenv("TMPDIR", raising=False)
	else:
		monkeypatch.setenv("TMPDIR", setting)
	help_text = subprocess.check_output([_JANITOR, "--help"], text=True)
	assert str(drift_tmp._DEFAULT_BASE) in help_text
