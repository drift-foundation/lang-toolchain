#!/usr/bin/env python3
# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
# author: Sławomir Liszniański; created: 2025-12-09
"""
Borrow-check pass (Phase 1/2): track moves per Place and loans.

Scope:
- Operates as a forward dataflow over a CFG derived from HIR.
- Tracks place states (UNINIT/VALID/MOVED) and flags use-after-move.
- Applies implicit moves in consuming positions for non-Copy places (explicit
  `move` is always allowed and always moves).
- Adds explicit borrow handling (& / &mut) with shared-vs-mut conflicts.
- Loan lifetimes: a reference held by a binding keeps its loans until the last
  use of the binding (liveness); temporary borrows end with their call,
  condition or expression statement. A binding whose type holds a reference (a
  struct, an `Optional`, an array) keeps loans as a reference does, and so does a
  boxed callback (`core.callbackN`) that is bound by `val`. When a destructor can
  read the reference, the last use is the end of the scope.
- What a call returns carries the loans of the operands it borrows from. Which
  ones these are is the answer of the origin analysis (`stage1/ref_origins.py`,
  `BorrowFacts`). Not tracked: a reference that a callee stores through an
  argument (`refs.push(b.text())`), and one behind an interface value or a type
  variable.
- A block nested in an expression (match arm, `try` expression arm, unsafe
  expression) is checked as a flow of its own (`_run_flow`) whose exits join the
  state of the enclosing block.
- A throw enters a `catch` with the state of the point that throws (a call that
  can throw, `throw`, `rethrow`): what was moved by then is moved there.
- A lambda is opaque in the function that builds it: only its capture moves and
  loans apply there. Its body is checked by a checker of its own, built with
  `lambda_captures`, in which the captures are initialised places of the kind
  they were captured with.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from enum import Enum, auto
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from lang.driftc import stage1 as H
from lang.driftc.stage1 import closures as C
from lang.driftc.stage1.capture_discovery import EnclosingCaptures, capture_holds_reference, discover_captures, enclosing_captures, match_consumes_capture, roots_captured_whole
from lang.driftc.stage1.node_ids import default_should_descend, iter_hir_walk
from lang.driftc.borrow_checker import (
	EscapeLevel,
	Place,
	PlaceBase,
	PlaceKind,
	PlaceState,
	FieldProj,
	IndexProj,
	IndexKind,
	DerefProj,
	Projection,
	merge_place_state,
	place_from_expr,
	places_overlap,
)
from lang.driftc.core.diagnostics import Diagnostic
from lang.driftc.core.function_id import FunctionId, function_symbol
from lang.driftc.core.span import Span
from lang.driftc.core.internal_names import is_match_binder_name
from lang.driftc.core.types_core import ContainsRef, TypeKind, TypeTable, TypeId
from lang.driftc.checker import FnSignature, user_facing_binding_name
from lang.driftc.method_registry import CallableDecl
from lang.driftc.method_resolver import MethodResolution, SelfMode
from lang.driftc.stage1.call_info import CallInfo, CallTargetKind, IntrinsicKind
from lang.driftc.stage1.ref_origins import BorrowFacts, CallSource
from lang.driftc.call_contract import explicit_arg_param_types
from collections import deque
from functools import cache, partial
from itertools import chain, repeat


# std.core callback-wrapper functions emitted by the type checker when a call
# site passes a lambda to a Callback*/Fn* typed parameter.  These are
# transparent wrappers: for escape-level purposes the inner lambda's escape
# level is what matters, not the wrapper itself.
_CALLBACK_WRAPPER_MODULE = "std.core"
_CALLBACK_WRAPPER_NAMES: frozenset = frozenset({
	"callback0", "callback1", "callback2",
	"callback_throw0", "callback_throw1", "callback_throw2",
})


def _is_callback_wrapper_call(expr: object) -> bool:
	"""Return True iff expr is a std.core::callback0/1/2/throw0/1/2 call."""
	if not isinstance(expr, H.HCall):
		return False
	fn = expr.fn
	return (isinstance(fn, H.HVar)
		and getattr(fn, "module_id", None) == _CALLBACK_WRAPPER_MODULE
		and getattr(fn, "name", None) in _CALLBACK_WRAPPER_NAMES)


def _unwrap_callback_lambda(arg: object) -> "Optional[H.HLambda]":
	"""If arg is a callback wrapper call with a single HLambda arg, return it."""
	if not _is_callback_wrapper_call(arg):
		return None
	inner_args = getattr(arg, "args", ())
	if len(inner_args) != 1:
		return None
	inner = inner_args[0]
	return inner if isinstance(inner, H.HLambda) else None


def _rebound_binding_id(stmt: H.HAssign) -> Optional[int]:
	"""The binding that `name = value` gives a new value; None for an assignment into a place (`name.f = value`)."""
	target = stmt.target
	if isinstance(target, H.HPlaceExpr) and not target.projections:
		target = target.base
	return getattr(target, "binding_id", None) if isinstance(target, H.HVar) else None


def _may_leave_loop(node: object) -> bool:
	"""True if `node` contains a `break` or `continue` of a loop around it."""
	walk = iter_hir_walk(node, should_descend=lambda o: not isinstance(o, (H.HLoop, H.HLambda)) and default_should_descend(o))
	return any(isinstance(obj, (H.HBreak, H.HContinue)) for obj in walk)


@dataclass
class Terminator:
	"""CFG terminator describing control-flow edges out of a basic block."""

	kind: str  # "jump", "branch", "return", "throw"
	targets: List[int]
	cond: Optional[H.HExpr] = None
	value: Optional[H.HExpr] = None


@dataclass
class BasicBlock:
	"""Basic block of HIR statements with a single terminator."""

	id: int
	statements: List[H.HStmt] = field(default_factory=list)
	terminator: Optional[Terminator] = None
	# Where a `break` / `continue` in an arm nested in these statements goes.
	break_target: Optional[int] = None
	continue_target: Optional[int] = None
	# The `catch` entries that a throw in these statements can reach.
	handlers: Tuple[int, ...] = ()
	# In a nested flow: the statements of the same source block that precede this basic block.
	prefix: List[H.HStmt] = field(default_factory=list)


@dataclass(frozen=True)
class _Flow:
	"""The blocks of one flow, and for each exit block a function that finds a use of a ref after that exit."""

	blocks: Dict[int, BasicBlock]
	exit_uses: Dict[int, Callable[[int], Optional[Span]]]


# How control leaves a flow: past its end, by `break` / `continue` of a loop around it, or by a throw into a `catch`
# around it.
_EXIT_NEXT, _EXIT_BREAK, _EXIT_CONTINUE, _EXIT_CATCH = "next", "break", "continue", "catch"

# A longer path through references is tracked as "somewhere inside" the place reached so far, so that a reference
# advanced in a loop (`cur = &cur.next`) has finitely many loans.
_MAX_REBORROW_PROJECTIONS = 4

# Added to the bound of every fixed-point loop (`BorrowChecker._bounded`), which otherwise is exact for a monotone analysis.
_FIXED_POINT_SLACK = 16


class _CheckerDefect(Exception):
	"""The borrow checker cannot check the function: a defect of the compiler, reported by `check_block`."""

	def __init__(self, what: str, span: Span | None = None) -> None:
		super().__init__(what)
		self.what = what
		self.span = span


class _NotConverged(_CheckerDefect):
	"""A fixed-point analysis exceeded its bound."""

	def __init__(self, analysis: str) -> None:
		super().__init__(f"the borrow checker's analysis '{analysis}' did not converge")


class LoanKind(Enum):
	"""Kinds of borrows supported in Phase 2."""

	SHARED = auto()
	MUT = auto()


@dataclass
class _FlowState:
	"""Dataflow state at a CFG point: place validity + active loans."""

	place_states: Dict[Place, PlaceState] = field(default_factory=dict)
	loans: Set["Loan"] = field(default_factory=set)


@dataclass(frozen=True)
class Loan:
	"""A loan of a place for the lifetime of its reference (coarse-grained for now)."""

	place: Place
	kind: LoanKind
	temporary: bool = False
	live_blocks: Optional[frozenset[int]] = None  # Set for a binding that is never used: the blocks of its lexical scope.
	origin_span: Span = field(default_factory=Span)
	ref_binding_id: Optional[int] = None
	max_escape: EscapeLevel = EscapeLevel.LOCAL
	inside: bool = False  # The reference points somewhere inside `place`, not at `place` itself.
	# The place is not where the references in the value point, but behind a reference stored there: with
	# `val p = &view;`, `p` points at `view`, and the text that `view` borrows is behind it.
	behind: bool = False


def _loan_source_order(loan: Loan) -> tuple[int, int, int, int, int]:
	"""Sort key over everything a diagnostic prints about a loan; `_FlowState.loans` is a set, so its own order is arbitrary."""
	return (loan.origin_span.line or 0, loan.origin_span.column or 0, -1 if loan.ref_binding_id is None else loan.ref_binding_id, loan.kind.value, int(loan.max_escape))


@dataclass
class BorrowChecker:
	"""
	Phase-1/2 borrow checker: move tracking + coarse loans on typed HIR (CFG/dataflow).

	Inputs:
	- type_table: to answer Copy vs move-only.
	- fn_types: mapping var identities to TypeId (params/locals as available).
	"""

	type_table: TypeTable
	fn_types: Mapping[PlaceBase, TypeId]
	binding_types: Optional[Dict[int, TypeId]] = None
	binding_mutable: Optional[Dict[int, bool]] = None
	binding_names: Optional[Dict[int, str]] = None
	signatures_by_id: Optional[Mapping[FunctionId, FnSignature]] = None
	semantic_world: Optional[Any] = None
	call_resolutions: Optional[Mapping[int, object]] = None
	call_info_by_callsite_id: Optional[Mapping[int, CallInfo]] = None
	expr_types: Optional[Mapping[int, TypeId]] = None  # node id -> type of the expression
	base_lookup: Callable[[object], Optional[PlaceBase]] = lambda hv: PlaceBase(
		PlaceKind.LOCAL,
		getattr(hv, "binding_id", -1) if getattr(hv, "binding_id", None) is not None else -1,
		hv.name if hasattr(hv, "name") else str(hv),
	)
	diagnostics: List[Diagnostic] = field(default_factory=list)
	enable_auto_borrow: bool = True
	fn_name: Optional[str] = None  # Names the function in an internal compiler error.
	_current_block_id: Optional[int] = field(init=False, default=None, repr=False)
	_current_stmt_span: Optional[Span] = field(init=False, default=None, repr=False)
	_current_stmt_index: Optional[int] = field(init=False, default=None, repr=False)
	_current_block_stmts: Optional[list] = field(init=False, default=None, repr=False)
	# The statement or branch condition being checked, and the refs still used after it.
	_current_node: Optional[object] = field(init=False, default=None, repr=False)
	_current_live_after: Set[int] = field(init=False, default_factory=set, repr=False)
	_current_block: Optional[BasicBlock] = field(init=False, default=None, repr=False)
	# The loans at the start of the current statement; later ones without a binding are temporaries of the statement.
	_statement_loans: Set["Loan"] = field(init=False, default_factory=set, repr=False)
	# Per flow: refs used at or after the start of a block, after each of its statements, and after all of them.
	_ref_live_in: Dict[int, Set[int]] = field(init=False, default_factory=dict, repr=False)
	_ref_live_after_stmt: Dict[int, List[Set[int]]] = field(init=False, default_factory=dict, repr=False)
	_ref_live_out: Dict[int, Set[int]] = field(init=False, default_factory=dict, repr=False)
	# The flow being checked, and a use of the value that a ref holds now, after the current statement or condition.
	_flow: Optional[_Flow] = field(init=False, default=None, repr=False)
	_later_use: Callable[[int], Optional[Span]] = field(init=False, default=lambda rid: None, repr=False)
	# Bindings that are never used, with the blocks of their lexical scope; and those of the enclosing flows.
	_unused_ref_scopes: Dict[int, frozenset[int]] = field(init=False, default_factory=dict, repr=False)
	_outer_unused_refs: Set[int] = field(init=False, default_factory=set, repr=False)
	# Bindings whose destructor reads what they borrow.  They are among the unused ones above, also when they are used: the
	# last use is the end of the scope, unless the value is moved away before.
	_read_when_destroyed: Set[int] = field(init=False, default_factory=set, repr=False)
	# States that leave the current block before its end: (target block, state).
	_early_exits: List[Tuple[int, "_FlowState"]] = field(init=False, default_factory=list, repr=False)
	# The expressions that are statements of their own, by node identity: their value is dropped where it is made.
	_discarded_values: Set[int] = field(init=False, default_factory=set, repr=False)
	# The loans carried by the value of a match, `try`, unsafe or `replace` expression, by node identity.
	_result_loans: Dict[int, Set["Loan"]] = field(init=False, default_factory=dict, repr=False)
	# Reported once per lambda (its captures are cached), so kept when a block is checked again.
	_capture_diagnostics: List[Diagnostic] = field(init=False, default_factory=list, repr=False)
	_next_block_id: int = field(init=False, default=0, repr=False)
	_synthetic_ref_binding_ids: Set[int] = field(init=False, default_factory=set, repr=False)
	_block_facts_in: Optional[Dict[int, Set[Tuple[int, int]]]] = field(init=False, default=None, repr=False)
	_catch_binders_by_block: Dict[int, Tuple[str, Optional[int]]] = field(init=False, default_factory=dict, repr=False)
	# The error a `catch` arm holds, also without a binder: by arm identity, by `rethrow` identity (the innermost arm around
	# it), and by the block that enters the arm.  See `_collect_caught_errors`.
	_caught_error_places: Dict[int, Place] = field(init=False, default_factory=dict, repr=False)
	_rethrown_errors: Dict[int, Place] = field(init=False, default_factory=dict, repr=False)
	_caught_errors_by_block: Dict[int, Place] = field(init=False, default_factory=dict, repr=False)
	local_const_binding_ids: Set[int] = field(default_factory=set)
	copy_type_params: frozenset[TypeId] = frozenset()  # Type parameters that the function requires to be Copy.
	# When the checked block is the body of a lambda: its captures, with the binding ids the body uses for their roots.
	lambda_captures: Tuple[C.HCapture, ...] = ()
	# Then also what that lambda keeps of them, for the implicit captures of the lambdas in the block.
	enclosing_captures: Optional[EnclosingCaptures] = None
	# What the origin analysis found: what the result of each call borrows, and which destructors read a reference.  None when
	# it did not run (a unit test of this pass): only the built-in shapes are followed then.  Where it ran, a call that it has
	# no answer for is a defect of the compiler (`_CheckerDefect`), never "borrows nothing".
	borrow_facts: Optional[BorrowFacts] = None
	_may_hold_ref_cache: Dict[TypeId, bool] = field(init=False, default_factory=dict, repr=False)
	_visible_refs_cache: Dict[TypeId, Tuple[TypeId, ...]] = field(init=False, default_factory=dict, repr=False)

	def __post_init__(self) -> None:
		# Ensure we always have a binding_id -> TypeId mapping to avoid repeated scans.
		if self.binding_types is None:
			self.binding_types = {pb.local_id: ty for pb, ty in self.fn_types.items()}
		if self.binding_names is None:
			self.binding_names = {pb.local_id: pb.name for pb in self.fn_types.keys()}
		self._bases_by_binding: Dict[int, PlaceBase] = {pb.local_id: pb for pb in self.fn_types.keys()}
		# Keep the earliest binding id for a name to avoid shadowing collisions
		# when fallback name-based lookups are needed (e.g. match binders).
		self._binding_id_by_name: Dict[str, int] = {}
		for bid, name in sorted((self.binding_names or {}).items(), key=lambda it: int(it[0])):
			if name not in self._binding_id_by_name:
				self._binding_id_by_name[name] = int(bid)
		self._method_sig_by_key: Dict[Tuple[int, str], FnSignature] = {}
		# Keyed by (module, fn_name) for free-function lookup by identity when
		# call_resolutions has no entry (e.g. @intrinsic callback0/1/2).
		# Populated when a signature has escape annotations — either on the
		# sig field (legacy) or in the semantic_world overlay (world-backed).
		self._free_fn_escape_sig: Dict[Tuple[Optional[str], str], FnSignature] = {}
		if self.signatures_by_id:
			for fn_id, sig in self.signatures_by_id.items():
				if sig.is_method and sig.impl_target_type_id is not None:
					key = (sig.impl_target_type_id, sig.method_name or sig.name)
					self._method_sig_by_key[key] = sig
				if self.semantic_world is not None:
					_has_escape = self.semantic_world.get_signature_annotation(fn_id, "param_escape_level") is not None
				else:
					_has_escape = bool(sig.param_escape_level)
				if not sig.is_method and _has_escape:
					free_key: Tuple[Optional[str], str] = (fn_id.module, fn_id.name)
					if free_key not in self._free_fn_escape_sig:
						self._free_fn_escape_sig[free_key] = sig

	def _effective_escape_level(self, fn_id: Optional[FunctionId], sig: Optional[FnSignature], param_index: int) -> "EscapeLevel":
		"""Get escape level for a param.

		Production (world-backed): reads from SemanticWorld overlay.
		Test-only (no world): reads from sig.param_escape_level.
		"""
		if self.semantic_world is not None and fn_id is not None:
			return self.semantic_world.effective_param_escape_level(fn_id, param_index)
		# Test-only fallback: no SemanticWorld available.
		if sig is not None:
			return sig.effective_param_escape_level(param_index)
		return EscapeLevel.THREAD

	def _has_escape_annotations(self, fn_id: Optional[FunctionId], sig: Optional[FnSignature]) -> bool:
		"""Check if a function has any escape-level annotations.

		Production (world-backed): reads from SemanticWorld overlay.
		Test-only (no world): reads from sig.param_escape_level.
		"""
		if self.semantic_world is not None and fn_id is not None:
			return self.semantic_world.get_signature_annotation(fn_id, "param_escape_level") is not None
		# Test-only fallback.
		return sig is not None and bool(sig.param_escape_level)

	def _is_unannotated_param(self, fn_id: Optional[FunctionId], sig: Optional[FnSignature], param_index: int) -> bool:
		"""Check if a param's escape level is default/unannotated.

		Production (world-backed): reads from SemanticWorld overlay.
		Test-only (no world): reads from sig.param_escape_level.
		"""
		if self.semantic_world is not None and fn_id is not None:
			pel = self.semantic_world.get_signature_annotation(fn_id, "param_escape_level")
			if pel is not None:
				return param_index >= len(pel) or pel[param_index] is None
			return True
		# Test-only fallback.
		if sig is not None:
			_pel = sig.param_escape_level or []
			return sig.param_escape_level is None or param_index >= len(_pel) or _pel[param_index] is None
		return True

	def _base_for_binding(self, binding_id: int) -> Optional[PlaceBase]:
		return self._bases_by_binding.get(binding_id)

	def _place_from_capture_key(self, key: C.HCaptureKey) -> Optional[Place]:
		base = self._base_for_binding(int(key.root_local))
		if base is None:
			return None
		place = Place(base)
		for proj in key.proj:
			place = place.with_projection(FieldProj(proj.field))
		return place

	def _resolve_fn_id_for_call(self, expr: H.HExpr) -> Optional[FunctionId]:
		"""Resolve the FunctionId for a call expression."""
		if isinstance(expr, H.HCall):
			resolution = self.call_resolutions.get(expr.node_id) if self.call_resolutions is not None else None
			if isinstance(resolution, CallableDecl) and resolution.fn_id is not None:
				return resolution.fn_id
		if isinstance(expr, H.HMethodCall):
			call_info = self.call_info_by_callsite_id.get(getattr(expr, "callsite_id", -1)) if self.call_info_by_callsite_id else None
			if call_info is not None and hasattr(call_info.target, "fn_id"):
				return call_info.target.fn_id
		return None

	def _resolve_sig_for_call(self, expr: H.HExpr) -> Optional[FnSignature]:
		if not self.signatures_by_id:
			return None
		if isinstance(expr, H.HCall):
			resolution = self.call_resolutions.get(expr.node_id) if self.call_resolutions is not None else None
			if isinstance(resolution, CallableDecl):
				if resolution.fn_id is None:
					return None
				return self.signatures_by_id.get(resolution.fn_id)
			# Fallback for @intrinsic free-function calls (e.g. callback0/1/2) that
			# do not get a call_resolutions entry.  Use the (module, name) escape-sig
			# cache which is populated for any free function with escape annotations.
			if isinstance(expr.fn, H.HVar):
				fn_name = getattr(expr.fn, "name", None)
				fn_module = getattr(expr.fn, "module_id", None)
				if fn_name is not None:
					free_sig = self._free_fn_escape_sig.get((fn_module, fn_name))
					if free_sig is not None:
						return free_sig
			return None
		if isinstance(expr, H.HMethodCall):
			resolution = self.call_resolutions.get(expr.node_id) if self.call_resolutions is not None else None
			if isinstance(resolution, MethodResolution):
				if resolution.decl.fn_id is not None:
					return self.signatures_by_id.get(resolution.decl.fn_id)
				impl_target = resolution.decl.impl_target_type_id
				if impl_target is None:
					return None
				return self._method_sig_by_key.get((impl_target, resolution.decl.name))
		if isinstance(expr, H.HInvoke):
			call_info = self._call_info_for_expr(expr)
			if call_info is None:
				return None
			param_types = tuple(call_info.sig.param_types)
			return FnSignature(
				name="__invoke__",
				param_type_ids=param_types,
				return_type_id=call_info.sig.user_ret_type,
				declared_can_throw=call_info.sig.can_throw,
				declared_throws=call_info.sig.can_throw,
			)
		return None

	def _intrinsic_name_for_call(self, expr: H.HCall) -> Optional[IntrinsicKind]:
		call_info = self.call_info_by_callsite_id
		if call_info is None:
			return None
		key = getattr(expr, "callsite_id", None)
		if not isinstance(call_info, dict) or not isinstance(key, int):
			return None
		info = call_info.get(key)
		if info is None or info.target.kind is not CallTargetKind.INTRINSIC:
			return None
		if info.target.intrinsic is None:
			raise AssertionError("intrinsic call missing kind (typecheck/call-info bug)")
		return info.target.intrinsic

	def _call_info_for_expr(self, expr: H.HExpr) -> Optional[CallInfo]:
		call_info = self.call_info_by_callsite_id
		if call_info is None:
			return None
		key = getattr(expr, "callsite_id", None)
		if not isinstance(call_info, dict) or not isinstance(key, int):
			return None
		return call_info.get(key)

	def _param_index_for_call(
		self,
		sig: FnSignature,
		*,
		arg_index: int | None = None,
		kw_name: str | None = None,
	) -> Optional[int]:
		if kw_name is not None:
			if not sig.param_names:
				return None
			try:
				idx = sig.param_names.index(kw_name)
			except ValueError:
				return None
			if sig.is_method and idx == 0:
				return None
			return idx
		if arg_index is None:
			return None
		if sig.is_method:
			return arg_index + 1
		return arg_index

	def _visit_place_operands(self, state: _FlowState, expr: H.HExpr) -> None:
		"""Check what is evaluated to reach a place: index expressions, and the temporary of `make().field`."""
		if isinstance(expr, H.HPlaceExpr):
			place = place_from_expr(expr, base_lookup=self.base_lookup)
			for i, proj in enumerate(expr.projections):
				if isinstance(proj, H.HPlaceIndex):
					self._visit_index(state, replace(place, projections=place.projections[:i]) if place is not None else None, proj.index)
		elif isinstance(expr, H.HField):
			self._visit_place_operands(state, expr.subject)
		elif isinstance(expr, H.HIndex):
			self._visit_place_operands(state, expr.subject)
			self._visit_index(state, place_from_expr(expr.subject, base_lookup=self.base_lookup), expr.index)
		elif isinstance(expr, H.HUnary) and expr.op is H.UnaryOp.DEREF:
			self._visit_place_operands(state, expr.expr)
		elif not isinstance(expr, H.HVar):
			self._visit_expr(state, expr, consume=False, escapes=False)

	def _visit_index(self, state: _FlowState, array: Optional[Place], index: H.HExpr) -> None:
		"""Check an index expression.  The array was located before it: `xs[f(&mut xs)]` would use the old elements."""
		held = self._hold_place(state, array) if array is not None else set()
		self._visit_expr(state, index, consume=False, escapes=False)
		state.loans = state.loans - held

	def _visit_call_arg_with_param(
		self,
		state: _FlowState,
		*,
		arg_expr: H.HExpr,
		param_ty: Optional[TypeId],
		call_span: Span,
	) -> None:
		if param_ty is not None:
			td = self.type_table.get(param_ty)
			if td.kind is TypeKind.REF:
				kind_for_arg: Optional[LoanKind] = None
				if td.ref_mut is True:
					kind_for_arg = LoanKind.MUT
				elif td.ref_mut is False:
					kind_for_arg = LoanKind.SHARED
				if kind_for_arg is not None:
					place_expr = arg_expr.subject if isinstance(arg_expr, H.HBorrow) else arg_expr
					place = place_from_expr(place_expr, base_lookup=self.base_lookup)
					if place is not None:
						self._visit_place_operands(state, place_expr)
						self._borrow_place(
							state,
							place,
							kind_for_arg,
							temporary=True,
							span=getattr(arg_expr, "loc", call_span),
						)
						self._hold_operand(state, arg_expr)
						return
			else:
				if self._reject_noncopy_projected_byvalue_arg(arg_expr, fallback_span=call_span):
					return
				self._consume_expr(state, arg_expr, escapes=False)
				self._hold_operand(state, arg_expr, param_ty)
				return
		self._visit_expr(state, arg_expr, consume=False, escapes=False)
		self._hold_operand(state, arg_expr, param_ty)

	def _method_call_param_layout(
		self,
		expr: H.HMethodCall,
		*,
		resolution: Optional[MethodResolution],
		call_info: Optional[CallInfo],
	) -> tuple[Optional[list[TypeId]], int, bool, Optional[SelfMode]]:
		param_types: Optional[list[TypeId]] = None
		param_offset = 1
		params_include_receiver = True
		receiver_autoborrow: Optional[SelfMode] = None
		if isinstance(resolution, MethodResolution):
			param_types = list(resolution.decl.signature.param_types)
			receiver_autoborrow = resolution.receiver_autoborrow
			return param_types, param_offset, params_include_receiver, receiver_autoborrow
		if call_info is not None and call_info.target.kind is CallTargetKind.INDIRECT:
			recv_expr = expr.receiver.subject if isinstance(expr.receiver, H.HBorrow) else expr.receiver
			recv_place = place_from_expr(recv_expr, base_lookup=self.base_lookup)
			recv_ty = self._type_of_place(recv_place) if recv_place is not None else None
			if recv_ty is not None and self.type_table.get(recv_ty).kind is TypeKind.INTERFACE:
				param_types = explicit_arg_param_types(expr, call_info)
				param_offset = 0
				params_include_receiver = False
		if expr.mutates_receiver:
			# Built-in and interface methods have no MethodResolution. The checker marked the mutable loan.
			receiver_autoborrow = SelfMode.SELF_BY_REF_MUT
		return param_types, param_offset, params_include_receiver, receiver_autoborrow

	def _add_lambda_capture_loans(self, state: _FlowState, lam: H.HLambda) -> None:
		self._check_lambda_captures(lam)
		capture_loans: Set[Loan] = set()
		for cap in lam.captures:
			if cap.kind not in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT):
				continue
			place = self._place_from_capture_key(cap.key)
			if place is None:
				continue
			kind = LoanKind.MUT if cap.kind is C.HCaptureKind.REF_MUT else LoanKind.SHARED
			# The captures of one lambda do not conflict with each other: `b` and `b.items` may both be captured.
			before = set(state.loans)
			self._borrow_place(
				state,
				place,
				kind,
				temporary=True,
				span=cap.span if cap.span.line is not None else self._best_effort_expr_span(lam),
			)
			capture_loans |= state.loans - before
			state.loans = before
		state.loans |= capture_loans

	def _lambda_has_borrow_capture(self, lam: H.HLambda) -> bool:
		self._check_lambda_captures(lam)
		for cap in lam.captures:
			if cap.kind in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT):
				return True
		return False

	def _boxed_borrows(self, expr: H.HExpr) -> List[Tuple[C.HCapture, Place, Span]]:
		"""The captures through which a call that boxes a lambda (`core.callback0(| | => d.s.byte_length())`) points at a value.

		That is a borrowed capture (`&d.s`, or `&mut c` for a lambda that writes `c`), and any capture of a reference
		(`val p = &d;`): by borrow or by value, the box reads `d` through it.  A captured value that holds a reference inside it
		(`Optional::Some(&d)` in a struct) has no loan that the box could take over.
		"""
		if not isinstance(expr, H.HCall) or self.binding_types is None:
			return []
		found: List[Tuple[C.HCapture, Place, Span]] = []
		for lam in [*expr.args, *(kw.value for kw in expr.kwargs)]:
			if not isinstance(lam, H.HLambda) or not getattr(lam, "capture_as_move", False):
				continue
			for cap in lam.captures:
				if cap.kind not in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT) and not self._is_ref_binding_id(int(cap.key.root_local)):
					continue
				place = self._place_from_capture_key(cap.key)
				if place is not None:
					found.append((cap, place, cap.span if cap.span.line is not None else self._best_effort_expr_span(lam)))
		return found

	def _boxed_loans(self, state: _FlowState, expr: H.HExpr) -> Set[Loan]:
		"""The loans that the box made by `expr` needs up to its last use: on what it borrows, and on what is behind that.

		Without them the value could be moved or written (a caught error also sent on by `rethrow`) while the box holds its
		address.  With `val p = &d;` the box may be used after the last use of `p` itself, so it takes over the loan of `p` on
		`d`.  What it only borrows `&` it cannot write through.
		"""
		loans: Set[Loan] = set()
		for cap, place, span in self._boxed_borrows(expr):
			if cap.kind in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT) and self._state_for(state, place) is PlaceState.VALID:
				loans.add(Loan(place=place, kind=LoanKind.MUT if cap.kind is C.HCaptureKind.REF_MUT else LoanKind.SHARED, origin_span=span))
			loans |= self._loans_through_ref(state, place, is_mut=cap.kind is not C.HCaptureKind.REF)
		return loans

	def _boxes_caught_error(self, expr: H.HExpr) -> bool:
		"""True if `expr` boxes a lambda that points at a caught error."""
		return any(roots_captured_whole(self.binding_types, self.type_table)(cap.key.root_local) for cap, _place, _span in self._boxed_borrows(expr))

	def _boxes_only_error_borrows(self, expr: H.HExpr, lam: H.HLambda) -> bool:
		"""True if `expr` boxes `lam` with any number of parameters, and all that `lam` borrows are caught errors.

		Such a box is transparent, like those of `_CALLBACK_WRAPPER_NAMES`: `_boxed_loans` guards what it borrows, and
		`validate_lambdas_non_retaining` (for an explicit `&e`, `_check_boxed_error_escape`) where it goes.  A wrapper of three or
		more parameters whose lambda borrows anything else is still reported as an escape, also where it stays local.
		"""
		return self._boxes_caught_error(expr) and not self._has_ref_valued_capture(lam) and all(
			cap.kind not in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT) or roots_captured_whole(self.binding_types, self.type_table)(cap.key.root_local) for cap in lam.captures
		)

	def _check_boxed_error_escape(self, state: _FlowState, arg: H.HExpr, sig: Optional[FnSignature], fn_id: Optional[FunctionId], param_index: Optional[int], call_span: Span) -> None:
		"""Check a call argument that boxes a lambda with `captures(&e)`: the parameter may not keep the box (spec §22.2.3).

		The compiler makes such a box for a lambda passed to a callback parameter, with any number of parameters and also for a
		method.  Implicit captures are checked by `validate_lambdas_non_retaining`, which leaves explicit borrows to this pass.
		"""
		if not self._boxes_caught_error(arg):
			return
		lam = next(a for a in arg.args if isinstance(a, H.HLambda))
		if lam.explicit_captures is None:
			return
		span = getattr(lam, "loc", call_span)
		if sig is None:
			self._report_lambda_escape_if_borrowed(lam, span=span)
			return
		required = self._effective_escape_level(fn_id, sig, param_index) if param_index is not None else EscapeLevel.THREAD
		from_unannotated = self._is_unannotated_param(fn_id, sig, param_index) if param_index is not None else True
		self._check_lambda_escape_level(lam, state, required, span, from_unannotated=from_unannotated, boxed=True)

	def _captured_loan_binding_ids(self, lam: H.HLambda) -> set:
		"""Return the set of ref_binding_ids for REF/REF_MUT captures in lam."""
		self._check_lambda_captures(lam)
		ids: set = set()
		for cap in lam.captures:
			if cap.kind in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT):
				ids.add(int(cap.key.root_local))
		return ids

	def _capture_holds_reference(self, cap: C.HCapture) -> bool:
		"""True if a MOVE/COPY/SHARE capture puts a reference into the closure env.

		The captured value is judged by its type with `capture_holds_reference`:
		a reference itself, or a value that holds one anywhere inside it (a
		variant arm, a nested struct field, an array element, what an `Arc` owns).
		A projected capture is judged by the projected FIELD's type (a `&T`
		field is bitcopy, so it passes the Copy-projected gate). A type that cannot tell
		(an interface, a type variable) does not count: bounding on it would
		bound every lambda that captures a callback.
		"""
		if cap.kind in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT):
			return False
		if cap.key.proj:
			place = self._place_from_capture_key(cap.key)
			ty = self._type_of_place(place) if place is not None else None
		else:
			if int(cap.key.root_local) in self._synthetic_ref_binding_ids:
				return True
			ty = self.binding_types.get(int(cap.key.root_local)) if self.binding_types is not None else None
		return ty is not None and capture_holds_reference(cap.kind, ty, self.type_table)

	def _has_ref_valued_capture(self, lam: H.HLambda) -> bool:
		"""True if any MOVE/COPY/SHARE capture stores a reference into the env.

		Such a capture copies the raw borrow-pointer (or a value carrying it)
		into the closure env. The loan-based escape computation cannot see it:
		it tracks only REF/REF_MUT captures, and a `&T` PARAM carries no loan in
		this function's flow state at all (the borrow happened in the caller).
		Without a bound, the env carries a pointer whose referent's liveness
		nothing ties to the closure — a use-after-scope once the closure escapes
		the frame that supplied the reference.
		"""
		return any(self._capture_holds_reference(cap) for cap in lam.captures or [])

	def _lambda_escape_level(self, lam: H.HLambda, state: _FlowState) -> EscapeLevel:
		"""Compute the effective escape level of a lambda based on its captured loans."""
		self._check_lambda_captures(lam)
		# Ref-valued MOVE/COPY/SHARE captures bound the lambda at LOCAL regardless of
		# the loan-based computation below: immediate/synchronous use stays
		# legal (required <= LOCAL), while THREAD/STATIC escape sites reject
		# through the existing _check_lambda_escape_level machinery.
		ref_valued_bound = self._has_ref_valued_capture(lam)
		capture_ids = self._captured_loan_binding_ids(lam)
		if not capture_ids:
			return EscapeLevel.LOCAL if ref_valued_bound else EscapeLevel.STATIC
		matching = [ln for ln in state.loans if ln.ref_binding_id in capture_ids]
		if not matching:
			# Captures exist but no active loans tracked — conservative.
			return EscapeLevel.LOCAL
		level = min(ln.max_escape for ln in matching)
		if ref_valued_bound and level > EscapeLevel.LOCAL:
			return EscapeLevel.LOCAL
		return level

	def _report_escape_violation(self, lam: H.HLambda, state: _FlowState, required: EscapeLevel, lambda_level: EscapeLevel, span: Span, from_unannotated: bool = False) -> None:
		"""Emit an escape-level diagnostic for a lambda that cannot meet the required escape level."""
		if required >= EscapeLevel.STATIC:
			code = "E_ESCAPE_STATIC"
			msg = "closure captures borrowed value which cannot be used in a 'static callback"
		elif required >= EscapeLevel.THREAD:
			code = "E_ESCAPE_THREAD"
			msg = "closure captures borrowed value which cannot be sent to a detached virtual thread"
		elif required >= EscapeLevel.SCOPED:
			code = "E_ESCAPE_SCOPE"
			msg = "closure captures borrowed value which may not outlive the structured scope"
		else:
			code = "E_ESCAPE_STORE"
			msg = "closure captures borrowed value which cannot escape its original scope"
		notes = []
		capture_ids = self._captured_loan_binding_ids(lam)
		for loan in sorted(state.loans, key=_loan_source_order):
			if loan.ref_binding_id in capture_ids and loan.max_escape < required:
				name = self.binding_names.get(loan.ref_binding_id, "?") if self.binding_names else "?"
				notes.append(f"captured borrow of `{user_facing_binding_name(name)}` restricts escape level to {loan.max_escape.name}")
				break
		if not notes and self._has_ref_valued_capture(lam):
			for cap in lam.captures or []:
				if self._capture_holds_reference(cap):
					name = self.binding_names.get(int(cap.key.root_local), "?") if self.binding_names else "?"
					notes.append(
						f"captured `{user_facing_binding_name(name)}` holds a reference value; the closure would carry the raw "
						"pointer past the frame that supplied it"
					)
					break
		if from_unannotated:
			notes.append("parameter has no escape-level annotation; treated as THREAD in v1")
		self.diagnostics.append(Diagnostic(
			severity="error",
			code=code,
			message=msg,
			phase="borrow_check",
			span=span,
			notes=notes,
		))

	def _place_is_defined_before_stmt(self, place: Place, stmt_index: int, block_stmts: list) -> bool:
		"""Conservative syntactic check: is place provably alive across a call at stmt_index?

		Returns True if:
		- place is a function parameter, or in a lambda body a capture (always live for the function's duration), OR
		- place was let-bound or assigned to before stmt_index in block_stmts.

		HAssign to a local (no projections) counts as a definition: if the local is assigned
		in the direct block before the scope call, it was declared somewhere accessible and is
		live for the block's duration.

		Only inspects the DIRECT enclosing BasicBlock — not nested blocks or predecessor blocks
		in the CFG. This is deliberately conservative (MVP rule, §3.6). Patterns rejected by
		this check but provably safe at a deeper analysis level are documented as known false
		positives; do not relax without a design change.
		"""
		if place.base.kind in (PlaceKind.PARAM, PlaceKind.CAPTURE):
			return True
		local_id = place.base.local_id
		for i, stmt in enumerate(block_stmts):
			if i >= stmt_index:
				break
			if isinstance(stmt, H.HLet) and getattr(stmt, "binding_id", None) == local_id:
				return True
			if (isinstance(stmt, H.HAssign)
					and isinstance(stmt.target, H.HPlaceExpr)
					and not stmt.target.projections
					and getattr(stmt.target.base, "binding_id", None) == local_id):
				return True
		return False

	def _check_lambda_scope_escape(self, lam: H.HLambda, state: _FlowState, stmt_index: int, block_stmts: list, span: Span) -> bool:
		"""Check whether a LOCAL lambda can safely be passed to a SCOPED param (§3.6).

		For each captured loan:
		1. The underlying place must be VALID in the current flow state.
		2. The place must be defined before stmt_index in the direct enclosing BasicBlock
		   (conservative proxy for 'will still exist after the scope returns').

		Returns True if all captured loans pass both checks. Emits E_ESCAPE_SCOPE and
		returns False on the first failure.
		"""
		capture_ids = self._captured_loan_binding_ids(lam)
		for loan in state.loans:
			if loan.ref_binding_id not in capture_ids:
				continue
			curr = self._state_for(state, loan.place)
			if curr is not PlaceState.VALID:
				self._report_escape_violation(lam, state, EscapeLevel.SCOPED, EscapeLevel.LOCAL, span)
				return False
			if not self._place_is_defined_before_stmt(loan.place, stmt_index, block_stmts):
				self._report_escape_violation(lam, state, EscapeLevel.SCOPED, EscapeLevel.LOCAL, span)
				return False
		return True

	def _check_lambda_escape_level(self, lam: H.HLambda, state: _FlowState, required: EscapeLevel, span: Span, from_unannotated: bool = False, boxed: bool = False) -> None:
		"""Validate that lam can satisfy required escape level; emit diagnostic if not.  Else take its loans, unless it is
		`boxed` by the argument itself: visiting the box checks its borrows, and the call holds what the box carries."""
		lambda_level = self._lambda_escape_level(lam, state)
		if lambda_level < required:
			if (required == EscapeLevel.SCOPED and lambda_level == EscapeLevel.LOCAL
					and self._current_stmt_index is not None
					and self._current_block_stmts is not None):
				# SCOPED level: run scope-escape check before emitting an error.
				# If the captured places are provably alive across the scope call, accept.
				if self._check_lambda_scope_escape(lam, state, self._current_stmt_index, self._current_block_stmts, span):
					if not boxed:
						self._add_lambda_capture_loans(state, lam)
					return
				# _check_lambda_scope_escape already emitted E_ESCAPE_SCOPE
				return
			self._report_escape_violation(lam, state, required, lambda_level, span, from_unannotated=from_unannotated)
		elif required <= EscapeLevel.LOCAL and not boxed:
			self._add_lambda_capture_loans(state, lam)

	def _report_lambda_escape_if_borrowed(self, lam: H.HLambda, *, span: Span) -> None:
		if not self._lambda_has_borrow_capture(lam):
			return
		self._diagnostic(
			"closures with borrowed captures are non-escaping in v0; only immediate invocation or proven non-retaining params are supported",
			span,
		)

	def _apply_lambda_capture_moves(self, state: _FlowState, lam: H.HLambda) -> None:
		"""
		Apply the by-value captures of `lam` where it is created.

		A MOVE capture moves the place out.  A COPY or SHARE capture reads it: the place must be initialised and not
		mutably borrowed.  An item of a `captures(..)` list is checked like `copy x` or `share x` outside a lambda.  Without a
		list, the only COPY capture is that of a field which a boxed lambda reads (`_is_copy_projected_field`); an immediately
		invoked lambda borrows the same field, so it is checked as that shared borrow, with the same diagnostics, but no loan
		is kept: the lambda owns its copy.  Borrow captures are checked by `_add_lambda_capture_loans`.
		"""
		self._check_lambda_captures(lam)
		for cap in lam.captures:
			if cap.kind in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT):
				continue
			place = self._place_from_capture_key(cap.key)
			if place is None:
				continue
			if cap.kind is C.HCaptureKind.MOVE:
				self._force_move_place_use(state, place, cap.span)
				continue
			span = cap.span if cap.span.line is not None else self._best_effort_expr_span(lam)
			if lam.explicit_captures is not None:
				self._consume_place_use(state, place, span)
				continue
			before = set(state.loans)
			self._borrow_place(state, place, LoanKind.SHARED, temporary=True, span=span)
			state.loans = before

	def _is_copy_projected_field(self, key: C.HCaptureKey) -> bool:
		"""Type-aware check used to let `discover_captures` downgrade a
		MOVE-kind capture of a Copy-typed projected field (e.g. `p.count`)
		to a plain COPY read instead of rejecting it outright. Only called
		with real field types available (post type-check).

		Accepts the full Copy surface — including Copy-but-NON-bitcopy
		fields (`String`, or a Copy struct like `Tag { label: String }`)
		— since String Scope A (doc/history.md). 0.33.70
		had narrowed this to `Copy && is_bitcopy` because the non-bitcopy
		case produced a confirmed heap-use-after-free: the COPY-kind
		capture-slot READ (`hir_to_mir.py::_load_capture_from_env`)
		returned a shallow, UNMARKED view of the env's field, so a
		downstream ownership boundary (a by-value call arg) consumed the
		alias without a deep copy and the callee's drop plus the env's
		drop double-released the field's String. Scope A centralized the
		alias-marking contract (`_mark_ref_alias_if_non_bitcopy`) and
		routed the COPY-kind slot read through it, so the view is now
		deep-copied at every transfer boundary — the class of bug the
		narrowing guarded against is closed at its root, not at the gate.

		The projected-capture positives (bitcopy scalar/struct, String
		field, Tag-struct field under ASAN/Valgrind) and the still-negative
		non-Copy cases live in
		`lang/tests/driver/test_boxed_callback_projected_move_capture_rejected.py`.
		Interface-containing fields cannot reach this accept: interface
		values are non-Copy at every boundary (E_IFACE_FIELD_COPY family),
		so a Copy impl cannot cover them."""
		place = self._place_from_capture_key(key)
		if place is None:
			return False
		field_ty = self._type_of_place(place)
		if field_ty is None:
			return False
		return self._is_copy(field_ty)

	def _check_lambda_captures(self, lam: H.HLambda) -> None:
		if not lam.captures:
			resolver = self._is_copy_projected_field if self.binding_types is not None else None
			match_consumes = match_consumes_capture(self.binding_types, self.type_table) if self.binding_types is not None else None
			captured_whole = roots_captured_whole(self.binding_types, self.type_table) if self.binding_types is not None else None
			result = discover_captures(lam, is_copy_projected_field=resolver, match_consumes=match_consumes, captured_whole=captured_whole, enclosing=self.enclosing_captures)
			lam.captures = result.captures
			for d in result.diagnostics:
				self.diagnostics.append(d)
				self._capture_diagnostics.append(d)
		if self.binding_types is None:
			return
		for cap in lam.captures:
			if cap.kind is not C.HCaptureKind.COPY:
				continue
			# A projected COPY capture (e.g. `p.count`) must be validated
			# against the PROJECTED FIELD's type, not the root's — the root
			# (`Prepared`) may itself be non-Copy while the field is.
			ty = self._type_of_place(self._place_from_capture_key(cap.key)) if cap.key.proj else self.binding_types.get(cap.key.root_local)
			if ty is None or not self._is_copy(ty):
				base = self._base_for_binding(int(cap.key.root_local))
				name = base.name if base is not None else str(cap.key.root_local)
				self._diagnostic(
					f"cannot copy '{user_facing_binding_name(name)}': type is not Copy",
					cap.span,
				)

	@classmethod
	def from_typed_fn(
		cls,
		typed_fn,
		type_table: TypeTable,
		*,
		signatures_by_id: Optional[Mapping[FunctionId, FnSignature]] = None,
		enable_auto_borrow: bool = True,
		semantic_world: Optional[Any] = None,
		lambda_captures: Sequence[C.HCapture] = (),
		lambda_expr: Optional[H.HLambda] = None,
		outer_const_ids: Iterable[int] = (),
		borrow_facts: Optional[BorrowFacts] = None,
	) -> "BorrowChecker":
		"""
		Build a BorrowChecker from a TypedFn (binding-aware).

		TypedFn is expected to expose:
		  - binding_types: mapping binding_id -> TypeId
		  - binding_names: mapping binding_id -> name

		`lambda_captures` is given when the function is the body of a lambda that was type-checked as a function of its
		own: the captures of that lambda, whose roots are the `PlaceKind.CAPTURE` bindings of the body.  `lambda_expr` is the
		lambda itself.
		`outer_const_ids` are the block constants of the functions around it: a captured constant is still one, and no use
		consumes it.
		"""
		# Preserve binding identity kind (param vs local). This matters for:
		# - future ABI/calling convention decisions,
		# - diagnostics/readability (param vs local),
		# - avoiding accidental overlaps if/when we introduce nested binding scopes.
		param_ids = set(getattr(typed_fn, "param_bindings", []) or [])
		binding_place_kind = getattr(typed_fn, "binding_place_kind", None)
		fn_types = {}
		for bid, ty in typed_fn.binding_types.items():
			if binding_place_kind is not None and bid in binding_place_kind:
				kind = binding_place_kind[bid]
			else:
				kind = PlaceKind.PARAM if bid in param_ids else PlaceKind.LOCAL
			fn_types[PlaceBase(kind, bid, typed_fn.binding_names.get(bid, "_b"))] = ty

		def base_lookup(hv: object) -> Optional[PlaceBase]:
			name = hv.name if hasattr(hv, "name") else str(hv)
			bid = getattr(hv, "binding_id", None)
			if bid is None and hasattr(typed_fn, "binding_for_var"):
				bid = typed_fn.binding_for_var.get(hv.node_id)
			local_id = bid if isinstance(bid, int) else -1
			if bid is None:
				kind = PlaceKind.GLOBAL
			elif binding_place_kind is not None and local_id in binding_place_kind:
				kind = binding_place_kind[local_id]
			else:
				kind = PlaceKind.PARAM if local_id in param_ids else PlaceKind.LOCAL
			return PlaceBase(kind, local_id, name)

		# Collect local-const binding_ids from the HIR block.
		local_const_bids: set[int] = set(outer_const_ids)
		for obj in iter_hir_walk(typed_fn.body):
			if isinstance(obj, H.HLocalConst) and obj.binding_id is not None:
				local_const_bids.add(int(obj.binding_id))

		return cls(
			type_table=type_table,
			fn_types=fn_types,
			binding_types=dict(typed_fn.binding_types),
			binding_names=dict(getattr(typed_fn, "binding_names", {}) or {}),
			binding_mutable=dict(getattr(typed_fn, "binding_mutable", {}) or {}),
			signatures_by_id=signatures_by_id,
			semantic_world=semantic_world,
			call_resolutions=getattr(typed_fn, "call_resolutions", None),
			call_info_by_callsite_id=getattr(typed_fn, "call_info_by_callsite_id", None),
			expr_types=getattr(typed_fn, "expr_types", None),
			base_lookup=base_lookup,
			fn_name=function_symbol(typed_fn.fn_id) if isinstance(getattr(typed_fn, "fn_id", None), FunctionId) else None,
			enable_auto_borrow=enable_auto_borrow,
			local_const_binding_ids=local_const_bids,
			copy_type_params=getattr(typed_fn, "copy_type_params", frozenset()),
			lambda_captures=tuple(lambda_captures),
			enclosing_captures=enclosing_captures(lambda_expr, typed_fn.binding_types, type_table, captures=list(lambda_captures), copy_type_params=getattr(typed_fn, "copy_type_params", frozenset()), const_ids=frozenset(local_const_bids)) if lambda_expr is not None else None,
			borrow_facts=borrow_facts,
		)

	def _is_copy(self, ty: Optional[TypeId]) -> bool:
		"""Return True if the type is Copy per the core type table."""
		if ty is None:
			return False
		copy_status = self.type_table.copy_status(ty)
		return ty in self.copy_type_params if copy_status is None else copy_status

	def _is_optional_ref_type(self, ty: Optional[TypeId], *, is_mut: bool) -> bool:
		"""Return True if `ty` is Optional<&T> or Optional<&mut T>."""
		if ty is None:
			return False
		inst = self.type_table.get_variant_instance(ty)
		if inst is None:
			return False
		optional_base = self.type_table.get_variant_base(module_id="lang.core", name="Optional")
		if optional_base is None or inst.base_id != optional_base:
			return False
		if len(inst.type_args) != 1:
			return False
		inner = inst.type_args[0]
		td = self.type_table.get(inner)
		if td.kind is not TypeKind.REF:
			return False
		return bool(td.ref_mut) is is_mut

	def _is_ref_binding_id(self, binding_id: Optional[int]) -> bool:
		if binding_id is None or self.binding_types is None:
			return binding_id is not None and int(binding_id) in self._synthetic_ref_binding_ids
		if int(binding_id) in self._synthetic_ref_binding_ids:
			return True
		ty = self.binding_types.get(binding_id)
		return ty is not None and self._is_ref_value_type(ty)

	def _is_ref_value_type(self, ty: TypeId) -> bool:
		"""True for a type whose values hold a reference: `&T`, `Optional<&T>`, a struct with a `&T` field at any depth."""
		return self.type_table.contains_ref(ty) is ContainsRef.YES

	def _visible_refs(self, ty: TypeId) -> Tuple[TypeId, ...]:
		"""The reference types that a value of type `ty` stores itself, as far as its type shows; not those behind one of them."""
		hit = self._visible_refs_cache.get(ty)
		if hit is not None:
			return hit
		seen: Set[TypeId] = set()
		pending = [ty]
		found: List[TypeId] = []
		while pending:
			part = pending.pop()
			if part in seen:
				continue
			seen.add(part)
			td = self.type_table.get(part)
			if td.kind is TypeKind.REF:
				found.append(part)
			elif td.kind is TypeKind.STRUCT:
				inst = self.type_table.get_struct_instance(part)
				pending.extend([*inst.type_args, *inst.field_types] if inst is not None else td.param_types or [])
			elif td.kind is TypeKind.VARIANT:
				variant = self.type_table.get_variant_instance(part)
				if variant is not None:
					pending.extend([*variant.type_args, *(f for arm in variant.arms for f in arm.field_types)])
			elif td.kind is not TypeKind.FUNCTION:
				pending.extend(td.param_types or [])
		self._visible_refs_cache[ty] = tuple(found)
		return self._visible_refs_cache[ty]

	def _holds_mut_ref(self, ty: TypeId) -> bool:
		"""True if a value of type `ty` stores a `&mut`."""
		return any(self.type_table.get(ref).ref_mut for ref in self._visible_refs(ty))

	def _refs_lead_to_refs(self, ty: TypeId) -> bool:
		"""False only if what the references in a value of type `ty` point at cannot hold a reference itself."""
		refs = self._visible_refs(ty)
		return not refs or any(not self.type_table.get(ref).param_types or self._type_may_hold_ref(self.type_table.get(ref).param_types[0]) for ref in refs)

	def _state_for(self, state: _FlowState, place: Place) -> PlaceState:
		"""
		Lookup helper with UNINIT default for missing places.

		MVP precision: if a projected place (e.g. `x.field` or `arr[0]`) has no
		explicit state entry, fall back to the closest prefix state (`x`).
		This keeps move/borrow checks usable before we implement full per-subplace
		state propagation.
		"""
		if place.base.kind is PlaceKind.GLOBAL:
			return PlaceState.VALID
		if place.base.local_id in self.local_const_binding_ids:
			return PlaceState.VALID
		if place in state.place_states:
			return state.place_states[place]
		# Prefix fallback: treat unknown subplace state as the base place state.
		if place.projections:
			for n in range(len(place.projections) - 1, -1, -1):
				prefix = Place(place.base, place.projections[:n])
				if prefix in state.place_states:
					return state.place_states[prefix]
		return PlaceState.UNINIT

	def _set_state(self, state: _FlowState, place: Place, value: PlaceState) -> None:
		"""Mutate the local state map for a given place."""
		state.place_states[place] = value

	def _diagnostic(self, message: str, span: Span | None = None, *, code: str | None = None) -> None:
		"""
		Append an error-level diagnostic anchored at `span`.

		Borrow checking frequently reports *uses* that occur after the original
		borrow/move site. Anchoring errors at a best-effort span (even when it is
		just the explicit sentinel `Span()`) makes diagnostics significantly more
		actionable than emitting spanless errors.
		"""
		self.diagnostics.append(
			Diagnostic(message=message, severity="error", phase="borrowcheck", span=span or Span(), code=code)
		)

	def _note(self, message: str, span: Span | None = None) -> None:
		"""Append a note-level diagnostic anchored at `span`."""
		self.diagnostics.append(
			Diagnostic(message=message, severity="note", phase="borrowcheck", span=span or Span())
		)

	def _emit_loan_notes(self, loan: Loan) -> None:
		"""Attach notes explaining why a conflicting loan is still live."""
		self._note("borrow created here", loan.origin_span)
		if loan.ref_binding_id is None:
			return
		witness = self._later_use(loan.ref_binding_id) or self._ref_binding_ids_in_expr(self._current_node).get(loan.ref_binding_id)
		if witness is None:
			return
		self._note("borrow considered live here because of use at (on some path)", witness)

	def _consume_place_use(self, state: _FlowState, place: Place, span: Span | None = None) -> None:
		"""Consume a place in non-consuming position (use-after-move / borrow checks)."""
		if (span is None or span.line is None) and self._current_stmt_span is not None and self._current_stmt_span.line is not None:
			span = self._current_stmt_span
		curr = self._state_for(state, place)
		if curr is PlaceState.MOVED:
			self._diagnostic(f"use after move of '{user_facing_binding_name(place.base.name)}'", span, code="E_USE_AFTER_MOVE")
			return
		if curr is PlaceState.UNINIT:
			# Match-arm binders are compiler-synthesized names and may not always
			# carry a stable binding id through every lowering path. Treat them as
			# initialized when first observed at use-site.
			if is_match_binder_name(str(place.base.name)):
				self._set_state(state, place, PlaceState.VALID)
				curr = PlaceState.VALID
			else:
				self._diagnostic(f"use of uninitialized '{user_facing_binding_name(place.base.name)}'", span)
				return
		mut_loan = None
		for loan in self._conflicting_loans(state, place):
			if loan.kind is LoanKind.MUT:
				mut_loan = loan
				break
		if mut_loan is not None:
			self._diagnostic(f"cannot read '{user_facing_binding_name(place.base.name)}' while it is mutably borrowed", span)
			self._emit_loan_notes(mut_loan)
			return
		ty = self._type_of_place(place)
		if self._is_copy(ty):
			return
		# Non-Copy value uses do not implicitly move in non-consuming positions.
		return

	def _project_type(self, ty: TypeId, proj: Projection) -> Optional[TypeId]:
		td = self.type_table.get(ty)
		if isinstance(proj, DerefProj) and td.kind is TypeKind.REF and td.param_types:
			return td.param_types[0]
		if isinstance(proj, FieldProj) and td.kind is TypeKind.STRUCT:
			info = self.type_table.struct_field_info(ty, proj.name)
			return info[1] if info is not None else None
		if isinstance(proj, IndexProj) and td.kind is TypeKind.ARRAY and td.param_types:
			return td.param_types[0]
		return None

	def _type_of_place(self, place: Place) -> Optional[TypeId]:
		ty = self.fn_types.get(place.base)
		for proj in place.projections:
			if ty is None:
				return None
			ty = self._project_type(ty, proj)
		return ty

	def _is_projected_byvalue_arg(self, arg_expr: H.HExpr) -> bool:
		if hasattr(H, "HMove") and isinstance(arg_expr, getattr(H, "HMove")):
			return False
		place = place_from_expr(arg_expr, base_lookup=self.base_lookup)
		return place is not None and bool(place.projections)

	def _is_noncopy_projected_byvalue_arg(self, arg_expr: H.HExpr) -> bool:
		place = place_from_expr(arg_expr, base_lookup=self.base_lookup)
		if place is None or not place.projections:
			return False
		ty = self._type_of_place(place)
		return ty is not None and not self._is_copy(ty)

	def _best_effort_expr_span(self, expr: H.HExpr | None) -> Span:
		if expr is None:
			return Span()
		loc = getattr(expr, "loc", None)
		span = loc if isinstance(loc, Span) else Span.from_loc(loc)
		if span.line is not None:
			return span
		candidates: list[H.HExpr] = []
		if isinstance(expr, H.HField):
			candidates.append(expr.subject)
		elif isinstance(expr, H.HIndex):
			candidates.extend([expr.subject, expr.index])
		elif hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
			base_expr = getattr(expr, "base", None)
			if isinstance(base_expr, H.HExpr):
				candidates.append(base_expr)
			place_index_ty = getattr(H, "HPlaceIndex", None)
			for pr in getattr(expr, "projections", []) or []:
				if place_index_ty is not None and isinstance(pr, place_index_ty):
					idx_expr = getattr(pr, "index", None)
					if isinstance(idx_expr, H.HExpr):
						candidates.append(idx_expr)
		for cand in candidates:
			cand_loc = getattr(cand, "loc", None)
			cand_span = cand_loc if isinstance(cand_loc, Span) else Span.from_loc(cand_loc)
			if cand_span.line is not None:
				return cand_span
		return span

	def _reject_noncopy_projected_byvalue_arg(self, arg_expr: H.HExpr, *, fallback_span: Span | None = None) -> bool:
		if not self._is_noncopy_projected_byvalue_arg(arg_expr):
			return False
		span = self._best_effort_expr_span(arg_expr)
		if span.line is None and self._current_stmt_span is not None and self._current_stmt_span.line is not None:
			span = self._current_stmt_span
		if span.line is None and fallback_span is not None and fallback_span.line is not None:
			span = fallback_span
		self._diagnostic(
			"move of a projected place is not supported in v1; move a local/param or use swap/replace",
			span,
			code="E_USE_AFTER_MOVE",
		)
		return True

	def _consume_place_value(
		self,
		state: _FlowState,
		place: Place,
		*,
		consuming: bool,
		span: Span | None = None,
	) -> None:
		if consuming:
			ty = self._type_of_place(place)
			if ty is not None and not self._is_copy(ty):
				self._force_move_place_use_implicit(state, place, span)
				return
		self._consume_place_use(state, place, span)

	def _consume_expr(self, state: _FlowState, expr: H.HExpr, *, escapes: bool = False) -> None:
		self._visit_expr(state, expr, consume=True, escapes=escapes)

	def _force_move_place_use(self, state: _FlowState, place: Place, span: Span | None = None) -> None:
		"""
		Consume a place via an explicit `move` expression.

		Unlike implicit move semantics (which only apply to non-Copy types),
		`move <place>` is an explicit ownership-transfer marker and always
		invalidates the source place, even for Copy types.

		The borrow checker still enforces:
		- no moving while borrowed (overlap with any live loan), and
		- use-after-move diagnostics until the place is reinitialized.
		"""
		if (span is None or span.line is None) and self._current_stmt_span is not None and self._current_stmt_span.line is not None:
			span = self._current_stmt_span
		curr = self._state_for(state, place)
		if curr is PlaceState.MOVED:
			self._diagnostic(f"use after move of '{user_facing_binding_name(place.base.name)}'", span, code="E_USE_AFTER_MOVE")
			return
		if self._reject_move_of_borrowed_capture(place, span):
			return
		for loan in self._conflicting_loans(state, place):
			self._diagnostic(f"cannot move '{user_facing_binding_name(place.base.name)}' while borrowed", span)
			self._emit_loan_notes(loan)
			return
		self._set_state(state, place, PlaceState.MOVED)

	def _force_move_place_use_implicit(self, state: _FlowState, place: Place, span: Span | None = None) -> None:
		if (span is None or span.line is None) and self._current_stmt_span is not None and self._current_stmt_span.line is not None:
			span = self._current_stmt_span
		curr = self._state_for(state, place)
		if curr is PlaceState.MOVED:
			self._diagnostic(f"use after move of '{user_facing_binding_name(place.base.name)}'", span, code="E_USE_AFTER_MOVE")
			return
		if self._reject_move_of_borrowed_capture(place, span):
			return
		for loan in self._conflicting_loans(state, place):
			self._diagnostic(f"cannot move '{user_facing_binding_name(place.base.name)}' while borrowed", span)
			self._emit_loan_notes(loan)
			return
		self._set_state(state, place, PlaceState.MOVED)

	def _reject_move_of_borrowed_capture(self, place: Place, span: Span | None) -> bool:
		"""In a lambda body: report a move out of a place that the lambda captured `&` or `&mut`.  True when reported."""
		for cap in self.lambda_captures:
			if cap.kind not in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT):
				continue
			captured = self._place_from_capture_key(cap.key)
			if captured is None or not self._places_overlap(place, captured):
				continue
			self._diagnostic(f"cannot move '{user_facing_binding_name(place.base.name)}': the closure captures it by reference", span, code="E_MOVE_OF_BORROWED_CAPTURE")
			self._note("captured here", cap.span)
			return True
		return False

	def _conflicting_loans(self, state: _FlowState, place: Place) -> List[Loan]:
		"""The active loans that a use of `place` can conflict with, in source order: diagnostics report the first one."""
		return sorted((ln for ln in state.loans if self._places_overlap(place, ln.place)), key=_loan_source_order)

	def _places_overlap(self, a: Place, b: Place) -> bool:
		"""
		Delegation hook for the "place overlap" predicate.

		We keep this as a method so the pass can be instrumented in tests, but the
		actual overlap semantics live in `lang.driftc.borrow_checker.places_overlap`
		as a single source of truth.
		"""
		facts = None
		if self._block_facts_in is not None and self._current_block_id is not None:
			facts = self._block_facts_in.get(self._current_block_id)
		if facts and self._places_disjoint_by_fact(a, b, facts):
			return False
		return places_overlap(a, b)

	def _places_disjoint_by_fact(self, a: Place, b: Place, facts: Set[Tuple[int, int]]) -> bool:
		"""Return True when known facts prove index projections are disjoint."""
		if a.base != b.base:
			return False
		ap = a.projections
		bp = b.projections
		n = min(len(ap), len(bp))
		for idx in range(n):
			pa = ap[idx]
			pb = bp[idx]
			if pa == pb:
				continue
			if isinstance(pa, IndexProj) and isinstance(pb, IndexProj):
				if (
					pa.kind is IndexKind.VAR
					and pb.kind is IndexKind.VAR
					and pa.value is not None
					and pb.value is not None
					and pa.value != pb.value
				):
					pair = self._fact_pair(int(pa.value), int(pb.value))
					return pair in facts
			break
		return False

	@staticmethod
	def _fact_pair(a: int, b: int) -> Tuple[int, int]:
		return (a, b) if a <= b else (b, a)

	def _branch_neq_fact(self, cond: H.HExpr) -> Optional[Tuple[int, int, bool]]:
		"""
		Return (a, b, then_is_neq) when a condition proves a != b on one branch.
		"""
		invert = False
		if isinstance(cond, H.HUnary) and cond.op is H.UnaryOp.NOT:
			cond = cond.expr
			invert = True
		if not isinstance(cond, H.HBinary) or cond.op not in (H.BinaryOp.NE, H.BinaryOp.EQ):
			return None
		if not isinstance(cond.left, H.HVar) or not isinstance(cond.right, H.HVar):
			return None
		left_id = getattr(cond.left, "binding_id", None)
		right_id = getattr(cond.right, "binding_id", None)
		if left_id is None or right_id is None or left_id == right_id:
			return None
		op = cond.op
		if invert:
			op = H.BinaryOp.NE if op is H.BinaryOp.EQ else H.BinaryOp.EQ
		then_is_neq = op is H.BinaryOp.NE
		return (int(left_id), int(right_id), then_is_neq)

	def _build_block_facts(self, blocks: List[BasicBlock], base_facts: Set[Tuple[int, int]]) -> Dict[int, Set[Tuple[int, int]]]:
		"""Compute must-hold index inequality facts at block entry; `base_facts` hold where the flow starts."""
		succs: Dict[int, List[int]] = {}
		preds: Dict[int, List[int]] = {blk.id: [] for blk in blocks}
		for blk in blocks:
			succs[blk.id] = blk.terminator.targets if blk.terminator else []
			for succ in succs[blk.id]:
				preds.setdefault(succ, []).append(blk.id)

		in_facts: Dict[int, Set[Tuple[int, int]]] = {blk.id: set() for blk in blocks}
		out_edge: Dict[Tuple[int, int], Set[Tuple[int, int]]] = {}
		changed = True
		# The facts of a block only grow, by at most one per branch.
		sweeps = self._bounded("index inequality facts", len(blocks) * sum(blk.terminator is not None and blk.terminator.kind == "branch" for blk in blocks))
		while changed:
			next(sweeps)
			changed = False
			new_out: Dict[Tuple[int, int], Set[Tuple[int, int]]] = {}
			for blk in blocks:
				base = in_facts.get(blk.id, set())
				term = blk.terminator
				if term and term.kind == "branch" and term.cond is not None and len(term.targets) == 2:
					fact = self._branch_neq_fact(term.cond)
					if fact is not None:
						a, b, then_is_neq = fact
						pair = self._fact_pair(a, b)
						then_extra = {pair} if then_is_neq else set()
						else_extra = {pair} if not then_is_neq else set()
					else:
						then_extra = set()
						else_extra = set()
					new_out[(blk.id, term.targets[0])] = set(base) | then_extra
					new_out[(blk.id, term.targets[1])] = set(base) | else_extra
				else:
					for succ in succs.get(blk.id, []):
						new_out[(blk.id, succ)] = set(base)

			for blk in blocks:
				pred_list = preds.get(blk.id, [])
				if not pred_list:
					new_in = set()
				else:
					sets = [new_out.get((p, blk.id), set()) for p in pred_list]
					new_in = set(sets[0])
					for s in sets[1:]:
						new_in &= s
				if new_in != in_facts.get(blk.id, set()):
					in_facts[blk.id] = new_in
					changed = True
			out_edge = new_out

		return {bid: facts | base_facts for bid, facts in in_facts.items()}

	def _eval_temporary(self, state: _FlowState, expr: H.HExpr) -> None:
		"""
		Evaluate an expression in non-consuming position (expr stmt / cond).

		New loans created during evaluation are dropped immediately to model
		temporary borrow lifetimes (coarse NLL approximation).  Those of a binding
		stay: a match arm may have bound an outer reference.
		"""
		before = set(state.loans)
		self._visit_expr(state, expr, consume=False, escapes=False)
		state.loans = {ln for ln in state.loans if ln in before or ln.ref_binding_id is not None}

	def _borrow_place(
		self,
		state: _FlowState,
		place: Place,
		kind: LoanKind,
		*,
		temporary: bool = False,
		span: Span | None = None,
		ref_binding_id: Optional[int] = None,
	) -> None:
		"""
		Process a borrow of `place` with the given kind, enforcing lvalue validity
		and active-loan conflict rules.
		"""
		if (span is None or span.line is None) and self._current_stmt_span is not None and self._current_stmt_span.line is not None:
			span = self._current_stmt_span
		curr = self._state_for(state, place)
		if curr is PlaceState.MOVED or curr is PlaceState.UNINIT:
			self._diagnostic(f"cannot borrow from moved or uninitialized '{user_facing_binding_name(place.base.name)}'", span)
			return
		if kind is LoanKind.MUT and self.binding_mutable is not None:
			has_deref = any(isinstance(p, DerefProj) for p in place.projections)
			if not has_deref:
				mut = self.binding_mutable.get(place.base.local_id, False)
				if not mut:
					base_ty = None
					if self.binding_types is not None:
						base_ty = self.binding_types.get(place.base.local_id)
					if base_ty is not None:
						# Allow reborrowing a mutable reference held in an immutable binding, or in a field of it
						# (`_type_of_place` does not see through a shared reference on the way).
						if any(ty is not None and self.type_table.get(ty).kind is TypeKind.REF and self.type_table.get(ty).ref_mut for ty in (base_ty, self._type_of_place(place))):
							pass
						else:
							self._diagnostic(f"cannot take mutable borrow of immutable binding '{user_facing_binding_name(place.base.name)}'", span)
							return
					else:
						self._diagnostic(f"cannot take mutable borrow of immutable binding '{user_facing_binding_name(place.base.name)}'", span)
						return
			# A reassignable reference binding does not grant write access to its referent.
			if self._leads_through_ref(place, shared_only=True):
				self._diagnostic(f"cannot take mutable borrow through shared reference while accessing '{user_facing_binding_name(place.base.name)}'", span)
				return
		for loan in self._conflicting_loans(state, place):
			if kind is LoanKind.SHARED and loan.kind is LoanKind.MUT:
				self._diagnostic(
					f"cannot take shared borrow while mutable borrow active on '{user_facing_binding_name(place.base.name)}'",
					span,
				)
				self._emit_loan_notes(loan)
				return
			if kind is LoanKind.MUT:
				self._diagnostic(f"cannot take mutable borrow while borrow active on '{user_facing_binding_name(place.base.name)}'", span)
				self._emit_loan_notes(loan)
				return
		state.loans.add(
			Loan(
				place=place,
				kind=kind,
				temporary=temporary,
				live_blocks=self._unused_ref_scopes.get(ref_binding_id) if ref_binding_id is not None else None,
				origin_span=span or Span(),
				ref_binding_id=ref_binding_id,
			)
		)

	def _rebind_place_loans(self, state: _FlowState, place: Place, loans: Set[Loan]) -> None:
		"""`_bind_loans` after `swap` or `replace` wrote `place`: when it is a whole ref binding, it holds only `loans` now."""
		if not place.projections and self._is_ref_binding_id(place.base.local_id):
			state.loans = {ln for ln in state.loans if ln.ref_binding_id != place.base.local_id}
			self._bind_loans(state, place.base.local_id, loans)

	def _reference_to_place(self, place: Place) -> Optional[Place]:
		"""The last reference that is dereferenced to reach `place`, also implicitly (`p.n`); None if there is none."""
		refs = self._references_to_place(place)
		return refs[-1][0] if refs else None

	def _references_to_place(self, place: Place) -> List[Tuple[Place, Optional[bool]]]:
		"""The references that are dereferenced to reach `place`, in order, each with whether it is `&mut` (None: not known)."""
		refs: List[Tuple[Place, Optional[bool]]] = []
		ty = self.fn_types.get(place.base)
		for i, proj in enumerate(place.projections):
			td = self.type_table.get(ty) if ty is not None else None
			is_ref = td is not None and td.kind is TypeKind.REF
			if is_ref or isinstance(proj, DerefProj):
				refs.append((Place(place.base, place.projections[:i]), bool(td.ref_mut) if is_ref else None))
			if is_ref and not isinstance(proj, DerefProj):
				ty = td.param_types[0] if td.param_types else None
			ty = self._project_type(ty, proj) if ty is not None else None
		return refs

	def _reject_write_through_moved_ref(self, state: _FlowState, place: Place, span: Span) -> bool:
		"""
		Report an assignment that reaches `place` through a reference that was moved.  True when reported.

		`*p = v` does not read `*p`, but it does read `p`.  A boxed lambda that uses `p: &mut T` takes it by move.
		"""
		ref = self._reference_to_place(place)
		if ref is None or self._state_for(state, ref) is not PlaceState.MOVED:
			return False
		self._diagnostic(f"use after move of '{user_facing_binding_name(place.base.name)}'", span, code="E_USE_AFTER_MOVE")
		return True

	def _set_written(self, state: _FlowState, place: Place) -> None:
		"""
		`place` holds a value after a write to it.

		Behind a reference that is so for as long as the reference is valid.  No entry is made for it: that would hide a later
		move of the reference.
		"""
		if place in state.place_states or self._reference_to_place(place) is None:
			self._set_state(state, place, PlaceState.VALID)

	def _end_loans_behind_rebound_ref(self, state: _FlowState, place: Place) -> None:
		"""
		`p = ..` for a reference `p` changes where `p` points, not what it pointed at.

		A reference made through the old value (`val r = p.text();`) does not conflict with that, nor with what is done
		through `p` afterwards.  It holds the loans that `p` had itself (`_loans_through_ref`).
		"""
		ty = self.fn_types.get(place.base)
		if not place.projections and ty is not None and self.type_table.get(ty).kind is TypeKind.REF:
			state.loans = {ln for ln in state.loans if ln.place.base != place.base or not ln.place.projections}

	def _reject_write_while_borrowed(self, state: _FlowState, place: Place, span: Span | None = None) -> bool:
		"""
		Enforce the MVP "freeze while borrowed" rule.

		If there is any live loan overlapping the write target, the write is
		rejected. This prevents both:
		- aliasing violations (`&x` then `x = ...`), and
		- storage-invalidating mutations when borrows exist (e.g. later for arrays).

		Returns True when the write is permitted, False when rejected.
		"""
		for loan in self._conflicting_loans(state, place):
			self._diagnostic(f"cannot write to '{user_facing_binding_name(place.base.name)}' while it is borrowed", span)
			self._emit_loan_notes(loan)
			return False
		return True

	def _loan_live_here(self, loan: Loan, block_id: int) -> bool:
		"""
		Check if a loan is live at the start of a block: its binding is used later, or is never used and in scope.
		"""
		rid = loan.ref_binding_id
		if rid is None or rid in self._outer_unused_refs or rid in self._ref_live_in.get(block_id, ()):
			return True
		return loan.live_blocks is not None and block_id in loan.live_blocks

	def _filter_live_loans(self, loans: Set[Loan], block_id: int) -> Set[Loan]:
		"""Filter a loan set to those live at the given block."""
		return {ln for ln in loans if self._loan_live_here(ln, block_id)}

	def _destructor_reads_borrow(self, rid: int) -> bool:
		"""True if destroying the value of `rid` can read a reference that it holds: `val g = b.guard();`."""
		ty = self.binding_types.get(rid) if self.binding_types is not None else None
		return ty is not None and self.borrow_facts is not None and self._is_ref_value_type(ty) and self.borrow_facts.destructor_reads(ty)

	def _drop_dead_ref_bound_loans(self, state: _FlowState) -> None:
		"""End the loans of refs that are not used after the current statement."""
		if self._read_when_destroyed:
			# Whoever got a value that was moved away destroys it.
			moved = self._read_when_destroyed & self._moved_bindings(self._current_node)
			state.loans = {ln for ln in state.loans if ln.ref_binding_id not in moved}
		state.loans = {
			ln
			for ln in state.loans
			if ln.ref_binding_id is None
			or ln.temporary
			or ln.ref_binding_id in self._unused_ref_scopes
			or ln.ref_binding_id in self._outer_unused_refs
			or ln.ref_binding_id in self._current_live_after
		}

	@staticmethod
	def _moved_bindings(node: object) -> Set[int]:
		"""
		The bindings whose whole value is moved away whenever `node` is evaluated.

		A move on one path only does not count here: on the other path the binding still has its value.  (A nested block
		ends the loans for its own statements, and a `match` by value those of its scrutinee.)
		"""
		moved: Set[int] = set()

		def always(o: object) -> bool:
			if isinstance(o, (H.HBlock, H.HMatchArm, H.HTryExpr, H.HTernary, H.HLambda)) or (isinstance(o, H.HBinary) and o.op in (H.BinaryOp.AND, H.BinaryOp.OR)):
				return False
			return default_should_descend(o)

		for obj in iter_hir_walk(node, should_descend=always):
			taken: object = None
			if isinstance(obj, H.HMove):
				taken = obj.subject
			elif isinstance(obj, H.HLambda):
				moved.update(int(cap.key.root_local) for cap in obj.captures if cap.kind is C.HCaptureKind.MOVE and not cap.key.proj)
			if isinstance(taken, H.HPlaceExpr) and not taken.projections:
				taken = taken.base
			if isinstance(taken, H.HVar) and taken.binding_id is not None:
				moved.add(int(taken.binding_id))
		return moved

	def _loans_through_ref(self, state: _FlowState, place: Place, *, is_mut: bool) -> Set[Loan]:
		"""
		The loans that a borrow of `place` keeps alive besides that of `place` itself, when the binding holds references.

		With `p = &mut xs`, `&p[0]` points into `xs`: `xs` stays borrowed while the new reference is in use, even when `p`
		is not used any more.
		"""
		rid = place.base.local_id
		if not self._is_ref_binding_id(rid):
			return set()
		projections = place.projections[1:] if place.projections and isinstance(place.projections[0], DerefProj) else place.projections
		refs = self._references_to_place(place)
		base_ty = self.fn_types.get(place.base)
		starts_at_ref = base_ty is None or self.type_table.get(base_ty).kind is TypeKind.REF
		place_ty = self._type_of_place(place)
		flat = bool(place.projections) and place_ty is not None and not self._type_may_hold_ref(place_ty)
		loans: Set[Loan] = set()
		for ln in state.loans:
			if ln.ref_binding_id != rid:
				continue
			# `&p` itself (a reference to the reference) and a long path are only known to lead into the place.
			exact = starts_at_ref and not ln.behind and not ln.inside and bool(place.projections) and len(ln.place.projections) + len(projections) <= _MAX_REBORROW_PROJECTIONS
			loans.add(replace(
				ln,
				place=Place(ln.place.base, ln.place.projections + projections) if exact else ln.place,
				kind=ln.kind if is_mut else LoanKind.SHARED,
				inside=not exact,
			))
		if not refs and place.projections and starts_at_ref:
			return loans  # A path whose types are not known.
		if not refs:
			# A reference to the storage of the binding: what the binding borrows is behind it.
			return set() if flat else {replace(ln, behind=True) for ln in loans}
		if len(refs) > 1:
			loans = self._loans_behind(loans, keep=refs[-1][1] is not False)
		return {ln for ln in loans if not (flat and ln.behind)}

	@staticmethod
	def _loans_behind(loans: Set[Loan], *, keep: bool) -> Set[Loan]:
		"""
		The loans of what is reached through a reference stored behind a value that has `loans`.

		How far behind is not recorded, so what is found there may lead further.  A shared reference that was read out of a
		place does not depend on the place any more; with `keep` the loans of the place itself stay.
		"""
		found = {replace(ln, behind=far) for ln in loans if ln.behind for far in (False, True)}
		return found | {ln for ln in loans if keep and not ln.behind}

	def _carried_loans(self, state: _FlowState, expr: Optional[H.HExpr]) -> Set[Loan]:
		"""
		The loans that the references in the value of `expr` depend on.

		A binding that receives the value takes them over (`_bind_loans`).  Called after `expr` was checked.  The result of
		a call depends on what the callee returns (`_call_result_loans`).
		"""
		if expr is None:
			return set()
		if isinstance(expr, H.HBorrow):
			place = place_from_expr(expr.subject, base_lookup=self.base_lookup)
			if place is None:
				return self._carried_loans(state, expr.subject)
			direct = Loan(place=place, kind=LoanKind.MUT if expr.is_mut else LoanKind.SHARED, origin_span=self._best_effort_expr_span(expr))
			return {direct} | self._loans_through_ref(state, place, is_mut=expr.is_mut)
		if isinstance(expr, (H.HMove, H.HCopy)):
			return self._carried_loans(state, expr.subject)
		if isinstance(expr, H.HUnary) and expr.op is H.UnaryOp.DEREF and isinstance(expr.expr, H.HBorrow):
			# `*&r` reads `r`.
			return self._carried_loans(state, expr.expr.subject)
		place = place_from_expr(expr, base_lookup=self.base_lookup)
		if place is not None:
			# Reading a reference, or a value that holds one: `r`, `*rr` with `rr: & &T`, `view.name`.
			if not self._is_ref_binding_id(place.base.local_id):
				return set()
			value_ty = self._type_of_expr(expr, place)
			if value_ty is not None and not self._is_ref_value_type(value_ty):
				return set()
			loans = {replace(ln, inside=ln.inside or bool(place.projections)) for ln in state.loans if ln.ref_binding_id == place.base.local_id}
			if self._references_to_place(place):
				loans = self._loans_behind(loans, keep=value_ty is None or self._holds_mut_ref(value_ty))
			return loans
		if isinstance(expr, H.HTernary):
			return self._carried_loans(state, expr.then_expr) | self._carried_loans(state, expr.else_expr)
		if id(expr) in self._result_loans:
			return self._result_loans[id(expr)] | (self._carried_loans(state, expr.attempt) if isinstance(expr, H.HTryExpr) else set())
		if isinstance(expr, (H.HField, H.HIndex)) or (isinstance(expr, H.HUnary) and expr.op is H.UnaryOp.DEREF):
			# Read out of a value that is not stored anywhere: `b.view().name`, `*b.view_ref()`.
			value_ty = self._type_of_expr(expr, None)
			if value_ty is not None and not self._is_ref_value_type(value_ty):
				return set()
			return self._carried_loans(state, expr.expr if isinstance(expr, H.HUnary) else expr.subject)
		constructs = isinstance(expr, H.HCall) and self._call_info_is_constructor(expr)
		parts = [*expr.args, *(kw.value for kw in expr.kwargs)] if constructs else self._literal_operands(expr)
		if parts or constructs:
			return {ln for part in parts for ln in self._carried_loans(state, part)}
		if self._boxed_borrows(expr):
			return self._boxed_loans(state, expr)
		if isinstance(expr, (H.HCall, H.HMethodCall, H.HInvoke)) and self.borrow_facts is not None:
			return self._call_result_loans(state, expr)
		if isinstance(expr, H.HCall) and expr.origin == "for_iter":
			return {replace(ln, inside=True) for ln in self._iterated_loans(state, expr.args[0])}
		if isinstance(expr, H.HCall) and expr.origin == "for_next":
			# The item borrows what the loop runs over.
			iterator = expr.args[0].subject if isinstance(expr.args[0], H.HBorrow) else expr.args[0]
			place = place_from_expr(iterator, base_lookup=self.base_lookup)
			return {ln for ln in state.loans if place is not None and ln.ref_binding_id == place.base.local_id}
		source: Optional[H.HExpr] = None
		is_mut = False
		if isinstance(expr, H.HMethodCall) and expr.borrows_receiver:
			source = expr.receiver
		elif isinstance(expr, (H.HCall, H.HMethodCall, H.HInvoke)) and self._call_returns_optional_mut_ref(expr):
			source = expr.receiver if isinstance(expr, H.HMethodCall) else expr.args[0] if expr.args else None
			is_mut = True
		if isinstance(source, H.HBorrow):
			source = source.subject
		place = place_from_expr(source, base_lookup=self.base_lookup) if source is not None else None
		if place is None:
			# `(c ? r : s).get(0)`: the element borrows what the reference borrows.
			return {replace(ln, inside=True) for ln in self._carried_loans(state, source)} if source is not None and not is_mut else set()
		direct = Loan(place=place, kind=LoanKind.MUT if is_mut else LoanKind.SHARED, origin_span=self._best_effort_expr_span(expr), inside=True)
		return {direct} | {replace(ln, inside=True) for ln in self._loans_through_ref(state, place, is_mut=is_mut)}

	def _type_of_expr(self, expr: H.HExpr, place: Optional[Place]) -> Optional[TypeId]:
		"""The type of an expression; `place` is the one it names, if any."""
		if place is not None and not place.projections:
			# The body of a lambda sees a variable captured by borrow as a reference; the place is the variable.
			return self.fn_types.get(place.base)
		ty = self.expr_types.get(expr.node_id) if self.expr_types else None
		return ty if ty is not None or place is None else self._type_of_place(place)

	def _call_result_loans(self, state: _FlowState, call: H.HExpr) -> Set[Loan]:
		"""
		The loans that the result of `call` depends on: `val r = b.text();` borrows `b` for as long as `r` is used.

		The origin analysis says which operands the callee can return a reference into, or a reference out of
		(`CallSource`); this finds the places behind them.  An `&mut` in the result keeps the place borrowed `&mut`, a
		result with shared references only `&`, also when the callee took the operand by `&mut`.
		"""
		info = self._call_info_for_expr(call)
		result_ty = info.sig.user_ret_type if info is not None else self._type_of_expr(call, None)
		if result_ty is None or not self._is_ref_value_type(result_ty):
			return set()
		if id(call) not in self.borrow_facts.call_sources:
			raise _CheckerDefect("the origin analysis has no answer for what the result of this call borrows", self._best_effort_expr_span(call))
		result_mut = self._holds_mut_ref(result_ty)
		leads_further = self._refs_lead_to_refs(result_ty)
		span = self._best_effort_expr_span(call)
		loans: Set[Loan] = set()
		for source in self.borrow_facts.call_sources[id(call)][1]:
			given = self._operand_loans(state, source, span, is_mut=result_mut and source.by_mut)
			if source.points or source.through:
				# `through`: reached by a `&mut` or a raw pointer in the operand, it is valid only while nobody else uses that.
				loans |= given
			if source.holds:
				loans |= self._loans_behind(given, keep=False)
		return {replace(ln, inside=True, origin_span=span, kind=ln.kind if result_mut else LoanKind.SHARED) for ln in loans if leads_further or not ln.behind}

	def _operand_loans(self, state: _FlowState, source: CallSource, span: Span, *, is_mut: bool) -> Set[Loan]:
		"""The loans of the value that the callee gets for an operand: a place that is passed by reference is borrowed."""
		operand = source.operand.subject if isinstance(source.operand, H.HBorrow) else source.operand
		place = place_from_expr(operand, base_lookup=self.base_lookup)
		ty = self._type_of_expr(operand, place)
		is_ref = not isinstance(source.operand, H.HBorrow) and ty is not None and self.type_table.get(ty).kind is TypeKind.REF
		if is_ref or not source.by_ref:
			loans = self._carried_loans(state, source.operand)
			if place is not None and is_ref and self.type_table.get(ty).ref_mut:
				# `p.text()` with `p: &mut B`: no write through `p` while the result is used.
				loans = loans | {Loan(place=place.with_projection(DerefProj()), kind=LoanKind.MUT if is_mut else LoanKind.SHARED, origin_span=span)}
			return loans
		if place is None:
			# A temporary, or a place in what a temporary points at.
			root = self._temporary_root(operand)
			held = self._carried_loans(state, root)
			return {replace(ln, behind=far) for ln in held for far in ((True,) if root is operand else (False, True))}
		loans = self._loans_through_ref(state, place, is_mut=True)
		if not self._leads_through_ref(place, shared_only=True):
			loans = loans | {Loan(place=place, kind=LoanKind.MUT if is_mut else LoanKind.SHARED, origin_span=span)}
		return loans

	@staticmethod
	def _temporary_root(expr: H.HExpr) -> H.HExpr:
		"""The value that a field, an element or a dereference is read from: `f()` in `(*f()).name[0]`."""
		while True:
			if isinstance(expr, (H.HField, H.HIndex)):
				expr = expr.subject
			elif isinstance(expr, H.HUnary) and expr.op is H.UnaryOp.DEREF:
				expr = expr.expr
			else:
				return expr

	def _iterated_loans(self, state: _FlowState, source: H.HExpr) -> Set[Loan]:
		"""The loans of what a `for` loop runs over; an iterable passed by value has none."""
		if isinstance(source, H.HUnary) and source.op is H.UnaryOp.DEREF and isinstance(source.expr, H.HBorrow):
			# The type checker turns `iter(&r)` with a reference `r` into `iter(*&r)`.
			source = source.expr.subject
		loans = self._carried_loans(state, source)
		place = place_from_expr(source, base_lookup=self.base_lookup)
		ty = self._type_of_place(place) if place is not None else None
		if ty is not None and self.type_table.get(ty).kind is TypeKind.REF:
			# `for x in p` with `p: &mut Array<T>` also borrows through `p` itself.
			kind = LoanKind.MUT if self.type_table.get(ty).ref_mut else LoanKind.SHARED
			loans = loans | {Loan(place=place, kind=kind, origin_span=self._best_effort_expr_span(source))}
		return loans

	def _hold_operand(self, state: _FlowState, operand: H.HExpr, param_ty: Optional[TypeId] = None) -> Set[Loan]:
		"""
		Keep what the value of a checked operand borrows borrowed while the operands after it are evaluated, and during the
		call: `f(xs.get(0), xs.remove(0))`.

		Adds temporary loans, which a call ends when it returns.  Returns those it added.
		"""
		if param_ty is not None and not self._type_may_hold_ref(param_ty):
			return set()
		held = {replace(ln, ref_binding_id=None, temporary=True, live_blocks=None) for ln in self._carried_loans(state, operand)} - state.loans
		state.loans = state.loans | held
		return held

	def _hold_place(self, state: _FlowState, place: Place) -> Set[Loan]:
		"""`_hold_operand` for a place whose address is taken before the operands after it are evaluated.  They may read it."""
		held = {Loan(place=place, kind=LoanKind.SHARED, temporary=True, origin_span=self._current_stmt_span or Span())} - state.loans
		state.loans = state.loans | held
		return held

	@staticmethod
	def _literal_operands(expr: H.HExpr) -> List[H.HExpr]:
		"""The operands that an array or map literal or an error constructor stores in its value."""
		if isinstance(expr, H.HArrayLiteral):
			return list(expr.elements)
		if isinstance(expr, H.HMapLiteral):
			return [operand for entry in expr.entries for operand in (entry.key, entry.value)]
		if isinstance(expr, H.HExceptionInit):
			return [*expr.pos_args, *(kw.value for kw in expr.kw_args)]
		return []

	def _bind_loans(self, state: _FlowState, dst_rid: int, loans: Set[Loan]) -> None:
		"""Make `dst_rid` the holder of `loans`, next to those it holds."""
		live_blocks = self._unused_ref_scopes.get(dst_rid)
		state.loans = state.loans | {replace(ln, ref_binding_id=dst_rid, temporary=False, live_blocks=live_blocks) for ln in loans}

	def _param_types_for_call(self, expr: H.HCall) -> Optional[List[TypeId]]:
		"""Return param TypeIds for a call if a signature is available; otherwise None."""
		if not self.signatures_by_id:
			return None
		resolution = self.call_resolutions.get(expr.node_id) if self.call_resolutions is not None else None
		if isinstance(resolution, CallableDecl) and resolution.fn_id is not None:
			sig = self.signatures_by_id.get(resolution.fn_id)
			if sig and sig.param_type_ids:
				return sig.param_type_ids
		return None

	def _build_regions(self, blocks: List[BasicBlock], scopes: List[Set[int]], exit_live: Dict[int, Set[int]]) -> None:
		"""
		Compute where each ref binding is live in one flow.

		NLL-lite policy: a ref binding is live until its last use, by a fixed-point liveness analysis over the CFG.
		`exit_live` gives the refs used after the flow, per exit block.
		"""
		let_blocks: Dict[int, int] = {}  # ref bound by a `let` of this flow -> its block
		used: Set[int] = set()
		uses_stmt: Dict[int, List[Set[int]]] = {blk.id: [set() for _ in blk.statements] for blk in blocks}
		defs_stmt: Dict[int, List[Set[int]]] = {blk.id: [set() for _ in blk.statements] for blk in blocks}
		jumps_stmt: Dict[int, List[bool]] = {blk.id: [blk.break_target is not None and _may_leave_loop(stmt) for stmt in blk.statements] for blk in blocks}
		uses_term: Dict[int, Set[int]] = {blk.id: set() for blk in blocks}
		succs: Dict[int, List[int]] = {blk.id: blk.terminator.targets if blk.terminator else [] for blk in blocks}

		def _record_uses(node: object, into: Set[int]) -> None:
			rids = set(self._ref_binding_ids_in_expr(node))
			into |= rids
			used.update(rids)

		for blk in blocks:
			for stmt_i, stmt in enumerate(blk.statements):
				stmt_uses = uses_stmt[blk.id][stmt_i]
				if isinstance(stmt, H.HLet):
					bid = getattr(stmt, "binding_id", None)
					if bid is not None and (self._call_returns_optional_mut_ref(stmt.value) or getattr(stmt.value, "origin", None) == "for_iter"):
						self._synthetic_ref_binding_ids.add(int(bid))
					_record_uses(stmt.value, stmt_uses)
					if self._is_ref_binding_id(bid):
						defs_stmt[blk.id][stmt_i].add(int(bid))
						let_blocks.setdefault(int(bid), blk.id)
				elif isinstance(stmt, H.HAssign):
					tgt_bid = _rebound_binding_id(stmt)
					if tgt_bid is not None and self._call_returns_optional_mut_ref(stmt.value):
						self._synthetic_ref_binding_ids.add(int(tgt_bid))
					_record_uses(stmt, stmt_uses)
					if self._is_ref_binding_id(tgt_bid):
						defs_stmt[blk.id][stmt_i].add(int(tgt_bid))
				else:
					# `r += 1` through a ref reads it; it does not bind it to another place.
					_record_uses(stmt, stmt_uses)
			if blk.terminator:
				_record_uses(blk.terminator.cond, uses_term[blk.id])
				_record_uses(blk.terminator.value, uses_term[blk.id])

		live_in: Dict[int, Set[int]] = {blk.id: set(exit_live.get(blk.id, ())) for blk in blocks}
		live_out: Dict[int, Set[int]] = {blk.id: set() for blk in blocks}
		live_after: Dict[int, List[Set[int]]] = {blk.id: [set() for _ in blk.statements] for blk in blocks}
		changed = True
		# The live refs of a block only grow.
		sweeps = self._bounded("reference liveness", len(blocks) * len(used.union(*exit_live.values())))
		while changed:
			next(sweeps)
			changed = False
			for blk in reversed(blocks):
				if blk.id in exit_live:
					continue
				# Any statement can throw into a handler; an arm in a statement can leave the loop around the block.
				live_catch: Set[int] = set().union(*(live_in[h] for h in blk.handlers))
				live_loop_exits: Set[int] = live_in.get(blk.break_target, set()) | live_in.get(blk.continue_target, set())
				live = set().union(live_catch, *(live_in[succ] for succ in succs[blk.id]))
				if blk.terminator is not None and _may_leave_loop(blk.terminator.cond):
					live |= live_loop_exits
				live_out[blk.id] = set(live)
				live |= uses_term[blk.id]
				for i in range(len(blk.statements) - 1, -1, -1):
					live_after[blk.id][i] = set(live)
					live = (live - defs_stmt[blk.id][i]) | uses_stmt[blk.id][i] | live_catch
					if jumps_stmt[blk.id][i]:
						live |= live_loop_exits
				if live != live_in[blk.id]:
					live_in[blk.id] = live
					changed = True
		self._ref_live_in = live_in
		self._ref_live_out = live_out
		self._ref_live_after_stmt = live_after

		self._unused_ref_scopes = {}
		for rid, def_block in let_blocks.items():
			# A binding without any use stays borrowed to the end of its lexical scope; `_`-prefixed names are treated as
			# intentionally discarded and do not keep a borrow alive past the statement.
			name = self.binding_names.get(rid) if self.binding_names is not None else None
			if self._destructor_reads_borrow(rid):
				self._read_when_destroyed.add(rid)
				self._unused_ref_scopes[rid] = frozenset(min((s for s in scopes if def_block in s), key=len))
			elif rid not in used and not (isinstance(name, str) and name.startswith("_")):
				self._unused_ref_scopes[rid] = frozenset(min((s for s in scopes if def_block in s), key=len))

	def _find_use(self, flow: _Flow, start: int, step: Optional[int], rid: int) -> Optional[Span]:
		"""
		The span of a later use of the value that ref `rid` holds in block `start` of `flow`: at the start of the block, or,
		with `step`, during that statement (or, after the last one, the branch condition), whose own uses do not count.

		Follows the steps by which `_build_regions` finds a ref live, depth-first with the successors in order: a use after
		`r = ..` is one of another value, and what `r` held before goes on only by a throw or by leaving a loop up to there.
		The search ends because it enters each block at most once.
		"""
		rounds = self._bounded("use of a reference", len(flow.blocks))
		entered: Set[int] = set()
		pending: List[Tuple[int, Optional[int]]] = [(start, step)]
		while pending:
			block_id, step = pending.pop()
			if step is None:
				if block_id in entered:
					continue
				entered.add(block_id)
			next(rounds)
			if block_id in flow.exit_uses:
				span = flow.exit_uses[block_id](rid)
				if span is not None:
					return span
				continue
			blk = flow.blocks[block_id]
			term = blk.terminator
			leaves = bound = False
			for i in range(step or 0, len(blk.statements)):
				stmt = blk.statements[i]
				span = self._ref_binding_ids_in_expr(stmt.value if isinstance(stmt, H.HLet) else stmt).get(rid) if i != step else None
				if span is not None:
					return span
				leaves = leaves or _may_leave_loop(stmt)
				if (stmt.binding_id if isinstance(stmt, H.HLet) else _rebound_binding_id(stmt) if isinstance(stmt, H.HAssign) else None) == rid:
					bound = True
					break
			targets: List[Optional[int]] = []
			if term is not None and not bound:
				span = self._ref_binding_ids_in_expr([term.cond, term.value]).get(rid) if step != len(blk.statements) else None
				if span is not None:
					return span
				leaves = leaves or _may_leave_loop(term.cond)
				targets.extend(term.targets)
			targets.extend(blk.handlers)
			if leaves:
				targets.extend((blk.break_target, blk.continue_target))
			pending.extend((target, None) for target in reversed(targets) if target is not None)
		return None

	def _ref_binding_ids_in_expr(self, node: object, *, skip: Optional[object] = None) -> Dict[int, Span]:
		"""The ref bindings used anywhere in `node`, each with the span of its first use.

		Every HIR node kind counts, including lambda bodies, f-strings and the statements nested in match arms: a use
		this walk missed would end the loan early.  The target of `r = ..` is not a use, and a binding made inside
		`node` is not visible outside it.  `skip` names a sub-expression to leave out."""
		uses: Dict[int, Span] = {}
		bound: Set[int] = set()
		rebound: Set[int] = set()
		for obj in iter_hir_walk(node, should_descend=lambda o: o is not skip and not isinstance(o, H.HBlock) and default_should_descend(o)):
			if isinstance(obj, H.HVar):
				if id(obj) not in rebound and self._is_ref_binding_id(getattr(obj, "binding_id", None)):
					uses.setdefault(int(obj.binding_id), getattr(obj, "loc", Span()))
			elif isinstance(obj, H.HLet) and obj.binding_id is not None:
				bound.add(int(obj.binding_id))
			elif isinstance(obj, H.HMatchArm):
				bound.update(int(bid) for bid in obj.binder_ids)
			elif isinstance(obj, H.HAssign) and _rebound_binding_id(obj) is not None:
				rebound.add(id(obj.target.base if isinstance(obj.target, H.HPlaceExpr) else obj.target))
			elif isinstance(obj, H.HBlock):
				# A ref bound by an earlier statement of the block is not used from outside by the later ones.
				bound_here: Set[int] = set()
				for stmt in obj.statements:
					for rid, span in self._ref_binding_ids_in_expr(stmt, skip=skip).items():
						if rid not in bound_here:
							uses.setdefault(rid, span)
					bid = stmt.binding_id if isinstance(stmt, H.HLet) else _rebound_binding_id(stmt) if isinstance(stmt, H.HAssign) else None
					if bid is not None:
						bound_here.add(int(bid))
		return {rid: span for rid, span in uses.items() if rid not in bound}

	def _expr_references_any_binder(self, expr: Optional[H.HExpr], binder_ids: Set[int]) -> bool:
		"""Return True iff `expr` (recursively) contains an `HVar`
		whose `binding_id` is in `binder_ids`.

		Used by the match-arm-binder escape detector: when an HAssign
		/ HLet RHS contains an arm-binder reference and the target
		binding is outside the arm scope, we treat that as an escape.
		"""
		if expr is None or not binder_ids:
			return False
		found = [False]

		def _walk(node: object) -> None:
			if found[0] or node is None:
				return
			if isinstance(node, H.HVar):
				bid = getattr(node, "binding_id", None)
				if bid is not None and int(bid) in binder_ids:
					found[0] = True
				return
			if hasattr(H, "HPlaceExpr") and isinstance(node, getattr(H, "HPlaceExpr")):
				_walk(node.base)
				for proj in node.projections:
					if isinstance(proj, H.HPlaceIndex):
						_walk(proj.index)
				return
			if isinstance(node, H.HField):
				_walk(node.subject); return
			if isinstance(node, H.HIndex):
				_walk(node.subject); _walk(node.index); return
			if isinstance(node, H.HBorrow):
				_walk(node.subject); return
			if isinstance(node, H.HCall):
				_walk(node.fn)
				for a in node.args:
					_walk(a)
				for kw in node.kwargs:
					_walk(kw.value)
				return
			if isinstance(node, H.HMethodCall):
				_walk(node.receiver)
				for a in node.args:
					_walk(a)
				for kw in node.kwargs:
					_walk(kw.value)
				return
			if isinstance(node, H.HInvoke):
				_walk(node.callee)
				for a in node.args:
					_walk(a)
				for kw in node.kwargs:
					_walk(kw.value)
				return
			if isinstance(node, H.HBinary):
				_walk(node.left); _walk(node.right); return
			if isinstance(node, H.HUnary):
				_walk(node.expr); return
			if isinstance(node, H.HTernary):
				_walk(node.cond); _walk(node.then_expr); _walk(node.else_expr); return
			if isinstance(node, H.HArrayLiteral):
				for el in node.elements:
					_walk(el)
				return
			# Conservatively no-op for nodes we don't recognize —
			# escape detection is one-way (false-negative is the
			# safe direction for the user-facing diagnostic surface;
			# false-positive would block valid programs).

		_walk(expr)
		return found[0]

	def _arm_binder_target_bid(self, expr: object) -> Optional[int]:
		"""Best-effort: extract the root binding id of an assignment
		target.  Returns None for non-binding-rooted targets (e.g.
		anonymous places)."""
		if isinstance(expr, H.HVar):
			return getattr(expr, "binding_id", None)
		if hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
			return self._arm_binder_target_bid(expr.base)
		if isinstance(expr, H.HField):
			return self._arm_binder_target_bid(expr.subject)
		if isinstance(expr, H.HIndex):
			return self._arm_binder_target_bid(expr.subject)
		return None

	def _type_may_hold_ref(self, ty: TypeId, _seen: Optional[Set[TypeId]] = None) -> bool:
		"""False only if no value of type `ty` can contain a reference or a pointer."""
		if ty in self._may_hold_ref_cache:
			return self._may_hold_ref_cache[ty]
		seen = _seen if _seen is not None else set()
		if ty in seen:
			return False
		seen.add(ty)
		td = self.type_table.get(ty)
		inst = self.type_table.get_struct_instance(ty) if td.kind is TypeKind.STRUCT else self.type_table.get_variant_instance(ty) if td.kind is TypeKind.VARIANT else None
		if td.kind in (TypeKind.SCALAR, TypeKind.VOID, TypeKind.ERROR):
			result = False
		elif td.kind in (TypeKind.ARRAY, TypeKind.RAW_PTR, TypeKind.FNRESULT) and td.param_types:
			result = any(self._type_may_hold_ref(part, seen) for part in td.param_types)
		elif inst is not None:
			parts = [*inst.type_args, *(inst.field_types if td.kind is TypeKind.STRUCT else [f for arm in inst.arms for f in arm.field_types])]
			result = any(self._type_may_hold_ref(part, seen) for part in parts)
		else:
			# A reference, an interface or function value, a type parameter, or a type that is not resolved.
			result = True
		if _seen is None or result:
			self._may_hold_ref_cache[ty] = result
		return result

	def _call_may_keep_reference(self, call: H.HExpr) -> bool:
		"""
		True if a reference passed to `call` may outlive it: in the result, or in something another argument gives access
		to.  `cmp(a: &String, b: &String) -> Int` has no such place.
		"""
		info = self._call_info_for_expr(call)
		if info is None or info.target.kind is CallTargetKind.INDIRECT:
			return True
		if self._type_may_hold_ref(info.sig.user_ret_type):
			return True
		for ty in info.sig.param_types:
			td = self.type_table.get(ty)
			if self._type_may_hold_ref(td.param_types[0] if td.kind is TypeKind.REF and td.param_types else ty):
				return True
		return False

	def _expr_passes_binder_to_call(self, expr: Optional[object], binder_ids: Set[int]) -> bool:
		"""Return True iff `expr` (recursively) contains an HCall /
		HMethodCall / HInvoke whose arguments or receiver reference
		an arm binder in `binder_ids`.

		Conservative call-escape detection.  We can't see what a
		callee does with a borrowed argument; treat any call that
		takes an arm binder as potentially storing it, unless its
		signature has no place for a reference
		(`_call_may_keep_reference`).  The match
		handler then keeps the scrutinee loan live (rather than
		dropping it as the no-escape case does), so subsequent
		owner mutation / move / reassign is rejected by the
		standard loan-conflict check.

		This closes the UAF that direct-escape-only detection
		missed:

		    fn store(slot: &mut Optional<&mut T>, p: &mut T) { *slot = Some(p); }
		    val _ = match &mut r {
		        Ok(x) => { store(&mut leaked, x); 0 }, ...
		    };
		    r = make_err();   // ← without call detection, this was
		                       //   accepted; with it, rejected
		"""
		if expr is None or not binder_ids:
			return False
		found = [False]

		def _arg_has_binder(arg: object) -> bool:
			# An HBorrow of an arm-binder place is itself a
			# call-shaped escape — `f(&x)` or `f(&mut x)`.
			if isinstance(arg, H.HBorrow):
				return self._expr_references_any_binder(arg.subject, binder_ids)
			return self._expr_references_any_binder(arg, binder_ids)

		def _walk(node: object) -> None:
			if found[0] or node is None:
				return
			if isinstance(node, (H.HCall, H.HMethodCall, H.HInvoke)) and not self._call_may_keep_reference(node):
				# The call itself keeps nothing; look at the calls in its operands.
				operands = [node.fn if isinstance(node, H.HCall) else node.receiver if isinstance(node, H.HMethodCall) else node.callee]
				for operand in [*operands, *node.args, *(kw.value for kw in node.kwargs)]:
					_walk(operand)
				return
			if isinstance(node, H.HCall):
				for a in node.args:
					if _arg_has_binder(a):
						found[0] = True
						return
				for kw in node.kwargs:
					if _arg_has_binder(kw.value):
						found[0] = True
						return
				_walk(node.fn)
				for a in node.args:
					_walk(a)
				for kw in node.kwargs:
					_walk(kw.value)
				return
			if isinstance(node, H.HMethodCall):
				if _arg_has_binder(node.receiver):
					found[0] = True
					return
				for a in node.args:
					if _arg_has_binder(a):
						found[0] = True
						return
				for kw in node.kwargs:
					if _arg_has_binder(kw.value):
						found[0] = True
						return
				_walk(node.receiver)
				for a in node.args:
					_walk(a)
				for kw in node.kwargs:
					_walk(kw.value)
				return
			if isinstance(node, H.HInvoke):
				for a in node.args:
					if _arg_has_binder(a):
						found[0] = True
						return
				for kw in node.kwargs:
					if _arg_has_binder(kw.value):
						found[0] = True
						return
				_walk(node.callee)
				for a in node.args:
					_walk(a)
				for kw in node.kwargs:
					_walk(kw.value)
				return
			# Recurse through other expression shapes.
			if hasattr(H, "HPlaceExpr") and isinstance(node, getattr(H, "HPlaceExpr")):
				_walk(node.base)
				for proj in node.projections:
					if isinstance(proj, H.HPlaceIndex):
						_walk(proj.index)
				return
			if isinstance(node, H.HField):
				_walk(node.subject); return
			if isinstance(node, H.HIndex):
				_walk(node.subject); _walk(node.index); return
			if isinstance(node, H.HBorrow):
				_walk(node.subject); return
			if isinstance(node, H.HBinary):
				_walk(node.left); _walk(node.right); return
			if isinstance(node, H.HUnary):
				_walk(node.expr); return
			if isinstance(node, H.HTernary):
				_walk(node.cond); _walk(node.then_expr); _walk(node.else_expr); return
			if isinstance(node, H.HArrayLiteral):
				for el in node.elements:
					_walk(el)
				return

		_walk(expr)
		return found[0]

	def _arm_binder_escapes(self, arm_block: object, arm_result: Optional[object], arm_binder_ids: Set[int]) -> tuple[bool, bool]:
		"""Detect arm-binder escape.  Returns
		`(any_escape, store_to_outer)`:

		- `any_escape`: True if ANY escape shape was detected —
		  store-to-outer OR pass-to-call.  When True, the caller
		  must keep the scrutinee loan live so the standard
		  loan-conflict check rejects subsequent owner mutation /
		  move / reassign.

		- `store_to_outer`: True only for direct
		  HAssign / HLet whose target binding is outside the arm
		  scope and whose RHS references an arm binder.  This is
		  the shape the `&mut` rejection diagnostic targets — a
		  user explicitly stashing the binder past the arm.

		Indirect escape via intermediate locals (`val temp =
		arm_binder; outer = temp`) is a known v1 false-negative
		— the existing non-Copy borrow rules already reject the
		`val temp = arm_binder` step for `&mut` binders, but a
		future shape that slips through that check is not caught
		here.  Adding general taint propagation is future work.
		"""
		if not arm_binder_ids:
			return (False, False)
		any_escape = False
		store_to_outer = False
		statements = list(getattr(arm_block, "statements", []) or [])
		for stmt in statements:
			if isinstance(stmt, H.HLet):
				tgt_bid = getattr(stmt, "binding_id", None)
				outside = tgt_bid is None or int(tgt_bid) not in arm_binder_ids
				if outside and self._expr_references_any_binder(stmt.value, arm_binder_ids):
					any_escape = True
					store_to_outer = True
				if self._expr_passes_binder_to_call(stmt.value, arm_binder_ids):
					any_escape = True
			elif isinstance(stmt, H.HAssign):
				tgt_bid = self._arm_binder_target_bid(stmt.target)
				outside = tgt_bid is None or int(tgt_bid) not in arm_binder_ids
				if outside and self._expr_references_any_binder(stmt.value, arm_binder_ids):
					any_escape = True
					store_to_outer = True
				# An assignment whose value is itself a call passing
				# the binder is call-escape regardless of LHS.  Note
				# we do NOT flag `arm_binder.field = ...` here — that
				# is a legitimate write *through* the binder, not an
				# escape; the binder is used as a place root, not
				# stored elsewhere.  The target's root binding is
				# the arm binder itself in that case, which the
				# `outside` check above correctly skips.
				if self._expr_passes_binder_to_call(stmt.value, arm_binder_ids):
					any_escape = True
			elif hasattr(H, "HExprStmt") and isinstance(stmt, getattr(H, "HExprStmt")):
				# A bare expression-statement that calls a function
				# passing the binder (e.g. `store(&mut leaked, x);`).
				if self._expr_passes_binder_to_call(stmt.expr, arm_binder_ids):
					any_escape = True
			elif hasattr(H, "HReturn") and isinstance(stmt, getattr(H, "HReturn")):
				val = getattr(stmt, "value", None)
				if val is not None and self._expr_passes_binder_to_call(val, arm_binder_ids):
					any_escape = True
		# Arm result expression: detect call-shape only.  A bare
		# arm-result HVar of an arm binder isn't an escape — its
		# lifetime is bounded by the match expression — but a call
		# in the arm result that passes the binder counts.
		if arm_result is not None and self._expr_passes_binder_to_call(arm_result, arm_binder_ids):
			any_escape = True
		return (any_escape, store_to_outer)

	def _collect_binding_ids_for_name_in_expr(self, expr: H.HExpr, name: str, out: Set[int]) -> None:
		if isinstance(expr, H.HVar):
			if expr.name == name and getattr(expr, "binding_id", None) is not None:
				out.add(int(expr.binding_id))
			return
		if hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
			self._collect_binding_ids_for_name_in_expr(expr.base, name, out)
			for proj in expr.projections:
				if isinstance(proj, H.HPlaceIndex):
					self._collect_binding_ids_for_name_in_expr(proj.index, name, out)
			return
		if isinstance(expr, H.HField):
			self._collect_binding_ids_for_name_in_expr(expr.subject, name, out)
			return
		if isinstance(expr, H.HIndex):
			self._collect_binding_ids_for_name_in_expr(expr.subject, name, out)
			self._collect_binding_ids_for_name_in_expr(expr.index, name, out)
			return
		if isinstance(expr, H.HBorrow):
			self._collect_binding_ids_for_name_in_expr(expr.subject, name, out)
			return
		if hasattr(H, "HCopy") and isinstance(expr, getattr(H, "HCopy")):
			self._collect_binding_ids_for_name_in_expr(expr.subject, name, out)
			return
		if hasattr(H, "HMove") and isinstance(expr, getattr(H, "HMove")):
			self._collect_binding_ids_for_name_in_expr(expr.subject, name, out)
			return
		if isinstance(expr, H.HCall):
			if not (isinstance(expr.fn, H.HVar) and getattr(expr.fn, "binding_id", None) is None):
				self._collect_binding_ids_for_name_in_expr(expr.fn, name, out)
			for a in expr.args:
				self._collect_binding_ids_for_name_in_expr(a, name, out)
			for kw in expr.kwargs:
				self._collect_binding_ids_for_name_in_expr(kw.value, name, out)
			return
		if isinstance(expr, H.HMethodCall):
			self._collect_binding_ids_for_name_in_expr(expr.receiver, name, out)
			for a in expr.args:
				self._collect_binding_ids_for_name_in_expr(a, name, out)
			for kw in expr.kwargs:
				self._collect_binding_ids_for_name_in_expr(kw.value, name, out)
			return
		if isinstance(expr, H.HInvoke):
			self._collect_binding_ids_for_name_in_expr(expr.callee, name, out)
			for a in expr.args:
				self._collect_binding_ids_for_name_in_expr(a, name, out)
			for kw in expr.kwargs:
				self._collect_binding_ids_for_name_in_expr(kw.value, name, out)
			return
		if isinstance(expr, H.HBinary):
			self._collect_binding_ids_for_name_in_expr(expr.left, name, out)
			self._collect_binding_ids_for_name_in_expr(expr.right, name, out)
			return
		if isinstance(expr, H.HUnary):
			self._collect_binding_ids_for_name_in_expr(expr.expr, name, out)
			return
		if isinstance(expr, H.HTernary):
			self._collect_binding_ids_for_name_in_expr(expr.cond, name, out)
			self._collect_binding_ids_for_name_in_expr(expr.then_expr, name, out)
			self._collect_binding_ids_for_name_in_expr(expr.else_expr, name, out)
			return
		if hasattr(H, "HMatchExpr") and isinstance(expr, getattr(H, "HMatchExpr")):
			self._collect_binding_ids_for_name_in_expr(expr.scrutinee, name, out)
			for arm in expr.arms:
				self._collect_binding_ids_for_name_in_block(arm.block, name, out)
				if arm.result is not None:
					self._collect_binding_ids_for_name_in_expr(arm.result, name, out)
			return
		if isinstance(expr, H.HArrayLiteral):
			for el in expr.elements:
				self._collect_binding_ids_for_name_in_expr(el, name, out)
			return

	def _collect_binding_ids_for_name_in_block(self, block: H.HBlock, name: str, out: Set[int]) -> None:
		for stmt in block.statements:
			if isinstance(stmt, H.HLocalConst):
				if stmt.name == name and getattr(stmt, "binding_id", None) is not None:
					out.add(int(stmt.binding_id))
			elif isinstance(stmt, H.HLet):
				if stmt.name == name and getattr(stmt, "binding_id", None) is not None:
					out.add(int(stmt.binding_id))
				self._collect_binding_ids_for_name_in_expr(stmt.value, name, out)
			elif isinstance(stmt, H.HAssign):
				self._collect_binding_ids_for_name_in_expr(stmt.target, name, out)
				self._collect_binding_ids_for_name_in_expr(stmt.value, name, out)
			elif hasattr(H, "HAugAssign") and isinstance(stmt, getattr(H, "HAugAssign")):
				self._collect_binding_ids_for_name_in_expr(stmt.target, name, out)
				self._collect_binding_ids_for_name_in_expr(stmt.value, name, out)
			elif isinstance(stmt, H.HExprStmt):
				self._collect_binding_ids_for_name_in_expr(stmt.expr, name, out)
			elif isinstance(stmt, H.HReturn) and stmt.value is not None:
				self._collect_binding_ids_for_name_in_expr(stmt.value, name, out)
			elif isinstance(stmt, H.HIf):
				self._collect_binding_ids_for_name_in_expr(stmt.cond, name, out)
				self._collect_binding_ids_for_name_in_block(stmt.then_block, name, out)
				if stmt.else_block is not None:
					self._collect_binding_ids_for_name_in_block(stmt.else_block, name, out)
			elif isinstance(stmt, H.HLoop):
				self._collect_binding_ids_for_name_in_block(stmt.body, name, out)
			elif isinstance(stmt, H.HTry):
				self._collect_binding_ids_for_name_in_block(stmt.body, name, out)
				for arm in stmt.catches:
					self._collect_binding_ids_for_name_in_block(arm.block, name, out)
			elif isinstance(stmt, H.HBlock):
				self._collect_binding_ids_for_name_in_block(stmt, name, out)

	def _binding_ids_for_name_in_block(self, block: H.HBlock, name: str) -> Set[int]:
		out: Set[int] = set()
		if name in self._binding_id_by_name:
			out.add(int(self._binding_id_by_name[name]))
		self._collect_binding_ids_for_name_in_block(block, name, out)
		return out

	def _end_loans_of_read_arguments(self, state: _FlowState, call: H.HMethodCall) -> None:
		"""
		End the loans of refs whose last use is in the arguments of `call`, before the call takes its receiver.

		`xs.push(*r)` reads `*r` first and passes a value.  An argument that may hold a reference is in use during the call,
		as in `xs.extend(r)`.
		"""
		info = self._call_info_for_expr(call)
		if info is None or not call.args or call.kwargs or len(info.sig.param_types) < len(call.args):
			return
		if any(self._type_may_hold_ref(ty) for ty in info.sig.param_types[-len(call.args) :]):
			return
		ended = set(self._ref_binding_ids_in_expr(call.args)) - self._live_after_nested(call) - set(self._ref_binding_ids_in_expr(call.receiver))
		state.loans = {ln for ln in state.loans if ln.ref_binding_id not in ended}

	def _call_returns_optional_mut_ref(self, expr: H.HExpr) -> bool:
		info = self._call_info_for_expr(expr)
		return info is not None and self._is_optional_ref_type(info.sig.user_ret_type, is_mut=True)

	def _call_info_is_constructor(self, expr: H.HCall) -> bool:
		info = self._call_info_for_expr(expr)
		return info is not None and info.target.kind is CallTargetKind.CONSTRUCTOR

	def _reachable_forward(self, start: int, succs: Dict[int, List[int]]) -> Set[int]:
		seen: Set[int] = set()
		q: deque[int] = deque([start])
		while q:
			bid = q.popleft()
			if bid in seen:
				continue
			seen.add(bid)
			for s in succs.get(bid, []):
				if s not in seen:
					q.append(s)
		return seen

	def _reachable_backward(self, starts: Set[int], preds: Dict[int, List[int]]) -> Set[int]:
		seen: Set[int] = set()
		q: deque[int] = deque(starts)
		while q:
			bid = q.popleft()
			if bid in seen:
				continue
			seen.add(bid)
			for p in preds.get(bid, []):
				if p not in seen:
					q.append(p)
		return seen

	def _visit_expr(
		self,
		state: _FlowState,
		expr: H.HExpr,
		*,
		consume: bool = False,
		escapes: bool = True,
	) -> None:
		"""
		Traverse expressions and enforce implicit moves in consuming positions.

		This is the single place to extend when new HIR forms appear (e.g.,
		dereference or pattern matching). The walker must visit all
		subexpressions so that moves through calls, arithmetic, literals, etc.
		are properly tracked.
		"""
		self._visit_operands(state, expr, consume=consume, escapes=escapes)
		# The callee throws after its operands were evaluated and moved into it, and before the caller uses the result.
		if isinstance(expr, (H.HCall, H.HMethodCall, H.HInvoke)) and self._call_may_throw(expr):
			self._add_throw_point(state)

	def _call_may_throw(self, call: H.HExpr) -> bool:
		"""True if the call itself (not an operand) can throw; a call without call info is assumed to."""
		info = self._call_info_for_expr(call)
		if info is not None:
			return bool(info.sig.can_throw)
		callee = getattr(call, "fn", None)
		return not (isinstance(callee, H.HLambda) and getattr(callee, "can_throw_effective", None) is False)

	def _visit_operands(self, state: _FlowState, expr: H.HExpr, *, consume: bool, escapes: bool) -> None:
		"""The part of `_visit_expr` that depends on the kind of the expression."""
		if isinstance(expr, (H.HVar, H.HField, H.HIndex, H.HPlaceExpr)):
			self._visit_place_operands(state, expr)
			place = place_from_expr(expr, base_lookup=self.base_lookup)
			if place is not None:
				self._consume_place_value(state, place, consuming=consume, span=getattr(expr, "loc", Span()))
			return
		if isinstance(expr, H.HLambda):
			# Only creation affects this flow. The definition and the specialized body each get a separate check.
			self._apply_lambda_capture_moves(state, expr)
			return
		if isinstance(expr, H.HBorrow):
			place = place_from_expr(expr.subject, base_lookup=self.base_lookup)
			if place is None:
				if expr.is_mut:
					self._diagnostic("cannot borrow from a non-lvalue expression", getattr(expr, "loc", Span()))
					return
				if not bool(getattr(expr, "allow_rvalue", False)):
					self._diagnostic("cannot borrow from a non-lvalue expression", getattr(expr, "loc", Span()))
					return
				# Phase 1: compiler-synthesized shared borrow of rvalue receivers is
				# lowered via temporary materialization in MIR; no place-loan to track.
				self._visit_expr(state, expr.subject, consume=False, escapes=False)
				return
			self._visit_place_operands(state, expr.subject)
			self._borrow_place(
				state,
				place,
				LoanKind.MUT if expr.is_mut else LoanKind.SHARED,
				temporary=not escapes,
				span=getattr(expr, "loc", Span()),
			)
			return
		if hasattr(H, "HCopy") and isinstance(expr, getattr(H, "HCopy")):
			place = place_from_expr(expr.subject, base_lookup=self.base_lookup)
			if place is None:
				self._diagnostic("copy operand must be an addressable place in v1 (local/param/field/index)", getattr(expr, "loc", Span()))
				return
			ty = self._type_of_place(place)
			if not self._is_copy(ty):
				self._diagnostic(f"cannot copy '{user_facing_binding_name(place.base.name)}': type is not Copy", getattr(expr, "loc", Span()))
				return
			self._visit_place_operands(state, expr.subject)
			self._consume_place_use(state, place, getattr(expr, "loc", Span()))
			return
		if hasattr(H, "HMove") and isinstance(expr, getattr(H, "HMove")):
			place = place_from_expr(expr.subject, base_lookup=self.base_lookup)
			if place is None:
				self._diagnostic("move operand must be an addressable place", getattr(expr, "loc", Span()))
				return
			self._visit_place_operands(state, expr.subject)
			self._force_move_place_use(state, place, getattr(expr, "loc", Span()))
			return
		if isinstance(expr, H.HCall):
			if isinstance(expr.fn, H.HLambda):
				self._apply_lambda_capture_moves(state, expr.fn)
				pre_loans = set(state.loans)
				self._add_lambda_capture_loans(state, expr.fn)
				for arg in [*expr.args, *(kw.value for kw in expr.kwargs)]:
					self._visit_expr(state, arg, consume=False, escapes=False)
					self._hold_operand(state, arg)
				# Call executes here; keep capture loans live for the duration of the call.
				new_loans = state.loans - pre_loans
				state.loans -= {ln for ln in new_loans if ln.temporary}
				return
			# swap/replace are builtin place-manipulation operations.
			#
			# They mutate their first argument (and `swap` mutates both). For borrow
			# checking we must treat them as writes to their place operands, not as a
			# regular call that only evaluates values.
			intrinsic_kind = self._intrinsic_name_for_call(expr)
			if intrinsic_kind is IntrinsicKind.SWAP:
				if len(expr.args) != 2:
					raise AssertionError("swap expects exactly 2 arguments (checker bug)")
				a_expr, b_expr = expr.args
				a_place_expr = a_expr.subject if isinstance(a_expr, H.HBorrow) and a_expr.is_mut else a_expr
				b_place_expr = b_expr.subject if isinstance(b_expr, H.HBorrow) and b_expr.is_mut else b_expr
				a_place = place_from_expr(a_place_expr, base_lookup=self.base_lookup)
				b_place = place_from_expr(b_place_expr, base_lookup=self.base_lookup)
				if a_place is None:
					raise AssertionError("swap argument 0 must be an addressable place (checker bug)")
				if b_place is None:
					raise AssertionError("swap argument 1 must be an addressable place (checker bug)")
				self._visit_place_operands(state, a_place_expr)
				held = self._hold_place(state, a_place)
				self._visit_place_operands(state, b_place_expr)
				state.loans = state.loans - held
				# swap reads both places (use-after-move checks) and then writes both.
				self._consume_place_use(state, a_place, getattr(a_place_expr, "loc", Span()))
				self._consume_place_use(state, b_place, getattr(b_place_expr, "loc", Span()))
				if not self._reject_write_while_borrowed(state, a_place, getattr(a_place_expr, "loc", Span())):
					return
				if not self._reject_write_while_borrowed(state, b_place, getattr(b_place_expr, "loc", Span())):
					return
				# swap preserves initialized state when it succeeds.
				self._set_written(state, a_place)
				self._set_written(state, b_place)
				a_loans, b_loans = self._carried_loans(state, a_place_expr), self._carried_loans(state, b_place_expr)
				self._rebind_place_loans(state, a_place, b_loans)
				self._rebind_place_loans(state, b_place, a_loans)
				return
			if intrinsic_kind is IntrinsicKind.REPLACE:
				if len(expr.args) != 2:
					raise AssertionError("replace expects exactly 2 arguments (checker bug)")
				place_expr, new_expr = expr.args
				place_base = place_expr.subject if isinstance(place_expr, H.HBorrow) and place_expr.is_mut else place_expr
				place = place_from_expr(place_base, base_lookup=self.base_lookup)
				if place is not None:
					# Inline-borrow / direct place form — we can track
					# state of the underlying place precisely.  Read the
					# old value (use-after-move), lower the replacement,
					# reject write-while-borrowed conflicts, and mark
					# the place VALID after the swap.
					self._visit_place_operands(state, place_base)
					self._consume_place_use(state, place, getattr(place_base, "loc", Span()))
					held = self._hold_place(state, place)
					self._visit_expr(state, new_expr, consume=True, escapes=False)
					state.loans = state.loans - held
					if not self._reject_write_while_borrowed(state, place, getattr(place_base, "loc", Span())):
						return
					self._set_written(state, place)
					self._result_loans[id(expr)] = self._carried_loans(state, place_base)
					self._rebind_place_loans(state, place, self._carried_loans(state, new_expr))
					return
				# Named &mut T value (HVar binding, parameter, method-call
				# return, etc.).  The underlying place's borrow rights were
				# already validated when the &mut T was formed at its
				# binding site; the borrow's liveness covers this write.
				# We just need to visit the ref-valued arg expression as a
				# read (use-after-move / move-checks on the local holding
				# the ref) and consume the replacement.  Place-level state
				# tracking is skipped — we don't have direct access to the
				# underlying place from a ref-valued expression.
				self._visit_expr(state, place_expr, consume=False, escapes=False)
				held = self._hold_operand(state, place_expr)
				self._visit_expr(state, new_expr, consume=True, escapes=False)
				state.loans = state.loans - held
				return

			pre_loans = set(state.loans)
			if self._boxed_borrows(expr):
				# The loans of the call end with it; the value of the call carries its own (`_boxed_loans`).
				for lam in [*expr.args, *(kw.value for kw in expr.kwargs)]:
					if isinstance(lam, H.HLambda):
						self._add_lambda_capture_loans(state, lam)
			resolution = self.call_resolutions.get(expr.node_id) if self.call_resolutions is not None else None
			call_info = self._call_info_for_expr(expr)
			callee_is_value = True
			if isinstance(expr.fn, H.HVar) and getattr(expr.fn, "binding_id", None) is None:
				callee_is_value = False
			if hasattr(H, "HQualifiedMember") and isinstance(expr.fn, getattr(H, "HQualifiedMember")):
				callee_is_value = False
			if callee_is_value:
				self._visit_expr(state, expr.fn, consume=False, escapes=False)
			sig = self._resolve_sig_for_call(expr)
			_call_fn_id = self._resolve_fn_id_for_call(expr)
			if self._has_escape_annotations(_call_fn_id, sig):
				for idx, arg in enumerate(expr.args):
					param_index = self._param_index_for_call(sig, arg_index=idx)
					if param_index is None:
						continue
					if self._effective_escape_level(_call_fn_id, sig, param_index) not in (EscapeLevel.LOCAL, EscapeLevel.SCOPED):
						continue
					if isinstance(arg, H.HLambda):
						self._add_lambda_capture_loans(state, arg)
				for kw in expr.kwargs:
					param_index = self._param_index_for_call(sig, kw_name=kw.name)
					if param_index is None:
						continue
					if self._effective_escape_level(_call_fn_id, sig, param_index) not in (EscapeLevel.LOCAL, EscapeLevel.SCOPED):
						continue
					if isinstance(kw.value, H.HLambda):
						self._add_lambda_capture_loans(state, kw.value)
			param_types = None
			if call_info is not None:
				param_types = list(call_info.sig.param_types)
			elif isinstance(resolution, CallableDecl):
				param_types = list(resolution.signature.param_types)
			elif self.enable_auto_borrow:
				param_types = self._param_types_for_call(expr)
			for idx, arg in enumerate(expr.args):
				pty = param_types[idx] if param_types and idx < len(param_types) else None
				if isinstance(arg, H.HLambda) and not _is_callback_wrapper_call(expr) and not self._boxes_only_error_borrows(expr, arg):
					# Skip all escape checks when the current call is a callback
					# wrapper (callback0/1/2 etc.).  Escape is enforced at the
					# outer THREAD/STATIC-annotated call site via the transparent-
					# wrapper propagation branch below.  The type checker owns the
					# coercion-check path for direct wrapper calls.
					if sig is not None:
						pi = self._param_index_for_call(sig, arg_index=idx)
						required = self._effective_escape_level(_call_fn_id, sig, pi) if pi is not None else EscapeLevel.THREAD
						from_unannotated = self._is_unannotated_param(_call_fn_id, sig, pi) if pi is not None else True
						self._check_lambda_escape_level(arg, state, required, getattr(arg, "loc", getattr(expr, "loc", Span())), from_unannotated=from_unannotated)
					else:
						self._report_lambda_escape_if_borrowed(arg, span=getattr(arg, "loc", getattr(expr, "loc", Span())))
				elif sig is not None and _is_callback_wrapper_call(arg):
					# Transparent-wrapper propagation: a THREAD/STATIC/SCOPED-
					# annotated outer call receives callback0/1/2(lambda).
					# Propagate the outer escape level to the inner lambda.
					inner_lam = _unwrap_callback_lambda(arg)
					if inner_lam is not None:
						pi = self._param_index_for_call(sig, arg_index=idx)
						required = self._effective_escape_level(_call_fn_id, sig, pi) if pi is not None else EscapeLevel.THREAD
						from_unannotated = self._is_unannotated_param(_call_fn_id, sig, pi) if pi is not None else True
						self._check_lambda_escape_level(inner_lam, state, required, getattr(inner_lam, "loc", getattr(expr, "loc", Span())), from_unannotated=from_unannotated, boxed=True)
				else:
					self._check_boxed_error_escape(state, arg, sig, _call_fn_id, self._param_index_for_call(sig, arg_index=idx) if sig is not None else None, getattr(expr, "loc", Span()))
				self._visit_call_arg_with_param(
					state,
					arg_expr=arg,
					param_ty=pty,
					call_span=getattr(expr, "loc", Span()),
				)
			for kw in expr.kwargs:
				kw_index = self._param_index_for_call(sig, kw_name=kw.name) if sig is not None else None
				pty = param_types[kw_index] if (param_types and kw_index is not None and kw_index < len(param_types)) else None
				if isinstance(kw.value, H.HLambda) and not _is_callback_wrapper_call(expr):
					if sig is not None:
						pi = kw_index
						required = self._effective_escape_level(_call_fn_id, sig, pi) if pi is not None else EscapeLevel.THREAD
						from_unannotated = self._is_unannotated_param(_call_fn_id, sig, pi) if pi is not None else True
						self._check_lambda_escape_level(kw.value, state, required, getattr(kw.value, "loc", getattr(expr, "loc", Span())), from_unannotated=from_unannotated)
					else:
						self._report_lambda_escape_if_borrowed(kw.value, span=getattr(kw.value, "loc", getattr(expr, "loc", Span())))
				elif sig is not None and _is_callback_wrapper_call(kw.value):
					inner_lam = _unwrap_callback_lambda(kw.value)
					if inner_lam is not None:
						pi = kw_index
						required = self._effective_escape_level(_call_fn_id, sig, pi) if pi is not None else EscapeLevel.THREAD
						from_unannotated = self._is_unannotated_param(_call_fn_id, sig, pi) if pi is not None else True
						self._check_lambda_escape_level(inner_lam, state, required, getattr(inner_lam, "loc", getattr(expr, "loc", Span())), from_unannotated=from_unannotated, boxed=True)
				self._visit_call_arg_with_param(
					state,
					arg_expr=kw.value,
					param_ty=pty,
					call_span=getattr(expr, "loc", Span()),
				)
			new_loans = state.loans - pre_loans
			state.loans -= {ln for ln in new_loans if ln.temporary}
			return
		if isinstance(expr, H.HMethodCall):
			pre_loans = set(state.loans)
			sig = self._resolve_sig_for_call(expr)
			_call_fn_id = self._resolve_fn_id_for_call(expr)
			if self._has_escape_annotations(_call_fn_id, sig):
				for idx, arg in enumerate(expr.args):
					param_index = self._param_index_for_call(sig, arg_index=idx)
					if param_index is None:
						continue
					if self._effective_escape_level(_call_fn_id, sig, param_index) not in (EscapeLevel.LOCAL, EscapeLevel.SCOPED):
						continue
					if isinstance(arg, H.HLambda):
						self._add_lambda_capture_loans(state, arg)
				for kw in expr.kwargs:
					param_index = self._param_index_for_call(sig, kw_name=kw.name)
					if param_index is None:
						continue
					if self._effective_escape_level(_call_fn_id, sig, param_index) not in (EscapeLevel.LOCAL, EscapeLevel.SCOPED):
						continue
					if isinstance(kw.value, H.HLambda):
						self._add_lambda_capture_loans(state, kw.value)
			resolution = self.call_resolutions.get(expr.node_id) if self.call_resolutions is not None else None
			call_info = self._call_info_for_expr(expr)
			param_types, param_offset, params_include_receiver, receiver_autoborrow = self._method_call_param_layout(
				expr,
				resolution=resolution,
				call_info=call_info,
			)
			# No legacy fallback; method resolution metadata is expected when auto-borrowing.
			recv_kind: Optional[LoanKind] = None
			if param_types and params_include_receiver:
				pty = param_types[0]
				if pty is not None:
					td = self.type_table.get(pty)
					if td.kind is TypeKind.REF:
						if td.ref_mut is True:
							recv_kind = LoanKind.MUT
						elif td.ref_mut is False:
							recv_kind = LoanKind.SHARED
			deferred_recv: Optional[tuple[Place, LoanKind, Span]] = None
			if recv_kind is not None or receiver_autoborrow is not None:
				recv_expr = expr.receiver.subject if isinstance(expr.receiver, H.HBorrow) else expr.receiver
				recv_place = place_from_expr(recv_expr, base_lookup=self.base_lookup)
				if recv_place is not None and (recv_kind is not None or receiver_autoborrow is not None):
					self._visit_place_operands(state, recv_expr)
					kind_to_use = recv_kind
					if kind_to_use is None and receiver_autoborrow is not None:
						kind_to_use = LoanKind.MUT if receiver_autoborrow is SelfMode.SELF_BY_REF_MUT else LoanKind.SHARED
					if expr.mutates_receiver and self._state_for(state, recv_place) is not PlaceState.VALID:
						# A moved receiver is reported as a use after move, like any other use of it.
						self._visit_expr(state, expr.receiver, consume=False, escapes=False)
						if self._state_for(state, recv_place) is not PlaceState.VALID:
							kind_to_use = None
					if kind_to_use is not None:
						recv_span = self._best_effort_expr_span(expr.receiver)
						if recv_span.line is None:
							# An auto-borrowed receiver has no location of its own; the call does.
							recv_span = self._best_effort_expr_span(expr)
						deferred_recv = (recv_place, kind_to_use, recv_span)
				else:
					self._visit_expr(state, expr.receiver, consume=False, escapes=False)
					self._hold_operand(state, expr.receiver)
			elif param_types and params_include_receiver:
				pty = param_types[0]
				if pty is not None and self.type_table.get(pty).kind is not TypeKind.REF:
					if self._reject_noncopy_projected_byvalue_arg(expr.receiver, fallback_span=getattr(expr, "loc", Span())):
						return
					self._consume_expr(state, expr.receiver, escapes=False)
				else:
					self._visit_expr(state, expr.receiver, consume=False, escapes=False)
				self._hold_operand(state, expr.receiver, pty)
			else:
				self._visit_expr(state, expr.receiver, consume=False, escapes=False)
				self._hold_operand(state, expr.receiver)

			# The address of a receiver inside an array is taken before the arguments are evaluated: `xs[0].add(xs.remove(1).n)`.
			# The built-in `get` (`borrows_receiver`) also reads its array through that address, after the arguments.
			by_address = deferred_recv is not None or not params_include_receiver or expr.borrows_receiver
			element = place_from_expr(expr.receiver.subject if isinstance(expr.receiver, H.HBorrow) else expr.receiver, base_lookup=self.base_lookup) if by_address else None
			held_element = self._hold_place(state, element) if element is not None and any(isinstance(p, IndexProj) for p in element.projections) else set()
			for idx, arg in enumerate(expr.args):
				if isinstance(arg, H.HBorrow):
					self._visit_expr(state, arg, consume=False, escapes=False)
					self._hold_operand(state, arg)
					continue
				param_idx = idx + param_offset
				pty = param_types[param_idx] if (param_types and param_idx < len(param_types)) else None
				if isinstance(arg, H.HLambda):
					if sig is not None:
						pi = self._param_index_for_call(sig, arg_index=idx)
						required = self._effective_escape_level(_call_fn_id, sig, pi) if pi is not None else EscapeLevel.THREAD
						from_unannotated = self._is_unannotated_param(_call_fn_id, sig, pi) if pi is not None else True
						self._check_lambda_escape_level(arg, state, required, getattr(arg, "loc", getattr(expr, "loc", Span())), from_unannotated=from_unannotated)
					else:
						self._report_lambda_escape_if_borrowed(arg, span=getattr(arg, "loc", getattr(expr, "loc", Span())))
				else:
					# The method that was resolved, whose parameters `validate_lambdas_non_retaining` judges too.
					method_id = resolution.decl.fn_id if isinstance(resolution, MethodResolution) else None
					method_sig = self.signatures_by_id.get(method_id) if self.signatures_by_id and method_id is not None else None
					self._check_boxed_error_escape(state, arg, method_sig, method_id, self._param_index_for_call(method_sig, arg_index=idx) if method_sig is not None else None, getattr(expr, "loc", Span()))
				self._visit_call_arg_with_param(
					state,
					arg_expr=arg,
					param_ty=pty,
					call_span=getattr(expr, "loc", Span()),
				)
			for kw in expr.kwargs:
				kw_index = self._param_index_for_call(sig, kw_name=kw.name) if sig is not None else None
				if param_types and kw_index is not None and kw_index < len(param_types):
					pty = param_types[kw_index]
				else:
					pty = None
				if isinstance(kw.value, H.HLambda):
					if sig is not None:
						pi = kw_index
						required = self._effective_escape_level(_call_fn_id, sig, pi) if pi is not None else EscapeLevel.THREAD
						from_unannotated = self._is_unannotated_param(_call_fn_id, sig, pi) if pi is not None else True
						self._check_lambda_escape_level(kw.value, state, required, getattr(kw.value, "loc", getattr(expr, "loc", Span())), from_unannotated=from_unannotated)
					else:
						self._report_lambda_escape_if_borrowed(kw.value, span=getattr(kw.value, "loc", getattr(expr, "loc", Span())))
				self._visit_call_arg_with_param(
					state,
					arg_expr=kw.value,
					param_ty=pty,
					call_span=getattr(expr, "loc", Span()),
				)
			state.loans = state.loans - held_element
			if deferred_recv is not None:
				recv_place, kind_to_use, span = deferred_recv
				self._end_loans_of_read_arguments(state, expr)
				self._borrow_place(state, recv_place, kind_to_use, temporary=True, span=span)
			new_loans = state.loans - pre_loans
			state.loans -= {ln for ln in new_loans if ln.temporary}
			return
		if isinstance(expr, H.HInvoke):
			pre_loans = set(state.loans)
			sig = self._resolve_sig_for_call(expr)
			_call_fn_id = None  # the callee is a function value
			self._visit_expr(state, expr.callee, consume=False, escapes=False)
			call_info = self._call_info_for_expr(expr)
			param_types = list(call_info.sig.param_types) if call_info is not None else None
			for idx, arg in enumerate(expr.args):
				pty = param_types[idx] if (param_types and idx < len(param_types)) else None
				if isinstance(arg, H.HLambda):
					if sig is not None:
						pi = self._param_index_for_call(sig, arg_index=idx)
						required = self._effective_escape_level(_call_fn_id, sig, pi) if pi is not None else EscapeLevel.THREAD
						from_unannotated = self._is_unannotated_param(_call_fn_id, sig, pi) if pi is not None else True
						self._check_lambda_escape_level(arg, state, required, getattr(arg, "loc", getattr(expr, "loc", Span())), from_unannotated=from_unannotated)
					else:
						self._report_lambda_escape_if_borrowed(arg, span=getattr(arg, "loc", getattr(expr, "loc", Span())))
				else:
					self._check_boxed_error_escape(state, arg, sig, _call_fn_id, self._param_index_for_call(sig, arg_index=idx) if sig is not None else None, getattr(expr, "loc", Span()))
				self._visit_call_arg_with_param(
					state,
					arg_expr=arg,
					param_ty=pty,
					call_span=getattr(expr, "loc", Span()),
				)
			for kw in expr.kwargs:
				kw_index = self._param_index_for_call(sig, kw_name=kw.name) if sig is not None else None
				pty = param_types[kw_index] if (param_types and kw_index is not None and kw_index < len(param_types)) else None
				if isinstance(kw.value, H.HLambda):
					if sig is not None:
						pi = kw_index
						required = self._effective_escape_level(_call_fn_id, sig, pi) if pi is not None else EscapeLevel.THREAD
						from_unannotated = self._is_unannotated_param(_call_fn_id, sig, pi) if pi is not None else True
						self._check_lambda_escape_level(kw.value, state, required, getattr(kw.value, "loc", getattr(expr, "loc", Span())), from_unannotated=from_unannotated)
					else:
						self._report_lambda_escape_if_borrowed(kw.value, span=getattr(kw.value, "loc", getattr(expr, "loc", Span())))
				self._visit_call_arg_with_param(
					state,
					arg_expr=kw.value,
					param_ty=pty,
					call_span=getattr(expr, "loc", Span()),
				)
			new_loans = state.loans - pre_loans
			state.loans -= {ln for ln in new_loans if ln.temporary}
			return
		if isinstance(expr, H.HBinary):
			self._visit_expr(state, expr.left, consume=False, escapes=False)
			if expr.op in (H.BinaryOp.AND, H.BinaryOp.OR):
				# The right operand may not be evaluated.
				self._visit_alternatives(state, [expr.right], may_skip=True)
			else:
				self._visit_expr(state, expr.right, consume=False, escapes=False)
			return
		if isinstance(expr, H.HUnary):
			self._visit_expr(state, expr.expr, consume=False, escapes=False)
			return
		if isinstance(expr, H.HTernary):
			self._visit_expr(state, expr.cond, consume=False, escapes=False)
			self._visit_alternatives(state, [expr.then_expr, expr.else_expr])
			return
		if hasattr(H, "HMatchExpr") and isinstance(expr, getattr(H, "HMatchExpr")):
			# G1+G2 (narrower-C model with conservative call-escape
			# detection, 2026-04-29):
			#
			# Snapshot loans before visiting the scrutinee.  After
			# all arms are processed, decide what to do with the
			# loans the scrutinee introduced:
			#
			#   - No escape detected (no store-to-outer AND no call
			#     passes the binder): drop new scrutinee loans.
			#     The scrutinee borrow's lifetime ends at the match
			#     expression for both `&` and `&mut` forms.
			#   - Any escape detected (store-to-outer OR call
			#     passing binder): KEEP the new loans live.  This
			#     extends the F2 owner-extends-lifetime contract
			#     conservatively to all escape shapes — subsequent
			#     owner mutation / move / reassign is rejected by
			#     the standard loan-conflict check, closing the UAF
			#     a call-stashed binder would otherwise enable.
			#   - Direct store-to-outer escape on `&mut` ALSO emits
			#     a clear diagnostic so the user sees the issue
			#     pointed at the escape site, not just at the
			#     downstream owner-mutation rejection.
			#
			# Calls passing arm binders (e.g. stdlib `it.next()` in
			# `match self { Ctor(it) => it.next() }`) are NOT
			# rejected — they keep the loan live but the function
			# body usually has no further operation on the scrutinee
			# after the match, so the conservative loan-keeping is
			# invisible to those patterns.  When a user does follow
			# up with a scrutinee borrow / move, they get a clear
			# loan-conflict diagnostic that points back to the
			# match's escape.
			pre_scrut_loans = set(state.loans)
			self._visit_expr(state, expr.scrutinee, consume=False, escapes=False)
			# E-population shape-1 fix (2026-07-13, DECIDED SEMANTICS): a
			# BY-VALUE match of a non-Copy place scrutinee CONSUMES it —
			# the lowering moves the source into the arm scrutinee temp
			# and zero-backs its storage, so any later read (including a
			# re-match) observes ZEROED bytes (probe: Ok(5) re-matched to
			# a binder read 0; a String payload read "").  Track the
			# consumption implicitly here — bare `match r` stays legal,
			# matching ecosystem usage — so every later use fails with
			# the standard E_USE_AFTER_MOVE.  Matching a borrow is the
			# ownership-preserving escape.  Non-consuming by design:
			# ref-typed scrutinees, Copy-classified scrutinees (the
			# lowering's `_should_copy_value` branch keeps the source
			# live), non-place scrutinees (owned temporaries), and
			# PROJECTED places: consuming a projection would be a partial
			# move, so the type checker rejects `match h.field` when the
			# field is not Copy (`E_OWNED_FIELD_COPY`).
			_scrut_place = place_from_expr(expr.scrutinee, base_lookup=self.base_lookup)
			consumed: Optional[int] = None
			if _scrut_place is not None and not _scrut_place.projections:
				_scrut_ty = self._type_of_place(_scrut_place)
				if _scrut_ty is not None:
					_scrut_td = self.type_table.get(_scrut_ty)
					if _scrut_td.kind is not TypeKind.REF and not self._is_copy(_scrut_ty):
						self._force_move_place_use_implicit(
							state, _scrut_place, getattr(expr, "loc", Span())
						)
						consumed = _scrut_place.base.local_id
			live_after_match = self._live_after_nested(expr)
			carried_loans = self._carried_loans(state, expr.scrutinee)
			if consumed is not None and consumed in self._read_when_destroyed:
				# The arms have the value now.
				state.loans = {ln for ln in state.loans if ln.ref_binding_id != consumed}
			new_loans = set(state.loans) - pre_scrut_loans
			any_mut_loan = any(ln.kind is LoanKind.MUT for ln in new_loans)
			any_escape = False
			self._result_loans.pop(id(expr), None)
			arm_ends: List[_FlowState] = []
			for arm in expr.arms:
				arm_state = _FlowState(place_states=dict(state.place_states), loans=set(state.loans))
				arm_binder_ids: Set[int] = set()
				for bname in getattr(arm, "binders", []) or []:
					bids = self._binding_ids_for_name_in_block(arm.block, bname) | {int(bid) for name, bid in zip(arm.binders, arm.binder_ids) if name == bname}
					if arm.result is not None:
						self._collect_binding_ids_for_name_in_expr(arm.result, bname, bids)
					self._mark_binder_valid(arm_state, bname, bids)
					arm_binder_ids |= bids
				# A payload that is a reference (`match xs.get(0) { Some(p) => ..`) keeps what the scrutinee borrows borrowed.
				for bid in arm_binder_ids:
					arm_state.loans = {ln for ln in arm_state.loans if ln.ref_binding_id != bid}
					if self._is_ref_binding_id(bid):
						self._bind_loans(arm_state, bid, {replace(ln, inside=True) for ln in carried_loans})
				arm_end = self._run_arm(expr, arm.block, arm.result, arm_state, live_after_match, consume=consume, escapes=escapes)
				if arm_end is not None:
					arm_ends.append(arm_end)
				# G2: detect any arm-binder escape (store + call shapes).
				escape, store_to_outer = self._arm_binder_escapes(
					arm.block, arm.result, arm_binder_ids,
				)
				if escape:
					any_escape = True
					if store_to_outer and any_mut_loan:
						# Direct &mut store-style escape: emit a
						# clear diagnostic at the escape site.
						# Call-style escape on &mut is left to the
						# loan-conflict check downstream — it's
						# conservative-but-sound, and rejecting at
						# the call would break load-bearing
						# stdlib patterns like `match self {
						# Ctor(it) => it.next() }`.
						self._diagnostic(
							"&mut match arm binder must not escape the match arm; "
							"this would extend exclusive access to the scrutinee",
							getattr(arm, "loc", Span()),
						)
			# Continue with the join of the arms that reach the end of the match.
			self._join_arms(state, arm_ends)
			# G1 / G2: drop loans only when no escape was detected.
			# Otherwise keep them live — F2 owner-extends contract
			# for shared, conservative-but-sound for mut.
			if not any_escape:
				state.loans -= new_loans
			return
		if isinstance(expr, H.HTryExpr):
			live_after_try = self._live_after_nested(expr)
			self._result_loans[id(expr)] = set()
			before = self._visit_attempt(state, expr, live_after_try)
			arm_ends = [_FlowState(place_states=dict(state.place_states), loans=set(state.loans))]
			arm_locals: Set[int] = set()
			for try_arm in expr.arms:
				arm_state = _FlowState(place_states=dict(before.place_states), loans=set(before.loans))
				arm_locals |= self._block_local_ids(try_arm.block)
				if try_arm.binder is not None:
					# THE ARM'S OWN BINDING IDENTITY, EXCLUSIVELY, when present, as
					# for a statement-form arm (see the catch entry in `_transfer_block`).
					# The name-keyed collection finds the EARLIEST binding of the
					# name plus the ids of the reads it happens to walk; it does not
					# walk a `throw`, so a later sibling arm that used its binder
					# only there was reported as uninitialized.  It runs ONLY when
					# no identity was recorded (HIR that the checker has not seen).
					if try_arm.binder_id is not None:
						bids: Set[int] = {int(try_arm.binder_id)}
					else:
						bids = self._binding_ids_for_name_in_block(try_arm.block, try_arm.binder)
						if try_arm.result is not None:
							self._collect_binding_ids_for_name_in_expr(try_arm.result, try_arm.binder, bids)
					self._mark_binder_valid(arm_state, try_arm.binder, bids)
					arm_locals |= bids
				arm_end = self._run_arm(expr, try_arm.block, try_arm.result, arm_state, live_after_try, consume=consume, escapes=escapes)
				if arm_end is not None:
					arm_ends.append(arm_end)
			self._check_value_outlives_locals(expr, arm_locals)
			self._join_arms(state, arm_ends)
			return
		if isinstance(expr, H.HUnsafeExpr):
			self._result_loans.pop(id(expr), None)
			end = self._run_arm(expr, expr.body, expr.result, state, self._live_after_nested(expr), consume=consume, escapes=escapes)
			if expr.is_unsafe:
				self._check_value_outlives_locals(expr, self._block_local_ids(expr.body))
			self._join_arms(state, [end] if end is not None else [])
			return
		operands = self._literal_operands(expr)
		if isinstance(expr, H.HFString):
			operands = [hole.expr for hole in expr.holes]
		elif isinstance(expr, H.HCast):
			operands = [expr.value]
		held: Set[Loan] = set()
		for operand in operands:
			self._visit_expr(state, operand, consume=False, escapes=False)
			held |= self._hold_operand(state, operand)
			operand_ty = self._type_of_expr(operand, None)
			if isinstance(expr, H.HFString) and isinstance(operand, (H.HCall, H.HMethodCall)) and operand_ty is not None and not self._type_may_hold_ref(operand_ty):
				# `f"{bump(r)} {b.n}"`: the last use of `r` is over when the call has returned an owned value.
				ended = set(self._ref_binding_ids_in_expr(operand)) - self._live_after_nested(operand)
				state.loans = {ln for ln in state.loans if ln.ref_binding_id not in ended or ln.ref_binding_id in self._read_when_destroyed}
		state.loans = state.loans - held
		# Literals and names of functions and types need no action.

	def _visit_alternatives(self, state: _FlowState, exprs: List[H.HExpr], *, may_skip: bool = False) -> None:
		"""
		Check expressions of which one is evaluated, or possibly none (`may_skip`).

		Each starts from `state`, so that a throw in one does not carry what another moved or assigned; `state` becomes
		the join of their ends.
		"""
		ends = [_FlowState(place_states=dict(state.place_states), loans=set(state.loans)) for _ in exprs]
		for end, expr in zip(ends, exprs):
			self._visit_expr(end, expr, consume=False, escapes=False)
		self._join_arms(state, [*ends, state] if may_skip else ends)

	def _visit_attempt(self, state: _FlowState, expr: H.HTryExpr, live_after: Set[int]) -> _FlowState:
		"""
		Check the attempt of a `try` expression; `state` becomes its normal end.

		Returns the state in which a catch arm starts: the join of the state before the attempt and of those at the
		points in it that throw.
		"""
		at_catch = _FlowState(place_states=dict(state.place_states), loans=set(state.loans))
		around = self._current_block
		catch_id = self._next_block_id
		self._next_block_id += 1
		self._ref_live_in[catch_id] = live_after.union(*(self._ref_binding_ids_in_expr(part) for arm in expr.arms for part in (arm.block, arm.result)))
		catches_all = any(arm.event_fqn is None for arm in expr.arms)
		self._current_block = replace(around, handlers=(catch_id,) if catches_all else (catch_id, *around.handlers))
		self._visit_expr(state, expr.attempt, consume=False, escapes=False)
		self._current_block = around
		for target, thrown in self._early_exits:
			if target == catch_id:
				loans = {ln for ln in thrown.loans if ln in at_catch.loans or self._loan_live_here(ln, catch_id)}
				at_catch = self._join_states(at_catch, _FlowState(thrown.place_states, loans))
		self._early_exits = [(target, thrown) for target, thrown in self._early_exits if target != catch_id]
		return at_catch

	def _mark_binder_valid(self, state: _FlowState, name: str, binding_ids: Set[int]) -> None:
		"""A binder of an arm holds a value where the arm starts."""
		self._set_state(state, Place(PlaceBase(PlaceKind.LOCAL, -1, name)), PlaceState.VALID)
		for bid in sorted(binding_ids):
			self._set_state(state, Place(self._base_for_binding(bid) or PlaceBase(PlaceKind.LOCAL, bid, name)), PlaceState.VALID)

	@staticmethod
	def _block_local_ids(block: H.HBlock) -> Set[int]:
		"""The bindings that end with `block`: those of its statements, also in nested blocks, but not inside expressions."""
		nodes = iter_hir_walk(block, should_descend=lambda o: not isinstance(o, H.HExpr) and default_should_descend(o))
		return {int(node.binding_id) for node in nodes if isinstance(node, H.HLet) and node.binding_id is not None}

	def _leads_through_ref(self, place: Place, *, shared_only: bool = False) -> bool:
		"""Check each reference crossed to reach the place, including implicit field and index dereferences."""
		if not shared_only and any(isinstance(proj, DerefProj) for proj in place.projections):
			return True
		ty = self.fn_types.get(place.base)
		for proj in place.projections:
			if ty is None:
				return False
			td = self.type_table.get(ty)
			if td.kind is TypeKind.REF:
				if not shared_only or not td.ref_mut:
					return True
				# Follow &mut to check later hops, e.g. v.h.c where v: &mut View and v.h: &H.
				if not isinstance(proj, DerefProj) and td.param_types:
					ty = td.param_types[0]
			ty = self._project_type(ty, proj)
		return False

	def _check_value_outlives_locals(self, owner: H.HExpr, local_ids: Set[int]) -> None:
		"""
		Reject a block value that borrows from the block's own locals, which are dropped when the block ends.

		Judges the loans that are known for the value (`_carried_loans`).  The place must hold the referent itself: not
		reached through a reference, and, for a reference that a call made from the place (`inside`), of a type that cannot
		hold a reference or pointer to something else.  The value of an expression statement is dropped before the locals
		are: `unsafe { val b = make(); b.text() };` (the origin analysis makes the same exception).
		"""
		if id(owner) in self._discarded_values:
			return
		owner_ty = self.expr_types.get(owner.node_id) if self.expr_types else None
		if owner_ty is not None and self.type_table.contains_ref(owner_ty) is ContainsRef.NO:
			# A plain value read through a reference: `{ val a = ...; (match 1 { default => { &a } }).n }`.
			return
		reported: Set[int] = set()
		for loan in sorted(self._result_loans.get(id(owner), set()), key=lambda ln: ln.place.base.local_id):
			base = loan.place.base
			if base.local_id not in local_ids or base.local_id in reported or self._leads_through_ref(loan.place):
				continue
			if loan.inside:
				place_ty = self._type_of_place(loan.place)
				if place_ty is None or self._type_may_hold_ref(place_ty):
					continue
			reported.add(base.local_id)
			what = "a temporary" if base.name.startswith("__") else f"'{user_facing_binding_name(base.name)}'"
			self._diagnostic(f"the value of this block borrows {what}, which is dropped at the end of the block", loan.origin_span, code="E_BORROW_OUTLIVES_BLOCK")

	def _live_after_nested(self, expr: H.HExpr) -> Set[int]:
		"""The refs used after `expr`, by the rest of the current statement or by what follows it."""
		return self._current_live_after | set(self._ref_binding_ids_in_expr(self._current_node, skip=expr))

	def _run_arm(
		self,
		owner: H.HExpr,
		block: H.HBlock,
		result: Optional[H.HExpr],
		in_state: _FlowState,
		live_after: Set[int],
		*,
		consume: bool,
		escapes: bool,
	) -> Optional[_FlowState]:
		"""
		Check a block nested in the expression `owner`, then its result expression.

		Returns the state in which it reaches the end of `owner`, or None if it never does.  A state that leaves it by
		`break`, `continue` or a throw goes on from the statement around `owner`.
		"""
		exits: Dict[str, Set[int]] = {_EXIT_NEXT: live_after | set(self._ref_binding_ids_in_expr(result))}
		targets: Dict[str, Tuple[int, ...]] = {}
		around = self._current_block
		if around is not None:
			targets = {_EXIT_BREAK: (around.break_target,), _EXIT_CONTINUE: (around.continue_target,), _EXIT_CATCH: around.handlers}
			targets = {name: ids for name, ids in targets.items() if ids and ids[0] is not None}
			exits.update({name: set().union(*(self._ref_live_in.get(i, set()) for i in ids)) for name, ids in targets.items()})
		# Where a ref is used after each way out, looked up only for a note.
		flow, node, later_use = self._flow, self._current_node, self._later_use
		use_after = cache(lambda rid: later_use(rid) or self._ref_binding_ids_in_expr(node, skip=owner).get(rid))
		exit_uses: Dict[str, Callable[[int], Optional[Span]]] = {_EXIT_NEXT: lambda rid: self._ref_binding_ids_in_expr(result).get(rid) or use_after(rid)}
		if flow is not None:
			exit_uses.update({name: cache(lambda rid, ids=ids: next(filter(None, (self._find_use(flow, i, None, rid) for i in ids)), None)) for name, ids in targets.items()})
		ends = self._run_flow(block, in_state, exits, exit_uses, nested=True)
		for name, ids in targets.items():
			if name in ends:
				# Leaving the statement ends its temporaries.
				ends[name].loans = {ln for ln in ends[name].loans if ln.ref_binding_id is not None or ln in self._statement_loans}
				self._early_exits.extend((i, ends[name]) for i in ids)
		state = ends.get(_EXIT_NEXT)
		if state is None:
			return None
		if result is not None:
			prev_live_after = self._current_live_after
			self._current_node, self._current_live_after, self._later_use = result, live_after, use_after
			self._visit_expr(state, result, consume=consume, escapes=escapes)
			self._result_loans.setdefault(id(owner), set()).update(self._carried_loans(state, result))
			self._current_node, self._current_live_after, self._later_use = node, prev_live_after, later_use
		# What the block borrowed ends with it, except for the refs that are used later.
		state.loans = {ln for ln in state.loans if (ln in in_state.loans if ln.ref_binding_id is None else ln.ref_binding_id in live_after or ln.ref_binding_id in self._unused_ref_scopes or ln.ref_binding_id in self._outer_unused_refs)}
		return state

	def _join_arms(self, state: _FlowState, ends: List[_FlowState]) -> None:
		"""Set `state` to the join of the arms' end states.  Nothing follows if no arm reaches the end."""
		if not ends:
			return
		joined = ends[0]
		for end in ends[1:]:
			joined = self._join_states(joined, end)
		state.place_states = joined.place_states
		state.loans = joined.loans

	def _transfer_block(self, block: BasicBlock, in_state: _FlowState) -> _FlowState:
		"""
		Transfer function for a single basic block: walk statements and mutate
		state to produce the outgoing place-state map.
		"""
		prev_block = self._current_block_id
		prev_stmt_span = self._current_stmt_span
		prev_stmt_index = self._current_stmt_index
		prev_block_stmts = self._current_block_stmts
		prev_node = self._current_node
		prev_live_after = self._current_live_after
		prev_later_use = self._later_use
		prev_around = self._current_block
		prev_statement_loans = self._statement_loans
		self._current_block = block
		self._current_block_id = block.id
		self._current_block_stmts = [*block.prefix, *block.statements]
		try:
			state = _FlowState(
				place_states=dict(in_state.place_states),
				loans=self._filter_live_loans(in_state.loans, block.id),
			)
			catch_entry = self._catch_binders_by_block.get(block.id)
			if catch_entry is not None:
				catch_binder, catch_binder_id = catch_entry
				# THE ARM'S OWN BINDING IDENTITY, EXCLUSIVELY, when present:
				# sibling catch arms may reuse the same source name, and any
				# name-keyed lookup can resolve to (and spuriously mark) a
				# SIBLING arm's binding.  The name-based collection runs
				# ONLY when no identity was recorded (arms produced before
				# the checker ran, or synthetic HIR in unit harnesses).
				if catch_binder_id is not None:
					bids: Set[int] = {int(catch_binder_id)}
				else:
					shadow_block = H.HBlock(statements=list(block.statements))
					bids = self._binding_ids_for_name_in_block(shadow_block, catch_binder)
				self._mark_binder_valid(state, catch_binder, bids)
			caught = self._caught_errors_by_block.get(block.id)
			if caught is not None:
				self._set_state(state, caught, PlaceState.VALID)
			self._add_throw_exits(block, state)
			for stmt_i, stmt in enumerate(block.statements):
				stmt_loc = getattr(stmt, "loc", None)
				self._current_stmt_span = stmt_loc if isinstance(stmt_loc, Span) else Span.from_loc(stmt_loc)
				self._current_stmt_index = len(block.prefix) + stmt_i
				self._current_node = stmt.value if isinstance(stmt, H.HLet) or (isinstance(stmt, H.HAssign) and _rebound_binding_id(stmt) is not None) else stmt
				self._current_live_after = self._ref_live_after_stmt[block.id][stmt_i]
				self._later_use = partial(self._find_use, self._flow, block.id, stmt_i)
				self._statement_loans = set(state.loans)
				if isinstance(stmt, H.HLet):
					if isinstance(stmt.value, H.HBorrow):
						place = place_from_expr(stmt.value.subject, base_lookup=self.base_lookup)
						if place is None:
							if stmt.value.is_mut:
								self._diagnostic("cannot borrow from a non-lvalue expression", getattr(stmt.value, "loc", Span()))
							elif bool(getattr(stmt.value, "allow_rvalue", False)):
								self._visit_expr(state, stmt.value.subject, consume=False, escapes=False)
							else:
								self._diagnostic("cannot borrow from a non-lvalue expression", getattr(stmt.value, "loc", Span()))
						else:
							self._visit_place_operands(state, stmt.value.subject)
							self._borrow_place(
								state,
								place,
								LoanKind.MUT if stmt.value.is_mut else LoanKind.SHARED,
								span=getattr(stmt.value, "loc", Span()),
								ref_binding_id=getattr(stmt, "binding_id", None),
							)
							if getattr(stmt, "binding_id", None) is not None:
								self._bind_loans(state, int(stmt.binding_id), self._loans_through_ref(state, place, is_mut=stmt.value.is_mut))
					else:
						if isinstance(stmt.value, H.HLambda):
							self._report_lambda_escape_if_borrowed(stmt.value, span=getattr(stmt.value, "loc", Span()))
						self._check_bound_value(state, stmt.value, getattr(stmt, "binding_id", None), rebind=False)
					if getattr(stmt, "binding_id", None) is not None:
						base = PlaceBase(PlaceKind.LOCAL, stmt.binding_id, stmt.name)
					else:
						base = self.base_lookup(H.HVar(stmt.name))
					if base is not None:
						self._set_state(state, Place(base), PlaceState.VALID)
				elif isinstance(stmt, H.HAssign):
					tgt_place = place_from_expr(stmt.target, base_lookup=self.base_lookup)
					# Lambda definitions still have raw HVar targets, standalone bodies have HPlaceExpr.
					if isinstance(stmt.value, H.HBorrow):
						bid = _rebound_binding_id(stmt)
						if bid is not None and self.binding_types is not None:
							ty = self.binding_types.get(bid)
							if ty is not None and self.type_table.get(ty).kind is TypeKind.REF:
								place = place_from_expr(stmt.value.subject, base_lookup=self.base_lookup)
								reborrowed: Set[Loan] = set()
								if place is not None:
									self._visit_place_operands(state, stmt.value.subject)
									reborrowed = self._loans_through_ref(state, place, is_mut=stmt.value.is_mut)
								# Rebind: drop any prior loan tied to this ref binding id.
								state.loans = {ln for ln in state.loans if ln.ref_binding_id != bid}
								if place is None:
									if stmt.value.is_mut:
										self._diagnostic("cannot borrow from a non-lvalue expression", getattr(stmt.value, "loc", Span()))
									elif bool(getattr(stmt.value, "allow_rvalue", False)):
										self._visit_expr(state, stmt.value.subject, consume=False, escapes=False)
									else:
										self._diagnostic("cannot borrow from a non-lvalue expression", getattr(stmt.value, "loc", Span()))
								else:
									self._borrow_place(
										state,
										place,
										LoanKind.MUT if stmt.value.is_mut else LoanKind.SHARED,
										span=getattr(stmt.value, "loc", Span()),
										ref_binding_id=bid,
									)
									self._bind_loans(state, int(bid), reborrowed)
								if tgt_place is not None:
									self._set_state(state, tgt_place, PlaceState.VALID)
								self._end_loans_behind_rebound_ref(state, Place(self._base_for_binding(bid)))
								self._drop_dead_ref_bound_loans(state)
								self._add_throw_exits(block, state)
								continue
					self._check_bound_value(state, stmt.value, _rebound_binding_id(stmt), rebind=True)
					self._visit_place_operands(state, stmt.target)
					if tgt_place is not None:
						# MVP rule: do not silently "drop" active borrows on assignment.
						# Instead, reject the write while any *live* loan overlaps the target.
						tgt_span = getattr(stmt.target, "loc", None)
						if not isinstance(tgt_span, Span):
							tgt_span = Span.from_loc(tgt_span)
						if tgt_span.line is None and self._current_stmt_span is not None and self._current_stmt_span.line is not None:
							tgt_span = self._current_stmt_span
						self._end_loans_behind_rebound_ref(state, tgt_place)
						if not self._reject_write_through_moved_ref(state, tgt_place, tgt_span) and self._reject_write_while_borrowed(state, tgt_place, tgt_span):
							self._set_written(state, tgt_place)
						if tgt_place.projections and self._is_ref_binding_id(tgt_place.base.local_id) and self._reference_to_place(tgt_place) is None:
							# `view.name = b.text();`: `view` borrows `b` as well from here on.
							self._bind_loans(state, tgt_place.base.local_id, self._carried_loans(state, stmt.value))
					else:
						tgt_span = getattr(stmt.target, "loc", None)
						if not isinstance(tgt_span, Span):
							tgt_span = Span.from_loc(tgt_span)
						if tgt_span.line is None and self._current_stmt_span is not None and self._current_stmt_span.line is not None:
							tgt_span = self._current_stmt_span
						self._diagnostic("assignment target is not an lvalue", tgt_span)
				elif hasattr(H, "HAugAssign") and isinstance(stmt, getattr(H, "HAugAssign")):
					# Augmented assignment reads and writes the target place.
					#
					# Read: use-after-move checks apply because `x += y` must read the old `x`.
					# Write: freeze-while-borrowed applies because it mutates the place.
					self._consume_expr(state, stmt.value, escapes=False)
					self._visit_place_operands(state, stmt.target)
					tgt = place_from_expr(stmt.target, base_lookup=self.base_lookup)
					tgt_span = getattr(stmt, "loc", getattr(stmt.target, "loc", Span()))
					if tgt is None:
						self._diagnostic("assignment target is not an lvalue", tgt_span)
						self._drop_dead_ref_bound_loans(state)
						continue
					# Read the old value (may mark moved for move-only types if used as a value).
					self._consume_place_use(state, tgt, tgt_span)
					# Write the new value.
					if self._reject_write_while_borrowed(state, tgt, tgt_span):
						self._set_written(state, tgt)
				elif isinstance(stmt, H.HReturn):
					if stmt.value is not None:
						if isinstance(stmt.value, H.HLambda):
							self._report_lambda_escape_if_borrowed(stmt.value, span=getattr(stmt.value, "loc", Span()))
						self._consume_expr(state, stmt.value, escapes=False)
				elif isinstance(stmt, H.HExprStmt):
					self._discarded_values.add(id(stmt.expr))
					self._eval_temporary(state, stmt.expr)
				elif isinstance(stmt, H.HThrow):
					self._consume_expr(state, stmt.value, escapes=False)
				elif isinstance(stmt, H.HAssert):
					self._eval_temporary(state, stmt.cond)
					if stmt.msg is not None:
						self._eval_temporary(state, stmt.msg)
				elif isinstance(stmt, H.HRethrow):
					# The caught error goes back to the unwinder (spec §14.5.2): a move out of the arm.
					caught = self._rethrown_errors.get(id(stmt))
					if caught is not None:
						self._force_move_place_use(state, caught)
				# The rest evaluates nothing (a local constant) or ends the block (`_build_cfg`).
				self._drop_dead_ref_bound_loans(state)
				self._add_throw_exits(block, state)

			# Terminator expressions
			term = block.terminator
			if term and term.kind == "branch" and term.cond is not None:
				self._current_node = term.cond
				self._current_live_after = self._ref_live_out[block.id]
				self._later_use = partial(self._find_use, self._flow, block.id, len(block.statements))
				self._statement_loans = set(state.loans)
				cond_span = self._best_effort_expr_span(term.cond)
				if cond_span.line is not None:
					self._current_stmt_span = cond_span
				self._eval_temporary(state, term.cond)
			# return/throw values were evaluated (and temp-borrow dropped) in the stmt loop
			if term and term.kind == "throw":
				self._add_throw_point(state)

			return state
		finally:
			self._current_block = prev_around
			self._current_block_id = prev_block
			self._current_stmt_span = prev_stmt_span
			self._current_stmt_index = prev_stmt_index
			self._current_block_stmts = prev_block_stmts
			self._current_node = prev_node
			self._current_live_after = prev_live_after
			self._later_use = prev_later_use
			self._statement_loans = prev_statement_loans

	def _add_throw_exits(self, block: BasicBlock, state: _FlowState) -> None:
		"""The handlers can be entered with the loans held between two statements.  Moves: see `_add_throw_point`."""
		self._early_exits.extend((handler, _FlowState(loans=set(state.loans))) for handler in block.handlers)

	def _add_throw_point(self, state: _FlowState) -> None:
		"""Control can leave the current block here by a throw: the handlers are entered with the current state."""
		# Leaving the statement ends its temporaries.
		loans = {ln for ln in state.loans if ln.ref_binding_id is not None or ln in self._statement_loans}
		self._early_exits.extend((handler, _FlowState(place_states=dict(state.place_states), loans=set(loans))) for handler in self._current_block.handlers)

	def _check_bound_value(self, state: _FlowState, value: H.HExpr, dst_rid: Optional[int], *, rebind: bool) -> None:
		"""Check a value that `dst_rid` receives; a reference takes over the loans that its value carries."""
		before = set(state.loans)
		self._consume_expr(state, value, escapes=False)
		if dst_rid is None or not self._is_ref_binding_id(dst_rid):
			return
		loans = self._carried_loans(state, value)
		if loans:
			# The borrows made by the value belong to the binding now.
			state.loans = {ln for ln in state.loans if ln in before or ln.ref_binding_id is not None}
		if rebind:
			state.loans = {ln for ln in state.loans if ln.ref_binding_id != dst_rid}
		self._bind_loans(state, int(dst_rid), loans)

	def check_block(self, block: H.HBlock) -> List[Diagnostic]:
		"""Run move tracking on a HIR block by building a CFG and flowing states."""
		self.diagnostics.clear()
		self._catch_binders_by_block = {}
		self._caught_errors_by_block = {}
		self._collect_caught_errors(block)
		self._synthetic_ref_binding_ids.clear()
		self._read_when_destroyed.clear()
		# A callback holds what its lambda borrows borrowed as a reference does, up to its last use.
		self._synthetic_ref_binding_ids.update(int(stmt.binding_id) for stmt in iter_hir_walk(block) if isinstance(stmt, H.HLet) and stmt.binding_id is not None and self._boxed_borrows(stmt.value))
		self._result_loans.clear()
		self._discarded_values.clear()
		self._capture_diagnostics.clear()
		self._next_block_id = 0
		# Parameters are initialized at function entry, and so is what a lambda body captured.
		entry_state = _FlowState()
		for base in self.fn_types.keys():
			if base.kind in (PlaceKind.PARAM, PlaceKind.CAPTURE):
				entry_state.place_states[Place(base)] = PlaceState.VALID
		for cap in self.lambda_captures:
			# A place captured `&` stays borrowed by the enclosing function for the whole body: the body may read and
			# borrow it `&`, not write, move or borrow it `&mut`.
			place = self._place_from_capture_key(cap.key) if cap.kind is C.HCaptureKind.REF else None
			if place is not None:
				entry_state.loans.add(Loan(place=place, kind=LoanKind.SHARED, origin_span=cap.span))
		try:
			self._run_flow(block, entry_state, {_EXIT_NEXT: set()}, {}, nested=False)
		except _CheckerDefect as err:
			span = err.span if err.span is not None and err.span.line is not None else next((stmt.loc for stmt in block.statements if getattr(getattr(stmt, "loc", None), "line", None) is not None), Span())
			message = f"internal compiler error: {err.what} in function '{self.fn_name or '<unknown>'}'; this is a defect of the compiler, not of the program: please report it with the source of this function"
			return [Diagnostic(message=message, severity="error", phase="borrowcheck", span=span)]
		return self.diagnostics

	@staticmethod
	def _bounded(analysis: str, limit: int) -> Iterator[None]:
		"""One item per round of a fixed-point loop; asking for more than `limit` (and some slack) raises `_NotConverged`."""
		yield from repeat(None, max(0, limit + _FIXED_POINT_SLACK))
		raise _NotConverged(analysis)

	def _run_flow(self, block: H.HBlock, in_state: _FlowState, live_exits: Dict[str, Set[int]], exit_uses: Dict[str, Callable[[int], Optional[Span]]], *, nested: bool) -> Dict[str, _FlowState]:
		"""
		Flow states through one block until they are stable.

		`live_exits` names the ways out that exist here, with the refs used after each; `exit_uses` finds such a use.
		Returns the states of those that are reached.  A nested flow starts in the middle of the block that contains it and restores that block's context.
		"""
		blocks, entry_id, scopes, exit_ids = self._build_cfg(block, exits=list(live_exits), nested=nested)
		saved = (self._ref_live_in, self._ref_live_out, self._ref_live_after_stmt, self._flow, self._unused_ref_scopes, self._outer_unused_refs, self._block_facts_in, self._early_exits, self.diagnostics)
		outer_block = self._current_block_id
		base_facts = (self._block_facts_in or {}).get(outer_block, set()) if nested else set()
		if nested:
			self._outer_unused_refs = self._outer_unused_refs | set(self._unused_ref_scopes)
		# Borrow bindings live until last use within their lexical scope.  Each nested HIR block corresponds to a set of CFG
		# blocks; `scopes` approximates the lexical scopes by those sets.
		self._build_regions(list(blocks.values()), scopes, {exit_ids[name]: live for name, live in live_exits.items()})
		self._flow = _Flow(blocks, {exit_ids[name]: find for name, find in exit_uses.items()})
		self._block_facts_in = self._build_block_facts(list(blocks.values()), base_facts)
		reached: Dict[int, _FlowState] = {entry_id: in_state}
		found: Dict[int, List[Diagnostic]] = {}
		growths: Dict[int, int] = {}
		worklist = [entry_id]
		while worklist:
			bid = worklist.pop()
			# A block is checked again when more states reach it; its last check reports.
			self.diagnostics = [d for d in found.get(bid, []) if any(d is kept for kept in self._capture_diagnostics)]
			found[bid] = self.diagnostics
			self._early_exits = []
			out_state = self._transfer_block(blocks[bid], reached[bid])
			term = blocks[bid].terminator
			for succ, state in [*((target, out_state) for target in (term.targets if term else [])), *self._early_exits]:
				prev = reached.get(succ)
				merged = self._merge_states(prev if prev is not None else _FlowState(), state, succ)
				if merged != prev:
					# A state only grows: each time by a loan, or by a place that is new or moves up in `merge_place_state`.
					growths[succ] = growths.get(succ, 0) + 1
					if growths[succ] > len(merged.loans) + 3 * len(merged.place_states) + _FIXED_POINT_SLACK:
						raise _NotConverged("move and loan states")
					reached[succ] = merged
					worklist.append(succ)
		self._ref_live_in, self._ref_live_out, self._ref_live_after_stmt, self._flow, self._unused_ref_scopes, self._outer_unused_refs, self._block_facts_in, self._early_exits, self.diagnostics = saved
		self.diagnostics.extend(chain.from_iterable(found.values()))
		return {name: reached[exit_id] for name, exit_id in exit_ids.items() if exit_id in reached}

	def _merge_states(self, a: _FlowState, b: _FlowState, block_id: int) -> _FlowState:
		"""Join two states at the start of a block, with only the loans that are live there."""
		return self._join_states(_FlowState(a.place_states, self._filter_live_loans(a.loans, block_id)), _FlowState(b.place_states, self._filter_live_loans(b.loans, block_id)))

	@staticmethod
	def _join_states(a: _FlowState, b: _FlowState) -> _FlowState:
		"""Join two states using merge_place_state as the meet operator."""
		result = _FlowState(place_states=dict(a.place_states), loans=a.loans | b.loans)
		for place, state_b in b.place_states.items():
			state_a = result.place_states.get(place, PlaceState.UNINIT)
			if state_a is state_b:
				continue
			result.place_states[place] = merge_place_state(state_a, state_b)
		return result

	def _collect_caught_errors(self, body: H.HBlock) -> None:
		"""Give the error of each `catch` arm its place, and find the one that each `rethrow` sends on: the innermost arm's.

		An arm without a binder has an owner too; its place has an id that no binding has.
		"""
		self._caught_error_places = {}
		self._rethrown_errors = {}
		stack: List[Tuple[object, Optional[Place]]] = [(body, None)]
		while stack:
			node, caught = stack.pop()
			if isinstance(node, H.HRethrow) and caught is not None:
				self._rethrown_errors[id(node)] = caught
			elif isinstance(node, (H.HCatchArm, H.HTryExprArm)):
				if node.binder is None:
					caught = Place(PlaceBase(PlaceKind.LOCAL, -1 - len(self._caught_error_places), "the caught error"))
				elif node.binder_id is not None:
					caught = Place(PlaceBase(PlaceKind.LOCAL, int(node.binder_id), node.binder))
				else:
					caught = None
				if caught is not None:
					self._caught_error_places[id(node)] = caught
			# A lambda body is checked on its own.
			if isinstance(node, list):
				stack.extend((child, caught) for child in node)
			elif node is not None and not isinstance(node, H.HLambda) and default_should_descend(node):
				stack.extend((getattr(node, f.name), caught) for f in fields(node))

	def _build_cfg(self, block: H.HBlock, *, exits: List[str], nested: bool) -> Tuple[Dict[int, BasicBlock], int, List[Set[int]], Dict[str, int]]:
		"""
		Lower a structured HIR block into a rudimentary CFG.

		Each HIf/HLoop/HTry introduces new blocks with branch/jump terminators.
		Tail statements after a control construct are placed in a continuation
		block so successors join correctly. Return/throw terminate a block with
		no successors; break/continue jump to the end or the head of their loop.

		Returns the blocks by id, the entry id, the scopes, and an empty block for each way out named in `exits`.
		"""
		blocks: Dict[int, BasicBlock] = {}
		# Each `build(...)` invocation corresponds to one lexical scope (HIR block)
		# and returns the set of CFG blocks created for that scope. We keep those
		# sets so borrow regions can approximate lexical lifetimes without NLL.
		scope_sets: List[Set[int]] = []

		def new_block() -> BasicBlock:
			bb = BasicBlock(id=self._next_block_id)
			self._next_block_id += 1
			blocks[bb.id] = bb
			return bb

		exit_ids: Dict[str, int] = {}
		for name in exits:
			exit_block = new_block()
			exit_block.terminator = Terminator(kind="jump", targets=[])
			exit_ids[name] = exit_block.id

		def build(stmts: List[H.HStmt], cont: int, brk: Optional[int], cnt: Optional[int], handlers: Tuple[int, ...], prefix: List[H.HStmt]) -> Tuple[int, List[int]]:
			bb = new_block()
			bb.break_target, bb.continue_target, bb.handlers, bb.prefix = brk, cnt, handlers, prefix
			ids = [bb.id]
			idx = 0
			while idx < len(stmts):
				stmt = stmts[idx]
				if isinstance(stmt, (H.HBlock, H.HUnsafeBlock)):
					# Inline nested blocks so move/borrow tracking sees desugared constructs.
					inner = stmt.block if isinstance(stmt, H.HUnsafeBlock) else stmt
					if any(isinstance(s, H.HLet) and s.binding_id is not None and self._destructor_reads_borrow(int(s.binding_id)) for s in inner.statements):
						# A destructor at the end of the block uses a borrow, so the block needs blocks of its own in the CFG.
						before = [*prefix, *stmts[:idx]] if nested else []
						rest_entry, rest_ids = build(stmts[idx + 1 :], cont, brk, cnt, handlers, [*before, stmt] if nested else [])
						inner_entry, inner_ids = build(inner.statements, rest_entry, brk, cnt, handlers, before)
						bb.terminator = Terminator(kind="jump", targets=[inner_entry])
						ids.extend([*rest_ids, *inner_ids])
						break
					stmts = stmts[:idx] + inner.statements + stmts[idx + 1 :]
					continue
				if isinstance(stmt, (H.HIf, H.HLoop, H.HTry)):
					tail = stmts[idx + 1 :]
					cont_entry, cont_ids = (cont, [])
					if tail:
						cont_entry, cont_ids = build(tail, cont, brk, cnt, handlers, [*prefix, *stmts[: idx + 1]] if nested else [])
					ids.extend(cont_ids)
				if isinstance(stmt, H.HIf):
					then_entry, then_ids = build(stmt.then_block.statements, cont_entry, brk, cnt, handlers, [])
					else_entry, else_ids = build(stmt.else_block.statements if stmt.else_block else [], cont_entry, brk, cnt, handlers, [])
					bb.terminator = Terminator(kind="branch", targets=[then_entry, else_entry], cond=stmt.cond)
					ids.extend(then_ids + else_ids)
				elif isinstance(stmt, H.HLoop):
					# The edge from the head to the continuation keeps a loop without `break` connected to what follows it.
					head = new_block()
					body_entry, body_ids = build(stmt.body.statements, head.id, cont_entry, head.id, handlers, [])
					head.terminator = Terminator(kind="branch", targets=[body_entry, cont_entry], cond=None)
					bb.terminator = Terminator(kind="jump", targets=[head.id])
					ids.extend([head.id, *body_ids])
				elif isinstance(stmt, H.HTry):
					catch_entries: List[int] = []
					for arm in stmt.catches:
						entry, ids_arm = build(arm.block.statements, cont_entry, brk, cnt, handlers, [])
						catch_entries.append(entry)
						ids.extend(ids_arm)
						if arm.binder is not None:
							self._catch_binders_by_block[entry] = (
								arm.binder, getattr(arm, "binder_id", None))
						caught = self._caught_error_places.get(id(arm))
						if caught is not None:
							self._caught_errors_by_block[entry] = caught
					# What a catch-all arm catches does not reach the handlers around the `try`.
					catches_all = any(arm.event_fqn is None for arm in stmt.catches)
					body_entry, body_ids = build(stmt.body.statements, cont_entry, brk, cnt, tuple(catch_entries) if catches_all else (*catch_entries, *handlers), [])
					bb.terminator = Terminator(kind="branch", targets=[body_entry, *catch_entries], cond=None)
					ids.extend(body_ids)
				elif isinstance(stmt, (H.HReturn, H.HThrow)):
					bb.statements.append(stmt)
					bb.terminator = Terminator(kind="return" if isinstance(stmt, H.HReturn) else "throw", targets=[], value=stmt.value)
				elif isinstance(stmt, H.HRethrow):
					bb.statements.append(stmt)
					bb.terminator = Terminator(kind="throw", targets=[])
				elif isinstance(stmt, (H.HBreak, H.HContinue)):
					target = brk if isinstance(stmt, H.HBreak) else cnt
					bb.terminator = Terminator(kind="jump", targets=[target] if target is not None else [])
				else:
					bb.statements.append(stmt)
					idx += 1
					continue
				break
			if bb.terminator is None:
				bb.terminator = Terminator(kind="jump", targets=[cont])
			scope_sets.append(set(ids))
			return bb.id, ids

		entry, ids = build(block.statements, exit_ids[_EXIT_NEXT], exit_ids.get(_EXIT_BREAK), exit_ids.get(_EXIT_CONTINUE), (exit_ids[_EXIT_CATCH],) if _EXIT_CATCH in exit_ids else (), [])
		return blocks, entry, scope_sets, exit_ids
