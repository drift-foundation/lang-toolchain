# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""LANGUAGE_BUG carrier: the result of a call with a receiver placeholder may borrow from a receiver that is a temporary.

`val r = make(3).text(.n);` means `val r = make(3).text(<n of the same receiver>);` (spec §2.x), and the receiver, a
temporary, lives to the end of the scope (§3.6).  The origin analysis took the hidden `val __recv = make(3);` for a
local of a block that ends with the call and rejected the program with its block rule.

Each accepted case is a function body and what it prints; `make`, `at` and the destructor of `B` print, so the output
shows that the receiver is made once and dropped once, after the last use of what was borrowed from it.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
import std.console as console;
pub error Boom { k: Int }
struct B { pub n: Int, pub s: String }
struct Held { pub r: &String }
struct View { pub b: &B, pub n: Int }
struct Bag<T> { pub items: Array<T>, pub first: Int }
implement B {
	pub fn text(self: &B, k: Int) nothrow -> &String { return &self.s; }
	pub fn same(self: &B, k: Int) nothrow -> &B { return self; }
	pub fn grow(self: &mut B, k: Int) nothrow -> &mut B { self.n = self.n + k; return self; }
	pub fn some(self: &B, k: Int) nothrow -> Optional<&String> { return Optional::Some(&self.s); }
	pub fn text_or(self: &B, k: Int) -> &String { if k > 5 { throw Boom(k = k); } return &self.s; }
}
implement View { pub fn text(self: &View, k: Int) nothrow -> &String { return &self.b.s; } }
implement<T> Bag<T> { pub fn at(self: &Bag<T>, k: Int) nothrow -> &T { return &self.items[k]; } }
implement core.Destructible for B { pub fn destroy(self: B) nothrow -> Void { console.println(f"drop {self.n}"); } }
fn make(n: Int) nothrow -> B { console.println(f"make {n}"); return B(n = n, s = "s" + "t"); }
fn at(i: Int) nothrow -> Int { console.println(f"at {i}"); return i; }
fn hold(r: &String) nothrow -> Held { return Held(r = r); }
fn view(b: &B) nothrow -> View { return View(b = b, n = 1); }
fn bag<T>(x: T) nothrow -> Bag<T> { var items: Array<T> = []; items.push(move x); return Bag(items = move items, first = 0); }
fn in_bag<T>(x: T) nothrow -> Int { val r = bag(move x).at(.first); console.println("after"); val again = r; return 7; }
fn after(r: &String) nothrow -> Void { console.println("after"); console.println(f"{*r}"); }
"""

# case -> (body of a function without a result, what it prints).
CASES: dict[str, tuple[str, str]] = {
	"reference": ("val r = make(3).text(.n); after(r);", "make 3\nafter\nst\ndrop 3\n"),
	"chain": ("val r = make(3).same(.n).same(.n).text(.n); after(r);", "make 3\nafter\nst\ndrop 3\n"),
	"mutable_reference": ('val r = make(3).grow(.n); console.println("after"); console.println(f"{r.n}");', "make 3\nafter\n6\ndrop 6\n"),
	"optional": ("val r = make(3).some(.n); match r { Some(s) => { after(*s); }, default => {} }", "make 3\nafter\nst\ndrop 3\n"),
	"struct": ("val h = hold(make(3).text(.n)); after(h.r);", "make 3\nafter\nst\ndrop 3\n"),
	"receiver_holds_a_reference": ("val r = view(make(3)).text(.n); after(r);", "make 3\nafter\nst\ndrop 3\n"),
	"generic": ('val n = in_bag(make(3)); console.println(f"{n}");', "make 3\nafter\ndrop 3\n7\n"),
	"assigned": ("val q = make(9); var r = q.text(0); r = make(3).text(.n); after(r);", "make 9\nmake 3\nafter\nst\ndrop 3\ndrop 9\n"),
	"loop": ("var i = 0; while i < 2 { val r = make(i).text(.n); after(r); i = i + 1; }", "make 0\nafter\nst\ndrop 0\nmake 1\nafter\nst\ndrop 1\n"),
	"ternary_taken": ("val q = make(9); val r = at(1) > 0 ? make(3).text(.n) : q.text(0); after(r);", "make 9\nat 1\nmake 3\nafter\nst\ndrop 3\ndrop 9\n"),
	"ternary_not_taken": ("val q = make(9); val r = at(1) > 1 ? make(3).text(.n) : q.text(0); after(r);", "make 9\nat 1\nafter\nst\ndrop 9\n"),
	"attempt": ("val q = make(9); val r = try make(3).text_or(.n) catch { q.text(0) }; after(r);", "make 9\nmake 3\nafter\nst\ndrop 3\ndrop 9\n"),
	# A temporary in the value of a `catch` arm or of an `unsafe` expression lives on around it, with or without placeholder.
	"catch_arm_taken": ("val q = make(9); val r = try q.text_or(9) catch { make(3).text(.n) }; after(r);", "make 9\nmake 3\nafter\nst\ndrop 3\ndrop 9\n"),
	"catch_arm_not_taken": ("val q = make(9); val r = try q.text_or(1) catch { make(3).text(.n) }; after(r);", "make 9\nafter\nst\ndrop 9\n"),
	"unsafe_value": ("val r = unsafe { make(3).text(.n) }; after(r);", "make 3\nafter\nst\ndrop 3\n"),
	"catch_arm_in_unsafe": ("val q = make(9); val r = unsafe { try q.text_or(9) catch { make(3).text(.n) } }; after(r);", "make 9\nmake 3\nafter\nst\ndrop 3\ndrop 9\n"),
}

# case -> body.  `ARG` is the argument that is once a number and once a placeholder: the errors are the same.
_REJECTED: dict[str, str] = {
	"returned": "fn returned() nothrow -> &String { return make(3).text(ARG); }",
	"stored_in_longer_lived": "fn stored() nothrow -> Void { val q = make(9); var r = q.text(0); if at(1) > 0 { r = make(3).text(ARG); } after(r); }",
	"value_of_match_arm": "fn arm() nothrow -> Void { val o = Optional<Int>::Some(1); val q = make(9); val r = match o { Some(v) => { make(3).text(ARG) }, default => { q.text(0) } }; after(r); }",
	"local_of_unsafe": "fn local() nothrow -> Void { val r = unsafe { val z = make(3).text(ARG); z }; after(r); }",
	"receiver_borrows_block_local": "fn borrows() nothrow -> Void { val r = unsafe { val b = make(3); view(b).text(ARG) }; after(r); }",
}


def cases_source() -> str:
	"""One program: with N extra arguments it runs case N."""
	functions = [f"fn case_{name}() nothrow -> Void {{ {body} }}" for name, (body, _out) in CASES.items()]
	calls = [f"\tif argv.len == {i + 1} {{ case_{name}(); }}" for i, name in enumerate(CASES)]
	return "\n".join([_PRE, *functions, "pub fn main(argv: Array<String>) nothrow -> Int {", *calls, "\treturn 0;", "}", ""])


def compile_program(source: str, work: Path, *args: str) -> subprocess.CompletedProcess[str]:
	(work / "main.drift").write_text(source, encoding="utf-8")
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe", "--stdlib-root", str(ROOT / "stdlib"), str(work / "main.drift"), "--entry", "main::main", "-o", str(work / "bin"), *args],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


def test_result_borrows_the_receiver(tmp_path: Path) -> None:
	res = compile_program(cases_source(), tmp_path)
	assert res.returncode == 0, f"compile failed: {res.stderr[-3000:]}"
	failed = {}
	for i, (case, (_body, want)) in enumerate(CASES.items()):
		run = subprocess.run([str(tmp_path / "bin"), *["x"] * i], capture_output=True, text=True, timeout=sanitizer_timeout(60))
		if (run.returncode, run.stdout) != (0, want):
			failed[case] = (run.returncode, run.stdout, run.stderr[-500:])
	assert not failed


def test_result_that_outlives_the_receiver_is_rejected(tmp_path: Path) -> None:
	"""One error for each case, the same with a number and with a placeholder as the argument."""
	found = []
	for arg in ("0", ".n"):
		res = compile_program("\n".join([_PRE, *(function.replace("ARG", arg) for function in _REJECTED.values()), "pub fn main() nothrow -> Int { return 0; }", ""]), tmp_path, "--json")
		assert res.returncode == 1 and "Traceback" not in res.stderr, res.stderr[-1500:]
		found.append([(d["line"], d["code"], d["message"]) for d in json.loads(res.stdout)["diagnostics"]])
	explicit, short = found
	first = _PRE.count("\n") + 2
	assert short == explicit
	assert sorted(line for line, _code, _message in short) == [first + i for i in range(len(_REJECTED))]
