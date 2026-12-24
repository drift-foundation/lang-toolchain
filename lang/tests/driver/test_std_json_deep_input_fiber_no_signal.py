# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Security proof: deeply-nested client input cannot crash a default
256 KiB serve fiber (2026-07-27).

The original blocker was a client-triggerable fiber-stack overflow — the
RECURSIVE std.json parser recursed one native frame per nesting level, so
a deeply-nested document drove a 256 KiB serve fiber into its guard page
(SIGSEGV), debug-lane-first (bigger frames overflow sooner).  The web app
worked around it with a 2 MiB fiber stack.

The iterative parser removes the vector two ways, together:
  * nesting costs HEAP frames, not native/fiber-stack frames; and
  * the standard profiles carry a finite default `max_depth = 128`, so
    untrusted input bounded at the cap returns a clean `limit-depth`
    error after ~128 heap frames — no deep node is ever built (so neither
    the parse nor the result's drop can recurse).

This test spawns the parse on a DEFAULT 256 KiB VirtualThread (NOT the
app's 2 MiB mitigation) with 5000-deep input under the default config and
proves it returns `limit-depth` and the process exits 0 — no signal — in
BOTH the debug lane (`DRIFT_DEBUG=1`, larger frames, the original crash
lane) and the release lane (`-O2`).

The same holds for the operations on a parsed document (2026-12-24):
`encode_canonical` and `clone_deep` recursed per level, and a document at the
accepted default depth of 128 overflowed the default fiber in the debug lane
(at a depth of about 325 in the release lane).  They now keep their progress on
the heap, so both lanes are checked at depth 128 and at depth 2000 with the
nesting cap off.
"""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

SRC = r"""
module main;

import std.concurrent as conc;
import std.json as json;
import std.core as core;
import std.console as cons;
import std.format as fmt;

fn nested(depth: Int) nothrow -> String {
	var s = "";
	var i = 0;
	while i < depth { s = s + "["; i = i + 1; }
	var j = 0;
	while j < depth { s = s + "]"; j = j + 1; }
	return move s;
}

// Parse `depth`-deep input on a DEFAULT 256 KiB fiber, under the default
// (finite-cap) profile.  Returns 0=Ok, 1=limit-depth, 2=other error,
// 9=fiber error.  A recursive parser would overflow the 256 KiB stack
// here (SIGSEGV); the iterative parser + default cap returns limit-depth.
fn parse_deep_on_fiber(depth: Int) nothrow -> Int {
	var t = conc.spawn(| | => {
		val s = nested(depth);
		val cfg = json.permissive();          // default max_depth = 128
		match json.parse_with_config(s, cfg) {
			core.Result::Ok(_n) => { return 0; },
			core.Result::Err(e) => {
				if e.tag == "limit-depth" { return 1; }
				return 2;
			}
		}
	});
	match t.join() {
		core.Result::Ok(v) => { return v; },
		core.Result::Err(_e) => { return 9; }
	}
}

pub fn main() nothrow -> Int {
	// 5000 nesting levels — far past any 256 KiB native-recursion limit.
	val outcome = parse_deep_on_fiber(5000);
	cons.println("deep_fiber=" + fmt.format_int(outcome));
	if outcome == 1 { return 0; }             // limit-depth, no crash
	return 1;
}
"""


# One operation (OP) on a document of nesting depth DEPTH, on a DEFAULT fiber.
# Every level carries siblings before and after the nested value, and object keys
# in non-canonical order, so a wrong resume point changes the output.  The
# document and the clone are owned by `main`: dropping a value still recurses per
# level, and `main` runs on the 8 MiB root fiber.
OPS_SRC = r"""
module main;

import std.concurrent as conc;
import std.json as json;
import std.core as core;
import std.console as cons;
import std.env as env;
import std.parse as parse;

fn nested(depth: Int, obj_open: String, obj_close: String) nothrow -> String {
	var head = "";
	var tail = "";
	var i = 0;
	while i < depth {
		if i % 2 == 0 {
			head = head + "[true,";
			tail = ",\"t\"]" + tail;
		} else {
			head = head + obj_open;
			tail = obj_close + tail;
		}
		i = i + 1;
	}
	return head + "7" + tail;
}

fn canonical(node: &json.JsonNode) nothrow -> String {
	match json.encode_canonical(node) {
		core.Result::Ok(s) => { return s; },
		core.Result::Err(e) => { return "ERR:" + e.tag + "@" + e.path; }
	}
}

fn check_canonical(doc: &json.JsonHandle, expected: &String) nothrow -> Int {
	val shared = doc.clone();
	var t = conc.spawn(| | captures(move shared) => { return canonical(shared.node()); });
	match t.join() {
		core.Result::Ok(text) => { if text == *expected { return 0; } return 10; },
		core.Result::Err(_e) => { return 11; }
	}
}

fn check_clone(doc: &json.JsonHandle, expected: &String) nothrow -> Int {
	val shared = doc.clone();
	var t = conc.spawn(| | captures(move shared) => { return shared.clone_deep(); });
	match t.join() {
		core.Result::Ok(cloned) => {
			if canonical(cloned) != *expected { return 20; }
			// The clone is independent: growing it leaves the source unchanged.
			match cloned.into_array() {
				Optional::Some(var arr) => {
					arr.push(json.JsonNode::Null());
					if arr.len() != 4 { return 22; }
				},
				Optional::None() => { return 23; }
			}
			if canonical(doc.node()) != *expected { return 24; }
			return 0;
		},
		core.Result::Err(_e) => { return 25; }
	}
}

pub fn main() nothrow -> Int {
	val op = env.get("OP").unwrap_or("");
	val depth = match parse.parse_int(env.get("DEPTH").unwrap_or("")) { core.Result::Ok(v) => { v }, core.Result::Err(_) => { 0 } };
	val text = nested(depth, "{\"z\":0,\"k\":", ",\"a\":null}");
	val expected = nested(depth, "{\"a\":null,\"k\":", ",\"z\":0}");
	var cfg = json.permissive();              // default max_depth = 128
	if depth > 128 { cfg.limits.max_depth = Optional<Int>::None(); }
	match json.parse_with_config(text, cfg) {
		core.Result::Ok(node) => {
			val doc = json.share(move node);
			var rc = 3;
			if op == "encode_canonical" { rc = check_canonical(doc, expected); }
			if op == "clone_deep" { rc = check_clone(doc, expected); }
			if rc == 0 { cons.println("ok"); }
			return rc;
		},
		core.Result::Err(_e) => { return 4; }
	}
}
"""


@contextmanager
def _built(tmp_path: Path, source: str, *, debug_lane: bool) -> Iterator[Path]:
	src = tmp_path / "main.drift"
	src.write_text(source)
	lane = "debug" if debug_lane else "release"
	out_bin = tmp_path / f"deep_{lane}.bin"
	stdlib = stdlib_root() or (ROOT / "stdlib")
	env = dict(os.environ)
	if debug_lane:
		env["DRIFT_DEBUG"] = "1"      # suppress -O2, debug runtime variant (bigger frames)
	else:
		env.pop("DRIFT_DEBUG", None)
	comp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev",
		 "--stdlib-root", str(stdlib), str(src), "--entry", "main::main",
		 "-o", str(out_bin)],
		cwd=ROOT, capture_output=True, text=True, env=env,
		timeout=sanitizer_timeout(300))
	assert comp.returncode == 0, f"[{lane}] compile failed:\n{comp.stderr[-2000:]}"
	try:
		yield out_bin
	finally:
		# Remove the built binary so the session-end lane audit does not flag
		# the debug-variant binary (built under DRIFT_DEBUG=1) as a leaked
		# non-normal-lane artifact in this normal-lane session.
		try:
			out_bin.unlink()
		except OSError:
			pass


def _run(binary: Path, **extra_env: str) -> subprocess.CompletedProcess:
	return subprocess.run([str(binary)], capture_output=True, text=True,
	                      env={**os.environ, **extra_env}, timeout=sanitizer_timeout(120))


@pytest.mark.parametrize("debug_lane", [True, False], ids=["debug", "release"])
def test_deep_input_returns_limit_depth_not_sigsegv_on_256k_fiber(
	tmp_path: Path, debug_lane: bool,
) -> None:
	with _built(tmp_path, SRC, debug_lane=debug_lane) as binary:
		run = _run(binary)
	# rc 0 = clean exit.  A fiber-stack overflow would be a negative return
	# code (killed by SIGSEGV = -11); assert NO signal.
	assert run.returncode >= 0, (
		f"process died by signal {-run.returncode} (SIGSEGV=11 → fiber-stack "
		f"overflow: the deep-nesting DoS vector is NOT closed).\n{run.stderr[:800]}")
	assert run.returncode == 0, (
		f"rc={run.returncode}\nstdout={run.stdout}\nstderr={run.stderr[:800]}")
	assert "deep_fiber=1" in run.stdout.splitlines(), (
		f"expected limit-depth (1) on the 256 KiB fiber, got:\n{run.stdout}")


@pytest.mark.parametrize("debug_lane", [True, False], ids=["debug", "release"])
def test_deep_value_operations_run_on_256k_fiber(tmp_path: Path, debug_lane: bool) -> None:
	failures = []
	with _built(tmp_path, OPS_SRC, debug_lane=debug_lane) as binary:
		for op in ("encode_canonical", "clone_deep"):
			for depth in (128, 2000):
				run = _run(binary, OP=op, DEPTH=str(depth))
				# rc -11 = SIGSEGV, a fiber-stack overflow; rc >= 10 = wrong
				# result (the codes are in OPS_SRC).
				if run.returncode != 0 or run.stdout.splitlines() != ["ok"]:
					failures.append(f"{op} depth={depth}: rc={run.returncode} stdout={run.stdout!r} stderr={run.stderr[:400]!r}")
	assert not failures, "\n".join(failures)
