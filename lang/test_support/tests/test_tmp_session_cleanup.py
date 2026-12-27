# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Lifecycle of the test session temp root (`drift_tmp.TmpSession`).

Every session here runs in a subprocess against a fake base directory:
through a small script, through the real root `conftest.py` (copied next to
a throwaway test file, so its `build/tmp` is a fake one), and through each
standalone runner's real `main()` (copied into a fake repo tree, with the
compile work stubbed out).
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lang.test_support.drift_tmp import RETENTION_DAYS, prune_old_sessions

_REPO = Path(__file__).resolve().parents[3]
_E2E = "lang/tests/codegen/e2e"
_DAY = 86400
_KEPT = "session temp root kept: "


def _env(**extra: str) -> dict[str, str]:
	"""The ambient environment without the outer session's temp settings."""
	drop = ("DRIFT_TMP_ROOT", "DRIFT_KEEP_TMP", "PYTEST_DEBUG_TEMPROOT", "TMPDIR", "PYTEST_ADDOPTS")
	env = {k: v for k, v in os.environ.items() if k not in drop and not k.startswith("PYTEST_XDIST")}
	env.update(PYTHONPATH=str(_REPO), PYTHONDONTWRITEBYTECODE="1", **extra)
	return env


def _run(argv: list[str], cwd: Path, **extra: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run([sys.executable, *argv], cwd=cwd, env=_env(**extra), text=True, capture_output=True, timeout=120)


def _sessions(base: Path) -> list[Path]:
	return sorted(base.glob("session-*")) if base.exists() else []


def _assert_kept(base: Path, stderr: str) -> Path:
	(root,) = _sessions(base)
	assert stderr.count(_KEPT) == 1, stderr
	assert f"{_KEPT}{root}\n" in stderr
	return root


def _assert_deleted(base: Path, stderr: str) -> None:
	assert base.is_dir()  # the session did run on this base
	assert _sessions(base) == [], stderr
	assert _KEPT not in stderr


# ── TmpSession through a script ─────────────────────────────────────


_SCRIPT = """
import os, signal, sys
from lang.test_support.drift_tmp import begin_session
s = begin_session(sys.argv[1])
s.start()
(s.root / "sub").mkdir()
(s.root / "sub" / "evidence").write_text("x")
"""


def _script(tmp_path: Path, tail: str, **extra: str) -> tuple[Path, subprocess.CompletedProcess[str]]:
	base = tmp_path / "base"
	return base, _run(["-c", _SCRIPT + tail, str(base)], tmp_path, **extra)


def test_clean_session_deletes_its_root(tmp_path: Path) -> None:
	base, res = _script(tmp_path, "s.finish(clean=True)")
	assert res.returncode == 0, res.stderr
	_assert_deleted(base, res.stderr)


def test_clean_session_deletes_unwritable_dirs(tmp_path: Path) -> None:
	base, res = _script(tmp_path, "(s.root / 'sub').chmod(0o500)\ns.finish(clean=True)")
	assert res.returncode == 0, res.stderr
	_assert_deleted(base, res.stderr)


@pytest.mark.parametrize("tail", ["s.finish(clean=False)", "", "raise RuntimeError('crash')", "raise KeyboardInterrupt", "os.kill(os.getpid(), signal.SIGTERM)", "os.kill(os.getpid(), signal.SIGHUP)"])
def test_session_not_known_clean_keeps_and_names_its_root(tmp_path: Path, tail: str) -> None:
	base, res = _script(tmp_path, tail)
	root = _assert_kept(base, res.stderr)
	assert (root / "sub" / "evidence").exists()
	if "SIG" in tail:
		assert res.returncode in (-signal.SIGTERM, -signal.SIGHUP)


def test_existing_directory_of_the_same_name_is_not_adopted(tmp_path: Path) -> None:
	"""Two containers sharing a checkout can have the same pid and second."""
	base = tmp_path / "base"
	script = """
import os, sys, time
from pathlib import Path
time.time = lambda: 2000000000.5
base = Path(sys.argv[1])
for stamp in (2000000000, 2000000001):
	taken = base / f"session-{os.getpid()}-{stamp}"
	taken.mkdir(parents=True)
	(taken / "sentinel").write_text("x")
from lang.test_support.drift_tmp import begin_session
s = begin_session(base)
s.start()
assert os.environ["DRIFT_TMP_ROOT"] == str(s.root) and s.root.is_dir()
print(s.root.name)
s.finish(clean=True)
"""
	res = _run(["-c", script, str(base)], tmp_path)
	assert res.returncode == 0, res.stderr
	left = _sessions(base)
	assert len(left) == 2 and all((d / "sentinel").exists() for d in left)
	assert res.stdout.strip().endswith("-2000000002")
	assert _KEPT not in res.stderr


def test_keep_env_keeps_a_clean_root(tmp_path: Path) -> None:
	base, res = _script(tmp_path, "s.finish(clean=True)", DRIFT_KEEP_TMP="1")
	_assert_kept(base, res.stderr)


def test_forked_child_never_deletes_the_root(tmp_path: Path) -> None:
	base, res = _script(tmp_path, "s.finish(clean=True)\nif os.fork() == 0: sys.exit(0)\nos.wait()\nassert (s.root / 'sub').exists()\nprint('checked')")
	assert "checked" in res.stdout, res.stderr
	_assert_deleted(base, res.stderr)


def test_caller_root_is_never_deleted(tmp_path: Path) -> None:
	caller = tmp_path / "caller"
	outside = tmp_path / "outside"
	outside.mkdir()
	base, res = _script(tmp_path, f"s.own(s.root / 'sub')\ns.own(s.root)\ns.own({str(outside)!r})\n(s.root / 'loose').write_text('x')\ns.finish(clean=True)", DRIFT_TMP_ROOT=str(caller))
	assert res.returncode == 0, res.stderr
	assert [p.name for p in caller.iterdir()] == ["loose"]
	assert outside.is_dir()
	assert not base.exists()


# ── Retention ───────────────────────────────────────────────────────


def _dead_pid() -> int:
	proc = subprocess.Popen([sys.executable, "-c", ""])
	proc.wait()
	return proc.pid


def _old_session(base: Path, pid: int, started_days: float, touched_days: float | None = None) -> Path:
	now = time.time()
	root = base / f"session-{pid}-{int(now - started_days * _DAY)}"
	root.mkdir(parents=True)
	(root / "evidence").write_text("x")
	touched = now - (started_days if touched_days is None else touched_days) * _DAY
	os.utime(root, (touched, touched))
	return root


def test_prune_deletes_only_old_dead_sessions(tmp_path: Path) -> None:
	dead = _dead_pid()
	old = _old_session(tmp_path, dead, RETENTION_DAYS + 1)
	young = _old_session(tmp_path, dead, RETENTION_DAYS - 1)
	live = _old_session(tmp_path, os.getpid(), RETENTION_DAYS + 1)
	active = _old_session(tmp_path, dead, RETENTION_DAYS + 2, touched_days=1)
	long_ago = time.time() - 100 * _DAY
	others = [tmp_path / "session-notes", tmp_path / "perf-protocols-20260805", tmp_path / f"session-{dead}-1-copy"]
	for other in others:
		other.mkdir()
		os.utime(other, (long_ago, long_ago))
	link = tmp_path / f"session-{dead}-1"
	link.symlink_to(others[0])
	assert prune_old_sessions(tmp_path) == [old]
	assert not old.exists()
	for kept in (young, live, active, link, *others):
		assert kept.exists(), kept


def test_prune_of_a_missing_base_is_a_no_op(tmp_path: Path) -> None:
	assert prune_old_sessions(tmp_path / "absent") == []


def test_session_start_prunes_its_base(tmp_path: Path) -> None:
	old = _old_session(tmp_path / "base", _dead_pid(), RETENTION_DAYS + 1)
	base, res = _script(tmp_path, "s.finish(clean=True)")
	assert not old.exists()
	assert "deleting 1 session temp root(s) older than 7 days" in res.stderr
	_assert_deleted(base, res.stderr)


def test_session_in_a_caller_root_does_not_prune(tmp_path: Path) -> None:
	old = _old_session(tmp_path / "base", _dead_pid(), RETENTION_DAYS + 1)
	_script(tmp_path, "s.finish(clean=True)", DRIFT_TMP_ROOT=str(tmp_path / "caller"))
	assert old.exists()


# ── The real conftest.py ────────────────────────────────────────────


_PASS = "def test_a(tmp_path):\n\t(tmp_path / 'f').write_text('x')\n\ndef test_b(tmp_path):\n\tpass\n"
_FAIL = _PASS + "\ndef test_c(tmp_path):\n\tassert False\n"
_FIXTURE_ERROR = _PASS + "\nimport pytest\n\n@pytest.fixture\ndef broken():\n\tyield\n\traise RuntimeError\n\ndef test_c(broken):\n\tpass\n"
_INTERRUPT = _PASS + "\ndef test_c(tmp_path):\n\traise KeyboardInterrupt\n"
_TERMINATED = _PASS + "\nimport os, signal\n\ndef test_c(tmp_path):\n\tos.kill(os.getpid(), signal.SIGTERM)\n\timport time; time.sleep(60)\n"


def _pytest(tmp_path: Path, body: str, *args: str, plugin: str = "", **extra: str) -> tuple[Path, subprocess.CompletedProcess[str]]:
	project = tmp_path / "project"
	project.mkdir()
	shutil.copy2(_REPO / "conftest.py", project / "conftest.py")
	(project / "pytest.ini").write_text("[pytest]\n")
	(project / "test_sample.py").write_text(body)
	(project / "late_plugin.py").write_text(plugin)  # importable: `python -m pytest` runs in project
	return project / "build" / "tmp", _run(["-m", "pytest", "-p", "no:cacheprovider", *args], project, **extra)


_LANES = pytest.mark.parametrize("lane", [("-p", "no:xdist"), ("-n2",)], ids=["serial", "xdist"])


@_LANES
def test_pytest_clean_run_deletes(tmp_path: Path, lane: tuple[str, ...]) -> None:
	base, res = _pytest(tmp_path, _PASS, *lane)
	assert res.returncode == 0, res.stdout + res.stderr
	_assert_deleted(base, res.stderr)


@_LANES
@pytest.mark.parametrize("body", [_FAIL, _FIXTURE_ERROR, "import nonexistent_module\n"], ids=["failure", "error", "collection"])
def test_pytest_bad_run_keeps(tmp_path: Path, body: str, lane: tuple[str, ...]) -> None:
	base, res = _pytest(tmp_path, body, *lane)
	assert res.returncode != 0
	_assert_kept(base, res.stderr)


@pytest.mark.parametrize("body", [_INTERRUPT, _TERMINATED], ids=["ctrl-c", "sigterm"])
def test_pytest_interrupted_run_keeps(tmp_path: Path, body: str) -> None:
	base, res = _pytest(tmp_path, body, "-p", "no:xdist")
	assert res.returncode != 0
	root = _assert_kept(base, res.stderr)
	assert list(root.glob("pytest/*/pytest-0/test_a*/f"))


def test_pytest_late_failure_from_another_hook_keeps(tmp_path: Path) -> None:
	"""The outcome is read after every sessionfinish hook (the lane audit
	in conftest.py fails a session there)."""
	body = _PASS + "\nimport pytest\n\n@pytest.fixture(autouse=True, scope='session')\ndef late(request):\n\tclass P:\n\t\tdef pytest_sessionfinish(self, session):\n\t\t\tsession.exitstatus = 1\n\trequest.config.pluginmanager.register(P())\n"
	base, res = _pytest(tmp_path, body, "-p", "no:xdist")
	assert res.returncode == 1 and "2 passed" in res.stdout, res.stdout
	_assert_kept(base, res.stderr)


@_LANES
@pytest.mark.parametrize("caller_root", [False, True], ids=["own-root", "caller-root"])
@pytest.mark.parametrize("how", ["cleanup", "unconfigure"])
def test_pytest_error_during_unconfigure_keeps(tmp_path: Path, how: str, caller_root: bool, lane: tuple[str, ...]) -> None:
	"""pytest runs these after pytest_sessionfinish, with all tests passed."""
	hook = {"cleanup": "def pytest_configure(config):\n\tif not hasattr(config, 'workerinput'): config.add_cleanup(boom)\n", "unconfigure": "def pytest_unconfigure(config):\n\tif not hasattr(config, 'workerinput'): boom()\n"}[how]
	caller = tmp_path / "caller"
	extra = {"DRIFT_TMP_ROOT": str(caller)} if caller_root else {}
	base, res = _pytest(tmp_path, _PASS, *lane, "-p", "late_plugin", plugin="def boom():\n\traise RuntimeError('late boom')\n\n" + hook, **extra)
	assert res.returncode == 1 and "2 passed" in res.stdout, res.stdout + res.stderr
	assert "RuntimeError: late boom" in res.stderr
	if caller_root:
		root = caller
		assert res.stderr.count(f"{_KEPT}{caller}\n") == 1
	else:
		root = _assert_kept(base, res.stderr)
	assert list(root.glob("pytest/*/pytest-0/**/test_a*/f"))


@_LANES
def test_pytest_in_a_caller_root_deletes_only_its_own_tree(tmp_path: Path, lane: tuple[str, ...]) -> None:
	caller = tmp_path / "caller"
	previous = caller / "pytest" / "previous"
	previous.mkdir(parents=True)
	base, res = _pytest(tmp_path, _PASS, *lane, DRIFT_TMP_ROOT=str(caller))
	assert res.returncode == 0, res.stdout + res.stderr
	assert previous.is_dir()
	assert list(caller.glob("pytest/pytest-of-*")) and not list(caller.glob("pytest/pytest-of-*/pytest-0"))
	assert not base.exists()


# ── The four standalone runners ─────────────────────────────────────


# Loads the copied runner, replaces the build and the per-case work, and runs
# its real main().  argv: runner path, "ok" | "bad", then main()'s arguments.
_RUNNER_DRIVER = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("copied_runner", sys.argv[1])
r = importlib.util.module_from_spec(spec)
sys.modules["copied_runner"] = r
spec.loader.exec_module(r)
ok = sys.argv[2] == "ok"
kind = r.__file__.rsplit("/", 1)[1]
r._build_signed_stdlib = lambda root, **kw: root if kw else (root, root, root, root)
if kind == "runner.py":
	r._run_case_with_timeout = lambda d, *a, **kw: "ok" if ok else "FAIL (stub)"
elif kind == "pkg_consumer_runner.py":
	r._run_case = lambda name, *a: (name, ok, "stub", "")
elif kind == "pex_e2e_runner.py":
	r._run_case = lambda d, *a: (d.name, "ok" if ok else "FAIL (stub)")
else:
	r._run_case = lambda name, *a: (name, ok, "stub")
sys.exit(r.main(sys.argv[3:]))
"""

_RUNNERS = {
	"runner.py": [],
	"pkg_consumer_runner.py": ["--all-cases"],
	"pex_e2e_runner.py": ["--driftc", sys.executable],
	"__ownership_matrix__/pkgb_runner.py": [],
}


def _runner(tmp_path: Path, name: str, outcome: str, *args: str) -> tuple[Path, subprocess.CompletedProcess[str]]:
	repo = tmp_path / "repo"
	copied = repo / _E2E / name
	copied.parent.mkdir(parents=True)
	shutil.copy2(_REPO / _E2E / name, copied)
	case = repo / _E2E / "pkgb_case"
	case.mkdir()
	(case / "main.drift").write_text("")
	(case / "expected.json").write_text("{}")
	drop = {k: "" for k in ("DRIFT_ASAN", "DRIFT_UBSAN", "DRIFT_MEMCHECK", "DRIFT_MASSIF")}
	return repo / "build" / "tmp", _run(["-c", _RUNNER_DRIVER, str(copied), outcome, "-j1", *_RUNNERS[name], *args], tmp_path, **drop)


@pytest.mark.parametrize("name", _RUNNERS)
def test_runner_clean_summary_deletes(tmp_path: Path, name: str) -> None:
	base, res = _runner(tmp_path, name, "ok")
	assert res.returncode == 0, res.stderr
	assert "pkgb_case: " in res.stdout
	_assert_deleted(base, res.stderr)


@pytest.mark.parametrize("name", _RUNNERS)
def test_runner_failed_case_keeps(tmp_path: Path, name: str) -> None:
	"""Also where the exit code hides the failure (no --blocking)."""
	base, res = _runner(tmp_path, name, "bad")
	assert res.returncode == (0 if name in ("pkg_consumer_runner.py", "pex_e2e_runner.py") else 1), res.stderr
	assert "pkgb_case: FAIL" in res.stdout
	_assert_kept(base, res.stderr)


@pytest.mark.parametrize("name", _RUNNERS)
def test_runner_early_error_keeps(tmp_path: Path, name: str) -> None:
	args = {"runner.py": ["-jbad"], "pkg_consumer_runner.py": ["-jbad"], "pex_e2e_runner.py": ["--driftc", str(tmp_path / "absent")]}.get(name, ["-jbad"])
	base, res = _runner(tmp_path, name, "ok", *args)
	assert res.returncode != 0
	_assert_kept(base, res.stderr)
