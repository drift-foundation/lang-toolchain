"""Driver for the whitebox runtime test of who may resume a VT and who may free
its stack (lang/tests/runtime/vt_carrier_handoff_test.c).

LANGUAGE_BUG regression (runtime): a park that took a latched wake token went on
running although a resumer had already claimed the VT and put it in the run
queue.  When the VT finished before its carrier reached that entry, the carrier
switched onto the finished VT's unmapped stack: SIGSEGV in drift_swapcontext,
seen at process exit with the root VT.  Second window, multi-carrier executors: a
carrier that had only suspended a VT read its state after handing it over and
could free the stack another carrier was running on.

The scripted scenarios force each interleaving from outside the runtime (wrapped
libc calls in the test TU), so they need no luck and no sleeps.  The stress
scenarios use real threads and the real blocking pool.

DRIFT_VT_STRESS_SCALE=N multiplies the stress counts (default 1, a few seconds in
all).  DRIFT_ASAN=1 builds the test with AddressSanitizer; DRIFT_MEMCHECK=1 runs
it under valgrind.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import asan_active, sanitizer_timeout, valgrind_cmd
from lang.versions import DRIFT_RT_ABI_VERSION

# lang/tests/driver/ -> repo root is parents[3] (.../lang/tests/driver/<file>)
_REPO = Path(__file__).resolve().parents[3]
_RUNTIME = _REPO / "lang" / "language_runtime"
_TEST_C = _REPO / "lang" / "tests" / "runtime" / "vt_carrier_handoff_test.c"
_MEMCHECK = os.environ.get("DRIFT_MEMCHECK") in ("1", "true", "True") and not asan_active()

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="VT runtime is Linux-only")


@pytest.fixture(scope="module")
def binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
	cc = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
	if cc is None:
		pytest.skip("no C compiler available")
	out = tmp_path_factory.mktemp("vt_carrier_handoff") / "vt_carrier_handoff_test"
	cmd = [cc, "-O2", "-g", f"-DDRIFT_RT_ABI_VERSION={DRIFT_RT_ABI_VERSION}", f"-I{_RUNTIME}", f"-I{_REPO / 'lang' / 'compiler_infra'}"]
	if asan_active():
		cmd += ["-fsanitize=address", "-fno-omit-frame-pointer"]
	cmd += ["-x", "c", str(_TEST_C), "-x", "assembler-with-cpp", str(_RUNTIME / "posix" / "drift_context.S"), "-lpthread", "-o", str(out)]
	res = subprocess.run(cmd, capture_output=True, text=True, timeout=sanitizer_timeout(120))
	assert res.returncode == 0, f"whitebox test failed to compile:\n{res.stderr[:2000]}"
	return out


def _run(binary: Path, *args: str, timeout: int = 60, **env: str) -> None:
	cmd = [str(binary), *args]
	if _MEMCHECK:
		if shutil.which("valgrind") is None:
			pytest.skip("valgrind not installed")
		cmd = valgrind_cmd("--error-exitcode=97", "--leak-check=full", *cmd)
	res = subprocess.run(cmd, capture_output=True, text=True, timeout=sanitizer_timeout(timeout), env={**os.environ, **env})
	died = f" ({signal.Signals(-res.returncode).name})" if res.returncode < 0 else ""
	assert res.returncode == 0, f"{' '.join(args)} failed: rc={res.returncode}{died}\n{res.stdout}\n{res.stderr[-3000:]}"
	assert f"vt-carrier-handoff {args[0]}: ALL-OK" in res.stdout, f"unexpected output: {res.stdout!r}"


@pytest.mark.parametrize("scenario", ["park", "park-until"])
def test_consumed_wake_leaves_no_run_queue_entry(binary: Path, scenario: str) -> None:
	_run(binary, scenario, DRIFT_TEST_PARK_PAUSE_US="1")


@pytest.mark.parametrize("scenario", ["root-exit", "child-exit"])
def test_finished_vt_is_not_resumed(binary: Path, scenario: str) -> None:
	"""The reported crash (root VT at process exit) and its child-VT twin."""
	_run(binary, scenario, DRIFT_TEST_PARK_PAUSE_US="1")


@pytest.mark.parametrize("scenario", ["handoff", "handoff-direct"])
def test_suspending_carrier_does_not_finish_a_vt_it_handed_over(binary: Path, scenario: str) -> None:
	"""Without the reactor thread the default executor's worker is the poller, so
	handoff-direct is certain to take the in-place resume path."""
	_run(binary, scenario, DRIFT_TEST_NO_REACTOR_THREAD="1" if scenario == "handoff-direct" else "0")


@pytest.mark.parametrize("scenario,count", [("stress", 20000), ("stress-children", 100000), ("stress-wakers", 100000), ("stress-carriers", 200000)])
def test_vt_carrier_handoff_stress(binary: Path, scenario: str, count: int) -> None:
	scale = int(os.environ.get("DRIFT_VT_STRESS_SCALE", "1"))
	if _MEMCHECK:
		count //= 50
	_run(binary, scenario, str(count * scale), timeout=60 * scale)
