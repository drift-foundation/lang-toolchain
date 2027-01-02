# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`=` writes what `op=` may write: the storage of a `var`, or a place behind `&mut` references (spec §3, §3.9, §4.1, §12.2).

A plain assignment did not look at the declaration of the binding.  `val n = 7; n = 8;` made n 8, an assignment to a `const` or to
a `val` captured with `captures(move n)` was lost, and `table[0] = 8` for a `const` table crashed the compiler.

`op=` looked, but took `r.n += 1` for a write to the binding `r` when `r` is a reference: with `val r: &mut S` it was an error,
and with `var r: &S` it wrote through the shared reference.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

_IMMUTABLE = "cannot assign through an immutable binding; declare it with `var`"
_SHARED = "cannot assign through a shared reference (&T); the place is read-only — use a `&mut` reference to mutate"
_SHARED_DEREF = "cannot assign through *p unless p is a mutable reference (&mut T)"

_PRE = """module main;
import std.core as core;
struct In { pub k: Int }
struct S { pub n: Int, pub t: In }
struct W { pub r: &mut S }
struct V { pub r: &Int }
error Boom { k: Int }
fn mk(k: Int) nothrow -> S { return S(n = k, t = In(k = k)); }
fn some(k: Int) nothrow -> Optional<Int> { return Optional::Some(k); }
fn seven() nothrow -> Int { return 7; }
fn eight() nothrow -> Int { return 8; }
"""

# case -> (items before the case function, its body, the message).  Every body is one line, which the diagnostic must name.
_REJECTED: dict[str, tuple[str, str, str]] = {
	"val": ("", "val n: Int = 7; n = 8; return n;", _IMMUTABLE),
	"val_op": ("", "val n: Int = 7; n += 1; return n;", _IMMUTABLE),
	"val_with_a_destructor": ("", 'val s = "ab" + "c"; s = "d" + "e"; return s.byte_length();', _IMMUTABLE),
	"val_function_value": ("", "val f: Fn() nothrow -> Int = seven; f = eight; return f();", _IMMUTABLE),
	"val_field": ("", "val s = mk(7); s.n = 8; return s.n;", _IMMUTABLE),
	"val_nested_field": ("", "val s = mk(7); s.t.k = 8; return s.t.k;", _IMMUTABLE),
	"val_element": ("", "val xs = [7, 7]; xs[0] = 8; return xs[0];", _IMMUTABLE),
	"val_element_field": ("", "val xs = [mk(7)]; xs[0].n = 8; return xs[0].n;", _IMMUTABLE),
	"val_reference_rebound": ("", "val a = 7; val b = 8; val r = &a; r = &b; return *r;", _IMMUTABLE),
	"val_reference_field_rebound": ("", "var a = mk(7); var b = mk(8); val w = W(r = &mut a); w.r = &mut b; return w.r.n;", _IMMUTABLE),
	"const": ("", "const N: Int = 7; N = 8; return N;", _IMMUTABLE),
	"const_element": ("", "const T: Array<Int> = [7, 7]; T[0] = 8; return T[0];", _IMMUTABLE),
	"parameter": ("fn f_parameter(p: Int) nothrow -> Int { p = 8; return p; }", "return f_parameter(7);", _IMMUTABLE),
	"parameter_field": ("fn f_parameter_field(p: S) nothrow -> Int { p.n = 8; return p.n; }", "return f_parameter_field(mk(7));", _IMMUTABLE),
	"self_by_value": ("implement S { pub fn set(self: S) nothrow -> Int { self.n = 8; return self.n; } }", "return mk(7).set();", _IMMUTABLE),
	"self_by_mutable_reference_rebound": ("implement S { pub fn redirect(self: &mut S, o: &mut S) nothrow -> Int { self = &mut *o; self.n = 8; return 1; } }", "var s = mk(7); var o = mk(7); val k = s.redirect(o); return s.n;", _IMMUTABLE),
	"self_rebound_in_a_lambda": ("implement S { pub fn redirect_in(self: &mut S, o: &mut S) nothrow -> Int { return (| | nothrow => { self = &mut *o; return 1; })(); } }", "var s = mk(7); var o = mk(7); val k = s.redirect_in(o); return s.n;", _IMMUTABLE),
	"parameter_reference_rebound": ("fn f_redirect(r: &mut S, o: &mut S) nothrow -> Int { r = &mut *o; r.n = 8; return 1; }", "var s = mk(7); var o = mk(7); val k = f_redirect(s, o); return s.n;", _IMMUTABLE),
	"generic": ("fn f_generic<A>(p: A, q: A) nothrow -> A require A is core.Copy { val z = p; z = q; return z; }", "return f_generic(7, 8);", _IMMUTABLE),
	"lambda_parameter": ("", "val g = | p: Int | nothrow => { p = 8; return p; }; return g(7);", _IMMUTABLE),
	"callback_parameter": ("", "val g = core.callback1(| p: Int | nothrow => { p = 8; return p; }); return g.call(7);", _IMMUTABLE),
	"match_binder": ("", "match some(7) { Some(x) => { x = 8; return x; }, None => { return 1; } }", _IMMUTABLE),
	"loop_variable": ("", "var t = 0; for x in [7, 7] { val r = &t; x = r; t = t + 1; } return t;", _IMMUTABLE),
	"counted_loop_variable": ("", "var t = 0; for val i = 0; i < 3; i = i + 1 { t = t + i; } return t;", _IMMUTABLE),
	"catch_binder": ("", "try { throw Boom(k = 1); } catch main:Boom(e) { e.k = 4; return 3; } catch { return 4; } return 1;", _IMMUTABLE),
	"captured_implicitly": ("", "val n: Int = 7; return (| | nothrow => { n = 8; return n; })();", _IMMUTABLE),
	"captured_by_move": ("", "val n: Int = 7; return (| | captures(move n) nothrow => { n = 8; return n; })();", _IMMUTABLE),
	"captured_by_mutable_borrow": ("", "val n: Int = 7; val k = (| | captures(&mut n) nothrow => { n = 8; return 1; })(); return n;", _IMMUTABLE),
	"callback_captured_by_move": ("", "val n: Int = 7; val g = core.callback0(| | captures(move n) nothrow => { n = 8; return n; }); return g.call();", _IMMUTABLE),
	"callback_captured_by_copy": ("", "val n: Int = 7; val g = core.callback0(| | captures(copy n) nothrow => { n = 8; return n; }); return g.call();", _IMMUTABLE),
	"callback_captured_const": ("", "const N: Int = 7; val g = core.callback0(| | captures(copy N) nothrow => { N = 8; return N; }); return g.call();", _IMMUTABLE),
	"nested_callback": ("", "val n: Int = 7; val g = core.callback0(| | captures(move n) nothrow => { val h = core.callback0(| | captures(copy n) nothrow => { n = 8; return n; }); return h.call(); }); return g.call();", _IMMUTABLE),
	"shared_reference": ("", "val a = 7; val r = &a; r = 8; return a;", _SHARED),
	"shared_reference_var": ("", "val a = 7; var r = &a; r = 8; return a;", _SHARED),
	"shared_reference_field": ("", "var s = mk(7); var r = &s; r.n = 8; return s.n;", _SHARED),
	"shared_reference_field_op": ("", "var s = mk(7); var r = &s; r.n += 1; return s.n;", _SHARED),
	"shared_reference_in_a_field": ("", "val a = 7; var w = V(r = &a); w.r = 8; return a;", _SHARED),
	"shared_reference_behind_a_mutable_one": ("", "val a = 7; var r = &a; val q = &mut r; *q = 8; return a;", _SHARED),
	"shared_reference_deref": ("", "var a = 7; val r = &a; *r = 8; return a;", _SHARED_DEREF),
	"shared_reference_deref_op": ("", "var a = 7; val r = &a; *r += 1; return a;", _SHARED_DEREF),
}

# A `val` captured by a callback, when only its field is written: the check of the callback's own body reports it.
_REJECTED_IN_CALLBACK_BODY = "val s = mk(7); val g = core.callback0(| | captures(move s) nothrow => { s.n = 8; return s.n; }); return g.call();"

# case -> (items before the case function, its body, exit code)
_ACCEPTED: dict[str, tuple[str, str, int]] = {
	"var": ("", "var n: Int = 7; n = 8; return n;", 8),
	"var_shadows_a_val": ("", "val n = 7; if n == 7 { var n = 1; n = 8; return n; } return n;", 8),
	"var_field_and_element": ("", "var s = mk(7); var xs = [1, 2]; s.t.k = 8; xs[1] = 9; return s.t.k * 10 + xs[1];", 89),
	"var_reference_rebound": ("", "val a = 7; val b = 8; var r = &a; r = &b; return *r * 10 + a;", 87),
	"var_parameter": ("fn g_parameter(var p: Int) nothrow -> Int { p = p + 1; return p; }", "return g_parameter(7);", 8),
	"var_lambda_parameter": ("", "val g = | var p: Int | nothrow => { p = 8; return p; }; return g(7);", 8),
	"var_match_binder": ("", "match some(7) { Some(var x) => { x = 8; return x; }, None => { return 1; } }", 8),
	"var_counted_loop_variable": ("", "var t = 0; for var i = 0; i < 4; i = i + 1 { t = t + i; } return t;", 6),
	"var_captured": ("", "var n: Int = 7; val k = (| | nothrow => { n = 8; return 1; })(); return n * 10 + k;", 81),
	"var_captured_by_mutable_borrow": ("", "var n: Int = 7; val k = (| | captures(&mut n) nothrow => { n = 8; *n = *n + 1; return 1; })(); return n * 10 + k;", 91),
	"mutable_self": ("implement S { pub fn bump(self: &mut S) nothrow -> Int { self.n = 8; self.t.k += 1; return 1; } }", "var s = mk(7); val k = s.bump(); return s.n * 10 + s.t.k;", 88),
	"var_self_by_mutable_reference_rebound": ("implement S { pub fn redirect(var self: &mut S, o: &mut S) nothrow -> Int { self = &mut *o; self.n = 8; return 1; } }", "var s = mk(7); var o = mk(6); val k = s.redirect(o); return s.n * 10 + o.n;", 78),
	"var_parameter_reference_rebound": ("fn g_redirect(var r: &mut S, o: &mut S) nothrow -> Int { r = &mut *o; r.n = 8; return 1; }", "var s = mk(7); var o = mk(6); val k = g_redirect(s, o); return s.n * 10 + o.n;", 78),
	# The binding of the reference is a `val`; the write goes to the `var` behind it.
	"mutable_reference": ("", "var n = 7; val r = &mut n; *r = 8; return n;", 8),
	"mutable_reference_written_by_name": ("fn g_by_name(x: &mut Int) nothrow -> Void { x = 8; }", "var n = 7; g_by_name(n); return n;", 8),
	"mutable_self_used": ("implement S { pub fn plus(self: &mut S) nothrow -> Void { self.n += 1; } pub fn all(self: &mut S) nothrow -> Int { self.plus(); (| | nothrow => { self.t.k = 9; self.plus(); return 1; })(); val r = &mut *self; r.n += 1; val m = &mut self.t; m.k += 1; return 1; } pub fn whole(self: &mut S) nothrow -> Void { self = mk(3); } }", "var s = mk(5); val k = s.all(); var o = mk(1); o.whole(); return s.n * 10 + s.t.k + o.n;", 93),
	"mutable_reference_field": ("", "var s = mk(7); val r = &mut s; r.n = 8; r.t.k = 9; return s.n * 10 + s.t.k;", 89),
	"mutable_reference_field_op": ("", "var s = mk(7); val r = &mut s; r.n += 1; r.t.k *= 2; return s.n * 10 + s.t.k;", 94),
	"mutable_reference_element": ("", "var xs = [7, 7]; val r = &mut xs; r[0] = 8; r[1] += 2; return xs[0] * 10 + xs[1];", 89),
	"mutable_reference_element_field": ("", "var xs = [mk(7)]; val r = &mut xs; r[0].n = 8; r[0].t.k += 2; return xs[0].n * 10 + xs[0].t.k;", 89),
	"mutable_reference_in_a_field": ("", "var s = mk(7); val w = W(r = &mut s); w.r.n = 8; w.r.t.k += 2; return s.n * 10 + s.t.k;", 89),
	"mutable_reference_in_a_field_deref": ("", "var s = mk(7); val w = W(r = &mut s); *w.r = mk(8); (*w.r).n += 1; return s.n * 10 + s.t.k;", 98),
	"mutable_reference_captured": ("", "var s = mk(7); val r = &mut s; val k = (| | nothrow => { r.n = 8; r.t.k += 2; return 1; })(); return s.n * 10 + s.t.k;", 89),
	"reference_behind_a_mutable_one": ("", "val a = 7; val b = 8; var r = &a; val q = &mut r; *q = &b; return *r;", 8),
	"mutable_reference_behind_a_mutable_one": ("", "var a = 7; var r = &mut a; val q = &mut r; **q = 8; return a;", 8),
}


def _driftc(root: Path, source: str) -> tuple[int, list[dict]]:
	(root / "main.drift").write_text(source, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(root), str(root / "main.drift"), "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "-o", str(root / "bin"), "--json"],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.stdout.startswith("{"), f"no diagnostics:\nstdout:\n{cp.stdout[-3000:]}\nstderr:\n{cp.stderr[-3000:]}"
	return cp.returncode, json.loads(cp.stdout)["diagnostics"]


def test_rejected(tmp_path: Path) -> None:
	"""One program with every case, each on a line of its own, so a case that is accepted shows by its name."""
	lines = _PRE.splitlines()
	case_at: dict[int, str] = {}
	for name, (items, body, _message) in _REJECTED.items():
		lines.append(f"{items} fn case_{name}() nothrow -> Int {{ {body} }}")
		case_at[len(lines)] = name
	returncode, diagnostics = _driftc(tmp_path, "\n".join([*lines, "pub fn main() nothrow -> Int { return 0; }"]) + "\n")
	reported: dict[str, list[str]] = {}
	for d in diagnostics:
		reported.setdefault(case_at.get(d["line"], f"line {d['line']}"), []).append(d["message"])
	assert returncode != 0
	assert reported == {name: [message] for name, (_items, _body, message) in _REJECTED.items()}


def test_rejected_in_the_body_of_a_callback(tmp_path: Path) -> None:
	returncode, diagnostics = _driftc(tmp_path, f"{_PRE}pub fn main() nothrow -> Int {{ {_REJECTED_IN_CALLBACK_BODY} }}\n")
	assert returncode != 0
	assert {d["message"] for d in diagnostics} == {_IMMUTABLE}


def test_accepted_and_run(tmp_path: Path) -> None:
	functions = "".join(f"{items}\nfn case_{name}() nothrow -> Int {{ {body} }}\n" for name, (items, body, _exit_code) in _ACCEPTED.items())
	picks = "".join(f"\tif argv.len == {i} {{ return case_{name}(); }}\n" for i, name in enumerate(_ACCEPTED, start=1))
	returncode, diagnostics = _driftc(tmp_path, f"{_PRE}{functions}pub fn main(argv: Array<String>) nothrow -> Int {{\n{picks}\treturn 199;\n}}\n")
	assert (returncode, diagnostics) == (0, [])
	exit_codes = {name: subprocess.run([str(tmp_path / "bin"), *["x"] * i], capture_output=True, timeout=sanitizer_timeout(30)).returncode for i, name in enumerate(_ACCEPTED)}
	assert exit_codes == {name: exit_code for name, (_items, _body, exit_code) in _ACCEPTED.items()}
