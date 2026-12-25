#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from lang.test_support.drift_tmp import session_root

CASE_ROOT = ROOT / "lang" / "tests" / "gdb"
# Exit code when cases were found but every one was skipped. Distinct from 0 so
# a caller cannot mistake "nothing ran" for a pass.
EXIT_ALL_SKIPPED = 77


def _run(cmd: list[str], *, cwd: Path | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
	return subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=timeout)


def _load_expected(path: Path) -> dict:
	if not path.exists():
		return {}
	return json.loads(path.read_text())


def _load_known_failure(case_dir: Path) -> dict | None:
	"""A case whose known_failure.json exists is expected to fail under gdb.

	The entry names the reason and the patterns the gdb output must match, so it
	excuses that one failure only: any other failure, and a pass, fail the lane.
	"""
	path = case_dir / "known_failure.json"
	if not path.exists():
		return None
	entry = json.loads(path.read_text())
	if not entry.get("reason") or not entry.get("output_matches"):
		raise ValueError(f"{path}: needs a non-empty 'reason' and 'output_matches'")
	return entry


def _should_skip(expected: dict) -> str | None:
	if expected.get("sandbox_blocks") and os.environ.get("DRIFT_SANDBOX"):
		return "SKIP (sandbox)"
	if shutil.which("gdb") is None:
		return "SKIP (gdb not found on PATH; install gdb to run this lane)"
	return None


def _compile_case(case_dir: Path, out_bin: Path) -> tuple[int, str]:
	cmd = [
		sys.executable,
		"-m",
		"lang.driftc",
		"--debug-info",
		"--stdlib-root",
		"stdlib",
		str(case_dir / "main.drift"),
		"-o",
		str(out_bin),
	]
	env = os.environ.copy()
	env["PYTHONPATH"] = str(ROOT)
	res = subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True)
	if res.returncode != 0:
		return res.returncode, res.stderr.strip()
	return 0, ""


def _run_gdb(case_dir: Path, bin_path: Path) -> tuple[int, str, str]:
	cmds = case_dir / "gdb.txt"
	cmd = ["gdb", "-q", "-batch", "-x", str(cmds), str(bin_path)]
	res = _run(cmd, cwd=ROOT, timeout=60)
	return res.returncode, res.stdout, res.stderr


def _check_contains(actual: str, required: list[str]) -> str | None:
	missing = [s for s in required if s not in actual]
	if missing:
		return "missing: " + ", ".join(missing)
	return None


def _run_case(case_dir: Path, debug: bool) -> str:
	expected = _load_expected(case_dir / "expected.json")
	skip = _should_skip(expected)
	if skip:
		return skip
	build_dir = session_root(base=ROOT / "build" / "tmp") / "gdb" / case_dir.name
	build_dir.mkdir(parents=True, exist_ok=True)
	out_bin = build_dir / "prog"
	code, msg = _compile_case(case_dir, out_bin)
	if code != 0:
		return f"FAIL (compile): {msg}"
	rc, out, err = _run_gdb(case_dir, out_bin)
	status = _check_gdb_result(expected, rc, out, err, debug)
	# Compile failures returned above: a known failure never excuses them.
	known = _load_known_failure(case_dir)
	if known is None:
		return status
	if status == "ok":
		return "FAIL (unexpected pass): the known failure is gone; delete known_failure.json"
	unmatched = [p for p in known["output_matches"] if not re.search(p, out + "\n" + err)]
	if unmatched:
		return f"FAIL (not the known failure; gdb output does not match: {', '.join(unmatched)})\n{status}"
	return f"KNOWN FAILURE: {known['reason']}" + (f"\n{status}" if debug else "")


def _check_gdb_result(expected: dict, rc: int, out: str, err: str, debug: bool) -> str:
	if rc != 0:
		return f"FAIL (gdb exit {rc})\nstderr:\n{err}" + (f"\nstdout:\n{out}" if debug else "")
	stdout_contains = expected.get("stdout_contains", [])
	stderr_contains = expected.get("stderr_contains", [])
	if stdout_contains:
		missing = _check_contains(out, stdout_contains)
		if missing:
			if debug:
				return f"FAIL (stdout {missing})\nstdout:\n{out}\nstderr:\n{err}"
			return f"FAIL (stdout {missing})"
	if stderr_contains:
		missing = _check_contains(err, stderr_contains)
		if missing:
			if debug:
				return f"FAIL (stderr {missing})\nstdout:\n{out}\nstderr:\n{err}"
			return f"FAIL (stderr {missing})"
	return "ok"


def _discover_cases() -> list[Path]:
	if not CASE_ROOT.is_dir():
		return []
	# Every directory is a case except __pycache__ and the like. One without a
	# main.drift is kept, so it fails to compile instead of being dropped.
	return sorted(d for d in CASE_ROOT.iterdir() if d.is_dir() and not d.name.startswith(("_", ".")))


def main(argv: list[str] | None = None) -> int:
	argv = sys.argv[1:] if argv is None else argv
	debug = "--debug" in argv
	names = {a for a in argv if a != "--debug"}
	case_dirs = _discover_cases()
	if not case_dirs:
		print(f"[gdb] error: no gdb cases found under {CASE_ROOT}", file=sys.stderr)
		return 1
	unknown = sorted(names - {d.name for d in case_dirs})
	if unknown:
		print(f"[gdb] error: unknown gdb case(s): {', '.join(unknown)}", file=sys.stderr)
		return 1
	if names:
		case_dirs = [d for d in case_dirs if d.name in names]
	passed = 0
	failures: list[tuple[Path, str]] = []
	skips: list[tuple[Path, str]] = []
	known: list[tuple[Path, str]] = []
	for case_dir in case_dirs:
		status = _run_case(case_dir, debug=debug)
		if status == "ok":
			passed += 1
		elif status.startswith("SKIP"):
			skips.append((case_dir, status))
		elif status.startswith("KNOWN FAILURE"):
			known.append((case_dir, status))
		else:
			failures.append((case_dir, status))
		print(f"[gdb] {case_dir.name}: {status}", file=sys.stderr)
	print("============[ SUMMARY ]=============", file=sys.stderr)
	print(f"Passed: {passed}, failed: {len(failures)}, known failures: {len(known)}, skipped: {len(skips)}", file=sys.stderr)
	for case_dir, status in failures + known + skips:
		print(f"{case_dir.name}: {status}", file=sys.stderr)
	if failures:
		return 1
	return 0 if passed or known else EXIT_ALL_SKIPPED


if __name__ == "__main__":
	sys.exit(main())
