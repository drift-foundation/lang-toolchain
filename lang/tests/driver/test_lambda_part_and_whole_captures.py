# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A lambda that uses a value and a part of it, or one value in several ways, takes it once (spec §22.2.1).

`(| | nothrow => { g.items = [1, 2]; return look(g); })()` was rejected with "overlapping lambda captures are not supported
with mutable or move captures", and `c = 3; return get(c);` with "lambda capture uses both shared and mutable access",
although a named function with the same body compiles.  The lambda now captures the widest place that the body uses, in the
mode that its uses need together: by move, else `&mut`, else `&`.  Whether the uses fit together is for the borrow check of the body.

The accepted sites share one compile; a site is a function that returns 0.
`lang/tests/memcheck/test_lambda_part_and_whole_captures.py` runs the same program under Valgrind.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_nested_lambda_captures import build, driftc

if TYPE_CHECKING:
	from lang.tests.driver.conftest import StdlibPackage

_PRE = """module main;
import std.core as core;
struct Res { pub n: Int }
implement core.Destructible for Res { fn destroy(self: Res) nothrow -> Void { } }
struct Owned { pub n: Int, pub s: String }
implement Owned { pub fn m(self: &Owned) nothrow -> Int { return self.n; } }
struct Bag { pub items: Array<Int>, pub n: Int }
struct Deep { pub b: Bag, pub m: Int }
struct Slot<T> { pub v: T, pub n: Int }
struct Pt { pub n: Int, pub m: Int }
implement core.Copy for Pt {}
fn mk() nothrow -> Array<Int> { var a: Array<Int> = []; a.push(1); return move a; }
fn look(g: &Bag) nothrow -> Int { return g.items.len; }
fn get(p: &Int) nothrow -> Int { return *p; }
fn len(p: &Array<Int>) nothrow -> Int { return p.len; }
fn bump(p: &mut Array<Int>) nothrow -> Void { p.push(1); }
fn grow(p: &mut Bag) nothrow -> Void { p.items.push(1); }
fn eat(r: Res) nothrow -> Int { return r.n; }
fn eat_bag(g: Bag) nothrow -> Int { return g.items.len + g.n; }
fn eat_owned(a: Owned) nothrow -> Int { return a.n + a.s.byte_length(); }
fn run(f: core.Callback0<Int>) nothrow -> Int { return f.call(); }
fn generic<T>(v: T, w: T) nothrow -> Int { var s = Slot<type T>(v = move v, n = 1); return (| | nothrow => { s.n = 6; val k = s.n; val z = move s; return k + z.n; })(); }
"""
_VARS = 'val a = Owned(n = 3, s = "ab" + "c"); val d = Res(n = 4); var g = Bag(items = mk(), n = 1); var h = Deep(b = Bag(items = mk(), n = 1), m = 2); var c = 1; '


def _in(body: str) -> str:
	"""`body` in an immediately called lambda."""
	return f"(| | nothrow => {{ {body} }})()"


# site -> (body of the lambda, its value).  Each body is compiled as an immediately called lambda.
_IMMEDIATE: dict[str, tuple[str, int]] = {
	# The body changes a part and uses the whole.
	"part_written_whole_borrowed": ("g.items = [1, 2]; return look(g);", 2),
	"part_updated_whole_borrowed": ("g.n += 1; return look(g) + g.n;", 3),
	"part_borrowed_mut_whole_borrowed": ("bump(g.items); return look(g);", 2),
	"part_borrowed_mut_by_name": ("{ val m = &mut g.items; m.push(1); } val r = &g; return look(r);", 2),
	"element_written_whole_borrowed": ("g.items[0] = 4; return look(g) + g.items[0];", 5),
	"deeper_part": ("h.b.items = [1, 2, 3]; h.m = 7; grow(h.b); return look(h.b) + h.m;", 11),
	"three_levels": ("h.b.n = 5; val k = look(h.b); h = Deep(b = Bag(items = [1, 2], n = 3), m = k); return h.b.n + h.m;", 4),
	# The body changes the whole and uses a part.
	"whole_written_part_read": ("g = Bag(items = [1, 2], n = 9); return g.n;", 9),
	"whole_written_part_borrowed": ("g = Bag(items = [1, 2], n = 9); return len(g.items);", 2),
	"whole_borrowed_mut_part_read": ("{ val m = &mut g; m.items.push(1); } return g.n + g.items.len;", 3),
	# The body moves the whole and uses a part.
	"part_read_whole_moved": ("val q = d.n; return q + eat(move d);", 8),
	"part_borrowed_whole_moved": ("val q = get(d.n); return q + eat(move d);", 8),
	"part_written_whole_moved": ("g.items = [1, 2]; return eat_bag(move g);", 3),
	"part_pushed_whole_moved": ("bump(g.items); return eat_bag(move g);", 3),
	"part_written_whole_returned": ("g.n = 8; val z = move g; return z.n;", 8),
	"whole_moved_then_written": ("val k = eat_bag(move g); g = Bag(items = [1, 2], n = 9); return k + g.n;", 11),
	"whole_moved_on_one_path": ("g.items = [1, 2]; if c == 1 { return look(g); } return eat_bag(move g);", 2),
	"whole_moved_on_one_path_joined": ("var q = a.n; if c == 2 { q += eat_owned(move a); } return q;", 3),
	# The same uses of one place.
	"written_and_borrowed": ("c = 3; return get(c);", 3),
	"borrowed_mut_and_shared": ("bump(g.items); return len(g.items);", 2),
	"borrowed_and_moved": ("val q = look(g); return q + eat_bag(move g);", 3),
	"written_and_moved": ("g = Bag(items = [1, 2], n = 9); return eat_bag(move g);", 11),
	# One of the uses is in a nested lambda.
	"part_written_whole_borrowed_in_nested": ("g.items = [1, 2]; return " + _in("return look(g);") + ";", 2),
	"part_written_in_nested": (_in("g.items = [1, 2];") + "; return look(g);", 2),
	"both_in_nested": ("return " + _in("g.items = [1, 2]; return look(g);") + ";", 2),
	"part_written_whole_moved_in_nested": ("g.n = 7; return " + _in("return eat_bag(move g);") + ";", 8),
	"part_written_whole_moved_in_boxed": ("g.n = 7; return run(| | => eat_bag(move g));", 8),
}
# site -> body of the function, which returns 0.
_ACCEPTED: dict[str, str] = {
	**{site: f"val k = {_in(body)}; return k - {value};" for site, (body, value) in _IMMEDIATE.items()},
	# The enclosing function sees the changes.
	"changes_are_seen_outside": f"val k = {_in('g.items = [1, 2]; g.n = 5; return look(g);')}; return k * 100 + g.items.len * 10 + g.n - 225;",
	"in_a_loop": f"var i = 0; var t = 0; while i < 3 {{ t += {_in('g.items = [1, 2]; g.items.push(i); return look(g) + g.n;')}; i += 1; }} return t - 12;",
	"through_a_reference": f"val p = &mut g; val k = {_in('p.n = 4; bump(p.items); return p.n + look(p);')}; return k * 10 + g.items.len - 62;",
	"replaced_through_a_reference": f"val p = &mut g; val k = {_in('*p = Bag(items = [1, 2, 3], n = 5); return p.n + look(p);')}; return k * 10 + g.items.len - 83;",
	# A boxed lambda takes what it reads by value.
	"boxed_part_read_method_on_whole": "return run(| | => a.n + a.m()) - 6;",
	"boxed_part_read_whole_moved": "return run(| | => { val q = a.n; return q + eat_owned(move a); }) - 9;",
	"boxed_part_pushed_whole_moved": "return run(| | => { g.items.push(3); return eat_bag(move g); }) - 3;",
	"boxed_part_written_whole_moved": "return run(| | => { g.items = [1, 2, 3]; return eat_bag(move g); }) - 4;",
	# A boxed lambda, called before it is dropped, changes a part of a Copy value and reads the whole: it borrows, and so do the lambdas around it.
	"boxed_part_written_copy_read_in_nested": f"var s = Pt(n = 1, m = 1); val k = {_in('return run(| | => { s.n = 2; val q = s; return q.n; });')}; return k * 10 + s.n - 22;",
	"boxed_copy_read_part_written_in_nested": f"var s = Pt(n = 1, m = 1); val k = {_in('return run(| | => { val q = s; s.n = 2; return q.n; });')}; return k * 10 + s.n - 12;",
	"boxed_part_written_copy_read_two_levels": f"var s = Pt(n = 1, m = 1); val k = {_in('return ' + _in('return run(| | => { s.n = 2; val q = s; return q.n; });') + ' + s.n;')}; return k * 10 + s.n - 42;",
	"in_generic_function": 'return generic("a" + "b", "c") - 12;',
}
# site -> (body, the messages of its errors): the borrow and move rules of a named function hold in the body and around it.
_REJECTED: dict[str, tuple[str, list[str]]] = {
	"borrow_live_over_write": (f"return {_in('val r = &g; g = Bag(items = [1, 2], n = 9); return r.n;')};", ["cannot write to 'g' while it is borrowed"]),
	"borrow_live_over_push": (f"return {_in('val r = &g; g.items.push(1); return r.n;')};", ["cannot take mutable borrow while borrow active on 'g'"]),
	"part_borrow_live_over_change": (f"return {_in('val r = &g.items; grow(g); return r.len;')};", ["cannot take mutable borrow while borrow active on 'g'"]),
	"part_borrow_live_over_move": (f"return {_in('val r = &d.n; val q = eat(move d); return q + *r;')};", ["cannot move 'd' while borrowed"]),
	"mut_borrow_live_over_borrow": (f"return {_in('val m = &mut g.items; val q = look(g); m.push(1); return q;')};", ["cannot take shared borrow while mutable borrow active on 'g'"]),
	"part_read_after_move": (f"return {_in('val q = eat_bag(move g); return q + g.n;')};", ["use after move of 'g'"]),
	"borrowed_after_move": (f"return {_in('val q = eat_bag(move g); return q + look(g);')};", ["cannot borrow from moved or uninitialized 'g'"]),
	"borrow_live_over_nested_write": (f"return {_in('val r = &g; ' + _in('g.n = 3;') + '; return r.n;')};", ["cannot take mutable borrow while borrow active on 'g'"]),
	"boxed_part_read_after_move": ("return run(| | => { val q = eat_bag(move g); return q + g.n; });", ["use after move of 'g'"]),
	"moved_for_the_function": (f"val k = {_in('val q = g.n; return q + eat_bag(move g);')}; return k + g.n;", ["use after move of 'g'"]),
	"borrowed_by_the_function": (f"val r = &g.n; val k = {_in('g.items = [1]; return look(g);')}; return k + *r;", ["cannot take mutable borrow while borrow active on 'g'"]),
}


def _source(functions: dict[str, str], main_body: str) -> str:
	return _PRE + "".join(f"fn {site}() nothrow -> Int {{ {_VARS}{body} }}\n" for site, body in functions.items()) + f"pub fn main() nothrow -> Int {{ {main_body} }}\n"


def accepted_source() -> str:
	"""The exit code is the number of the first site with a wrong value."""
	return _source(_ACCEPTED, " ".join(f"if {site}() != 0 {{ return {i}; }}" for i, site in enumerate(_ACCEPTED, 1)) + " return 0;")


def _run(tmp_path: Path) -> int:
	return subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode


_REPRO = """module main;
struct Bag { pub items: Array<Int> }
fn look(g: &Bag) nothrow -> Int { return g.items.len; }
pub fn main() nothrow -> Int {
	var g = Bag(items = [1]);
	return (| | nothrow => { g.items = [1, 2]; return look(g); })();
}
"""


def test_reported_program(tmp_path: Path) -> None:
	rc, _, output = build(tmp_path, _REPRO)
	assert rc == 0, output[:3000]
	assert _run(tmp_path) == 2


def test_a_value_and_its_parts_are_one_capture(tmp_path: Path) -> None:
	rc, _, output = build(tmp_path, accepted_source())
	assert rc == 0, output[:3000]
	code = _run(tmp_path)
	assert code == 0, f"wrong value from {[*_ACCEPTED][code - 1] if 0 < code <= len(_ACCEPTED) else code}"


def test_the_body_follows_the_move_and_borrow_rules(tmp_path: Path) -> None:
	source = _source({site: body for site, (body, _) in _REJECTED.items()}, "return 0;")
	first = source[:source.index("fn " + next(iter(_REJECTED)))].count("\n") + 1
	rc, errors, output = build(tmp_path, source)
	assert rc != 0
	found: dict[str, list[str]] = {site: [] for site in _REJECTED}
	for d in errors:
		assert d["line"] is not None, d
		found[[*_REJECTED][d["line"] - first]].append(d["message"])
	assert found == {site: messages for site, (_, messages) in _REJECTED.items()}, output[:3000]


def test_an_unsupported_capture_is_reported_where_it_is_used(tmp_path: Path) -> None:
	"""A boxed lambda cannot take a part of a value by move.  The error had no file and no line."""
	source = _source({"site": "\n\treturn run(| | => {\n\t\tval k = 1;\n\t\tg.items.push(3);\n\t\treturn g.items.len + g.n;\n\t});\n"}, "return 0;")
	rc, errors, output = build(tmp_path, source)
	assert rc != 0
	where = source[:source.index("g.items.push(3)")]
	assert [(d["message"], d["line"], d["column"]) for d in errors] == [("lambda move captures of projections are not supported yet", where.count("\n") + 1, len(where) - where.rindex("\n"))], output[:3000]


_LIB = """module klib;
export { Bag, plain, generic, taken };
pub struct Bag { pub items: Array<Int>, pub n: Int }
struct Slot<T> { pub v: T, pub n: Int }
fn look(g: &Bag) nothrow -> Int { return g.items.len; }
fn eat(g: Bag) nothrow -> Int { return g.items.len + g.n; }
pub fn plain() nothrow -> Int { var g = Bag(items = [1], n = 1); return (| | nothrow => { g.items = [1, 2]; val r = &g; return look(r); })(); }
pub fn generic<T>(v: T, w: T) nothrow -> Int { var s = Slot<type T>(v = move v, n = 1); return (| | nothrow => { s.n = 6; s.v = move w; val r = &s; val k = r.n; val z = move s; return k + z.n; })(); }
pub fn taken<T>(v: T) nothrow -> Int { var g = Bag(items = [1], n = 1); return (| | nothrow => { val q = &g.n; val k = *q; g.n = 5; return k + eat(move g); })(); }
"""
_APP = """module main;
import klib;
pub fn main() nothrow -> Int { return klib.plain() * 100 + klib.generic("a" + "b", "c") + klib.taken(1); }
"""


def test_a_package_is_emitted_and_used(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	"""Package emission discovers captures before type checking too, and rejected a borrow of a value next to a change of it."""
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	lib, pkg, app = tmp_path / "lib" / "klib.drift", tmp_path / "pkgs" / "klib.dmp", tmp_path / "app" / "main.drift"
	for p in (lib, pkg, app):
		p.parent.mkdir()
	lib.write_text(_LIB, encoding="utf-8")
	app.write_text(_APP, encoding="utf-8")
	emit = ["--dev", "-M", str(lib.parent), str(lib), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev"]
	rc, _, output = driftc(*emit)
	assert rc == 0, output[:3000]
	rc, _, output = driftc("--dev", "-M", str(app.parent), str(app), *std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent), "--entry", "main::main", "-o", str(tmp_path / "bin"))
	assert rc == 0, output[:3000]
	assert _run(tmp_path) == 219
	pkg.unlink()
	lib.write_text(_LIB.replace("val r = &g; return look(r);", "val r = &g; g.n = 2; return look(r);"), encoding="utf-8")
	rc, errors, output = driftc(*emit)
	assert rc != 0 and not pkg.exists()
	assert [(d["message"], d["line"]) for d in errors] == [("cannot write to 'g' while it is borrowed", 7)], output[:3000]
