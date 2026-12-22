# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Regression: std.io FIFOs never occupy a pool worker and keep blocking semantics.

On Linux `FileBuilder.build` stat()s the path on the blocking pool; a FIFO is not
opened there but nonblocking on the calling virtual thread, and then driven by
the reactor:

  - read end: `read()` returning 0 is a real end of file only if a writer has
    come (poll reports POLLHUP) or data raced in (POLLIN); with no event no
    writer has opened yet, so the VT parks on the reactor until one does;
  - write end: the nonblocking open fails with ENXIO while there is no reader;
    the VT retries with timed parks until a reader opens or the deadline passes.

Program-visible behaviour stays that of a blocking open/read: wait for the peer,
within the deadline.  Every case runs the waiting VT on a SINGLE carrier and
checks that a compute VT on that carrier still runs while it waits.

Cases (mirroring the kernel facts pinned by the Linux FIFO probe):
  - read end, no writer yet: no fake EOF; a late writer's data is read, then EOF
    when it leaves;
  - writer came and left without data: EOF;
  - writer wrote and left: the data, then EOF;
  - write end, no reader: waits, then succeeds once a reader opens;
  - write end, no reader: `timeout` (ETIMEDOUT) at the deadline, and the waits
    hold no pool worker (80 concurrent waiters, more than the pool's 4 workers +
    64 queue, while a std.fs.read_dir is not saturated).
"""
from __future__ import annotations

import errno
import os
import select
import subprocess
import sys
import time
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

_JOIN_DEADLINE_MS = sanitizer_timeout(500)


def _compile(tmp_path: Path, source: str, name: str = "test_bin") -> Path:
	src = tmp_path / f"{name}.drift"
	src.write_text(source)
	out = tmp_path / name
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev",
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
import std.fs as fs;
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
"""

# main: single carrier; the worker stores `ready` immediately before the waiting
# call, compute is spawned once `ready` is seen and joined with a deadline
# (`live` / `carrier-blocked`).  300ms later main reports whether the worker is
# still waiting (`waiting:1`): a fake EOF or a spurious return would show here.
# The harness acts on the FIFO only after that line, then the worker finishes and
# main prints `worker:<result>`.
_MAIN = """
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

# Read end: open (no writer yet), then read until EOF (at most 4 reads),
# returning the reads joined by "|"; a read of 0 is shown as "0".
_READ_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tmatch io.file_builder("__FIFO__").timeout(_ms(20000)).build() {
\t\tOk(f) => {
\t\t\tvar b = io.buffer(64);
\t\t\tvar out = "";
\t\t\tready.get().store(1, _so());
\t\t\tvar i = 0;
\t\t\tvar more = true;
\t\t\twhile more and i < 4 {
\t\t\t\tif i > 0 { out = out + "|"; }
\t\t\t\tmatch f.read(b) {
\t\t\t\t\tOk(n) => {
\t\t\t\t\t\tif n == 0 { out = out + "0"; more = false; }
\t\t\t\t\t\telse { out = out + core.string_from_utf8_bytes(io.buffer_ptr(b), n); }
\t\t\t\t\t},
\t\t\t\t\tErr(e) => { out = out + "ERR:" + _err(e); more = false; }
\t\t\t\t}
\t\t\t\ti = i + 1;
\t\t\t}
\t\t\tval _c = f.close();
\t\t\treturn out;
\t\t},
\t\tErr(e) => { ready.get().store(1, _so()); return "OPENERR:" + _err(e); }
\t}
}
"""

# Write end: open with no reader (waits), write "data", close.
_WRITE_WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tready.get().store(1, _so());
\tmatch io.file_builder("__FIFO__").read(false).write(true).timeout(_ms(20000)).build() {
\t\tOk(f) => {
\t\t\tvar b = io.buffer(4);
\t\t\tio.buffer_write_string(b, "data");
\t\t\tvar out = "";
\t\t\tmatch f.write(b) { Ok(n) => { out = fmt.format_int(n); }, Err(e) => { out = "ERR:" + _err(e); } }
\t\t\tval _c = f.close();
\t\t\treturn out;
\t\t},
\t\tErr(e) => { return "OPENERR:" + _err(e); }
\t}
}
"""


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


def _drain(fd: int, deadline: float) -> bytes:
	data = b""
	while time.monotonic() < deadline:
		ready, _, _ = select.select([fd], [], [], 0.1)
		if not ready:
			continue
		try:
			chunk = os.read(fd, 65536)
		except BlockingIOError:
			continue
		if not chunk:
			return data
		data += chunk
	raise AssertionError(f"FIFO not closed by the program before the harness deadline ({data!r})")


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


def _run_case(tmp_path: Path, work: str, release) -> list[str]:
	fifo = tmp_path / "peer.fifo"
	os.mkfifo(fifo)
	source = (_PRELUDE + work + _MAIN).replace("__FIFO__", str(fifo)).replace("__JOIN_MS__", str(_JOIN_DEADLINE_MS))
	binary = _compile(tmp_path, source)
	proc = None
	held: list[int] = []
	try:
		proc = subprocess.Popen([str(binary)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		deadline = time.monotonic() + sanitizer_timeout(20)
		verdict = _read_line(proc.stdout.fileno(), deadline)
		waiting = _read_line(proc.stdout.fileno(), deadline)
		# Release only a worker that is still waiting for its peer; anything
		# else (a fake EOF, an early error) fails here, before the harness
		# touches the FIFO.
		assert [verdict, waiting] == ["live", "waiting:1"], f"verdict={verdict!r} {waiting!r}"
		extra = release(fifo, held, deadline)
		out, err = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
		lines = [verdict, waiting] + out.decode().splitlines() + extra
		assert proc.returncode == 0, f"rc={proc.returncode} {lines!r} stderr={err.decode()[:400]!r}"
		return lines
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


def test_fifo_read_waits_for_late_writer_then_eof(tmp_path: Path) -> None:
	"""No writer yet: the read parks (no fake EOF) while compute runs; a late
	writer's data is read, and EOF follows when the writer leaves."""
	def release(fifo: Path, held: list[int], deadline: float) -> list[str]:
		w = _open_writer(fifo, deadline)  # the program's read end is open
		held.append(w)
		os.write(w, b"late")
		time.sleep(0.3)  # the next read waits for more data while the writer stays
		os.close(held.pop())
		return []
	lines = _run_case(tmp_path, _READ_WORK, release)
	assert lines == ["live", "waiting:1", "worker:late|0"], lines


def test_fifo_read_writer_came_and_left_is_eof(tmp_path: Path) -> None:
	"""A writer that opens and closes without data ends the stream: EOF."""
	def release(fifo: Path, held: list[int], deadline: float) -> list[str]:
		os.close(_open_writer(fifo, deadline))
		return []
	lines = _run_case(tmp_path, _READ_WORK, release)
	assert lines == ["live", "waiting:1", "worker:0"], lines


def test_fifo_read_writer_wrote_and_left(tmp_path: Path) -> None:
	"""A writer that writes and closes at once: the data, then EOF."""
	def release(fifo: Path, held: list[int], deadline: float) -> list[str]:
		w = _open_writer(fifo, deadline)
		os.write(w, b"yz")
		os.close(w)
		return []
	lines = _run_case(tmp_path, _READ_WORK, release)
	assert lines == ["live", "waiting:1", "worker:yz|0"], lines


def test_fifo_write_end_waits_for_reader(tmp_path: Path) -> None:
	"""No reader: the open waits (compute runs meanwhile), then succeeds once a
	reader opens; the reader gets the data and EOF."""
	def release(fifo: Path, held: list[int], deadline: float) -> list[str]:
		r = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
		held.append(r)
		data = _drain(r, deadline)
		return ["drained:" + data.decode()]
	lines = _run_case(tmp_path, _WRITE_WORK, release)
	assert lines == ["live", "waiting:1", "worker:4", "drained:data"], lines


# 80 VTs (more than 4 pool workers + 64 queue slots) wait on write ends with no
# reader and a 1500ms deadline.  Meanwhile read_dir must not be saturated, and
# only the 80 initial stat jobs ever enter the pool.
_WRITE_TIMEOUT_SOURCE = _PRELUDE + """
fn _open_writer() nothrow -> Int {
\tval t0 = thread.now_ms();
\tmatch io.file_builder("__FIFO__").read(false).write(true).timeout(_ms(1500)).build() {
\t\tOk(f) => { val _c = f.close(); return 0 - 1; },
\t\tErr(e) => {
\t\t\tif e.kind == io.IO_ERROR_KIND_TIMEOUT and e.code == 110 { return thread.now_ms() - t0; }
\t\t\treturn 0 - 1000 - e.code;
\t\t}
\t}
}

pub fn main() nothrow -> Int {
\tvar pb = conc.executor_policy_builder();
\tconc.set_default_executor(pb.build_executor());
\tvar vts: Array<conc.VirtualThread<Int>> = [];
\tvar i = 0;
\twhile i < 80 {
\t\tvts.push(conc.spawn<type Int>(core.callback0(| | => { return _open_writer(); })));
\t\ti = i + 1;
\t}
\t_nap(300);
\tmatch fs.read_dir("__DIR__", _ms(5000)) {
\t\tOk(entries) => { cons.println("read_dir:ok"); },
\t\tErr(e) => { cons.println("read_dir:" + _err(e)); }
\t}
\tvar timeouts = 0;
\tvar min_ms = 1000000;
\tvar max_ms = 0;
\tvar j = 0;
\twhile j < 80 {
\t\tmatch vts[j].join() {
\t\t\tOk(v) => {
\t\t\t\tif v >= 0 {
\t\t\t\t\ttimeouts = timeouts + 1;
\t\t\t\t\tif v < min_ms { min_ms = v; }
\t\t\t\t\tif v > max_ms { max_ms = v; }
\t\t\t\t} else { cons.println("unexpected:" + fmt.format_int(v)); }
\t\t\t},
\t\t\tErr(e) => { cons.println("joinerr"); }
\t\t}
\t\tj = j + 1;
\t}
\tcons.println("timeouts:" + fmt.format_int(timeouts));
\tcons.println("min_ms:" + fmt.format_int(min_ms));
\tcons.println("max_ms:" + fmt.format_int(max_ms));
\tcons.println("pool_file_ops:" + fmt.format_int(thread.fs_test_file_op_entries()));
\treturn 0;
}
"""


def test_fifo_write_end_no_reader_times_out_without_pool_worker(tmp_path: Path) -> None:
	fifo = tmp_path / "noreader.fifo"
	os.mkfifo(fifo)
	try:
		source = _WRITE_TIMEOUT_SOURCE.replace("__FIFO__", str(fifo)).replace("__DIR__", str(tmp_path))
		binary = _compile(tmp_path, source)
		res = subprocess.run([str(binary)], capture_output=True, text=True, timeout=sanitizer_timeout(60))
	finally:
		fifo.unlink()
	assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr[:400]}"
	lines = res.stdout.splitlines()
	assert lines[0] == "read_dir:ok", res.stdout
	assert lines[1] == "timeouts:80", res.stdout
	min_ms = int(lines[2].split(":")[1])
	max_ms = int(lines[3].split(":")[1])
	assert min_ms >= 1500, res.stdout  # never before the deadline
	assert max_ms < 1500 + sanitizer_timeout(1000), res.stdout  # promptly at it
	assert lines[4] == "pool_file_ops:80", res.stdout  # one stat job each, no retries on the pool
	assert len(lines) == 5, res.stdout
