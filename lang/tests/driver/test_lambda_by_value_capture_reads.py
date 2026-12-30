# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A lambda that copies or shares a captured value reads it where the lambda is created (spec §4.1, §22.2.2).

The borrow checker checked by-value captures only when they move.  After `take(move g)`, a boxed lambda that reads the
Copy field `g.n` (it captures a copy of the field), `captures(copy x)` and `captures(share x)` of a moved value compiled
and read what the move had left behind.  A `captures(..)` item is checked like the same read outside a lambda, an
implicit field read like the shared borrow that an immediately invoked lambda takes, with the same diagnostics.
"""
from __future__ import annotations

import fcntl
import os
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_borrowcheck_lambda_bodies import _PRE, _assert_each_site_rejected, _compile, _errors, _fn

_RUN = "fn run(f: core.Callback0<Int>) nothrow -> Int { return f.call(); }"
_SET = "fn set(d: &mut D, n: Int) nothrow -> Int { d.n = n; return n; }"
_TAKE = "fn take(n: Int) nothrow -> Int { return n; }"

_MOVED_X = "use after move of 'x'"
_BORROW_OF_MOVED_D = "cannot borrow from moved or uninitialized 'd'"
_BORROWED_D = "cannot take shared borrow while mutable borrow active on 'd'"

# site -> (one-line declaration, message of the one expected error).
_REJECTED: dict[str, tuple[str, str]] = {
	# The shape of the report: a field of a type with a destructor, read by a boxed lambda.
	"field": (_fn("field", "val d = mk(4); val a = eat(move d); return a + run(| | => d.n);"), _BORROW_OF_MOVED_D),
	"field_of_string_type": (_fn("field_of_string_type", "val d = mk(4); val a = eat(move d); return a + run(| | => { val t = d.s; return t.byte_length(); });"), _BORROW_OF_MOVED_D),
	"field_in_stored_callback": (_fn("field_in_stored_callback", "val d = mk(4); val a = eat(move d); val cb = core.callback0(| | nothrow => d.n); return a + cb.call();"), _BORROW_OF_MOVED_D),
	"field_in_nested_lambda": (_fn("field_in_nested_lambda", "val d = mk(4); val a = eat(move d); return a + run(| | => run(| | => d.n));"), _BORROW_OF_MOVED_D),
	"field_in_block_body": (_fn("field_in_block_body", "val d = mk(4); val a = eat(move d); return a + run(| | => { return d.n; });"), _BORROW_OF_MOVED_D),
	"field_moved_on_one_path": (_fn("field_moved_on_one_path", "val d = mk(4); var a = 0; if yes(d.n) { a = eat(move d); } return a + run(| | => d.n);"), _BORROW_OF_MOVED_D),
	"field_in_spawned_lambda": (_fn("field_in_spawned_lambda", "val d = mk(4); val a = eat(move d); var vt = conc.spawn(| | nothrow => { return d.n; }); match vt.join() { Ok(v) => { return a + v; }, Err(e) => { return 1; } }"), _BORROW_OF_MOVED_D),
	# The same omission with a `captures(..)` list, boxed and immediately invoked.
	"copy_list": (_fn("copy_list", "val x = 4; val a = take(move x); return a + run(| | captures(copy x) => x);"), _MOVED_X),
	"copy_list_immediate": (_fn("copy_list_immediate", "val x = 4; val a = take(move x); return a + (| | captures(copy x) nothrow => x)();"), _MOVED_X),
	"share_list": (_fn("share_list", "val x = conc.arc(4); val a = eat_arc(move x); return a + run(| | captures(share x) => *x.get());"), _MOVED_X),
	"share_list_immediate": (_fn("share_list_immediate", "val x = conc.arc(4); val a = eat_arc(move x); return a + (| | captures(share x) nothrow => *x.get())();"), _MOVED_X),
	# A copy is a read for live borrows too.
	"field_while_mutably_borrowed": (_fn("field_while_mutably_borrowed", "var d = mk(4); val r = &mut d; val a = run(| | => d.n); return a + set(r, 2);"), _BORROWED_D),
	"copy_list_while_mutably_borrowed": (_fn("copy_list_while_mutably_borrowed", "var x = 4; val r = &mut x; val a = run(| | captures(copy x) => x); bump(r); return a;"), "cannot read 'x' while it is mutably borrowed"),
}

# In the body of a lambda: checked when that body is lowered, which needs a compile without errors in the functions above.
_REJECTED_IN_BODY: dict[str, tuple[str, str]] = {
	"boxed_in_boxed": (_fn("boxed_in_boxed", "return run(| | => { val d = mk(4); val a = eat(move d); return a + run(| | => d.n); });"), _BORROW_OF_MOVED_D),
	"boxed_in_immediate": (_fn("boxed_in_immediate", "return (| | nothrow => { val d = mk(4); val a = eat(move d); return a + run(| | => d.n); })();"), _BORROW_OF_MOVED_D),
	"captured_then_moved": (_fn("captured_then_moved", "val d = mk(4); return run(| | captures(move d) => { val a = eat(move d); return a + run(| | => d.n); });"), _BORROW_OF_MOVED_D),
}


@pytest.mark.parametrize("sites", [_REJECTED, _REJECTED_IN_BODY], ids=["in_function", "in_lambda_body"])
def test_by_value_capture_of_an_unreadable_value_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str], sites: dict[str, tuple[str, str]]) -> None:
	helpers = {"run": _RUN, "set": _SET, "take": _TAKE}
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {**helpers, **{site: code for site, (code, _message) in sites.items()}})
	helper_errors = [error for name in helpers for error in by_site.pop(name)]
	_assert_each_site_rejected(rc, by_site, elsewhere + helper_errors, sites)
	assert {site: len(errors) for site, errors in by_site.items()} == {site: 1 for site in sites}


# The body that reads a captured place it must not read, by boxed and by immediately invoked lambda.
_IN_BOTH_FORMS: dict[str, tuple[str, str]] = {
	"moved": ("val d = mk(4); val a = eat(move d); return a + {read};", _BORROW_OF_MOVED_D),
	"moved_on_one_path": ("val d = mk(4); var a = 0; if yes(d.n) {{ a = eat(move d); }} return a + {read};", _BORROW_OF_MOVED_D),
	"mutably_borrowed": ("var d = mk(4); val r = &mut d; val a = {read}; return a + set(r, 2);", _BORROWED_D),
}


def test_boxed_and_immediate_lambda_give_the_same_diagnostic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The same implicit read `d.n` of the same owner: same message, same code, one error each."""
	reads = {"boxed": "run(| | => d.n)", "immediate": "(| | nothrow => d.n)()"}
	helpers = {"run": _RUN, "set": _SET}
	sites = {f"{case}_{form}": _fn(f"{case}_{form}", body.format(read=read)) for case, (body, _message) in _IN_BOTH_FORMS.items() for form, read in reads.items()}
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {**helpers, **sites})
	assert rc != 0 and not elsewhere
	for case, (_body, message) in _IN_BOTH_FORMS.items():
		boxed, immediate = ([(e["phase"], e["message"], e["code"]) for e in by_site[f"{case}_{form}"]] for form in reads)
		assert boxed == immediate
		assert [(phase, text) for phase, text, _code in boxed] == [("borrowcheck", message)]


# Valid: case -> (body of the case function, exit code, times `destroy` is printed).
_ACCEPTED: dict[str, tuple[str, int, int]] = {
	"field_read_before_the_move": ("val d = mk(4); val a = run(| | => d.n); return a * 10 + eat(move d);", 44, 1),
	"callback_with_the_copy_outlives_the_move": ("val d = mk(4); val cb = core.callback0(| | nothrow => take(d.n)); val a = eat(move d); return a * 10 + cb.call();", 44, 1),
	"string_field_copy_outlives_the_move": ("val d = mk(4); val cb = core.callback0(| | nothrow => { val t = d.s; return t.byte_length(); }); val a = eat(move d); return a * 10 + cb.call();", 44, 1),
	"assigned_again_after_the_move": ("var d = mk(4); val a = eat(move d); d = mk(2); return a * 10 + run(| | => d.n);", 42, 2),
	"moved_on_the_returning_path": ("val d = mk(4); if d.n > 5 { return eat(move d); } return run(| | => d.n);", 4, 1),
	"after_the_mutable_borrow_ended": ("var d = mk(4); val r = &mut d; val a = set(r, 2); return a * 10 + run(| | => d.n);", 22, 1),
	"beside_a_mutable_borrow_of_another_field": ("var p = P(a = 3, b = \"q\" + \"r\", xs = [1, 2]); val r = &mut p.xs; val a = run(| | => p.a); return a * 10 + grow(r);", 33, 0),
	"field_of_a_match_binder": ("match mko() { Some(d) => { return run(| | => d.n); }, None => { return 9; } }", 3, 1),
	"copy_list_before_the_move": ("val x = 4; val cb = core.callback0(| | captures(copy x) nothrow => x); val a = take(move x); return a * 10 + cb.call();", 44, 0),
	"share_list_before_the_move": ("val x = conc.arc(4); val cb = core.callback0(| | captures(share x) nothrow => *x.get()); val a = eat_arc(move x); return a * 10 + cb.call();", 44, 0),
}


def accepted_source() -> str:
	"""One program with every accepted case; case number i (from 1) runs when the program gets i - 1 arguments."""
	functions = "".join(f"fn case_{name}() nothrow -> Int {{ {body} }}\n" for name, (body, _exit_code, _destroys) in _ACCEPTED.items())
	picks = "".join(f"\tif argv.len == {i} {{ return case_{name}(); }}\n" for i, name in enumerate(_ACCEPTED, start=1))
	return f"{_PRE}{_RUN}\n{_SET}\n{_TAKE}\n{functions}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 99;\n}}\n"


@pytest.fixture(scope="session")
def accepted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""The program with every accepted case, compiled once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "lambda_by_value_capture_reads"
	work.mkdir(exist_ok=True)
	with open(work / "lock", "w", encoding="utf-8") as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		if not (work / "compiled").exists():
			src = work / "main.drift"
			src.write_text(accepted_source(), encoding="utf-8")
			cp = _compile(src, work / "bin")
			assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:3000]}\nstderr:\n{cp.stderr[:3000]}"
			(work / "compiled").write_text("", encoding="utf-8")
	return work / "bin"


@pytest.mark.parametrize("case", list(_ACCEPTED))
def test_by_value_capture_of_a_readable_value_compiles_and_runs(accepted_bin: Path, case: str) -> None:
	_body, exit_code, destroys = _ACCEPTED[case]
	run = subprocess.run([str(accepted_bin), *["x"] * list(_ACCEPTED).index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), run.stderr
