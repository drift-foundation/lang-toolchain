# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`self` is checked for use after move like a binding of any other name (spec §1.3).

The borrow checker called every place whose base was named `self` valid, whatever had happened to it: a method that took
`self` by value could move it and read it, and a `&self` or `&mut self` method could read or write through the reference after a
boxed lambda took it.  Such a program compiled and aborted ("String tombstone observed", "malformed String handle").  A
binding with the name of a module-level `const` was exempt in the same way.

Each rejected method has a twin with another parameter name: both must report the same error.
"""
from __future__ import annotations

import fcntl
import os
import re
import subprocess
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_borrowcheck_lambda_bodies import _PRE, _assert_each_site_rejected, _compile, _errors

_HELPERS = {
	"run": "fn run(f: core.Callback0<Int>) nothrow -> Int { return f.call(); }",
	"inc": "fn inc(h: &mut D) nothrow -> Void { h.n = h.n + 1; }",
	"size": "fn size(s: &String) nothrow -> Int { return s.byte_length(); }",
	"eat_opt": "fn eat_opt(o: Optional<D>) nothrow -> Int { return match o { Some(d) => { d.n }, None => { 0 } }; }",
	"shadowed": 'const shadowed: String = "zz";',
	"eat_text": "fn eat_text(s: String) nothrow -> Int { return s.byte_length(); }",
}

_MOVED = "use after move of 'self'"
_GONE = "cannot borrow from moved or uninitialized 'self'"
_BORROWED = "cannot move 'self' while borrowed"

# case -> (receiver, body, message of the one expected error).
_REJECTED: dict[str, tuple[str, str, str]] = {
	# The three shapes of the finding.
	"by_value_borrowed_after_the_move": ("self: D", "val a = eat(move self); return a * 10 + self.s.byte_length();", _GONE),
	"exclusive_read_after_a_callback_took_it": ("self: &mut D", "val cb = core.callback0(| | nothrow => { inc(self); return 5; }); cb.call(); return self.n;", _MOVED),
	"exclusive_written_after_a_callback_took_it": ("self: &mut D", "val k = run(| | => peek(self)); self.n = 3; return k;", _MOVED),
	# A receiver taken by value.
	"by_value_field_read": ("self: D", "val a = eat(move self); return a * 10 + self.n;", _MOVED),
	"by_value_moved_twice": ("self: D", "val a = eat(move self); return a * 10 + eat(move self);", _MOVED),
	"by_value_moved_on_one_path": ("self: D", "var a = 0; if yes(self.n) { a = eat(move self); } return a * 10 + self.n;", _MOVED),
	"by_value_moved_in_a_loop": ("self: D", "var a = 0; var i = 0; while i < 2 { a = a + eat(move self); i = i + 1; } return a;", _MOVED),
	"by_value_moved_in_a_try": ("self: D", "var a = 0; try { a = eat(move self); a = a + thr(6); } catch { a = self.n; } return a;", _MOVED),
	"by_value_moved_into_a_binding": ("self: D", "val t = move self; return t.n * 10 + self.n;", _MOVED),
	"by_value_captured_by_move": ("self: D", "val cb = core.callback0(| | captures(move self) nothrow => peek(self)); return cb.call() * 10 + self.n;", _MOVED),
	"by_value_moved_while_a_callback_borrows_it": ("self: D", "val cb = core.callback0(| | nothrow => self.s.byte_length()); val a = eat(move self); return a * 10 + cb.call();", _BORROWED),
	"by_value_moved_in_a_lambda_body": ("self: D", "val cb = core.callback0(| | captures(move self) nothrow => { val a = eat(move self); return a * 10 + self.n; }); return cb.call();", _MOVED),
	# A `&mut` receiver.
	"exclusive_read_after_an_explicit_capture": ("self: &mut D", "val k = run(| | captures(move self) => { self.n = 7; return 1; }); return k + self.n;", _MOVED),
	"exclusive_taken_by_two_callbacks": ("self: &mut D", "val a = run(| | => peek(self)); val b = run(| | => peek(self)); return a + b;", _MOVED),
	# A `&` receiver that a boxed lambda without a capture list uses as a whole is moved into it as well.
	"shared_read_after_a_callback_took_it": ("self: &D", "val f = core.callback0(| | nothrow => peek(self)); val k = f.call(); return k * 10 + self.n;", _MOVED),
	"shared_taken_by_two_callbacks": ("self: &D", "val a = run(| | => peek(self)); return a * 10 + run(| | => peek(self));", _MOVED),
}


# A free function of the same body, with the receiver called `h`.
def _twin(case: str, receiver: str, body: str) -> str:
	return re.sub(r"\bself\b", "h", f"fn twin_{case}({receiver}) nothrow -> Int {{ {body} }}")


def test_a_use_of_self_after_its_move_is_rejected_like_any_other_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	sites: dict[str, tuple[str, str]] = {}
	for case, (receiver, body, message) in _REJECTED.items():
		sites[f"method_{case}"] = (f"implement D {{ pub fn method_{case}({receiver}) nothrow -> Int {{ {body} }} }}", message)
		sites[f"twin_{case}"] = (_twin(case, receiver, body), message.replace("'self'", "'h'"))
	sites["trait_method"] = ("trait Twice { fn twice(self: Self) nothrow -> Int; } implement Twice for D { pub fn twice(self: D) nothrow -> Int { val a = eat(move self); return a * 10 + self.n; } }", _MOVED)
	sites["generic_method"] = ("struct G<T> { pub t: T, pub d: D } implement<T> G<T> { pub fn twice(self: G<T>) nothrow -> Int { val o = move self; return o.d.n * 10 + self.d.n; } }", _MOVED)
	sites["match_borrowed"] = ("trait Pick { fn pick(self: Self) nothrow -> Int; } implement Pick for Optional<D> { pub fn pick(self: Optional<D>) nothrow -> Int { val a = eat_opt(move self); return a + peek_o(self); } }", _GONE)
	# The other name that was exempt.
	sites["local_named_like_a_const"] = ('fn local_named_like_a_const() nothrow -> Int { val shadowed = "a" + "b"; val a = eat_text(move shadowed); return a * 10 + shadowed.byte_length(); }', "cannot borrow from moved or uninitialized 'shadowed'")
	sites["parameter_named_like_a_const"] = ("fn parameter_named_like_a_const(shadowed: String) nothrow -> Int { val a = eat_text(move shadowed); return a + eat_text(move shadowed); }", "use after move of 'shadowed'")
	rc, by_site, elsewhere = _errors(tmp_path, capsys, {**_HELPERS, **{site: code for site, (code, _message) in sites.items()}})
	helper_errors = [error for name in _HELPERS for error in by_site.pop(name)]
	assert {site: [e["message"] for e in errors] for site, errors in by_site.items()} == {site: [message] for site, (_code, message) in sites.items()}
	_assert_each_site_rejected(rc, by_site, elsewhere + helper_errors, sites)


# Valid: case -> (receiver, body, exit code, times `destroy` is printed).  Each method is called on `mk(4)`: `n` is 4, `s` has 4 bytes.
_ACCEPTED: dict[str, tuple[str, str, int, int]] = {
	"by_value_read_before_the_move": ("self: D", "val k = self.n + self.s.byte_length(); return k * 10 + eat(move self);", 84, 1),
	"by_value_never_moved": ("self: D", "return self.n * 10 + peek(self) + peek(self);", 48, 1),
	"by_value_moved_on_each_path": ("self: D", "if yes(self.n) { return eat(move self); } return eat(move self) + 1;", 4, 1),
	"by_value_moved_on_one_path_and_not_used": ("self: D", "var a = 1; if yes(self.n) { a = eat(move self); } return a;", 4, 1),
	"by_value_assigned_after_the_move": ("var self: D", "val a = eat(move self); self = mk(2); return a * 10 + self.n;", 42, 2),
	"by_value_assigned_in_a_loop": ("var self: D", "var a = 0; var i = 0; while i < 3 { a = a * 10 + eat(move self); self = mk(i); i = i + 1; } return a / 10 + self.n;", 42, 4),
	"by_value_borrowed_by_a_callback_then_moved": ("self: D", "val cb = core.callback0(| | nothrow => self.s.byte_length()); val k = cb.call(); return k * 10 + eat(move self);", 44, 1),
	"by_value_owned_by_a_callback": ("self: D", "val cb = core.callback0(| | captures(move self) nothrow => self.n + self.s.byte_length()); return cb.call() + cb.call();", 16, 1),
	"by_value_moved_in_an_immediate_lambda_body": ("self: D", "return (| | captures(move self) nothrow => { val k = self.n; return k * 10 + eat(move self); })();", 44, 1),
	"shared_read_and_reborrowed": ("self: &D", "val r = &self.s; val k = peek(self) + peek(self); return k * 10 + r.byte_length() + self.n;", 88, 1),
	"shared_copied_into_callbacks": ("self: &D", "val f = core.callback0(| | captures(copy self) nothrow => peek(self)); val k = run(| | captures(copy self) => self.n); return f.call() * 10 + k + self.n;", 48, 1),
	"shared_used_before_a_callback_takes_it": ("self: &D", "val k = self.n; val f = core.callback0(| | nothrow => peek(self)); return k * 10 + f.call();", 44, 1),
	"shared_field_borrowed_by_a_lambda": ("self: &D", "val k = (| | nothrow => size(self.s) + peek(self))(); return k * 10 + self.n;", 84, 1),
	"exclusive_reborrowed_and_written": ("self: &mut D", "inc(self); inc(self); self.n = self.n + 1; val r = &mut self.n; bump(r); return self.n * 10 + peek(self);", 88, 1),
	"exclusive_in_an_immediate_lambda": ("self: &mut D", "val k = (| | nothrow => { self.n = 6; return peek(self); })(); self.n = self.n + 1; return k * 10 + self.n;", 67, 1),
	"exclusive_used_before_a_callback_takes_it": ("self: &mut D", "self.n = 6; val k = self.n; return k * 10 + run(| | => { inc(self); return peek(self); });", 67, 1),
	"exclusive_whole_value_written": ("self: &mut D", "*self = mk(2); self.s = \"a\" + \"b\"; return self.n * 10 + self.s.byte_length();", 22, 2),
	"exclusive_calls_other_methods": ("self: &mut D", "self.grow_by(2); self.grow_by(1); return self.look() * 10 + self.look();", 77, 1),
}


def accepted_source() -> str:
	"""One program with every accepted case; case number i (from 1) runs when the program gets i - 1 arguments."""
	methods = ["pub fn grow_by(self: &mut D, k: Int) nothrow -> Void { self.n = self.n + k; }", "pub fn look(self: &D) nothrow -> Int { return self.n; }"]
	methods += [f"pub fn case_{name}({receiver}) nothrow -> Int {{ {body} }}" for name, (receiver, body, _exit_code, _destroys) in _ACCEPTED.items()]
	functions = "".join(f"fn run_{name}() nothrow -> Int {{ var d = mk(4); return {'d' if '&' in receiver else '(move d)'}.case_{name}(); }}\n" for name, (receiver, _body, _exit_code, _destroys) in _ACCEPTED.items())
	picks = "".join(f"\tif argv.len == {i} {{ return run_{name}(); }}\n" for i, name in enumerate(_ACCEPTED, start=1))
	joined = "\n\t".join(methods)
	helpers = "\n".join(_HELPERS.values())
	return f"{_PRE}{helpers}\nimplement D {{\n\t{joined}\n}}\n{functions}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 99;\n}}\n"


@pytest.fixture(scope="session")
def accepted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""The program with every accepted case, compiled once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "use_after_move_of_self"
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
def test_a_valid_use_of_self_compiles_and_runs(accepted_bin: Path, case: str) -> None:
	_receiver, _body, exit_code, destroys = _ACCEPTED[case]
	run = subprocess.run([str(accepted_bin), *["x"] * list(_ACCEPTED).index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (exit_code, "destroy\n" * destroys), run.stderr
