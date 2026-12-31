# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The uses of a place and of its parts make one capture, of the widest place used, by move, else `&mut`, else `&` (spec §22.2.1)."""
from __future__ import annotations

import pytest

from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.capture_discovery import CaptureDiscoveryResult, discover_captures


def _place(*fields: str) -> H.HPlaceExpr:
	return H.HPlaceExpr(base=H.HVar(name="s", binding_id=1), projections=[H.HPlaceField(name=f) for f in fields])


def _lambda(*exprs: H.HExpr | H.HStmt, boxed: bool = False) -> H.HLambda:
	lam = H.HLambda(params=[], body_expr=None, body_block=H.HBlock(statements=[e if isinstance(e, H.HStmt) else H.HExprStmt(expr=e) for e in exprs]))
	lam.capture_as_move = boxed
	return lam


def _discover(*exprs: H.HExpr | H.HStmt, boxed: bool = False) -> CaptureDiscoveryResult:
	return discover_captures(_lambda(*exprs, boxed=boxed))


_USES = {
	"read": lambda *f: _place(*f),
	"borrow": lambda *f: H.HBorrow(subject=_place(*f), is_mut=False),
	"borrow_mut": lambda *f: H.HBorrow(subject=_place(*f), is_mut=True),
	"write": lambda *f: H.HAssign(target=_place(*f), value=H.HLiteralInt(1)),
	"move": lambda *f: H.HMove(subject=_place(*f)),
}


@pytest.mark.parametrize("whole", list(_USES))
@pytest.mark.parametrize("part", ["read", "borrow", "borrow_mut", "write"])
def test_a_place_and_its_part_are_one_capture(whole: str, part: str) -> None:
	kind = "MOVE" if whole == "move" else "REF_MUT" if {whole, part} & {"borrow_mut", "write"} else "REF"
	for uses in ([_USES[whole](), _USES[part]("a", "b")], [_USES[part]("a", "b"), _USES[whole]()]):
		res = _discover(*uses)
		assert res.diagnostics == []
		assert [(cap.kind.name, cap.key.proj) for cap in res.captures] == [(kind, ())]


def test_parts_that_do_not_overlap_stay_separate() -> None:
	res = _discover(_USES["write"]("a"), _USES["borrow"]("b", "x"), _USES["read"]("b"))
	assert res.diagnostics == []
	assert [(cap.kind.name, [p.field for p in cap.key.proj]) for cap in res.captures] == [("REF_MUT", ["a"]), ("REF", ["b"])]


def test_a_boxed_lambda_takes_the_whole_for_a_part_it_reads() -> None:
	"""A part alone cannot be taken by move; with the whole it needs no capture of its own."""
	res = _discover(_USES["read"]("a"), _USES["read"](), boxed=True)
	assert res.diagnostics == []
	assert [(cap.kind.name, cap.key.proj) for cap in res.captures] == [("MOVE", ())]


@pytest.mark.parametrize("boxed", [False, True])
@pytest.mark.parametrize("whole", list(_USES))
@pytest.mark.parametrize("part", ["read", "borrow", "borrow_mut", "write"])
def test_a_nested_lambda_gives_the_lambda_around_it_the_mode_it_takes_itself(whole: str, part: str, boxed: bool) -> None:
	"""A boxed lambda takes a value by move for a plain read alone, not for a read next to a change of a part of it."""
	for uses in ([_USES[whole](), _USES[part]("a")], [_USES[part]("a"), _USES[whole]()]):
		inner = _lambda(*uses, boxed=boxed)
		outer = discover_captures(_lambda(inner))
		alone = discover_captures(inner)
		assert outer.diagnostics == alone.diagnostics == []
		assert [(cap.kind, cap.key) for cap in outer.captures] == [(cap.kind, cap.key) for cap in alone.captures]
	if boxed and (whole, part) == ("read", "write"):
		assert [(cap.kind.name, cap.key.proj) for cap in outer.captures] == [("REF_MUT", ())]
