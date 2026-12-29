# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""What a nested lambda captures is a use in the lambda around it (spec §22.2).

`(| | nothrow => { return (| | nothrow => { return get(d); })(); })()` was rejected with "cannot borrow from moved or
uninitialized 'd'" (other uses with "unknown name"): capture discovery stopped at a nested lambda.  When the outer body read a variable and only the nested lambda changed it, the outer
lambda captured `&x` instead of `&mut x`.  Now a borrow made by the nested lambda is a read or a mutation in the outer one,
and a move is a move.

The accepted sites share one compile; a site is a function that returns 0.  `lang/tests/memcheck/test_nested_lambda_captures.py`
runs the same program under Valgrind.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

if TYPE_CHECKING:
	from lang.tests.driver.conftest import StdlibPackage

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
struct Res { pub n: Int }
implement core.Destructible for Res { fn destroy(self: Res) nothrow -> Void { } }
struct Owned { pub n: Int, pub s: String }
struct Bag { pub items: Array<Int> }
pub error Odd { n: Int }
fn mk() nothrow -> Array<Int> { var a: Array<Int> = []; a.push(1); return move a; }
fn res(n: Int) nothrow -> Res { return Res(n = n); }
fn get(p: &Int) nothrow -> Int { return *p; }
fn len(p: &Array<Int>) nothrow -> Int { return p.len; }
fn bump(p: &mut Array<Int>) nothrow -> Void { p.push(1); }
fn eat(r: Res) nothrow -> Int { return r.n; }
fn eat_all(a: Array<Int>) nothrow -> Int { return a.len; }
fn some(n: Int) nothrow -> Optional<Int> { return Optional::Some(n); }
fn odd(n: Int) -> Int { if n == 1 { throw Odd(n = n); } return n; }
fn run(f: core.Callback0<Int>) nothrow -> Int { return f.call(); }
fn twice<T>(v: T) nothrow -> T require T is core.Copy { return (| | nothrow => { return (| | nothrow => v)(); })(); }
"""

_VARS = 'val b = 5; val t = 7; val a = Owned(n = 3, s = "abc"); val s = "ab" + "cd"; val d = res(4); var c = 1; var xs = mk(); var ys = mk(); '


def _in(body: str, head: str = "| | nothrow") -> str:
	"""`body` in an immediately called lambda."""
	return f"({head} => {{ {body} }})()"


def _ret(body: str, head: str = "| | nothrow") -> str:
	return f"return {_in(body, head)};"


# site -> body.  The outer lambda uses the captured names only where the site says.
_ACCEPTED: dict[str, str] = {
	"borrowed_argument": f"val k = {_in(_ret('return get(b);'))}; return k - 5;",
	"read": f"val k = {_in(_ret('return b;'))}; return k - 5;",
	"read_field": f"val k = {_in(_ret('return a.n;'))}; return k - 3;",
	"three_deep": f"val k = {_in(_ret(_ret('return b;')))}; return k - 5;",
	"push": f"{_in(_in('ys.push(9);') + ';')}; return ys.len - 2;",
	"push_three_deep": f"{_in(_in(_in('ys.push(9);') + ';') + ';')}; return ys.len - 2;",
	"write": f"{_in(_in('c = 8;') + ';')}; return c - 8;",
	"write_element": f"{_in(_in('ys[0] = 8;') + ';')}; return ys[0] - 8;",
	"push_to_field": f"var g = Bag(items = mk()); {_in(_in('g.items.push(8);') + ';')}; return g.items[1] - 8;",
	"push_in_for": f"{_in(_in('for x in xs { ys.push(*x + b); }') + ';')}; return ys[1] - 6;",
	"moves": f"val k = {_in(_ret('return eat(move d);'))}; return k - 4;",
	"move_array_three_deep": f"val k = {_in(_ret(_ret('return eat_all(move ys);')))}; return k - 1;",
	"match_consumes": f"val o: Optional<Res> = Optional::Some(res(4)); val k = {_in(_ret('return match o { Some(r) => { eat(move r) }, None => { 0 } };'))}; return k - 4;",
	# The outer body reads what only the nested lambda changes: captured `&mut`.
	"outer_reads_after_push": f"val k = {_in(_in('ys.push(9);') + '; return ys.len;')}; return k - 2;",
	"outer_borrows_after_push": f"val k = {_in(_in('ys.push(9);') + '; return len(ys);')}; return k - 2;",
	"outer_reads_after_write": f"val k = {_in(_in('c = 8;') + '; return c + 1;')}; return k - 9;",
	"outer_reads_after_field_push": f"var g = Bag(items = mk()); val k = {_in(_in('g.items.push(8);') + '; return g.items.len;')}; return k - 2;",
	"outer_reads_reference_after_push": f"val p = &mut ys; val k = {_in(_in('p.push(9);') + '; return p.len;')}; return k - 2;",
	"reference_passed_on": f"val p = &mut ys; {_in(_in('bump(p); bump(p);') + ';')}; return ys.len - 3;",
	"still_usable_after_a_borrow": f"val k = {_in(_ret('return d.n;'))}; return k - eat(move d);",
	# A boxed lambda takes what it reads by value.
	"boxed_in_immediate": f"val k = {_in('return run(| | => b);')}; return k - 5;",
	"boxed_reads_field": f"val k = {_in('return run(| | => a.n);')}; return k - 3;",
	"boxed_takes_string": f"val k = {_in('return run(| | => { val u = s; return u.byte_length(); });')}; return k - 4;",
	"boxed_pushes": f"val k = {_in('return run(| | => { ys.push(9); return ys.len; });')}; return k - 2;",
	"boxed_returned": f"val f = {_in('return core.callback0(| | => ys.len + b);')}; return f.call() - 6;",
	"boxed_in_boxed": "return run(| | => { return run(| | => b); }) - 5;",
	"immediate_in_boxed": f"return run(| | => {_in('return b + t;')}) - 12;",
	"immediate_moves_in_boxed": f"return run(| | => {{ {_ret('return eat(move d);')} }}) - 4;",
	# The outer body moves or replaces the whole of what a nested lambda uses a part of: the outer capture covers the part.
	"part_read_then_whole_moved": f"val k = {_in('val q = ' + _in('return d.n;') + '; return q + eat(move d);')}; return k - 8;",
	"part_read_then_whole_returned": f"val r = {_in('val q = ' + _in('return a.n;') + '; return move a;')}; return r.n - 3;",
	"whole_assigned_then_part_pushed": f"var g = Bag(items = mk()); {_in('g = Bag(items = mk()); ' + _in('g.items.push(8);') + ';')}; return g.items.len - 2;",
	"whole_assigned_then_part_read": f"var g = Bag(items = mk()); val k = {_in('g = Bag(items = mk()); return ' + _in('return g.items.len;') + ';')}; return k - 1;",
	"part_read_and_whole_moved_by_two_nested": f"val k = {_in('val q = ' + _in('return d.n;') + '; return q + ' + _in('return eat(move d);') + ';')}; return k - 8;",
	"part_read_three_deep_then_whole_moved": f"val k = {_in('val q = ' + _in(_ret('return d.n;')) + '; return q + eat(move d);')}; return k - 8;",
	# A captured value is changed in place and then moved: one value, released once.
	"push_then_boxed_read": f"val k = {_in('ys.push(3); return run(| | => ys.len);')}; return k - 2;",
	"nested_push_then_boxed_read": f"val k = {_in(_in('ys.push(3);') + '; return run(| | => ys.len);')}; return k - 2;",
	"nested_push_then_nested_move": f"val k = {_in(_in('ys.push(3);') + '; ' + _ret('return eat_all(move ys);'))}; return k - 2;",
	"push_and_move_in_nested": f"val k = {_in(_ret('ys.push(3); return eat_all(move ys);'))}; return k - 2;",
	"push_and_move_in_one_lambda": f"val k = {_in('ys.push(3); return eat_all(move ys);')}; return k - 2;",
	"push_and_move_with_list": f"val k = {_in('ys.push(3); return eat_all(move ys);', '| | captures(move ys) nothrow')}; return k - 2;",
	"push_and_move_in_boxed": "return run(| | => { ys.push(3); return eat_all(move ys); }) - 2;",
	"field_push_then_move": f"var g = Bag(items = mk()); val r = {_in('g.items.push(3); return move g;', '| | captures(move g) nothrow')}; return r.items.len - 2;",
	"assign_then_move": f"val k = {_in('ys = [1, 2, 3]; return eat_all(move ys);', '| | captures(move ys) nothrow')}; return k - 3;",
	# A value captured by move or copy that the body does not move out is released with the body (seen by the Valgrind lane).
	"kept_array": f"val k = {_in('return ys.len;', '| | captures(move ys) nothrow')}; return k - 1;",
	"kept_string": f"val k = {_in('return s.byte_length();', '| | captures(move s) nothrow')}; return k - 4;",
	"kept_string_copy": f"val k = {_in('return s.byte_length();', '| | captures(copy s) nothrow')}; return k + s.byte_length() - 8;",
	"kept_field_with_string": f"val k = {_in('return a.s.byte_length();', '| | captures(move a) nothrow')}; return k - 3;",
	"moved_on_one_path": f"val k = {_in('if b == 5 { return 0; } return eat_all(move ys);')}; return k;",
	"moved_on_one_path_in_nested": f"val k = {_in(_ret('if b == 5 { return 0; } return eat_all(move ys);'))}; return k;",
	"assign_to_a_copy": f"val k = {_in('c = 8; return c;', '| | captures(copy c) nothrow')}; return k + c - 9;",
	# A `captures(..)` list of the nested or the outer lambda.
	"nested_list_copy": f"val k = {_in(_ret('return b;', '| | captures(copy b) nothrow'))}; return k - 5;",
	"nested_list_ref": f"val k = {_in(_ret('return get(b);', '| | captures(&b) nothrow'))}; return k - 5;",
	"nested_list_ref_mut": f"{_in(_in('ys.push(9);', '| | captures(&mut ys) nothrow') + ';')}; return ys.len - 2;",
	"nested_list_move": f"val k = {_in(_ret('return eat(move d);', '| | captures(move d) nothrow'))}; return k - 4;",
	"nested_list_share": f"val r = core.arc<type Int>(3); val k = {_in(_ret('return *r.get();', '| | captures(share r) nothrow'))}; return k - *r.get();",
	"outer_list": f"{_in(_in('ys.push(b);') + ';', '| | captures(&mut ys, copy b) nothrow')}; return ys[1] - 5;",
	# A name of one of the two lambdas is not a capture of the outer one.
	"nested_parameter_shadows": "return (| | nothrow => { return (|b: Int| nothrow => b)(6); })() - 6;",
	"outer_local": f"val k = {_in('val z = 6; ' + _ret('return z + b;'))}; return k - 11;",
	"outer_parameter": f"return (|z: Int| nothrow => {{ {_ret('return z + b;')} }})(2) - 7;",
	"outer_match_binder": f"val k = {_in('return match some(4) { Some(v) => { ' + _in('return v + b;') + ' }, None => { 0 } };')}; return k - 9;",
	"outer_for_binder": f"val k = {_in('var r = 0; for x in [1, 2] { r += ' + _in('return *x + b;') + '; } return r;')}; return k - 13;",
	# The nested lambda is part of a larger node of the outer body.
	"in_f_string": f"val k = {_in('val u = f' + chr(34) + '{(| | nothrow => b)()}' + chr(34) + '; return u.byte_length();')}; return k - 1;",
	"in_f_string_with_outer_list": f"val k = {_in('val u = f' + chr(34) + '{(| | nothrow => b)()}' + chr(34) + '; return u.byte_length();', '| | captures(copy b) nothrow')}; return k - 1;",
	"in_try_arm": f"val k = {_in('return try odd(1) catch { (| | nothrow => b)() };')}; return k - 5;",
	"in_try_arm_with_outer_list": f"val k = {_in('return try odd(1) catch { (| | nothrow => b)() };', '| | captures(copy b) nothrow')}; return k - 5;",
	"in_assertion": f"return {_in('assert((| | nothrow => b)() == 5); return 0;')};",
	"in_index": f"val z = 0; return {_in('return xs[(| | nothrow => z)()];')} - 1;",
	"in_constructor_argument": f"val k = {_in('val q = Res(n = (| | nothrow => b)()); return q.n;')}; return k - 5;",
	"in_thrown_error": "val k = try (| | => { if b == 5 { throw Odd(n = (| | nothrow => b)()); } return 0; })() catch Odd(e) { e.n } catch { 0 }; return k - 5;",
	"in_generic_function": "return twice(5) + twice(6) - 11;",
}

# site -> (body, the messages of its errors)
_REJECTED: dict[str, tuple[str, list[str]]] = {
	"moved_by_nested_lambda": (f"val k = {_in(_ret('return eat(move d);'))}; return eat(move d);", ["use after move of 'd'"]),
	"moved_by_boxed_nested_lambda": (f"val k = {_in('return run(| | => ys.len);')}; return ys.len;", ["use after move of 'ys'"]),
	"part_read_after_the_whole_moved": (f"val k = {_in('val q = eat(move d); return q + ' + _in('return d.n;') + ';')}; return k;", ["cannot borrow from moved or uninitialized 'd'"]),
	"moved_before": (f"val e = move d; {_ret(_ret('return d.n;'))}", ["cannot borrow from moved or uninitialized 'd'"]),
	"borrowed_across_push": (f"val r = &ys[0]; {_in(_in('ys.push(9);') + ';')}; return *r;", ["cannot take mutable borrow while borrow active on 'ys'"]),
}
# site -> (body, the message)
_NOT_LISTED = "value used in closure body is not listed in captures(...)"
_LISTS: dict[str, tuple[str, str]] = {
	"outer_list_omits_a_read": (_ret(_ret("return b + t;"), "| | captures(copy b) nothrow"), _NOT_LISTED),
	"outer_list_omits_a_listed_capture": (_ret(_ret("return t;", "| | captures(copy t) nothrow"), "| | captures(copy b) nothrow"), _NOT_LISTED),
	"outer_list_shares_what_is_pushed_to": (f"{_in(_in('ys.push(9);') + ';', '| | captures(&ys) nothrow')}; return 0;", "capture 'ys' is shared; capture &mut ys to mutate"),
}


def _source(functions: dict[str, str], main_body: str) -> str:
	return _PRE + "".join(f"fn {site}() nothrow -> Int {{ {_VARS}{body} }}\n" for site, body in functions.items()) + f"pub fn main() nothrow -> Int {{ {main_body} }}\n"


def accepted_source() -> str:
	"""The exit code is the number of the first site with a wrong value."""
	return _source(_ACCEPTED, " ".join(f"if {site}() != 0 {{ return {i}; }}" for i, site in enumerate(_ACCEPTED, 1)) + " return 0;")


def driftc(*args: str) -> tuple[int, list[dict], str]:
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *args, "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(400))
	diags = json.loads(cp.stdout)["diagnostics"] if cp.stdout.strip().startswith("{") else []
	return cp.returncode, [d for d in diags if d["severity"] == "error"], cp.stdout + cp.stderr


def build(tmp_path: Path, source: str) -> tuple[int, list[dict], str]:
	"""Compile `source` to `tmp_path / "bin"`."""
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	return driftc("--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(tmp_path / "bin"))


def _run(tmp_path: Path) -> int:
	return subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode


_REPRO = """module main;
fn get(p: &Int) nothrow -> Int { return *p; }
pub fn main() nothrow -> Int {
	val d = 3;
	return (| | nothrow => { return (| | nothrow => { return get(d); })(); })();
}
"""
_REPRO_READ_AND_PUSH = """module main;
fn f(p: &mut Array<Int>) nothrow -> Int {
	return (| | nothrow => { (| | nothrow => { p.push(9); })(); return p.len; })();
}
pub fn main() nothrow -> Int { var a: Array<Int> = [1]; return f(a) * 10 + a.len; }
"""


@pytest.mark.parametrize("source, exit_code", [(_REPRO, 3), (_REPRO_READ_AND_PUSH, 22)], ids=["used_only_in_nested", "read_outside_changed_in_nested"])
def test_reported_programs(tmp_path: Path, source: str, exit_code: int) -> None:
	rc, _, output = build(tmp_path, source)
	assert rc == 0, output[:3000]
	assert _run(tmp_path) == exit_code


def test_nested_uses_are_captured(tmp_path: Path) -> None:
	rc, _, output = build(tmp_path, accepted_source())
	assert rc == 0, output[:3000]
	code = _run(tmp_path)
	assert code == 0, f"wrong value from {[*_ACCEPTED][code - 1] if 0 < code <= len(_ACCEPTED) else code}"


def test_nested_uses_follow_the_move_and_borrow_rules(tmp_path: Path) -> None:
	source = _source({site: body for site, (body, _) in _REJECTED.items()}, "return 0;")
	first = source[:source.index("fn " + next(iter(_REJECTED)))].count("\n") + 1
	rc, errors, output = build(tmp_path, source)
	assert rc != 0
	found: dict[str, list[str]] = {site: [] for site in _REJECTED}
	for d in errors:
		found[[*_REJECTED][d["line"] - first]].append(d["message"])
	assert found == {site: messages for site, (_, messages) in _REJECTED.items()}, output[:3000]


@pytest.mark.parametrize("site", list(_LISTS))
def test_a_captures_list_covers_nested_lambdas(tmp_path: Path, site: str) -> None:
	body, message = _LISTS[site]
	rc, errors, output = build(tmp_path, _source({site: body}, "return 0;"))
	assert (rc != 0, {d["message"] for d in errors}) == (True, {message}), output[:3000]


_LIB = """module klib;
import std.core as core;
export { nested, boxed };
pub fn nested<T>(v: T) nothrow -> T require T is core.Copy { return (| | nothrow => { return (| | nothrow => v)(); })(); }
pub fn boxed<T>(v: T) nothrow -> core.Callback0<Int> { return (| | nothrow => { return core.callback0(| | => { val k = move v; return 7; }); })(); }
"""
_APP = """module main;
import klib;
pub fn main() nothrow -> Int { val f = klib.boxed("ab" + "c"); return klib.nested(5) + f.call(); }
"""


def test_templates_from_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	"""A package carries the lambdas of a template before type checking; the consumer finds their captures."""
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	lib, pkg, app = tmp_path / "lib" / "klib.drift", tmp_path / "pkgs" / "klib.dmp", tmp_path / "app" / "main.drift"
	for p in (lib, pkg, app):
		p.parent.mkdir()
	lib.write_text(_LIB, encoding="utf-8")
	app.write_text(_APP, encoding="utf-8")
	rc, _, output = driftc("--dev", "-M", str(lib.parent), str(lib), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, output[:3000]
	rc, _, output = driftc("--dev", "-M", str(app.parent), str(app), *std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent), "--entry", "main::main", "-o", str(tmp_path / "bin"))
	assert rc == 0, output[:3000]
	assert _run(tmp_path) == 12
