# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A value moved inside `try` cannot be used where the throw lands (spec §1.3, §4.1, §8.5).

The borrow checker entered a `catch` with the moves made before the `try` only, so using a value that the body had moved
compiled, and read a tombstone at run time.  A handler is now entered with the state at every point of the body that can
throw: a call that can throw (after its operands), `throw` and `rethrow`.  A move after the last such point, or one whose
throw an inner catch-all stops, still leaves the value usable.  Expressions of which only one is evaluated (a ternary's
branches, the right operand of `and` / `or`) are each checked from the state before them, so that one does not hide or
undo what the other did.

The rejected sites share a compile; a site is one line, matched by its diagnostic's line.  The accepted ones are
compiled and run: a value must be destroyed exactly once on both the normal and the throwing path.
"""
from __future__ import annotations

import fcntl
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
import std.console as console;
struct Res { pub n: Int, pub s: String }
implement core.Destructible for Res { fn destroy(self: Res) nothrow -> Void { console.println("destroy"); } }
error Boom { n: Int }
error Other { n: Int }
error NoteErr { note: String }
fn res(n: Int) nothrow -> Res { return Res(n = n, s = "aa" + "bb"); }
fn take(r: Res) nothrow -> Int { return r.n; }
fn peek(r: &Res) nothrow -> Int { return r.n; }
fn peek_thr(r: &Res) throws -> Int { if r.n > 0 { throw Boom(n = r.n); } return 0; }
fn thr(r: Res) throws -> Int { if r.n > 0 { throw Boom(n = r.n); } return 0; }
fn pass(r: Res) throws -> Res { if r.n > 0 { throw Boom(n = r.n); } return move r; }
fn f(b: Bool) throws -> Int { if b { throw Boom(n = 1); } return 0; }
fn move_first(r: Res, k: Int) nothrow -> Int { return r.n * 10 + k; }
fn move_last(k: Int, r: Res) nothrow -> Int { return r.n * 10 + k; }
struct S { n: Int }
implement S { pub fn eat(self: &S, r: Res) throws -> Int { if r.n > 0 { throw Boom(n = r.n); } return 0; } }
"""

_USE = "use after move of 'p'"
_P = "val p = res(1);"
_VAR = "var p = res(1);"

# site -> (body of `fn site(b: Bool) -> Int`, message of the one expected error).
_REJECTED: dict[str, tuple[str, str]] = {
	# What throws, and what was moved by then.
	"moved_before_a_throwing_call": (f"{_P} try {{ val n = take(move p); f(b); }} catch {{ return p.n; }} return 0;", _USE),
	"borrowed_in_catch": (f"{_P} try {{ val n = take(move p); f(b); }} catch {{ return p.s.byte_length(); }} return 0;", "cannot borrow from moved or uninitialized 'p'"),
	"moved_into_the_throwing_call": (f"{_P} try {{ thr(move p); }} catch {{ return p.n; }} return 0;", _USE),
	"moved_into_a_throwing_method": (f"{_P} val s = S(n = 1); try {{ s.eat(move p); }} catch {{ return p.n; }} return 0;", _USE),
	"moved_into_a_throwing_callback": (f"{_P} val cb = core.callback_throw1(|r: Res| => {{ return thr(move r); }}); try {{ cb.call(move p); }} catch {{ return p.n; }} return 0;", _USE),
	"moved_into_a_throwing_function_value": (f"{_P} val g: Fn(Res) -> Int = thr; try {{ g(move p); }} catch {{ return p.n; }} return 0;", _USE),
	"moved_into_a_throwing_lambda": (f"{_P} try {{ val k = (| | captures(move p) => {{ return thr(move p); }})(); }} catch {{ return p.n; }} return 0;", _USE),
	"moved_before_a_throwing_argument": (f"{_P} try {{ val n = move_first(move p, f(b)); }} catch {{ return p.n; }} return 0;", _USE),
	"moved_before_throw": (f"{_P} try {{ val n = take(move p); throw Boom(n = n); }} catch {{ return p.n; }}", _USE),
	"thrown_error": ('val p = NoteErr(note = "n" + "x"); try { throw move p; } catch { return p.note.byte_length(); }', "cannot borrow from moved or uninitialized 'p'"),
	"returned_value": (f"{_P} try {{ return thr(move p); }} catch {{ return p.n; }}", _USE),
	"assigned_from_itself": (f"{_VAR} try {{ p = pass(move p); }} catch {{ return p.n; }} return 0;", _USE),
	"throwing_condition": (f"{_P} try {{ if thr(move p) > 0 {{ return 2; }} }} catch {{ return p.n; }} return 0;", _USE),
	# Where the move and the use are.
	"moved_on_one_branch": (f"{_P} try {{ if b {{ val n = take(move p); }} f(b); }} catch {{ return p.n; }} return 0;", _USE),
	"moved_in_a_loop": (f"{_P} try {{ while b {{ val n = take(move p); break; }} f(b); }} catch {{ return p.n; }} return 0;", _USE),
	"moved_in_a_match_arm": (f"{_P} try {{ match b {{ true => {{ val n = take(move p); f(b); }}, false => {{ }} }} }} catch {{ return p.n; }} return 0;", _USE),
	"moved_into_a_match_scrutinee": (f"{_P} try {{ val k = match thr(move p) {{ 0 => {{ 1 }}, default => {{ 2 }} }}; }} catch {{ return p.n; }} return 0;", _USE),
	"typed_catch": (f"{_P} try {{ thr(move p); }} catch Boom(e) {{ return p.n; }} catch {{ return 1; }} return 0;", _USE),
	"catch_all_after_typed": (f"{_P} try {{ thr(move p); }} catch Other(e) {{ return 1; }} catch {{ return p.n; }} return 0;", _USE),
	"used_after_a_catch_that_falls_through": (f"{_P} try {{ return thr(move p); }} catch {{ }} return p.n;", _USE),
	"not_caught_by_the_inner_try": (f"{_P} try {{ try {{ thr(move p); }} catch Other(e) {{ return 1; }} }} catch {{ return p.n; }} return 0;", _USE),
	"rethrown_by_the_inner_catch_all": (f"{_P} try {{ try {{ thr(move p); }} catch {{ rethrow; }} }} catch {{ return p.n; }} return 0;", _USE),
	"moved_in_a_catch_that_throws": (f"{_P} try {{ try {{ f(b); }} catch {{ thr(move p); }} }} catch {{ return p.n; }} return 0;", _USE),
	# The expression form.
	"try_expression": (f"{_P} return try thr(move p) catch {{ p.n }};", _USE),
	"try_expression_typed_arm": (f"{_P} return try thr(move p) catch Boom(e) {{ p.n }} catch {{ 1 }};", _USE),
	"try_expression_throwing_argument": (f"{_P} return try move_first(move p, f(b)) catch {{ p.n }};", _USE),
	"try_expression_in_a_try": (f"{_P} try {{ val k = try thr(move p) catch Other(e) {{ 1 }}; }} catch {{ return p.n; }} return 0;", _USE),
	"try_expression_match_arm": (f"{_P} return try (match b {{ true => {{ thr(move p) }}, false => {{ f(b) }} }}) catch {{ p.n }};", _USE),
	# One of two expressions is evaluated: a branch neither hides nor undoes what the other did.
	"ternary_refilled_and_moved_by_the_other_branch": (f"{_VAR} try {{ val k = b ? take(move p) : (match b {{ true => {{ 0 }}, false => {{ p = res(1); thr(move p) }} }}); }} catch {{ return p.n; }} return 0;", _USE),
	"ternary_refilled_by_the_first_branch_only": (f"{_VAR} try {{ val a = take(move p); val k = b ? (match b {{ true => {{ p = res(2); 0 }}, false => {{ 0 }} }}) : f(not b); }} catch {{ return p.n; }} return 0;", _USE),
	"ternary_moved_by_the_throwing_branch": (f"{_P} try {{ val k = b ? 0 : thr(move p); }} catch {{ return p.n; }} return 0;", _USE),
	"ternary_moved_then_throws_later": (f"{_P} try {{ val k = b ? take(move p) : 0; f(b); }} catch {{ return p.n; }} return 0;", _USE),
	"and_operand_that_refills": (f"{_VAR} try {{ val a = take(move p); val k = b and (match b {{ default => {{ p = res(2); true }} }}); f(not b); }} catch {{ return p.n; }} return 0;", _USE),
	"and_operand_that_refills_no_try": (f"{_VAR} val a = take(move p); val k = b and (match b {{ default => {{ p = res(2); true }} }}); return p.n;", _USE),
	"or_operand_that_moves": (f"{_P} try {{ val k = b or thr(move p) > 0; }} catch {{ return p.n; }} return 0;", _USE),
}

# Lambda bodies are checked when they are lowered, which an error in a function prevents: a compile of their own.
_REJECTED_IN_LAMBDAS: dict[str, tuple[str, str]] = {
	"in_a_boxed_lambda": (f"val cb = core.callback0(| | nothrow => {{ {_P} try {{ thr(move p); }} catch {{ return p.n; }} return 0; }}); return cb.call();", _USE),
	"in_an_immediate_lambda": (f"return (| | nothrow => {{ {_P} try {{ thr(move p); }} catch {{ return p.n; }} return 0; }})();", _USE),
}

# case -> (body of `fn case(b: Bool) nothrow -> Int`, (exit code, times `destroy` is printed) for b = false, for b = true).
_ACCEPTED: dict[str, tuple[str, tuple[int, int], tuple[int, int]]] = {
	"moved_after_the_last_throw": (f"{_P} try {{ f(b); val n = take(move p); return n + 1; }} catch {{ return p.n + 6; }}", (2, 1), (7, 1)),
	"moved_after_the_throwing_argument": (f"{_P} try {{ return move_last(f(b), move p); }} catch {{ return p.n + 6; }}", (10, 1), (7, 1)),
	"moved_on_a_path_that_returns": (f"{_P} try {{ if not b {{ return take(move p); }} f(b); }} catch {{ return p.n + 6; }} return 0;", (1, 1), (7, 1)),
	"refilled_before_the_throw": (f"{_VAR} try {{ val n = take(move p); p = res(n + 3); f(b); }} catch {{ return p.n + 6; }} return p.n;", (4, 2), (10, 2)),
	"refilled_in_the_catch": (f"{_VAR} try {{ val n = take(move p); f(b); p = res(3); }} catch {{ p = res(5); }} return p.n;", (3, 2), (5, 2)),
	"redeclared_in_a_loop": ("var t = 0; var i = 0; while i < 2 { i = i + 1; val p = res(b ? 1 : 0); try { thr(move p); t = t + 1; } catch { t = t + 10; } } return t;", (2, 2), (20, 2)),
	"stopped_by_the_inner_catch_all": (f"{_P} try {{ f(b); try {{ thr(move p); }} catch {{ return 3; }} }} catch {{ return p.n + 6; }} return 0;", (3, 1), (7, 1)),
	"lent_to_the_throwing_call": ("val p = res(b ? 1 : 0); try { peek_thr(p); } catch { return p.n + take(move p); } return p.n + 5;", (5, 1), (2, 1)),
	"copied_error_thrown": ("val n = b ? 4 : 5; val e = Boom(n = n); try { if b { throw Boom(n = e.n); } } catch Boom(x) { return e.n * 10 + x.n; } return e.n;", (5, 0), (44, 0)),
	"try_expression_moved_after_the_throwing_argument": (f"{_P} return try move_last(f(b), move p) catch {{ p.n + 6 }};", (10, 1), (7, 1)),
	"try_expression_value_not_moved": (f"{_P} val k = try f(b) catch {{ peek(p) }}; return k * 10 + take(move p);", (1, 1), (11, 1)),
	"other_ternary_branch_throws": (f"{_P} try {{ val k = b ? f(b) : take(move p); return k; }} catch {{ return p.n + 6; }}", (1, 1), (7, 1)),
	"other_ternary_branch_throws_after_it": (f"{_P} try {{ val k = b ? take(move p) : f(not b); return k; }} catch {{ return p.n + 6; }}", (7, 1), (1, 1)),
	"both_ternary_branches_move": (f"{_P} val k = b ? take(move p) + 1 : take(move p) + 2; return k;", (3, 1), (2, 1)),
	"ternary_refilled_by_both_branches": (f"{_VAR} val a = take(move p); val k = b ? (match b {{ default => {{ p = res(2); 0 }} }}) : (match b {{ default => {{ p = res(3); 0 }} }}); return a * 10 + p.n;", (13, 2), (12, 2)),
}


@pytest.mark.parametrize("sites", [_REJECTED, _REJECTED_IN_LAMBDAS], ids=["functions", "lambdas"])
def test_a_value_moved_before_the_throw_is_not_usable_where_it_lands(sites: dict[str, tuple[str, str]], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	lines = _PRE.splitlines()
	site_by_line: dict[int, str] = {}
	for site, (body, _message) in sites.items():
		lines.append(f"fn {site}(b: Bool) -> Int {{ {body} }}")
		site_by_line[len(lines)] = site
	lines.append("pub fn main() nothrow -> Int { return 0; }")
	src = tmp_path / "main.drift"
	src.write_text("\n".join(lines) + "\n", encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "--emit-ir", str(tmp_path / "main.ll"), "--json"])
	out = capsys.readouterr().out
	found: dict[str, list[tuple[str, str]]] = {site: [] for site in sites}
	elsewhere: list[dict] = []
	for diag in json.loads(out)["diagnostics"] if out.strip() else []:
		if diag["severity"] == "error":
			site = site_by_line.get(diag.get("line"))
			found[site].append((diag["phase"], diag["message"])) if site is not None else elsewhere.append(diag)
	assert not elsewhere, f"errors outside the sites (or without a line): {elsewhere}"
	wrong = {site: errors for site, errors in found.items() if errors != [("borrowcheck", sites[site][1])]}
	assert not wrong, f"sites without exactly the expected borrow-check error (site -> errors): {wrong}"
	assert rc != 0


def accepted_source() -> str:
	"""One program with every accepted case; case number i (from 0) runs with b = false given 2 * i + 1 arguments, with b = true given one more."""
	cases = "".join(f"fn case_{name}(b: Bool) nothrow -> Int {{ {body} }}\n" for name, (body, _off, _on) in _ACCEPTED.items())
	picks = "".join(f"\tif argv.len == {2 * i + 2 + on} {{ return case_{name}({'true' if on else 'false'}); }}\n" for i, name in enumerate(_ACCEPTED) for on in (0, 1))
	return f"{_PRE}{cases}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 99;\n}}\n"


def accepted_argv(case: str, on: bool) -> list[str]:
	return ["x"] * (2 * list(_ACCEPTED).index(case) + 1 + on)


@pytest.fixture(scope="session")
def accepted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""The program with every accepted case, compiled once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "try_edge_accepted"
	work.mkdir(exist_ok=True)
	with open(work / "lock", "w", encoding="utf-8") as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		if not (work / "compiled").exists():
			src = work / "main.drift"
			src.write_text(accepted_source(), encoding="utf-8")
			cp = subprocess.run(
				[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(work / "bin")],
				cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
			)
			assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[:3000]}"
			(work / "compiled").write_text("", encoding="utf-8")
	return work / "bin"


@pytest.mark.parametrize("on", [False, True], ids=["b_false", "b_true"])
@pytest.mark.parametrize("case", list(_ACCEPTED))
def test_a_value_not_moved_by_the_throwing_path_stays_usable(accepted_bin: Path, case: str, on: bool) -> None:
	"""Compile-and-run companion: one of the two values of `b` takes the throwing path, the other the normal one."""
	exit_code, destroys = _ACCEPTED[case][2 if on else 1]
	run = subprocess.run([str(accepted_bin), *accepted_argv(case, on)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), run.stderr
