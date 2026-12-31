# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Regression: all handles of one std.io `File` share one descriptor and one closed state.

`io.configure_file` is documented to return a handle that shares the descriptor and the closed state of its `File`, but
it copied the closed state.  After `c1.close()` a second handle still counted as open, and its reads, writes and close
went to whatever file had received the same descriptor number since.  A descriptor that nobody closed leaked until the
process ended.

Now the handles, and the streams made from them, share one owner of the descriptor: closing one handle closes the file
for all of them, a close waits for the system call another handle is in, and the last handle that goes leaves the close
of a descriptor that nobody closed to the runtime (RELEASE in `fs_runtime.h`): off every carrier, whatever the state of
the pool, without memory, and before the process exits.

One program, one scenario per run (first argument).  The races and the failures that need control over a system call run
with a preloaded C library (`_HOOKS_C`).  The memcheck companion is
`lang/tests/memcheck/test_std_io_file_shared_close_memcheck.py`.
"""
from __future__ import annotations

import fcntl
import os
import resource
import select
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lang.codegen.llvm.test_utils import asan_active, sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

# Descriptor limit of the runs that would leak one descriptor per iteration (200 iterations).
_NOFILE = 64

SOURCE = """\
module main;
import std.core as core;
import std.io as io;
import std.concurrent as conc;
import std.runtime as runtime;
import std.parse as parse;
import std.sync as sync;
import lang.thread as thread;
import std.console as cons;
import std.format as fmt;

fn _so() nothrow -> sync.MemoryOrder { return sync.MemoryOrder::SeqCst(); }

fn _ms(ms: Int) nothrow -> conc.Duration { return conc.Duration(millis = ms); }

fn _nap(ms: Int) nothrow -> Void {
	match conc.sleep(_ms(ms)) { Ok(_) => { }, Err(e) => { } }
}

fn _err(e: &io.IoError) nothrow -> String { return e.kind + ":" + fmt.format_int(e.code); }

fn _int_arg(s: &String) nothrow -> Int {
	match parse.parse_int(*s) { Ok(v) => { return v; }, Err(e) => { return -1; } }
}

fn _read_n(f: &io.ConfiguredFile, cap: Int) nothrow -> String {
	var b = io.buffer(cap);
	match f.read(b) {
		Ok(n) => { return "ok:" + fmt.format_int(n); },
		Err(e) => { return _err(e); }
	}
}

fn _read_text(f: &io.ConfiguredFile, cap: Int) nothrow -> String {
	var b = io.buffer(cap);
	match f.read(b) {
		Ok(n) => { return "text:" + core.string_from_utf8_bytes(io.buffer_ptr(b), n); },
		Err(e) => { return _err(e); }
	}
}

fn _write_one(f: &io.ConfiguredFile) nothrow -> String {
	var b = io.buffer(8);
	io.buffer_set_len(b, 8);
	io.buffer_write(b, 0, cast<Byte>(1));
	match f.write(b) {
		Ok(n) => { return "ok:" + fmt.format_int(n); },
		Err(e) => { return _err(e); }
	}
}

fn _close(f: &io.ConfiguredFile) nothrow -> String {
	match f.close() { Ok(_) => { return "ok"; }, Err(e) => { return _err(e); } }
}

// An eventfd (value 1) with the number `want` if that number is free: the kernel gives out the lowest free one, so the
// free numbers below `want` are taken first and stay taken.
fn _take_number(want: Int) nothrow -> Int {
	var fd = thread.test_eventfd_create();
	while fd >= 0 and fd < want { fd = thread.test_eventfd_create(); }
	thread.test_eventfd_write(fd, 1);
	return fd;
}

// Close one of two handles, let another file take the number, use the other handle.
fn _shared_close() nothrow -> Void {
	val fd = thread.test_eventfd_create();
	val f = io.file_from_fd(fd);
	val c1 = io.configure_file(&f, _ms(2000));
	val c2 = io.configure_file(&f, _ms(2000));
	cons.println("close1:" + _close(c1));
	val fd2 = _take_number(fd);
	cons.println(f"reused:{fd == fd2}");
	cons.println("read1:" + _read_n(c1, 8));
	cons.println("read2:" + _read_n(c2, 8));
	cons.println("write2:" + _write_one(c2));
	cons.println("close2:" + _close(c2));
	val c3 = io.configure_file(&f, _ms(2000));
	cons.println("read3:" + _read_n(c3, 8));
	// The other file is still open and nobody took its value.
	val g = io.file_from_fd(fd2);
	val other = io.configure_file(&g, _ms(2000));
	cons.println("other:" + _read_n(other, 8));
	cons.println("otherclose:" + _close(other));
}

// A read parked on one handle ends when another handle closes the file, although the number is reused at once.
fn _close_wakes_reader() nothrow -> Void {
	val fd = thread.test_eventfd_create();
	val f = io.file_from_fd(fd);
	val c1 = io.configure_file(&f, _ms(2000));
	val c2 = io.configure_file(&f, _ms(20000));
	val entered: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
	val entered_vt = entered.clone();
	var reader = conc.spawn<type String>(core.callback0(| | captures(move c2, move entered_vt) => {
		entered_vt.get().store(1, _so());
		return _read_n(c2, 8);
	}));
	while entered.get().load(_so()) == 0 { _nap(5); }
	_nap(200);
	val t0 = thread.now_ms();
	cons.println("close1:" + _close(c1));
	val fd2 = _take_number(fd);
	cons.println(f"reused:{fd == fd2}");
	match reader.join() { Ok(s) => { cons.println("reader:" + s); }, Err(e) => { cons.println("joinerr"); } }
	val waited = thread.now_ms() - t0;
	cons.println(f"prompt:{waited < 10000}");
	val g = io.file_from_fd(fd2);
	val other = io.configure_file(&g, _ms(2000));
	cons.println("other:" + _read_n(other, 8));
}

// An inherited regular file (blocking pool): the handles share the descriptor, so also the position, and the close.
fn _shared_regular(fd: Int) nothrow -> Void {
	val f = io.file_from_fd(fd);
	val c1 = io.configure_file(&f, _ms(20000));
	val c2 = io.configure_file(&f, _ms(20000));
	cons.println("read1:" + _read_text(c1, 4));
	cons.println("read2:" + _read_text(c2, 4));
	cons.println("close2:" + _close(c2));
	val fd2 = _take_number(fd);
	cons.println(f"reused:{fd == fd2}");
	cons.println("read1:" + _read_text(c1, 8));
	cons.println("close1:" + _close(c1));
	val g = io.file_from_fd(fd2);
	val other = io.configure_file(&g, _ms(2000));
	cons.println("other:" + _read_n(other, 8));
}

fn _single(path: String) nothrow -> Void {
	match io.file_builder(path).timeout(_ms(20000)).build() {
		Ok(f) => {
			cons.println("read:" + _read_text(f, 64));
			cons.println("eof:" + _read_n(f, 64));
			cons.println("close:" + _close(f));
			cons.println("again:" + _close(f));
			cons.println("after:" + _read_n(f, 64));
		},
		Err(e) => { cons.println("open:" + _err(e)); }
	}
}

// One open and one read; the file is dropped, never closed.
fn _open_read_drop(path: String) nothrow -> String {
	match io.file_builder(path).timeout(_ms(20000)).build() {
		Ok(f) => { return _read_text(f, 64); },
		Err(e) => { return "open:" + _err(e); }
	}
}

fn _drop_loop(path: String) nothrow -> Void {
	var i = 0;
	while i < 200 {
		val r = _open_read_drop(path);
		if r != "text:0123456789" {
			cons.println(f"iteration {i}: {r}");
			return;
		}
		i = i + 1;
	}
	cons.println("done");
}

// A file closed explicitly is not closed again by the drop, which would hit the file that has the number now.
fn _close_then_drop(path: String) nothrow -> Int {
	match io.file_builder(path).timeout(_ms(20000)).build() {
		Ok(f) => {
			cons.println("close:" + _close(f));
			val fd2 = thread.test_eventfd_create();
			thread.test_eventfd_write(fd2, 1);
			return fd2;
		},
		Err(e) => { cons.println("open:" + _err(e)); return -1; }
	}
}

fn _drop_after_close(path: String) nothrow -> Void {
	val fd2 = _close_then_drop(path);
	val g = io.file_from_fd(fd2);
	val other = io.configure_file(&g, _ms(2000));
	cons.println("other:" + _read_n(other, 8));
}

fn _handle_only(fd: Int) nothrow -> io.ConfiguredFile {
	val f = io.file_from_fd(fd);
	val gone = io.configure_file(&f, _ms(2000));
	return io.configure_file(&f, _ms(2000));
}

fn _write_then_drop_last(fd: Int) nothrow -> Void {
	val c = _handle_only(fd);
	cons.println("write:" + _write_one(c));
}

// The write end of the harness's pipe: the last handle works after the File and its sibling went, and its drop closes
// the pipe while the program goes on (it waits for a byte on descriptor `wait_fd`).
fn _drop_last(fd: Int, wait_fd: Int) nothrow -> Void {
	_write_then_drop_last(fd);
	cons.println("dropped");
	val g = io.file_from_fd(wait_fd);
	val gate = io.configure_file(&g, _ms(60000));
	cons.println("gate:" + _read_n(gate, 1));
}

// A cancelled virtual thread drops its open file: the descriptor is closed all the same.
fn _drop_cancelled(path: String) nothrow -> Void {
	var i = 0;
	while i < 200 {
		val opened: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
		val opened_vt = opened.clone();
		var vt = conc.spawn<type Int>(core.callback0(| | captures(copy path, move opened_vt) => {
			match io.file_builder(path).timeout(_ms(20000)).build() {
				Ok(f) => {
					opened_vt.get().store(1, _so());
					_nap(20000);
					return 0;
				},
				Err(e) => { opened_vt.get().store(2, _so()); return e.code; }
			}
		}));
		while opened.get().load(_so()) == 0 { _nap(1); }
		if opened.get().load(_so()) == 2 {
			cons.println(f"iteration {i}: open failed");
			return;
		}
		vt.cancel();
		val _j = vt.join();
		i = i + 1;
	}
	cons.println("done");
}

fn _occupy(path: String) nothrow -> Int {
	match io.file_builder(path).timeout(_ms(60000)).build() {
		Ok(f) => {
			var b = io.buffer(64);
			match f.read(b) { Ok(n) => { return n; }, Err(e) => { return 0 - e.code; } }
		},
		Err(e) => { return 0 - e.code; }
	}
}

// --- control of single system calls, see _HOOKS_C -------------------------------------------------------------

// Hold the next read / dup / close of `fd` until `_release`.
fn _hold_read(fd: Int) nothrow -> Void { val _ = thread.io_close(0 - 1000 - fd); }
fn _hold_dup(fd: Int) nothrow -> Void { val _ = thread.io_close(0 - 2000 - fd); }
fn _hold_close(fd: Int) nothrow -> Void { val _ = thread.io_close(0 - 4000 - fd); }
// The n-th next allocation by the runtime's C code on this thread fails (n > 0); none does (n = 0).
fn _fail_alloc(n: Int) nothrow -> Void { val _ = thread.io_close(0 - 5000 - n); }
// Log the close of `fd` and the kind of thread that does it; name this thread as a carrier.
fn _log_close(fd: Int) nothrow -> Void { val _ = thread.io_close(0 - 3000 - fd); }
fn _mark_carrier() nothrow -> Void { val _ = thread.io_close(-7000); }
fn _release() nothrow -> Void { val _ = thread.io_close(-8000); }
// Release only the first `n` held calls.
fn _release_first(n: Int) nothrow -> Void { val _ = thread.io_close(0 - 8000 - n); }
// Hold this thread between the registration of its next wait on the reactor and the collection of the readiness.
fn _hold_collect() nothrow -> Void { val _ = thread.io_close(-10000); }
// From now on this thread starts no thread.
fn _no_threads() nothrow -> Void { val _ = thread.io_close(-11000); }
// This thread gets no memory for a reactor timer (40 bytes) while `on`; the number of failures so far.
fn _fail_timers(on: Bool) nothrow -> Void { if on { val _ = thread.io_close(-12040); } else { val _ = thread.io_close(-12000); } }
fn _failed_timers() nothrow -> Int { return thread.io_close(-13000); }
// Only the next timer of this thread fails.
fn _fail_one_timer() nothrow -> Void { _fail_timers(true); val _ = thread.io_close(-14001); }
// After a timer that failed, this thread also gets no memory for an entry in the executor's run queue (16 bytes).
fn _fail_queue_entries() nothrow -> Void { val _ = thread.io_close(-15001); }
fn _failed_queue_entries() nothrow -> Int { return thread.io_close(-16000); }

fn _is_open(fd: Int) nothrow -> Bool { return thread.io_close(0 - 1000000 - fd) == 0; }

// Wait until a held call was reached.
fn _await_held() nothrow -> Void { _await_held_calls(1); }

fn _await_held_calls(n: Int) nothrow -> Void {
	val t0 = thread.now_ms();
	while thread.io_close(-9000) < n {
		if thread.now_ms() - t0 > 20000 { cons.println("nothing held"); return; }
		_nap(2);
	}
}

// Wait until the number `fd` is free (the numbers below it are in use, see _take_number).
fn _await_free(fd: Int) nothrow -> Bool {
	val t0 = thread.now_ms();
	while thread.now_ms() - t0 < 20000 {
		val got = _take_number(fd);
		if got == fd { return true; }
		val _ = thread.io_close(got);
		_nap(10);
	}
	return false;
}

fn _exec() nothrow -> conc.Executor {
	var b = conc.executor_policy_builder();
	return b.build_executor();
}

fn _join(var vt: conc.VirtualThread<String>) nothrow -> String {
	match vt.join() { Ok(s) => { return s; }, Err(_) => { return "joinerr"; } }
}

// A lost wake must not hang the test.
fn _join_soon(var vt: conc.VirtualThread<String>) nothrow -> String {
	match vt.join_timeout(_ms(10000)) { Ok(s) => { return s; }, Err(_) => { return "still waiting"; } }
}

fn _spawn_text(exec: conc.Executor, var cb: core.Callback0<String>) nothrow -> conc.VirtualThread<String> {
	match conc.spawn_on<type String>(exec, move cb) {
		Ok(vt) => { return move vt; },
		Err(_) => { cons.println("spawn failed"); return conc.spawn<type String>(core.callback0(| | nothrow => { return "spawnerr"; })); }
	}
}

// A read on one carrier has passed the open check and is held in front of its system call (for a regular file: of the
// dup its job reads from) while another carrier closes a sibling handle and takes the number for another file.
fn _race(fd: Int, regular: Bool) nothrow -> Void {
	val f = io.file_from_fd(fd);
	val c1 = io.configure_file(&f, _ms(20000));
	val c2 = io.configure_file(&f, _ms(20000));
	if regular { _hold_dup(fd); } else { _hold_read(fd); }
	var reader = _spawn_text(_exec(), core.callback0(| | captures(move c2) nothrow => { return _read_text(c2, 8); }));
	_await_held();
	var closer = _spawn_text(_exec(), core.callback0(| | captures(move c1, copy fd) nothrow => {
		val r = _close(c1);
		return f"{r} reused:{_take_number(fd) == fd}";
	}));
	_nap(300);
	_release();
	cons.println("reader:" + _join(move reader));
	cons.println("closer:" + _join(move closer));
	_other_untouched(fd);
}

// The file that has the number now is open and nobody took its value.
fn _other_untouched(fd: Int) nothrow -> Void {
	val g = io.file_from_fd(fd);
	val other = io.configure_file(&g, _ms(2000));
	cons.println("other:" + _read_n(other, 8));
}

// 4 reads run and 64 jobs wait in the queue; the harness makes each read stall.
fn _fill_pool(path: String) nothrow -> Array<conc.VirtualThread<Int>> {
	var vts: Array<conc.VirtualThread<Int>> = [];
	var i = 0;
	val before = thread.fs_test_file_op_entries();
	while i < 4 {
		vts.push(conc.spawn<type Int>(core.callback0(| | captures(copy path) => { return _occupy(path); })));
		i = i + 1;
	}
	while thread.fs_test_file_op_entries() < before + 8 { _nap(5); }
	while i < 68 {
		vts.push(conc.spawn<type Int>(core.callback0(| | captures(copy path) => { return _occupy(path); })));
		i = i + 1;
	}
	_nap(300);
	match io.file_builder(path).timeout(_ms(500)).build() { Ok(_) => { cons.println("not full"); }, Err(e) => { cons.println("pool:" + e.kind); } }
	return move vts;
}

// Cancelled jobs that have not started are skipped: there is room once a stalled read ends.
fn _drain_pool(var vts: Array<conc.VirtualThread<Int>>) nothrow -> Void {
	var j = 0;
	while j < vts.len { vts[j].cancel(); j = j + 1; }
	j = 0;
	while j < vts.len { val _j = vts[j].join(); j = j + 1; }
}

// The pool refuses the close of one handle: the file is closed for all of them, and its descriptor is not lost.
fn _close_refused(path: String, fd: Int) nothrow -> Void {
	val f = io.file_from_fd(fd);
	val c1 = io.configure_file(&f, _ms(20000));
	val c2 = io.configure_file(&f, _ms(20000));
	var vts = _fill_pool(path);
	cons.println("first:" + _close(c1));
	cons.println("read:" + _read_n(c2, 4));
	val c3 = io.configure_file(&f, _ms(20000));
	cons.println("read3:" + _read_n(c3, 4));
	_drain_pool(move vts);
	// Until a stalled read ends the pool stays full and refuses the repeated close too.
	var again = _close(c2);
	while again == "saturated:11" { _nap(20); again = _close(c2); }
	cons.println("again:" + again);
	cons.println(f"free:{_await_free(fd)}");
}

// The pool is full when an open file is dropped, and its close then hangs.  Neither the wait for the pool nor the close
// may take the only carrier.
fn _drop_saturated(path: String, fd: Int, cancelled: Bool) nothrow -> Void {
	val go: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
	val go_vt = go.clone();
	var holder = conc.spawn<type Int>(core.callback0(| | captures(copy fd, move go_vt) => {
		val f = io.file_from_fd(fd);
		while go_vt.get().load(_so()) == 0 { _nap(5); }
		return 0;
	}));
	_nap(50);
	var vts = _fill_pool(path);
	_hold_close(fd);
	val t0 = thread.now_ms();
	if cancelled { holder.cancel(); }
	go.get().store(1, _so());
	val _h = holder.join();
	val waited = thread.now_ms() - t0;
	cons.println(f"prompt:{waited < 3000}");
	_drain_pool(move vts);
	_finish_held_close(fd);
}

fn _finish_held_close(fd: Int) nothrow -> Void {
	_await_held();
	val t0 = thread.now_ms();
	_nap(20);
	val slept = thread.now_ms() - t0;
	cons.println(f"carrier free:{slept < 3000}");
	_release();
	cons.println(f"free:{_await_free(fd)}");
}

// A virtual thread that never ran is dropped by the carrier itself, with the open file it captured.
fn _capture_and_cancel(fd: Int) nothrow -> Void {
	val c = _handle_only(fd);
	var vt = conc.spawn<type String>(core.callback0(| | captures(move c) nothrow => { return _read_n(c, 4); }));
	vt.cancel();
	val _j = vt.join();
}

fn _drop_never_started(fd: Int) nothrow -> Void {
	_hold_close(fd);
	val t0 = thread.now_ms();
	_capture_and_cancel(fd);
	val waited = thread.now_ms() - t0;
	cons.println(f"prompt:{waited < 3000}");
	_finish_held_close(fd);
}

// A close needs no memory, so it cannot fail for the lack of it.  The jobs of unrelated files run meanwhile.
fn _no_memory(path: String, fd: Int, how: String) nothrow -> Void {
	val stop: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
	val stop_vt = stop.clone();
	var unrelated = _spawn_text(_exec(), core.callback0(| | captures(copy path, move stop_vt) nothrow => {
		while stop_vt.get().load(_so()) == 0 { val _ = _open_read_drop(path); }
		return "stopped";
	}));
	{
		val f = io.file_from_fd(fd);
		val c = io.configure_file(&f, _ms(20000));
		_fail_alloc(1);
		if how == "close" { cons.println("close:" + _close(c)); }
	}
	_fail_alloc(0);
	cons.println(f"free:{_await_closed(fd)}");
	stop.get().store(1, _so());
	cons.println("unrelated:" + _join(move unrelated));
}

// Wait until `fd` is not an open file.  Unlike _await_free this works while other files are opened.
fn _await_closed(fd: Int) nothrow -> Bool {
	val t0 = thread.now_ms();
	while thread.now_ms() - t0 < 20000 {
		if not _is_open(fd) { return true; }
		_nap(2);
	}
	return false;
}

// Without memory for the job or for the close it reserves, an open fails and keeps no descriptor.
fn _open_no_memory(path: String, fd: Int) nothrow -> Void {
	// The start of the pool's threads allocates too.
	val _ = _open_read_drop(path);
	_nap(100);
	val free_fd = thread.test_eventfd_create();
	val _ = thread.io_close(free_fd);
	var n = 1;
	while n <= 2 {
		_fail_alloc(n);
		match io.file_builder(path).timeout(_ms(20000)).build() { Ok(_) => { cons.println("opened"); }, Err(e) => { cons.println("open:" + _err(e)); } }
		_fail_alloc(0);
		n = n + 1;
	}
	val same = thread.test_eventfd_create();
	cons.println(f"none kept:{same == free_fd}");
	val _ = thread.io_close(same);
	_fail_alloc(2);
	val f = io.file_from_fd(fd);
	_fail_alloc(0);
	val c = io.configure_file(&f, _ms(20000));
	cons.println("wrapped:" + _read_n(c, 4) + " " + _close(c));
	cons.println(f"left open:{_is_open(fd)}");
	cons.println(_open_read_drop(path));
}

fn _open_many(path: String, n: Int) nothrow -> Array<io.ConfiguredFile> {
	var files: Array<io.ConfiguredFile> = [];
	val t0 = thread.now_ms();
	while files.len < n and thread.now_ms() - t0 < 20000 {
		match io.file_builder(path).timeout(_ms(20000)).build() { Ok(f) => { files.push(move f); }, Err(e) => { _nap(20); } }
	}
	return move files;
}

// More files than the pool's queue has room for are dropped while it is full.  The descriptor limit of the run lets the
// second set of files open only once the descriptors of the first are closed.
fn _drop_many(path: String, n: Int) nothrow -> Void {
	var vts: Array<conc.VirtualThread<Int>> = [];
	{
		val files = _open_many(path, n);
		cons.println(f"opened:{files.len}");
		vts = _fill_pool(path);
		val t0 = thread.now_ms();
		{ val gone = move files; }
		val took = thread.now_ms() - t0;
		cons.println(f"prompt:{took < 1000}");
	}
	// The queued closes took no room from other work and gave it none.
	match io.file_builder(path).timeout(_ms(500)).build() { Ok(_) => { cons.println("not full"); }, Err(e) => { cons.println("pool:" + e.kind); } }
	_drain_pool(move vts);
	val again = _open_many(path, n);
	cons.println(f"again:{again.len}");
}

// The close job ran, but its result found no free slot: the same error, and the number must not be closed again.
fn _no_result_slot(fd: Int) nothrow -> Void {
	val f = io.file_from_fd(fd);
	val c = io.configure_file(&f, _ms(20000));
	var handles: Array<Int> = [];
	while true {
		val h = thread.fs_file_op(7, 0, "", io.buffer_ptr(io.buffer(1)), 0, 0, 0, 0);
		if h < 1 { break; }
		handles.push(h);
	}
	cons.println("close:" + _close(c));
	val fd2 = _take_number(fd);
	cons.println("again:" + _close(c));
	while handles.len > 0 {
		match handles.pop() { Some(h) => { val _ = thread.fs_result_free(h); }, None => { } }
	}
	cons.println(f"reused:{fd2 == fd}");
	_other_untouched(fd2);
}

// Two reads of one descriptor wait on two handles; the close of a third handle ends both.
fn _two_readers() nothrow -> Void {
	val f = io.file_from_fd(thread.test_eventfd_create());
	val c1 = io.configure_file(&f, _ms(30000));
	val c2 = io.configure_file(&f, _ms(30000));
	val c3 = io.configure_file(&f, _ms(30000));
	var r1 = conc.spawn<type String>(core.callback0(| | captures(move c1) nothrow => { return _read_n(c1, 8); }));
	_nap(50);
	var r2 = conc.spawn<type String>(core.callback0(| | captures(move c2) nothrow => { return _read_n(c2, 8); }));
	_nap(50);
	val t0 = thread.now_ms();
	cons.println("close:" + _close(c3));
	cons.println("r1:" + _join(move r1));
	cons.println("r2:" + _join(move r2));
	val waited = thread.now_ms() - t0;
	cons.println(f"prompt:{waited < 10000}");
}

// Two reads and the close of a third handle, all on one carrier.  Reader A gets no memory for the timer of its wait
// (`always`: nobody does, for no wait), and reader B takes its place in the reactor, so that the close wakes only B.
fn _displaced_reader(always: Bool) nothrow -> Void {
	val fd = thread.test_eventfd_create();
	val f = io.file_from_fd(fd);
	val ca = io.configure_file(&f, _ms(60000));
	val cb = io.configure_file(&f, _ms(60000));
	val cc = io.configure_file(&f, _ms(60000));
	val exec = _exec();
	var a = _spawn_text(exec, core.callback0(| | captures(move ca, copy always) nothrow => {
		if always { _fail_timers(true); } else { _fail_one_timer(); }
		return _read_n(ca, 8);
	}));
	_nap(100);
	var b = _spawn_text(exec, core.callback0(| | captures(move cb) nothrow => { return _read_n(cb, 8); }));
	_nap(100);
	var closer = _spawn_text(exec, core.callback0(| | captures(move cc) nothrow => {
		val r = _close(cc);
		return f"{r} no timer:{_failed_timers() > 0}";
	}));
	cons.println("close:" + _join_soon(move closer));
	cons.println(f"reused:{_take_number(fd) == fd}");
	cons.println("a:" + _join_soon(move a));
	cons.println("b:" + _join_soon(move b));
	_other_untouched(fd);
}

// Reader A waits on a pipe-like file and is held in front of the collection of the readiness; reader B takes its place in
// the reactor.  A third handle closes the file and another file gets the number.  A reader of that file must not lose
// its wake to A.  The close waits for A if A may still touch the number: then A goes on first.
fn _replacement_reader() nothrow -> Void {
	val fd = thread.test_eventfd_create();
	val f = io.file_from_fd(fd);
	val ca = io.configure_file(&f, _ms(20000));
	val cb = io.configure_file(&f, _ms(20000));
	val cc = io.configure_file(&f, _ms(20000));
	var a = _spawn_text(_exec(), core.callback0(| | captures(move ca) nothrow => { _hold_collect(); return _read_n(ca, 8); }));
	_await_held();
	var b = _spawn_text(_exec(), core.callback0(| | captures(move cb) nothrow => { return _read_n(cb, 8); }));
	_nap(200);
	val closed: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
	val closed_vt = closed.clone();
	var closer = _spawn_text(_exec(), core.callback0(| | captures(move cc, move closed_vt) nothrow => {
		val r = _close(cc);
		closed_vt.get().store(1, _so());
		return r;
	}));
	val t0 = thread.now_ms();
	while closed.get().load(_so()) == 0 and thread.now_ms() - t0 < 500 { _nap(5); }
	if closed.get().load(_so()) == 0 { _release_first(1); }
	cons.println("close:" + _join(move closer));
	var fd2 = thread.test_eventfd_create();
	while fd2 < fd { fd2 = thread.test_eventfd_create(); }
	cons.println(f"reused:{fd2 == fd}");
	val g = io.file_from_fd(fd2);
	val cg = io.configure_file(&g, _ms(3000));
	var reader = _spawn_text(_exec(), core.callback0(| | captures(move cg) nothrow => { _hold_collect(); return _read_n(cg, 8); }));
	_await_held_calls(2);
	thread.test_eventfd_write(fd2, 1);
	_nap(200);
	_release_first(1);
	cons.println("a:" + _join(move a));
	cons.println("b:" + _join(move b));
	_release();
	cons.println("other:" + _join(move reader));
}

// A close that waits for a read of another handle finds no memory for its timer.  It still ends at its deadline, and
// the read closes the descriptor when it is done.
fn _drain_without_timer(fd: Int) nothrow -> Void {
	_log_close(fd);
	val f = io.file_from_fd(fd);
	val c1 = io.configure_file(&f, _ms(300));
	val c2 = io.configure_file(&f, _ms(20000));
	_hold_dup(fd);
	var reader = _spawn_text(_exec(), core.callback0(| | captures(move c2) nothrow => { return _read_text(c2, 4); }));
	_await_held();
	val t0 = thread.now_ms();
	var closer = _spawn_text(_exec(), core.callback0(| | captures(move c1) nothrow => {
		_fail_timers(true);
		val r = _close(c1);
		_fail_timers(false);
		return f"{r} no timer:{_failed_timers() > 0}";
	}));
	cons.println("close:" + _join(move closer));
	val took = thread.now_ms() - t0;
	cons.println(f"in time:{took >= 300 and took < 3000}");
	cons.println(f"open:{_is_open(fd)}");
	_release();
	cons.println("reader:" + _join(move reader));
	cons.println(f"free:{_await_closed(fd)}");
}

// The same without memory for an entry in the run queue either: the closer uses up the spare entries of its executor.
fn _drain_without_queue_entry(fd: Int) nothrow -> Void {
	_log_close(fd);
	val f = io.file_from_fd(fd);
	val c1 = io.configure_file(&f, _ms(300));
	val c2 = io.configure_file(&f, _ms(20000));
	_hold_dup(fd);
	var reader = _spawn_text(_exec(), core.callback0(| | captures(move c2) nothrow => { return _read_text(c2, 4); }));
	_await_held();
	val exec = _exec();
	val t0 = thread.now_ms();
	var closer = _spawn_text(exec, core.callback0(| | captures(move c1, copy exec) nothrow => {
		var others: Array<conc.VirtualThread<String>> = [];
		while others.len < 17 { others.push(_spawn_text(exec, core.callback0(| | nothrow => { return "ran"; }))); }
		_fail_queue_entries();
		_fail_timers(true);
		val r = _close(c1);
		_fail_timers(false);
		return f"{r} no timer:{_failed_timers() > 0} no entry:{_failed_queue_entries() > 0}";
	}));
	cons.println("close:" + _join_soon(move closer));
	val took = thread.now_ms() - t0;
	cons.println(f"in time:{took >= 300 and took < 3000}");
	cons.println(f"open:{_is_open(fd)}");
	_release();
	cons.println("reader:" + _join_soon(move reader));
	cons.println(f"free:{_await_closed(fd)}");
}

// Give a descriptor to a file and drop the file.  Only `file_took_fd` says who has to close it.
fn _adopt(fd: Int) nothrow -> String {
	val f = io.file_from_fd(fd);
	if io.file_took_fd(f) { return "taken"; }
	val open_before = _is_open(fd);
	val closed = _close(io.configure_file(&f, _ms(2000)));
	val rc = thread.io_close(fd);
	return f"left to the caller, open:{open_before} close:{closed} caller's close:{rc}";
}

fn _adopt_and_report(fd: Int) nothrow -> Void {
	cons.println(_adopt(fd));
	cons.println(f"free:{_await_closed(fd)}");
}

fn _adopt_with(fd: Int, how: String) nothrow -> Void {
	_log_close(fd);
	var handles: Array<Int> = [];
	if how == "no-workers" { _no_threads(); }
	else if how != "ok" {
		// The start of the pool's threads allocates too.
		cons.println("first " + _adopt(thread.test_eventfd_create()));
		_nap(100);
		if how == "no-job" { _fail_alloc(1); }
		else if how == "no-reservation" { _fail_alloc(2); }
		else {
			while true {
				val h = thread.fs_file_op(7, 0, "", io.buffer_ptr(io.buffer(1)), 0, 0, 0, 0);
				if h < 1 { break; }
				handles.push(h);
			}
		}
	}
	_adopt_and_report(fd);
	while handles.len > 0 {
		match handles.pop() { Some(h) => { val _ = thread.fs_result_free(h); }, None => { } }
	}
}

// The first file of the program is a descriptor it already holds, and the pool can start no worker.
fn _wrap_without_workers(fd: Int, path: String) nothrow -> Void {
	_log_close(fd);
	_mark_carrier();
	_no_threads();
	{
		val c = _handle_only(fd);
		cons.println("wrapped:" + _read_n(c, 4));
	}
	cons.println(f"left open:{_is_open(fd)}");
	cons.println(_open_read_drop(path));
}

// --- streams made from a file ----------------------------------------------------------------------------------

fn _open_stream(path: String) nothrow -> core.Result<io.ConfiguredInputStream, io.IoError> {
	match io.file_builder(path).timeout(_ms(20000)).build() {
		Ok(f) => { return core.Result::Ok(io.configured_input_from_file(f, 64)); },
		Err(e) => { return core.Result::Err(e); }
	}
}

// The stream keeps the file open after its handle went, and closes it when it goes itself.
fn _stream_loop(path: String) nothrow -> Void {
	var i = 0;
	while i < 200 {
		match _open_stream(path) {
			Ok(s) => {
				if i % 2 == 0 {
					match s.read_line() {
						Ok(line) => { if line != "0123456789" { cons.println("line:" + line); return; } },
						Err(e) => { cons.println("read:" + _err(e)); return; }
					}
				}
			},
			Err(e) => { cons.println(f"iteration {i}: " + _err(e)); return; }
		}
		i = i + 1;
	}
	cons.println("done");
}

fn _stream_after_close() nothrow -> Void {
	val fd = thread.test_eventfd_create();
	val f = io.file_from_fd(fd);
	val c1 = io.configure_file(&f, _ms(2000));
	val c2 = io.configure_file(&f, _ms(2000));
	val s = io.configured_input_from_file(c2, 64);
	cons.println("close1:" + _close(c1));
	cons.println(f"reused:{_take_number(fd) == fd}");
	var b = io.buffer(8);
	match s.read(b) { Ok(n) => { cons.println("stream:ok:" + fmt.format_int(n)); }, Err(e) => { cons.println("stream:" + _err(e)); } }
	_other_untouched(fd);
}

// --- while the process exits ----------------------------------------------------------------------------------

// An open file in the process-wide registry.
struct Kept { file: io.ConfiguredFile }

fn _keep(fd: Int) nothrow -> Void {
	_log_close(fd);
	val kept = runtime.global_registry().set<type Kept>(Kept(file = _handle_only(fd)));
	cons.println(f"kept:{kept}");
}

fn _drop_at_exit(path: String) nothrow -> Void {
	match io.file_builder(path).timeout(_ms(20000)).build() {
		Ok(f) => {
			val kept = runtime.global_registry().set<type Kept>(Kept(file = move f));
			cons.println(f"kept:{kept}");
		},
		Err(e) => { cons.println("open:" + _err(e)); }
	}
}

// The pool has a full queue of reads when the process exits.
fn _exit_with_full_pool(path: String, fd: Int) nothrow -> Void {
	val vts = _fill_pool(path);
	_keep(fd);
}

// The only carrier of an executor is busy when the program ends, so the virtual thread that owns the file is still in
// its queue; the shutdown of the executor drops it on that carrier.
fn _exit_with_queued_owner(fd: Int) nothrow -> Void {
	_log_close(fd);
	val exec = _exec();
	val busy: core.Arc<sync.AtomicInt> = core.arc<type sync.AtomicInt>(sync.atomic_int(0));
	val busy_vt = busy.clone();
	var spin = _spawn_text(exec, core.callback0(| | captures(move busy_vt) nothrow => {
		_mark_carrier();
		busy_vt.get().store(1, _so());
		val t0 = thread.now_ms();
		while thread.now_ms() - t0 < 500 { }
		return "spun";
	}));
	while busy.get().load(_so()) == 0 { _nap(2); }
	val c = _handle_only(fd);
	var owner = _spawn_text(exec, core.callback0(| | captures(move c) nothrow => { return "ran:" + _read_n(c, 4); }));
	cons.println("queued");
}

// A value in the registry writes a last record to a new file when it is destroyed.
struct Recorder { path: String }

implement core.Destructible for Recorder {
	pub fn destroy(var self: Recorder) nothrow -> Void {
		match io.file_builder(self.path).timeout(_ms(20000)).build() {
			// Off a virtual thread std.console writes nothing.
			Ok(f) => { thread.console_writeln("opened"); },
			Err(e) => { thread.console_writeln("open:" + _err(e)); }
		}
	}
}

fn _open_at_exit(path: String) nothrow -> Void {
	val kept = runtime.global_registry().set<type Recorder>(Recorder(path = path));
	cons.println(f"kept:{kept}");
}

pub fn main(argv: Array<String>) nothrow -> Int {
	val what = argv[1];
	if what == "shared-close" { _shared_close(); }
	else if what == "close-wakes-reader" { _close_wakes_reader(); }
	else if what == "shared-regular" { _shared_regular(_int_arg(argv[2])); }
	else if what == "single" { _single(argv[2]); }
	else if what == "drop-loop" { _drop_loop(argv[2]); }
	else if what == "drop-after-close" { _drop_after_close(argv[2]); }
	else if what == "drop-last" { _drop_last(_int_arg(argv[2]), _int_arg(argv[3])); }
	else if what == "drop-cancelled" { _drop_cancelled(argv[2]); }
	else if what == "drop-saturated" { _drop_saturated(argv[2], _int_arg(argv[3]), argv.len > 4); }
	else if what == "race" { _race(thread.test_eventfd_create(), false); }
	else if what == "race-regular" { _race(_int_arg(argv[2]), true); }
	else if what == "close-refused" { _close_refused(argv[2], _int_arg(argv[3])); }
	else if what == "drop-never-started" { _drop_never_started(_int_arg(argv[2])); }
	else if what == "captured-by-unstarted" { _capture_and_cancel(_int_arg(argv[2])); cons.println(f"free:{_await_free(_int_arg(argv[2]))}"); }
	else if what == "no-memory" { _no_memory(argv[2], _int_arg(argv[3]), argv[4]); }
	else if what == "open-no-memory" { _open_no_memory(argv[2], _int_arg(argv[3])); }
	else if what == "replacement-reader" { _replacement_reader(); }
	else if what == "drain-without-timer" { _drain_without_timer(_int_arg(argv[2])); }
	else if what == "drain-without-queue-entry" { _drain_without_queue_entry(_int_arg(argv[2])); }
	else if what == "displaced-reader" { _displaced_reader(argv[2] == "always"); }
	else if what == "adopt" { _adopt_with(_int_arg(argv[2]), argv[3]); }
	else if what == "wrap-without-workers" { _wrap_without_workers(_int_arg(argv[2]), argv[3]); }
	else if what == "drop-many" { _drop_many(argv[2], 100); }
	else if what == "no-result-slot" { _no_result_slot(_int_arg(argv[2])); }
	else if what == "two-readers" { _two_readers(); }
	else if what == "stream-loop" { _stream_loop(argv[2]); }
	else if what == "stream-after-close" { _stream_after_close(); }
	else if what == "drop-at-exit" { _drop_at_exit(argv[2]); }
	else if what == "keep" { _keep(_int_arg(argv[2])); }
	else if what == "exit-full-pool" { _exit_with_full_pool(argv[2], _int_arg(argv[3])); }
	else if what == "exit-queued-owner" { _exit_with_queued_owner(_int_arg(argv[2])); }
	else if what == "open-at-exit" { _open_at_exit(argv[2]); }
	else { return 9; }
	return 0;
}
"""


# Preloaded into the program.  The program controls it with close() of negative numbers, which it can reach through
# `lang.thread.io_close`: -(N * 1000 + fd) with N = 1 read, 2 fcntl(F_DUPFD_CLOEXEC), 4 close: hold the next
# such call on `fd` until the release; N = 3: write "closed by <carrier | main | other>" to stderr when `fd` is closed;
# -5000 - n: the n-th next calloc of this thread fails (n = 0: none); -7000: this thread is a carrier; -8000 - n: release
# the first n held calls (n = 0: all); -9000: how many calls were held so far; -10000: after the next read of this thread
# that would block, hold its second lock (the first registers the wait, the second collects the readiness); -11000: this
# thread starts no thread; -12000 - n: malloc(n) fails on this thread (n = 0: none); -13000: how often it did;
# -14000 - n: only the next n of them fail; -15001: if the malloc that follows such a failure on this thread is
# malloc(16), it fails too; -16000: how often that happened; -1000000 - fd: 0 if `fd` is open.
_HOOKS_C = """
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stddef.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

extern void *__libc_calloc(size_t n, size_t size);
extern void *__libc_malloc(size_t size);
static atomic_int hold_kind, hold_fd, held, released, log_fd = -1;
static __thread int fail_calloc, is_carrier, hold_collect, locks_to_hold, no_threads, failed_mallocs, fail_times, fail_pairs, failed_pairs, just_failed;
static __thread size_t fail_malloc;
static int (*real_lock)(pthread_mutex_t *);
static int (*real_create)(pthread_t *, const pthread_attr_t *, void *(*)(void *), void *);

__attribute__((constructor)) static void find_real(void) {
	real_create = dlsym(RTLD_NEXT, "pthread_create");
	real_lock = dlsym(RTLD_NEXT, "pthread_mutex_lock");
}

static void hold(void) {
	int index = atomic_fetch_add(&held, 1);
	for (int i = 0; i < 20000 && atomic_load(&released) <= index; i++) usleep(1000);
}

static void maybe_hold(int kind, int fd) {
	int want = kind;
	if (fd >= 0 && atomic_load(&hold_fd) == fd && atomic_compare_exchange_strong(&hold_kind, &want, 0)) hold();
}

void *calloc(size_t n, size_t size) {
	if (fail_calloc > 0 && --fail_calloc == 0) { errno = ENOMEM; return NULL; }
	return __libc_calloc(n, size);
}

void *malloc(size_t size) {
	int after_failure = just_failed;
	just_failed = 0;
	if (fail_malloc && size == fail_malloc) {
		if (fail_times > 0 && --fail_times == 0) fail_malloc = 0;
		failed_mallocs++;
		just_failed = 1;
		errno = ENOMEM;
		return NULL;
	}
	if (fail_pairs && after_failure && size == 16) { failed_pairs++; errno = ENOMEM; return NULL; }
	return __libc_malloc(size);
}

int pthread_mutex_lock(pthread_mutex_t *mu) {
	if (locks_to_hold > 0 && --locks_to_hold == 0) hold();
	if (!real_lock) find_real();
	return real_lock(mu);
}

int pthread_create(pthread_t *t, const pthread_attr_t *attr, void *(*fn)(void *), void *arg) {
	if (no_threads) return EAGAIN;
	if (!real_create) find_real();
	return real_create(t, attr, fn, arg);
}

ssize_t read(int fd, void *buf, size_t len) {
	maybe_hold(1, fd);
	ssize_t n = syscall(SYS_read, fd, buf, len);
	if (hold_collect && n < 0 && errno == EAGAIN) { hold_collect = 0; locks_to_hold = 2; }
	return n;
}

static int do_fcntl(int fd, int cmd, va_list ap) {
	if (cmd == F_DUPFD_CLOEXEC) maybe_hold(2, fd);
	switch (cmd) {
	case F_GETFD: case F_GETFL: case F_GETOWN: case F_GETSIG: case F_GETLEASE: case F_GETPIPE_SZ:
		return (int)syscall(SYS_fcntl, fd, cmd);
	case F_DUPFD: case F_DUPFD_CLOEXEC: case F_SETFD: case F_SETFL: case F_SETOWN: case F_SETSIG: case F_SETLEASE: case F_NOTIFY: case F_SETPIPE_SZ:
		return (int)syscall(SYS_fcntl, fd, cmd, va_arg(ap, int));
	default:
		return (int)syscall(SYS_fcntl, fd, cmd, va_arg(ap, void *));
	}
}

int fcntl(int fd, int cmd, ...) { va_list ap; va_start(ap, cmd); int rc = do_fcntl(fd, cmd, ap); va_end(ap); return rc; }
int fcntl64(int fd, int cmd, ...) { va_list ap; va_start(ap, cmd); int rc = do_fcntl(fd, cmd, ap); va_end(ap); return rc; }

static void log_close(void) {
	const char *who = is_carrier ? "closed by carrier\\n" : getpid() == gettid() ? "closed by main\\n" : "closed by other\\n";
	ssize_t n = write(2, who, strlen(who));
	(void)n;
}

int close(int fd) {
	if (fd <= -1000000) return syscall(SYS_fcntl, -fd - 1000000, F_GETFD) < 0 ? -1 : 0;
	if (fd <= -1000) {
		int kind = -fd / 1000;
		if (kind == 9) return atomic_load(&held);
		if (kind == 13) return failed_mallocs;
		if (kind == 16) return failed_pairs;
		if (kind == 8) atomic_store(&released, -fd % 1000 ? -fd % 1000 : 1000000);
		else if (kind == 10) hold_collect = 1;
		else if (kind == 11) no_threads = 1;
		else if (kind == 12) { fail_malloc = (size_t)(-fd % 1000); fail_times = 0; }
		else if (kind == 14) fail_times = -fd % 1000;
		else if (kind == 15) fail_pairs = -fd % 1000;
		else if (kind == 7) is_carrier = 1;
		else if (kind == 5) fail_calloc = -fd % 1000;
		else if (kind == 3) atomic_store(&log_fd, -fd % 1000);
		else { atomic_store(&hold_fd, -fd % 1000); atomic_store(&hold_kind, kind); }
		return 0;
	}
	maybe_hold(4, fd);
	if (fd >= 0 && fd == atomic_load(&log_fd)) { atomic_store(&log_fd, -1); log_close(); }
	return (int)syscall(SYS_close, fd);
}
"""

_POOL_STALL = {"DRIFT_IO_TEST_STALL_MS": "5000", "DRIFT_IO_TEST_STALL_OPS": "r"}


def compile_program(out_dir: Path) -> Path:
	src = out_dir / "shared_close.drift"
	src.write_text(SOURCE, encoding="utf-8")
	out = out_dir / "shared_close"
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--test-build-only", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out)],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert res.returncode == 0, f"compile failed: {res.stderr[:1500]}"
	return out


@pytest.fixture(scope="module")
def program(tmp_path_factory: pytest.TempPathFactory) -> Path:
	return compile_program(tmp_path_factory.mktemp("shared_close"))


@pytest.fixture
def data_file(tmp_path: Path) -> Path:
	path = tmp_path / "data.txt"
	path.write_text("0123456789", encoding="utf-8")
	return path


def open_high(path: Path) -> int:
	"""Open `path` under a number above those the program's runtime takes for itself at any time, which would otherwise
	get the number once the program closes it."""
	low = os.open(path, os.O_RDONLY)
	try:
		return fcntl.fcntl(low, fcntl.F_DUPFD, 100)
	finally:
		os.close(low)


def _run(program: Path, *args: str, **kwargs: Any) -> list[str]:
	return _run_process(program, *args, **kwargs).stdout.splitlines()


def _run_process(program: Path, *args: str, pass_fds: tuple[int, ...] = (), env: dict[str, str] | None = None, nofile: int | None = None) -> subprocess.CompletedProcess[str]:
	def limit() -> None:
		resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
	res = subprocess.run(
		[str(program), *args], capture_output=True, text=True, timeout=sanitizer_timeout(60), pass_fds=pass_fds,
		env={**os.environ, **(env or {})}, preexec_fn=limit if nofile is not None else None,
	)
	assert res.returncode == 0, (res.returncode, res.stdout, res.stderr[:800])
	return res


def test_closing_one_handle_closes_them_all(program: Path) -> None:
	assert _run(program, "shared-close") == [
		"close1:ok", "reused:true", "read1:errno:9", "read2:errno:9", "write2:errno:9", "close2:ok", "read3:errno:9",
		"other:ok:8", "otherclose:ok",
	]


def test_close_ends_a_read_that_waits_on_another_handle(program: Path) -> None:
	assert _run(program, "close-wakes-reader") == ["close1:ok", "reused:true", "reader:errno:9", "prompt:true", "other:ok:8"]


def test_handles_of_a_regular_file_share_position_and_close(program: Path, data_file: Path) -> None:
	fd = open_high(data_file)
	try:
		lines = _run(program, "shared-regular", str(fd), pass_fds=(fd,))
	finally:
		os.close(fd)
	assert lines == ["read1:text:0123", "read2:text:4567", "close2:ok", "reused:true", "read1:errno:9", "close1:ok", "other:ok:8"]


def test_single_handle_open_read_close(program: Path, data_file: Path) -> None:
	assert _run(program, "single", str(data_file)) == ["read:text:0123456789", "eof:ok:0", "close:ok", "again:ok", "after:errno:9"]


def test_drop_without_close_frees_the_descriptor(program: Path, data_file: Path) -> None:
	assert _run(program, "drop-loop", str(data_file), nofile=_NOFILE) == ["done"]


def test_drop_after_close_leaves_a_reused_descriptor_alone(program: Path, data_file: Path) -> None:
	assert _run(program, "drop-after-close", str(data_file)) == ["close:ok", "other:ok:8"]


def test_drop_of_a_cancelled_virtual_thread_frees_the_descriptor(program: Path, data_file: Path) -> None:
	assert _run(program, "drop-cancelled", str(data_file), nofile=_NOFILE) == ["done"]


@pytest.fixture(scope="module")
def hooks(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
	if asan_active() or not sys.platform.startswith("linux") or shutil.which("clang") is None:
		pytest.skip("needs clang, Linux and a program without ASan (which replaces the same functions)")
	out_dir = tmp_path_factory.mktemp("hooks")
	(out_dir / "hooks.c").write_text(_HOOKS_C, encoding="utf-8")
	res = subprocess.run(["clang", "-shared", "-fPIC", "-O1", "-o", str(out_dir / "hooks.so"), str(out_dir / "hooks.c")], capture_output=True, text=True)
	assert res.returncode == 0, res.stderr
	return {"LD_PRELOAD": str(out_dir / "hooks.so")}


@pytest.fixture
def data_fd(data_file: Path) -> Iterator[int]:
	fd = open_high(data_file)
	yield fd
	os.close(fd)


def test_read_never_moves_to_a_file_that_reuses_the_number(program: Path, hooks: dict[str, str]) -> None:
	assert _run(program, "race", env=hooks) == ["reader:errno:9", "closer:ok reused:true", "other:ok:8"]


def test_pooled_read_never_moves_to_a_file_that_reuses_the_number(program: Path, hooks: dict[str, str], data_fd: int) -> None:
	# The read began before the close, so it still reads its own file.
	assert _run(program, "race-regular", str(data_fd), pass_fds=(data_fd,), env=hooks) == ["reader:text:01234567", "closer:ok reused:true", "other:ok:8"]


def test_refused_close_does_not_reopen_the_file(program: Path, hooks: dict[str, str], data_file: Path, data_fd: int) -> None:
	lines = _run(program, "close-refused", str(data_file), str(data_fd), pass_fds=(data_fd,), env={**hooks, **_POOL_STALL})
	assert lines == ["pool:saturated", "first:saturated:11", "read:errno:9", "read3:errno:9", "again:ok", "free:true"]


@pytest.mark.parametrize("cancelled", [False, True])
def test_drop_with_a_full_pool_and_a_slow_close_keeps_the_carrier_free(program: Path, hooks: dict[str, str], data_file: Path, data_fd: int, cancelled: bool) -> None:
	args = [str(data_file), str(data_fd)] + (["cancelled"] if cancelled else [])
	lines = _run(program, "drop-saturated", *args, pass_fds=(data_fd,), env={**hooks, **_POOL_STALL})
	assert lines == ["pool:saturated", "prompt:true", "carrier free:true", "free:true"]


def test_drop_by_the_carrier_itself_with_a_slow_close(program: Path, hooks: dict[str, str], data_fd: int) -> None:
	assert _run(program, "drop-never-started", str(data_fd), pass_fds=(data_fd,), env=hooks) == ["prompt:true", "carrier free:true", "free:true"]


@pytest.mark.parametrize(("how", "expected"), [("close", ["close:ok"]), ("drop", [])])
def test_close_needs_no_memory(program: Path, hooks: dict[str, str], data_file: Path, data_fd: int, how: str, expected: list[str]) -> None:
	assert _run(program, "no-memory", str(data_file), str(data_fd), how, pass_fds=(data_fd,), env=hooks) == [*expected, "free:true", "unrelated:stopped"]


def test_open_without_memory_fails_and_keeps_no_descriptor(program: Path, hooks: dict[str, str], data_file: Path, data_fd: int) -> None:
	assert _run(program, "open-no-memory", str(data_file), str(data_fd), pass_fds=(data_fd,), env=hooks) == [
		"open:errno:12", "open:errno:12", "none kept:true", "wrapped:errno:9 ok", "left open:true", "text:0123456789",
	]


def test_many_drops_with_a_full_pool(program: Path, data_file: Path) -> None:
	assert _run(program, "drop-many", str(data_file), env=_POOL_STALL, nofile=150) == [
		"opened:100", "pool:saturated", "prompt:true", "pool:saturated", "again:100",
	]


def test_close_without_a_result_slot_succeeds_once(program: Path, data_fd: int) -> None:
	assert _run(program, "no-result-slot", str(data_fd), pass_fds=(data_fd,)) == ["close:ok", "again:ok", "reused:true", "other:ok:8"]


def test_close_ends_two_waiting_reads(program: Path) -> None:
	assert _run(program, "two-readers") == ["close:ok", "r1:errno:9", "r2:errno:9", "prompt:true"]


def test_old_reader_does_not_take_the_wake_of_a_file_that_reuses_the_number(program: Path, hooks: dict[str, str]) -> None:
	assert _run(program, "replacement-reader", env=hooks) == ["close:ok", "reused:true", "a:errno:9", "b:errno:9", "other:ok:8"]


def test_close_that_waits_for_a_read_needs_no_timer(program: Path, hooks: dict[str, str], data_fd: int) -> None:
	res = _run_process(program, "drain-without-timer", str(data_fd), pass_fds=(data_fd,), env=hooks)
	assert res.stdout.splitlines() == ["close:timeout:110 no timer:true", "in time:true", "open:true", "reader:text:0123", "free:true"]
	assert res.stderr == "closed by other\n"


def test_close_that_waits_for_a_read_needs_no_queue_entry(program: Path, hooks: dict[str, str], data_fd: int) -> None:
	res = _run_process(program, "drain-without-queue-entry", str(data_fd), pass_fds=(data_fd,), env=hooks)
	assert res.stdout.splitlines() == ["close:timeout:110 no timer:true no entry:true", "in time:true", "open:true", "reader:text:0123", "free:true"]
	assert res.stderr == "closed by other\n"


@pytest.mark.parametrize("timers", ["once", "always"])
def test_close_ends_a_displaced_read_that_has_no_timer(program: Path, hooks: dict[str, str], timers: str) -> None:
	assert _run(program, "displaced-reader", timers, env=hooks) == ["close:ok no timer:true", "reused:true", "a:errno:9", "b:errno:9", "other:ok:8"]


@pytest.mark.parametrize("how", ["ok", "no-job", "no-reservation", "no-workers", "full-table"])
def test_caller_learns_who_owns_the_descriptor(program: Path, hooks: dict[str, str], how: str) -> None:
	low_r, w = os.pipe()
	r = fcntl.fcntl(low_r, fcntl.F_DUPFD, 100)
	os.close(low_r)
	try:
		res = _run_process(program, "adopt", str(r), how, pass_fds=(r,), env=hooks)
		# The program's copy shares the flags with this one.
		nonblocking = bool(fcntl.fcntl(r, fcntl.F_GETFL) & os.O_NONBLOCK)
	finally:
		os.close(r)
		os.close(w)
	outcome = "taken" if how == "ok" else "left to the caller, open:true close:ok caller's close:0"
	assert res.stdout.splitlines() == [*([] if how in ("ok", "no-workers") else ["first taken"]), outcome, "free:true"]
	assert res.stderr.count("closed by") == 1
	assert nonblocking == (how == "ok")


def test_descriptor_is_not_taken_without_a_worker_to_close_it(program: Path, hooks: dict[str, str], data_file: Path, data_fd: int) -> None:
	res = _run_process(program, "wrap-without-workers", str(data_fd), str(data_file), pass_fds=(data_fd,), env=hooks)
	assert (res.stdout.splitlines(), res.stderr) == (["wrapped:errno:9", "left open:true", "open:errno:12"], "")


def test_stream_owns_the_file_it_was_made_from(program: Path, data_file: Path) -> None:
	assert _run(program, "stream-loop", str(data_file), nofile=_NOFILE) == ["done"]


def test_stream_sees_the_close_of_a_handle(program: Path) -> None:
	assert _run(program, "stream-after-close") == ["close1:ok", "reused:true", "stream:errno:9", "other:ok:8"]


def test_file_dropped_while_the_process_exits(program: Path, data_file: Path) -> None:
	assert _run(program, "drop-at-exit", str(data_file)) == ["kept:true"]


def test_destructor_that_opens_a_file_while_the_process_exits(program: Path, data_file: Path) -> None:
	assert _run(program, "open-at-exit", str(data_file)) == ["kept:true", "opened"]


def test_file_is_closed_before_the_process_exits(program: Path, hooks: dict[str, str], data_fd: int) -> None:
	res = _run_process(program, "keep", str(data_fd), pass_fds=(data_fd,), env=hooks)
	assert (res.stdout, res.stderr) == ("kept:true\n", "closed by other\n")


def test_file_is_closed_before_exit_ahead_of_a_full_queue(program: Path, hooks: dict[str, str], data_file: Path, data_fd: int) -> None:
	# The 64 queued reads would take the workers longer than the 2 s the exit waits for them.
	res = _run_process(program, "exit-full-pool", str(data_file), str(data_fd), pass_fds=(data_fd,), env={**hooks, "DRIFT_IO_TEST_STALL_MS": "1000", "DRIFT_IO_TEST_STALL_OPS": "or"})
	assert (res.stdout, res.stderr) == ("pool:saturated\nkept:true\n", "closed by other\n")


def test_exit_does_not_wait_for_stuck_workers(program: Path, hooks: dict[str, str], data_file: Path, data_fd: int) -> None:
	t0 = time.monotonic()
	res = _run_process(program, "exit-full-pool", str(data_file), str(data_fd), pass_fds=(data_fd,), env={**hooks, "DRIFT_IO_TEST_STALL_MS": "30000", "DRIFT_IO_TEST_STALL_OPS": "r"})
	assert res.stdout == "pool:saturated\nkept:true\n"
	assert time.monotonic() - t0 < 20


def test_file_of_a_queued_virtual_thread_is_closed_off_the_carrier_at_exit(program: Path, hooks: dict[str, str], data_fd: int) -> None:
	res = _run_process(program, "exit-queued-owner", str(data_fd), pass_fds=(data_fd,), env=hooks)
	assert (res.stdout, res.stderr) == ("queued\n", "closed by other\n")


def test_last_handle_closes_while_the_program_goes_on(program: Path) -> None:
	data_r, data_w = os.pipe()
	gate_r, gate_w = os.pipe()
	proc = subprocess.Popen([str(program), "drop-last", str(data_w), str(gate_r)], stdout=subprocess.PIPE, text=True, pass_fds=(data_w, gate_r))
	try:
		os.close(data_w)
		os.close(gate_r)
		got = b""
		while True:
			ready, _, _ = select.select([data_r], [], [], sanitizer_timeout(30))
			assert ready, f"the pipe was not closed by the last drop (got {got!r})"
			chunk = os.read(data_r, 64)
			if not chunk:
				break
			got += chunk
		# End of file came from the drop: the program is still waiting at the gate.
		assert proc.poll() is None
		assert len(got) == 8
		os.write(gate_w, b"x")
		out, _ = proc.communicate(timeout=sanitizer_timeout(60))
		assert (proc.returncode, out.splitlines()) == (0, ["write:ok:8", "dropped", "gate:ok:1"])
	finally:
		proc.kill()
		proc.wait()
		os.close(data_r)
		os.close(gate_w)
