# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""LANGUAGE_BUG carrier: the receiver placeholder (`.foo`, `.foo(...)`, spec §2.x) was parsed and never lowered.

`xs.push(.len)` ended in a Python traceback (`NotImplementedError: No HIR lowering for expr type Placeholder`), and
`xs.push(.remove(0))` in another one (`ValueError: Unexpected postfix child: leading_suffix`).

`R.method(.a(), .b)` means `R.method(R.a(), R.b)` with `R` evaluated once.  Each case is a function body and what it
prints; `make` and `at` print when they are called, so a receiver evaluated twice shows.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
import std.console as console;
import std.text as text;
import std.concurrent as conc;
import lib as lib;
use trait Ix;
trait Ix { fn back(self: &Self, k: Int) nothrow -> Int; fn first_plus(self: &mut Self, k: Int) nothrow -> Void; }
implement Ix for Array<Int> {
	fn back(self: &Array<Int>, k: Int) nothrow -> Int { return self.len - k; }
	fn first_plus(self: &mut Array<Int>, k: Int) nothrow -> Void { self[0] = self[0] + k; }
}
pub error Boom { k: Int }
struct G { pub items: Array<Int> }
struct B { pub n: Int, pub s: String }
implement B {
	pub fn size(self: &B) nothrow -> Int { return self.n; }
	pub fn add(self: &B, k: Int) nothrow -> Int { return self.n * 10 + k; }
	pub fn two(self: &B, j: Int, k: Int) nothrow -> Int { return self.n * 100 + j * 10 + k; }
	pub fn grow(self: &mut B, k: Int) nothrow -> Int { self.n = self.n + k; return self.n; }
	pub fn join(self: &B, s: String) nothrow -> String { return self.s + s; }
	pub fn text(self: &B, k: Int) nothrow -> &String { return &self.s; }
	pub fn next(self: &B, k: Int) nothrow -> B { return make(self.n + k); }
	pub fn some(self: &B, k: Int) nothrow -> Optional<Int> { return Optional::Some(k); }
	pub fn apply(self: &B, f: core.Callback1<Int, Int>) nothrow -> Int { return f.call(1); }
	pub fn pair(self: &B, p: lib.Pair) nothrow -> Int { return p.a * 10 + p.b; }
	pub fn count(self: &B, xs: Array<Int>) nothrow -> Int { return xs.len; }
	pub fn done(self: &B, k: Int) nothrow -> Void { console.println(f"done {k}"); }
}
implement core.Destructible for B { pub fn destroy(self: B) nothrow -> Void { console.println(f"drop {self.n}"); } }
fn make(n: Int) nothrow -> B { console.println(f"make {n}"); return B(n = n, s = "s" + "t"); }
fn at(i: Int) nothrow -> Int { console.println(f"at {i}"); return i; }
fn id(i: Int) nothrow -> Int { return i; }
fn boom(i: Int) -> Int { if i > 0 { throw Boom(k = i); } return i; }
fn last_of<T>(xs: &Array<T>) nothrow -> Int { return match xs.get(.len - 1) { Some(v) => { xs.len }, default => { -1 } }; }
fn groups() nothrow -> Array<G> { var gs: Array<G> = []; gs.push(G(items = [0, 1, 2])); gs.push(G(items = [1, 0, 4])); return move gs; }
fn ints() nothrow -> Array<Int> { console.println("ints"); return [4, 5, 6]; }
fn via_ref(g: &mut G) nothrow -> Void { g.items.push(.len); }
fn inner(b: &B) -> Int { return make(4).add(boom(.n)); }
fn show(xs: &Array<Int>) nothrow -> Void { for x in xs { console.println(f"{*x}"); } }
"""

_LIB = """module lib;
export { twice, Pair };
pub struct Pair { pub a: Int, pub b: Int }
pub fn twice(i: Int) nothrow -> Int { return i * 2; }
"""

# case -> (body of a function without a result, what it prints).
CASES: dict[str, tuple[str, str]] = {
	# The receiver is a variable or a part of one: that place itself, never a copy.
	"array_len": ("var xs = [7, 8]; xs.push(.len); xs.push(.len); show(xs);", "7\n8\n2\n3\n"),
	"array_mutated_by_argument": ("var xs = [1, 2, 3]; xs.push(.remove(0)); show(xs);", "2\n3\n1\n"),
	"string_last_byte": ('val s = "abc"; val c = match s.byte_at(.byte_length() - 1) { Ok(b) => { cast<Int>(b) }, default => { -1 } }; console.println(f"{c}");', "99\n"),
	"field_and_method": ('val b = make(3); val r = b.two(.n, .size()); console.println(f"{r}");', "make 3\n333\ndrop 3\n"),
	"mutated_receiver": ('var b = make(3); val r = b.grow(.n); console.println(f"{r} {b.n}");', "make 3\n6 6\ndrop 6\n"),
	"through_reference": ("var g = G(items = [5]); via_ref(g); show(g.items);", "5\n1\n"),
	"explicit_dereference": ('val b = make(3); val r = &b; val x = (*r).add(.n); console.println(f"{x}");', "make 3\n33\ndrop 3\n"),
	"index_of_receiver_once": ("var gs = groups(); gs[at(1)].items.push(.len); show(gs[1].items);", "at 1\n1\n0\n4\n3\n"),
	# Any other receiver: evaluated once, and it lives as long as without the placeholder.
	"call_receiver": ('val r = make(3).add(.n); console.println(f"{r}");', "make 3\n33\ndrop 3\n"),
	"call_receiver_mutated": ('val r = make(3).grow(.n); console.println(f"{r}");', "make 3\n6\ndrop 6\n"),
	"call_receiver_borrowed_result": ('val r = make(3).text(.n); console.println("after"); console.println(f"{*r}");', "make 3\nafter\nst\ndrop 3\n"),
	"call_receiver_owned_result": ('val r = make(3).join(copy .s); val q = make(4).join(.s); console.println(f"{r} {q}");', "make 3\nmake 4\nstst stst\ndrop 4\ndrop 3\n"),
	"call_receiver_discarded": ('make(3).add(.n); make(4).done(.n); console.println("after");', "make 3\nmake 4\ndone 4\nafter\ndrop 4\ndrop 3\n"),
	"call_receiver_in_loop": ('var i = 0; while make(3).add(.n) > i { i = i + 30; }', "make 3\ndrop 3\nmake 3\ndrop 3\nmake 3\ndrop 3\n"),
	"call_receiver_throws": ('val b = make(1); val r = try inner(b) catch { -1 }; console.println(f"{r}");', "make 1\nmake 4\ndrop 4\n-1\ndrop 1\n"),
	"literal_receiver": ('val r = [1, 2, 3].back(.len); console.println(f"{r}");', "0\n"),
	"chain": ('val r = make(1).next(.n).next(.size()).add(.n); console.println(f"{r}");', "make 1\nmake 2\nmake 4\n44\ndrop 4\ndrop 2\ndrop 1\n"),
	"match_scrutinee": ('match make(3).some(.n) { Some(v) => { console.println(f"{v}"); }, default => {} }', "make 3\n3\ndrop 3\n"),
	"evaluation_order": ('val r = at(1) + make(2).two(at(3), .n) + at(4); console.println(f"{r}");', "at 1\nmake 2\nat 3\nat 4\n237\ndrop 2\n"),
	# Where the placeholder stands in the argument.
	"in_operators": ('val b = make(3); val r = b.add(.n > 2 ? -(.n) : 7); console.println(f"{r}");', "make 3\n27\ndrop 3\n"),
	"in_function_arguments": ('val b = make(3); val r = b.two(id(.n), lib.twice(.n)); console.println(f"{r}");', "make 3\n336\ndrop 3\n"),
	"in_literals": ('val b = make(3); val r = b.count([.n, .n, 1]); val q = b.pair(lib.Pair(a = .n, b = 1)); console.println(f"{r} {q}");', "make 3\n3 31\ndrop 3\n"),
	"in_generic_function": ('val r = last_of([1, 2, 3]); val q = last_of([true]); console.println(f"{r} {q}");', "3 1\n"),
	"in_catch_arm": ('val b = make(3); val r = b.add(try boom(1) catch { .n }); console.println(f"{r}");', "make 3\n33\ndrop 3\n"),
	"in_lambda": ('val b = make(3); val r = b.apply(|k| => k + .n); console.println(f"{r}"); val q = make(4).apply(|k| => k + .n); console.println(f"{q}");', "make 3\n4\nmake 4\n5\ndrop 4\ndrop 3\n"),
	# The innermost receiver is meant.
	"nested_receivers": ('val a = make(1); val r = a.two(.n, make(2).add(.n) + .n); console.println(f"{r}");', "make 1\nmake 2\n133\ndrop 2\ndrop 1\n"),
	"receiver_is_placeholder": ('val a = make(1); val r = a.add(.next(.n).add(.n)); console.println(f"{r}");', "make 1\nmake 2\n32\ndrop 2\ndrop 1\n"),
	# A variable of the argument has the name of the receiver.
	"hidden_by_lambda_parameter": ('val b = make(3); val r = b.apply(|b| => b + .add(0)); console.println(f"{r}");', "make 3\n31\ndrop 3\n"),
	"hidden_by_match_binder": ('var xs = [1, 2]; xs.push(match xs.get(0) { Some(xs) => { *xs + .len }, default => { 0 } }); show(xs);', "1\n2\n3\n"),
	"hidden_by_catch_binder": ('val b = make(3); val r = b.add(try boom(1) catch b { .n }); console.println(f"{r}");', "make 3\n33\ndrop 3\n"),
	"hidden_by_local": ('val a = make(3); val r = a.apply(|k| => { val a = 1; return a * 10 + .n + k; }); console.println(f"{r}");', "make 3\n14\ndrop 3\n"),
	# `R[.len]` is `R[R.len]`.
	"index_read": ('val xs = [7, 8, 9]; val gs = groups(); console.println(f"{xs[.back(1)]} {gs[at(1)].items[.back(1)]} {ints()[.back(2)]}");', "at 1\nints\n9 4 5\n"),
	"index_written": ("var gs = groups(); gs[at(1)].items[.back(1)] = 9; gs[at(1)].items[.back(1)] += 1; show(gs[1].items);", "at 1\nat 1\n1\n0\n10\n"),
	"index_borrowed": ('var gs = groups(); val r = &gs[at(1)].items[.back(.len)]; console.println(f"{*r}");', "at 1\n1\n"),
	"index_in_argument": ('val b = make(3); val xs = [7, 8]; val r = b.two(xs[.back(1)], .n); console.println(f"{r}");', "make 3\n383\ndrop 3\n"),
}
ALL_CASES = list(CASES)


def cases_source() -> str:
	"""One program: with N extra arguments it runs case N."""
	functions = [f"fn case_{name}() nothrow -> Void {{ {body} }}" for name, (body, _out) in CASES.items()]
	calls = [f"\tif argv.len == {i + 1} {{ case_{name}(); }}" for i, name in enumerate(ALL_CASES)]
	return "\n".join([_PRE, *functions, "pub fn main(argv: Array<String>) nothrow -> Int {", *calls, "\treturn 0;", "}", ""])


def compile_program(source: str, work: Path, *args: str) -> subprocess.CompletedProcess[str]:
	(work / "main.drift").write_text(source, encoding="utf-8")
	(work / "lib.drift").write_text(_LIB, encoding="utf-8")
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), "-M", str(work), str(work / "main.drift"), str(work / "lib.drift"), "--entry", "main::main", "-o", str(work / "bin"), *args],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


def test_placeholder_is_the_receiver(tmp_path: Path) -> None:
	res = compile_program(cases_source(), tmp_path)
	assert res.returncode == 0, f"compile failed: {res.stderr[-3000:]}"
	failed = {}
	for i, case in enumerate(ALL_CASES):
		run = subprocess.run([str(tmp_path / "bin"), *["x"] * i], capture_output=True, text=True, timeout=sanitizer_timeout(60))
		if (run.returncode, run.stdout) != (0, CASES[case][1]):
			failed[case] = (run.returncode, run.stdout, run.stderr[-500:])
	assert not failed


_NO_RECEIVER = "a leading-dot expression has no receiver here"
_NOT_WHOLE_INDEX = "must be the whole index"

# case -> (statement, column of the error, code, part of the message).
_MISPLACED: dict[str, tuple[str, int, str]] = {
	"alone": ("val x = .n;", 9, _NO_RECEIVER),
	"function_argument": ("val x = id(.n);", 12, _NO_RECEIVER),
	"module_function_argument": ("val x = lib.twice(.n);", 19, _NO_RECEIVER),
	"after_the_call": ("val x = b.add(1) + .n;", 20, _NO_RECEIVER),
	"part_of_index": ("val x = xs[.len - 1];", 12, _NOT_WHOLE_INDEX),
	"part_of_index_in_argument": ("val x = b.add(xs[id(.n)]);", 21, _NOT_WHOLE_INDEX),
}


def _diagnostics(tmp_path: Path, statements: list[str]) -> tuple[int, list[dict]]:
	res = compile_program("\n".join([_PRE, "pub fn main() nothrow -> Int {", "val b = make(1); val xs = [1, 2];", *statements, "return 0; }", ""]), tmp_path, "--json")
	assert "Traceback" not in res.stderr, res.stderr[-1500:]
	return res.returncode, json.loads(res.stdout)["diagnostics"]


def test_misplaced_placeholder_is_rejected(tmp_path: Path) -> None:
	rc, diags = _diagnostics(tmp_path, [statement for statement, _col, _msg in _MISPLACED.values()])
	assert rc == 1
	first = _PRE.count("\n") + 4
	assert [(d["line"], d["column"], d["code"]) for d in diags] == [(first + i, col, "E_LEADING_DOT_NO_RECEIVER") for i, (_s, col, _m) in enumerate(_MISPLACED.values())]
	for diag, (_statement, _col, message) in zip(diags, _MISPLACED.values()):
		assert message in diag["message"]


@pytest.mark.parametrize(
	"explicit,short",
	[
		("b.add(b.nope());", "b.add(.nope());"),
		("var m = make(2); m.grow(m.grow(1));", "var m = make(2); m.grow(.grow(1));"),
	],
	ids=["unknown_method", "conflicting_borrow"],
)
def test_placeholder_is_rejected_like_the_receiver_written_out(tmp_path: Path, explicit: str, short: str) -> None:
	(rc, want), (rc_short, got) = _diagnostics(tmp_path, [explicit]), _diagnostics(tmp_path, [short])
	assert rc == rc_short == 1 and want
	assert [(d["code"], d["message"]) for d in got] == [(d["code"], d["message"]) for d in want]


def test_hidden_receiver_is_not_named_in_errors(tmp_path: Path) -> None:
	(tmp_path / "eat").mkdir()
	source = 'module main;\nstruct E { pub n: Int, pub s: String }\nimplement E { pub fn eat(self: E, k: Int) nothrow -> Int { return k; } }\nfn mk() nothrow -> E { return E(n = 1, s = "a"); }\npub fn main() nothrow -> Int { return mk().eat(.n); }\n'
	res = compile_program(source, tmp_path / "eat")
	assert res.returncode == 1 and "use after move of 'the receiver'" in res.stderr and "__recv" not in res.stderr, res.stderr[-1500:]


def test_generic_body_from_a_package(tmp_path: Path) -> None:
	"""The consumer decodes and instantiates bodies that contain the lowered form."""
	from lang.tests.driver.pkg_test_helpers import publish_v1_pkg
	lib_dir = tmp_path / "plib"
	lib_dir.mkdir()
	(lib_dir / "plib.drift").write_text("""module plib;
export { Bag, bag, tail };
pub struct Bag<T> { pub items: Array<T>, pub n: Int }
implement<T> Bag<T> { pub fn plus(self: &Bag<T>, k: Int) nothrow -> Int { return self.items.len * 10 + k; } }
pub fn bag<T>(xs: Array<T>) nothrow -> Bag<T> { return Bag(items = move xs, n = 7); }
pub fn tail<T>(xs: Array<T>) nothrow -> Int { return bag(move xs).plus(.n); }
""", encoding="utf-8")
	publish_v1_pkg(lib_dir=lib_dir, src_files=[lib_dir / "plib.drift"], package_id="plib", package_version="1.0.0", dest_pkg_root=tmp_path / "pkgs", dest_trust_path=tmp_path / "trust.json", stdlib_root_override=ROOT / "stdlib")
	main = tmp_path / "main.drift"
	main.write_text("module main;\nimport plib as p;\npub fn main() nothrow -> Int { return p.tail([1, 2, 3]) + p.tail([true]); }\n", encoding="utf-8")
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), "--package-root", str(tmp_path / "pkgs"), "--dep", "plib@1.0.0", "--trust-store", str(tmp_path / "trust.json"), str(main), "--entry", "main::main", "-o", str(tmp_path / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert res.returncode == 0, res.stderr[-2000:]
	assert subprocess.run([str(tmp_path / "bin")], timeout=sanitizer_timeout(30)).returncode == 37 + 17
