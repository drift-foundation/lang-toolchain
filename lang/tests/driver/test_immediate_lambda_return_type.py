# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The return type of an immediately invoked lambda, and what its body may do with a captured value.

A block-bodied lambda without `-> T` takes its type from its `return` statements (spec §22.1.1), wherever they are.
Lowering used the last statement only, so a body that ended in a `match`, an `if` or a block was lowered as Void and
stopped the compiler.  A tail `match` of returning arms was also lowered as a value, which an arm with a dead `catch` does
not have."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_lambda_borrowed_captures import _compile

_PRE = """module main;
import std.core as core;
import std.console as console;

pub error Boom { n: Int }
struct D { pub n: Int, pub s: String }
struct P { pub a: Int, pub xs: Array<Int> }
struct R { pub n: Int }
implement core.Destructible for R { pub fn destroy(self: R) nothrow -> Void { console.println("destroy"); } }
interface Speaker { fn say(self: &Self) nothrow -> Int; }
struct Dog { pub n: Int }
implement Speaker for Dog { fn say(self: &Dog) nothrow -> Int { return self.n; } }
fn some(n: Int) nothrow -> Optional<Int> { return Optional::Some(n); }
fn none() nothrow -> Optional<Int> { return Optional::None(); }
fn may_throw(n: Int) -> Int { if n > 5 { throw Boom(n = n); } return n; }
fn text() nothrow -> Optional<String> { return Optional::Some("a" + "bc"); }
fn mk() nothrow -> Optional<D> { return Optional::Some(D(n = 3, s = "a" + "b")); }
fn pick<T>(t: Optional<T>, d: T) nothrow -> T { return (| | nothrow => { match move t { Some(x) => { return x; }, None => { return move d; } } })(); }
"""

# Body of a function that returns Int, and its result.  Only the case named `annotated` gives a lambda a return type.
_RETURN_CASES: dict[str, tuple[str, int]] = {
	"match_tail": ("val o = some(3); return (| | nothrow => { match o { Some(d) => { return d; }, None => { return 9; } } })();", 3),
	"match_tail_other_arm": ("val o = none(); return (| | nothrow => { match o { Some(d) => { return d; }, None => { return 9; } } })();", 9),
	"match_tail_of_a_parameter": ("return (|o: Optional<Int>| nothrow => { match o { Some(d) => { return d; }, None => { return 9; } } })(some(4));", 4),
	"match_tail_string": ("val o = some(3); val s = (| | nothrow => { match o { Some(d) => { return \"a\" + \"bc\"; }, None => { return \"\"; } } })(); return s.len;", 3),
	"match_tail_destructible": ("val o = some(3); val r = (| | nothrow => { match o { Some(d) => { return R(n = d); }, None => { return R(n = 9); } } })(); return r.n;", 3),
	"match_tail_can_throw": ("val o = none(); try { return (| | => { match o { Some(d) => { return d; }, None => { throw Boom(n = 1); } } })(); } catch { return 6; }", 6),
	"match_tail_void": ("val o = some(3); var x = 1; (| | nothrow => { match o { Some(d) => { x = d; return; }, None => { return; } } })(); return x;", 3),
	# The empty `catch` is dead code: reading `d` cannot throw, so every path returns.
	"match_tail_dead_catch": ("val o = some(3); return (| | nothrow => { match o { Some(d) => { try { return d; } catch { } }, None => { return 9; } } })();", 3),
	"match_tail_dead_catch_annotated": ("val o = some(3); return (| | nothrow -> Int => { match o { Some(d) => { try { return d; } catch { } }, None => { return 9; } } })();", 3),
	"match_tail_dead_catch_boxed": ("val cb = core.callback1(|o: Optional<Int>| nothrow => { match o { Some(d) => { try { return d; } catch { } }, None => { return 9; } } }); return cb.call(some(3));", 3),
	"match_tail_dead_catch_stored": ("val f = |o: Optional<Int>| nothrow => { match o { Some(d) => { try { return d; } catch { } }, None => { return 9; } } }; return f(some(3));", 3),
	"match_tail_dead_catch_can_throw": ("val o = some(3); try { return (| | => { match o { Some(d) => { try { return d; } catch { } }, None => { throw Boom(n = 1); } } })(); } catch { return 6; }", 3),
	"match_tail_dead_catch_string": ("val o = some(3); val s = (| | nothrow => { match o { Some(d) => { try { return \"a\" + \"bc\"; } catch { } }, None => { return \"\"; } } })(); return s.len;", 3),
	"if_tail": ("val k = 3; return (| | nothrow => { if k > 2 { return 7; } else { return 8; } })();", 7),
	"if_tail_interface": ("val k = 1; val s: Speaker = (| | nothrow => { if k > 2 { return Dog(n = 4); } else { return Dog(n = 5); } })(); return s.say();", 5),
	"block_tail": ("return (| | nothrow => { { return 6; } })();", 6),
	"loop_tail": ("var k = 3; return (| | nothrow => { while true { k += 1; if k > 9 { return k; } } })();", 10),
	"nested": ("val o = some(3); return (| | nothrow => { match o { Some(d) => { return (| | nothrow => { match o { Some(e) => { return e + d; }, None => { return 1; } } })(); }, None => { return 9; } } })();", 6),
	"generic": ("return pick(none(), 5) + pick(text(), \"x\").len;", 8),
}

# Programs that the compiler once stopped on or rejected; the return type of the lambda is not the cause.
_CAPTURE_CASES: dict[str, tuple[str, int]] = {
	"match_borrowed_capture": ("val o = some(3); return (| | nothrow -> Int => { match &o { Some(d) => { return *d; }, None => { return 9; } } })();", 3),
	"match_borrowed_capture_struct": ("val o = mk(); val a = (| | nothrow -> Int => { match &o { Some(d) => { return d.n; }, None => { return 9; } } })(); match o { Some(d) => { return a * 10 + d.s.len; }, None => { return 1; } }", 32),
	"match_mutably_borrowed_capture": ("var o = some(3); (| | nothrow => { match &mut o { Some(d) => { *d = 8; }, None => { } } })(); match o { Some(d) => { return d; }, None => { return 1; } }", 8),
	"capture_used_only_in_an_arm": ("val k = 40; return (|o: Optional<Int>| nothrow -> Int => { match o { Some(d) => { return d + k; }, None => { return 1; } } })(some(3));", 43),
	"explicit_mut_capture_assigned_through_deref": ("var xs: Array<Int> = [41, 2, 3]; val a = (| | captures(&mut xs) nothrow => { *xs = [7]; return 1; })(); return a + xs.len;", 2),
	"captured_field_array_len": ("val p = P(a = 3, xs = [1, 2]); return (| | nothrow => { return p.a * 10 + p.xs.len; })();", 32),
}


def cases_source(cases: dict[str, tuple[str, int]]) -> str:
	"""One program that runs every case and prints its name and result."""
	functions = "".join(f"fn {name}() nothrow -> Int {{ {body} }}\n" for name, (body, _expected) in cases.items())
	prints = "".join(f"\tconsole.println(f\"{name} {{{name}()}}\");\n" for name in cases)
	return f"{_PRE}{functions}pub fn main() nothrow -> Int {{\n{prints}\treturn 0;\n}}\n"


def expected_output(cases: dict[str, tuple[str, int]]) -> str:
	return "".join(f"{'destroy' + chr(10) if name == 'match_tail_destructible' else ''}{name} {value}\n" for name, (_body, value) in cases.items())


def _run_cases(tmp_path: Path, cases: dict[str, tuple[str, int]]) -> str:
	src = tmp_path / "main.drift"
	src.write_text(cases_source(cases), encoding="utf-8")
	binary = tmp_path / "bin"
	cp = _compile(src, binary)
	assert cp.returncode == 0, cp.stderr[:3000]
	run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, run.stderr
	return run.stdout


def test_unannotated_lambda_takes_its_type_from_its_returns(tmp_path: Path) -> None:
	assert _run_cases(tmp_path, _RETURN_CASES) == expected_output(_RETURN_CASES)


def test_lambda_body_reads_its_captures(tmp_path: Path) -> None:
	assert _run_cases(tmp_path, _CAPTURE_CASES) == expected_output(_CAPTURE_CASES)


@pytest.mark.parametrize(("body", "message"), [
	("val o = some(3); return (| | nothrow => { match o { Some(d) => { return d; }, None => { } } })();", "lambda must return a value on all paths"),
	("val o = some(3); return (| | nothrow -> Int => { match o { Some(d) => { return d; }, None => { } } })();", "lambda must return a value on all paths"),
	("val o = some(3); return (| | nothrow => { match o { Some(d) => { try { return may_throw(d); } catch { } }, None => { return 9; } } })();", "lambda must return a value on all paths"),
	("val k = 1; return (| | nothrow => { if k > 2 { return 7; } })();", "lambda must return a value on all paths"),
	("val k = 1; return (| | nothrow -> Int => { if k > 2 { return 7; } val q = k; })();", "lambda must return a value on all paths"),
	("val cb = core.callback0(| | nothrow => { val k = 1; if k > 2 { return 7; } }); return cb.call();", "lambda must return a value on all paths"),
	("val k = 1; return (| | nothrow -> Int => { if k > 2 { return 7; } return; })();", "non-void lambda must return a value"),
	("val k = 1; return (| | nothrow -> Int => { if k > 2 { return; } k + 1 })();", "non-void lambda must return a value"),
])
def test_lambda_with_an_exit_without_a_value_is_rejected(tmp_path: Path, body: str, message: str) -> None:
	src = tmp_path / "main.drift"
	src.write_text(f"{_PRE}pub fn main() nothrow -> Int {{ {body} }}\n", encoding="utf-8")
	binary = tmp_path / "bin"
	cp = _compile(src, binary)
	assert cp.returncode != 0 and not binary.exists()
	assert cp.stderr.count(message) == 1 and "E-LAMBDA-MISSING-RETURN" in cp.stderr, cp.stderr[:3000]
	assert "internal" not in cp.stderr and "Traceback" not in cp.stderr, cp.stderr[:3000]
