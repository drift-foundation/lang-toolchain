# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The error that a catch arm caught is released once, whichever way control leaves the arm.

The rows are the ways out: falling through, `return`, `break`, `continue`, `rethrow`, a new `throw`, a call that throws,
`throw e`, `move e`, and a discard of the binder.  The columns are the ways to bind the error: `catch A(e)`, `catch e`,
`catch _`, `catch`.  Rows with a value that is moved or discarded on some paths only run both paths, and a second time
with the binder called `__e`.  An expression-form arm has the rows that spec 8.5 allows there.

The arm used to release its error where it fell through and at a `throw` written in it, and nowhere else.  `break`, a
throwing call under an outer `try` of the same function and a `rethrow` or `move e` on one of two paths leaked it; a
`throw` that an inner `try` of the arm caught released it although the arm went on.

One program holds every case.  Each case runs under valgrind: no error, no definite or indirect leak.  Neither shows WHEN
a value is destroyed, so the whole output is compared too, and rows with two paths print after they meet.
"""
from __future__ import annotations

import fcntl
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout, valgrind_cmd

ROOT = Path(__file__).resolve().parents[3]

_PRE = """\
module main;
import std.core as core;
import std.console as console;
pub error A { n: Int, tag: String }
pub error B { n: Int }
pub struct D { pub name: String }
implement core.Destructible for D { pub fn destroy(var self: D) nothrow -> Void { console.println(f"drop {self.name}"); return; } }
fn mk(s: String) nothrow -> D { return D(name = s + "_x"); }
fn fa(n: Int) -> Int { if n >= 0 { throw A(n = n, tag = "tag_payload_long_enough_to_be_heap" + "x"); } return n; }
fn fb(n: Int) -> Int { if n >= 0 { throw B(n = n); } return n; }
fn made(n: Int) nothrow -> Error { try { throw B(n = n); } catch e { return move e; } }
fn again(e: Error) -> Int { throw move e; }
fn number(e: Error) nothrow -> Int { return try again(move e) catch A(x) { x.n + x.tag.byte_length() } catch { 77 }; }
"""

# What main prints for an error that leaves a case: A(n = 7) with its tag of 35 bytes, and B(n = 5).
_LEAVES_A = "1042"
_LEAVES_B = "2005"

# After a value was given away on one of two paths: a nested block with a value of its own, then one more line.
_AFTER = '{ val inner = mk("in"); console.println("block"); } console.println("end of arm");'
_AFTER_OUT = "block\ndrop in_x\nend of arm\n"

_COLUMNS = {"typed": "A(e)", "named": "e", "underscore": "_", "no_binder": ""}
_DUNDER = {"typed_dunder": "A(__e)", "named_dunder": "__e"}

# name -> (body with `ARM` for what follows `catch`, output for k = true, output for k = false or None).
_EVERY_BINDER: dict[str, tuple[str, str, str | None]] = {
	"falls_through": ('var s = 0; try { s = fa(7); } catch ARM { s = s + 1; } console.println("after"); return s;', "after\n1\n", None),
	"return": ("try { return fa(7); } catch ARM { return 3; } return 9;", "3\n", None),
	"break": ("var s = 0; var i = 0; while i < 3 { i = i + 1; try { s = fa(7); } catch ARM { if i == 2 { break; } s = s + 1; } } return 10 * i + s;", "21\n", None),
	"continue": ("var s = 0; var i = 0; while i < 3 { i = i + 1; try { s = fa(7); } catch ARM { if i >= 2 { continue; } s = s + 1; } s = s + 10; } return s;", "11\n", None),
	"rethrow": ("try { return fa(7); } catch ARM { rethrow; } return 9;", f"{_LEAVES_A}\n", None),
	"throw_no_outer": ("try { return fa(7); } catch ARM { throw B(n = 5); } return 9;", f"{_LEAVES_B}\n", None),
	"throw_outer": ("var s = 0; try { try { s = fa(7); } catch ARM { throw B(n = 5); } } catch B(g) { s = 10 * g.n; } return s;", "50\n", None),
	"throw_inner": ("var s = 0; try { s = fa(7); } catch ARM { try { throw B(n = 5); } catch B(g) { s = g.n; } s = s + 100; } return s;", "105\n", None),
	"throw_inner_then_rethrow": ("try { return fa(7); } catch ARM { try { throw B(n = 5); } catch B(g) { } rethrow; } return 9;", f"{_LEAVES_A}\n", None),
	"call_no_outer": ("try { return fa(7); } catch ARM { return fb(5); } return 9;", f"{_LEAVES_B}\n", None),
	"call_outer": ("var s = 0; try { try { s = fa(7); } catch ARM { s = fb(5); } } catch B(g) { s = 10 * g.n; } return s;", "50\n", None),
	"call_inner": ("var s = 0; try { s = fa(7); } catch ARM { try { s = fb(5); } catch B(g) { s = g.n; } s = s + 100; } return s;", "105\n", None),
}
_EVERY_BINDER_TWO_PATHS: dict[str, tuple[str, str, str | None]] = {
	"rethrow_on_one_path": (f"try {{ return fa(7); }} catch ARM {{ if k {{ rethrow; }} {_AFTER} return 3; }} return 9;", f"{_LEAVES_A}\n", f"{_AFTER_OUT}3\n"),
	"rethrow_caught_inside": (f"var s = 0; try {{ s = fa(7); }} catch ARM {{ try {{ if k {{ rethrow; }} s = 1; }} catch A(g) {{ s = g.n; }} {_AFTER} }} return s;", f"{_AFTER_OUT}7\n", f"{_AFTER_OUT}1\n"),
	"rethrow_caught_inside_then_throw": ("try { return fa(7); } catch ARM { try { if k { rethrow; } } catch { } throw B(n = 5); } return 9;", f"{_LEAVES_B}\n", f"{_LEAVES_B}\n"),
}
# `NAME` is the binder.
_NAMED_BINDER_TWO_PATHS: dict[str, tuple[str, str, str | None]] = {
	"throw_binder": (f"try {{ return fa(7); }} catch ARM {{ if k {{ throw move NAME; }} {_AFTER} return 3; }} return 9;", f"{_LEAVES_A}\n", f"{_AFTER_OUT}3\n"),
	"move_binder": (f"var s = 0; try {{ s = fa(7); }} catch ARM {{ if k {{ s = number(move NAME); }} {_AFTER} }} return s;", f"{_AFTER_OUT}42\n", f"{_AFTER_OUT}0\n"),
	"move_binder_then_return": ("try { return fa(7); } catch ARM { if k { return number(move NAME); } return 3; } return 9;", "42\n", "3\n"),
	"discard_by_call": (f"var s = 0; try {{ s = fa(7); }} catch ARM {{ if k {{ core.drop_value(move NAME); }} {_AFTER} }} return s;", f"{_AFTER_OUT}0\n", f"{_AFTER_OUT}0\n"),
	"discard_by_statement": (f"var s = 0; try {{ s = fa(7); }} catch ARM {{ if k {{ (move NAME); }} {_AFTER} }} return s;", f"{_AFTER_OUT}0\n", f"{_AFTER_OUT}0\n"),
	"discard_then_return": (f"try {{ return fa(7); }} catch ARM {{ if k {{ core.drop_value(move NAME); }} {_AFTER} return 3; }} return 9;", f"{_AFTER_OUT}3\n", f"{_AFTER_OUT}3\n"),
	"discard_then_continue": ("var s = 0; var i = 0; while i < 4 { i = i + 1; try { s = fa(7); } catch ARM { if k == (i % 2 == 0) { core.drop_value(move NAME); } if i == 3 { continue; } s = s + 1; } } return s;", "3\n", "3\n"),
}
_NAMED_BINDER_DISCARDED: dict[str, tuple[str, str, str | None]] = {
	"discard_always_by_call": ("var s = 0; try { s = fa(7); } catch ARM { core.drop_value(move NAME); s = 1; } return s;", "1\n", None),
	"discard_always_by_statement": ("var s = 0; try { s = fa(7); } catch ARM { (move NAME); s = 1; } return s;", "1\n", None),
}
_NAMED_BINDER: dict[str, tuple[str, str, str | None]] = {
	"throw_inner_then_move": ("var s = 0; try { s = fa(7); } catch ARM { try { throw B(n = 5); } catch B(g) { } s = number(move NAME); } return s;", "42\n", None),
	"captured_by_a_lambda": ("var s = 0; try { s = fa(7); } catch ARM { s = (| | captures(move NAME) nothrow -> Int => { return number(move NAME); })(); } return s;", "42\n", None),
}
_EXPRESSION_EVERY_BINDER: dict[str, tuple[str, str, str | None]] = {
	"falls_through": ("val x = try fa(7) catch ARM { val y = 3; y + 1 }; return x;", "4\n", None),
	"throw_no_outer": ("val x = try fa(7) catch ARM { throw B(n = 5); 1 }; return x;", f"{_LEAVES_B}\n", None),
	"throw_outer": ("var s = 0; try { s = try fa(7) catch ARM { throw B(n = 5); 1 }; } catch B(g) { s = 10 * g.n; } return s;", "50\n", None),
	"call_no_outer": ("val x = try fa(7) catch ARM { fb(5) }; return x;", f"{_LEAVES_B}\n", None),
	"call_outer": ("var s = 0; try { s = try fa(7) catch ARM { fb(5) }; } catch B(g) { s = 10 * g.n; } return s;", "50\n", None),
	"call_inner": ("val x = try fa(7) catch ARM { val y = try fb(5) catch B(g) { g.n }; y + 100 }; return x;", "105\n", None),
}
_EXPRESSION_NAMED_BINDER_TWO_PATHS: dict[str, tuple[str, str, str | None]] = {
	"discard_by_call": (f"val x = try fa(7) catch ARM {{ if k {{ core.drop_value(move NAME); }} {_AFTER} 2 }}; return x;", f"{_AFTER_OUT}2\n", f"{_AFTER_OUT}2\n"),
	"discard_by_statement": (f"val x = try fa(7) catch ARM {{ if k {{ (move NAME); }} {_AFTER} 2 }}; return x;", f"{_AFTER_OUT}2\n", f"{_AFTER_OUT}2\n"),
	"move_binder": (f"val x = try fa(7) catch ARM {{ var n = 2; if k {{ n = number(move NAME); }} {_AFTER} n }}; return x;", f"{_AFTER_OUT}42\n", f"{_AFTER_OUT}2\n"),
}
_EXPRESSION_NAMED_BINDER: dict[str, tuple[str, str, str | None]] = {
	"discard_always_by_call": ("val x = try fa(7) catch ARM { core.drop_value(move NAME); 2 }; return x;", "2\n", None),
	"discard_always_by_statement": ("val x = try fa(7) catch ARM { (move NAME); 2 }; return x;", "2\n", None),
	"binder_is_the_result": ("val r: Error = try made(fa(7)) catch ARM { move NAME }; return number(move r);", "42\n", None),
}
# The binder has the name of an owned parameter.  Whole parameter list and arguments; the parameter ends with the function.
_SHADOWING: dict[str, tuple[str, str, str | None]] = {
	"unused": ("var s = 0; try { s = fa(7); } catch A(e) { s = 1; } return s + e.name.byte_length();", "drop outer_x\n8\n", None),
	"rethrow_caught_inside": ("var s = 0; try { s = fa(7); } catch e { try { if k { rethrow; } } catch { s = 1; } s = s + 1; } return s + e.name.byte_length();", "drop outer_x\n9\n", "drop outer_x\n8\n"),
	"of_a_lambda": ('return (|e: D| => { var s = 0; try { s = fa(7); } catch A(e) { s = 1; } catch { s = 99; } return s + e.name.byte_length(); })(mk("lam"));', "drop lam_x\ndrop outer_x\n6\n", None),
}


def _cases() -> dict[str, tuple[str, bool, str]]:
	"""Case name -> (function definition name and body, k, output)."""
	cases: dict[str, tuple[str, bool, str]] = {}

	def add(form: str, rows: dict[str, tuple[str, str, str | None]], columns: dict[str, str]) -> None:
		for row, (body, when_true, when_false) in rows.items():
			for column, arm in columns.items():
				binder = "__e" if "__e" in arm else "e"
				text = body.replace("ARM", arm).replace("NAME", binder)
				assert "NAME" not in text
				name = f"{form}_{row}_{column}"
				cases[name if when_false is None else f"{name}_true"] = (text, True, when_true)
				if when_false is not None:
					cases[f"{name}_false"] = (text, False, when_false)

	named = {"typed": _COLUMNS["typed"], "named": _COLUMNS["named"]}
	add("stmt", _EVERY_BINDER, _COLUMNS)
	add("stmt", _EVERY_BINDER_TWO_PATHS, {**_COLUMNS, **_DUNDER})
	add("stmt", _NAMED_BINDER_TWO_PATHS, {**named, **_DUNDER})
	add("stmt", _NAMED_BINDER_DISCARDED, {**named, **_DUNDER})
	add("stmt", _NAMED_BINDER, named)
	add("expr", _EXPRESSION_EVERY_BINDER, _COLUMNS)
	add("expr", _EXPRESSION_NAMED_BINDER_TWO_PATHS, {**named, **_DUNDER})
	add("expr", _EXPRESSION_NAMED_BINDER, {**named, **_DUNDER})
	add("shadow", _SHADOWING, {"param": ""})
	return cases


_CASES = _cases()


def cases_source() -> str:
	"""One program with every case; case number i (from 1) runs when the program gets i - 1 arguments."""
	functions: dict[str, str] = {}
	runs = ""
	picks = ""
	for i, (name, (body, k, _out)) in enumerate(_CASES.items(), start=1):
		fn_name = f"case_{name.removesuffix('_true').removesuffix('_false')}"
		shadows = name.startswith("shadow_")
		functions.setdefault(fn_name, f"fn {fn_name}({'e: D, ' if shadows else ''}k: Bool) -> Int {{ {body} }}\n")
		argument = 'mk("outer"), ' if shadows else ""
		# One small function per case: `main` stays a plain chain of calls.
		runs += f"fn run_{i}() nothrow -> Int {{ return try {fn_name}({argument}{'true' if k else 'false'}) catch A(x) {{ 1000 + x.n + x.tag.byte_length() }} catch B(x) {{ 2000 + x.n }} catch {{ 3000 }}; }}\n"
		picks += f"\tif argv.len == {i} {{ r = run_{i}(); }}\n"
	return f'{_PRE}{"".join(functions.values())}{runs}pub fn main(argv: Array<String>) nothrow -> Int {{\n\tvar r = 0 - 1;\n{picks}\tconsole.println(f"{{r}}");\n\treturn 0;\n}}\n'


def _compile(source: str, work: Path, *flags: str) -> Path:
	src = work / "main.drift"
	src.write_text(source, encoding="utf-8")
	res = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), *flags, str(src), "--entry", "main::main", "-o", str(work / "bin")],
		cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(600),
	)
	assert res.returncode == 0, f"compile failed:\n{res.stdout[:1500]}\n{res.stderr[:3000]}"
	return work / "bin"


@pytest.fixture(scope="session")
def cases_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""The program with every case, compiled once per test session: parallel workers share the binary."""
	assert shutil.which("valgrind") is not None, "valgrind required"
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "catch_arm_error_lifetime"
	work.mkdir(exist_ok=True)
	with open(work / "lock", "w", encoding="utf-8") as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		if not (work / "compiled").exists():
			_compile(cases_source(), work)
			(work / "compiled").write_text("", encoding="utf-8")
	return work / "bin"


@pytest.mark.parametrize("case", list(_CASES))
def test_caught_error_is_released_once(cases_bin: Path, tmp_path: Path, case: str) -> None:
	_body, _k, stdout = _CASES[case]
	vg_log = tmp_path / "valgrind.log"
	run = subprocess.run(
		valgrind_cmd(
			"--leak-check=full",
			"--show-leak-kinds=definite,indirect",
			"--errors-for-leak-kinds=definite,indirect",
			"--error-exitcode=97",
			f"--log-file={vg_log}",
			str(cases_bin),
			*["x"] * list(_CASES).index(case),
		),
		capture_output=True, text=True, timeout=sanitizer_timeout(240),
	)
	vg_output = vg_log.read_text() if vg_log.exists() else ""
	assert (run.returncode, run.stdout) == (0, stdout), f"exit {run.returncode} under valgrind (97: it reported an error)\nstderr:\n{run.stderr[-500:]}\n{vg_output[-2500:]}"
	for kind in ("definitely lost", "indirectly lost"):
		lost_match = re.search(rf"{kind}: (\d[\d,]*) bytes", vg_output)
		lost = int(lost_match.group(1).replace(",", "")) if lost_match else 0
		assert lost == 0, f"{kind}: {lost} bytes\n{vg_output[-2500:]}"
	assert "ERROR SUMMARY: 0 errors" in vg_output, vg_output[-2500:]


def test_rethrow_after_an_inner_throw_under_asan(tmp_path: Path) -> None:
	"""The shape that read freed memory: `rethrow` after a throw that an inner `try` of the arm caught."""
	body = "".join(f"fn go_{column}(i: Int) -> Int {{ try {{ return fa(i); }} catch {arm} {{ try {{ throw B(n = 1); }} catch B(g) {{ }} rethrow; }} return 9; }}\n" for column, arm in _COLUMNS.items())
	calls = "".join(f"\tr = r + (try go_{column}(7) catch A(x) {{ x.n + x.tag.byte_length() }} catch {{ 3000 }});\n" for column in _COLUMNS)
	binary = _compile(f"{_PRE}{body}pub fn main() nothrow -> Int {{\n\tvar r = 0;\n{calls}\treturn r - {42 * len(_COLUMNS)};\n}}\n", tmp_path, "--sanitize=address,undefined")
	run = subprocess.run([str(binary)], env={**os.environ, "ASAN_OPTIONS": "detect_leaks=0:halt_on_error=1"}, capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stderr[-3000:]}"
