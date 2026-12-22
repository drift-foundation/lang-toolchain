# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Regression: std.io files run their blocking syscalls on the shared blocking pool.

`FileBuilder.build` (open), `ConfiguredFile.read` / `write` / `close` on a regular
file each run as ONE job on the runtime's bounded blocking pool while the calling
virtual thread parks (stdlib IO contract clause 1).  The job owns its buffers and
a dup of the fd, so an abandoned operation never touches the caller's buffer or a
file that later reuses the fd number.

Pins:
1. Round trips on regular files (create, write, read, append, truncate, EOF,
   reads larger than one chunk) from a spawned VT and from main.
2. Errors: ENOENT, EACCES, EISDIR (open for write, read of a directory), read and
   write after close (EBADF), all as kind `errno`.
3. Timeout, cancellation and saturation with the runtime's file-op stall hook
   (DRIFT_IO_TEST_STALL_MS / DRIFT_IO_TEST_STALL_OPS): prompt `timeout`,
   `cancelled`, `saturated` (4 workers + 64 queue filled behind a worker-entry
   barrier), recovery after the stall, prompt process exit with a job in flight.
4. Abandon safety: a timed-out read and write, the caller's buffer dropped or
   reused, the file closed and another file opened (reusing the fd number): no
   cross-file IO and no memory error.
5. std.fs.read_to_string stays carrier-safe while its file operations stall.
6. memcheck variants of 3 and 4.  As in test_std_fs_read_dir.py, the ASan lane
   covers the same scenarios through the plain (non-valgrind) variants, which run
   the program directly; the valgrind variants skip there.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, asan_active, valgrind_cmd

# A direct `valgrind` invocation needs a non-ASan binary (see test_std_fs_read_dir.py).
_VALGRIND_SKIP = pytest.mark.skipif(
	shutil.which("valgrind") is None or asan_active(),
	reason="valgrind requires a non-ASan binary (ASan shadow memory collides)",
)

ROOT = Path(__file__).resolve().parents[3]

_ETIMEDOUT = 110
_ECANCELED = 125
_EAGAIN = 11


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


def _env(stall_ms: int | None = None, ops: str | None = None) -> dict:
	env = dict(os.environ)
	if stall_ms is not None:
		env["DRIFT_IO_TEST_STALL_MS"] = str(stall_ms)
	if ops is not None:
		env["DRIFT_IO_TEST_STALL_OPS"] = ops
	return env


def _run(binary: Path, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
	return subprocess.run([str(binary)], capture_output=True, text=True,
	                      timeout=sanitizer_timeout(timeout), env=env or dict(os.environ))


def _memcheck(binary: Path, env: dict) -> subprocess.CompletedProcess:
	res = subprocess.run(
		valgrind_cmd("--error-exitcode=99", "--leak-check=full",
		             "--errors-for-leak-kinds=definite", "-q", str(binary)),
		capture_output=True, text=True, timeout=sanitizer_timeout(300), env=env,
	)
	assert res.returncode != 99, f"valgrind found leaks/errors:\n{res.stderr[:1200]}"
	assert res.returncode == 0, f"unexpected exit: rc={res.returncode} stdout={res.stdout!r} stderr={res.stderr[:400]}"
	return res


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

// Write `text` (create; truncate unless appending); returns the byte count or an error tag.
fn _put(path: String, text: String, append: Bool) nothrow -> String {
\tmatch io.file_builder(path).read(false).write(true).create(true).truncate(not append).append(append).timeout(_ms(20000)).build() {
\t\tOk(f) => {
\t\t\tvar b = io.buffer(text.byte_length() + 1);
\t\t\tio.buffer_write_string(b, text);
\t\t\tvar out = "";
\t\t\tmatch f.write(b) { Ok(n) => { out = fmt.format_int(n); }, Err(e) => { out = "ERR:" + _err(e); } }
\t\t\tmatch f.close() { Ok(_) => { }, Err(e) => { out = out + ":CLOSEERR:" + _err(e); } }
\t\t\treturn out;
\t\t},
\t\tErr(e) => { return "OPENERR:" + _err(e); }
\t}
}

// Read the whole file with `chunk`-byte reads; returns the text or an error tag.
fn _get(path: String, chunk: Int) nothrow -> String {
\tmatch io.file_builder(path).timeout(_ms(20000)).build() {
\t\tOk(f) => {
\t\t\tvar out = "";
\t\t\tvar b = io.buffer(chunk);
\t\t\tvar more = true;
\t\t\twhile more {
\t\t\t\tmatch f.read(b) {
\t\t\t\t\tOk(n) => { if n == 0 { more = false; } else { out = out + core.string_from_utf8_bytes(io.buffer_ptr(b), n); } },
\t\t\t\t\tErr(e) => { out = out + "ERR:" + _err(e); more = false; }
\t\t\t\t}
\t\t\t}
\t\t\tmatch f.close() { Ok(_) => { }, Err(e) => { out = out + ":CLOSEERR:" + _err(e); } }
\t\t\treturn out;
\t\t},
\t\tErr(e) => { return "OPENERR:" + _err(e); }
\t}
}
"""


# ---------------------------------------------------------------------------
# 1. Round trips
# ---------------------------------------------------------------------------

_BIG_LEN = 200000


def _big_bytes() -> bytes:
	return bytes((i * 7 + 3) % 251 for i in range(_BIG_LEN))


def _checksum(data: bytes) -> int:
	s = 0
	for i, b in enumerate(data):
		s = (s + b * (i % 7 + 1)) % 1000000007
	return s


_ROUND_TRIP_SOURCE = _PRELUDE + """
// Reads the whole file with `chunk`-byte reads: total bytes, a position-weighted
// checksum (computed the same way by the harness) and the number of reads.
fn _big(path: String, chunk: Int) nothrow -> String {
\tmatch io.file_builder(path).timeout(_ms(20000)).build() {
\t\tOk(f) => {
\t\t\tvar b = io.buffer(chunk);
\t\t\tvar total = 0;
\t\t\tvar sum = 0;
\t\t\tvar reads = 0;
\t\t\tvar more = true;
\t\t\twhile more {
\t\t\t\tmatch f.read(b) {
\t\t\t\t\tOk(n) => {
\t\t\t\t\t\tif n == 0 { more = false; } else {
\t\t\t\t\t\t\treads = reads + 1;
\t\t\t\t\t\t\tvar k = 0;
\t\t\t\t\t\t\twhile k < n {
\t\t\t\t\t\t\t\tsum = (sum + cast<Int>(io.buffer_read(b, k)) * ((total + k) % 7 + 1)) % 1000000007;
\t\t\t\t\t\t\t\tk = k + 1;
\t\t\t\t\t\t\t}
\t\t\t\t\t\t\ttotal = total + n;
\t\t\t\t\t\t}
\t\t\t\t\t},
\t\t\t\t\tErr(e) => { val _c = f.close(); return "ERR:" + _err(e); }
\t\t\t\t}
\t\t\t}
\t\t\tval _c = f.close();
\t\t\treturn fmt.format_int(total) + ":" + fmt.format_int(sum) + ":" + fmt.format_int(reads);
\t\t},
\t\tErr(e) => { return "OPENERR:" + _err(e); }
\t}
}

// Reads to the end, then reads twice more: both must return 0.
fn _eof(path: String) nothrow -> String {
\tmatch io.file_builder(path).timeout(_ms(20000)).build() {
\t\tOk(f) => {
\t\t\tvar b = io.buffer(64);
\t\t\tvar out = "";
\t\t\tvar i = 0;
\t\t\twhile i < 3 {
\t\t\t\tmatch f.read(b) { Ok(n) => { out = out + fmt.format_int(n) + ","; }, Err(e) => { out = out + "ERR:" + _err(e) + ","; } }
\t\t\t\ti = i + 1;
\t\t\t}
\t\t\tval _c = f.close();
\t\t\treturn out;
\t\t},
\t\tErr(e) => { return "OPENERR:" + _err(e); }
\t}
}

fn _round_trip(dir: String) nothrow -> Int {
\tval p = dir + "/rt.txt";
\tcons.println("w1:" + _put(p, "hello", false));
\tcons.println("r1:" + _get(p, 3));
\tcons.println("w2:" + _put(p, " world", true));
\tcons.println("r2:" + _get(p, 4));
\tcons.println("w3:" + _put(p, "xy", false));
\tcons.println("r3:" + _get(p, 64));
\tcons.println("eof:" + _eof(p));
\tcons.println("big-chunked:" + _big(dir + "/big.bin", 65536));
\tcons.println("big-one:" + _big(dir + "/big.bin", 300000));
\treturn 0;
}

pub fn main() nothrow -> Int {
\tvar vt = conc.spawn<type Int>(core.callback0(| | => { return _round_trip("__DIR__"); }));
\tmatch vt.join() { Ok(_) => { }, Err(e) => { cons.println("joinerr"); return 2; } }
\t// main itself (the root virtual thread): open, write, read and close.
\tcons.println("main-w:" + _put("__DIR__/main.txt", "from-main", false));
\tcons.println("main-r:" + _get("__DIR__/main.txt", 64));
\treturn 0;
}
"""


def test_file_round_trips(tmp_path: Path) -> None:
	"""Create/write/read/append/truncate/EOF and multi-chunk reads on regular
	files, from a spawned VT and from main, all through the pool."""
	data = _big_bytes()
	(tmp_path / "big.bin").write_bytes(data)
	binary = _compile(tmp_path, _ROUND_TRIP_SOURCE.replace("__DIR__", str(tmp_path)))
	res = _run(binary)
	assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr[:400]}"
	assert res.stdout.splitlines() == [
		"w1:5",
		"r1:hello",
		"w2:6",
		"r2:hello world",
		"w3:2",
		"r3:xy",
		"eof:2,0,0,",
		f"big-chunked:{_BIG_LEN}:{_checksum(data)}:{-(-_BIG_LEN // 65536)}",
		f"big-one:{_BIG_LEN}:{_checksum(data)}:1",
		"main-w:9",
		"main-r:from-main",
	], res.stdout
	assert (tmp_path / "rt.txt").read_bytes() == b"xy"
	assert (tmp_path / "main.txt").read_bytes() == b"from-main"


# ---------------------------------------------------------------------------
# 2. Errors
# ---------------------------------------------------------------------------

_ERRORS_SOURCE = _PRELUDE + """
fn _open_err(path: String, write: Bool) nothrow -> String {
\tmatch io.file_builder(path).read(not write).write(write).timeout(_ms(20000)).build() {
\t\tOk(f) => { val _c = f.close(); return "opened"; },
\t\tErr(e) => { return _err(e); }
\t}
}

fn _errors(dir: String) nothrow -> Int {
\tcons.println("enoent:" + _open_err(dir + "/missing.txt", false));
\tcons.println("eacces:" + _open_err(dir + "/locked.txt", false));
\tcons.println("eisdir-open:" + _open_err(dir, true));
\t// A directory opens read-only; reading it fails on the pool with EISDIR.
\tmatch io.file_builder(dir).timeout(_ms(20000)).build() {
\t\tOk(f) => {
\t\t\tvar b = io.buffer(16);
\t\t\tmatch f.read(b) { Ok(n) => { cons.println("eisdir-read:ok:" + fmt.format_int(n)); }, Err(e) => { cons.println("eisdir-read:" + _err(e)); } }
\t\t\tval _c = f.close();
\t\t},
\t\tErr(e) => { cons.println("eisdir-read:open:" + _err(e)); }
\t}
\t// Read, write and close after close.
\tmatch io.file_builder(dir + "/plain.txt").read(true).write(true).timeout(_ms(20000)).build() {
\t\tOk(f) => {
\t\t\tmatch f.close() { Ok(_) => { cons.println("close1:ok"); }, Err(e) => { cons.println("close1:" + _err(e)); } }
\t\t\tvar b = io.buffer(16);
\t\t\tmatch f.read(b) { Ok(n) => { cons.println("closed-read:ok"); }, Err(e) => { cons.println("closed-read:" + _err(e)); } }
\t\t\tio.buffer_write_string(b, "x");
\t\t\tmatch f.write(b) { Ok(n) => { cons.println("closed-write:ok"); }, Err(e) => { cons.println("closed-write:" + _err(e)); } }
\t\t\tmatch f.close() { Ok(_) => { cons.println("close2:ok"); }, Err(e) => { cons.println("close2:" + _err(e)); } }
\t\t},
\t\tErr(e) => { cons.println("plain:open:" + _err(e)); }
\t}
\treturn 0;
}

pub fn main() nothrow -> Int {
\tvar vt = conc.spawn<type Int>(core.callback0(| | => { return _errors("__DIR__"); }));
\tmatch vt.join() { Ok(_) => { return 0; }, Err(e) => { cons.println("joinerr"); return 2; } }
}
"""


def test_file_errors(tmp_path: Path) -> None:
	"""Syscall failures surface as kind `errno` with the kernel's code."""
	locked = tmp_path / "locked.txt"
	locked.write_text("secret")
	locked.chmod(0)
	(tmp_path / "plain.txt").write_text("plain")
	try:
		binary = _compile(tmp_path, _ERRORS_SOURCE.replace("__DIR__", str(tmp_path)))
		res = _run(binary)
	finally:
		locked.chmod(stat.S_IRUSR | stat.S_IWUSR)
	assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr[:400]}"
	# The superuser bypasses permission bits, so EACCES is only observable
	# unprivileged; root must at least open the file without an error.
	eacces = "eacces:errno:13" if os.geteuid() != 0 else "eacces:opened"
	assert res.stdout.splitlines() == [
		"enoent:errno:2",
		eacces,
		"eisdir-open:errno:21",
		"eisdir-read:errno:21",
		"close1:ok",
		"closed-read:errno:9",
		"closed-write:errno:9",
		"close2:ok",
	], res.stdout


# ---------------------------------------------------------------------------
# 3. Timeout, cancellation, saturation
# ---------------------------------------------------------------------------

# Opens, reads, writes and closes one file with a 300ms per-operation deadline,
# printing `<op>:<kind>:<code>:<elapsed_ms>` (`<op>:ok:<elapsed_ms>` on success).
# The harness stalls one op kind at a time.
_TIMEOUT_SOURCE = _PRELUDE + """
fn _timed(path: String) nothrow -> Int {
\tval t0 = thread.now_ms();
\tmatch io.file_builder(path).read(true).write(true).timeout(_ms(300)).build() {
\t\tOk(f) => {
\t\t\tcons.println("open:ok:" + fmt.format_int(thread.now_ms() - t0));
\t\t\tvar b = io.buffer(16);
\t\t\tval t1 = thread.now_ms();
\t\t\tmatch f.read(b) { Ok(n) => { cons.println("read:ok:" + fmt.format_int(thread.now_ms() - t1)); }, Err(e) => { cons.println("read:" + _err(e) + ":" + fmt.format_int(thread.now_ms() - t1)); } }
\t\t\tvar w = io.buffer(4);
\t\t\tio.buffer_write_string(w, "zz");
\t\t\tval t2 = thread.now_ms();
\t\t\tmatch f.write(w) { Ok(n) => { cons.println("write:ok:" + fmt.format_int(thread.now_ms() - t2)); }, Err(e) => { cons.println("write:" + _err(e) + ":" + fmt.format_int(thread.now_ms() - t2)); } }
\t\t\tval t3 = thread.now_ms();
\t\t\tmatch f.close() { Ok(_) => { cons.println("close:ok:" + fmt.format_int(thread.now_ms() - t3)); }, Err(e) => { cons.println("close:" + _err(e) + ":" + fmt.format_int(thread.now_ms() - t3)); } }
\t\t},
\t\tErr(e) => { cons.println("open:" + _err(e) + ":" + fmt.format_int(thread.now_ms() - t0)); }
\t}
\treturn 0;
}

pub fn main() nothrow -> Int {
\tvar vt = conc.spawn<type Int>(core.callback0(| | => { return _timed("__PATH__"); }));
\tmatch vt.join() { Ok(_) => { }, Err(e) => { cons.println("joinerr"); return 2; } }
\tcons.println("done");
\treturn 0;
}
"""

# Stall far longer than any bound below: a prompt result can only come from the
# deadline, and process exit must not wait for the stalled worker.
_LONG_STALL_MS = 30000
_PROMPT_MS = 2500


def _parse_ops(stdout: str) -> dict[str, list[str]]:
	out = {}
	for line in stdout.splitlines():
		parts = line.split(":")
		out[parts[0]] = parts[1:]
	return out


def _check_timeout_run(res: subprocess.CompletedProcess, stalled: str) -> None:
	assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr[:400]}"
	ops = _parse_ops(res.stdout)
	assert "done" in ops, res.stdout
	order = ["open", "read", "write", "close"]
	expected_ops = order[:1] if stalled == "open" else order
	assert [k for k in ops if k != "done"] == expected_ops, res.stdout
	for op in expected_ops:
		fields = ops[op]
		if op == stalled:
			assert fields[:2] == ["timeout", str(_ETIMEDOUT)], res.stdout
			assert int(fields[2]) < _PROMPT_MS, f"{op} timeout not prompt: {res.stdout!r}"
		else:
			assert fields[0] == "ok", res.stdout


@pytest.mark.parametrize("stalled", ["open", "read", "write", "close"])
def test_file_op_timeout_is_prompt(tmp_path: Path, stalled: str) -> None:
	"""A stalled pooled open/read/write/close returns `timeout` (ETIMEDOUT) at its
	deadline, long before the stall ends, and the process then exits promptly
	with the job still in flight (bounded shutdown)."""
	target = tmp_path / "data.txt"
	target.write_text("0123456789")
	binary = _compile(tmp_path, _TIMEOUT_SOURCE.replace("__PATH__", str(target)))
	start = time.monotonic()
	res = _run(binary, env=_env(_LONG_STALL_MS, stalled[0]))
	elapsed = time.monotonic() - start
	_check_timeout_run(res, stalled)
	assert elapsed < 8.0 * sanitizer_timeout(1), f"process exit waited for the stalled worker: {elapsed:.1f}s"


# Cancelling a VT parked in a stalled read: the read reports `cancelled`
# (observed through a shared slot, since join reports the cancellation itself),
# promptly.
_CANCEL_SOURCE = _PRELUDE + """
pub fn main() nothrow -> Int {
\tval slot: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
\tval slot_vt = slot.clone();
\tvar vt = conc.spawn<type Int>(core.callback0(| | captures(move slot_vt) => {
\t\tvar code = 9;
\t\tmatch io.file_builder("__PATH__").timeout(_ms(30000)).build() {
\t\t\tOk(f) => {
\t\t\t\tvar b = io.buffer(16);
\t\t\t\tmatch f.read(b) {
\t\t\t\t\tOk(n) => { code = 1000 + n; },
\t\t\t\t\tErr(e) => {
\t\t\t\t\t\tif e.kind == io.IO_ERROR_KIND_CANCELLED and e.code == 125 { code = 2; }
\t\t\t\t\t\telse { if e.kind == io.IO_ERROR_KIND_TIMEOUT { code = 1; } else { code = 0 - e.code; } }
\t\t\t\t\t}
\t\t\t\t}
\t\t\t\tval _c = f.close();
\t\t\t},
\t\t\tErr(e) => { code = 3; }
\t\t}
\t\tslot_vt.get().store(code, _so());
\t\treturn code;
\t}));
\t// Wait until the read has entered a pool worker (open is not stalled).
\twhile thread.fs_test_file_op_entries() < 2 { _nap(5); }
\t_nap(50);
\tval t0 = thread.now_ms();
\tvt.cancel();
\tval _j = vt.join();
\tval latency = thread.now_ms() - t0;
\tcons.println("code:" + fmt.format_int(slot.get().load(_so())));
\tcons.println("latency:" + fmt.format_int(latency));
\treturn 0;
}
"""


def _check_cancel(res: subprocess.CompletedProcess, bound_ms: int) -> None:
	assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr[:400]}"
	lines = res.stdout.splitlines()
	assert lines[0] == "code:2", res.stdout  # 2 == cancelled kind with ECANCELED
	assert int(lines[1].split(":")[1]) < bound_ms, f"cancel did not resume promptly: {res.stdout!r}"


def test_file_read_cancel_is_prompt(tmp_path: Path) -> None:
	target = tmp_path / "data.txt"
	target.write_text("0123456789")
	binary = _compile(tmp_path, _CANCEL_SOURCE.replace("__PATH__", str(target)))
	res = _run(binary, env=_env(_LONG_STALL_MS, "r"))
	_check_cancel(res, sanitizer_timeout(1000))


# Saturation: 4 occupiers park on stalled reads (one per pool worker; barrier on
# the file-op worker-entry counter: 4 opens + 4 reads), then 76 VTs each try an
# open with a 500ms deadline: the queue holds exactly 64, the other 12 are
# rejected as `saturated` (EAGAIN).  After the stall everything recovers.
_SATURATION_SOURCE = _PRELUDE + """
fn _occupy(path: String) nothrow -> Int {
\tmatch io.file_builder(path).timeout(_ms(60000)).build() {
\t\tOk(f) => {
\t\t\tvar b = io.buffer(64);
\t\t\tvar r = 0;
\t\t\tmatch f.read(b) { Ok(n) => { r = n; }, Err(e) => { r = 0 - 1000 - e.code; } }
\t\t\tval _c = f.close();
\t\t\treturn r;
\t\t},
\t\tErr(e) => { return 0 - 2000 - e.code; }
\t}
}

fn _try(path: String) nothrow -> Int {
\tmatch io.file_builder(path).timeout(_ms(500)).build() {
\t\tOk(f) => { val _c = f.close(); return 0; },
\t\tErr(e) => { if e.kind == io.IO_ERROR_KIND_SATURATED and e.code == 11 { return 1; } return 0; }
\t}
}

pub fn main() nothrow -> Int {
\tvar o0 = conc.spawn<type Int>(core.callback0(| | => { return _occupy("__PATH__"); }));
\tvar o1 = conc.spawn<type Int>(core.callback0(| | => { return _occupy("__PATH__"); }));
\tvar o2 = conc.spawn<type Int>(core.callback0(| | => { return _occupy("__PATH__"); }));
\tvar o3 = conc.spawn<type Int>(core.callback0(| | => { return _occupy("__PATH__"); }));
\twhile thread.fs_test_file_op_entries() < 8 { _nap(5); }
\tvar vts: Array<conc.VirtualThread<Int>> = [];
\tvar i = 0;
\twhile i < 76 {
\t\tvts.push(conc.spawn<type Int>(core.callback0(| | => { return _try("__PATH__"); })));
\t\ti = i + 1;
\t}
\tvar saturated = 0;
\tvar j = 0;
\twhile j < 76 {
\t\tmatch vts[j].join() { Ok(v) => { saturated = saturated + v; }, Err(e) => { } }
\t\tj = j + 1;
\t}
\tcons.println("saturated:" + fmt.format_int(saturated));
\t// Recovery: the occupiers complete once the stall ends, then a fresh
\t// open/read/close succeeds.
\tvar total = 0;
\tmatch o0.join() { Ok(v) => { total = total + v; }, Err(e) => { } }
\tmatch o1.join() { Ok(v) => { total = total + v; }, Err(e) => { } }
\tmatch o2.join() { Ok(v) => { total = total + v; }, Err(e) => { } }
\tmatch o3.join() { Ok(v) => { total = total + v; }, Err(e) => { } }
\tcons.println("occupiers:" + fmt.format_int(total));
\tcons.println("recovered:" + _get("__PATH__", 64));
\treturn 0;
}
"""


def _check_saturation(res: subprocess.CompletedProcess) -> None:
	assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr[:400]}"
	assert res.stdout.splitlines() == ["saturated:12", "occupiers:40", "recovered:0123456789"], res.stdout


def test_file_op_saturation_and_recovery(tmp_path: Path) -> None:
	target = tmp_path / "data.txt"
	target.write_text("0123456789")
	binary = _compile(tmp_path, _SATURATION_SOURCE.replace("__PATH__", str(target)))
	res = _run(binary, env=_env(3000, "r"))
	_check_saturation(res)


# ---------------------------------------------------------------------------
# 4. Abandon safety
# ---------------------------------------------------------------------------

# Reads and writes are stalled 1500ms.  Read: a read of a.txt times out (its
# buffer is dropped with the helper's frame), a.txt is closed and b.txt opened
# (it reuses the fd number); b.txt reads its own bytes, and after the abandoned
# read has finished in the worker the caller's buffer and b.txt's offset are
# untouched.  Write: a write of "CCCC" to c.txt times out, the caller's buffer is
# refilled with "ZZZZ", c.txt is closed and d.txt opened and written from the
# same buffer: c.txt gets exactly the abandoned "CCCC", d.txt exactly "ZZZZ".
_ABANDON_SOURCE = _PRELUDE + """
fn _timed_out_read(path: String) nothrow -> Void {
\tmatch io.file_builder(path).timeout(_ms(200)).build() {
\t\tOk(fa) => {
\t\t\tvar dropped = io.buffer(8);
\t\t\tmatch fa.read(dropped) { Ok(n) => { cons.println("a-read:ok:" + fmt.format_int(n)); }, Err(e) => { cons.println("a-read:" + e.kind); } }
\t\t\tmatch fa.close() { Ok(_) => { cons.println("a-close:ok"); }, Err(e) => { cons.println("a-close:" + _err(e)); } }
\t\t},
\t\tErr(e) => { cons.println("a-open:" + _err(e)); }
\t}
}

fn _abandon(dir: String) nothrow -> Int {
\t_timed_out_read(dir + "/a.txt");
\tmatch io.file_builder(dir + "/b.txt").timeout(_ms(20000)).build() {
\t\tOk(fb) => {
\t\t\tvar buf = io.buffer(8);
\t\t\tmatch fb.read(buf) { Ok(n) => { cons.println("b-read:" + core.string_from_utf8_bytes(io.buffer_ptr(buf), n)); }, Err(e) => { cons.println("b-read:" + _err(e)); } }
\t\t\t// Let the abandoned read of a.txt finish in its worker.
\t\t\t_nap(2500);
\t\t\tcons.println("b-buf:" + core.string_from_utf8_bytes(io.buffer_ptr(buf), io.buffer_len(buf)));
\t\t\tmatch fb.read(buf) { Ok(n) => { cons.println("b-read2:" + fmt.format_int(n)); }, Err(e) => { cons.println("b-read2:" + _err(e)); } }
\t\t\tval _c = fb.close();
\t\t},
\t\tErr(e) => { cons.println("b-open:" + _err(e)); }
\t}
\tvar wbuf = io.buffer(4);
\tio.buffer_write_string(wbuf, "CCCC");
\tmatch io.file_builder(dir + "/c.txt").read(false).write(true).create(true).truncate(true).timeout(_ms(200)).build() {
\t\tOk(fc) => {
\t\t\tmatch fc.write(wbuf) { Ok(n) => { cons.println("c-write:ok:" + fmt.format_int(n)); }, Err(e) => { cons.println("c-write:" + e.kind); } }
\t\t\tmatch fc.close() { Ok(_) => { cons.println("c-close:ok"); }, Err(e) => { cons.println("c-close:" + _err(e)); } }
\t\t},
\t\tErr(e) => { cons.println("c-open:" + _err(e)); }
\t}
\tio.buffer_reset(wbuf);
\tio.buffer_write_string(wbuf, "ZZZZ");
\tmatch io.file_builder(dir + "/d.txt").read(false).write(true).create(true).truncate(true).timeout(_ms(20000)).build() {
\t\tOk(fd) => {
\t\t\tmatch fd.write(wbuf) { Ok(n) => { cons.println("d-write:" + fmt.format_int(n)); }, Err(e) => { cons.println("d-write:" + _err(e)); } }
\t\t\tval _c = fd.close();
\t\t},
\t\tErr(e) => { cons.println("d-open:" + _err(e)); }
\t}
\t// The abandoned write of c.txt started before d.txt's; give it margin.
\t_nap(1000);
\treturn 0;
}

pub fn main() nothrow -> Int {
\tvar vt = conc.spawn<type Int>(core.callback0(| | => { return _abandon("__DIR__"); }));
\tmatch vt.join() { Ok(_) => { return 0; }, Err(e) => { cons.println("joinerr"); return 2; } }
}
"""


def _abandon_setup(tmp_path: Path, name: str) -> Path:
	(tmp_path / "a.txt").write_text("AAAAAAAA")
	(tmp_path / "b.txt").write_text("BBBBBBBB")
	return _compile(tmp_path, _ABANDON_SOURCE.replace("__DIR__", str(tmp_path)), name)


def _check_abandon(tmp_path: Path, res: subprocess.CompletedProcess) -> None:
	assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr[:400]}"
	assert res.stdout.splitlines() == [
		"a-read:timeout",
		"a-close:ok",
		"b-read:BBBBBBBB",
		"b-buf:BBBBBBBB",
		"b-read2:0",
		"c-write:timeout",
		"c-close:ok",
		"d-write:4",
	], res.stdout
	assert (tmp_path / "a.txt").read_bytes() == b"AAAAAAAA"
	assert (tmp_path / "b.txt").read_bytes() == b"BBBBBBBB"
	assert (tmp_path / "c.txt").read_bytes() == b"CCCC"
	assert (tmp_path / "d.txt").read_bytes() == b"ZZZZ"


def test_abandoned_read_write_touch_no_other_file_or_buffer(tmp_path: Path) -> None:
	binary = _abandon_setup(tmp_path, "abandon_bin")
	res = _run(binary, env=_env(1500, "rw"))
	_check_abandon(tmp_path, res)


# ---------------------------------------------------------------------------
# 5. std.fs.read_to_string carrier safety
# ---------------------------------------------------------------------------

_READ_TO_CARRIER_SOURCE = _PRELUDE + """
pub fn main() nothrow -> Int {
\t// Single carrier: a pinned carrier would stop the compute VT.
\tvar pb = conc.executor_policy_builder();
\tconc.set_default_executor(pb.build_executor());
\tval ready: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
\tval ready_vt = ready.clone();
\tvar worker = conc.spawn<type Int>(core.callback0(| | captures(move ready_vt) => {
\t\tready_vt.get().store(1, _so());
\t\tmatch fs.read_to_string("__PATH__", 1000000, _ms(20000)) {
\t\t\tOk(s) => { return s.byte_length(); },
\t\t\tErr(e) => { return 0 - e.code; }
\t\t}
\t}));
\twhile ready.get().load(_so()) == 0 { _nap(5); }
\tvar compute = conc.spawn<type Int>(core.callback0(| | => { return 7; }));
\tmatch compute.join_timeout(_ms(__JOIN_MS__)) {
\t\tOk(v) => { if v == 7 { cons.println("live"); } else { cons.println("badval"); } },
\t\tErr(e) => { cons.println("carrier-blocked"); }
\t}
\tmatch worker.join() { Ok(n) => { cons.println("worker:" + fmt.format_int(n)); }, Err(e) => { cons.println("worker-joinerr"); } }
\treturn 0;
}
"""


def test_read_to_string_does_not_block_carrier(tmp_path: Path) -> None:
	"""While read_to_string's open/read/close stall 2s each on the pool, a compute
	VT on the same single carrier still runs, and the read then completes."""
	target = tmp_path / "data.txt"
	target.write_text("hello carrier\n")
	source = (_READ_TO_CARRIER_SOURCE.replace("__PATH__", str(target))
	          .replace("__JOIN_MS__", str(sanitizer_timeout(500))))
	binary = _compile(tmp_path, source)
	res = _run(binary, env=_env(2000))
	assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr[:400]}"
	assert res.stdout.splitlines() == ["live", "worker:14"], res.stdout


# ---------------------------------------------------------------------------
# 6. memcheck variants
# ---------------------------------------------------------------------------

@_VALGRIND_SKIP
@pytest.mark.parametrize("stalled", ["open", "read", "write", "close"])
def test_file_op_timeout_memcheck(tmp_path: Path, stalled: str) -> None:
	"""Timed-out jobs are freed exactly once (an abandoned open's fd is closed by
	the worker; the stall ends before exit so the worker runs to completion)."""
	target = tmp_path / "data.txt"
	target.write_text("0123456789")
	source = _TIMEOUT_SOURCE.replace("__PATH__", str(target)).replace(
		"\tcons.println(\"done\");\n", "\t_nap(1500);\n\tcons.println(\"done\");\n")
	binary = _compile(tmp_path, source, "timeout_mc")
	res = _memcheck(binary, _env(800, stalled[0]))
	ops = _parse_ops(res.stdout)
	assert ops[stalled][:2] == ["timeout", str(_ETIMEDOUT)], res.stdout


@_VALGRIND_SKIP
def test_file_read_cancel_memcheck(tmp_path: Path) -> None:
	target = tmp_path / "data.txt"
	target.write_text("0123456789")
	binary = _compile(tmp_path, _CANCEL_SOURCE.replace("__PATH__", str(target)), "cancel_mc")
	res = _memcheck(binary, _env(1500, "r"))
	assert res.stdout.splitlines()[0] == "code:2", res.stdout


@_VALGRIND_SKIP
def test_file_op_saturation_memcheck(tmp_path: Path) -> None:
	target = tmp_path / "data.txt"
	target.write_text("0123456789")
	binary = _compile(tmp_path, _SATURATION_SOURCE.replace("__PATH__", str(target)), "saturate_mc")
	# A longer stall than the plain variant: filling the queue is slower under
	# valgrind and must finish while the four occupiers still hold the workers.
	res = _memcheck(binary, _env(8000, "r"))
	_check_saturation(res)


@_VALGRIND_SKIP
def test_abandon_memcheck(tmp_path: Path) -> None:
	binary = _abandon_setup(tmp_path, "abandon_mc")
	res = _memcheck(binary, _env(1500, "rw"))
	_check_abandon(tmp_path, res)
