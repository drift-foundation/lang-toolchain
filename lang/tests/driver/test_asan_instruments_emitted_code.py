# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`--sanitize=address` instruments the functions the compiler emits.

Clang instruments a function of an IR module only when the function carries
the `sanitize_address` attribute; `-fsanitize=address` on the clang command
line selects the pass and the runtime, not the functions.  Before 0.41.0 the
compiler emitted no such attribute, so an ASAN build checked the C runtime
and libc calls but not one load or store of compiled Drift code: a read past
the end of a heap buffer ran to completion and exited 0.

Pinned here:
- every function of an `--sanitize=address` build carries `sanitize_address`,
  and the object clang makes from that IR calls the ASAN load and store
  report routines;
- a read one element past a heap buffer, done by compiled Drift code through
  `mem.ptr_offset` / `mem.ptr_read` (the raw-pointer intrinsics, which have
  no bounds check of their own), is reported by ASAN at run time, while the
  same program reading the last element runs clean;
- a build without `--sanitize`, and one with `--sanitize=none`, carry no
  sanitizer attribute on any function;
- `undefined` adds no function attribute: UBSAN has none in LLVM IR;
- a VirtualThread program (spawn, yield, join, four carriers) built with
  ASAN runs clean with ASAN's default options, leak detection included.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.llvm_codegen import LlvmModuleBuilder
from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

_DEFINE_RE = re.compile(r"^define .*$", re.MULTILINE)
# A sanitizer function attribute as it appears on a `define` line.  The
# build-info constant's `no_sanitize_address` is a global attribute and is
# never on a `define` line.
_SANITIZE_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_])sanitize_[a-z_]+")

# Reads element `argv.len + 2` of a four-element heap buffer through a raw
# pointer.  Run with no argument it reads the last element (index 3); with one
# argument it reads one element past the end (index 4).  The index depends on
# argv so the optimizer cannot fold the read away.  The Array push/index loop
# is ordinary bounds-checked Drift code and must stay clean under ASAN.
_OOB_SOURCE = """\
module main;
import std.mem as mem;
import std.console as console;

fn read_at(i: Int) nothrow -> Int {
	unsafe {
		var buf = mem.alloc_uninit<type Int>(4);
		mem.write<type Int>(buf, 0, 7);
		mem.write<type Int>(buf, 1, 8);
		mem.write<type Int>(buf, 2, 9);
		mem.write<type Int>(buf, 3, 10);
		val base = cast<mem.Ptr<Int> >(mem.rawbuffer_ptr<type Int>(buf));
		val p = mem.ptr_offset<type Int>(base, i);
		val v = mem.ptr_read<type Int>(p);
		mem.dealloc<type Int>(move buf);
		return v;
	}
}

pub fn main(argv: Array<String>) nothrow -> Int {
	var xs: Array<Int> = [];
	var i: Int = 0;
	while i < 32 {
		xs.push(i);
		i = i + 1;
	}
	var sum: Int = 0;
	var k: Int = 0;
	while k < xs.len {
		sum = sum + xs[k];
		k = k + 1;
	}
	if sum != 496 { return 3; }
	val v = read_at(argv.len + 2);
	if v == 10 {
		console.println("last-element-ok");
	} else {
		console.println("read-past-end");
	}
	return 0;
}
"""

# Sixteen VirtualThreads on a four-carrier executor.  Each runs fifty rounds
# that keep an Array and a String alive across two yields, so every VT is
# suspended and resumed about a hundred times with live heap and stack state,
# on whichever carrier picks it up.  The joined results are checked against a
# sequential computation.
_VT_SOURCE = """\
module main;
import std.concurrent as conc;
import std.core as core;
import std.core.arc as arc;
import std.console as console;
import lang.atomic as atomic;

fn work(seed: Int, rounds: Int, total: &conc.AtomicInt) nothrow -> Int {
	var acc: Int = 0;
	var i: Int = 0;
	while i < rounds {
		var xs: Array<Int> = [];
		var j: Int = 0;
		while j < 16 {
			xs.push(seed + i + j);
			j = j + 1;
		}
		conc.yield_now();
		var k: Int = 0;
		while k < xs.len {
			acc = acc + xs[k];
			k = k + 1;
		}
		val s = "vt-" + "round";
		if s.len != 8 { return -1; }
		conc.yield_now();
		i = i + 1;
	}
	val _ = atomic.atomic_fetch_add_int(total, 1, 2);
	return acc;
}

fn expected(seed: Int, rounds: Int) nothrow -> Int {
	var acc: Int = 0;
	var i: Int = 0;
	while i < rounds {
		var j: Int = 0;
		while j < 16 {
			acc = acc + seed + i + j;
			j = j + 1;
		}
		i = i + 1;
	}
	return acc;
}

pub fn main() nothrow -> Int {
	var b = conc.executor_policy_builder();
	b.min_threads(4);
	b.max_threads(4);
	val exec = b.build_executor();
	conc.set_default_executor(exec);

	val total: arc.Arc<conc.AtomicInt> = arc.arc(conc.atomic_int(0));
	val rounds: Int = 50;
	var vts: Array<conc.VirtualThread<Int> > = [];
	var n: Int = 0;
	while n < 16 {
		val t = total.clone();
		val seed = n * 100;
		var vt = conc.spawn(| | captures(move t, copy seed, copy rounds) nothrow => {
			return work(seed, rounds, t.get());
		});
		vts.push(move vt);
		n = n + 1;
	}
	var bad: Int = 0;
	var idx: Int = 0;
	while idx < vts.len {
		match vts[idx].join() {
			core.Result::Ok(v) => { if v != expected(idx * 100, rounds) { bad = bad + 1; } },
			core.Result::Err(_) => { bad = bad + 100; }
		}
		idx = idx + 1;
	}
	if bad != 0 { return 1; }
	if atomic.atomic_load_int(total.get(), 2) != 16 { return 2; }
	console.println("vt-ok");
	return 0;
}
"""


def _clang() -> str:
	clang = shutil.which("clang")
	if clang is None:
		pytest.skip("clang not available")
	return clang


def _env(**overrides: str | None) -> dict[str, str]:
	"""The test environment with the sanitizer selection made explicit: the
	deprecated DRIFT_ASAN / DRIFT_UBSAN aliases and ASAN_OPTIONS are dropped
	unless a test sets them, so each case states its own selection and runs
	the binary with ASAN's default options."""
	env = dict(os.environ)
	for name in ("DRIFT_ASAN", "DRIFT_UBSAN", "ASAN_OPTIONS"):
		env.pop(name, None)
	for name, value in overrides.items():
		if value is not None:
			env[name] = value
	return env


def _driftc(source: Path, *args: str, env: dict[str, str]) -> None:
	stdlib = stdlib_root() or (ROOT / "stdlib")
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe",
		 "--target-word-bits", "64", "--stdlib-root", str(stdlib),
		 str(source), "--entry", "main::main", *args],
		cwd=ROOT, env=env, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert res.returncode == 0, f"compile failed:\n{res.stderr[-3000:]}"


def _write(tmp: Path, source: str) -> Path:
	src = tmp / "main.drift"
	src.write_text(source, encoding="utf-8")
	return src


def _defines(ir: str) -> list[str]:
	return _DEFINE_RE.findall(ir)


def _defines_without(ir: str, attr: str) -> list[str]:
	return [d for d in _defines(ir) if attr not in _SANITIZE_ATTR_RE.findall(d)]


def _defines_with_any_sanitize_attr(ir: str) -> list[str]:
	return [d for d in _defines(ir) if _SANITIZE_ATTR_RE.search(d)]


@pytest.fixture(scope="module")
def asan_oob_build(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
	"""The out-of-bounds program built once with `--sanitize=address`: the
	linked binary and the IR the driver handed to clang."""
	_clang()
	tmp = tmp_path_factory.mktemp("asan_oob")
	out_bin = tmp / "oob"
	_driftc(_write(tmp, _OOB_SOURCE), "--sanitize=address", "-o", str(out_bin), env=_env())
	ir_path = Path(str(out_bin) + ".ll")
	assert ir_path.is_file(), "driftc did not leave the IR next to the binary"
	return out_bin, ir_path.read_text(encoding="utf-8")


def test_asan_build_marks_every_emitted_function(asan_oob_build: tuple[Path, str]) -> None:
	_, ir = asan_oob_build
	defines = _defines(ir)
	assert len(defines) > 100, f"expected a whole program's functions, got {len(defines)}"
	missing = _defines_without(ir, "sanitize_address")
	assert not missing, (
		f"{len(missing)} of {len(defines)} emitted functions lack sanitize_address, e.g.\n"
		+ "\n".join(d[:200] for d in missing[:5])
	)
	# The user function and the OS entry wrapper are among them.
	assert any(d.startswith("define i64 @read_at(") for d in defines), "read_at not found"
	assert any(re.match(r"define i32 @main\(", d) for d in defines), "entry wrapper not found"


def test_asan_object_references_load_and_store_checks(asan_oob_build: tuple[Path, str], tmp_path: Path) -> None:
	"""The object clang makes from the emitted IR calls ASAN's load and store
	report routines: the instrumentation pass really ran over Drift code."""
	out_bin, _ = asan_oob_build
	asm = subprocess.run(
		[_clang(), "-fsanitize=address", "-O2", "-S", "-x", "ir", str(out_bin) + ".ll", "-o", str(tmp_path / "oob.s")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert asm.returncode == 0, asm.stderr[-2000:]
	text = (tmp_path / "oob.s").read_text(encoding="utf-8", errors="replace")
	loads = set(re.findall(r"__asan_(?:report_)?load\d+", text))
	stores = set(re.findall(r"__asan_(?:report_)?store\d+", text))
	assert loads, "no __asan_ load check referenced by the object"
	assert stores, "no __asan_ store check referenced by the object"
	assert any("report" in s for s in loads | stores), "no __asan_report_* routine referenced by the object"


def test_asan_reports_out_of_bounds_read_in_compiled_code(asan_oob_build: tuple[Path, str]) -> None:
	out_bin, _ = asan_oob_build
	# Control: the same binary reading the last element is clean.
	ok = subprocess.run([str(out_bin)], env=_env(), capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert ok.returncode == 0, f"in-bounds run failed: rc={ok.returncode}\n{ok.stderr[-2000:]}"
	assert "last-element-ok" in ok.stdout, ok.stdout
	assert "AddressSanitizer" not in ok.stderr, ok.stderr[-2000:]
	# One element past the end of the heap buffer.
	bad = subprocess.run([str(out_bin), "x"], env=_env(), capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert bad.returncode != 0, (
		"a read past the end of a heap buffer in compiled Drift code ran to completion under ASAN:\n"
		f"stdout={bad.stdout!r}\nstderr={bad.stderr[-500:]!r}"
	)
	assert "AddressSanitizer: heap-buffer-overflow" in bad.stderr, bad.stderr[-2000:]
	assert "READ of size 8" in bad.stderr, bad.stderr[-2000:]
	assert "0 bytes after 32-byte region" in bad.stderr, bad.stderr[-2000:]
	assert "read-past-end" not in bad.stdout and "last-element-ok" not in bad.stdout, bad.stdout


def test_unsanitized_build_has_no_sanitizer_function_attribute(tmp_path: Path) -> None:
	"""No `--sanitize` and no env alias: no function carries a sanitizer
	attribute.  (`no_sanitize_address` on the build-info constant is a global
	attribute and stays in every build.)"""
	ir_path = tmp_path / "plain.ll"
	_driftc(_write(tmp_path, _OOB_SOURCE), "--emit-ir", str(ir_path), env=_env())
	ir = ir_path.read_text(encoding="utf-8")
	assert len(_defines(ir)) > 100
	marked = _defines_with_any_sanitize_attr(ir)
	assert not marked, f"{len(marked)} functions carry a sanitizer attribute, e.g.\n" + "\n".join(d[:200] for d in marked[:5])


def test_sanitize_none_overrides_env_alias(tmp_path: Path) -> None:
	"""`--sanitize=none` is authoritative over DRIFT_ASAN=1: nothing is
	instrumented."""
	ir_path = tmp_path / "none.ll"
	_driftc(_write(tmp_path, _OOB_SOURCE), "--sanitize=none", "--emit-ir", str(ir_path), env=_env(DRIFT_ASAN="1"))
	assert not _defines_with_any_sanitize_attr(ir_path.read_text(encoding="utf-8"))


def test_env_alias_instruments_like_the_flag(tmp_path: Path) -> None:
	"""DRIFT_ASAN=1 without `--sanitize` (the alias the test lanes use)
	instruments every function, like the flag."""
	ir_path = tmp_path / "alias.ll"
	_driftc(_write(tmp_path, _OOB_SOURCE), "--emit-ir", str(ir_path), env=_env(DRIFT_ASAN="1"))
	ir = ir_path.read_text(encoding="utf-8")
	assert len(_defines(ir)) > 100
	assert not _defines_without(ir, "sanitize_address")


def _render_module(sanitizers: frozenset[str]) -> str:
	"""A module holding one function of each define-line shape the emitters
	produce: quoted symbol with punctuation, `inlinehint`, `comdat`, `!dbg`,
	linkage keywords, a `byval(...)` parameter, existing attributes."""
	mod = LlvmModuleBuilder(word_bits=64, sanitizers=sanitizers)
	for header in (
		'define i64 @plain(i64 %a) {',
		'define internal void @"m::f(x) -> {y}"(ptr %"p)q", i64 %n) inlinehint comdat !dbg !7 {',
		'define weak ptr @"a@b"(ptr byval(%"T(1)") align 8 %p) {',
		'define internal void @fail(i64 %code) noinline cold {',
		'define private { i64, ptr } @"x \\22q\\22"() {',
	):
		mod.emit_func(header + "\n__bb_entry:\n  unreachable\n}")
	return mod.render()


def test_attribute_is_placed_after_the_parameter_list() -> None:
	"""Function attributes go right after the parameter list, before
	`comdat` and `!dbg`, whatever characters the quoted names contain."""
	ir = _render_module(frozenset({"address"}))
	assert _defines(ir) == [
		'define i64 @plain(i64 %a) sanitize_address {',
		'define internal void @"m::f(x) -> {y}"(ptr %"p)q", i64 %n) sanitize_address inlinehint comdat !dbg !7 {',
		'define weak ptr @"a@b"(ptr byval(%"T(1)") align 8 %p) sanitize_address {',
		'define internal void @fail(i64 %code) sanitize_address noinline cold {',
		'define private { i64, ptr } @"x \\22q\\22"() sanitize_address {',
	]


def test_no_selection_and_undefined_add_no_function_attribute() -> None:
	"""Without a selection the define lines are untouched.  `undefined` alone
	adds nothing: UBSAN checks come from clang's C front end and LLVM IR has
	no function attribute for them.  `address,undefined` adds only
	`sanitize_address`."""
	plain = _defines(_render_module(frozenset()))
	assert not any(_SANITIZE_ATTR_RE.search(d) for d in plain)
	assert _defines(_render_module(frozenset({"undefined"}))) == plain
	both = _defines(_render_module(frozenset({"address", "undefined"})))
	assert both == _defines(_render_module(frozenset({"address"})))
	assert all(_SANITIZE_ATTR_RE.findall(d) == ["sanitize_address"] for d in both)


def test_asan_virtual_threads_spawn_yield_join_run_clean(tmp_path: Path) -> None:
	"""Sixteen VirtualThreads on four carriers, each suspended and resumed
	about a hundred times, built with ASAN: every run exits 0 with no ASAN
	report.  Runs with ASAN's default options (no suppressions, leak
	detection on).  Repeated because carrier assignment varies per run."""
	_clang()
	out_bin = tmp_path / "vt"
	_driftc(_write(tmp_path, _VT_SOURCE), "--sanitize=address", "-o", str(out_bin), env=_env())
	ir = Path(str(out_bin) + ".ll").read_text(encoding="utf-8")
	assert not _defines_without(ir, "sanitize_address")
	for attempt in range(10):
		run = subprocess.run([str(out_bin)], env=_env(), capture_output=True, text=True, timeout=sanitizer_timeout(60))
		assert run.returncode == 0, f"run {attempt}: rc={run.returncode}\n{run.stderr[-3000:]}"
		assert run.stdout == "vt-ok\n", f"run {attempt}: {run.stdout!r}"
		assert "AddressSanitizer" not in run.stderr and "LeakSanitizer" not in run.stderr, f"run {attempt}:\n{run.stderr[-3000:]}"
