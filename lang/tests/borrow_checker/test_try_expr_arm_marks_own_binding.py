# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Sibling catch-binder identity in EXPRESSION-form `try`: each arm marks only its own binding.

Companion of `test_catch_entry_marks_own_binding.py` (statement form).  An expression-form arm now carries the
binder's binding identity too (`HTryExprArm.binder_id`, set by the type checker), and the borrow checker uses it
exclusively when present.

Before, it collected the ids by NAME: the earliest binding of the name in the function, plus the ids of the reads it
walked in the arm.  The walk has no case for `throw`, so a later sibling arm that used its binder only inside a `throw`
never had its own binding marked, and the program was rejected with a spanless

    error: use of uninitialized 'e'
"""
from __future__ import annotations

from pathlib import Path

import pytest

from lang.driftc import stage1 as H
from lang.driftc.borrow_checker_pass import BorrowChecker
from lang.driftc.driftc import compile_stubbed_funcs
from lang.driftc.parser import parse_drift_workspace_to_hir, stdlib_root
from lang.driftc.stage1.node_ids import iter_hir_walk

SRC = """
module main;

pub error AlphaErr { code: Int, tag: Int }
pub error BetaErr { level: Int }

fn ta(n: Int) -> Int {
	if n > 0 { throw AlphaErr(code = 41, tag = 7); }
	return n;
}

fn go(n: Int) -> Int {
	val a = try ta(n) catch AlphaErr(e) { e.code } catch { 0 - 1 };
	val b = try ta(n + 1) catch AlphaErr(e) { if a >= 0 { throw BetaErr(level = e.code + a); } 0 } catch { 0 - 1 };
	return a + b;
}
"""


def _check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
	"""Run the driver's own check of `SRC` (type check, then borrow check) and return the typed `go` that the borrow
	checker was given, the names the borrow checker looked up by NAME, and the diagnostics."""
	stdlib = stdlib_root()
	if stdlib is None:
		pytest.skip("stdlib not available")
	path = tmp_path / "main.drift"
	path.write_text(SRC + "\npub fn main() nothrow -> Int { return try go(1) catch { 0 }; }\n")
	modules, type_table, exc_catalog, module_exports, deps, diags = parse_drift_workspace_to_hir(paths=[path], stdlib_root=stdlib)
	assert not any(d.severity == "error" for d in diags), [d.message for d in diags if d.severity == "error"]
	hirs: dict = {}
	sigs: dict = {}
	for _mid, mod in modules.items():
		hirs.update(mod.func_hirs)
		sigs.update(mod.signatures_by_id)

	typed_by_name: dict[str, object] = {}
	orig_from_typed_fn = BorrowChecker.from_typed_fn.__func__

	def spy_from_typed_fn(cls, typed_fn, *args, **kwargs):
		bc = orig_from_typed_fn(cls, typed_fn, *args, **kwargs)
		if typed_fn.fn_id.module == "main":
			typed_by_name[typed_fn.fn_id.name] = typed_fn
			main_checkers.append(bc)
		return bc

	main_checkers: list[BorrowChecker] = []
	name_lookups: list[str] = []
	orig_lookup = BorrowChecker._binding_ids_for_name_in_block

	def spy_lookup(self, block, name):
		if any(self is bc for bc in main_checkers):
			name_lookups.append(name)
		return orig_lookup(self, block, name)

	monkeypatch.setattr(BorrowChecker, "from_typed_fn", classmethod(spy_from_typed_fn))
	monkeypatch.setattr(BorrowChecker, "_binding_ids_for_name_in_block", spy_lookup)
	_mir_funcs, checked = compile_stubbed_funcs(
		func_hirs=hirs, signatures=sigs, exc_env=exc_catalog, module_exports=module_exports, module_deps=deps,
		return_checked=True, type_table=type_table, prelude_enabled=True, entry_module="main", entry_name="main", run_borrow_check=True,
	)
	assert "go" in typed_by_name, sorted(typed_by_name)
	return typed_by_name["go"], name_lookups, [d.message for d in checked.diagnostics if d.severity == "error"]


def test_checker_records_the_binder_identity_on_expression_form_arms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	typed_fn, _name_lookups, _errors = _check(tmp_path, monkeypatch)
	arms = [o for o in iter_hir_walk(typed_fn.body) if isinstance(o, H.HTryExprArm) and o.binder == "e"]
	assert len(arms) == 2
	ids = [arm.binder_id for arm in arms]
	assert all(i is not None for i in ids), ids
	assert ids[0] != ids[1], f"sibling arms share a binding identity: {ids}"
	for arm in arms:
		assert typed_fn.binding_names[arm.binder_id] == "e"
		# Every read of `e` in the arm resolves to the arm's own binding.
		reads = {o.binding_id for o in iter_hir_walk(arm) if isinstance(o, H.HVar) and o.name == "e"}
		assert reads == {arm.binder_id}, (reads, arm.binder_id)


def test_sibling_arm_that_uses_its_binder_only_in_throw_is_initialized(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	_typed_fn, name_lookups, errors = _check(tmp_path, monkeypatch)
	assert errors == [], errors
	# The name-keyed collection is a fallback for arms without an identity; it is never consulted for `e` here.
	assert "e" not in name_lookups, name_lookups
