# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""SIGUSR2 on a running driftc prints the Python stack on stderr and the compile goes on.

Covered for the front end run as a Python module and for the deployed
`bin/driftc`, where the signal goes to the process the user started.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from tools.deploy.steps.bundle import bundle_compiler, bundle_runtime_archives
from tools.deploy.steps.pex import build_drift_pex, build_driftc_pex, pex_available

ROOT = Path(__file__).resolve().parents[2]

_needs_pex = pytest.mark.skipif(not pex_available() or os.environ.get("DRIFT_DEPLOY_TEST") == "0", reason="pex not installed for the interpreter running pytest, or DRIFT_DEPLOY_TEST=0")

# Compiled with an empty stdlib root: a compile of a second, not of half a minute.
_SOURCE = """\
module main;

pub fn main() nothrow -> Int {
	return 42;
}
"""

# One dump of one thread: its header, then indented lines.
_DUMP = re.compile(r"(?:Current thread|Thread) 0x[0-9a-f]+.*\(most recent call first\):\n(?:  .*\n)*")


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""A deployed tree without a stdlib package; the tests pass an empty --stdlib-root."""
	out = tmp_path_factory.mktemp("stack_dump") / "dist"
	out.mkdir()
	build_driftc_pex(ROOT, out)
	build_drift_pex(ROOT, out)  # bundle_compiler requires both
	bundle_compiler(ROOT, out)
	bundle_runtime_archives(ROOT, out)
	return out


def _launcher_env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
	env = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "PYTHONSAFEPATH", "VIRTUAL_ENV")}
	scie_base = tmp_path_factory.getbasetemp() / "stack_dump_scie"
	return {**env, "SCIE_BASE": str(scie_base)}


def _catches_sigusr2(pid: int) -> bool:
	status = Path(f"/proc/{pid}/status").read_text()
	caught = re.search(r"^SigCgt:\s*([0-9a-f]+)$", status, re.M)
	return caught is not None and bool(int(caught.group(1), 16) >> (signal.SIGUSR2 - 1) & 1)


def _without_build_info(ir: Path) -> str:
	"""The IR, which the linked program is made from, without the build-info stamp, which holds the time of the build."""
	# The stamp is a global of its own and, if the program can read it, a string constant.
	return "".join(line for line in ir.read_text().splitlines(keepends=True) if not line.startswith("@__drift_build_info") and "drift-build-info/v1" not in line)


def _check_signalled_compile(tmp_path: Path, command: list[str], env: dict[str, str], cwd: Path) -> None:
	src = tmp_path / "main.drift"
	src.write_text(_SOURCE)
	(tmp_path / "stdlib").mkdir()
	out, ir = tmp_path / "app", tmp_path / "app.ll"
	argv = [*command, "--dev", "--stdlib-root", str(tmp_path / "stdlib"), str(src), "--entry", "main::main", "-o", str(out)]
	plain = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert plain.returncode == 0, plain.stderr[:2000]
	plain_ir = _without_build_info(ir)
	out.unlink()
	ir.unlink()

	stdout_path, stderr_path = tmp_path / "stdout", tmp_path / "stderr"
	deadline = time.monotonic() + sanitizer_timeout(180)
	with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
		proc = subprocess.Popen(argv, env=env, cwd=cwd, stdout=stdout, stderr=stderr)
		try:
			while proc.poll() is None and not _catches_sigusr2(proc.pid):
				assert time.monotonic() < deadline, "driftc never installed a SIGUSR2 handler"
				time.sleep(0.001)
			assert proc.poll() is None, "driftc ended without a SIGUSR2 handler"
			# From the first moment to the exit, so every phase gets one,
			# the interpreter's own shutdown included.
			while proc.poll() is None:
				assert time.monotonic() < deadline, "driftc did not finish after SIGUSR2"
				proc.send_signal(signal.SIGUSR2)
				time.sleep(0.001)
		finally:
			proc.kill()
			proc.wait()

	err = stderr_path.read_text()
	assert proc.returncode == 0, err[-2000:]
	assert re.search(r'File ".*/lang/driftc/driftc\.py", line \d+ in _run_compile_cli', err), err[:2000]
	assert _DUMP.sub("", err) == plain.stderr
	assert stdout_path.read_text() == plain.stdout
	assert _without_build_info(ir) == plain_ir
	assert subprocess.run([str(out)], timeout=sanitizer_timeout(20)).returncode == 42


@pytest.mark.parametrize("module", ["lang.driftc", "lang.driftc.driftc"])
def test_sigusr2_prints_the_stack_and_the_compile_goes_on(tmp_path: Path, module: str) -> None:
	_check_signalled_compile(tmp_path, [sys.executable, "-m", module], dict(os.environ), ROOT)


@_needs_pex
def test_sigusr2_to_the_deployed_launcher_reaches_the_front_end(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, dist: Path) -> None:
	_check_signalled_compile(tmp_path, [str(dist / "bin" / "driftc")], _launcher_env(tmp_path_factory), tmp_path)


@_needs_pex
def test_deployed_launcher_dumps_before_the_compiler_is_imported(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, dist: Path) -> None:
	"""The first thing imported from lib/compiler already finds the handler installed."""
	tree = tmp_path / "dist"
	(tree / "bin").mkdir(parents=True)
	os.link(dist / "bin" / "driftc", tree / "bin" / "driftc")
	package = tree / "lib" / "compiler" / "lang"
	package.mkdir(parents=True)
	(package / "__init__.py").write_text("import os, signal\nos.kill(os.getpid(), signal.SIGUSR2)\nprint('imported', flush=True)\nraise SystemExit(7)\n")
	res = subprocess.run([str(tree / "bin" / "driftc")], env=_launcher_env(tmp_path_factory), cwd=tmp_path, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert (res.returncode, res.stdout) == (7, "imported\n"), res.stderr[:2000]
	assert "(most recent call first):" in res.stderr
	assert re.search(r'File ".*/pex_entry\.py", line \d+ in main', res.stderr), res.stderr[:2000]
