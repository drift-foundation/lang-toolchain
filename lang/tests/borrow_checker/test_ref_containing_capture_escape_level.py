# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Borrow checker: a MOVE/COPY capture of a value that holds a reference bounds the lambda at LOCAL.

The loan-based escape level only sees REF/REF_MUT captures. A value captured by
move or copy carries its references into the closure environment without any
loan, so the lambda's level is capped by type: `TypeTable.contains_ref` on the
captured value. YES caps the lambda at LOCAL; NO and UNKNOWN (an interface
value, a type variable) leave it alone.
"""
from __future__ import annotations

from lang.driftc import stage1 as H
from lang.driftc.borrow_checker import EscapeLevel
from lang.driftc.borrow_checker_pass import BorrowChecker, _FlowState
from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.span import Span
from lang.driftc.core.types_core import TypeTable, VariantArmSchema, VariantFieldSchema
from lang.driftc.stage1 import closures as C
from lang.driftc.stage1.node_ids import assign_node_ids
from lang.driftc.type_checker import TypedFn

_M = "main"
_V = 1


def _table() -> TypeTable:
	table = TypeTable()
	table.package_id = "pkg"
	table.module_packages[_M] = "pkg"
	return table


def _maybe(table: TypeTable, inner: int) -> int:
	base = table.get_variant_base(module_id=_M, name="MaybeRef")
	if base is None:
		base = table.declare_variant(
			_M,
			"MaybeRef",
			["T"],
			[
				VariantArmSchema(name="Yes", fields=[VariantFieldSchema(name="value", type_expr=GenericTypeExpr.param(0))]),
				VariantArmSchema(name="No", fields=[]),
			],
		)
	return table.ensure_variant_instantiated(base, [inner])


def _struct(table: TypeTable, name: str, fields: list[tuple[str, int]]) -> int:
	sid = table.declare_struct(_M, name, [f for f, _ in fields])
	table.define_struct_fields(sid, [t for _, t in fields])
	return sid


def _checker_and_lambda(table: TypeTable, captured_ty: int, *, proj: tuple[str, ...] = ()) -> tuple[BorrowChecker, H.HLambda]:
	"""A function with one local `v` of `captured_ty`, and a lambda that
	move-captures `v` (or the field path `proj` of it)."""
	body = H.HBlock(statements=[])
	assign_node_ids(body)
	typed_fn = TypedFn(
		fn_id=FunctionId(module=_M, name="main", ordinal=0),
		name="main",
		params=[],
		param_bindings=[],
		locals=[_V],
		body=body,
		expr_types={},
		binding_for_var={},
		binding_types={_V: captured_ty},
		binding_names={_V: "v"},
		binding_mutable={_V: False},
		call_info_by_callsite_id={},
	)
	bc = BorrowChecker.from_typed_fn(typed_fn, type_table=table, signatures_by_id={})
	lam = H.HLambda(params=[], body_expr=H.HLiteralInt(0), body_block=H.HBlock(statements=[]))
	key = C.HCaptureKey(root_local=_V, proj=tuple(C.HCaptureProj(field=f) for f in proj))
	lam.captures = [C.HCapture(kind=C.HCaptureKind.MOVE, key=key)]
	return bc, lam


def _level(table: TypeTable, captured_ty: int, *, proj: tuple[str, ...] = ()) -> EscapeLevel:
	bc, lam = _checker_and_lambda(table, captured_ty, proj=proj)
	return bc._lambda_escape_level(lam, _FlowState())


def test_capture_of_a_reference_is_local() -> None:
	table = _table()
	assert _level(table, table.ensure_ref(table.ensure_int())) == EscapeLevel.LOCAL


def test_capture_of_a_variant_holding_a_reference_is_local() -> None:
	table = _table()
	handle = _struct(table, "Handle", [("tag", table.ensure_int())])
	assert _level(table, _maybe(table, table.ensure_ref(handle))) == EscapeLevel.LOCAL


def test_capture_of_a_nested_struct_holding_a_reference_is_local() -> None:
	table = _table()
	handle = _struct(table, "Handle", [("tag", table.ensure_int())])
	view = _struct(table, "View", [("h", table.ensure_ref(handle))])
	nest = _struct(table, "Nest", [("v", view)])
	assert _level(table, nest) == EscapeLevel.LOCAL
	assert _level(table, _maybe(table, view)) == EscapeLevel.LOCAL


def test_capture_of_an_array_of_references_is_local() -> None:
	table = _table()
	assert _level(table, table.new_array(table.ensure_ref(table.ensure_int()))) == EscapeLevel.LOCAL


def test_capture_of_owned_values_is_static() -> None:
	table = _table()
	int_ty = table.ensure_int()
	handle = _struct(table, "Handle", [("tag", int_ty)])
	for ty in (int_ty, handle, _maybe(table, handle), table.new_array(handle), _struct(table, "Own", [("h", handle)])):
		assert _level(table, ty) == EscapeLevel.STATIC


def test_capture_of_an_interface_value_is_not_bounded_by_type() -> None:
	"""`contains_ref` cannot see behind an interface: UNKNOWN is not treated as
	"holds a reference", or no lambda that captures a callback could escape."""
	table = _table()
	speaker = table.declare_interface(_M, "Speaker")
	assert _level(table, speaker) == EscapeLevel.STATIC
	assert _level(table, _struct(table, "Holder", [("s", speaker)])) == EscapeLevel.STATIC


def test_projected_capture_is_judged_by_the_captured_field() -> None:
	table = _table()
	int_ty = table.ensure_int()
	handle = _struct(table, "Handle", [("tag", int_ty)])
	wide = _struct(table, "Wide", [("m", _maybe(table, table.ensure_ref(handle))), ("n", int_ty)])
	assert _level(table, wide) == EscapeLevel.LOCAL
	assert _level(table, wide, proj=("m",)) == EscapeLevel.LOCAL
	assert _level(table, wide, proj=("n",)) == EscapeLevel.STATIC


def test_escape_diagnostic_names_the_capture_that_holds_a_reference() -> None:
	table = _table()
	handle = _struct(table, "Handle", [("tag", table.ensure_int())])
	bc, lam = _checker_and_lambda(table, _maybe(table, table.ensure_ref(handle)))
	state = _FlowState()
	level = bc._lambda_escape_level(lam, state)
	bc._report_escape_violation(lam, state, EscapeLevel.THREAD, level, Span())
	hits = [d for d in bc.diagnostics if d.code == "E_ESCAPE_THREAD"]
	assert len(hits) == 1, bc.diagnostics
	assert any("captured `v` holds a reference value" in n for n in hits[0].notes), hits[0].notes
