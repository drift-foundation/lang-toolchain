# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Regression (xfail): std.io regular-file open/read/write block the VT carrier.

The stdlib IO contract (clause 1, "No carrier blocking") requires that public IO
never blocks a virtual-thread carrier: a non-pollable syscall must be offloaded
to the shared bounded blocking pool while the calling VT parks.  `std.io`
`FileBuilder.build` (open) and `ConfiguredFile.read` / `ConfiguredFile.write`
instead run `open(2)` / `read(2)` / `write(2)` inline on the carrier, so a
stalled filesystem stalls every VT on that carrier.

Repro: a named FIFO stands in for a stalled NFS/FUSE file (it is only a portable
way to make the syscall wait in the kernel; the fix must not rely on FIFOs being
pollable).  On a SINGLE-carrier executor a "worker" VT enters the blocking
std.io call; a "compute" VT that only returns 7 is then spawned and joined with
a 500ms deadline from main.  If the call parked the worker (contract), compute
runs and main prints `live`.  If the call pinned the carrier (defect), compute
cannot run, the join times out and main prints `carrier-blocked`.  The harness
releases the FIFO only after main has printed its verdict, so the stall is
bounded by the harness, not by a sleep, and the worker then completes normally.

  - open:  FIFO with no writer; `open(O_RDONLY)` waits for a writer.
  - read:  FIFO with a silent writer; `read` waits for data.
  - write: FIFO with a reader that does not drain; a 1 MiB `write` waits once the
           pipe buffer is full.

Each case is xfail(strict=True, raises=CarrierBlocked): it XFAILs only for the
defect itself (the compute VT stalled while the std.io call was blocked and the
call then completed normally).  Any other failure (compile error, wrong executor
setup, an IO error from the call, a harness timeout) raises AssertionError or
TimeoutExpired, which `raises=` does not accept, so it fails loudly.  Once the
regular-file syscalls are offloaded, each case passes and strict xfail turns it
into a failure, forcing the marks to be removed.
"""
from __future__ import annotations

import errno
import os
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

# Large enough to overflow any default pipe buffer (64 KiB on Linux, 16-64 KiB
# elsewhere) so a blocking write must wait for the reader.
_WRITE_BYTES = 1024 * 1024


class CarrierBlocked(Exception):
	"""The compute VT could not run while a std.io file syscall was blocked."""


_XFAIL_REASON = ("LANGUAGE_BUG: std.io regular-file {op} runs the syscall inline on the VT carrier "
                 "instead of offloading it to the blocking pool, so a stalled file blocks every VT "
                 "on that carrier (stdlib IO contract clause 1)")


def _xfail(op: str):
	return pytest.mark.xfail(strict=True, raises=CarrierBlocked, reason=_XFAIL_REASON.format(op=op))


_SOURCE = """\
module main;
import std.core as core;
import std.io as io;
import std.concurrent as conc;
import std.sync as sync;
import std.console as cons;
import std.format as fmt;

fn _so() nothrow -> sync.MemoryOrder { return sync.MemoryOrder::SeqCst(); }

pub fn main() nothrow -> Int {
\t// Single carrier (builder defaults to min=max=1): a pinned carrier is then
\t// observable and not masked by a second carrier picking up the compute VT.
\tvar pb = conc.executor_policy_builder();
\tconc.set_default_executor(pb.build_executor());

\t// The worker sets `ready` immediately before the blocking std.io call, with
\t// no yield point in between, so compute is spawned only after the worker has
\t// entered (or, once fixed, parked in) the call.
\tval ready: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
\tval ready_vt = ready.clone();
\tvar worker = conc.spawn<type Int>(core.callback0(| | captures(move ready_vt) => {
__OP__
\t}));
\twhile ready.get().load(_so()) == 0 {
\t\tmatch conc.sleep(conc.Duration(millis = 5)) { Ok(_) => { }, Err(e) => { } }
\t}
\tvar compute = conc.spawn<type Int>(core.callback0(| | => { return 7; }));
\tmatch compute.join_timeout(conc.Duration(millis = 500)) {
\t\tOk(v) => {
\t\t\tif v == 7 { cons.println("live"); } else { cons.println("badval"); }
\t\t},
\t\tErr(e) => {
\t\t\tif e.kind == conc.CONCURRENCY_KIND_TIMEOUT { cons.println("carrier-blocked"); } else { cons.println("joinerr:" + e.kind); }
\t\t}
\t}
\t// The harness releases the FIFO once it has read the verdict line above.
\tmatch worker.join() {
\t\tOk(n) => { cons.println("worker:" + fmt.format_int(n)); },
\t\tErr(e) => { cons.println("worker-joinerr:" + e.kind); }
\t}
\treturn 0;
}
"""

# Worker bodies.  Each returns a positive value on success (open: 1; read and
# write: the byte count) or a value <= 0 (the negated IoError code, or -1000 for
# a zero-byte result); `ready` is stored immediately before the call under test.
_OPEN_OP = """\
\t\tready_vt.get().store(1, _so());
\t\tmatch io.file_builder("__FIFO__").timeout(conc.Duration(millis = 20000)).build() {
\t\t\tOk(f) => { val _c = f.close(); return 1; },
\t\t\tErr(e) => { return 0 - e.code; }
\t\t}
"""

_READ_OP = """\
\t\tmatch io.file_builder("__FIFO__").timeout(conc.Duration(millis = 20000)).build() {
\t\t\tOk(f) => {
\t\t\t\tvar buf = io.buffer(64);
\t\t\t\tready_vt.get().store(1, _so());
\t\t\t\tval r = f.read(buf);
\t\t\t\tval _c = f.close();
\t\t\t\tmatch r {
\t\t\t\t\tOk(n) => { if n > 0 { return n; } return 0 - 1000; },
\t\t\t\t\tErr(e) => { return 0 - e.code; }
\t\t\t\t}
\t\t\t},
\t\t\tErr(e) => { return 0 - e.code; }
\t\t}
"""

_WRITE_OP = """\
\t\tmatch io.file_builder("__FIFO__").read(false).write(true).timeout(conc.Duration(millis = 20000)).build() {
\t\t\tOk(f) => {
\t\t\t\tvar buf = io.buffer(__WRITE_BYTES__);
\t\t\t\tio.buffer_set_len(buf, __WRITE_BYTES__);
\t\t\t\tready_vt.get().store(1, _so());
\t\t\t\tval r = f.write(buf);
\t\t\t\tval _c = f.close();
\t\t\t\tmatch r {
\t\t\t\t\tOk(n) => { if n > 0 { return n; } return 0 - 1000; },
\t\t\t\t\tErr(e) => { return 0 - e.code; }
\t\t\t\t}
\t\t\t},
\t\t\tErr(e) => { return 0 - e.code; }
\t\t}
"""


def _compile(tmp_path: Path, op: str, fifo: Path) -> Path:
	src = tmp_path / "main.drift"
	src.write_text(_SOURCE.replace("__OP__", op).replace("__FIFO__", str(fifo)).replace("__WRITE_BYTES__", str(_WRITE_BYTES)))
	out = tmp_path / "test_bin"
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev",
		 "--stdlib-root", str(ROOT / "stdlib"),
		 str(src), "--entry", "main::main", "-o", str(out)],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120),
	)
	assert res.returncode == 0, f"compile failed: {res.stderr[:600]}"
	assert out.exists()
	return out


def _read_line(fd: int, deadline: float) -> str:
	"""Read one '\\n'-terminated line from a raw pipe fd before `deadline`."""
	data = b""
	while not data.endswith(b"\n"):
		left = deadline - time.monotonic()
		assert left > 0, f"no verdict line from the program before the harness deadline (got {data!r})"
		ready, _, _ = select.select([fd], [], [], left)
		if not ready:
			continue
		chunk = os.read(fd, 1)
		assert chunk, f"program closed stdout before printing a verdict (got {data!r})"
		data += chunk
	return data.decode().rstrip("\n")


def _release_open(fifo: Path, proc: subprocess.Popen, deadline: float) -> None:
	"""Open and close the FIFO's write end once a reader (the blocked open) is
	present; stop early if the program has already exited without one."""
	while proc.poll() is None:
		try:
			os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
			return
		except OSError as e:
			if e.errno != errno.ENXIO or time.monotonic() >= deadline:
				raise
			time.sleep(0.01)


def _drain(fd: int, deadline: float) -> int:
	"""Read the FIFO until EOF (the program closed its write end)."""
	total = 0
	while time.monotonic() < deadline:
		ready, _, _ = select.select([fd], [], [], 0.1)
		if not ready:
			continue
		try:
			chunk = os.read(fd, 65536)
		except BlockingIOError:
			continue
		if not chunk:
			return total
		total += len(chunk)
	raise AssertionError(f"FIFO not closed by the program before the harness deadline ({total} bytes drained)")


def _run_case(tmp_path: Path, kind: str) -> None:
	fifo = tmp_path / "stall.fifo"
	os.mkfifo(fifo)
	op = {"open": _OPEN_OP, "read": _READ_OP, "write": _WRITE_OP}[kind]
	binary = _compile(tmp_path, op, fifo)

	held: list[int] = []
	proc = None
	try:
		if kind == "read":
			# A silent writer: open() returns at once, read() waits for data.
			rfd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
			held.append(os.open(fifo, os.O_WRONLY))
			os.close(rfd)
		elif kind == "write":
			# A reader that does not drain: write() waits once the pipe is full.
			held.append(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK))

		proc = subprocess.Popen([str(binary)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		deadline = time.monotonic() + sanitizer_timeout(20)
		verdict = _read_line(proc.stdout.fileno(), deadline)

		# Release the stall so the worker completes and the program exits.
		drained = None
		if kind == "open":
			_release_open(fifo, proc, deadline)
		elif kind == "read":
			os.write(held[0], b"x")
			os.close(held.pop())
		else:
			drained = _drain(held[0], deadline)

		out, err = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
		lines = [verdict] + out.decode().splitlines()
		detail = f"rc={proc.returncode} stdout={lines!r} stderr={err.decode()[:400]!r}"
		assert proc.returncode == 0, detail
		# The worker must have completed the std.io call successfully after the
		# release: the stall came from the FIFO, not from an IO error.  read
		# returns the one released byte; write may be partial (Ok(n) is a byte
		# count), and the harness must have drained exactly what was written.
		expected = {"open": ["worker:1"], "read": ["worker:1"], "write": [f"worker:{drained}"]}[kind]
		assert lines[1:] == expected, detail
		if drained is not None:
			assert 0 < drained <= _WRITE_BYTES, f"drained {drained} bytes; {detail}"
		if verdict == "carrier-blocked":
			raise CarrierBlocked(f"compute VT stalled while std.io {kind} was blocked; {detail}")
		assert verdict == "live", detail
	finally:
		if proc is not None and proc.poll() is None:
			proc.kill()
			proc.wait()
		if proc is not None:
			proc.stdout.close()
			proc.stderr.close()
		for fd in held:
			os.close(fd)
		if fifo.exists():
			fifo.unlink()


@_xfail("open")
def test_std_io_file_open_does_not_block_carrier(tmp_path: Path) -> None:
	"""FileBuilder.build on a stalled path must park the VT, not pin the carrier."""
	_run_case(tmp_path, "open")


@_xfail("read")
def test_std_io_file_read_does_not_block_carrier(tmp_path: Path) -> None:
	"""ConfiguredFile.read on a stalled file must park the VT, not pin the carrier."""
	_run_case(tmp_path, "read")


@_xfail("write")
def test_std_io_file_write_does_not_block_carrier(tmp_path: Path) -> None:
	"""ConfiguredFile.write on a stalled file must park the VT, not pin the carrier."""
	_run_case(tmp_path, "write")
