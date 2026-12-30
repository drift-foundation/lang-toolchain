# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The origin analysis (`lang/driftc/stage1/ref_origins.py`) never accepts what it cannot follow.

No program is known that brings the analysis into one of these states, so each test forces the state from outside: a
place that cannot be read (its value holds something the analysis cannot name), an assignment target that is not a
place, a local whose scope was never recorded. Each must end in an error at the store, the block value or the call that
needed the answer; before, each was taken for "no constraint" and the program was accepted. The return rule had this
property already.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from lang.driftc import driftc
from lang.driftc.core.types_core import TypeTable
from lang.driftc.parser import stdlib_root
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1 import ref_origins

_PRELUDE = """\
module main;
import std.runtime as rt;

pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }
"""

# Valid programs: every one is accepted as it stands.
_STORE = """
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val v = View(h = &a); var r = &a; r = v.h; return r.tag; }
"""

_STORE_THROUGH_PARAMETER = """
fn keep(out: &mut View, v: &View) nothrow -> Void { out.h = v.h; }
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val v = View(h = &a); var w = View(h = &a); keep(w, v); return w.h.tag; }
"""

_BLOCK = """
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val v = View(h = &a); val o: Optional<Int> = Optional::Some(1); val g = match o { Some(n) => { v.h }, None => { &a } }; return g.tag; }
"""

_RETAINED = """
pub fn main() nothrow -> Int { val reg = rt.global_registry(); val o: Optional<Int> = Optional::Some(42); val _ = reg.set<type Optional<Int>>(o); return 42; }
"""

_ASSIGN = """
pub fn main() nothrow -> Int { val a = Handle(tag = 1); val b = Handle(tag = 42); var r = &a; r = &b; return r.tag; }
"""

_SCOPE_STORE = """
pub fn main() nothrow -> Int { val lost = Handle(tag = 42); val a = Handle(tag = 1); var r = &a; r = &lost; return r.tag; }
"""

_SCOPE_BLOCK = """
pub fn main() nothrow -> Int { val lost = Handle(tag = 42); val o: Optional<Int> = Optional::Some(1); val g = match o { Some(n) => { &lost }, None => { &lost } }; return g.tag; }
"""


def _check(tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str) -> tuple[int, list[str]]:
	src = tmp_path / "main.drift"
	src.write_text(_PRELUDE + body, encoding="utf-8")
	rc = driftc.main(["--stdlib-root", str(stdlib_root()), str(src), "--test-build-only"])
	return rc, [line for line in capsys.readouterr().err.splitlines() if "main.drift:" in line and " error: " in line]


def _position_of(body: str, marker: str) -> str:
	source = _PRELUDE + body
	offset = source.index(marker)
	line = source.count("\n", 0, offset) + 1
	return f"main.drift:{line}:{offset - source.rfind(chr(10), 0, offset)}"


@pytest.mark.parametrize("body", [_STORE, _STORE_THROUGH_PARAMETER, _BLOCK, _RETAINED, _ASSIGN, _SCOPE_STORE, _SCOPE_BLOCK])
def test_programs_are_valid_when_nothing_is_forced(tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str) -> None:
	rc, errors = _check(tmp_path, capsys, body)
	assert rc == 0 and errors == [], errors


def _unreadable_places(monkeypatch: pytest.MonkeyPatch) -> None:
	"""No place can be read: what a field holds is something the analysis cannot name."""
	monkeypatch.setattr(ref_origins._FnPass, "_read_place", lambda self, expr: {ref_origins._UNK})


def test_untraced_value_stored_in_a_local_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	_unreadable_places(monkeypatch)
	rc, errors = _check(tmp_path, capsys, _STORE)
	assert rc != 0
	assert f"{_position_of(_STORE, 'r = v.h;')}: error: {ref_origins.MSG_STORE_UNTRACED}" in "\n".join(errors), errors


def test_untraced_value_stored_through_a_parameter_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	_unreadable_places(monkeypatch)
	rc, errors = _check(tmp_path, capsys, _STORE_THROUGH_PARAMETER)
	assert rc != 0
	assert f"{_position_of(_STORE_THROUGH_PARAMETER, 'out.h = v.h;')}: error: {ref_origins.MSG_STORE_UNTRACED}" in "\n".join(errors), errors


def test_untraced_value_of_a_block_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	_unreadable_places(monkeypatch)
	rc, errors = _check(tmp_path, capsys, _BLOCK)
	assert rc != 0
	assert f"error: {ref_origins.MSG_BLOCK_UNTRACED}" in "\n".join(errors), errors


def test_untraced_value_passed_to_a_retaining_parameter_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	"""Every value is taken for one that holds something the analysis cannot name, so the one that is retained is too."""
	evaluate = ref_origins._FnPass._eval
	monkeypatch.setattr(ref_origins._FnPass, "_eval", lambda self, expr: evaluate(self, expr) | {ref_origins._UNK})
	rc, errors = _check(tmp_path, capsys, _RETAINED)
	assert rc != 0
	assert f"error: {ref_origins.MSG_RETAIN_UNTRACED.format(target='value')}" in "\n".join(errors), errors


def test_assignment_to_a_target_that_is_not_a_place_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	place = ref_origins._FnPass._place
	monkeypatch.setattr(ref_origins._FnPass, "_place", lambda self, expr: None if isinstance(expr, H.HVar) and expr.name == "r" else place(self, expr))
	rc, errors = _check(tmp_path, capsys, _ASSIGN)
	assert rc != 0
	assert f"{_position_of(_ASSIGN, 'r = &b;')}: error: {ref_origins.MSG_STORE_NO_PLACE}" in "\n".join(errors), errors


def _forget_scope_of_lost(monkeypatch: pytest.MonkeyPatch) -> None:
	declare = ref_origins._FnPass._declare

	def forgetful(self, bid, origin) -> None:
		declare(self, bid, origin)
		if bid is not None and self.binding_names.get(int(bid)) == "lost":
			self.scope_of.pop(int(bid), None)

	monkeypatch.setattr(ref_origins._FnPass, "_declare", forgetful)


def test_store_of_a_reference_to_a_local_without_a_recorded_scope_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	_forget_scope_of_lost(monkeypatch)
	rc, errors = _check(tmp_path, capsys, _SCOPE_STORE)
	assert rc != 0
	assert f"{_position_of(_SCOPE_STORE, 'r = &lost;')}: error: {ref_origins.MSG_SCOPE_UNKNOWN.format(what=chr(39) + 'lost' + chr(39))}" in "\n".join(errors), errors


def test_block_value_referring_to_a_local_without_a_recorded_scope_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	_forget_scope_of_lost(monkeypatch)
	rc, errors = _check(tmp_path, capsys, _SCOPE_BLOCK)
	assert rc != 0
	assert f"error: {ref_origins.MSG_SCOPE_UNKNOWN.format(what=chr(39) + 'lost' + chr(39))}" in "\n".join(errors), errors


def test_function_pointer_that_names_no_function_is_an_unknown_function() -> None:
	"""A function value the analysis cannot resolve may do what any function does (`UKF`): it is not "no function"."""
	fn_pass = object.__new__(ref_origins._FnPass)
	fn_pass.an = ref_origins.RefOriginAnalysis(type_table=TypeTable())
	unresolved = H.HFnPtrConst(fn_ref=SimpleNamespace(fn_id=None), call_sig=None)
	assert fn_pass._eval_inner(unresolved) == {ref_origins._UKF}
