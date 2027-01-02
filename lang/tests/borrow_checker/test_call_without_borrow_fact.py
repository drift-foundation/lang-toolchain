# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A call for which the origin analysis recorded no answer is a defect of the compiler, never a call that borrows nothing."""

from __future__ import annotations

from lang.driftc import stage1 as H
from lang.driftc.borrow_checker import PlaceBase, PlaceKind
from lang.driftc.borrow_checker_pass import BorrowChecker
from lang.driftc.core.span import Span
from lang.driftc.core.types_core import TypeTable
from lang.driftc.stage1.node_ids import assign_node_ids
from lang.driftc.stage1.ref_origins import BorrowFacts, CallSource


def _check(*, result_is_ref: bool, recorded: bool) -> list:
	"""`var x = 1; val r = same(x); x = 2; r;`"""
	table = TypeTable()
	int_ty = table.ensure_int()
	result_ty = table.ensure_ref(int_ty) if result_is_ref else int_ty
	argument = H.HVar(name="x", binding_id=1)
	call = H.HCall(fn=H.HVar(name="same"), args=[argument], loc=Span(line=3, column=9))
	body = H.HBlock(statements=[
		H.HLet(name="x", value=H.HLiteralInt(1), binding_id=1),
		H.HLet(name="r", value=call, binding_id=2),
		H.HAssign(target=H.HVar(name="x", binding_id=1), value=H.HLiteralInt(2)),
		H.HExprStmt(expr=H.HVar(name="r", binding_id=2)),
	])
	assign_node_ids(body)
	types = {1: int_ty, 2: result_ty}
	facts = BorrowFacts(call_sources={id(call): (call, (CallSource(argument, True, False, True, False),))} if recorded else {})
	checker = BorrowChecker(
		type_table=table,
		fn_types={PlaceBase(PlaceKind.LOCAL, 1, "x"): types[1], PlaceBase(PlaceKind.LOCAL, 2, "r"): types[2]},
		binding_types=types,
		expr_types={call.node_id: result_ty},
		base_lookup=lambda hv: PlaceBase(PlaceKind.LOCAL, hv.binding_id, hv.name),
		fn_name="m::f",
		borrow_facts=facts,
	)
	return [d for d in checker.check_block(body) if d.severity == "error"]


def test_an_unrecorded_call_that_may_return_a_reference_is_an_internal_error() -> None:
	(diag,) = _check(result_is_ref=True, recorded=False)
	assert diag.message.startswith("internal compiler error: the origin analysis has no answer for what the result of this call borrows in function 'm::f'")
	assert (diag.phase, diag.span.line, diag.span.column) == ("borrowcheck", 3, 9)


def test_a_recorded_call_keeps_its_argument_borrowed() -> None:
	assert [d.message for d in _check(result_is_ref=True, recorded=True)] == ["cannot write to 'x' while it is borrowed"]


def test_an_unrecorded_call_with_a_plain_result_borrows_nothing() -> None:
	assert _check(result_is_ref=False, recorded=False) == []
