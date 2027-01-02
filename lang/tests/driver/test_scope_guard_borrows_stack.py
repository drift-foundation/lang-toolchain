# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`std.runtime.ScopeGuard` holds a `&mut` to its stack, so it cannot leave the stack behind.

The guard used to hold a raw pointer, which the origin analysis takes for an alias: safe code could return,
store or capture a guard past its stack, and the guard's destructor then popped a dead stack.

The valid programs are compiled, linked and run.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

_PRELUDE = """\
module main;
import std.core as core;
import std.concurrent as conc;
import std.runtime as rt;
"""

_RETURN_AGGREGATE = "borrowed aggregate return must derive from a reference parameter (MVP escape rule)"
_RETURN_HOLDS = "returned value holds a reference to 'st', which does not outlive the function (MVP escape rule)"
_STORE_LOCAL = "cannot store a reference to 'st' in 'o': 'st' does not live as long as 'o'"
_STORE_PARAM = "cannot store a reference to 'st' through parameter 'o': 'st' does not outlive the call"
_STORE_STATIC = "cannot pass a reference to 'st' to retaining parameter 'value': 'st' does not outlive the call"
_BLOCK_VALUE = "the value of this block holds a reference to 'st', which does not outlive the block (MVP escape rule)"

_MAIN = "pub fn main() nothrow -> Int { val g = mk(); return 0; }\n"

# (body, message)
_REJECTED: dict[str, tuple[str, str]] = {
	"return": ("fn mk() nothrow -> rt.ScopeGuard<Int> { var st = rt.scoped_stack<type Int>(); return st.push(1); }\n" + _MAIN, _RETURN_AGGREGATE),
	"return_local": ("fn mk() nothrow -> rt.ScopeGuard<Int> { var st = rt.scoped_stack<type Int>(); val g = st.push(1); return move g; }\n" + _MAIN, _RETURN_AGGREGATE),
	"return_through_helper": ("fn h(st: &mut rt.ScopedStack<Int>) nothrow -> rt.ScopeGuard<Int> { return st.push(1); }\nfn mk() nothrow -> rt.ScopeGuard<Int> { var st = rt.scoped_stack<type Int>(); return h(st); }\n" + _MAIN, _RETURN_AGGREGATE),
	"return_nested_guard": ("fn mk() nothrow -> rt.ScopeGuard<Int> { var st = rt.scoped_stack<type Int>(); var g = st.push(1); return g.push(2); }\n" + _MAIN, _RETURN_AGGREGATE),
	"return_optional": ("fn mk() nothrow -> Optional<rt.ScopeGuard<Int>> { var st = rt.scoped_stack<type Int>(); return Optional::Some(st.push(1)); }\n" + _MAIN, _RETURN_AGGREGATE),
	"return_struct": ("struct H { g: rt.ScopeGuard<Int> }\nfn mk() nothrow -> H { var st = rt.scoped_stack<type Int>(); return H(g = st.push(1)); }\n" + _MAIN, _RETURN_HOLDS),
	"return_box": ("fn mk() nothrow -> core.Box<rt.ScopeGuard<Int>> { var st = rt.scoped_stack<type Int>(); return core.box(st.push(1)); }\n" + _MAIN, _RETURN_HOLDS),
	"return_arc": ("fn mk() nothrow -> conc.Arc<rt.ScopeGuard<Int>> { var st = rt.scoped_stack<type Int>(); return conc.arc(st.push(1)); }\n" + _MAIN, _RETURN_HOLDS),
	"return_type_box": ("fn mk() nothrow -> rt.TypeBox { var st = rt.scoped_stack<type Int>(); return rt.type_box(st.push(1)); }\n" + _MAIN, _RETURN_HOLDS),
	"store_outer": ("pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Int>> = Optional::None(); if true { var st = rt.scoped_stack<type Int>(); o = Optional::Some(st.push(1)); } return 0; }\n", _STORE_LOCAL),
	"store_outer_array": ("pub fn main() nothrow -> Int { var o: Array<rt.ScopeGuard<Int>> = []; if true { var st = rt.scoped_stack<type Int>(); o.push(st.push(1)); } return 0; }\n", _STORE_LOCAL),
	"store_through_parameter": ("fn f(o: &mut Optional<rt.ScopeGuard<Int>>) nothrow -> Void { var st = rt.scoped_stack<type Int>(); *o = Optional::Some(st.push(1)); }\npub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Int>> = Optional::None(); f(o); return 0; }\n", _STORE_PARAM),
	"store_thread_registry": ("fn f() nothrow -> Void { var st = rt.scoped_stack<type Int>(); val _ = rt.thread_registry().set<type rt.ScopeGuard<Int> >(st.push(1)); }\npub fn main() nothrow -> Int { f(); return 0; }\n", _STORE_STATIC),
	"store_global_registry": ("fn f() nothrow -> Void { var st = rt.scoped_stack<type Int>(); val _ = rt.global_registry().set<type rt.ScopeGuard<Int> >(st.push(1)); }\npub fn main() nothrow -> Int { f(); return 0; }\n", _STORE_STATIC),
	"block_value": ("pub fn main() nothrow -> Int { val g = match 1 { default => { var st = rt.scoped_stack<type Int>(); st.push(1) } }; return 0; }\n", _BLOCK_VALUE),
	"capture": ("fn mk() nothrow -> core.Callback0<Int> { var st = rt.scoped_stack<type Int>(); val g = st.push(1); return core.callback0(| | captures(move g) => { return 1; }); }\npub fn main() nothrow -> Int { var c = mk(); return c.call(); }\n", _RETURN_HOLDS),
}

# Each returns 0; any other exit code names the check that failed.
_VALID: dict[str, str] = {
	"scoped": """
pub fn main() nothrow -> Int {
	var st = rt.scoped_stack<type String>();
	if true {
		var g = st.push("a" + "b");
		if g.depth() != 1 { return 1; }
		val g2 = g.push("c" + "d");
		if g2.depth() != 2 { return 2; }
	}
	return st.depth();
}
""",
	"nested_through_the_guard": """
pub fn main() nothrow -> Int {
	var st = rt.scoped_stack<type String>();
	if true {
		var g = st.push("a" + "b");
		if true {
			val g2 = g.push("cd" + "e");
			if g2.depth() != 2 { return 1; }
			match g2.peek() { Some(v) => { if v.len != 3 { return 2; } }, None => { return 3; } }
		}
		if g.depth() != 1 { return 4; }
		match g.peek_mut() { Some(v) => { *v = "wx" + "yz"; }, None => { return 5; } }
		match g.peek() { Some(v) => { if v.len != 4 { return 6; } }, None => { return 7; } }
	}
	return st.depth();
}
""",
	# A stack in the registry can be popped while a guard of it is alive, because references from a registry are not tracked;
	# a local one is borrowed by the guard.
	"guard_after_a_direct_pop": """
struct State { s: rt.ScopedStack<String> }
fn enter() nothrow -> Optional<rt.ScopeGuard<String>> {
	match rt.get_mut<type State>(rt.thread_registry()) { Some(s) => { return Optional::Some(s.s.push("a" + "b")); }, None => { return Optional::None(); } }
}
fn pop() nothrow -> Optional<String> {
	match rt.get_mut<type State>(rt.thread_registry()) { Some(s) => { return s.s.pop(); }, None => { return Optional::None(); } }
}
pub fn main() nothrow -> Int {
	val _ = rt.thread_registry().set<type State>(State(s = rt.scoped_stack<type String>()));
	match enter() {
		Some(g) => {
			match pop() { Some(v) => { if v.len != 2 { return 1; } }, None => { return 2; } }
			match g.peek() { Some(_v) => { return 3; }, None => {} }
		},
		None => { return 4; }
	}
	match pop() { Some(_v) => { return 5; }, None => { return 0; } }
}
""",
	"guard_returned_to_the_owner_of_the_stack": """
fn enter(st: &mut rt.ScopedStack<String>) nothrow -> Optional<rt.ScopeGuard<String>> {
	val g = st.push("a" + "b");
	return Optional::Some(move g);
}
pub fn main() nothrow -> Int {
	var st = rt.scoped_stack<type String>();
	if true { match enter(st) { Some(g) => { if g.depth() != 1 { return 1; } }, None => { return 2; } } }
	return st.depth();
}
""",
	"guard_of_a_stack_in_the_thread_registry": """
struct State { s: rt.ScopedStack<String> }
fn enter() nothrow -> Optional<rt.ScopeGuard<String>> {
	match rt.get_mut<type State>(rt.thread_registry()) {
		Some(s) => { return Optional::Some(s.s.push("a" + "b")); },
		None => { return Optional::None(); }
	}
}
fn depth() nothrow -> Int {
	match rt.get<type State>(rt.thread_registry()) { Some(s) => { return s.s.depth(); }, None => { return 90; } }
}
pub fn main() nothrow -> Int {
	val _ = rt.thread_registry().set<type State>(State(s = rt.scoped_stack<type String>()));
	if true { val g = enter(); if depth() != 1 { return 1; } }
	return depth();
}
""",
}


def _driver(tmp_path: Path, body: str, *flags: str) -> subprocess.CompletedProcess[str]:
	src = tmp_path / "main.drift"
	src.write_text(_PRELUDE + body, encoding="utf-8")
	return subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *flags, str(src)], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))


def _from_source() -> list[str]:
	return ["--stdlib-root", str(stdlib_root() or (ROOT / "stdlib"))]


def _assert_runs(binary: Path) -> None:
	run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stderr[-1500:]}"


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_guard_that_outlives_its_stack_is_rejected(tmp_path: Path, name: str) -> None:
	body, message = _REJECTED[name]
	cp = _driver(tmp_path, body, *_from_source(), "--test-build-only", "--json")
	assert cp.stdout.strip(), f"no JSON output; stderr:\n{cp.stderr[-1500:]}"
	errors = [d.get("message", "") for d in json.loads(cp.stdout).get("diagnostics", []) if d.get("severity") == "error"]
	assert message in errors, f"expected {message!r}, got {errors}"


@pytest.mark.parametrize("name", sorted(_VALID))
def test_guard_used_within_its_stack_compiles_and_runs(tmp_path: Path, name: str) -> None:
	out_bin = tmp_path / "bin"
	cp = _driver(tmp_path, _VALID[name], *_from_source(), "--dev", "--entry", "main::main", "-o", str(out_bin))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	_assert_runs(out_bin)


def test_guard_with_the_stdlib_loaded_as_a_package(tmp_path: Path) -> None:
	"""A deployed toolchain loads the stdlib as a package: the escape is rejected there too, by a compile."""
	from lang.tests.driver.pkg_test_helpers import STD_VERSION, _build_signed_stdlib
	pkg_root, trust_path, core_trust_path, empty_stdlib = _build_signed_stdlib(tmp_path)
	flags = ["--dev", "--stdlib-root", str(empty_stdlib), "--package-root", str(pkg_root), "--dep", f"std@{STD_VERSION}", "--trust-store", str(trust_path), "--dev-core-trust-store", str(core_trust_path), "--target-word-bits", "64", "--entry", "main::main"]
	for name in ("return", "return_nested_guard", "store_outer", "store_thread_registry"):
		body, message = _REJECTED[name]
		out_bin = tmp_path / f"{name}_bin"
		cp = _driver(tmp_path, body, *flags, "-o", str(out_bin))
		assert cp.returncode != 0, f"{name}: program was accepted"
		assert message in cp.stderr, f"{name}:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
		assert not out_bin.exists()
	out_bin = tmp_path / "valid_bin"
	cp = _driver(tmp_path, _VALID["nested_through_the_guard"], *flags, "-o", str(out_bin))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	_assert_runs(out_bin)
