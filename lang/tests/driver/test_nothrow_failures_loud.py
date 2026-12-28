# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A failure that ends the process because it cannot propagate prints a
diagnostic first.

An error raised where nothing can catch it reaches `drift_error_raise`, and
the runtime has its own fatal paths (allocation failure, a failed write to
stdout).  All of them used to end the process with an empty stderr.  The size
arithmetic in `std.text.repeat` and in the `HashMap` capacity computation used
to wrap; an overflow now aborts with a message naming the function.

One program holds every case and picks it from argv, so the file needs one
build in the active lane (plus one debug build for the symbolized stack trace
when the lane is the normal one).  Allocation failures are produced by a
preloaded `malloc` that refuses chosen sizes.
"""
from __future__ import annotations

import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

_ROOT = Path(__file__).resolve().parents[3]

_INT_MAX = 2**63 - 1

_SOURCE = """
module main;

import std.codec as codec;
import std.concurrent as conc;
import std.containers as containers;
import std.core as core;
import std.env as env;
import std.ffi as ffi;
import std.io as io;
import std.text as text;
import lang.thread as thread;

fn pick(xs: &Array<Int>, i: Int) nothrow -> Int {
	return xs[i]; // PICK
}

fn pick_captured(xs: &Array<Int>, i: Int) nothrow -> Int {
	val ^wanted: Int = i;
	return xs[i]; // CAPTURED
}

fn borrow(xs: &Array<Int>, i: Int) nothrow -> Int {
	val p = &xs[i];
	return *p;
}

fn store(i: Int) nothrow -> Int {
	var xs = [10, 20, 30];
	xs[i] = 5;
	return xs[0];
}

fn index_error(i: Int) nothrow -> Int {
	val xs = [10, 20, 30];
	return pick(xs, i);
}

fn may_throw(i: Int) -> Int {
	val xs = [10, 20, 30];
	return xs[i];
}

fn raw_buffer() nothrow -> Int {
	var b = io.buffer(2);
	io.buffer_write(b, 5, cast<Byte>(65));
	return io.buffer_len(b);
}

fn repeat_len(s: String, n: Int) nothrow -> Int {
	return text.repeat(s, n).byte_length();
}

fn repeat_ok() nothrow -> Int {
	if text.repeat("ab", 3) != "ababab" { return 1; }
	if text.repeat("ab", 1) != "ab" { return 2; }
	if text.repeat("ab", 0) != "" { return 3; }
	if text.repeat("ab", -5) != "" { return 4; }
	if text.repeat("", 9223372036854775807) != "" { return 5; }
	if repeat_len("abc", 5000) != 15000 { return 6; }
	return 0;
}

fn map_capacity(cap: Int) nothrow -> Int {
	var m = containers.hash_map_with_capacity<type Int, Int>(cap);
	return m.len();
}

fn map_ok() nothrow -> Int {
	var m = containers.hash_map_with_capacity<type Int, Int>(1000);
	var i = 0;
	while i < 2000 {
		val _ = m.insert(i, i);
		i = i + 1;
	}
	if m.len() != 2000 { return 1; }
	var small = containers.hash_map_with_capacity<type Int, Int>(-1);
	val _ = small.insert(1, 1);
	if small.len() != 1 { return 2; }
	return 0;
}

fn fiber_stack() nothrow -> Int {
	var b = conc.executor_policy_builder();
	b.stack_bytes(1125899906842624);
	val ex = b.build_executor();
	match conc.spawn_on(move ex, | | => { return 3; }) {
		core.Result::Ok(t) => {
			var th = move t;
			match th.join() {
				core.Result::Ok(v) => { return v; },
				default => { return 9; }
			}
		},
		default => { return 8; }
	}
}

fn double(times: Int) nothrow -> String {
	var s = "0123456789abcdef";
	var i = 0;
	while i < times {
		s = s + s;
		i = i + 1;
	}
	return s;
}

// 1 MiB: its own block asks malloc for 17 bytes more, a C copy for 1 more.
fn mib() nothrow -> String {
	return double(16);
}

fn cstr_copy() nothrow -> Int {
	match ffi.to_owned_cstr(mib()) {
		core.Result::Ok(o) => { var owned = move o; return 0; },
		core.Result::Err(e) => { return 1; }
	}
}

fn cstr_unsafe_copy() nothrow -> Int {
	val cb: core.Callback1<&mut ffi.CStringScope, Int> =
		core.callback1(|sc: &mut ffi.CStringScope| => {
			val p = sc.cstr_unsafe(mib());
			0
		});
	return ffi.with_cstring_scope<type Int, core.Callback1<&mut ffi.CStringScope, Int> >(cb);
}

fn gzip_round_trip() nothrow -> Int {
	var raw = Array<type Byte>::with_capacity(1048576);
	var i = 0;
	while i < 1048576 {
		raw.push(cast<Byte>(0));
		i = i + 1;
	}
	val packed = codec.gzip_encode(raw);
	match codec.gzip_decode(packed) {
		core.Result::Ok(bytes) => { return (bytes.len == 1048576) ? 0 : 1; },
		core.Result::Err(e) => { return 2; }
	}
}

pub fn main(argv: Array<String>) nothrow -> Int {
	val which = argv[1];
	if which == "index" { return index_error(7); }
	if which == "index-negative" { return index_error(-1); }
	if which == "index-captured" { val xs = [10, 20, 30]; return pick_captured(xs, 7); }
	if which == "borrow" { val xs = [10, 20, 30]; return borrow(xs, 7); }
	if which == "store" { return store(7); }
	if which == "index-ok" { return index_error(1); }
	if which == "index-caught" { return try may_throw(7) catch { 42 }; }
	if which == "raw-buffer" { return raw_buffer(); }
	if which == "repeat-wrap-small" { return repeat_len("abcd", 4611686018427387905); }
	if which == "repeat-wrap-negative" { return repeat_len("ab", 9223372036854775807); }
	if which == "repeat-just-over" { return repeat_len("abcd", 2305843009213693952); }
	if which == "repeat-largest" { return repeat_len("abcd", 2305843009213693951); }
	if which == "repeat-ok" { return repeat_ok(); }
	if which == "map-wrap" { return map_capacity(9223372036854775807); }
	if which == "map-loop" { return map_capacity(922337203685477580); }
	if which == "map-ok" { return map_ok(); }
	if which == "fiber-stack" { return fiber_stack(); }
	if which == "string" { return mib().byte_length() - 1048576; }
	if which == "env-name" { return env.has(mib()) ? 1 : 0; }
	if which == "cstr" { return cstr_copy(); }
	if which == "cstr-unsafe" { return cstr_unsafe_copy(); }
	if which == "cbytes" { var b = ffi.to_owned_cbytes(mib()); return b.get().size() - 1048576; }
	if which == "gzip" { return gzip_round_trip(); }
	if which == "index-large" { return index_error(123456789); }
	if which == "console" { thread.console_writeln(double(12)); return 0; }
	return 99;
}
"""



def _line_of(marker: str) -> int:
	return next(i for i, line in enumerate(_SOURCE.splitlines(), 1) if f"// {marker}" in line)


def _env_true(name: str) -> bool:
	return os.environ.get(name, "") in ("1", "true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON")


# The sanitizer runtime archives win over the debug one and print the normal
# hint instead of a symbolized trace.
_SANITIZED = _env_true("DRIFT_ASAN") or _env_true("DRIFT_UBSAN")
_DEBUG_LANE = _env_true("DRIFT_DEBUG")
_SYMBOLIZED = _DEBUG_LANE and not _SANITIZED

# A sanitizer's allocator reports an impossible request itself, and a
# preloaded malloc would bypass it.
_runtime_allocator_only = pytest.mark.skipif(_SANITIZED, reason="sanitizer allocator is in the way")

# malloc / realloc that refuse sizes in FAIL_LO..FAIL_HI, starting right away
# or once a block of FAIL_ARM bytes has been requested.
_FAIL_MALLOC_C = r"""
#include <stddef.h>
#include <stdlib.h>
extern void *__libc_malloc(size_t);
extern void *__libc_realloc(void *, size_t);
static size_t lo = 1, hi = 0, arm = 0;
static size_t number(const char *name) {
	const char *v = getenv(name);
	return v ? strtoull(v, NULL, 10) : 0;
}
__attribute__((constructor)) static void setup(void) {
	lo = number("FAIL_LO");
	hi = number("FAIL_HI");
	arm = number("FAIL_ARM");
}
static int refuse(size_t n) {
	if (arm) {
		if (n == arm) arm = 0;
		return 0;
	}
	return n >= lo && n <= hi;
}
void *malloc(size_t n) { return refuse(n) ? NULL : __libc_malloc(n); }
void *realloc(void *p, size_t n) { return refuse(n) ? NULL : __libc_realloc(p, n); }
"""


def _build(work: Path, *, debug: bool) -> Path:
	src = work / "main.drift"
	src.write_text(_SOURCE, encoding="utf-8")
	out_bin = work / "bin"
	env = os.environ.copy()
	if debug:
		env["DRIFT_DEBUG"] = "1"
		# conftest.py's sentinel audit must skip a build that is in the debug
		# lane on purpose.
		(work / ".drift-lane-audit-skip").write_text("", encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe",
		 "--stdlib-root", str(_ROOT / "stdlib"),
		 str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(_ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[:2000]}\n{cp.stderr[:2000]}"
	return out_bin


@pytest.fixture(scope="module")
def program(tmp_path_factory: pytest.TempPathFactory) -> Path:
	return _build(tmp_path_factory.mktemp("nothrow_loud"), debug=False)


@pytest.fixture(scope="module")
def fail_malloc(tmp_path_factory: pytest.TempPathFactory) -> Path:
	work = tmp_path_factory.mktemp("fail_malloc")
	(work / "fail_malloc.c").write_text(_FAIL_MALLOC_C, encoding="utf-8")
	clang = shutil.which("clang")
	assert clang is not None, "clang required"
	lib = work / "fail_malloc.so"
	subprocess.run([clang, "-O1", "-fno-builtin", "-fPIC", "-shared", str(work / "fail_malloc.c"), "-o", str(lib)], check=True)
	return lib


def _run(program: Path, which: str, *, env: dict[str, str] | None = None, stdout: str | None = None) -> tuple[int, str]:
	# subprocess kills with SIGKILL on timeout: a Drift program blocks SIGTERM.
	with open(stdout or os.devnull, "wb") as out:
		cp = subprocess.run(
			[str(program), which], stdout=out, stderr=subprocess.PIPE, env={**os.environ, **(env or {})},
			timeout=sanitizer_timeout(30), preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)),
		)
	return cp.returncode, cp.stderr.decode("utf-8")


def _assert_dies(program: Path, which: str, *fragments: str, by: signal.Signals = signal.SIGABRT, **kw: object) -> str:
	rc, err = _run(program, which, **kw)
	assert rc == -by, f"{which}: rc={rc}, stderr={err!r}"
	for fragment in fragments:
		assert fragment in err, f"{which}: {fragment!r} not in stderr {err!r}"
	return err


def _index_error(index: int, container: str = "std.containers:Array") -> str:
	return f'fatal error: std.err:IndexError {{"container_id":"{container}","index":{index}}}\n'


@pytest.mark.parametrize("which,index", [("index", 7), ("index-negative", -1)])
def test_index_error_in_nothrow_code_names_event_params_and_location(program: Path, which: str, index: int) -> None:
	err = _assert_dies(
		program, which,
		f"nothrow function pick failed at main@main.drift:{_line_of('PICK')}\n",
		_index_error(index),
		"#0 drift_error_raise" if _SYMBOLIZED else "stacktrace unavailable in normal build",
	)
	# Only `^`-captured frames are context, and `pick` captures nothing.
	assert "context:" not in err


def test_captured_locals_are_the_only_context_frames(program: Path) -> None:
	err = _assert_dies(
		program, "index-captured",
		f"nothrow function pick_captured failed at main@main.drift:{_line_of('CAPTURED')}\n",
		_index_error(7),
	)
	found = re.search(r"^  context: (.*)$", err, re.M)
	assert found, err
	frames = json.loads(found.group(1))
	assert [frame["locals"] for frame in frames] == [{"wanted": 7}]


def test_index_in_range_and_caught_index_error_print_nothing(program: Path) -> None:
	assert _run(program, "index-ok") == (20, "")
	assert _run(program, "index-caught") == (42, "")


@pytest.mark.parametrize("which,index,container", [
	("borrow", 7, "std.containers:Array"),
	("store", 7, "std.containers:Array"),
	# Capacity 2, write at 5: the zero fill up to 5 fails first, at 2.
	("raw-buffer", 2, "std.mem:RawBuffer"),
])
def test_bounds_failure_found_by_the_runtime_is_printed(program: Path, which: str, index: int, container: str) -> None:
	"""`&xs[i]`, `xs[i] = v` and raw buffers go straight to `drift_bounds_check`,
	which is given no source location."""
	err = _assert_dies(program, which, _index_error(index, container))
	assert "failed at" not in err


@pytest.mark.skipif(_SANITIZED, reason="sanitizer runtime archives do not symbolize")
def test_debug_build_prints_a_symbolized_stack_trace(request: pytest.FixtureRequest, tmp_path: Path) -> None:
	program = request.getfixturevalue("program") if _DEBUG_LANE else _build(tmp_path, debug=True)
	err = _assert_dies(program, "index", _index_error(7), "#0 drift_error_raise")
	assert "pick" in err.split("#0 drift_error_raise", 1)[1], err


@pytest.mark.parametrize("which", ["repeat-wrap-small", "repeat-wrap-negative", "repeat-just-over"])
def test_text_repeat_size_overflow_names_the_function(program: Path, which: str) -> None:
	_assert_dies(program, which, "text.repeat: result size overflows Int", "std.text@text.drift:")


@_runtime_allocator_only
def test_text_repeat_largest_size_is_an_allocation_failure(program: Path) -> None:
	"""`4 * (INT_MAX // 4)` fits `Int`: the guard lets it through and the allocator refuses it."""
	assert 4 * 2305843009213693951 <= _INT_MAX < 4 * 2305843009213693952
	err = _assert_dies(program, "repeat-largest", "drift_alloc_array: out of memory")
	assert "text.repeat" not in err


def test_text_repeat_ordinary_sizes_unchanged(program: Path) -> None:
	assert _run(program, "repeat-ok") == (0, "")


@pytest.mark.parametrize("which", ["map-wrap", "map-loop"])
def test_hash_map_capacity_overflow_is_reported(program: Path, which: str) -> None:
	"""`map-wrap` used to return an 8-slot table; `map-loop` never returned."""
	_assert_dies(program, which, "HashMap: requested capacity overflows Int")


def test_hash_map_ordinary_capacities_unchanged(program: Path) -> None:
	assert _run(program, "map-ok") == (0, "")


@pytest.mark.parametrize("source", ["std/text.drift", "std/containers/array.drift"])
@pytest.mark.parametrize("word_bits", [32, 64])
def test_size_guards_use_the_target_word_size(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str, word_bits: int) -> None:
	"""The guards' `_int_max` is the largest `Int` in 32-bit IR too.  The whole
	stdlib does not lower for 32 bits, so the function is compiled alone."""
	import lang.driftc.driftc as driftc
	from lang.driftc.module_lowered import flatten_modules
	from lang.driftc.parser import parse_drift_workspace_to_hir

	text = (_ROOT / "stdlib" / source).read_text(encoding="utf-8")
	found = re.search(r"^fn _int_max\(\) nothrow -> Int \{\n.*?^\}\n", text, re.M | re.S)
	assert found, f"no _int_max in {source}"
	assert "9223372036854775807" not in re.sub(r"//.*", "", text)
	src = tmp_path / "main.drift"
	src.write_text("module main;\n" + found.group(0) + "pub fn main() nothrow -> Int { return _int_max(); }\n", encoding="utf-8")
	modules, type_table, exc_catalog, module_exports, module_deps, diagnostics = parse_drift_workspace_to_hir([src], module_paths=[tmp_path])
	assert diagnostics == []
	func_hirs, signatures, _ = flatten_modules(modules)
	monkeypatch.setattr(driftc, "host_word_bits", lambda: word_bits)
	ir, _ = driftc.compile_to_llvm_ir_for_tests(
		func_hirs, signatures, exc_env=exc_catalog, type_table=type_table, module_exports=module_exports,
		module_deps=module_deps, entry="main", prelude_enabled=False, debug_enabled=False, root_vt=False,
	)
	(tmp_path / "in.ll").write_text(ir, encoding="utf-8")
	subprocess.run([shutil.which("clang") or "clang", "-O2", "-S", "-emit-llvm", "-x", "ir", str(tmp_path / "in.ll"), "-o", str(tmp_path / "out.ll")], check=True)
	assert f"ret i{word_bits} {2 ** (word_bits - 1) - 1}\n" in (tmp_path / "out.ll").read_text(encoding="utf-8")


@_runtime_allocator_only
def test_virtual_thread_stack_allocation_failure_is_reported(program: Path) -> None:
	"""The signal is the one the write through the missing stack used to give."""
	_assert_dies(program, "fiber-stack", "cannot allocate a virtual thread stack (bytes=1125899906842624)", by=signal.SIGSEGV)


@_runtime_allocator_only
def test_main_virtual_thread_allocation_failure_is_reported(program: Path, fail_malloc: Path) -> None:
	env = {"LD_PRELOAD": str(fail_malloc), "FAIL_LO": "900", "FAIL_HI": "3000"}
	_assert_dies(program, "index-ok", "drift_run_main_on_vt: out of memory creating the main virtual thread", by=signal.SIGSEGV, env=env)


@_runtime_allocator_only
@pytest.mark.parametrize("which,lo,hi,arm,message", [
	("string", 1048593, 1048593, 0, "drift_string_alloc: out of memory (bytes=1048593)"),
	("env-name", 1048577, 1048577, 0, "drift_string_to_cstr: out of memory (bytes=1048577)"),
	("cstr", 1048577, 1048577, 0, "drift_string_to_owned_cstr: out of memory (bytes=1048577)"),
	("cstr-unsafe", 1048577, 1048577, 0, "drift_string_to_owned_cstr_unchecked: out of memory (bytes=1048577)"),
	("cbytes", 1048577, 1048577, 0, "drift_string_to_owned_cbytes: out of memory (bytes=1048577)"),
	("gzip", 1048577, 2097151, 0, "drift_codec_gzip: internal failure in malloc (zlib code 0)"),
	("gzip", 524288, 524288, 0, "drift_codec_gzip: internal failure in realloc (zlib code 0)"),
	# Armed by the params JSON, the last block requested before the error object.
	("index-large", 1, 128, len('{"container_id":"std.containers:Array","index":123456789}') + 17, "drift_error_new: out of memory (bytes="),
])
def test_allocation_failure_is_reported(program: Path, fail_malloc: Path, which: str, lo: int, hi: int, arm: int, message: str) -> None:
	env = {"LD_PRELOAD": str(fail_malloc), "FAIL_LO": str(lo), "FAIL_HI": str(hi), "FAIL_ARM": str(arm)}
	_assert_dies(program, which, message, env=env)


@pytest.mark.parametrize("which", ["string", "env-name", "cstr", "cstr-unsafe", "cbytes", "gzip"])
def test_the_same_calls_succeed_when_memory_is_available(program: Path, which: str) -> None:
	assert _run(program, which) == (0, "")


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_failed_console_write_is_reported(program: Path) -> None:
	_assert_dies(program, "console", "drift_console_write: write to stdout failed: No space left on device", stdout="/dev/full")
