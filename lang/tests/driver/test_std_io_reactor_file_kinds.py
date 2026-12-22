# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Regression: reactor-class std.io files report `timeout` / `cancelled` per spec.

`doc/design/drift-stdlib-spec.md` (conformance status, `std.io` files): timeout,
cancellation and saturation surface as `"timeout"`, `"cancelled"` and
`"saturated"`; syscall failures as `"errno"`.  The rule holds for every file
class, including files driven by the reactor (FIFOs, pipes, watchable
devices), and a non-positive timeout means "no deadline" for every class.

Before the fix the reactor/FIFO paths of `ConfiguredFile.read` / `write`
reported a passed deadline as `"errno"` / `IO_ERR_WOULD_BLOCK`, treated a
non-positive timeout as "do not wait", and a cancelled virtual thread kept
retrying the I/O on its carrier until the deadline.

Every case runs on a SINGLE carrier; a compute VT spawned while the file call
waits must still run (`live`).  Reactor-class files come from a FIFO opened by
path and from a pipe end inherited by the program (`io.file_from_fd`, which
classifies a pipe as reactor class):

  1. read past a short timeout, no data (FIFO with no writer yet; pipe with a
     silent writer): `timeout` (ETIMEDOUT), promptly;
  2. write to a full FIFO / pipe past the timeout: `timeout` (ETIMEDOUT);
  3. cancelling a VT parked in a reactor-class read (FIFO with a deadline; pipe
     with no deadline): `cancelled` (ECANCELED), promptly, no spin until the
     deadline;
  4. timeout 0: a read waits for a late writer and returns its data;
  5. stream path unchanged: `ConfiguredInputStream.read` on a pipe still
     reports `"errno"` / `IO_ERR_WOULD_BLOCK` at its deadline;
  6. a FIFO whose first writer left and whose second writer is silent: the
     next read parks (no carrier spin on the stale reactor hangup) and reports
     `timeout` at a deadline, or waits for late data / a cancellation with
     timeout 0.

Pool-class behaviour is covered by test_std_io_file_pool.py.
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

_JOIN_DEADLINE_MS = sanitizer_timeout(500)
_ETIMEDOUT = 110
_ECANCELED = 125
_IO_ERR_WOULD_BLOCK = -4095
# Short per-operation deadline for the timeout cases.
_SHORT_MS = 300
# Upper bound on how late a timeout or cancellation may be reported.
_PROMPT_MS = sanitizer_timeout(1000)


def _compile(tmp_path: Path, source: str, name: str = "test_bin") -> Path:
	src = tmp_path / f"{name}.drift"
	src.write_text(source)
	out = tmp_path / name
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--test-build-only",
		 "--stdlib-root", str(ROOT / "stdlib"),
		 str(src), "--entry", "main::main", "-o", str(out)],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120),
	)
	assert res.returncode == 0, f"compile failed: {res.stderr[:800]}"
	assert out.exists()
	return out


_PRELUDE = """\
module main;
import std.core as core;
import std.io as io;
import std.concurrent as conc;
import std.sync as sync;
import lang.thread as thread;
import std.console as cons;
import std.format as fmt;

fn _so() nothrow -> sync.MemoryOrder { return sync.MemoryOrder::SeqCst(); }

fn _ms(ms: Int) nothrow -> conc.Duration { return conc.Duration(millis = ms); }

fn _err(e: &io.IoError) nothrow -> String { return e.kind + ":" + fmt.format_int(e.code); }

fn _nap(ms: Int) nothrow -> Void {
\tmatch conc.sleep(_ms(ms)) { Ok(_) => { }, Err(e) => { } }
}

// One read: `data:<bytes>`, `eof`, or `<kind>:<code>:<elapsed_ms>`.
fn _read_once(f: &io.ConfiguredFile) nothrow -> String {
\tvar b = io.buffer(64);
\tval t0 = thread.now_ms();
\tmatch f.read(b) {
\t\tOk(n) => {
\t\t\tif n == 0 { return "eof"; }
\t\t\treturn "data:" + core.string_from_utf8_bytes(io.buffer_ptr(b), n);
\t\t},
\t\tErr(e) => { return _err(e) + ":" + fmt.format_int(thread.now_ms() - t0); }
\t}
}

// Write 64 KiB chunks until a write fails (the reader never drains):
// `full:<some bytes written 0|1>|<kind>:<code>:<elapsed_ms of the failing write>`.
fn _write_until_err(f: &io.ConfiguredFile) nothrow -> String {
\tvar b = io.buffer(65536);
\tio.buffer_set_len(b, 65536);
\tvar total = 0;
\tvar i = 0;
\twhile i < 256 {
\t\tval t0 = thread.now_ms();
\t\tmatch f.write(b) {
\t\t\tOk(n) => { total = total + n; },
\t\t\tErr(e) => {
\t\t\t\tvar some = "0";
\t\t\t\tif total > 0 { some = "1"; }
\t\t\t\treturn "full:" + some + "|" + _err(e) + ":" + fmt.format_int(thread.now_ms() - t0);
\t\t\t}
\t\t}
\t\ti = i + 1;
\t}
\treturn "never-full:" + fmt.format_int(total);
}

// Map a read result to a code for the cancel cases: 2 = cancelled (ECANCELED),
// 1 = timeout, 3 = data/eof, otherwise 0 - code.
fn _cancel_code(f: &io.ConfiguredFile) nothrow -> Int {
\tvar b = io.buffer(16);
\tmatch f.read(b) {
\t\tOk(n) => { return 3; },
\t\tErr(e) => {
\t\t\tif e.kind == io.IO_ERROR_KIND_CANCELLED and e.code == 125 { return 2; }
\t\t\tif e.kind == io.IO_ERROR_KIND_TIMEOUT { return 1; }
\t\t\treturn 0 - e.code;
\t\t}
\t}
}
"""

# Single carrier; the worker stores `ready` immediately before the waiting call,
# compute is spawned once `ready` is seen and joined with a deadline (`live` /
# `carrier-blocked`).  300ms later main reports whether the worker is still
# waiting (`waiting:1`).  The harness may act on the peer after that line; main
# then joins the worker and prints `worker:<result>`.
_MAIN_JOIN = """
pub fn main() nothrow -> Int {
\tvar pb = conc.executor_policy_builder();
\tconc.set_default_executor(pb.build_executor());
\tval ready: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
\tval ready_vt = ready.clone();
\tval done: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
\tval done_vt = done.clone();
\tvar worker = conc.spawn<type String>(core.callback0(| | captures(move ready_vt, move done_vt) => {
\t\tval r = _work(ready_vt);
\t\tdone_vt.get().store(1, _so());
\t\treturn r;
\t}));
\twhile ready.get().load(_so()) == 0 { _nap(5); }
\tvar compute = conc.spawn<type Int>(core.callback0(| | => { return 7; }));
\tmatch compute.join_timeout(_ms(__JOIN_MS__)) {
\t\tOk(v) => { if v == 7 { cons.println("live"); } else { cons.println("badval"); } },
\t\tErr(e) => { cons.println("carrier-blocked"); }
\t}
\t_nap(300);
\tif done.get().load(_so()) == 0 { cons.println("waiting:1"); } else { cons.println("waiting:0"); }
\tmatch worker.join() { Ok(s) => { cons.println("worker:" + s); }, Err(e) => { cons.println("worker-joinerr"); } }
\treturn 0;
}
"""

# Single carrier; the worker parks in a reactor-class read, compute proves the
# carrier is free, then main cancels the worker and reports the read's result
# code (through a shared slot: join reports the cancellation itself) and the
# cancel-to-join latency.
_MAIN_CANCEL = """
pub fn main() nothrow -> Int {
\tvar pb = conc.executor_policy_builder();
\tconc.set_default_executor(pb.build_executor());
\tval ready: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
\tval ready_vt = ready.clone();
\tval slot: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
\tval slot_vt = slot.clone();
\tvar worker = conc.spawn<type Int>(core.callback0(| | captures(move ready_vt, move slot_vt) => {
\t\tval code = _work(ready_vt);
\t\tslot_vt.get().store(code, _so());
\t\treturn code;
\t}));
\twhile ready.get().load(_so()) == 0 { _nap(5); }
\tvar compute = conc.spawn<type Int>(core.callback0(| | => { return 7; }));
\tmatch compute.join_timeout(_ms(__JOIN_MS__)) {
\t\tOk(v) => { if v == 7 { cons.println("live"); } else { cons.println("badval"); } },
\t\tErr(e) => { cons.println("carrier-blocked"); }
\t}
\t_nap(200);
\tval t0 = thread.now_ms();
\tworker.cancel();
\tval _j = worker.join();
\tval latency = thread.now_ms() - t0;
\tcons.println("code:" + fmt.format_int(slot.get().load(_so())));
\tcons.println("latency:" + fmt.format_int(latency));
\treturn 0;
}
"""

# FIFO read end opened by path (no writer yet), one read.
_FIFO_READ_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tmatch io.file_builder("__FIFO__").timeout(_ms(__TIMEOUT__)).build() {
\t\tOk(f) => {
\t\t\tready.get().store(1, _so());
\t\t\tval r = _read_once(f);
\t\t\tval _c = f.close();
\t\t\treturn r;
\t\t},
\t\tErr(e) => { ready.get().store(1, _so()); return "OPENERR:" + _err(e); }
\t}
}
"""

# Inherited pipe read end, one read.
_PIPE_READ_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tval f = io.file_from_fd(__FD__);
\tval c = io.configure_file(&f, _ms(__TIMEOUT__));
\tready.get().store(1, _so());
\tval r = _read_once(c);
\tval _c = c.close();
\treturn r;
}
"""

# FIFO write end opened by path (the harness holds a reader that never drains).
_FIFO_WRITE_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tmatch io.file_builder("__FIFO__").read(false).write(true).timeout(_ms(__TIMEOUT__)).build() {
\t\tOk(f) => {
\t\t\tready.get().store(1, _so());
\t\t\tval r = _write_until_err(f);
\t\t\tval _c = f.close();
\t\t\treturn r;
\t\t},
\t\tErr(e) => { ready.get().store(1, _so()); return "OPENERR:" + _err(e); }
\t}
}
"""

# Inherited pipe write end (the harness holds the read end and never drains).
_PIPE_WRITE_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tval f = io.file_from_fd(__FD__);
\tval c = io.configure_file(&f, _ms(__TIMEOUT__));
\tready.get().store(1, _so());
\tval r = _write_until_err(c);
\tval _c = c.close();
\treturn r;
}
"""

_FIFO_CANCEL_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> Int {
\tmatch io.file_builder("__FIFO__").timeout(_ms(__TIMEOUT__)).build() {
\t\tOk(f) => {
\t\t\tready.get().store(1, _so());
\t\t\tval code = _cancel_code(f);
\t\t\tval _c = f.close();
\t\t\treturn code;
\t\t},
\t\tErr(e) => { ready.get().store(1, _so()); return 9; }
\t}
}
"""

_PIPE_CANCEL_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> Int {
\tval f = io.file_from_fd(__FD__);
\tval c = io.configure_file(&f, _ms(__TIMEOUT__));
\tready.get().store(1, _so());
\tval code = _cancel_code(c);
\tval _c = c.close();
\treturn code;
}
"""

# Stream path: the same pipe read end read through a ConfiguredInputStream.
_PIPE_STREAM_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tval f = io.file_from_fd(__FD__);
\tval c = io.configure_file(&f, _ms(__TIMEOUT__));
\tval s = io.configured_input_from_file(c, 64);
\tvar b = io.buffer(64);
\tready.get().store(1, _so());
\tval t0 = thread.now_ms();
\tvar out = "";
\tmatch s.read(b) {
\t\tOk(n) => { out = "ok:" + fmt.format_int(n); },
\t\tErr(e) => { out = _err(e) + ":" + fmt.format_int(thread.now_ms() - t0); }
\t}
\tval _c = c.close();
\treturn out;
}
"""


def _source(work: str, main: str, timeout_ms: int, fifo: Path | None = None, fd: int | None = None) -> str:
	src = _PRELUDE + work + main
	src = src.replace("__JOIN_MS__", str(_JOIN_DEADLINE_MS)).replace("__TIMEOUT__", str(timeout_ms))
	if fifo is not None:
		src = src.replace("__FIFO__", str(fifo))
	if fd is not None:
		src = src.replace("__FD__", str(fd))
	return src


def _read_line(fd: int, deadline: float) -> str:
	data = b""
	while not data.endswith(b"\n"):
		left = deadline - time.monotonic()
		assert left > 0, f"no line from the program before the harness deadline (got {data!r})"
		ready, _, _ = select.select([fd], [], [], left)
		if not ready:
			continue
		chunk = os.read(fd, 1)
		assert chunk, f"program closed stdout early (got {data!r})"
		data += chunk
	return data.decode().rstrip("\n")


def _open_writer(fifo: Path, deadline: float) -> int:
	"""Open the FIFO's write end without ever blocking the harness: retry
	ENXIO (no reader) until `deadline`."""
	while True:
		try:
			return os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
		except OSError as e:
			if e.errno != errno.ENXIO or time.monotonic() >= deadline:
				raise
			time.sleep(0.01)


def _run(binary: Path, pass_fds: tuple[int, ...] = (), act=None) -> list[str]:
	"""Run `binary`; if `act` is given, call it after the program's first two
	lines (`live`, `waiting:N`) have been read.  Returns all stdout lines."""
	proc = subprocess.Popen([str(binary)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=pass_fds)
	try:
		deadline = time.monotonic() + sanitizer_timeout(30)
		head: list[str] = []
		if act is not None:
			head.append(_read_line(proc.stdout.fileno(), deadline))
			head.append(_read_line(proc.stdout.fileno(), deadline))
			assert head == ["live", "waiting:1"], f"before the peer acted: {head!r}"
			act(deadline)
		out, err = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
		lines = head + out.decode().splitlines()
		assert proc.returncode == 0, f"rc={proc.returncode} {lines!r} stderr={err.decode()[:400]!r}"
		return lines
	finally:
		if proc.poll() is None:
			proc.kill()
			proc.wait()
		proc.stdout.close()
		proc.stderr.close()


def _worker_fields(lines: list[str]) -> list[str]:
	worker = [ln for ln in lines if ln.startswith("worker:")]
	assert len(worker) == 1, lines
	return worker[0][len("worker:"):].split(":")


def _assert_prompt_timeout(fields: list[str], lines: list[str]) -> None:
	assert fields[:2] == ["timeout", str(_ETIMEDOUT)], lines
	elapsed = int(fields[2])
	assert elapsed >= _SHORT_MS, f"returned before the deadline: {lines!r}"
	assert elapsed < _SHORT_MS + _PROMPT_MS, f"timeout not prompt: {lines!r}"


# ---------------------------------------------------------------------------
# 1. Read past the deadline: `timeout`
# ---------------------------------------------------------------------------

def test_fifo_read_no_writer_times_out(tmp_path: Path) -> None:
	"""FIFO read end with no writer: the read parks on the reactor (compute runs)
	and reports `timeout` (ETIMEDOUT) at its deadline, not `IO_ERR_WOULD_BLOCK`."""
	fifo = tmp_path / "nowriter.fifo"
	os.mkfifo(fifo)
	binary = _compile(tmp_path, _source(_FIFO_READ_WORK, _MAIN_JOIN, _SHORT_MS, fifo=fifo))
	lines = _run(binary)
	assert lines[0] == "live", lines
	_assert_prompt_timeout(_worker_fields(lines), lines)


def test_pipe_read_silent_writer_times_out(tmp_path: Path) -> None:
	"""Pipe read end with a silent writer (read returns EAGAIN): `timeout`."""
	r, w = os.pipe()
	try:
		binary = _compile(tmp_path, _source(_PIPE_READ_WORK, _MAIN_JOIN, _SHORT_MS, fd=r))
		lines = _run(binary, pass_fds=(r,))
	finally:
		os.close(r)
		os.close(w)
	assert lines[0] == "live", lines
	_assert_prompt_timeout(_worker_fields(lines), lines)


# ---------------------------------------------------------------------------
# 2. Write to a full FIFO / pipe past the deadline: `timeout`
# ---------------------------------------------------------------------------

def test_fifo_write_full_times_out(tmp_path: Path) -> None:
	"""FIFO write end whose reader never drains: once the FIFO is full the write
	parks and reports `timeout` (ETIMEDOUT) at its deadline."""
	fifo = tmp_path / "full.fifo"
	os.mkfifo(fifo)
	reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)  # a reader exists, never drains
	try:
		binary = _compile(tmp_path, _source(_FIFO_WRITE_WORK, _MAIN_JOIN, _SHORT_MS, fifo=fifo))
		lines = _run(binary)
	finally:
		os.close(reader)
	assert lines[0] == "live", lines
	fields = _worker_fields(lines)
	assert fields[0] == "full", lines
	assert fields[1] == "1|timeout", lines  # some bytes went in, then the FIFO was full
	assert fields[2] == str(_ETIMEDOUT), lines
	elapsed = int(fields[3])
	assert _SHORT_MS <= elapsed < _SHORT_MS + _PROMPT_MS, lines


def test_pipe_write_full_times_out(tmp_path: Path) -> None:
	"""Pipe write end whose reader never drains: `timeout` once the pipe is full."""
	r, w = os.pipe()
	try:
		binary = _compile(tmp_path, _source(_PIPE_WRITE_WORK, _MAIN_JOIN, _SHORT_MS, fd=w))
		lines = _run(binary, pass_fds=(w,))
	finally:
		os.close(r)
		os.close(w)
	assert lines[0] == "live", lines
	fields = _worker_fields(lines)
	assert fields[0] == "full", lines
	assert fields[1] == "1|timeout", lines
	assert fields[2] == str(_ETIMEDOUT), lines
	elapsed = int(fields[3])
	assert _SHORT_MS <= elapsed < _SHORT_MS + _PROMPT_MS, lines


# ---------------------------------------------------------------------------
# 3. Cancelling a VT parked in a reactor-class read: `cancelled`, promptly
# ---------------------------------------------------------------------------

# A deadline far beyond the prompt bound: a cancelled read that retried until the
# deadline (spinning on the single carrier) would show up as latency ~ deadline.
_CANCEL_DEADLINE_MS = 10000


@pytest.mark.parametrize("kind", ["fifo", "pipe-no-deadline"])
def test_reactor_read_cancel_is_prompt(tmp_path: Path, kind: str) -> None:
	"""Cancel a VT parked in a reactor-class read (FIFO with no writer and a 10 s
	deadline; pipe with a silent writer and no deadline): the read reports
	`cancelled` (ECANCELED) and the cancel completes well before the deadline."""
	if kind == "fifo":
		fifo = tmp_path / "cancel.fifo"
		os.mkfifo(fifo)
		binary = _compile(tmp_path, _source(_FIFO_CANCEL_WORK, _MAIN_CANCEL, _CANCEL_DEADLINE_MS, fifo=fifo))
		lines = _run(binary)
	else:
		r, w = os.pipe()
		try:
			binary = _compile(tmp_path, _source(_PIPE_CANCEL_WORK, _MAIN_CANCEL, 0, fd=r))
			lines = _run(binary, pass_fds=(r,))
		finally:
			os.close(r)
			os.close(w)
	assert lines[0] == "live", lines
	assert lines[1] == "code:2", lines  # cancelled kind with ECANCELED
	latency = int(lines[2].split(":")[1])
	assert latency < _PROMPT_MS, f"cancel did not resume promptly (spin until the deadline?): {lines!r}"
	assert latency < _CANCEL_DEADLINE_MS, lines
	assert len(lines) == 3, lines


# ---------------------------------------------------------------------------
# 4. Timeout 0 means no deadline: a read waits for a late writer
# ---------------------------------------------------------------------------

def test_fifo_read_timeout_zero_waits_for_late_writer(tmp_path: Path) -> None:
	"""FIFO read end, timeout 0, no writer yet: the read does not return
	`IO_ERR_WOULD_BLOCK` at once; it waits (compute runs) and returns the data a
	late writer sends."""
	fifo = tmp_path / "late.fifo"
	os.mkfifo(fifo)
	binary = _compile(tmp_path, _source(_FIFO_READ_WORK, _MAIN_JOIN, 0, fifo=fifo))
	held: list[int] = []

	def act(deadline: float) -> None:
		w = _open_writer(fifo, deadline)
		held.append(w)
		os.write(w, b"late")

	try:
		lines = _run(binary, act=act)
	finally:
		for fd in held:
			os.close(fd)
	assert lines == ["live", "waiting:1", "worker:data:late"], lines


def test_pipe_read_timeout_zero_waits_for_late_data(tmp_path: Path) -> None:
	"""Pipe read end, timeout 0, silent writer: the read waits and returns the
	data written later."""
	r, w = os.pipe()
	try:
		binary = _compile(tmp_path, _source(_PIPE_READ_WORK, _MAIN_JOIN, 0, fd=r))
		lines = _run(binary, pass_fds=(r,), act=lambda deadline: os.write(w, b"late"))
	finally:
		os.close(r)
		os.close(w)
	assert lines == ["live", "waiting:1", "worker:data:late"], lines


# ---------------------------------------------------------------------------
# 5. Stream path unchanged: `errno` / IO_ERR_WOULD_BLOCK at the deadline
# ---------------------------------------------------------------------------

def test_stream_read_on_pipe_keeps_would_block(tmp_path: Path) -> None:
	"""`ConfiguredInputStream.read` (`input_read`) on the same kind of pipe still
	waits until its deadline and reports `"errno"` / `IO_ERR_WOULD_BLOCK`."""
	r, w = os.pipe()
	try:
		binary = _compile(tmp_path, _source(_PIPE_STREAM_WORK, _MAIN_JOIN, _SHORT_MS, fd=r))
		lines = _run(binary, pass_fds=(r,))
	finally:
		os.close(r)
		os.close(w)
	assert lines[0] == "live", lines
	fields = _worker_fields(lines)
	assert fields[:2] == ["errno", str(_IO_ERR_WOULD_BLOCK)], lines
	elapsed = int(fields[2])
	assert _SHORT_MS <= elapsed < _SHORT_MS + _PROMPT_MS, lines


# ---------------------------------------------------------------------------
# 6. A FIFO whose first writer left and a second, silent writer arrived: the
#    next read parks (no carrier spin on a stale hangup)
# ---------------------------------------------------------------------------

# Writer 1's departure latches a hangup on the reactor's watch of the read fd.
# Once writer 2 has opened the FIFO the hangup is over, so the next read must
# park like any other EAGAIN read: the compute VT runs meanwhile, a finite
# deadline reports `timeout`, and with timeout 0 the read waits for late data
# or for a cancellation.  Before the runtime revalidated a latched FIFO hangup
# at registration, every wait returned at once, the read got EAGAIN again and
# the VT spun on the single carrier (until the deadline, or forever with
# timeout 0).
#
# Protocol (main prints a line, the harness acts):
#   `opened`   -> harness opens writer 1, writes "one", creates mark 1;
#   `parked`   -> the worker's second read is registered and parked (the
#                 reactor park counter moved): harness closes writer 1;
#   `eof-step` -> the worker read EOF: harness opens writer 2 (silent) and
#                 creates mark 2; the worker then reads a third time;
#   `live` / `carrier-blocked`, `waiting:N` -> harness acts per mode.
_HUP_PRELUDE = """
fn _await_file(path: String) nothrow -> Void {
\tvar tries = 0;
\twhile tries < 6000 {
\t\tmatch io.file_builder(path).build() {
\t\t\tOk(f) => { val _c = f.close(); return; },
\t\t\tErr(e) => { _nap(5); }
\t\t}
\t\ttries = tries + 1;
\t}
}

fn _await_at_least(a: &core.Arc<sync.AtomicInt>, v: Int) nothrow -> Void {
\twhile a.get().load(_so()) < v { _nap(5); }
}

// Third read: `<result>` as `_read_once`, and the result code in `slot`
// (2 = cancelled/ECANCELED, 1 = timeout, 3 = data/eof, otherwise 0 - code).
fn _read3(f: &io.ConfiguredFile, slot: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tvar b = io.buffer(64);
\tval t0 = thread.now_ms();
\tmatch f.read(b) {
\t\tOk(n) => {
\t\t\tslot.get().store(3, _so());
\t\t\tif n == 0 { return "eof"; }
\t\t\treturn "data:" + core.string_from_utf8_bytes(io.buffer_ptr(b), n);
\t\t},
\t\tErr(e) => {
\t\t\tif e.kind == io.IO_ERROR_KIND_CANCELLED and e.code == 125 { slot.get().store(2, _so()); }
\t\t\telse if e.kind == io.IO_ERROR_KIND_TIMEOUT { slot.get().store(1, _so()); }
\t\t\telse { slot.get().store(0 - e.code, _so()); }
\t\t\treturn _err(e) + ":" + fmt.format_int(thread.now_ms() - t0);
\t\t}
\t}
}

fn _work(step: &core.Arc<sync.AtomicInt>, base: &core.Arc<sync.AtomicInt>, go: &core.Arc<sync.AtomicInt>, computed: &core.Arc<sync.AtomicInt>, slot: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tmatch io.file_builder("__FIFO__").timeout(_ms(__TIMEOUT__)).build() {
\t\tOk(f) => {
\t\t\tstep.get().store(1, _so());
\t\t\t_await_at_least(go, 1);
\t\t\tvar out = _read_once(f);
\t\t\tbase.get().store(thread.reactor_park_blocks(), _so());
\t\t\tstep.get().store(2, _so());
\t\t\tout = out + "|" + _read_once(f);
\t\t\tstep.get().store(3, _so());
\t\t\t_await_at_least(go, 2);
\t\t\tbase.get().store(thread.reactor_park_blocks(), _so());
\t\t\tstep.get().store(4, _so());
\t\t\tout = out + "|" + _read3(f, slot);
\t\t\tout = out + "|computed:" + fmt.format_int(computed.get().load(_so()));
\t\t\tval _c = f.close();
\t\t\treturn out;
\t\t},
\t\tErr(e) => { step.get().store(9, _so()); return "OPENERR:" + _err(e); }
\t}
}

fn _arc0() nothrow -> core.Arc<sync.AtomicInt> { return core.arc<type sync.AtomicInt>(sync.atomic_int(0)); }

pub fn main() nothrow -> Int {
\tvar pb = conc.executor_policy_builder();
\tconc.set_default_executor(pb.build_executor());
\tval step = _arc0();
\tval base = _arc0();
\tval go = _arc0();
\tval computed = _arc0();
\tval slot = _arc0();
\tval done = _arc0();
\tval step_vt = step.clone();
\tval base_vt = base.clone();
\tval go_vt = go.clone();
\tval computed_vt = computed.clone();
\tval slot_vt = slot.clone();
\tval done_vt = done.clone();
\tvar worker = conc.spawn<type String>(core.callback0(| | captures(move step_vt, move base_vt, move go_vt, move computed_vt, move slot_vt, move done_vt) => {
\t\tval r = _work(step_vt, base_vt, go_vt, computed_vt, slot_vt);
\t\tdone_vt.get().store(1, _so());
\t\treturn r;
\t}));
\t_await_at_least(step, 1);
\tif step.get().load(_so()) == 9 { val j = worker.join(); cons.println("openerr"); return 0; }
\tcons.println("opened");
\t_await_file("__MARK1__");
\tgo.get().store(1, _so());
\t_await_at_least(step, 2);
\twhile thread.reactor_park_blocks() <= base.get().load(_so()) { _nap(5); }
\tcons.println("parked");
\t_await_at_least(step, 3);
\tcons.println("eof-step");
\t_await_file("__MARK2__");
\tgo.get().store(2, _so());
\t_await_at_least(step, 4);
\twhile thread.reactor_park_blocks() <= base.get().load(_so()) and done.get().load(_so()) == 0 { _nap(5); }
\tval computed_c = computed.clone();
\tvar compute = conc.spawn<type Int>(core.callback0(| | captures(move computed_c) => {
\t\tcomputed_c.get().store(1, _so());
\t\treturn 7;
\t}));
\tmatch compute.join_timeout(_ms(__JOIN_MS__)) {
\t\tOk(v) => { if v == 7 { cons.println("live"); } else { cons.println("badval"); } },
\t\tErr(e) => { cons.println("carrier-blocked"); }
\t}
\tif done.get().load(_so()) == 0 { cons.println("waiting:1"); } else { cons.println("waiting:0"); }
\tif __CANCEL__ == 1 {
\t\t_nap(200);
\t\tval t0 = thread.now_ms();
\t\tworker.cancel();
\t\tval _j = worker.join();
\t\tcons.println("code:" + fmt.format_int(slot.get().load(_so())));
\t\tcons.println("latency:" + fmt.format_int(thread.now_ms() - t0));
\t\treturn 0;
\t}
\tmatch worker.join() { Ok(s) => { cons.println("worker:" + s); }, Err(e) => { cons.println("worker-joinerr"); } }
\treturn 0;
}
"""

# Finite deadline of the third read: long enough that a read which parks lets
# the compute VT run well before it.
_HUP_DEADLINE_MS = 1500


@pytest.mark.parametrize("mode", ["deadline", "timeout0-late-data", "timeout0-cancel"])
def test_fifo_reopened_after_hangup_read_parks(tmp_path: Path, mode: str) -> None:
	"""FIFO read end; writer 1 writes, the read waits (registered and parked)
	while writer 1 leaves, the next read sees EOF; writer 2 opens and stays
	silent on the same read fd.  The third read parks on the single carrier
	(the compute VT runs during it): with a finite deadline it reports
	`timeout` (ETIMEDOUT) promptly at the deadline; with timeout 0 it stays
	pending until late data arrives (`data:late`) or the VT is cancelled
	(`cancelled`, ECANCELED, promptly)."""
	fifo = tmp_path / "hup.fifo"
	os.mkfifo(fifo)
	mark1 = tmp_path / "mark1"
	mark2 = tmp_path / "mark2"
	timeout_ms = _HUP_DEADLINE_MS if mode == "deadline" else 0
	src = _PRELUDE + _HUP_PRELUDE
	src = src.replace("__JOIN_MS__", str(_JOIN_DEADLINE_MS)).replace("__TIMEOUT__", str(timeout_ms))
	src = src.replace("__FIFO__", str(fifo)).replace("__MARK1__", str(mark1)).replace("__MARK2__", str(mark2))
	src = src.replace("__CANCEL__", "1" if mode == "timeout0-cancel" else "0")
	binary = _compile(tmp_path, src)
	held: list[int] = []
	proc = subprocess.Popen([str(binary)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	try:
		# Bounded harness: a read that spins on the carrier with timeout 0
		# never lets main print `live`.
		deadline = time.monotonic() + sanitizer_timeout(20)
		out_fd = proc.stdout.fileno()
		lines: list[str] = []

		def expect(want: str) -> None:
			lines.append(_read_line(out_fd, deadline))
			assert lines[-1] == want, f"protocol: {lines!r}"

		expect("opened")
		w1 = _open_writer(fifo, deadline)
		held.append(w1)
		os.write(w1, b"one")
		mark1.write_text("1")
		expect("parked")
		os.close(held.pop())  # writer 1 leaves while the read is parked
		expect("eof-step")
		held.append(_open_writer(fifo, deadline))  # writer 2: open, silent
		mark2.write_text("2")
		lines.append(_read_line(out_fd, deadline))
		assert lines[-1] == "live", f"the compute VT did not run during the third read: {lines!r}"
		lines.append(_read_line(out_fd, deadline))
		if mode == "deadline":
			out, err = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
			lines += out.decode().splitlines()
			assert lines[4] == "waiting:1", lines
			assert len(lines) == 6 and lines[5].startswith("worker:"), lines
			parts = lines[5][len("worker:"):].split("|")
			assert parts[:2] == ["data:one", "eof"], lines
			kind, code, elapsed = parts[2].split(":")
			assert [kind, code] == ["timeout", str(_ETIMEDOUT)], lines
			assert _HUP_DEADLINE_MS <= int(elapsed) < _HUP_DEADLINE_MS + _PROMPT_MS, lines
			assert parts[3] == "computed:1", f"the read returned before the compute VT ran: {lines!r}"
		elif mode == "timeout0-late-data":
			assert lines[4] == "waiting:1", lines
			os.write(held[0], b"late")
			out, err = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
			lines += out.decode().splitlines()
			assert lines[5:] == ["worker:data:one|eof|data:late|computed:1"], lines
		else:
			assert lines[4] == "waiting:1", lines
			out, err = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
			lines += out.decode().splitlines()
			assert len(lines) == 7, lines
			assert lines[5] == "code:2", lines  # cancelled kind with ECANCELED
			latency = int(lines[6].split(":")[1])
			assert latency < _PROMPT_MS, f"cancel did not resume promptly: {lines!r}"
		assert proc.returncode == 0, f"rc={proc.returncode} {lines!r} stderr={err.decode()[:400]!r}"
	finally:
		if proc.poll() is None:
			proc.kill()
			proc.wait()
		proc.stdout.close()
		proc.stderr.close()
		for fd in held:
			os.close(fd)
