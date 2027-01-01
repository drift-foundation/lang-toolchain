# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Statements that follow a completed one (`return`, `throw`, a constant `if` that returns) never run.

MIR lowering folds `if true` / `if false` to the taken branch, which can end the current block.  A later statement that
splits control flow (`match`, a ternary, `try`, `assert`, `and`/`or`, a checked call) used to put its own terminator over
the `return`: the program was accepted and gave the wrong result.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout

_ROOT = Path(__file__).resolve().parents[3]

_MATCH = "match x { Some(v) => { return 2; }, default => { return 1; } }"


def _check(body: str, *, prelude: str = "") -> str:
	"""The declarations of a case; `NAME` stands for its name.  `main` exits with `check_NAME(Optional::Some(5))`."""
	return f"""{prelude}
fn check_NAME(x: Optional<Int>) nothrow -> Int {{
	{body}
}}
"""


def _check_throws(body: str, *, prelude: str = "") -> str:
	"""As `_check`, but `body` can throw; an error `Stop` that leaves it gives exit code 3."""
	return f"""{prelude}
fn body_NAME(x: Optional<Int>) -> Int {{
	{body}
}}

fn check_NAME(x: Optional<Int>) nothrow -> Int {{
	try {{
		return body_NAME(x);
	}} catch Stop(e) {{
		return 3;
	}} catch {{
		return 4;
	}}
}}
"""


# The counter shows that the locals of the function are still destroyed, once each.
_COUNTED = """
struct Counted { hits: &mut Int }
implement core.Destructible for Counted {
	pub fn destroy(self: Counted) nothrow -> Void { *self.hits = *self.hits + 1; }
}
"""

_CASES: dict[str, str] = {
	# Reported shapes.
	"if_true": _check("if true { return 3; } " + _MATCH),
	"if_false_else": _check("if false { return 9; } else { return 3; } " + _MATCH),
	"statement_between": _check("if true { return 3; } val z = 7; " + _MATCH),
	# Correct before the fix.
	"computed_condition": _check("if 1 == 1 { return 3; } " + _MATCH),
	"no_match_after": _check("if true { return 3; } return 9;"),
	"condition_in_a_local": _check("val t = true; if t { return 3; } " + _MATCH),
	"if_false_not_taken": _check("if false { return 9; } match x { Some(v) => { return 3; }, default => { return 1; } }"),
	"if_true_falls_through": _check("var n = 0; if true { n = 1; } match x { Some(v) => { return n + 2; }, default => { return 1; } }"),
	# Other conditions and nesting.
	"if_not_true": _check("if !true { return 9; } else { return 3; } " + _MATCH),
	"if_not_false": _check("if !false { return 3; } " + _MATCH),
	"nested": _check("if true { if true { return 3; } } " + _MATCH),
	"nested_then_match_inside": _check("if true { if true { return 3; } " + _MATCH + " } " + _MATCH),
	"else_if": _check("if false { return 9; } else if true { return 3; } " + _MATCH),
	# Other ways to complete the block before the `match`.
	"plain_return": _check("return 3; " + _MATCH),
	"block": _check("{ return 3; } " + _MATCH),
	"unsafe_block": _check("unsafe { return 3; } " + _MATCH),
	# Loop bodies.
	"while_body": _check("var i = 0; while i < 4 { i = i + 1; if true { return 3; } match x { Some(v) => { return 2; }, default => { } } } return 1;"),
	"while_true_body": _check("while true { if true { return 3; } " + _MATCH + " }"),
	"for_body": _check("for i in [7, 8] { if true { return 3; } match x { Some(v) => { return 2; }, default => { } } } return 1;"),
	"break": _check("var n = 3; while true { if true { break; } match x { Some(v) => { n = 2; }, default => { n = 1; } } } return n;"),
	"continue": _check("var n = 0; while n < 3 { n = n + 1; if true { continue; } match x { Some(v) => { return 2; }, default => { return 1; } } } return n;"),
	# What follows: other statements that split control flow.
	"match_as_value": _check("if true { return 3; } val r = match x { Some(v) => { v }, default => { 1 } }; return r;"),
	"return_of_match": _check("if true { return 3; } return match x { Some(v) => { v }, default => { 1 } };"),
	"bool_match": _check("val b = 1 == 2; if true { return 3; } match b { true => { return 2; }, false => { return 1; } }"),
	"scalar_match": _check("val n = 5; if true { return 3; } match n { 5 => { return 2; }, default => { return 1; } }"),
	"ternary": _check("val b = 1 == 1; if true { return 3; } val r = b ? 2 : 1; return r;"),
	"logic": _check("val n = 5; val b = 1 == 1; if true { return 3; } val r = b and n > 4; if r { return 2; } return 1;"),
	"assert": _check("val b = 1 == 2; if true { return 3; } assert(b, \"not reached\"); return 1;"),
	"try_value": _check("if true { return 3; } val r = try num_NAME() catch { 1 }; return r;", prelude="fn num_NAME() -> Int { return 2; }"),
	"checked_call": _check_throws("if true { return 3; } val r = num_NAME(); return r;", prelude="fn num_NAME() -> Int { return 2; }"),
	# The value that is returned was computed before.
	"computed_value": _check("val a = 1; val b = match x { Some(v) => { v - 3 }, default => { 0 } }; val c = a + b; if true { return c; } " + _MATCH),
	"computed_string": _check("val s = \"ab\" + \"c\"; if true { return s.byte_length(); } val t = s + \"d\"; match x { Some(v) => { return t.byte_length() + 5; }, default => { return 1; } }"),
	"value_block": _check("val r = unsafe { if true { return 3; } val z = 7; z }; match x { Some(v) => { return r; }, default => { return 1; } }"),
	"value_block_match_result": _check("val r = unsafe { if true { return 3; } val z = 7; match x { Some(v) => { v + z }, default => { z } } }; return r;"),
	"value_block_strings": _check("val a = mk_NAME(); val r = unsafe { if true { return a.byte_length(); } val z = mk_NAME(); val o: Optional<String> = Optional::Some(z + a); match o { Some(s) => { s }, default => { mk_NAME() } } }; val q = r + a; match x { Some(v) => { return q.byte_length() + v; }, default => { return 1; } }", prelude="fn mk_NAME() nothrow -> String { return \"ab\" + \"c\"; }"),
	"catch_arm_value": _check_throws("val r = try num_NAME() catch { if true { throw Stop(); } val z = 9; match x { Some(v) => { v + z }, default => { z } } }; return r;", prelude="fn num_NAME() -> Int { throw Stop(); }"),
	"locals_destroyed_once": _check("var hits = 0; val r = hold(hits); return r + hits - 1;", prelude=_COUNTED + "fn hold(hits: &mut Int) nothrow -> Int { val c = Counted(hits = hits); if true { return 3; } val o: Optional<Int> = Optional::Some(1); match o { Some(v) => { return 2; }, default => { return 1; } } }"),
	# `throw`.
	"throw": _check_throws("if true { throw Stop(); } " + _MATCH),
	"throw_caught_in_function": _check("try { if true { throw Stop(); } " + _MATCH + " } catch Stop(e) { return 3; } catch { return 4; }"),
	"throwing_function_returns": _check_throws("if true { return 3; } " + _MATCH),
	"rethrow": _check_throws("try { throw Stop(); } catch { if true { rethrow; } " + _MATCH + " }"),
	"terminal_call": _check_throws("fail_NAME(); " + _MATCH, prelude="fn fail_NAME() throws { throw Stop(); }"),
	# A Void value whose statements leave: the `return` that has it does not happen.
	"void_value_throws": _check_throws("quit_NAME(); return 1;", prelude="fn quit_NAME() -> Void { return unsafe { if true { throw Stop(); } core.void_value() }; }"),
	"void_value_throws_in_try": _check_throws("var n = 1; quit_NAME(n); return n;", prelude="fn quit_NAME(n: &mut Int) -> Void { try { return unsafe { if true { throw Stop(); } core.void_value() }; } catch { *n = 3; } }"),
	"void_value_throws_in_try_nothrow": _check("var n = 1; quit_NAME(n); return n;", prelude="fn quit_NAME(n: &mut Int) nothrow -> Void { try { return unsafe { if true { throw Stop(); } core.void_value() }; } catch { *n = 3; } }"),
	"void_value_completes": _check("var n = 1; quit_NAME(n); return n;", prelude="fn quit_NAME(n: &mut Int) nothrow -> Void { return unsafe { if true { *n = 3; } core.void_value() }; }"),
	"void_value_in_result": _check_throws("match quit_NAME() { Ok(u) => { return 1; }, default => { return 2; } }", prelude="fn quit_NAME() -> core.Result<Void, Int> { return core.Result::Ok(unsafe { if true { throw Stop(); } core.void_value() }); }"),
	"void_value_in_result_returns": _check("match quit_NAME() { Err(e) => { return e; }, default => { return 1; } }", prelude="fn quit_NAME() nothrow -> core.Result<Void, Int> { return core.Result::Ok(unsafe { if true { return core.Result::Err(3); } core.void_value() }); }"),
	"void_callback_throws": _check_throws("val f: core.CallbackThrow1<Int, Void> = |y: Int| => { return unsafe { if true { throw Stop(); } core.void_value() }; }; f.call(1); return 1;"),
	# Other bodies.
	"void_function": _check("var n = 3; set(x, n); return n;", prelude="fn set(x: Optional<Int>, n: &mut Int) nothrow -> Void { if true { return; } match x { Some(v) => { *n = 2; }, default => { *n = 1; } } }"),
	"match_arm": _check("match x { Some(v) => { if true { return 3; } val o: Optional<Int> = Optional::Some(1); match o { Some(w) => { return 2; }, default => { return 1; } } }, default => { return 1; } }"),
	"method": _check("val s = S(n = 3); return s.get(x);", prelude="struct S { n: Int }\nimplement S { fn get(self: &S, x: Optional<Int>) nothrow -> Int { if true { return self.n; } " + _MATCH + " } }"),
	"lambda": _check("return (|y: Optional<Int>| => { if true { return 3; } match y { Some(v) => { return 2; }, default => { return 1; } } })(x);"),
	"lambda_value": _check("val f = |y: Int| nothrow => { if true { return 3; } val z = y; z > 2 ? 7 : 8 }; return f(4);"),
	"callback": _check("val f: core.Callback1<Optional<Int>, Int> = |y: Optional<Int>| nothrow => { if true { return 3; } match y { Some(v) => { return 2; }, default => { return 1; } } }; return f.call(x);"),
	"generic_function": _check("return pick(x, 3, 2);", prelude="fn pick<T>(x: Optional<Int>, t: T, u: T) nothrow -> T require T is core.Copy { if true { return t; } match x { Some(v) => { return u; }, default => { return u; } } }"),
}


def _exit_code(program: Path, name: str) -> int | str:
	try:
		return subprocess.run([str(program), name], capture_output=True, timeout=sanitizer_timeout(10)).returncode
	except subprocess.TimeoutExpired:
		return "does not end"


def test_exit_codes(tmp_path: Path) -> None:
	"""One program holds all cases, its argument selects one: each case is judged by the exit code of its own run."""
	source = "module main;\n\nimport std.core as core;\n\npub error Stop {}\n"
	source += "".join(text.replace("NAME", name) for name, text in _CASES.items())
	source += "\npub fn main(argv: Array<String>) nothrow -> Int {\n"
	source += "".join(f"\tif argv[1] == \"{name}\" {{ return check_{name}(Optional::Some(5)); }}\n" for name in _CASES)
	source += "\treturn 100;\n}\n"
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe", "--stdlib-root", str(_ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out_bin)], cwd=str(_ROOT), capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[:3000]}\n{cp.stderr[:3000]}"
	exit_codes = {name: _exit_code(out_bin, name) for name in _CASES}
	assert {name: rc for name, rc in exit_codes.items() if rc != 3} == {}
