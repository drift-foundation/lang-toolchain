from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RUNNER = _REPO_ROOT / "lang" / "tests" / "gdb" / "runner.py"


def _load_runner() -> ModuleType:
	spec = importlib.util.spec_from_file_location("_drift_gdb_runner", _RUNNER)
	assert spec is not None and spec.loader is not None
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


def _run_runner(*args: str, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
	env = os.environ.copy()
	env["PYTHONPATH"] = str(_REPO_ROOT)
	env.update(env_overrides or {})
	return subprocess.run([sys.executable, str(_RUNNER), *args], cwd=_REPO_ROOT, env=env, text=True, capture_output=True)


def test_checked_in_cases_run_or_skip_loudly_without_gdb(tmp_path: Path) -> None:
	"""The runner must find the checked-in cases. With no gdb on PATH it must
	report each one as skipped, with the reason, and must not exit 0."""
	res = _run_runner(env_overrides={"PATH": str(tmp_path), "DRIFT_SANDBOX": ""})
	assert "[gdb] lambda_captures: SKIP (gdb not found" in res.stderr, res.stderr
	summary = res.stderr.split("[ SUMMARY ]", 1)[1]
	assert "Passed: 0, failed: 0, known failures: 0, skipped: " in summary
	assert "lambda_captures: SKIP (gdb not found" in summary
	assert res.returncode == 77, res.stderr


@pytest.mark.parametrize("exists", [True, False])
def test_empty_lane_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], exists: bool) -> None:
	runner = _load_runner()
	case_root = tmp_path / "cases"
	if exists:
		# __pycache__ is not a case.
		(case_root / "__pycache__").mkdir(parents=True)
	monkeypatch.setattr(runner, "CASE_ROOT", case_root)
	assert runner.main([]) == 1
	assert "no gdb cases found" in capsys.readouterr().err


def test_unknown_case_name_is_an_error() -> None:
	res = _run_runner("lambda_captures", "no_such_case")
	assert res.returncode == 1
	assert "unknown gdb case(s): no_such_case" in res.stderr


@pytest.mark.parametrize("gdb_exit, gdb_stdout, want_rc, want_status", [
	(0, "alpha beta", 0, "ok"),
	(0, "alpha", 1, "FAIL (stdout missing: beta)"),
	(3, "alpha beta", 1, "FAIL (gdb exit 3)"),
])
def test_case_verdicts_with_a_fake_gdb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], gdb_exit: int, gdb_stdout: str, want_rc: int, want_status: str) -> None:
	"""Simulated gdb and compile step: pins how the runner maps results to exit codes."""
	runner = _load_runner()
	case = tmp_path / "cases" / "one"
	case.mkdir(parents=True)
	(case / "main.drift").write_text("")
	(case / "expected.json").write_text('{"stdout_contains": ["alpha", "beta"]}')
	monkeypatch.setattr(runner, "CASE_ROOT", tmp_path / "cases")
	monkeypatch.setattr(runner, "_should_skip", lambda expected: None)
	monkeypatch.setattr(runner, "_compile_case", lambda case_dir, out_bin: (0, ""))
	monkeypatch.setattr(runner, "_run_gdb", lambda case_dir, bin_path: (gdb_exit, gdb_stdout, "gdb said why"))
	assert runner.main([]) == want_rc
	err = capsys.readouterr().err
	assert f"[gdb] one: {want_status}" in err
	assert ("gdb said why" in err) == (gdb_exit != 0)


@pytest.mark.parametrize("compile_rc, gdb_exit, gdb_stdout, want_rc, want_status", [
	(0, 1, "defect X", 0, "KNOWN FAILURE: compiler lacks X"),
	(0, 0, "defect X", 0, "KNOWN FAILURE: compiler lacks X"),
	(0, 0, "alpha", 1, "FAIL (unexpected pass)"),
	(0, 0, "alpha defect X", 1, "FAIL (unexpected pass)"),
	(0, 1, "gdb broke in another way", 1, "FAIL (not the known failure"),
	(2, 1, "defect X", 1, "FAIL (compile)"),
])
def test_known_failure_is_strict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], compile_rc: int, gdb_exit: int, gdb_stdout: str, want_rc: int, want_status: str) -> None:
	"""Simulated gdb and compile step: the entry excuses only the failure it describes."""
	runner = _load_runner()
	case = tmp_path / "cases" / "one"
	case.mkdir(parents=True)
	(case / "main.drift").write_text("")
	(case / "expected.json").write_text('{"stdout_contains": ["alpha"]}')
	(case / "known_failure.json").write_text('{"reason": "compiler lacks X", "output_matches": ["defect [XY]"]}')
	monkeypatch.setattr(runner, "CASE_ROOT", tmp_path / "cases")
	monkeypatch.setattr(runner, "_should_skip", lambda expected: None)
	monkeypatch.setattr(runner, "_compile_case", lambda case_dir, out_bin: (compile_rc, ""))
	monkeypatch.setattr(runner, "_run_gdb", lambda case_dir, bin_path: (gdb_exit, gdb_stdout, ""))
	assert runner.main([]) == want_rc
	summary = capsys.readouterr().err.split("[ SUMMARY ]", 1)[1]
	assert f"one: {want_status}" in summary
	assert f"Passed: 0, failed: {want_rc}, known failures: {1 - want_rc}, skipped: 0" in summary


def test_known_failure_needs_a_reason_and_a_pattern(tmp_path: Path) -> None:
	runner = _load_runner()
	for entry in ('{"reason": "why"}', '{"output_matches": ["x"]}', '{"reason": "why", "output_matches": []}'):
		(tmp_path / "known_failure.json").write_text(entry)
		with pytest.raises(ValueError, match="non-empty"):
			runner._load_known_failure(tmp_path)


def test_lambda_captures_compiles_and_runs(tmp_path: Path) -> None:
	"""Needs no gdb, so the case cannot stop compiling unnoticed on hosts without one."""
	runner = _load_runner()
	out_bin = tmp_path / "prog"
	code, msg = runner._compile_case(runner.CASE_ROOT / "lambda_captures", out_bin)
	assert code == 0, msg
	res = subprocess.run([str(out_bin)], text=True, capture_output=True, timeout=60)
	assert res.returncode == 0, res.stderr


@pytest.mark.skipif(os.environ.get("DRIFT_GDB_TEST") != "1", reason="gdb test requires DRIFT_GDB_TEST=1")
def test_gdb_runner_smoke() -> None:
	"""Runs every checked-in case, not a named one, so new cases are covered."""
	res = _run_runner()
	if res.returncode == 77:
		pytest.skip("gdb lane ran no case: " + "; ".join(line for line in res.stderr.splitlines() if line.startswith("[gdb] ")))
	assert res.returncode == 0, res.stderr
	known = [line for line in res.stderr.splitlines() if line.startswith("[gdb] ") and "KNOWN FAILURE" in line]
	if known:
		pytest.xfail("; ".join(known))
