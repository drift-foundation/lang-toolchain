"""Driver for the whitebox runtime test of executor handles used after exit has
destroyed the executor (lang/tests/runtime/exec_submit_after_destroy_test.c).

LANGUAGE_BUG regression (runtime): process exit destroys the executors one by one
and freed each record at once.  A fiber still running on a later one, such as an
admission waiter resumed by the shutdown, could submit to, return from an
admission wait on, or wake a fiber of an executor already freed: heap
use-after-free, first seen in drift_exec_submit.  Submitting through the default
handle, which exit clears, reported success and lost the task.

The scenarios fix the order of teardown and access from outside the runtime, so
they need no luck and no sleeps.  A normal build detects the premature free itself.

DRIFT_ASAN=1 builds the test with AddressSanitizer; DRIFT_MEMCHECK=1 runs it under
valgrind, where any block still allocated at the end is an error.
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
_TEST_C = _REPO / "lang" / "tests" / "runtime" / "exec_submit_after_destroy_test.c"
_MEMCHECK = os.environ.get("DRIFT_MEMCHECK") in ("1", "true", "True") and not asan_active()

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="VT runtime is Linux-only")


@pytest.fixture(scope="module")
def binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
	cc = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
	if cc is None:
		pytest.skip("no C compiler available")
	out = tmp_path_factory.mktemp("exec_submit_after_destroy") / "exec_submit_after_destroy_test"
	cmd = [cc, "-O2", "-g", f"-DDRIFT_RT_ABI_VERSION={DRIFT_RT_ABI_VERSION}", f"-I{_RUNTIME}", f"-I{_REPO / 'lang' / 'compiler_infra'}"]
	if asan_active():
		cmd += ["-fsanitize=address", "-fno-omit-frame-pointer"]
	cmd += ["-x", "c", str(_TEST_C), "-x", "assembler-with-cpp", str(_RUNTIME / "posix" / "drift_context.S"), "-lpthread", "-o", str(out)]
	res = subprocess.run(cmd, capture_output=True, text=True, timeout=sanitizer_timeout(120))
	assert res.returncode == 0, f"whitebox test failed to compile:\n{res.stderr[:2000]}"
	return out


@pytest.mark.parametrize("scenario", ["submit", "submit-default", "admission", "home"])
def test_destroyed_executor_stays_safe_to_use(binary: Path, scenario: str) -> None:
	cmd = [str(binary), scenario]
	if _MEMCHECK:
		if shutil.which("valgrind") is None:
			pytest.skip("valgrind not installed")
		cmd = valgrind_cmd("--error-exitcode=97", "--fair-sched=yes", "--leak-check=full", "--show-leak-kinds=all", "--errors-for-leak-kinds=all", *cmd)
	res = subprocess.run(cmd, capture_output=True, text=True, timeout=sanitizer_timeout(60))
	died = f" ({signal.Signals(-res.returncode).name})" if res.returncode < 0 else ""
	assert res.returncode == 0, f"{scenario} failed: rc={res.returncode}{died}\n{res.stdout}\n{res.stderr[-3000:]}"
	assert f"exec-submit-after-destroy {scenario}: ALL-OK" in res.stdout, f"unexpected output: {res.stdout!r}"
