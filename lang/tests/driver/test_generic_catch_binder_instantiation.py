# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A catch binder read in a GENERIC function, or in a method of a generic type (LANGUAGE_BUG regressions).

The type checker gives a catch binder a fresh id at every check and writes that id into the arm and into the reads of
the binder in the arm.  The body of an instantiation was made from the template's body by normalization, which builds
new arms and keeps the expressions below them: the template and its instantiation then had two arms and ONE read.  The
instantiation's check wrote its id into that read, and the template's arm kept the id of the template's own check.  The
borrow checker, which also checks the template, found a read of a binding that no arm had initialized:
`use of uninitialized 'e'`.

Each program here is compiled in full and run.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc import stage1 as H
from lang.driftc.borrow_checker_pass import BorrowChecker
from lang.driftc.driftc import main as driftc_main
from lang.driftc.stage1.node_ids import iter_hir_walk

ROOT = Path(__file__).resolve().parents[3]

HEADER = """
module main;

import std.core as core;
import std.console as console;

pub error A { n: Int, tag: String }

pub struct D { pub name: String }

implement core.Destructible for D {
	pub fn destroy(var self: D) nothrow -> Void { console.println(f"drop {self.name}"); return; }
}

fn mk(n: Int) nothrow -> String {
	var s = "abcdefghijklmnopqrstuvwxyz-abcdefghijklmnopqrstuvwxyz";
	var i = 0;
	while i < n { s = s + "x"; i = i + 1; }
	return s;
}

fn mkd(n: Int) nothrow -> D { return D(name = mk(n)); }

fn fa(n: Int) -> Int {
	if n >= 0 { throw A(n = n, tag = "tag_payload_long_enough_to_be_heap" + "x"); }
	return n;
}

pub variant Bx<T> { Empty, One(v: T) }

fn mkb() nothrow -> Bx<Int> { return Bx::One(5); }
""".lstrip()

# Expression form.  `once` has one instantiation, `twice` two (one with a parameter that is destroyed), `two_arms` two
# `try` expressions with one binder name, `tag_of` an arm whose value is a `String` field of the caught error, and `m`
# is a method of a generic type.
EXPR_FORM_SRC = HEADER + """
fn once<T>(p: T, n: Int) nothrow -> Int {
	val t = try fa(n + 1) catch A(e) { e.n } catch { 0 };
	return t;
}

fn twice<T>(p: T, n: Int) nothrow -> Int {
	val t = try fa(n + 1) catch A(e) { e.n } catch { 0 };
	return t;
}

fn two_arms<T>(p: T, n: Int) nothrow -> Int {
	val a = try fa(n) catch A(e) { e.n } catch { 0 };
	val b = try fa(n + 1) catch A(e) { e.n } catch { 0 };
	return a + b;
}

fn tag_of<T>(p: T, n: Int) nothrow -> String {
	return try mk(fa(n)) catch A(e) { e.tag } catch { "none" };
}

implement<T> Bx<T> {
	pub fn m(self: &Bx<T>, n: Int) nothrow -> Int {
		val t = try fa(n + 1) catch A(e) { e.n } catch { 0 };
		return t;
	}
}

pub fn main() nothrow -> Int {
	console.println(f"once {once(5, 4)}");
	console.println(f"twice {twice(mkd(1), 6)}");
	console.println(f"twice {twice(5, 7)}");
	console.println(f"two_arms {two_arms(5, 4)}");
	console.println(tag_of(1, 4));
	val b = mkb();
	console.println(f"method {b.m(4)}");
	return 0;
}
"""

EXPR_FORM_OUT = [
	"once 5",
	"drop abcdefghijklmnopqrstuvwxyz-abcdefghijklmnopqrstuvwxyzx",
	"twice 7",
	"twice 8",
	"two_arms 9",
	"tag_payload_long_enough_to_be_heapx",
	"method 5",
]

# Statement form: a generic function with two instantiations, and a method of a generic type.
STMT_FORM_SRC = HEADER + """
fn stmt<T>(p: T, n: Int) nothrow -> Int {
	var s = 0;
	try { s = s + fa(n); } catch A(x) { s = s + x.n; } catch { s = 99; }
	return s;
}

implement<T> Bx<T> {
	pub fn ms(self: &Bx<T>, n: Int) nothrow -> Int {
		var s = 1;
		try { s = s + fa(n); } catch A(x) { s = s + x.n; } catch { s = 99; }
		return s;
	}
}

pub fn main() nothrow -> Int {
	console.println(f"stmt {stmt(mkd(1), 4)}");
	console.println(f"stmt {stmt(5, 6)}");
	val b = mkb();
	console.println(f"method {b.ms(4)}");
	return 0;
}
"""

STMT_FORM_OUT = [
	"drop abcdefghijklmnopqrstuvwxyz-abcdefghijklmnopqrstuvwxyzx",
	"stmt 4",
	"stmt 6",
	"method 5",
]


def _compile_and_run(tmp_path: Path, source: str) -> list[str]:
	main_file = tmp_path / "main.drift"
	main_file.write_text(source)
	out_bin = tmp_path / "bin"
	env = {**os.environ, "PYTHONPATH": str(ROOT)}
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "-M", str(tmp_path), str(main_file), "-o", str(out_bin)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"
	return run.stdout.splitlines()


def test_expression_form_catch_binder_read_in_generic_functions_and_a_generic_method_runs(tmp_path: Path) -> None:
	assert _compile_and_run(tmp_path, EXPR_FORM_SRC) == EXPR_FORM_OUT


def test_statement_form_catch_binder_read_in_a_generic_function_and_a_generic_method_runs(tmp_path: Path) -> None:
	assert _compile_and_run(tmp_path, STMT_FORM_SRC) == STMT_FORM_OUT


@pytest.mark.parametrize("source,binder,arm_type,arms_expected", [(EXPR_FORM_SRC, "e", H.HTryExprArm, 6), (STMT_FORM_SRC, "x", H.HCatchArm, 2)], ids=["expression", "statement"])
def test_every_borrow_checked_body_has_its_reads_of_a_catch_binder_under_the_arms_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], source: str, binder: str, arm_type: type, arms_expected: int) -> None:
	"""What the borrow checker is given, for the template and for each instantiation: every read of the binder in an
	arm carries that arm's id, and no two bodies share a read."""
	main_file = tmp_path / "main.drift"
	main_file.write_text(source)
	seen: list[tuple[str, int, list[int | None]]] = []
	read_owner: dict[int, str] = {}
	shared: list[tuple[str, str]] = []
	orig = BorrowChecker.from_typed_fn.__func__

	def spy(cls, typed_fn, **kwargs):
		fn_id = typed_fn.fn_id
		if getattr(fn_id, "module", None) == "main":
			for arm in iter_hir_walk(typed_fn.body):
				if isinstance(arm, arm_type) and arm.binder == binder:
					reads = [o for o in iter_hir_walk(arm) if isinstance(o, H.HVar) and o.name == binder]
					seen.append((fn_id.name, arm.binder_id, [o.binding_id for o in reads]))
					for o in reads:
						# The driver checks a function more than once; an instantiation is another function.
						base_name = fn_id.name
						if read_owner.setdefault(id(o), base_name) != base_name:
							shared.append((read_owner[id(o)], base_name))
		return orig(cls, typed_fn, **kwargs)

	monkeypatch.setattr(BorrowChecker, "from_typed_fn", classmethod(spy))
	rc = driftc_main(["-M", str(tmp_path), str(main_file), "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc == 0, out
	assert shared == []
	assert all(arm_id is not None and reads and set(reads) == {arm_id} for _name, arm_id, reads in seen), seen
	# Templates and instantiations were both checked: more arms were seen than the source has.
	templates = {name for name, _arm_id, _reads in seen if "__inst__" not in name}
	instantiations = {name for name, _arm_id, _reads in seen if "__inst__" in name}
	assert templates and instantiations, sorted({name for name, _a, _r in seen})
	assert len(seen) > arms_expected, seen
