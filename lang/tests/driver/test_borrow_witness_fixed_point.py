# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The borrow checker finishes on a loop with several early exits that use a reference (LANGUAGE_BUG regression).

For the note "borrow considered live here because of use at ..." the borrow checker finds a later use of the
reference.  It used to keep one for each block and each live reference.  A block took the use its first successor had found, and took it again whenever that changed.
Around a loop the first successors form a cycle.  When two of its blocks had taken different uses, for example one in an
`else` branch and one after the loop, these went round in it forever: the compiler never finished.

Every compilation here has a hard timeout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

# Each of the functions below `small` alone made the compiler loop forever.
SRC = """
module main;

import std.console as console;

error Stop { at: Int }

struct Table { first: Array<Int>, parts: Array<Int> }

fn work(n: Int) -> Int {
	if n >= 6 { throw Stop(at = n); }
	return n + 1;
}

fn small(n: Int) nothrow -> Optional<Int> {
	if n < 4 { return Optional::Some(n); }
	return Optional::None();
}

fn branch(parts: &Array<Int>, limit: Int) nothrow -> Int {
	var sum = 0;
	var i = 0;
	while i < limit {
		if i == 1 { sum = sum + 1; } else { sum = sum + parts[0]; }
		i = i + 1;
	}
	return sum * 100 + parts[1];
}

fn assigned(part: Int, limit: Int) nothrow -> Int {
	val first = &part;
	var best = 0;
	var low = 9;
	var i = 0;
	while i < limit {
		if i > 3 { best = i; } else { best = best + *first; }
		if i < 2 { low = i; } else { low = low + *first; }
		i = i + 1;
	}
	return best * 100 + low;
}

// A reference made from a parameter, used in several loops one after the other, some of which return early.
fn early(table: &Table, limit: Int) nothrow -> Int {
	val parts = &table.parts;
	var best = 0;
	var i = 0;
	while i < parts.len() {
		if parts[i] > limit { return 1; }
		if parts[i] > best { best = parts[i]; }
		i = i + 1;
	}
	var j = 0;
	while j < parts.len() {
		if j == 1 { best = best + 1; } else if j == 2 { best = best + table.first[0]; }
		j = j + 1;
	}
	if best > 0 {
		var k = 0;
		while k < table.first.len() {
			val item = &table.first[k];
			var take = *item;
			if take > 3 { take = 3; }
			if take > 0 {
				if *item > limit { return 2; }
				best = best + take;
			}
			k = k + 1;
		}
	}
	return best * 100 + parts[1];
}

fn guards(limit: Int) nothrow -> Int {
	val total = limit * 100;
	val r = &total;
	var i = 0;
	while true {
		i = i + 1;
		if i < 50 { i = i + 1; } else { return *r + 1; }
		if i < limit { i = i + 1; } else { return *r + 2; }
		i = i + 1;
	}
	return 0;
}

fn caught(limit: Int) nothrow -> Int {
	val total = limit * 100;
	val r = &total;
	var i = 0;
	while true {
		if i < limit { i = i + 1; } else { return *r + 3; }
		try { i = work(i); } catch Stop(e) { return *r + e.at; } catch { return *r; }
		if i < 50 { i = i + 0; } else { break; }
		i = i + 0;
	}
	return *r + 4;
}

fn matched(limit: Int) nothrow -> Int {
	val total = limit * 100;
	val r = &total;
	var i = 0;
	while true {
		if i < 50 { i = i + 1; } else { return *r + 5; }
		match small(i) { Some(n) => { i = n; }, None => { i = i + 1; } }
		if i < limit { i = i + 0; } else { return *r + 7; }
		i = i + 0;
	}
	return 0;
}

fn nested(limit: Int) nothrow -> Int {
	val total = limit * 100;
	val r = &total;
	var i = 0;
	while true {
		var j = 0;
		while true {
			j = j + 1;
			if j < 3 { i = i + j; } else { break; }
			if i < limit { i = i + 0; } else { return *r + 8; }
			if i < 50 { i = i + 0; } else { return *r + 9; }
			j = j + 0;
		}
		if i < 50 { i = i + 1; } else { return *r + 10; }
		i = i + 0;
	}
	return 0;
}

pub fn main() nothrow -> Int {
	val parts = [4, 9, 6];
	console.println(f"{branch(parts, 3)} {assigned(4, 5)}");
	val low = Table(first = [2, 1], parts = [4, 9, 6]);
	val high = Table(first = [2, 7], parts = [2, 1, 1]);
	console.println(f"{early(low, 5)} {early(high, 5)} {early(low, 20)}");
	console.println(f"{guards(10)} {guards(90)}");
	console.println(f"{caught(3)} {caught(90)}");
	console.println(f"{matched(3)} {matched(90)}");
	console.println(f"{nested(10)} {nested(90)}");
	return 0;
}
""".lstrip()

OUT = ["909 413", "1 2 1509", "1002 9001", "303 9007", "307 9005", "1008 9009"]

# The write in the loop is an error: `r` is used by both returns.
CONFLICT_SRC = """
module main;

pub fn main() nothrow -> Int {
	var total = 7;
	val r = &total;
	var i = 0;
	while true {
		i = i + 1;
		total = 8;
		if i < 50 { i = i + 1; } else { return *r + 1; }
		if i < 60 { i = i + 1; } else { return *r + 2; }
		i = i + 1;
	}
	return 0;
}
""".lstrip()

# Each write to `x` is an error because of a later use of `&x`.  The use after `r = &y` is one of another loan.
REBOUND_SRC = """
module main;

fn after_loop() nothrow -> Int {
	var x = 7;
	val y = 9;
	var r = &x;
	var i = 0;
	while i < 3 {
		x = 8;
		if i < 1 { i = i + 1; } else { return *r; }
	}
	r = &y;
	return *r;
}

fn in_branch(c: Bool) nothrow -> Int {
	var x = 7;
	val y = 9;
	var r = &x;
	if c { x = 8; }
	if c {
		r = &y;
		return *r;
	}
	return *r;
}

fn fail(n: Int) -> Int { throw Stop(at = n); }

error Stop { at: Int }

fn in_handler() nothrow -> Int {
	var x = 7;
	val y = 9;
	var r = &x;
	try {
		x = 8;
		r = &y;
		val n = fail(1);
		if n > 0 { return *r; }
	} catch {
		return *r + 1;
	}
	return 0;
}

// `y = 8` conflicts with `r = &y`.  The `break` leaves the loop with `&x`.
fn break_before(start: Array<Int>) nothrow -> Int {
	var xs = move start;
	val x = 7;
	var y = 9;
	var r = &x;
	while true {
		match xs.pop() { Some(v) => { }, None => { break; } }
		r = &y;
		y = 8;
		if y > 0 { return *r + 2; } else { return 0; }
	}
	return *r + 3;
}

// After `x = 8` only the `break` follows, so the use in the loop is not on its way.
fn break_in_arm(start: Array<Int>) nothrow -> Int {
	var xs = move start;
	var x = 7;
	val r = &x;
	while true {
		match xs.pop() { Some(v) => { x = 8; break; }, None => { } }
		if *r > 9 { return 0; }
	}
	return *r + 4;
}

// The first read of `r` is over before `x = 8`.
fn read_before() nothrow -> Int {
	var x = 7;
	val r = &x;
	var n = *r + 5;
	x = 8;
	n = n + *r + 6;
	return n;
}

pub fn main() nothrow -> Int {
	return after_loop() + in_branch(true) + in_handler() + break_before([1]) + break_in_arm([1]) + read_before();
}
""".lstrip()

# Makes every bound of the borrow checker 0, as if no analysis converged.
NO_BUDGET = "import sys; from lang.driftc import borrow_checker_pass as p; p._FIXED_POINT_SLACK = -10**9; from lang.driftc.driftc import main; sys.exit(main(sys.argv[1:]))"


def _driftc(tmp_path: Path, source: str, *args: str, launcher: tuple[str, ...] = ("-m", "lang.driftc.driftc")) -> subprocess.CompletedProcess[str]:
	main_file = tmp_path / "main.drift"
	main_file.write_text(source)
	return subprocess.run([sys.executable, *launcher, "-M", str(tmp_path), str(main_file), "-o", str(tmp_path / "bin"), *args], cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(120))


def test_loops_with_several_uses_of_a_ref_on_their_exits_compile_in_time_and_run(tmp_path: Path) -> None:
	cp = _driftc(tmp_path, SRC, "--json", "--timing")
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout.splitlines()) == (0, OUT), run.stderr[:1500]
	# The borrow check of the program and the standard library takes one to two seconds.
	phases = json.loads(cp.stdout)["timings"]["phases"]
	assert phases["borrow_check_cli"] < sanitizer_timeout(15), phases


def test_a_write_in_such_a_loop_is_rejected_with_a_real_use(tmp_path: Path) -> None:
	cp = _driftc(tmp_path, CONFLICT_SRC, "--json")
	assert cp.returncode == 1, cp.stderr[-3000:]
	diags = json.loads(cp.stdout)["diagnostics"]
	assert [(d["severity"], d["message"]) for d in diags] == [("error", "cannot write to 'total' while it is borrowed"), ("note", "borrow created here"), ("note", "borrow considered live here because of use at (on some path)")]
	assert diags[2]["line"] in (10, 11), diags


def test_the_note_names_a_use_of_the_loan_and_not_one_after_a_rebind(tmp_path: Path) -> None:
	cp = _driftc(tmp_path, REBOUND_SRC, "--json")
	assert cp.returncode == 1, cp.stderr[-3000:]
	diags = json.loads(cp.stdout)["diagnostics"]
	lines = REBOUND_SRC.splitlines()
	assert [(d["severity"], lines[d["line"] - 1].strip()) for d in diags] == [
		("error", "x = 8;"), ("note", "var r = &x;"), ("note", "if i < 1 { i = i + 1; } else { return *r; }"),
		("error", "if c { x = 8; }"), ("note", "var r = &x;"), ("note", "return *r;"),
		("error", "x = 8;"), ("note", "var r = &x;"), ("note", "return *r + 1;"),
		("error", "y = 8;"), ("note", "r = &y;"), ("note", "if y > 0 { return *r + 2; } else { return 0; }"),
		("error", "match xs.pop() { Some(v) => { x = 8; break; }, None => { } }"), ("note", "val r = &x;"), ("note", "return *r + 4;"),
		("error", "x = 8;"), ("note", "val r = &x;"), ("note", "n = n + *r + 6;"),
	], diags
	# In `in_branch`: the last `return`, not the one after `r = &y`.
	assert diags[5]["line"] == lines.index("fn fail(n: Int) -> Int { throw Stop(at = n); }") - 2, diags


def test_an_analysis_that_does_not_converge_is_an_internal_compiler_error(tmp_path: Path) -> None:
	cp = _driftc(tmp_path, CONFLICT_SRC, "--json", launcher=("-c", NO_BUDGET))
	assert cp.returncode == 1, cp.stderr[-3000:]
	found = [d for d in json.loads(cp.stdout)["diagnostics"] if "function 'main'" in d["message"]]
	assert len(found) == 1, cp.stdout[:3000]
	assert found[0]["message"].startswith("internal compiler error: the borrow checker's analysis 'reference liveness' did not converge in function 'main'")
	assert "defect of the compiler, not of the program" in found[0]["message"]
	assert (found[0]["severity"], found[0]["phase"], found[0]["line"]) == ("error", "borrowcheck", 4)
