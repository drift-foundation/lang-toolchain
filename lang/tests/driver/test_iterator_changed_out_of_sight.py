# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The run-time check of iterators and ranges (spec 8.3), for changes of the container that the compiler cannot see.

A change that it sees is a compile-time error (`test_call_result_holds_borrow.py`).  What a registry hands out has no owner
in the program, so here the containers are in the registry of the thread: one reference to them is iterated, and a function
changes them through another one.  An iterator then aborts the process, a range throws `std.err:IteratorInvalidated`, and a
change that is none (a growth that is not needed, a pop of an empty deque, a value reached with `get_mut`) is let through.

All cases are in one program; the number of arguments selects one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

PRELUDE = """
module main;

import std.console as console;
import std.containers as containers;
import std.err;
import std.iter as iter;
import std.runtime as rt;
use trait iter.SinglePassIterator;
use trait iter.RandomAccessReadable;

struct All {
	pub xs: Array<Int>, pub dq: containers.Deque<Int>, pub none: containers.Deque<Int>,
	pub hm: containers.HashMap<Int, Int>, pub hs: containers.HashSet<Int>,
	pub tm: containers.TreeMap<Int, Int>, pub ts: containers.TreeSet<Int>,
}

fn filled() -> All {
	var all = All(xs = [1, 2], dq = containers.deque<type Int>(), none = containers.deque<type Int>(), hm = containers.hash_map<type Int, Int>(), hs = containers.hash_set<type Int>(), tm = containers.tree_map<type Int, Int>(), ts = containers.tree_set<type Int>());
	all.dq.push_back(1); all.dq.push_back(2);
	all.hm.insert(1, 10); all.hm.insert(2, 20);
	all.hs.insert(1); all.hs.insert(2);
	all.tm.insert(1, 10); all.tm.insert(2, 20);
	all.ts.insert(1); all.ts.insert(2);
	return move all;
}
""".lstrip()

ABORTS, PASSES = "aborts", "passes"

# name: (change through the second reference, use of the first one, how the process ends, its output)
CASES: dict[str, tuple[str, str, str, str]] = {
	"array_iterator": ("c.xs.push(3);", "var it = iter.Iterable::iter(&c.xs); change(); val _v = it.next();", ABORTS, "array"),
	"array_mut_iterator": ("c.xs.push(3);", "var it = iter.Iterable::iter(&mut c.xs); change(); val _v = it.next();", ABORTS, "array"),
	"array_loop": ("c.xs.push(3);", "for _x in &c.xs { change(); }", ABORTS, "array"),
	"hash_map_insert": ("c.hm.insert(3, 3);", "var it = c.hm.iter(); change(); val _v = it.next();", ABORTS, "hash map"),
	"hash_map_clear": ("c.hm.clear();", "var it = c.hm.iter(); change(); val _v = it.next();", ABORTS, "hash map"),
	"hash_map_get_mut": ("val k = 1; val _g = c.hm.get_mut(k);", "var it = c.hm.iter(); change(); match it.next() { Some(_) => { console.println(\"item\"); }, None => { } }", PASSES, "item"),
	"hash_set_insert": ("c.hs.insert(3);", "var it = c.hs.iter(); change(); val _v = it.next();", ABORTS, "hash set"),
	"tree_map_insert": ("c.tm.insert(3, 3);", "var it = c.tm.iter(); change(); val _v = it.next();", ABORTS, "tree map"),
	"tree_map_clear": ("c.tm.clear();", "var it = c.tm.iter(); change(); val _v = it.next();", ABORTS, "tree map"),
	"tree_map_entry": ("val k = 3; var e = c.tm.entry_mut(k); val _i = e.or_insert(3, 3);", "var it = c.tm.iter(); change(); val _v = it.next();", ABORTS, "tree map"),
	"tree_map_get_mut": ("val k = 1; val _g = c.tm.get_mut(k);", "var it = c.tm.iter(); change(); match it.next() { Some(_) => { console.println(\"item\"); }, None => { } }", PASSES, "item"),
	"tree_set_insert": ("c.ts.insert(3);", "var it = c.ts.iter(); change(); val _v = it.next();", ABORTS, "tree map"),
	"tree_set_clear": ("c.ts.clear();", "var it = c.ts.iter(); change(); val _v = it.next();", ABORTS, "tree map"),
	# A range throws, and says which container and which operation (`std.err.IteratorOpId`: 2 is `Len`, 3 is `CompareAt`).
	"array_range_len": ("c.xs.push(3);", "val r = c.xs.range(); change(); console.println(f\"{r.len()}\");", PASSES, "std.containers:Array 2"),
	"array_range_compare_at": ("c.xs.push(3);", "val r = c.xs.range(); change(); console.println(f\"{r.compare_at(0, 0)}\");", PASSES, "std.containers:Array 3"),
	"array_range_growth": ("c.xs.reserve(10);", "val r = c.xs.range(); change(); console.println(f\"{r.len()}\");", PASSES, "std.containers:Array 2"),
	"array_range_no_growth": ("c.xs.reserve(2);", "val r = c.xs.range(); change(); console.println(f\"{r.len()}\");", PASSES, "2"),
	"deque_range_len": ("c.dq.push_back(3); c.dq.push_back(4);", "val r = c.dq.range(); change(); console.println(f\"{r.len()}\");", PASSES, "std.containers:Deque 2"),
	"deque_range_compare_at": ("c.dq.push_back(3);", "val r = c.dq.range(); change(); console.println(f\"{r.compare_at(0, 0)}\");", PASSES, "std.containers:Deque 3"),
	"deque_range_empty_pop_back": ("val _p = c.none.pop_back();", "val r = c.none.range(); change(); console.println(f\"{r.len()}\");", PASSES, "0"),
	"deque_range_empty_pop_front": ("val _p = c.none.pop_front();", "val r = c.none.range(); change(); console.println(f\"{r.len()}\");", PASSES, "0"),
}


@pytest.fixture(scope="module")
def binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
	lines = [PRELUDE, "fn apply(which: Int, c: &mut All) -> Int {"]
	lines.extend(f"\tif which == {i} {{ {change} return 0; }}" for i, (change, _use, _end, _out) in enumerate(CASES.values()))
	lines.append("\treturn 1;\n}\nfn change_all(which: Int) nothrow -> Void { match rt.get_mut<type All>(rt.thread_registry()) { Some(c) => { val _ = try apply(which, c) catch { 1 }; }, None => { } } }")
	for i, (name, (_change, use, _end, _out)) in enumerate(CASES.items()):
		lines.append(f"fn {name}(c: &mut All) -> Int {{ {use.replace('change()', f'change_all({i})')} return 0; }}")
	lines.append("fn run(which: Int, c: &mut All) -> Int {")
	lines.extend(f"\tif which == {i} {{ return {name}(c); }}" for i, name in enumerate(CASES))
	lines.append("""	return 2;
}
fn start(which: Int) -> Int {
	val _ = rt.thread_registry().set<type All>(filled());
	match rt.get_mut<type All>(rt.thread_registry()) { Some(c) => { return run(which, c); }, None => { return 3; } }
}
pub fn main(argv: Array<String>) nothrow -> Int {
	return try start(argv.len - 1) catch std.err:IteratorInvalidated(e) { val op = match e.params.get("op_id").as_int() { Some(v) => { v }, None => { -1 } }; console.println(f"{e.container_id} {op}"); 0 } catch { 4 };
}
""")
	out = tmp_path_factory.mktemp("iterators")
	src = out / "main.drift"
	src.write_text("\n".join(lines))
	res = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "-M", str(out), str(src), "-o", str(out / "bin")], cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert res.returncode == 0, res.stderr[-3000:]
	return out / "bin"


@pytest.mark.parametrize("name", list(CASES))
def test_the_iterator_finds_the_change_when_it_is_used(binary: Path, name: str) -> None:
	_change, _use, end, out = CASES[name]
	run = subprocess.run([str(binary), *["x"] * list(CASES).index(name)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	if end is ABORTS:
		assert run.returncode == -6 and f"iterator invalidated: {out} modified during iteration" in run.stderr, (run.returncode, run.stdout, run.stderr)
	else:
		assert (run.returncode, run.stdout.strip()) == (0, out), run.stderr
