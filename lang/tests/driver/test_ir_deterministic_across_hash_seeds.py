# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Compiling the same source twice emits the same LLVM IR (2026-12-26).

Python randomizes string hashes per process, so any compiler pass that iterates
a set of strings (or of objects hashed through strings) follows a different
order in every build.  SSA construction did that for predecessors, definition
sites and dominator-tree children: phi incoming order and SSA name suffixes
changed from build to build, and with them the binary.

Each program is compiled under two different `PYTHONHASHSEED` values and the IR
must be byte-identical, line terminators included.  The seeds only make the
difference reproducible here; the compiler itself must not depend on them.  The
build-info document carries a time stamp and is the one intended per-build value,
so its two definitions are left out.
"""
from __future__ import annotations

import difflib
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

# Nested loops with early exits, array growth and a match that assigns
# locals: several locals need a phi in the same block.
SRC_LOOPS_ARRAY_MATCH = r"""
module main;

variant Step {
	Add(n: Int),
	Skip,
	Stop
}

fn classify(i: Int) nothrow -> Step {
	if i == 17 { return Step::Stop(); }
	if i % 3 == 0 { return Step::Skip(); }
	return Step::Add(i);
}

fn run(limit: Int) nothrow -> Int {
	var xs: Array<Int> = [];
	var names: Array<String> = [];
	var total = 0;
	var skipped = 0;
	var last = -1;
	var i = 0;
	while i < limit {
		var stop = false;
		match classify(i) {
			Step::Add(n) => {
				xs.push(n);
				total = total + n;
				last = n;
			},
			Step::Skip => {
				skipped = skipped + 1;
				names.push("skip");
			},
			Step::Stop => { stop = true; }
		}
		if stop { break; }
		var j = 0;
		while j < xs.len {
			if xs[j] > last { last = xs[j]; j = j + 2; continue; }
			if total > 1000 { total = total - 1; }
			j = j + 1;
		}
		i = i + 1;
	}
	return total + skipped + last + names.len;
}

pub fn main() nothrow -> Int {
	return run(100) % 100;
}
"""

# Closures, an interface value, error handling and cleanup of conditionally
# moved values: synthesized functions, drop flags and catch-dispatch blocks.
SRC_CLOSURES_IFACE_ERRORS = r"""
module main;

import std.core as core;

error Bad { code: Int }

interface Adder {
	fn add(self: &Self, x: Int) nothrow -> Int;
}

struct Box { base: Int }
struct Twice { base: Int }

implement Adder for Box {
	fn add(self: &Box, x: Int) nothrow -> Int { return self.base + x; }
}

implement Adder for Twice {
	fn add(self: &Twice, x: Int) nothrow -> Int { return self.base + x * 2; }
}

fn use_adder(a: &Adder, x: Int) nothrow -> Int { return a.add(x); }

fn double(x: Int) nothrow -> Int { return x * 2; }

fn check(x: Int) -> Int {
	if x > 3 { throw Bad(code = x); }
	return x;
}

fn sink(s: String) nothrow -> Int { return s.byte_length(); }

pub fn main() nothrow -> Int {
	val b = Box(base = 1);
	val t = Twice(base = 2);
	val cb = core.callback1(double);
	var composed: core.Callback1<Int, Int> = core.callback1(|x: Int| captures(move cb) nothrow => { return cb.call(x) + 1; });
	var sum = 0;
	var errors = 0;
	var i = 0;
	while i < 6 {
		val label = "n" + "x";
		if i % 2 == 0 { sum = sum + sink(move label); }
		try {
			sum = sum + check(i);
		} catch {
			errors = errors + 1;
		}
		sum = sum + use_adder(&b, i) + use_adder(&t, i) + composed.call(i);
		i = i + 1;
	}
	return (sum + errors) % 100;
}
"""


# The build-info section constant, and the string constant holding the same JSON
# for `std.meta.build_info()`.  Anchored on the definition, so that the marker
# text anywhere else stays part of the comparison.
_BUILD_INFO_DEFINITION = re.compile(rb'(@__drift_build_info|@\.str\d*) = (?:internal constant \[|private unnamed_addr constant \{[^"]*c"\{[^\n]*drift-build-info/v1)')


def _split_build_info(ir: bytes) -> tuple[list[bytes], list[bytes]]:
	"""Split IR into (every line except the build-info definitions, the defined build-info symbols).

	Lines keep their terminators: joined, they are the file's exact bytes minus
	those definitions.
	"""
	kept: list[bytes] = []
	symbols: list[bytes] = []
	for line in ir.splitlines(keepends=True):
		m = _BUILD_INFO_DEFINITION.match(line)
		if m is None:
			kept.append(line)
		else:
			symbols.append(m.group(1))
	return kept, symbols


@pytest.fixture
def scratch() -> Iterator[Path]:
	"""A private directory under the caller's `$TMPDIR`.

	Not `tmp_path`: without `DRIFT_TMP_ROOT`, the root conftest puts pytest's
	temporary directories under `build/tmp` in the checkout even when `TMPDIR`
	names an external directory.  It only fills in `TMPDIR` when that is unset.
	"""
	with tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"], prefix="drift-ir-seeds-") as d:
		yield Path(d)


def _emit_ir(src: Path, out: Path, hash_seed: str) -> tuple[list[bytes], list[bytes]]:
	env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": hash_seed}
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc", "--stdlib-root", str(stdlib_root()), str(src), "--emit-ir", str(out)],
		cwd=ROOT, env=env, capture_output=True, text=True, timeout=sanitizer_timeout(180),
	)
	assert res.returncode == 0, f"compile failed (PYTHONHASHSEED={hash_seed}):\n{res.stdout}\n{res.stderr}"
	kept, symbols = _split_build_info(out.read_bytes())
	# The section constant and at most one string constant; a filter that
	# dropped more would hide real differences.
	assert symbols.count(b"@__drift_build_info") == 1 and len(symbols) <= 2, symbols
	return kept, symbols


@pytest.mark.parametrize("source", [SRC_LOOPS_ARRAY_MATCH, SRC_CLOSURES_IFACE_ERRORS], ids=["loops_array_match", "closures_iface_errors"])
def test_ir_is_identical_under_different_hash_seeds(source: str, scratch: Path) -> None:
	src = scratch / "main.drift"
	src.write_text(source)
	first, first_symbols = _emit_ir(src, scratch / "seed1.ll", "1")
	second, second_symbols = _emit_ir(src, scratch / "seed2.ll", "2")
	assert any(b" = phi " in line for line in first), "the program must exercise phi placement"
	assert first_symbols == second_symbols
	if first != second:
		# `ascii` keeps a difference in line terminators visible.
		diff = list(difflib.unified_diff([ascii(line)[2:-1] for line in first], [ascii(line)[2:-1] for line in second], "PYTHONHASHSEED=1", "PYTHONHASHSEED=2", lineterm="", n=0))
		pytest.fail(f"IR depends on the string-hash seed ({len(diff)} diff lines):\n" + "\n".join(line[:300] for line in diff[:40]))


def test_only_build_info_definitions_are_left_out_of_the_comparison() -> None:
	section = b"@__drift_build_info = internal constant [2 x i8] [i8 123, i8 125], section \".drift_build_info\"\n"
	string = b"@.str7 = private unnamed_addr constant { i64, i64, [9 x i8] } { i64 1, i64 5, [9 x i8] c\"{\\22format\\22:\\22drift-build-info/v1\\22}\\00\" }\n"
	rest = [
		b"@llvm.used = appending global [1 x ptr] [ptr @__drift_build_info]\n",
		b"@.str8 = private unnamed_addr constant { i64, i64, [20 x i8] } { i64 1, i64 5, [20 x i8] c\"drift-build-info/v1\\00\" }\n",
		b"; drift-build-info/v1\n",
		b"}\n",
	]
	assert _split_build_info(b"".join([section, string, *rest])) == (rest, [b"@__drift_build_info", b"@.str7"])
	# A missing final newline and CRLF are differences.
	text = b"".join(rest)
	assert _split_build_info(text)[0] != _split_build_info(text[:-1])[0]
	assert _split_build_info(text)[0] != _split_build_info(text.replace(b"\n", b"\r\n"))[0]
