# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A variable used only inside a nested body of a lambda is a capture of the lambda (spec §22.2).

`(| | nothrow => { for x in xs { ys.push(*x); } })()` was rejected with "use of uninitialized 'ys'": capture discovery did not
look inside the arms of a `match` (a `for` body is one), nor inside an assertion, an f-string or a `catch` arm of a `try`
expression.  Such a use is a capture like any other use in the body, with the same capture mode and borrow rules.

The accepted sites share one compile; a site is a function that returns 0.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
struct Owned { pub n: Int, pub s: String }
struct Res { pub n: Int }
implement core.Destructible for Res { fn destroy(self: Res) nothrow -> Void { } }
pub error Odd { n: Int }
struct Bag { pub items: Array<Int> }
fn mk() nothrow -> Array<Int> { var a: Array<Int> = []; a.push(1); return move a; }
fn res(n: Int) nothrow -> Res { return Res(n = n); }
fn some(n: Int) nothrow -> Optional<Int> { return Optional::Some(n); }
fn odd(n: Int) -> Int { if n == 1 { throw Odd(n = n); } return n; }
fn eat(r: Res) nothrow -> Int { return r.n; }
fn run(f: core.Callback0<Int>) nothrow -> Int { return f.call(); }
"""

_VARS = 'val b = 5; val t = 7; val a = Owned(n = 3, s = "abc"); var xs = mk(); var ys = mk(); '

# site -> body.  The names `b`, `t`, `a`, `xs`, `ys` are used by the lambda only where the site says.
_ACCEPTED: dict[str, str] = {
	"for_body": _VARS + "(| | nothrow => { for x in xs { ys.push(*x); } })(); return ys.len - 2;",
	"for_body_reads": _VARS + "return (| | nothrow => { var r = 0; for x in xs { r += b; } return r; })() - 5;",
	"for_body_reads_field": _VARS + "return (| | nothrow => { var r = 0; for x in xs { r += a.n; } return r; })() - 3;",
	"for_body_in_boxed": _VARS + "return run(| | => { var r = 0; for x in [1, 2] { r = r + *x + b; } return r; }) - 13;",
	"for_body_reads_field_in_boxed": _VARS + "return run(| | => { var r = 0; for x in [1, 2] { r = r + *x + a.n; } return r; }) - 9;",
	"for_body_pushes_in_boxed": _VARS + "return run(| | => { for x in [1, 2] { ys.push(*x); } return 3; }) - 3;",
	"nested_for": _VARS + "(| | nothrow => { for x in xs { for y in xs { ys.push(*x + *y + b); } } })(); return ys[1] - 7;",
	"match_arm_value": _VARS + "return (| | nothrow => match some(1) { Some(v) => { v + b }, None => { t } })() - 6;",
	"other_match_arm_value": _VARS + "val o: Optional<Int> = Optional::None(); return (| | nothrow => match o { Some(v) => { v + b }, None => { t } })() - 7;",
	"match_arm_pushes": _VARS + "(| | nothrow => { match some(4) { Some(v) => { ys.push(v); }, None => { } } })(); return ys[1] - 4;",
	"match_arm_in_boxed": _VARS + "return run(| | => { return match some(1) { Some(v) => { val k = v + b; k }, None => { t } }; }) - 6;",
	"match_arm_moves": _VARS + "val d = Res(n = 4); return (| | nothrow => { var r = 0; match some(1) { Some(v) => { r = eat(move d); }, None => { } } return r; })() - 4;",
	"for_in_match_arm": _VARS + "(| | nothrow => { match some(1) { Some(v) => { for x in xs { ys.push(*x + b); } }, None => { } } })(); return ys[1] - 6;",
	"assertion": _VARS + "return (| | nothrow => { assert(b == 5); return 0; })();",
	"f_string": _VARS + 'return (| | nothrow => { val s = f"{t}-{b}"; if s == "7-5" { return 0; } return 1; })();',
	"f_string_in_boxed": _VARS + 'return run(| | => { val s = f"{t}-{b}"; if s == "7-5" { return 0; } return 1; });',
	"catch_arm_value": _VARS + "return run(| | => { return try odd(1) catch { t * 10 + b }; }) - 75;",
	"try_attempt": _VARS + "return run(| | => { return try odd(b) catch { 0 }; }) - 5;",
	"catch_block_of_try_statement": _VARS + "return (| | nothrow => { try { throw Odd(n = 1); } catch { return b; } return 0; })() - 5;",
	"thrown_error_argument": _VARS + "val r = try (| | => { if xs.len == 1 { throw Odd(n = b); } return 0; })() catch Odd(e) { e.n } catch { 0 }; return r - 5;",
	"field_of_match": _VARS + "return (| | nothrow => { return (match true { true => { res(t) }, false => { res(0) } }).n; })() - 7;",
	"field_of_match_in_boxed": _VARS + "return run(| | => { return (match true { true => { res(t) }, false => { res(0) } }).n; }) - 7;",
	"field_of_call": _VARS + "return (| | nothrow => res(t).n)() - 7;",
	"field_of_element": "var zs: Array<Res> = []; zs.push(Res(n = 3)); return (| | nothrow => zs[0].n)() - 3;",
	"field_of_element_in_boxed": "var zs: Array<Res> = []; zs.push(Res(n = 3)); return run(| | => zs[0].n) - 3;",
	"push_to_field_of_element": "var zs: Array<Bag> = []; zs.push(Bag(items = mk())); (| | nothrow => { zs[0].items.push(7); })(); return zs[0].items[1] - 7;",
	"f_string_only_use": 'val y = 3; val g = (| | nothrow => { val s = f"{y}"; return s.byte_length(); })(); return g - 1;',
	# A binder is the arm's own, also when a variable outside has its name.
	"match_binder_shadows": _VARS + "return (| | nothrow => match some(1) { Some(b) => { b }, None => { t } })() + b - 6;",
	"catch_binder": _VARS + "return (| | nothrow => { try { throw Odd(n = b); } catch Odd(e) { return e.n; } catch { } return 0; })() - 5;",
	"catch_binder_shadows": "val e = 3; return run(| | => { var r = 0; try { throw Odd(n = 5); } catch Odd(e) { r = e.n; } catch { } return r + e; }) - 8;",
	"listed_captures": _VARS + "return (| | captures(&xs, &mut ys, copy b) nothrow => { for x in xs { ys.push(*x + b); } return ys[1]; })() - 6;",
}

_BORROWED_MUT = "cannot take mutable borrow while borrow active on 'ys'"
_NOT_LISTED = "value used in closure body is not listed in captures(...)"
# site -> (body, the messages of its errors)
_REJECTED: dict[str, tuple[str, list[str]]] = {
	"moved_before_for_body": ("val d = Res(n = 4); val e = move d; return (| | nothrow => { var r = 0; for x in [1] { r += eat(move d); break; } return r; })();", ["use after move of 'd'"]),
	"moved_before_for_body_that_reads": ("val d = Res(n = 4); val e = move d; return (| | nothrow => { var r = 0; for x in [1] { r += d.n; } return r; })();", ["cannot borrow from moved or uninitialized 'd'"]),
	"moved_before_for_body_that_pushes": (_VARS + "val e = move ys; (| | nothrow => { for x in xs { ys.push(*x); } })(); return e.len;", ["cannot borrow from moved or uninitialized 'ys'"]),
	"moved_before_boxed_for_body": (_VARS + "val e = move ys; return run(| | => { for x in [1] { ys.push(*x); } return 0; });", ["use after move of 'ys'"]),
	"moved_before_match_arm": ("val d = Res(n = 4); val e = move d; return (| | nothrow => match some(1) { Some(v) => { d.n }, None => { 0 } })();", ["cannot borrow from moved or uninitialized 'd'"]),
	"moved_by_match_arm": ("val d = Res(n = 4); (| | nothrow => { match some(1) { Some(v) => { val k = move d; }, None => { } } })(); return eat(move d);", ["use after move of 'd'"]),
	"borrowed_across_for_body": (_VARS + "val r = &ys[0]; (| | nothrow => { for x in xs { ys.push(*x); } })(); return *r;", [_BORROWED_MUT]),
	"moved_before_field_of_element": ("var zs: Array<Res> = []; zs.push(Res(n = 3)); val e = move zs; return (| | nothrow => zs[0].n)() + e.len;", ["cannot borrow from moved or uninitialized 'zs'"]),
	"borrowed_across_push_to_field_of_element": ("var zs: Array<Bag> = []; zs.push(Bag(items = mk())); val r = &zs[0]; (| | nothrow => { zs[0].items.push(7); })(); return r.items.len;", ["cannot take mutable borrow while borrow active on 'zs'"]),
	"borrowed_across_match_arm": (_VARS + "val r = &ys[0]; (| | nothrow => { match some(1) { Some(v) => { ys.push(v); }, None => { } } })(); return *r;", [_BORROWED_MUT]),
}
_UNLISTED: dict[str, str] = {
	"for_body": "(| | captures(&xs) nothrow => { for x in xs { ys.push(*x); } })(); return 0;",
	"match_arm": "return (| | captures(copy b) nothrow => match some(1) { Some(v) => { v + b }, None => { t } })();",
	"f_string": '(| | captures(&xs) nothrow => { val s = f"{b}"; })(); return 0;',
}


def _source(functions: dict[str, str], main_body: str) -> str:
	return _PRE + "".join(f"fn {site}() nothrow -> Int {{ {body} }}\n" for site, body in functions.items()) + f"pub fn main() nothrow -> Int {{ {main_body} }}\n"


def _check(tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str) -> tuple[int, list[dict]]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	out = capsys.readouterr().out
	return rc, [d for d in json.loads(out)["diagnostics"] if d["severity"] == "error"] if out.strip() else []


def _run(tmp_path: Path, source: str) -> int:
	src, out_bin = tmp_path / "main.drift", tmp_path / "bin"
	src.write_text(source, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[:3000]}"
	return subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode


_REPRO = """module main;
fn mk() nothrow -> Array<Int> { var a: Array<Int> = []; a.push(1); return move a; }
pub fn main() nothrow -> Int {
	var xs = mk();
	var ys = mk();
	(| | nothrow => { for x in xs { ys.push(*x); } })();
	return ys.len - 2;
}
"""


def test_push_in_a_for_body_checks_and_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	assert _check(tmp_path, capsys, _REPRO) == (0, [])
	assert _run(tmp_path, _REPRO) == 0


def test_nested_uses_are_captured(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""Check and compile-and-run: each site computes the right value; the exit code is the number of the first wrong one."""
	source = _source(_ACCEPTED, " ".join(f"if {site}() != 0 {{ return {i}; }}" for i, site in enumerate(_ACCEPTED, 1)) + " return 0;")
	assert _check(tmp_path, capsys, source) == (0, [])
	code = _run(tmp_path, source)
	assert code == 0, f"wrong value from {[*_ACCEPTED][code - 1] if 0 < code <= len(_ACCEPTED) else code}"


def test_nested_uses_follow_the_move_and_borrow_rules(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	source = _source({site: body for site, (body, _) in _REJECTED.items()}, "return 0;")
	first = source[:source.index("fn " + next(iter(_REJECTED)))].count("\n") + 1
	rc, errors = _check(tmp_path, capsys, source)
	assert rc != 0
	found: dict[str, list[str]] = {site: [] for site in _REJECTED}
	for d in errors:
		assert d["phase"] == "borrowcheck", d
		found[[*_REJECTED][d["line"] - first]].append(d["message"])
	assert found == {site: messages for site, (_, messages) in _REJECTED.items()}


@pytest.mark.parametrize("site", list(_UNLISTED))
def test_a_nested_use_must_be_listed_in_captures(tmp_path: Path, capsys: pytest.CaptureFixture[str], site: str) -> None:
	rc, errors = _check(tmp_path, capsys, _source({site: _VARS + _UNLISTED[site]}, "return 0;"))
	assert (rc != 0, {d["message"] for d in errors}) == (True, {_NOT_LISTED}), errors
