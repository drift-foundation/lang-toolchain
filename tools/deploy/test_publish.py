# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
Regression tests for the flat deploy layout and rename-based publish.

The deployed toolchain tree must be flat: bin/, lib/, doc/ etc.
live directly under the destination with no inner versioned subdirectory
(drift-VERSION+abiN/) and no ``current`` symlink.

Publication is one rename onto a new or empty dest.  No partial tree is
ever exposed, and nothing existing is ever replaced or deleted.
"""

from __future__ import annotations

import tempfile

import pytest
from lang.test_support.drift_tmp import session_root
from pathlib import Path

from tools.deploy.steps.publish import DestinationNotEmpty, publish_flat


def _make_staged(stage: Path) -> Path:
	"""Create a minimal staged distribution tree."""
	dist = stage / "dist"
	(dist / "bin").mkdir(parents=True)
	(dist / "bin" / "driftc").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
	(dist / "lib" / "compiler").mkdir(parents=True)
	(dist / "lib" / "compiler" / "dummy.py").write_text("# placeholder\n", encoding="utf-8")
	(dist / "doc").mkdir(parents=True)
	(dist / "doc" / "README.md").write_text("# Drift\n", encoding="utf-8")
	return dist


def test_publish_flat_creates_flat_layout() -> None:
	"""After publish, bin/lib/doc live directly under dest — no inner subdirs."""
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dist = _make_staged(tmp / "stage")
		dest = tmp / "deployed"
		publish_flat(dist, dest)

		# Flat structure assertions.
		assert (dest / "bin" / "driftc").exists()
		assert (dest / "lib" / "compiler" / "dummy.py").exists()
		assert (dest / "doc" / "README.md").exists()

		# No versioned subdirectory.
		for child in dest.iterdir():
			assert child.name in ("bin", "lib", "doc"), (
				f"unexpected top-level entry: {child.name}"
			)

		# No 'current' symlink.
		assert not (dest / "current").exists()
		assert not (dest / "current").is_symlink()


def test_publish_flat_no_versioned_subdir() -> None:
	"""No drift-VERSION+abiN/ directory under dest."""
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dist = _make_staged(tmp / "stage")
		dest = tmp / "deployed"
		publish_flat(dist, dest)

		for child in dest.iterdir():
			assert not child.name.startswith("drift-"), (
				f"versioned directory found: {child.name}"
			)


def test_publish_flat_refuses_existing_deploy() -> None:
	"""A second publish into the same dest is refused; the first stays untouched."""
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dest = tmp / "deployed"

		dist1 = _make_staged(tmp / "stage1")
		(dist1 / "lib" / "manifest.json").write_text('{"v": 1}\n', encoding="utf-8")
		publish_flat(dist1, dest)

		dist2 = _make_staged(tmp / "stage2")
		(dist2 / "lib" / "manifest.json").write_text('{"v": 2}\n', encoding="utf-8")
		with pytest.raises(DestinationNotEmpty):
			publish_flat(dist2, dest)

		assert (dest / "lib" / "manifest.json").read_text(encoding="utf-8") == '{"v": 1}\n'
		assert (dist2 / "lib" / "manifest.json").exists(), "refused dist must not be moved"
		assert sorted(p.name for p in tmp.iterdir()) == ["deployed", "stage1", "stage2"]


def test_publish_flat_path_resolution_depth() -> None:
	"""bin/driftc -> parent.parent gives dest root (2-level resolution)."""
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dist = _make_staged(tmp / "stage")
		dest = tmp / "deployed"
		publish_flat(dist, dest)

		driftc = dest / "bin" / "driftc"
		assert driftc.exists()
		# Simulate pex_entry.py resolution: exe.parent.parent == dist_root
		dist_root = driftc.parent.parent
		assert dist_root == dest
		assert (dist_root / "lib" / "compiler" / "dummy.py").exists()


def test_publish_flat_is_single_rename() -> None:
	"""The staged dist directory becomes dest via a single rename, not
	by moving children one-by-one (which would expose partial state)."""
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dist = _make_staged(tmp / "stage")
		dest = tmp / "deployed"

		# After publish, the original dist path must no longer exist
		# (it was renamed to dest, not copied).
		publish_flat(dist, dest)
		assert not dist.exists(), "staged dist should have been renamed away"
		assert dest.is_dir()


def test_publish_flat_into_empty_dest() -> None:
	"""An existing EMPTY dest (the orchestrator pre-creates it) is filled by the rename."""
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmpdir:
		tmp = Path(tmpdir)
		dest = tmp / "deployed"
		dest.mkdir()
		dist = _make_staged(tmp / "stage")
		publish_flat(dist, dest)
		assert (dest / "bin" / "driftc").exists()
		assert not dist.exists()
