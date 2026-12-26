# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The borrow checker on a lambda body: what the lambda captured is a place of the kind it was captured with.

A lambda body is type-checked as a function of its own, in which the roots of the captures are `PlaceKind.CAPTURE`
bindings, and `BorrowChecker.from_typed_fn(.., lambda_captures=..)` checks it.  A capture is initialised on entry; a
place captured `&` can be read and borrowed `&` only; a place captured `&` or `&mut` cannot be moved out of; a capture
by `move`, `copy` or `share` is the body's own value.

Also here: capture discovery makes an implicit capture by move when a by-value `match` consumes the captured value.
"""
from __future__ import annotations

from lang.driftc import stage1 as H
from lang.driftc.borrow_checker import PlaceKind
from lang.driftc.borrow_checker_pass import BorrowChecker
from lang.driftc.core.function_id import FunctionId
from lang.driftc.stage1 import closures as C
from lang.driftc.stage1.capture_discovery import discover_captures, match_consumes_capture
from lang.driftc.stage1.normalize import normalize_hir
from lang.driftc.type_checker import TypeChecker

_CAPTURE_ID = 100


def _body_errors(statements: list, kind: C.HCaptureKind | None, *, mutable: bool = True) -> list[tuple[str | None, str]]:
	"""Check a lambda body that captured the Int `x` with `kind` (None: no capture list is given to the checker)."""
	tc = TypeChecker()
	int_ty = tc.type_table.ensure_int()
	body = normalize_hir(H.HBlock(statements=statements))
	res = tc.check_function(
		FunctionId(module="main", name="__lambda", ordinal=0),
		body,
		return_type=int_ty,
		preseed_binding_types={_CAPTURE_ID: int_ty},
		preseed_binding_names={_CAPTURE_ID: "x"},
		preseed_binding_mutable={_CAPTURE_ID: mutable},
		preseed_binding_place_kind={_CAPTURE_ID: PlaceKind.CAPTURE},
		preseed_scope_env={"x": int_ty},
		preseed_scope_bindings={"x": _CAPTURE_ID},
	)
	assert res.diagnostics == []
	captures = [] if kind is None else [C.HCapture(kind=kind, key=C.HCaptureKey(root_local=_CAPTURE_ID))]
	bc = BorrowChecker.from_typed_fn(res.typed_fn, type_table=tc.type_table, lambda_captures=captures)
	assert any(base.kind is PlaceKind.CAPTURE and base.local_id == _CAPTURE_ID for base in bc.fn_types)
	return [(d.code, d.message) for d in bc.check_block(res.typed_fn.body) if d.severity == "error"]


def _read() -> list:
	return [H.HReturn(value=H.HVar("x"))]


def _move_then_read() -> list:
	return [H.HLet(name="y", value=H.HMove(subject=H.HVar("x")), declared_type_expr=None), H.HReturn(value=H.HVar("y"))]


def _move_twice() -> list:
	return [
		H.HLet(name="y", value=H.HMove(subject=H.HVar("x")), declared_type_expr=None),
		H.HLet(name="z", value=H.HMove(subject=H.HVar("x")), declared_type_expr=None),
		H.HReturn(value=H.HVar("y")),
	]


def _write() -> list:
	return [H.HAssign(target=H.HVar("x"), value=H.HLiteralInt(2)), H.HReturn(value=H.HVar("x"))]


def _borrow(is_mut: bool) -> list:
	return [H.HLet(name="r", value=H.HBorrow(subject=H.HVar("x"), is_mut=is_mut), declared_type_expr=None), H.HReturn(value=H.HLiteralInt(0))]


_MOVE_OF_BORROWED = [("E_MOVE_OF_BORROWED_CAPTURE", "cannot move 'x': the closure captures it by reference")]


def test_a_capture_is_initialised_on_entry() -> None:
	for kind in [None, *C.HCaptureKind]:
		assert _body_errors(_read(), kind) == [], kind


def test_an_owned_capture_can_be_moved_once() -> None:
	for kind in (C.HCaptureKind.MOVE, C.HCaptureKind.COPY, C.HCaptureKind.SHARE):
		assert _body_errors(_move_then_read(), kind) == [], kind
		assert _body_errors(_move_twice(), kind) == [("E_USE_AFTER_MOVE", "use after move of 'x'")], kind
		assert _body_errors(_write(), kind) == [], kind
		assert _body_errors(_borrow(True), kind) == [], kind


def test_a_borrowed_capture_cannot_be_moved() -> None:
	for kind in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT):
		assert _body_errors(_move_then_read(), kind) == _MOVE_OF_BORROWED, kind


def test_a_shared_capture_is_read_only() -> None:
	assert _body_errors(_borrow(False), C.HCaptureKind.REF) == []
	assert [msg for _code, msg in _body_errors(_write(), C.HCaptureKind.REF)] == ["cannot write to 'x' while it is borrowed"]
	assert [msg for _code, msg in _body_errors(_borrow(True), C.HCaptureKind.REF)] == ["cannot take mutable borrow while borrow active on 'x'"]


def test_a_mutable_capture_can_be_written_and_borrowed() -> None:
	assert _body_errors(_write(), C.HCaptureKind.REF_MUT) == []
	assert _body_errors(_borrow(True), C.HCaptureKind.REF_MUT) == []
	assert _body_errors(_borrow(False), C.HCaptureKind.REF_MUT) == []


def _matching_lambda(scrutinee: H.HExpr, *, extra: list | None = None) -> H.HLambda:
	match = H.HMatchExpr(scrutinee=scrutinee, arms=[H.HMatchArm(ctor=None, binders=[], block=H.HBlock(statements=[]), result=H.HLiteralInt(1))])
	return H.HLambda(params=[], body_block=H.HBlock(statements=[*(extra or []), H.HReturn(value=match)]))


def _kinds(lam: H.HLambda, **kwargs) -> list[C.HCaptureKind]:
	res = discover_captures(lam, **kwargs)
	assert res.diagnostics == []
	return [cap.kind for cap in res.captures]


def test_a_by_value_match_that_consumes_captures_by_move() -> None:
	consumes, keeps = (lambda key: True), (lambda key: False)
	assert _kinds(_matching_lambda(H.HVar("o", binding_id=1)), match_consumes=consumes) == [C.HCaptureKind.MOVE]
	assert _kinds(_matching_lambda(H.HPlaceExpr(base=H.HVar("o", binding_id=1), projections=[])), match_consumes=consumes) == [C.HCaptureKind.MOVE]
	# Borrowed elsewhere in the body as well: still the body's own value.
	borrowed_first = [H.HLet(name="r", value=H.HBorrow(subject=H.HVar("o", binding_id=1), is_mut=False), declared_type_expr=None, binding_id=2)]
	assert _kinds(_matching_lambda(H.HVar("o", binding_id=1), extra=borrowed_first), match_consumes=consumes) == [C.HCaptureKind.MOVE]
	# A Copy or reference scrutinee is not consumed, and without types nothing is known: by borrow, as before.
	assert _kinds(_matching_lambda(H.HVar("o", binding_id=1)), match_consumes=keeps) == [C.HCaptureKind.REF]
	assert _kinds(_matching_lambda(H.HVar("o", binding_id=1))) == [C.HCaptureKind.REF]
	# Matching a borrow or a field does not consume the root.
	assert _kinds(_matching_lambda(H.HBorrow(subject=H.HVar("o", binding_id=1), is_mut=False)), match_consumes=consumes) == [C.HCaptureKind.REF]
	assert _kinds(_matching_lambda(H.HField(subject=H.HVar("o", binding_id=1), name="f")), match_consumes=consumes) == [C.HCaptureKind.REF]


def test_an_explicit_capture_list_is_not_changed_by_a_match() -> None:
	lam = _matching_lambda(H.HVar("o", binding_id=1))
	lam.explicit_captures = [H.HExplicitCapture(name="o", kind="ref", binding_id=1)]
	assert _kinds(lam, match_consumes=lambda key: True) == [C.HCaptureKind.REF]


def test_match_consumes_what_is_neither_copy_nor_a_reference() -> None:
	tc = TypeChecker()
	table = tc.type_table
	int_ty = table.ensure_int()
	array_ty = table.new_array(int_ty)
	types = {1: int_ty, 2: array_ty, 3: table.ensure_ref(array_ty), 4: table.ensure_ref_mut(array_ty), 5: table.ensure_unknown()}
	consumes = match_consumes_capture(types, table)
	whole = {bid: consumes(C.HCaptureKey(root_local=bid)) for bid in [*types, 6]}
	assert whole == {1: False, 2: True, 3: False, 4: False, 5: False, 6: False}
	assert not consumes(C.HCaptureKey(root_local=2, proj=(C.HCaptureProj(field="f"),)))
