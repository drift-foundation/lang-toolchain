# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Driver for the whitebox runtime test of an abandoned std.io open (lang/tests/runtime/fs_abandoned_open_test.c).

A blocking-pool worker disposed of the descriptor of an abandoned open through the reactor, which may already be destroyed
when the process exits: a use after free.  The test holds the worker until the reactor is gone and pins that the
descriptor is closed without a call into it.  DRIFT_ASAN=1 builds the test with AddressSanitizer.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import asan_active, sanitizer_timeout
from lang.versions import DRIFT_RT_ABI_VERSION

_REPO = Path(__file__).resolve().parents[3]
_RUNTIME = _REPO / "lang" / "language_runtime"
_TEST_C = _REPO / "lang" / "tests" / "runtime" / "fs_abandoned_open_test.c"

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="VT runtime is Linux-only")


@pytest.fixture(scope="module")
def binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
	cc = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
	if cc is None:
		pytest.skip("no C compiler available")
	out = tmp_path_factory.mktemp("fs_abandoned_open") / "fs_abandoned_open_test"
	cmd = [cc, "-O2", "-g", f"-DDRIFT_RT_ABI_VERSION={DRIFT_RT_ABI_VERSION}", f"-I{_RUNTIME}", f"-I{_REPO / 'lang' / 'compiler_infra'}"]
	if asan_active():
		cmd += ["-fsanitize=address", "-fno-omit-frame-pointer"]
	cmd += ["-x", "c", str(_TEST_C), "-x", "assembler-with-cpp", str(_RUNTIME / "posix" / "drift_context.S"), "-lpthread", "-o", str(out)]
	res = subprocess.run(cmd, capture_output=True, text=True, timeout=sanitizer_timeout(120))
	assert res.returncode == 0, f"whitebox test failed to compile:\n{res.stderr[:2000]}"
	return out


@pytest.mark.parametrize("klass", ["pool", "reactor"])
def test_abandoned_open_is_closed_without_the_reactor(binary: Path, tmp_path: Path, klass: str) -> None:
	regular = tmp_path / "data.txt"
	regular.write_text("x", encoding="utf-8")
	# /dev/random is a character device that epoll can watch.
	args = [str(regular), "0"] if klass == "pool" else ["/dev/random", "1"]
	res = subprocess.run([str(binary), *args], capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert (res.returncode, res.stdout) == (0, "rc:0 class:1 reactor gone:1 closed:1 forget calls:0\n"), res.stderr[-2000:]
