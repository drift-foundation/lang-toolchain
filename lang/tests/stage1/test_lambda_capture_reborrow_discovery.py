# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Capture inference reads the marks of the type checker: a mutable reborrow captures `&mut`, a computed property its subject."""
from __future__ import annotations

from lang.driftc.core.span import Span
from lang.driftc.packages.provisional_dmir_v0 import _to_jsonable
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.capture_discovery import discover_captures


def _p(**kwargs: bool) -> H.HVar:
	return H.HVar(name="p", binding_id=1, **kwargs)


def _captures(*statements: H.HStmt) -> list[tuple[str, tuple[str, ...]]]:
	res = discover_captures(H.HLambda(params=[], body_expr=None, body_block=H.HBlock(statements=list(statements))))
	assert res.diagnostics == []
	return [(cap.kind.name, tuple(proj.field for proj in cap.key.proj)) for cap in res.captures]


def test_reborrowed_reference_is_captured_mutably() -> None:
	assert _captures(H.HExprStmt(expr=_p())) == [("REF", ())]
	assert _captures(H.HExprStmt(expr=_p(reborrowed_mut=True))) == [("REF_MUT", ())]
	assert _captures(H.HExprStmt(expr=H.HField(subject=_p(), name="q", reborrowed_mut=True))) == [("REF_MUT", ("q",))]


def test_write_through_a_reference_or_an_index_captures_its_root_mutably() -> None:
	deref = H.HUnary(op=H.UnaryOp.DEREF, expr=_p())
	assert _captures(H.HAssign(target=deref, value=H.HLiteralInt(1))) == [("REF_MUT", ())]
	assert _captures(H.HAugAssign(target=deref, op="+=", value=H.HLiteralInt(1))) == [("REF_MUT", ())]
	assert _captures(H.HAssign(target=H.HIndex(subject=_p(), index=H.HVar(name="i", binding_id=2)), value=H.HLiteralInt(1))) == [("REF_MUT", ()), ("REF", ())]
	place = H.HPlaceExpr(base=_p(), projections=[H.HPlaceDeref()], loc=Span())
	assert _captures(H.HExprStmt(expr=H.HBorrow(subject=place, is_mut=False))) == [("REF", ())]


def test_computed_property_captures_its_subject() -> None:
	assert _captures(H.HExprStmt(expr=H.HField(subject=_p(), name="len", computed=True))) == [("REF", ())]
	assert _captures(H.HExprStmt(expr=H.HField(subject=H.HField(subject=_p(), name="xs"), name="len", computed=True))) == [("REF", ("xs",))]


def test_borrowed_parts_of_a_captured_place_are_one_capture() -> None:
	field = H.HField(subject=_p(), name="n")
	assert _captures(H.HExprStmt(expr=_p()), H.HExprStmt(expr=field)) == [("REF", ())]
	assert _captures(H.HExprStmt(expr=_p(reborrowed_mut=True)), H.HExprStmt(expr=field)) == [("REF_MUT", ())]
	assert _captures(H.HExprStmt(expr=_p()), H.HExprStmt(expr=H.HField(subject=_p(), name="n", reborrowed_mut=True))) == [("REF_MUT", ())]
	assert _captures(H.HExprStmt(expr=field), H.HExprStmt(expr=H.HField(subject=_p(), name="m"))) == [("REF", ("m",)), ("REF", ("n",))]


def test_marks_are_not_written_to_packages() -> None:
	"""The consumer of a package type-checks the body again and sets its own marks."""
	assert "reborrowed_mut" not in _to_jsonable(_p(reborrowed_mut=True))
	encoded = _to_jsonable(H.HField(subject=_p(), name="len", computed=True, reborrowed_mut=True))
	assert "computed" not in encoded and "reborrowed_mut" not in encoded
