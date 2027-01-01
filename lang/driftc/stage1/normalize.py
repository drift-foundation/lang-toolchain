# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
# author: Sławomir Liszniański; created: 2025-12-04
"""
Stage1 HIR normalization helpers.

At this stage we normalize HIR into canonical forms expected by stage2:
- materialize borrows of rvalues into temps
- canonicalize lvalue contexts into HPlaceExpr
"""

from __future__ import annotations

from typing import Iterable

from . import hir_nodes as H
from .borrow_materialize import BorrowMaterializeRewriter
from .node_ids import assign_node_ids, assign_callsite_ids, validate_callsite_ids, iter_hir_walk
from .place_canonicalize import PlaceCanonicalizeRewriter
from lang.driftc.core.span import Span



def _assign_missing_binding_ids(block: H.HBlock, reserved_ids: Iterable[int] = ()) -> None:
	"""
	Assign binding ids to normalized temps introduced without ids.

	Borrow materialization can introduce `HLet` + `HVar` pairs with `binding_id=None`.
	We assign stable ids here so later passes can track types/borrows.
	"""
	max_id = 0

	def _scan_expr(expr: H.HExpr) -> None:
		nonlocal max_id
		if isinstance(expr, H.HVar) and expr.binding_id is not None:
			max_id = max(max_id, expr.binding_id)
		if hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
			if isinstance(expr.base, H.HVar) and expr.base.binding_id is not None:
				max_id = max(max_id, expr.base.binding_id)
			for proj in expr.projections:
				if isinstance(proj, H.HPlaceIndex):
					_scan_expr(proj.index)
			return
		if isinstance(expr, H.HBinary):
			_scan_expr(expr.left)
			_scan_expr(expr.right)
		elif isinstance(expr, H.HUnary):
			_scan_expr(expr.expr)
		elif isinstance(expr, H.HTernary):
			_scan_expr(expr.cond)
			_scan_expr(expr.then_expr)
			_scan_expr(expr.else_expr)
		elif isinstance(expr, H.HCall):
			_scan_expr(expr.fn)
			for a in expr.args:
				_scan_expr(a)
			for kw in getattr(expr, "kwargs", []) or []:
				_scan_expr(kw.value)
		elif isinstance(expr, H.HMethodCall):
			_scan_expr(expr.receiver)
			for a in expr.args:
				_scan_expr(a)
			for kw in getattr(expr, "kwargs", []) or []:
				_scan_expr(kw.value)
		elif isinstance(expr, H.HInvoke):
			_scan_expr(expr.callee)
			for a in expr.args:
				_scan_expr(a)
			for kw in getattr(expr, "kwargs", []) or []:
				_scan_expr(kw.value)
		elif isinstance(expr, H.HField):
			_scan_expr(expr.subject)
		elif isinstance(expr, H.HIndex):
			_scan_expr(expr.subject)
			_scan_expr(expr.index)
		elif isinstance(expr, H.HBorrow):
			_scan_expr(expr.subject)
		elif hasattr(H, "HMove") and isinstance(expr, getattr(H, "HMove")):
			_scan_expr(expr.subject)
		elif hasattr(H, "HCopy") and isinstance(expr, getattr(H, "HCopy")):
			_scan_expr(expr.subject)
		elif isinstance(expr, H.HArrayLiteral):
			for el in expr.elements:
				_scan_expr(el)
		elif hasattr(H, "HMapLiteral") and isinstance(expr, getattr(H, "HMapLiteral")):
			for e in expr.entries:
				_scan_expr(e.key)
				_scan_expr(e.value)
		elif isinstance(expr, H.HExceptionInit):
			for a in expr.pos_args:
				_scan_expr(a)
			for kw in getattr(expr, "kw_args", []) or []:
				_scan_expr(kw.value)
		elif hasattr(H, "HTryExpr") and isinstance(expr, getattr(H, "HTryExpr")):
			_scan_expr(expr.attempt)
			for arm in expr.arms:
				_scan_block(arm.block)
				if arm.result is not None:
					_scan_expr(arm.result)
		elif hasattr(H, "HUnsafeExpr") and isinstance(expr, getattr(H, "HUnsafeExpr")):
			_scan_block(expr.body)
			_scan_expr(expr.result)
		elif hasattr(H, "HMatchExpr") and isinstance(expr, getattr(H, "HMatchExpr")):
			_scan_expr(expr.scrutinee)
			for arm in expr.arms:
				# Match-arm binders now carry persistent HIR binding
				# IDs allocated by `lower_match` in `ast_to_hir.py`
				# BEFORE the arm block is lowered.  Include them in
				# the max_id scan so the `next_id = max_id + 1`
				# allocation below does not collide with a persisted
				# arm binder ID when normalization introduces a new
				# temp (`__tmp_borrowN`, etc.) -- the collision shows
				# up downstream as a borrow-checker base-kind mismatch
				# or as a MIR-lowering struct-vs-scalar mismatch.
				for _abid in getattr(arm, "binder_ids", []) or []:
					if isinstance(_abid, int):
						max_id = max(max_id, _abid)
				_scan_block(arm.block)
				if arm.result is not None:
					_scan_expr(arm.result)
		elif hasattr(H, "HLambda") and isinstance(expr, getattr(H, "HLambda")):
			# Sgw 2026-05-17 #4 fix: descend into lambda params + body
			# to compute `max_id` correctly.  Without this, lambda
			# params' binding_ids (assigned upstream by the parser /
			# ast_to_hir from the same per-fn counter as outer locals)
			# are invisible here, `max_id` is stale, and the
			# `next_id = max_id + 1` allocation downstream collides
			# with a lambda param's binding_id when assigning to a
			# `__tmp_borrowN` temp.  The borrow-checker then sees two
			# bindings with the same local_id, its
			# `_bases_by_binding[local_id]` lookup returns the
			# WRONG-kind PlaceBase, the place-state dict lookup misses
			# (dataclass equality fails on `kind`), and the borrow
			# query falls back to UNINIT -- producing
			# `cannot borrow from moved or uninitialized
			# '__tmp_borrowN' [E-AUTO-e57d22a5]` at the literal-borrow
			# site whenever a `callbackN`-with-N>=1 follows.
			for p in expr.params:
				if getattr(p, "binding_id", None) is not None:
					max_id = max(max_id, int(p.binding_id))
			if getattr(expr, "body_expr", None) is not None:
				_scan_expr(expr.body_expr)
			if getattr(expr, "body_block", None) is not None:
				_scan_block(expr.body_block)

	def _scan_block(b: H.HBlock) -> None:
		nonlocal max_id
		for stmt in b.statements:
			if isinstance(stmt, H.HLocalConst) and stmt.binding_id is not None:
				max_id = max(max_id, stmt.binding_id)
			if isinstance(stmt, H.HLet) and stmt.binding_id is not None:
				max_id = max(max_id, stmt.binding_id)
			if isinstance(stmt, H.HLocalConst):
				pass  # literal value, no sub-expressions to scan
			elif isinstance(stmt, H.HLet):
				_scan_expr(stmt.value)
			elif isinstance(stmt, H.HAssign):
				_scan_expr(stmt.target)
				_scan_expr(stmt.value)
			elif isinstance(stmt, H.HReturn) and stmt.value is not None:
				_scan_expr(stmt.value)
			elif isinstance(stmt, H.HExprStmt):
				_scan_expr(stmt.expr)
			elif isinstance(stmt, H.HIf):
				_scan_expr(stmt.cond)
				_scan_block(stmt.then_block)
				if stmt.else_block:
					_scan_block(stmt.else_block)
			elif isinstance(stmt, H.HLoop):
				_scan_block(stmt.body)
			elif isinstance(stmt, H.HTry):
				_scan_block(stmt.body)
				for arm in stmt.catches:
					_scan_block(arm.block)
			elif isinstance(stmt, H.HBlock):
				_scan_block(stmt)
			elif hasattr(H, "HUnsafeBlock") and isinstance(stmt, getattr(H, "HUnsafeBlock")):
				_scan_block(stmt.block)

	_scan_block(block)
	# The scan above follows the forms it names and no others (not an `assert`,
	# not a capture list, not the binder of a `match` or `catch` arm).  A new
	# id must differ from EVERY id the block carries and from the ids of the
	# function's parameters, which may be named nowhere in the body or only in
	# a place the scan does not reach: a temporary with a parameter's id is
	# that parameter to every later pass, and the block is written to packages
	# as it leaves here.
	for obj in iter_hir_walk(block):
		for present in (getattr(obj, "binding_id", None), getattr(obj, "binder_id", None), *(obj.binder_ids if isinstance(obj, H.HMatchArm) else ())):
			if isinstance(present, int) and present > max_id:
				max_id = present
	for reserved in reserved_ids:
		if isinstance(reserved, int) and reserved > max_id:
			max_id = reserved
	next_id = max_id + 1

	scope_stack: list[dict[str, int]] = [{}]

	def _bind(name: str, bid: int) -> None:
		scope_stack[-1][name] = bid

	def _lookup(name: str) -> int | None:
		for scope in reversed(scope_stack):
			if name in scope:
				return scope[name]
		return None

	def _assign_expr(expr: H.HExpr) -> None:
		nonlocal next_id
		# A name with a module (`m.N`) is not a local, whatever the locals are called.
		if isinstance(expr, H.HVar) and expr.binding_id is None:
			bid = _lookup(expr.name) if expr.module_id is None else None
			if bid is not None:
				expr.binding_id = bid
			return
		if hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
			if isinstance(expr.base, H.HVar) and expr.base.binding_id is None and expr.base.module_id is None:
				bid = _lookup(expr.base.name)
				if bid is not None:
					expr.base.binding_id = bid
			for proj in expr.projections:
				if isinstance(proj, H.HPlaceIndex):
					_assign_expr(proj.index)
			return
		if isinstance(expr, H.HBinary):
			_assign_expr(expr.left)
			_assign_expr(expr.right)
		elif isinstance(expr, H.HUnary):
			_assign_expr(expr.expr)
		elif isinstance(expr, H.HTernary):
			_assign_expr(expr.cond)
			_assign_expr(expr.then_expr)
			_assign_expr(expr.else_expr)
		elif isinstance(expr, H.HCall):
			_assign_expr(expr.fn)
			for a in expr.args:
				_assign_expr(a)
			for kw in getattr(expr, "kwargs", []) or []:
				_assign_expr(kw.value)
		elif isinstance(expr, H.HMethodCall):
			_assign_expr(expr.receiver)
			for a in expr.args:
				_assign_expr(a)
			for kw in getattr(expr, "kwargs", []) or []:
				_assign_expr(kw.value)
		elif isinstance(expr, H.HInvoke):
			_assign_expr(expr.callee)
			for a in expr.args:
				_assign_expr(a)
			for kw in getattr(expr, "kwargs", []) or []:
				_assign_expr(kw.value)
		elif isinstance(expr, H.HField):
			_assign_expr(expr.subject)
		elif isinstance(expr, H.HIndex):
			_assign_expr(expr.subject)
			_assign_expr(expr.index)
		elif isinstance(expr, H.HBorrow):
			_assign_expr(expr.subject)
		elif hasattr(H, "HMove") and isinstance(expr, getattr(H, "HMove")):
			_assign_expr(expr.subject)
		elif hasattr(H, "HCopy") and isinstance(expr, getattr(H, "HCopy")):
			_assign_expr(expr.subject)
		elif isinstance(expr, H.HArrayLiteral):
			for el in expr.elements:
				_assign_expr(el)
		elif hasattr(H, "HMapLiteral") and isinstance(expr, getattr(H, "HMapLiteral")):
			for e in expr.entries:
				_assign_expr(e.key)
				_assign_expr(e.value)
		elif isinstance(expr, H.HExceptionInit):
			for a in expr.pos_args:
				_assign_expr(a)
			for kw in getattr(expr, "kw_args", []) or []:
				_assign_expr(kw.value)
		elif hasattr(H, "HTryExpr") and isinstance(expr, getattr(H, "HTryExpr")):
			_assign_expr(expr.attempt)
			for arm in expr.arms:
				_assign_block(arm.block)
				if arm.result is not None:
					_assign_expr(arm.result)
		elif hasattr(H, "HUnsafeExpr") and isinstance(expr, getattr(H, "HUnsafeExpr")):
			_assign_block(expr.body)
			_assign_expr(expr.result)
		elif hasattr(H, "HMatchExpr") and isinstance(expr, getattr(H, "HMatchExpr")):
			_assign_expr(expr.scrutinee)
			for arm in expr.arms:
				_assign_block(arm.block)
				if arm.result is not None:
					_assign_expr(arm.result)

	def _assign_block(b: H.HBlock) -> None:
		nonlocal next_id
		scope_stack.append({})
		try:
			for stmt in b.statements:
				if isinstance(stmt, H.HLocalConst):
					if stmt.binding_id is None:
						stmt.binding_id = next_id
						next_id += 1
					_bind(stmt.name, stmt.binding_id)
					continue
				if isinstance(stmt, H.HLet):
					_assign_expr(stmt.value)
					if stmt.binding_id is None:
						stmt.binding_id = next_id
						next_id += 1
					_bind(stmt.name, stmt.binding_id)
					continue
				if isinstance(stmt, H.HAssign):
					_assign_expr(stmt.target)
					_assign_expr(stmt.value)
					continue
				if isinstance(stmt, H.HReturn) and stmt.value is not None:
					_assign_expr(stmt.value)
					continue
				if isinstance(stmt, H.HExprStmt):
					_assign_expr(stmt.expr)
					continue
				if isinstance(stmt, H.HIf):
					_assign_expr(stmt.cond)
					_assign_block(stmt.then_block)
					if stmt.else_block:
						_assign_block(stmt.else_block)
					continue
				if isinstance(stmt, H.HLoop):
					_assign_block(stmt.body)
					continue
				if isinstance(stmt, H.HTry):
					_assign_block(stmt.body)
					for arm in stmt.catches:
						_assign_block(arm.block)
					continue
				if isinstance(stmt, H.HBlock):
					_assign_block(stmt)
					continue
				if hasattr(H, "HUnsafeBlock") and isinstance(stmt, getattr(H, "HUnsafeBlock")):
					_assign_block(stmt.block)
					continue
		finally:
			scope_stack.pop()

	_assign_block(block)


def normalize_hir(block: H.HBlock) -> H.HBlock:
	"""
	Normalize an HIR block into canonical forms expected by stage2.
	Additional normalization passes can be added here as needed.
	"""
	param_binding_ids = getattr(block, "param_binding_ids", None)
	# Order matters:
	# 1) Materialize shared borrows of rvalues into temps so borrow checking and
	#    MIR lowering can treat borrow operands as places.
	# 2) Canonicalize lvalue contexts so stage2 sees `HPlaceExpr` instead of
	#    re-deriving place-ness from arbitrary expression trees.
	block = BorrowMaterializeRewriter().rewrite_block(block)
	block = PlaceCanonicalizeRewriter().rewrite_block(block)
	# Slice 7c-2 (ABI 14, 2026-05-06): the `DVInitRewriter` pass that
	# rewrote `core.DiagnosticValue::Foo(...)` calls into `HDVInit`
	# nodes is gone — `H.HDVInit` is deleted along with the rewriter.
	# User-source `DiagnosticValue::*` was already rejected at the
	# parser/checker boundary (Slice 7a `E_DV_PUBLIC_REMOVED`), and
	# stdlib has no such usage either.
	_assign_missing_binding_ids(block, (param_binding_ids or {}).values())
	# Ensure stable per-function NodeIds for typed side tables.
	assign_node_ids(block, start=1)
	assign_callsite_ids(block, start=0)
	if __debug__:
		validate_callsite_ids(block)
	if param_binding_ids is not None:
		block.param_binding_ids = param_binding_ids
	return block
