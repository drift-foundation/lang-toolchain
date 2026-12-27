# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
A deploy never replaces or deletes anything: --dest must be new or empty.

Regression for a deploy given a parent directory (`--dest ~/opt/drift`, which
held certified/ and staged/): the old publish renamed the whole directory to a
backup, renamed the new toolchain into place and deleted the backup.  Every
refusal below must leave the file system exactly as it was.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from lang.test_support.drift_tmp import session_root
from tools.deploy import deploy
from tools.deploy.steps.publish import DestinationNotEmpty, check_dest_is_new, publish_flat


def _make_staged(stage: Path) -> Path:
	dist = stage / "dist"
	(dist / "bin").mkdir(parents=True)
	(dist / "bin" / "driftc").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
	(dist / "lib").mkdir(parents=True)
	(dist / "lib" / "manifest.json").write_text('{"v": "new"}\n', encoding="utf-8")
	return dist


def _snapshot(root: Path) -> dict[str, str]:
	"""Every path under *root* with its file contents (directories as '<dir>')."""
	out: dict[str, str] = {}
	for p in sorted(root.rglob("*")):
		out[str(p.relative_to(root))] = "<dir>" if p.is_dir() else p.read_text(encoding="utf-8")
	return out


def _parent_with_cert_trees(tmp: Path) -> Path:
	"""A directory shaped like ~/opt/drift: certified/ (snapshot + current link) and staged/."""
	root = tmp / "opt-drift"
	snap = root / "certified" / "snapshots" / "run-1" / "toolchain" / "bin"
	snap.mkdir(parents=True)
	(snap / "driftc").write_text("certified\n", encoding="utf-8")
	(root / "certified" / "current").symlink_to(Path("snapshots") / "run-1")
	(root / "staged" / "libs").mkdir(parents=True)
	(root / "staged" / "libs" / "pkg.txt").write_text("staged\n", encoding="utf-8")
	return root


def test_publish_refuses_parent_holding_certified_and_staged() -> None:
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dest = _parent_with_cert_trees(tmp)
		before = _snapshot(dest)
		dist = _make_staged(tmp / "stage")
		with pytest.raises(DestinationNotEmpty, match="certified, staged"):
			publish_flat(dist, dest)
		assert _snapshot(dest) == before
		assert (dist / "bin" / "driftc").exists(), "refused dist must not be moved"
		assert sorted(p.name for p in tmp.iterdir()) == ["opt-drift", "stage"], "no backup or leftover"


def test_publish_refuses_previous_toolchain() -> None:
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dest = tmp / "deployed"
		publish_flat(_make_staged(tmp / "stage1"), dest)
		before = _snapshot(dest)
		with pytest.raises(DestinationNotEmpty):
			publish_flat(_make_staged(tmp / "stage2"), dest)
		assert _snapshot(dest) == before


def test_publish_refuses_dest_that_is_a_file() -> None:
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dest = tmp / "deployed"
		dest.write_text("not a directory\n", encoding="utf-8")
		with pytest.raises(DestinationNotEmpty, match="not a directory"):
			publish_flat(_make_staged(tmp / "stage"), dest)
		assert dest.read_text(encoding="utf-8") == "not a directory\n"


def test_publish_refuses_symlink_dest() -> None:
	"""A symlink is refused even when it points at an empty directory: the rename would replace the link."""
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		(tmp / "empty").mkdir()
		dest = tmp / "deployed"
		dest.symlink_to(tmp / "empty")
		with pytest.raises(DestinationNotEmpty):
			publish_flat(_make_staged(tmp / "stage"), dest)
		assert dest.is_symlink()


def test_check_accepts_missing_and_empty_dest() -> None:
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		check_dest_is_new(tmp / "missing")
		(tmp / "empty").mkdir()
		check_dest_is_new(tmp / "empty")


def test_deploy_main_refuses_before_building(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	"""deploy.main refuses a non-empty --dest before any build step runs."""
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dest = _parent_with_cert_trees(tmp)
		before = _snapshot(dest)

		def _must_not_run(*_a: object, **_k: object) -> None:
			raise AssertionError("a build step ran for a refused --dest")

		monkeypatch.setattr(deploy, "load_deploy_metadata", _must_not_run)
		monkeypatch.setattr(deploy, "_build_runtime_archives", _must_not_run)
		monkeypatch.setattr(deploy, "require_python_floor", lambda: None)
		key = tmp / "seed"
		key.write_text("unused\n", encoding="utf-8")
		rc = deploy.main([
			"--dest", str(dest),
			"--stdlib-author-claim", str(tmp / "claim"),
			"--stdlib-author-pubkey-b64", "AAAA",
			"--certifier-key-file", str(key),
		])
		assert rc == 1
		assert "refusing --dest" in capsys.readouterr().err
		assert _snapshot(dest) == before
