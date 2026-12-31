# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Memcheck companion of `lang/tests/driver/test_std_io_file_shared_close.py`.

Pins that the state shared by the handles and streams of one std.io `File` is freed once, by the last of them, whether
the file was closed through a handle, closed while other handles waited in a read, dropped without a close, dropped by a
cancelled virtual thread or by a carrier, or dropped while the process exits; and that the close job reserved with each
descriptor is freed once.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import asan_active, sanitizer_timeout, valgrind_cmd
from lang.tests.driver.test_std_io_file_shared_close import compile_program, open_high

pytestmark = pytest.mark.skipif(shutil.which("valgrind") is None or asan_active(), reason="valgrind requires a non-ASan binary")

_EXPECTED = {
	"shared-close": ["close1:ok", "reused:true", "read1:errno:9", "read2:errno:9", "write2:errno:9", "close2:ok", "read3:errno:9", "other:ok:8", "otherclose:ok"],
	"close-wakes-reader": ["close1:ok", "reused:true", "reader:errno:9", "prompt:true", "other:ok:8"],
	"shared-regular": ["read1:text:0123", "read2:text:4567", "close2:ok", "reused:true", "read1:errno:9", "close1:ok", "other:ok:8"],
	"drop-loop": ["done"],
	"drop-cancelled": ["done"],
	"two-readers": ["close:ok", "r1:errno:9", "r2:errno:9", "prompt:true"],
	"no-result-slot": ["close:ok", "again:ok", "reused:true", "other:ok:8"],
	"captured-by-unstarted": ["free:true"],
	"stream-loop": ["done"],
	"stream-after-close": ["close1:ok", "reused:true", "stream:errno:9", "other:ok:8"],
	"drop-at-exit": ["kept:true"],
	"open-at-exit": ["kept:true", "opened"],
	"exit-queued-owner": ["queued"],
}


@pytest.fixture(scope="module")
def program(tmp_path_factory: pytest.TempPathFactory) -> Path:
	return compile_program(tmp_path_factory.mktemp("shared_close_mc"))


@pytest.mark.parametrize("scenario", sorted(_EXPECTED))
def test_shared_file_state_is_freed_once(program: Path, tmp_path: Path, scenario: str) -> None:
	data = tmp_path / "data.txt"
	data.write_text("0123456789", encoding="utf-8")
	fd = open_high(data)
	arg = {
		"shared-regular": [str(fd)], "no-result-slot": [str(fd)], "captured-by-unstarted": [str(fd)], "exit-queued-owner": [str(fd)],
		"drop-loop": [str(data)], "drop-cancelled": [str(data)], "stream-loop": [str(data)], "drop-at-exit": [str(data)], "open-at-exit": [str(data)],
	}.get(scenario, [])
	log = tmp_path / "valgrind.log"
	try:
		run = subprocess.run(
			valgrind_cmd("--leak-check=full", "--show-leak-kinds=definite,indirect", "--errors-for-leak-kinds=definite,indirect", f"--log-file={log}", str(program), scenario, *arg),
			capture_output=True, text=True, timeout=sanitizer_timeout(300), pass_fds=(fd,),
		)
	finally:
		os.close(fd)
	text = log.read_text(encoding="utf-8", errors="replace")
	# A crash or an early exit can end with zero reported errors.
	assert (run.returncode, run.stdout.splitlines()) == (0, _EXPECTED[scenario]), (run.stderr[-800:], text[-3000:])
	summary = re.search(r"ERROR SUMMARY: (\d+) errors", text)
	assert summary is not None and summary.group(1) == "0", text[-3000:]
