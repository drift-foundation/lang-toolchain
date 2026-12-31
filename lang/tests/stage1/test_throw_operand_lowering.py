# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""AST→HIR lowering keeps the operand of a throw as written, and a catch arm is the scope of its binder."""
from __future__ import annotations

from lang.driftc.stage0 import ast
from lang.driftc.stage1 import AstToHIR, HMove, HThrow, HTry, HVar
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.capture_discovery import discover_captures
from lang.driftc.stage1.normalize import normalize_hir


def _throw(value: ast.Expr) -> ast.ThrowStmt:
	return ast.ThrowStmt(value=value)


def test_bare_name_is_a_read() -> None:
	hir = normalize_hir(AstToHIR().lower_function_block([_throw(ast.Name("e"))], param_names=["e"])).statements[0]
	assert isinstance(hir, HThrow)
	assert isinstance(hir.value, HVar) and hir.value.name == "e"


def test_explicit_move_is_kept() -> None:
	hir = normalize_hir(AstToHIR().lower_function_block([_throw(ast.Move(ast.Name("e")))], param_names=["e"])).statements[0]
	assert isinstance(hir, HThrow) and isinstance(hir.value, HMove)
	place = hir.value.subject
	assert isinstance(place, H.HPlaceExpr) and place.projections == []
	assert place.base.name == "e"


def _lambda(name: str, *, explicit: bool) -> ast.Lambda:
	captures = [ast.CaptureItem(name=name, kind="move")] if explicit else None
	return ast.Lambda(params=[], captures=captures, body_expr=None, body_block=ast.Block(statements=[_throw(ast.Move(ast.Name(name)))]))


def test_lambda_in_a_catch_arm_captures_the_binder() -> None:
	"""With an outer variable of the same name, which the binder hides."""
	for explicit in (True, False):
		arms = [ast.CatchExprArm(event=None, binder="e", block=[ast.ExprStmt(expr=_lambda("e", explicit=explicit))]) for _ in range(2)]
		block = AstToHIR().lower_function_block([ast.TryStmt(body=[], catches=arms)], param_names=["e"])
		hir = block.statements[0]
		assert isinstance(hir, HTry)
		ids = [arm.binder_id for arm in hir.catches]
		assert None not in ids and len({*ids, block.param_binding_ids["e"]}) == 3
		for arm in hir.catches:
			res = discover_captures(arm.block.statements[0].expr)
			assert not res.diagnostics
			assert [cap.key.root_local for cap in res.captures] == [arm.binder_id]


def test_binder_of_a_catch_arm_in_a_lambda_is_not_captured() -> None:
	arm = ast.CatchExprArm(event=None, binder="e", block=[_throw(ast.Move(ast.Name("e")))])
	lam = ast.Lambda(params=[], captures=None, body_expr=None, body_block=ast.Block(statements=[ast.TryStmt(body=[], catches=[arm])]))
	block = AstToHIR().lower_function_block([ast.ExprStmt(expr=lam)], param_names=["e"])
	assert discover_captures(block.statements[0].expr).captures == []


def test_lambda_that_ends_a_match_arm_captures_the_local_of_the_arm() -> None:
	body = [ast.LetStmt(name="e", value=ast.Name("v")), ast.ExprStmt(expr=_lambda("e", explicit=False))]
	match = ast.MatchExpr(scrutinee=ast.Name("o"), arms=[ast.MatchArm(ctor="Some", pattern_arg_form="positional", binders=["v"], block=body)])
	hir = AstToHIR().lower_function_block([ast.LetStmt(name="r", value=match)], param_names=["o", "e"]).statements[0]
	arm = hir.value.arms[0]
	assert isinstance(arm.result, H.HLambda)
	assert [cap.key.root_local for cap in discover_captures(arm.result).captures] == [arm.block.statements[0].binding_id]
