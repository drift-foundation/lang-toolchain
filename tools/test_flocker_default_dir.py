# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
flocker's default pool directory is host-wide and does not follow $TMPDIR.

Regression: the default was ``${TMPDIR:-/tmp}/flocker``.  Teams that point
TMPDIR at their own project scratch area each got a private pool for the same
key, so the host-wide cap of the shared ``drift-jobs`` pool silently stopped
applying across them (the host ran out of memory).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from lang.test_support.drift_tmp import session_root

FLOCKER = Path(__file__).resolve().parent.parent / "bin" / "flocker"
DEFAULT_DIR = Path("/tmp/keepers/flocker")


def _env(tmpdir: Path) -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if k != "FLOCKER_DIR"}
	env["TMPDIR"] = str(tmpdir)
	return env


def test_default_dir_ignores_tmpdir() -> None:
	key = f"test-default-dir-{uuid.uuid4().hex[:12]}"
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmp:
		a = Path(tmp) / "a"
		a.mkdir()
		try:
			subprocess.run([str(FLOCKER), "-k", key, "-j", "1", "--", "true"], env=_env(a), check=True, timeout=30)
			assert (DEFAULT_DIR / key / ".size").is_file()
			assert not (a / "flocker").exists(), "pool created under $TMPDIR"
		finally:
			shutil.rmtree(DEFAULT_DIR / key, ignore_errors=True)
			(DEFAULT_DIR / f"{key}.init.lock").unlink(missing_ok=True)


def test_callers_with_different_tmpdirs_share_one_pool() -> None:
	"""A -j 1 slot held by a caller with TMPDIR=A blocks a caller with TMPDIR=B."""
	key = f"test-shared-pool-{uuid.uuid4().hex[:12]}"
	with tempfile.TemporaryDirectory(dir=str(session_root())) as tmp:
		a, b = Path(tmp) / "a", Path(tmp) / "b"
		a.mkdir()
		b.mkdir()
		started = Path(tmp) / "holder-started"
		holder = subprocess.Popen([str(FLOCKER), "-k", key, "-j", "1", "--", "bash", "-c", f": > {started}; sleep 30"], env=_env(a))
		try:
			deadline = time.monotonic() + 20
			while not started.exists():
				assert holder.poll() is None, "holder exited early"
				assert time.monotonic() < deadline, "holder never acquired its slot"
				time.sleep(0.05)
			second = subprocess.run(["timeout", "2", str(FLOCKER), "-k", key, "-j", "1", "--", "true"], env=_env(b), timeout=30)
			assert second.returncode == 124, f"second caller was not blocked (rc={second.returncode}): separate pools"
		finally:
			holder.kill()
			holder.wait(timeout=30)
			shutil.rmtree(DEFAULT_DIR / key, ignore_errors=True)
			(DEFAULT_DIR / f"{key}.init.lock").unlink(missing_ok=True)
