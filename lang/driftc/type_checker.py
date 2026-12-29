#!/usr/bin/env python3
# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
# author: Sławomir Liszniański; created: 2025-12-09
"""
Minimal typed checker skeleton for lang.

This is a real checker scaffold that:
- Allocates ParamId/LocalId/BindingId for bindings.
- Infers types for basic expressions (literals, vars, lets, borrows, calls).
- Produces a TypedFn record with expression TypeIds and binding identity.

It is intentionally small; it will grow to cover full Drift semantics. Borrow
checker integration will consume TypedFn once this matures.
"""

from __future__ import annotations

import os
import sys
from collections import ChainMap

from dataclasses import dataclass, field, replace, fields, is_dataclass
from enum import Enum, auto
from typing import Dict, Iterable, List, Optional, Mapping, Sequence, Set, Tuple

from lang.driftc import stage1 as H
from lang.driftc import debug as drift_debug
from lang.driftc.stage1.call_info import CallInfo, CallSig, CallTarget, CallTargetKind, IntrinsicKind
from lang.driftc.stage1 import hir_flow
from lang.driftc.stage1.node_ids import assign_node_ids, assign_missing_callsite_ids, default_should_descend, iter_hir_walk
from lang.driftc.stage1.capture_discovery import discover_captures, match_consumes_capture
from lang.driftc.stage1.closures import HCaptureKind as _HCaptureKind


def _capture_kind_is_borrow(kind: object) -> bool:
	"""
	True iff a capture kind is a shared/mutable BORROW, across both
	representations: `HExplicitCapture.kind` is the parser's string form
	("ref"/"ref_mut"), while `discover_captures()` returns
	`closures.HCaptureKind` enum members.  Comparing enum kinds against the
	strings silently classified every implicit borrow as non-borrow, so the
	borrowed-capture diagnostic variant was unreachable for implicit
	captures.
	"""
	if isinstance(kind, str):
		return kind in ("ref", "ref_mut")
	return kind in (_HCaptureKind.REF, _HCaptureKind.REF_MUT)
from lang.driftc.stage1.place_expr import place_expr_from_lvalue_expr
from lang.driftc.checker import FnSignature, TypeParam, user_facing_binding_name
from lang.driftc.call_contract import call_arg_exprs_for_param_layout, explicit_arg_param_types
from lang.driftc.checker.typed_validator import validate_typed_hir
from lang.driftc.core.diagnostics import Diagnostic
from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.types_core import TypeParamId
from lang.driftc.instantiation.key import build_instantiation_key, instantiation_key_hash


# Typecheck diagnostics should always carry phase.

FIXED_WIDTH_TYPE_NAMES = {
	"Int8",
	"Int16",
	# Int32 deliberately excluded: available in user code for C FFI interop
	# (C `int` is 32-bit on all major platforms).
	"Int64",
	"Uint8",
	"Uint16",
	# Uint32 deliberately excluded: available in user code for C FFI interop
	# (C `unsigned int` is 32-bit on all major platforms).
	# Uint64/u64 deliberately excluded: available in user code for portable
	# 64-bit unsigned arithmetic (crypto, hashing, bit manipulation).
	"F32",
	"F64",
	"Float32",
	"Float64",
}
def _ultimate_base_is_rvalue_call(rcv) -> bool:
	"""Return True when `rcv` is `HCall`/`HMethodCall`/`HInvoke`, or a chain
	of `HField`/`HIndex` projections (with an optional explicit deref
	directly on the base) whose ultimate base is one of those.

	Used by the SELF_BY_REF method-receiver autoborrow gates below to
	recognize chained shapes like `w.get().handle.peek()` and
	`w.handles_ref()[i].peek()` — non-addressable projections through an
	rvalue base.  Without this, the autoborrow path falls through to the
	value-copy check and rejects with `cannot copy value of type 'T'` for
	any non-Copy projected leaf.

	The gate wraps the chained receiver in `HBorrow(allow_rvalue=True)`.
	That borrow is CHECKER-SYNTHESIZED, so stage1 `borrow_materialize`
	(which only rewrites source-written borrows, and has already run)
	never sees it; it lowers through the MIR-side twin
	`stage2/hir_to_mir.py::_lift_rvalue_ref_base_for_borrow`, which lifts
	the rvalue base once and projects against its pointer — semantically
	identical to:

	    val __tmp = w.get();      // &Inner
	    __tmp.handle.peek();      // receiver borrowed as &Handle

	**Scope: HField, HIndex, and HUnary(DEREF)-at-base.**  HIndex and
	deref-at-base were excluded until reject-redundant-call-borrows
	landed the MIR-side lowering for checker-synthesized borrows over
	these chains (`stage2/hir_to_mir.py::_lift_rvalue_ref_base_for_borrow`
	with index hops and deref-at-base; owned bases admitted for
	index-bearing shared chains) — the shapes this gate admits are
	exactly the shapes that lowering accepts, keeping the original
	contract: no admission may push a type-check rejection into a
	`NotImplementedError` inside hir_to_mir.  Receiver pins:
	`autoborrow_method_receiver_through_ref_rvalue_chain` (field, index,
	and deref receiver forms, compile+run).  The explicit-borrow BINDING
	forms (`val r = &w.handles_ref()[i];` / `&*w.inner_ref()`) are pinned
	by `borrow_chained_ref_projection_noncopy` §A.
	"""
	cur = rcv
	while True:
		if isinstance(cur, (H.HCall, H.HMethodCall, H.HInvoke)):
			return True
		if isinstance(cur, H.HField):
			cur = cur.subject
			continue
		if isinstance(cur, H.HIndex):
			cur = cur.subject
			continue
		if (
			isinstance(cur, H.HUnary)
			and cur.op is H.UnaryOp.DEREF
			and isinstance(cur.expr, (H.HCall, H.HMethodCall, H.HInvoke))
		):
			return True
		return False


def _tc_diag(*args, **kwargs):
	if "phase" not in kwargs:
		if len(args) >= 3:
			args = list(args)
			if args[2] is None:
				args[2] = "typecheck"
			return Diagnostic(*args, **kwargs)
		kwargs["phase"] = "typecheck"
	elif kwargs.get("phase") is None:
		kwargs["phase"] = "typecheck"
	return Diagnostic(*args, **kwargs)


# The single mutable-rvalue-in-argument bind-first rejection category, shared by
# the explicit `&mut <rvalue>` argument path AND both bare `&mut`-formal
# auto-borrow paths (the two resolution-path variants).  One stable code —
# E_MUT_RVALUE_ARG_BINDING_REQUIRED — so the bare and explicit forms are pinnable
# with the same category; each call site keeps a context-appropriate message.
# NOTE: only the mutable-RVALUE (non-place) argument case routes here — NOT
# `_autoborrow_mut_failure` results for real places, immutable bindings, or
# mutable method receivers.
def _mut_rvalue_binding_required_diag(message: str, span) -> "Diagnostic":
	return _tc_diag(
		message=message,
		code="E_MUT_RVALUE_ARG_BINDING_REQUIRED",
		severity="error",
		phase="typecheck",
		span=span,
	)

from lang.driftc.core.span import Span
from lang.driftc.core.types_core import (
	TypeId,
	TypeTable,
	TypeKind,
	VariantInstance,
	VariantSchema,
	TypeParamId,
	VariantArmSchema,
	VariantFieldSchema,
	scalar_match_type_name,
	scalar_pattern_value,
	scalar_const_pattern_value,
	validate_const_value,
)
from lang.driftc.core.function_id import (
	FunctionId,
	FunctionRefId,
	FunctionRefKind,
	FnNameKey,
	fn_name_key,
	function_symbol,
)
from lang.driftc.core.function_key import FunctionKey
from lang.driftc.core.type_resolve_common import resolve_opaque_type
from lang.driftc.core.type_subst import Subst, apply_subst
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.borrow_checker import (
	DerefProj,
	IndexProj,
	Place,
	PlaceBase,
	PlaceKind,
	place_from_expr,
	places_overlap,
)
from lang.driftc.method_registry import CallableDecl, CallableKind, CallableRegistry, CallableSignature, ModuleId, SelfMode, Visibility
from lang.driftc.impl_index import GlobalImplIndex, ImplMeta
from lang.driftc.infer import (
	InferConstraint,
	InferConstraintOrigin,
	InferBindingEvidence,
	InferConflictEvidence,
	InferContext,
	InferError,
	InferErrorKind,
	InferResult,
	InferTrace,
	format_infer_failure,
)
from lang.driftc.trait_index import GlobalTraitImplIndex, GlobalTraitIndex, TraitImplCandidate
from lang.driftc.traits.world import (
	TraitKey,
	TraitWorld,
	TypeKey,
	normalize_type_key,
	REQUIRE_NOT_A_TRAIT_CODE,
	collect_trait_is as _all_trait_atoms,
	names_interface,
	names_type_param,
	not_a_trait_message,
	trait_key_from_expr,
	type_key_from_typeid,
)
from lang.driftc.traits.linked_world import (
	LinkedWorld,
	RequireEnv,
	BOOL_TRUE,
	build_require_env,
	link_trait_worlds,
)
from lang.driftc.method_resolver import MethodResolution, ResolutionError
from lang.driftc.checker.call_resolver import MethodCallResult, PendingLambdaBarrier, _iface_widen_type_param_note, _try_wrap_arg_for_callback_field, make_call_ctx, make_method_ctx, make_resolver_ctx, resolve_call_expr, resolve_method_call, resolve_qualified_member_call, resolve_qualified_member_ufcs
from lang.driftc.parser import ast as parser_ast
from lang.driftc.traits.solver import (
	Env as TraitEnv,
	Obligation,
	ObligationOrigin,
	ObligationOriginKind,
	ProofFailure,
	ProofFailureReason,
	ProofStatus,
	prove_expr,
	prove_is,
	prove_obligation,
)
from lang.driftc.traits.world import type_key_from_expr


def _stable_state_repr(val: object, _depth: int = 0, _seen: set | None = None) -> str:
	"""Stable structural repr for state fingerprinting (invariant tooth).

	Deterministic (sorted dict/set traversal), identity-free (objects are
	dumped by type name + attribute structure, never by id), cycle-guarded.
	Test/verification helper — not on any production path.
	"""
	if _seen is None:
		_seen = set()
	if isinstance(val, dict):
		items = sorted(val.items(), key=lambda kv: repr(kv[0]))
		return "{" + ",".join(f"{k!r}:{_stable_state_repr(v, _depth + 1, _seen)}" for k, v in items) + "}"
	if isinstance(val, (list, tuple)):
		return "[" + ",".join(_stable_state_repr(v, _depth + 1, _seen) for v in val) + "]"
	if isinstance(val, (set, frozenset)):
		return "{" + ",".join(sorted(_stable_state_repr(v, _depth + 1, _seen) for v in val)) + "}"
	if isinstance(val, (int, float, bool, str, bytes, type(None))):
		return repr(val)
	if callable(val) and not hasattr(val, "__dict__"):
		return f"<fn {getattr(val, '__name__', '?')}>"
	if id(val) in _seen:
		return f"<cycle {type(val).__name__}>"
	_seen.add(id(val))
	try:
		d = getattr(val, "__dict__", None)
		if d is None:
			return type(val).__name__
		if callable(val):
			return f"<fn {getattr(val, '__name__', '?')}>"
		inner = ",".join(f"{k}={_stable_state_repr(v, _depth + 1, _seen)}" for k, v in sorted(d.items()))
		return f"{type(val).__name__}({inner})"
	finally:
		_seen.discard(id(val))


class _TxnDict(dict):
	"""Dict OWNED by an FnCheckState.  While a probe transaction is open
	(`owner._undo is not None`), every mutation records a reversible undo
	entry; otherwise the only overhead is one attribute load + None check
	per write.  Rollback replays entries in reverse (see CheckerStateTxn)."""

	__slots__ = ("_owner",)

	def __init__(self, owner: "FnCheckState") -> None:
		super().__init__()
		self._owner = owner

	def _log_key(self, key: object) -> None:
		undo = self._owner._undo
		if undo is not None:
			undo.append((self._restore_key, (key, key in self, dict.get(self, key))))

	def _restore_key(self, entry) -> None:
		key, had, old = entry
		if had:
			dict.__setitem__(self, key, old)
		else:
			dict.pop(self, key, None)

	def __setitem__(self, key, value) -> None:
		self._log_key(key)
		dict.__setitem__(self, key, value)

	def __delitem__(self, key) -> None:
		self._log_key(key)
		dict.__delitem__(self, key)

	def setdefault(self, key, default=None):
		if key not in self:
			self._log_key(key)
		return dict.setdefault(self, key, default)

	def pop(self, key, *default):
		if key in self:
			self._log_key(key)
		return dict.pop(self, key, *default)

	def update(self, *args, **kwargs) -> None:
		if self._owner._undo is not None:
			incoming = dict(*args, **kwargs)
			for key in incoming:
				self._log_key(key)
			dict.update(self, incoming)
			return
		dict.update(self, *args, **kwargs)

	def __ior__(self, other):
		self.update(other)
		return self

	def popitem(self):
		undo = self._owner._undo
		if undo is not None:
			undo.append((self._restore_all, dict(self)))
		return dict.popitem(self)

	def clear(self) -> None:
		undo = self._owner._undo
		if undo is not None:
			snapshot = dict(self)
			undo.append((self._restore_all, snapshot))
		dict.clear(self)

	def _restore_all(self, snapshot) -> None:
		dict.clear(self)
		dict.update(self, snapshot)


class _TxnList(list):
	"""List OWNED by an FnCheckState (the diagnostics sink).  EVERY list
	mutator is undo-logged while a probe transaction is open: appends and
	extends get cheap pop-based entries (the hot path); every other
	mutator — slice/index deletes (`del diagnostics[start:]` is a real
	production pattern), item/slice assignment, insert/pop/remove/clear/
	sort/reverse/`*=` — records a full-list snapshot restore entry, so a
	rollback across any interleaving of appends and deletes restores the
	exact original contents."""

	__slots__ = ("_owner",)

	def __init__(self, owner: "FnCheckState") -> None:
		super().__init__()
		self._owner = owner

	def _undo_append(self, _entry) -> None:
		list.pop(self)

	def _restore_all(self, snapshot) -> None:
		list.__delitem__(self, slice(None))
		list.extend(self, snapshot)

	def _log_snapshot(self) -> None:
		undo = self._owner._undo
		if undo is not None:
			undo.append((self._restore_all, list(self)))

	def append(self, item) -> None:
		undo = self._owner._undo
		if undo is not None:
			undo.append((self._undo_append, None))
		list.append(self, item)

	def extend(self, items) -> None:
		items = list(items)
		undo = self._owner._undo
		if undo is not None:
			for _ in items:
				undo.append((self._undo_append, None))
		list.extend(self, items)

	def __iadd__(self, items):
		self.extend(items)
		return self

	def __imul__(self, n):
		self._log_snapshot()
		return list.__imul__(self, n)

	def __delitem__(self, key) -> None:
		self._log_snapshot()
		list.__delitem__(self, key)

	def __setitem__(self, key, value) -> None:
		self._log_snapshot()
		list.__setitem__(self, key, value)

	def insert(self, index, item) -> None:
		self._log_snapshot()
		list.insert(self, index, item)

	def pop(self, index=-1):
		self._log_snapshot()
		return list.pop(self, index)

	def remove(self, item) -> None:
		self._log_snapshot()
		list.remove(self, item)

	def clear(self) -> None:
		self._log_snapshot()
		list.__delitem__(self, slice(None))

	def sort(self, *args, **kwargs) -> None:
		self._log_snapshot()
		list.sort(self, *args, **kwargs)

	def reverse(self) -> None:
		self._log_snapshot()
		list.reverse(self)


class FnCheckState:
	"""EXPLICIT owner of the per-function checker state that the deferred-
	call probe must be able to roll back (B5 review ruling: "replace frame
	introspection with an explicit per-function checker-state owner
	containing the mutable side tables and allocator cells").

	`check_function` creates one instance and aliases the owner's table
	objects into its existing locals, so every code path keeps writing
	through the SAME objects — but the objects are transaction-aware
	(`_TxnDict`/`_TxnList` undo-log overlays) and the allocators are owner
	cells rather than closure cells.

	Scope contract: a probe transaction may only be opened for subtrees
	that pass the fail-closed shape gate in `call_resolver`
	(`_defer_probe_shape_safe`) — expression shapes whose typing writes
	exclusively through (a) the OWNED_TABLES below, (b) the three
	allocator cells, and (c) attributes of the probed HIR subtree itself
	(undo-logged per node by CheckerStateTxn).  Scope/binding tables are
	deliberately NOT owned: shapes that could write them (lambdas, match
	expressions, blocks, statements) are gated out and take the legacy
	silent deferral instead.  TypeTable interning is excluded by design
	(canonical, idempotent, content-addressed — inert if unused).
	"""

	OWNED_TABLES = (
		"expr_types",
		"iface_coercions",
		"borrowed_iface_coercions",
		"ptr_to_ref_coercions",
		"call_resolutions",
		"call_info_by_callsite_id",
		"callsite_owner_node_id",
		"instantiations_by_callsite_id",
		"instantiations_by_node_id",
		"fnptr_consts_by_node_id",
		"diagnostics",
		"unknown_cause_by_binding",
		"unknown_cause_by_node",
	)

	def __init__(self, checker) -> None:
		self._checker = checker
		self._undo = None  # None ⇔ no open transaction
		self._txn_depth = 0
		# Allocator cells (owner-held, not closure cells).
		self.next_node_id: int = 0
		self.next_callsite_id: int | None = None
		# Owned side tables.
		self.expr_types = _TxnDict(self)
		self.iface_coercions = _TxnDict(self)
		self.borrowed_iface_coercions = _TxnDict(self)
		self.ptr_to_ref_coercions = _TxnDict(self)
		self.call_resolutions = _TxnDict(self)
		self.call_info_by_callsite_id = _TxnDict(self)
		self.callsite_owner_node_id = _TxnDict(self)
		self.instantiations_by_callsite_id = _TxnDict(self)
		self.instantiations_by_node_id = _TxnDict(self)
		self.fnptr_consts_by_node_id = _TxnDict(self)
		self.diagnostics = _TxnList(self)
		# Causal Unknown provenance (exact binding + expression node):
		# an entry means "this Unknown is causally explained by a specific
		# already-diagnosed primary failure".  Values are immutable
		# (category, producer_node_id) tuples.  Owned/_TxnDict so probe
		# rollback and the fingerprint cover cause state exactly.
		self.unknown_cause_by_binding = _TxnDict(self)
		self.unknown_cause_by_node = _TxnDict(self)

	def begin_txn(self, probe_expr: object) -> "CheckerStateTxn":
		return CheckerStateTxn(self, probe_expr)

	def state_fingerprint(self) -> str:
		"""Full-value structural digest of the owned state + allocator
		cells.  Independent of the undo-log mechanism (it dumps table
		CONTENTS, so a buggy or missing undo entry shows up as a diff);
		used by the invariant tooth."""
		parts = [f"{name}={_stable_state_repr(getattr(self, name))}" for name in self.OWNED_TABLES]
		parts.append(f"next_node_id={self.next_node_id!r}")
		parts.append(f"next_callsite_id={self.next_callsite_id!r}")
		parts.append(f"next_binding_id={self._checker._next_binding_id!r}")
		return "\n".join(parts)


class CheckerStateTxn:
	"""One probe transaction over an FnCheckState: an undo-log overlay for
	the owned tables, saved allocator cells, and an explicit per-node
	mutation log for the probed HIR subtree.

	* Table mutations while open are recorded by the `_TxnDict`/`_TxnList`
	  wrappers into the owner's shared undo list; this transaction holds a
	  watermark and rollback replays entries in reverse down to it.
	  Nested probes are watermark-scoped: an inner commit leaves its
	  entries in place so an outer rollback still reverts them.
	* Allocator cells (`next_node_id`, `next_callsite_id`, the checker's
	  `_next_binding_id`) are saved at begin and restored on rollback —
	  nothing else scalar is touched.
	* HIR: every dataclass node in the probed subtree gets an attribute
	  snapshot (list/dict/set attribute values copied one level).
	  Rollback restores each ORIGINAL node's attributes in place, so
	  descendant node identities are preserved — resolver frames holding
	  references to subtree nodes keep seeing the restored originals.
	  Nodes spliced in during the probe are dropped when the restored
	  attribute lists no longer reference them.
	"""

	def __init__(self, state: FnCheckState, probe_expr: object) -> None:
		self._state = state
		if state._undo is None:
			state._undo = []
		self._mark = len(state._undo)
		state._txn_depth += 1
		self._closed = False
		self._next_node_id = state.next_node_id
		self._next_callsite_id = state.next_callsite_id
		self._next_binding_id = state._checker._next_binding_id
		self._hir_log: list = []
		for node in iter_hir_walk(probe_expr):
			if not is_dataclass(node):
				continue
			d = getattr(node, "__dict__", None)
			if d is None:
				continue
			snap = {}
			for k, v in d.items():
				if isinstance(v, list):
					snap[k] = list(v)
				elif isinstance(v, dict):
					snap[k] = dict(v)
				elif isinstance(v, set):
					snap[k] = set(v)
				else:
					snap[k] = v
			self._hir_log.append((node, snap))

	def commit(self) -> None:
		"""COMPLETE / HARD_ERROR: the live state stands.  Undo entries are
		retained for any enclosing transaction's rollback."""
		self._close()

	def rollback_report_outer(self) -> bool:
		"""Pending-lambda barrier support: roll THIS transaction back and
		report whether an ENCLOSING probe transaction remains open.

		This is the nested/outermost decision for `PendingLambdaBarrier`
		handling, owned by the transaction layer (the resolver must not
		infer nesting by reaching through private fields): True → the
		caller is a nested probe and must propagate the barrier; False →
		the caller is the outermost probe and converts it to the ordinary
		silent expected-context deferral."""
		self.rollback()
		return self._state._txn_depth > 0

	def rollback(self) -> None:
		"""NEEDS_EXPECTED / exception: restore owned tables (reverse undo
		replay), allocator cells, and the probed HIR subtree in place."""
		st = self._state
		undo = st._undo
		while len(undo) > self._mark:
			fn, entry = undo.pop()
			fn(entry)
		st.next_node_id = self._next_node_id
		st.next_callsite_id = self._next_callsite_id
		st._checker._next_binding_id = self._next_binding_id
		for node, snap in self._hir_log:
			node.__dict__.clear()
			node.__dict__.update(snap)
		self._close()

	def _close(self) -> None:
		if self._closed:
			return
		self._closed = True
		st = self._state
		st._txn_depth -= 1
		if st._txn_depth == 0:
			st._undo = None


class PendingLambdaOwner:
	"""Explicit owner of a function's pending (deferred) stored lambdas.

	One instance per `check_function` frame.  EVERY pending-lambda state
	transition — registration at the storing `HLet`, exact-binding
	resolution at the first `HCall`/`HInvoke` (and any future value-use
	totalization), retirement, and the end-of-function drain — routes
	through this owner; the backing map is private, so a direct pop/write
	is structurally unavailable to consumers.

	The owner is the MUTATION-SITE TRANSACTION BARRIER for speculative
	call probes (`CheckerStateTxn`): resolving a pending lambda mutates
	state a probe rollback cannot restore — the stored HLambda node
	elsewhere in the function body (outside the probed subtree's HIR
	snapshot), the plain frame dicts (`binding_types`,
	`binding_for_var`), and the checker-global `_lambda_fn_specs`
	registry (whose spec retains the live call-info map).  Proven by the
	forcing audit in the pending-lambda-probe-rollback finding.  Every
	MUTATING entry point therefore raises `PendingLambdaBarrier` while a
	probe transaction is active — BEFORE the external HLambda is stamped,
	typed, popped, rebound, or published.  Read-only `peek` stays
	barrier-free.  A missing/None `txn_active` fails CLOSED (barrier
	assumed inactive only when explicitly told so — construction wires
	the live owner predicate).
	"""

	__slots__ = ("_by_binding", "_txn_active")

	def __init__(self, txn_active: "Callable[[], bool]") -> None:
		self._by_binding: dict[int, "H.HLambda"] = {}
		self._txn_active = txn_active

	def _barrier(self) -> None:
		if self._txn_active():
			raise PendingLambdaBarrier()

	def peek(self, binding_id: int | None) -> "H.HLambda | None":
		if binding_id is None:
			return None
		return self._by_binding.get(binding_id)

	def register(self, binding_id: int, lam: "H.HLambda") -> None:
		self._barrier()
		self._by_binding[binding_id] = lam

	def begin_resolution(self, binding_id: int | None) -> "H.HLambda | None":
		"""Exact-binding lookup DECLARING INTENT TO MUTATE: returns the
		pending lambda (or None) and raises the barrier first when a probe
		transaction is active.  Callers must obtain the lambda through this
		— never `peek` — before stamping/typing it."""
		if binding_id is None:
			return None
		lam = self._by_binding.get(binding_id)
		if lam is None:
			return None
		self._barrier()
		return lam

	def retire(self, binding_id: int | None) -> None:
		if binding_id is None:
			return
		if binding_id in self._by_binding:
			self._barrier()
			self._by_binding.pop(binding_id, None)

	def drain(self) -> "list[tuple[int, H.HLambda]]":
		"""End-of-function flush: take EVERYTHING (barrier-checked for
		totality even though no probe can be active at flush time)."""
		self._barrier()
		items = list(self._by_binding.items())
		self._by_binding.clear()
		return items

	def __len__(self) -> int:
		return len(self._by_binding)


# Identifier aliases for clarity.
ParamId = int
LocalId = int
GuardKey = int
DeferredGuardKey = Tuple[GuardKey, str]


# `Copy` lives in `std.core.copy` (per the std.core file split) and is
# re-exported by `std.core`.  Both module ids are accepted as the
# canonical Copy trait so test stubs that inline `pub trait Copy` in
# `module std.core` and the production stdlib both validate.
_CORE_COPY_MODULES: frozenset[str] = frozenset({"std.core", "std.core.copy"})


def _is_core_copy_trait_key(key: object) -> bool:
	return getattr(key, "module", None) in _CORE_COPY_MODULES and getattr(key, "name", None) == "Copy"


@dataclass
class TypedFn:
	"""Typed view of a single function's HIR."""

	fn_id: FunctionId
	name: str
	params: List[ParamId]
	param_bindings: List[int]
	locals: List[LocalId]
	body: H.HBlock
	expr_types: Dict[int, TypeId]  # keyed by node_id
	binding_for_var: Dict[int, int]  # keyed by node_id
	binding_types: Dict[int, TypeId]  # binding_id -> TypeId
	binding_names: Dict[int, str]  # binding_id -> name
	binding_mutable: Dict[int, bool]  # binding_id -> declared var?
	binding_place_kind: Dict[int, PlaceKind] = field(default_factory=dict)  # binding_id -> place kind
	call_resolutions: Dict[int, CallableDecl | MethodResolution] = field(default_factory=dict)
	call_info_by_callsite_id: Dict[int, "CallInfo"] = field(default_factory=dict)
	instantiations_by_callsite_id: Dict[int, "CallInstantiation"] = field(default_factory=dict)
	instantiations_by_node_id: Dict[int, "CallInstantiation"] = field(default_factory=dict)
	iface_coercions: Dict[int, TypeId] = field(default_factory=dict)
	# Borrowed interface views (0.33.77): call-argument `&Concrete` widened
	# to `&Interface` (node_id -> target REF(Interface) TypeId). Lowering
	# materializes a non-owning fat view temp (flag byte BORROWED bit) and
	# passes its address; the caller keeps ownership of the concrete value.
	borrowed_iface_coercions: Dict[int, TypeId] = field(default_factory=dict)
	# Explicit, unsafe `Ptr<T> -> &T` / `Ptr<T> -> &mut T` constructor-arg
	# conversions (node_id -> target ref TypeId).  Recorded in checked HIR so the
	# acceptance of a raw pointer in a reference slot is an audited, unsafe-gated
	# coercion at a specific call site, NOT a global Ptr/Ref type equivalence.
	# Lowering needs no transform (both are `ptr` values).
	ptr_to_ref_coercions: Dict[int, TypeId] = field(default_factory=dict)
	preseed_type_params: Dict[str, TypeId] = field(default_factory=dict)
	# Type parameters that the `require` clauses of the function and its impl declare Copy.
	copy_type_params: frozenset[TypeId] = frozenset()
	# Hidden-function binding ids whose reference came from an explicit
	# borrow, including those reborrowed by an intervening implicit lambda.
	explicit_borrow_kinds: Dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CallInstantiation:
	"""Resolved instantiation info for a call-site."""

	target_key: FunctionKey
	type_args: Tuple[TypeId, ...]


@dataclass
class TypeCheckResult:
	"""Result of type checking a function."""

	typed_fn: TypedFn
	diagnostics: List[Diagnostic] = field(default_factory=list)
	deferred_guard_diags: Dict[DeferredGuardKey, List[Diagnostic]] = field(default_factory=dict)
	guard_outcomes: Dict[GuardKey, ProofStatus] = field(default_factory=dict)


class ThunkKind(Enum):
	OK_WRAP = auto()
	BOUNDARY = auto()


@dataclass
class ThunkSpec:
	"""Synthetic thunk for function value lowering."""

	thunk_fn_id: FunctionId
	target_fn_id: FunctionId
	param_types: tuple[TypeId, ...]
	return_type: TypeId
	kind: ThunkKind


# Compound control-flow VALUE shapes whose typing performs an explicit
# cause JOIN over their arms (see the reachability-aware HTernary join):
# the HLet producer-local diagnostic watermark must never override the
# join's decision — a primary from one arm does not explain a sibling
# reachable arm's independent Unknown (fails toward the tripwire).
_COMPOUND_JOIN_SHAPES = (H.HTernary, H.HMatchExpr, H.HTryExpr)


@dataclass(frozen=True)
class LambdaFnSpec:
	"""Synthetic function for a captureless lambda coerced to a fn pointer."""

	fn_id: FunctionId
	origin_fn_id: FunctionId | None
	lambda_expr: "H.HLambda"
	param_types: tuple[TypeId, ...]
	return_type: TypeId
	can_throw: bool
	call_info_by_callsite_id: dict[int, "CallInfo"]


class TypeChecker:
	"""
	Minimal HIR type checker that assigns binding IDs and basic types.

	This is a skeleton: it understands literals, vars, lets, borrows, calls, and
	a small set of builtin constructs (f-strings, exceptions).
	"""

	def __init__(self, type_table: Optional[TypeTable] = None, *, allow_unsafe: bool = False, allow_unsafe_without_block: bool = False, unsafe_trusted_modules: set[str] | None = None, pkg_unsafe_modules: set[str] | None = None, semantic_world: object | None = None, source_modules: set[str] | None = None):
		self.type_table = type_table or TypeTable()
		self.semantic_world = semantic_world
		# Modules compiled from source in this compilation unit (not from packages).
		# Used to avoid false ABI boundary enforcement between source-compiled modules.
		self._source_modules: set[str] = source_modules or set()
		self._uint = self.type_table.ensure_uint()
		self._uint64 = self.type_table.ensure_uint64()
		self._int = self.type_table.ensure_int()
		self._float = self.type_table.ensure_float()
		self._bool = self.type_table.ensure_bool()
		self._string = self.type_table.ensure_string()
		self._void = self.type_table.ensure_void()
		self._error = self.type_table.ensure_error()
		# Slice 7c-3 (ABI 14, 2026-05-06): `_dv` cache + DV TypeId gone
		# along with `TypeKind.DIAGNOSTICVALUE` and the public DV
		# substrate.  Former call_ctx `dv_ty` field also retired.
		self._unknown = self.type_table.ensure_unknown()
		self._thunk_specs: dict[tuple[ThunkKind, FunctionId, tuple[TypeId, ...], TypeId], ThunkSpec] = {}
		self._lambda_fn_specs: dict[FunctionId, LambdaFnSpec] = {}
		# Slice 5: typed catch binder → matched event_fqn.  Populated when
		# a `catch <fqn>(<binder>) { ... }` arm is type-checked.  Used by
		# HField on Error to route between schema field projection and
		# Error envelope methods.  See spec §24 (slice 3 of impl).
		#
		# §B fix (2026-05-17): the FQN stored here is the CANONICAL
		# pub-error FQN — i.e. with any `pub type Alias = inner.PubError`
		# re-export chain followed to the underlying `pub error` decl
		# (see `_canonical_pub_error_fqn` below).  This single
		# canonicalization at registration time means downstream
		# consumers (type-checker field-schema lookup at
		# `type_checker.py:9061` / `:9224`, MIR's typed-catch storage
		# materialization at `hir_to_mir.py:5426`, MIR's params-decode
		# helper at `:5290`) all see the same key.  Without it, lookups
		# in `type_table.get_nominal(...)` against the alias module
		# return None, the field-schema check falls through, and the
		# user sees `E_TYPED_CATCH_FIELD_NOT_IN_SCHEMA` for fields that
		# ARE declared on the underlying pub-error.
		self._typed_catch_binders: dict[int, str] = {}
		# Implements relation for interface coercions (0.33.77): the set of
		# (iface_base, target_type_id) pairs with a NON-generic
		# `implement Iface for Target` — populated by
		# `validate_interface_impls`, mirroring codegen's vtable index
		# (`_build_interface_impl_index`). Generic headers
		# (`implement<T> I for ...`) are rejected
		# (`generic_interface_impl_diagnostics`), so this set is complete.
		# Keys are CANONICAL type-key strings (`type_table.type_key_string`),
		# not raw TypeIds: the same written type (`Sink<Int>`) can resolve to
		# different instantiation tids in different resolution contexts
		# (impl metadata vs fn-body), and the vtable layer already uses the
		# string keys as its canonical identity.
		self._iface_impl_pairs: set[tuple[str, str]] = set()
		# Subset of `_iface_impl_pairs` whose `implement` header carries a
		# `require` clause.  `Arc.as_interface` refuses these: nothing proves
		# the condition for an interface impl.
		self._iface_conditional_impl_pairs: set[tuple[str, str]] = set()
		self._iface_impl_relation_seeded: bool = False
		# Binding ids (params and locals) share a single id-space.
		self._next_binding_id: int = 1
		self._defaulted_phase_count: int = 0
		self._allow_unsafe = bool(allow_unsafe)
		self._allow_unsafe_without_block = bool(allow_unsafe_without_block)
		self._unsafe_trusted_modules = set(unsafe_trusted_modules or [])
		# Package modules that need unsafe permission (producer already
		# validated) but NOT full toolchain trust (no rawbuffer intrinsics).
		self._pkg_unsafe_modules = set(pkg_unsafe_modules or [])

	def _is_pub_error_struct_type(self, ty: "TypeId | None") -> bool:
		"""True when `ty` is the Path-A struct co-registered for a declared
		`error` / `pub error` type — i.e. a value that may be `throw`n directly.

		The exception schema table is keyed by event FQN `"<module>:<name>"`;
		a struct whose (module_id, name) is present there is an exception
		value.  Used to accept `val e = E(...); throw e;` (bare-value throws).
		"""
		if ty is None:
			return False
		td = self.type_table.get(ty)
		if getattr(td, "kind", None) is not TypeKind.STRUCT or not getattr(td, "module_id", None):
			return False
		schemas = getattr(self.type_table, "exception_schemas", {}) or {}
		return f"{td.module_id}:{td.name}" in schemas

	def _arm_control_flow_escape(self, block: "object", *, in_inner_loop: bool):
		"""Find control flow in an expression-form match-arm prelude that would
		reroute OUT of the value expression.  Returns ``(kind, span)`` for the
		first offending statement, else ``None``.

		`return` / `throw` / `rethrow` exit the function / catch regardless of
		nesting, so they are reported anywhere inside the arm (including inside an
		inner `if` / `try` / block / loop).  `break` / `continue` target the
		nearest enclosing loop, so they are reported only when NOT inside an inner
		loop within the arm — a `break` inside an inner loop legitimately targets
		that loop, not the enclosing context.

		Note this flags inline `throw` / `rethrow` STATEMENT nodes (`H.HThrow` /
		`H.HRethrow`) only.  A call that merely *may* throw is an ordinary
		expression with a declared throw effect; when it is the arm's value (or a
		prelude expression statement) it is NOT an `H.HThrow` node and is left
		alone, so normal can-throw analysis on calls is preserved.
		"""
		if block is None:
			return None
		for s in getattr(block, "statements", []) or []:
			if isinstance(s, H.HReturn):
				return ("return", getattr(s, "loc", None))
			if isinstance(s, H.HThrow):
				return ("throw", getattr(s, "loc", None))
			if isinstance(s, H.HRethrow):
				return ("rethrow", getattr(s, "loc", None))
			if not in_inner_loop and isinstance(s, H.HBreak):
				return ("break", getattr(s, "loc", None))
			if not in_inner_loop and isinstance(s, H.HContinue):
				return ("continue", getattr(s, "loc", None))
			if isinstance(s, H.HIf):
				r = self._arm_control_flow_escape(s.then_block, in_inner_loop=in_inner_loop)
				if r is not None:
					return r
				r = self._arm_control_flow_escape(getattr(s, "else_block", None), in_inner_loop=in_inner_loop)
				if r is not None:
					return r
			elif isinstance(s, H.HLoop):
				# break/continue inside this loop target it — only return/rethrow escape.
				r = self._arm_control_flow_escape(s.body, in_inner_loop=True)
				if r is not None:
					return r
			elif isinstance(s, H.HBlock):
				r = self._arm_control_flow_escape(s, in_inner_loop=in_inner_loop)
				if r is not None:
					return r
			elif hasattr(H, "HUnsafeBlock") and isinstance(s, getattr(H, "HUnsafeBlock")):
				r = self._arm_control_flow_escape(getattr(s, "block", None), in_inner_loop=in_inner_loop)
				if r is not None:
					return r
			elif isinstance(s, H.HTry):
				r = self._arm_control_flow_escape(s.body, in_inner_loop=in_inner_loop)
				if r is not None:
					return r
				for _carm in getattr(s, "catches", []) or []:
					r = self._arm_control_flow_escape(getattr(_carm, "block", None), in_inner_loop=in_inner_loop)
					if r is not None:
						return r
			elif (
				isinstance(s, H.HExprStmt)
				and hasattr(H, "HMatchExpr")
				and isinstance(getattr(s, "expr", None), getattr(H, "HMatchExpr"))
			):
				# A nested STATEMENT-form match (its value discarded) whose arm
				# blocks may `return`/`rethrow` out of the enclosing function —
				# that escapes the outer value arm just like an `if`.  A nested
				# match is not a loop, so break/continue target-awareness is
				# unchanged (same in_inner_loop).  Value-producing nested matches
				# in `HLet`/the trailing result are checked as their own
				# HMatchExpr; only the discarded-statement form is reachable here.
				for _marm in getattr(s.expr, "arms", []) or []:
					r = self._arm_control_flow_escape(getattr(_marm, "block", None), in_inner_loop=in_inner_loop)
					if r is not None:
						return r
		return None

	def _canonical_pub_error_fqn(self, event_fqn: str | None) -> str | None:
		"""Resolve a typed-catch arm's event FQN through any
		`pub type Alias = inner.PubError` chain to the underlying
		`pub error` decl's FQN.

		`event_fqn` is shaped `"<module_id>:<type_name>"`.  If
		(module_id, type_name) names a `pub type` alias whose target
		ultimately resolves to a STRUCT (the Path-A face of a
		`pub error`), return that struct's
		`"<def_module>:<def_name>"`.  Otherwise return the input
		unchanged.

		Follows alias chains (alias → alias → struct) with a seen-set
		guard to break cycles.  Returns the input on:
		  * malformed FQN (no colon)
		  * alias has type parameters (generic aliases not supported
		    in typed-catch position)
		  * alias target name is missing/non-string
		  * underlying name is already a known struct (the common
		    fast path: no alias to follow)

		Mirrors `_resolve_alias_target_struct` in
		`parser/__init__.py:4688`, which handles the same chain for
		exported-ctor resolution.  Kept inside the type-checker (not
		shared) because the seen-set semantics and the "return-input-
		on-failure" fallback are typed-catch-specific.
		"""
		if not event_fqn or ":" not in event_fqn:
			return event_fqn
		mod_id, type_name = event_fqn.split(":", 1)
		# Fast path: if the (mod, name) already names a known STRUCT,
		# no alias resolution is needed.  Avoids walking the alias
		# table for every typed-catch arm in source code that doesn't
		# use re-export aliases.
		if self.type_table.get_nominal(
			kind=TypeKind.STRUCT,
			module_id=mod_id,
			name=type_name,
		) is not None:
			return event_fqn
		seen: set[tuple[str, str]] = set()
		cur_mod, cur_name = mod_id, type_name
		while True:
			if (cur_mod, cur_name) in seen:
				return event_fqn
			seen.add((cur_mod, cur_name))
			alias_def = self.type_table.lookup_type_alias(
				module_id=cur_mod, name=cur_name,
			)
			if alias_def is None:
				return event_fqn
			type_params, target_te, _loc = alias_def
			if type_params:
				return event_fqn
			target_name = getattr(target_te, "name", None)
			if not isinstance(target_name, str) or not target_name:
				return event_fqn
			target_mod = getattr(target_te, "module_id", None)
			if not isinstance(target_mod, str) or not target_mod:
				target_mod = cur_mod
			if self.type_table.get_nominal(
				kind=TypeKind.STRUCT,
				module_id=target_mod,
				name=target_name,
			) is not None:
				return f"{target_mod}:{target_name}"
			cur_mod, cur_name = target_mod, target_name

	def _is_toolchain_trusted_module(self, module_name: str | None) -> bool:
		return bool(module_name) and module_name in self._unsafe_trusted_modules
	def _is_pkg_unsafe_allowed(self, module_name: str | None) -> bool:
		return bool(module_name) and module_name in self._pkg_unsafe_modules

	def _stamp_diag_phase(self, diag: Diagnostic) -> None:
		if diag.phase is None:
			diag.phase = "typecheck"
			self._defaulted_phase_count += 1

	def defaulted_phase_count(self) -> int:
		return self._defaulted_phase_count

	def _optional_variant_type(self, inner_ty: TypeId) -> TypeId:
		opt_base = self.type_table.ensure_optional_base()
		if self.type_table.has_typevar(inner_ty):
			return self.type_table.ensure_variant_template(opt_base, [inner_ty])
		return self.type_table.ensure_variant_instantiated(opt_base, [inner_ty])

	def thunk_specs(self) -> list[ThunkSpec]:
		return list(self._thunk_specs.values())

	def find_thunk_spec_by_id(self, thunk_fn_id: FunctionId) -> ThunkSpec | None:
		"""Reverse lookup for a previously-registered OK-wrap /
		boundary thunk.  Used by the `callback{N}` resolver to
		recover the original `target_fn_id` + declared signature
		when an `HFnPtrConst` arg carries a thunk-kind `fn_ref`.
		"""
		for spec in self._thunk_specs.values():
			if spec.thunk_fn_id == thunk_fn_id:
				return spec
		return None

	def lambda_fn_specs(self) -> list[LambdaFnSpec]:
		return list(self._lambda_fn_specs.values())

	def _pretty_type_name(self, ty: TypeId, *, current_module: str | None) -> str:
		"""
		Render a user-facing type name for diagnostics.

		This is intentionally small: enough for MVP error messages without
		committing to a full surface type renderer.
		"""
		td = self.type_table.get(ty)
		name = td.name
		if td.module_id and current_module and td.module_id not in {current_module, "lang.core"}:
			name = f"{td.module_id}.{name}"
		if td.kind is TypeKind.FUNCTION:
			param_types = list(td.param_types[:-1]) if td.param_types else []
			ret_type = td.param_types[-1] if td.param_types else self._unknown
			params = ", ".join(self._pretty_type_name(t, current_module=current_module) for t in param_types)
			ret = self._pretty_type_name(ret_type, current_module=current_module)
			if td.can_throw():
				return f"Fn({params}) -> {ret}"
			return f"Fn({params}) nothrow -> {ret}"
		# For nominal kinds with monomorphized instances, the user-facing
		# type-args live in the instance map — NOT in `td.param_types`.
		# STRUCT's `td.param_types` holds field types; INTERFACE's is
		# typically empty (instance args only in `interface_instances`);
		# VARIANT can also disagree.  Reading `td.param_types` here was
		# the 0.31.20-era STRUCT-vs-VARIANT pretty-printer bug, also
		# surfaced for INTERFACE in 0.31.31 by the bookkeeper /
		# web-rest middleware diagnostic where the third Callback3
		# type-arg rendered as bare `std.core.Callback2` (no args).
		type_args: list[TypeId] = []
		if td.kind is TypeKind.STRUCT:
			inst = self.type_table.get_struct_instance(ty)
			if inst is not None:
				type_args = list(inst.type_args)
		elif td.kind is TypeKind.INTERFACE:
			inst = self.type_table.get_interface_instance(ty)
			if inst is not None:
				type_args = list(inst.type_args)
		elif td.kind is TypeKind.VARIANT:
			inst = self.type_table.get_variant_instance(ty)
			if inst is not None:
				type_args = list(inst.type_args)
		elif td.param_types:
			# REF / RAW_PTR / ARRAY etc. — `td.param_types` is the
			# correct shape for these.
			type_args = list(td.param_types)
		if type_args:
			args = ", ".join(self._pretty_type_name(t, current_module=current_module) for t in type_args)
			return f"{name}<{args}>"
		return name

	def _seed_binding_id_counter(self, body: H.HBlock) -> None:
		"""
		Ensure new binding ids won't collide with ids already present in HIR.

		Stage1 may assign binding ids during parsing/normalization. The type
		checker also allocates ids for temps introduced in later rewrites (e.g.
		borrow materialization). We must avoid reusing ids that already appear in
		the input HIR.
		"""
		max_id = 0

		def bump(obj: object) -> None:
			nonlocal max_id
			bid = getattr(obj, "binding_id", None)
			if isinstance(bid, int) and bid > max_id:
				max_id = bid

		def walk_expr(expr: H.HExpr) -> None:
			nonlocal max_id
			bump(expr)
			if isinstance(expr, H.HVar):
				return
			if isinstance(expr, H.HUnary):
				walk_expr(expr.expr)
				return
			if isinstance(expr, H.HBinary):
				walk_expr(expr.left)
				walk_expr(expr.right)
				return
			if isinstance(expr, H.HTernary):
				walk_expr(expr.cond)
				walk_expr(expr.then_expr)
				walk_expr(expr.else_expr)
				return
			if isinstance(expr, H.HBorrow):
				walk_expr(expr.subject)
				return
			if isinstance(expr, getattr(H, "HMove", ())):
				walk_expr(expr.subject)
				return
			if isinstance(expr, getattr(H, "HCopy", ())):
				walk_expr(expr.subject)
				return
			if isinstance(expr, H.HCall):
				walk_expr(expr.fn)
				for arg in expr.args:
					walk_expr(arg)
				for kw in getattr(expr, "kwargs", []) or []:
					walk_expr(kw.value)
				return
			if isinstance(expr, getattr(H, "HInvoke", ())):
				walk_expr(expr.callee)
				for arg in expr.args:
					walk_expr(arg)
				for kw in getattr(expr, "kwargs", []) or []:
					walk_expr(kw.value)
				return
			if isinstance(expr, getattr(H, "HTypeApp", ())):
				walk_expr(expr.fn)
				return
			if isinstance(expr, H.HMethodCall):
				walk_expr(expr.receiver)
				for arg in expr.args:
					walk_expr(arg)
				for kw in getattr(expr, "kwargs", []) or []:
					walk_expr(kw.value)
				return
			if isinstance(expr, H.HField):
				walk_expr(expr.subject)
				return
			if isinstance(expr, H.HIndex):
				walk_expr(expr.subject)
				walk_expr(expr.index)
				return
			if isinstance(expr, getattr(H, "HPlaceExpr", ())):
				bump(expr.base)
				for proj in expr.projections:
					if isinstance(proj, H.HPlaceIndex):
						walk_expr(proj.index)
				return
			if isinstance(expr, H.HArrayLiteral):
				for elem in expr.elements:
					walk_expr(elem)
				return
			if isinstance(expr, H.HFString):
				for hole in expr.holes:
					walk_expr(hole.expr)
				return
			if isinstance(expr, H.HLambda):
				for param in expr.params:
					bump(param)
				for cap in expr.explicit_captures or []:
					bump(cap)
				if expr.body_expr is not None:
					walk_expr(expr.body_expr)
				if expr.body_block is not None:
					walk_block(expr.body_block)
				return
			if isinstance(expr, H.HTryExpr):
				walk_expr(expr.attempt)
				for arm in expr.arms:
					walk_block(arm.block)
					if arm.result is not None:
						walk_expr(arm.result)
				return
			if hasattr(H, "HUnsafeExpr") and isinstance(expr, getattr(H, "HUnsafeExpr")):
				walk_block(expr.body)
				walk_expr(expr.result)
				return
			if isinstance(expr, H.HMatchExpr):
				walk_expr(expr.scrutinee)
				for arm in expr.arms:
					# Include match-arm binder IDs in the max_id scan so
					# the type-checker's own `_alloc_local_id()`
					# counter starts above any lower-time-allocated arm
					# binder ID.  Without this, subsequent type-checker
					# allocations for temps (`__tmp_borrow*` from
					# `borrow_materialize`, etc.) collide with the
					# persistent arm binder IDs and the type-checker
					# overwrites `binding_types[bid]` for those IDs
					# with stale types — observable downstream at
					# `hir_to_mir.py:11351` as
					# `TypeKind.SCALAR for <bid>` where a struct was
					# expected.
					for _abid in getattr(arm, "binder_ids", []) or []:
						if isinstance(_abid, int) and _abid > max_id:
							max_id = _abid
					walk_block(arm.block)
					if arm.result is not None:
						walk_expr(arm.result)
				return

		def walk_stmt(stmt: H.HStmt) -> None:
			bump(stmt)
			if isinstance(stmt, H.HLocalConst):
				return  # literal initializer, no expressions to walk
			if isinstance(stmt, H.HLet):
				walk_expr(stmt.value)
				return
			if isinstance(stmt, H.HAssign):
				walk_expr(stmt.target)
				walk_expr(stmt.value)
				return
			if hasattr(H, "HAugAssign") and isinstance(stmt, getattr(H, "HAugAssign")):
				walk_expr(stmt.target)
				walk_expr(stmt.value)
				return
			if isinstance(stmt, H.HExprStmt):
				walk_expr(stmt.expr)
				return
			if isinstance(stmt, H.HReturn):
				if stmt.value is not None:
					walk_expr(stmt.value)
				return
			if isinstance(stmt, H.HIf):
				walk_expr(stmt.cond)
				walk_block(stmt.then_block)
				if stmt.else_block is not None:
					walk_block(stmt.else_block)
				return
			if isinstance(stmt, H.HLoop):
				walk_block(stmt.body)
				return
			if isinstance(stmt, H.HBlock):
				walk_block(stmt)
				return
			if hasattr(H, "HUnsafeBlock") and isinstance(stmt, getattr(H, "HUnsafeBlock")):
				walk_block(stmt.block)
				return
			if isinstance(stmt, H.HTry):
				walk_block(stmt.body)
				for arm in stmt.catches:
					walk_block(arm.block)
				return
			if isinstance(stmt, H.HThrow):
				walk_expr(stmt.value)
				return

		def walk_block(block: H.HBlock) -> None:
			for stmt in block.statements:
				walk_stmt(stmt)

		walk_block(body)
		# The walk above follows the statement and expression forms it names
		# and no others (`assert` is not among them).  This one visits every
		# node, so the counter starts above EVERY id the body carries: a
		# fresh id must never be one that is already in the HIR.
		for obj in iter_hir_walk(body):
			bump(obj)
			arm_id = getattr(obj, "binder_id", None)
			if isinstance(arm_id, int) and arm_id > max_id:
				max_id = arm_id
			if isinstance(obj, H.HMatchArm):
				for arm_binder_id in obj.binder_ids:
					if isinstance(arm_binder_id, int) and arm_binder_id > max_id:
						max_id = arm_binder_id
		self._next_binding_id = max_id + 1

	def _format_ctor_signature_list(
		self,
		*,
		schema: VariantSchema,
		instance: VariantInstance | None,
		current_module: str | None,
	) -> list[str]:
		"""
		Return a stable, user-facing list of constructor “signatures”.

		Pinned formatting rules (MVP):
		- Sort by constructor name, then arity.
		- Render as: `CtorName(arg1, arg2)` with no extra spaces.
		- If a payload type is unknown/unrenderable, show `_`.

		When `instance` is available we prefer concrete field types; otherwise we
		fall back to schema generic expressions (`T`, `Array<T>`, etc.).
		"""

		def _render_generic(g: GenericTypeExpr) -> str:
			if g.param_index is not None:
				idx = int(g.param_index)
				if 0 <= idx < len(schema.type_params):
					return schema.type_params[idx]
				return "_"
			name = g.name
			args = list(g.args or [])
			if not args:
				return name
			return f"{name}<{', '.join(_render_generic(a) for a in args)}>"

		arms = sorted(schema.arms, key=lambda a: (a.name, len(a.fields)))
		out: list[str] = []
		for arm in arms:
			field_parts: list[str] = []
			if instance is not None:
				inst_arm = instance.arms_by_name.get(arm.name)
				if inst_arm is not None:
					for ft in inst_arm.field_types:
						field_parts.append(self._pretty_type_name(ft, current_module=current_module))
			if not field_parts:
				for f in arm.fields:
					field_parts.append(_render_generic(f.type_expr))
			out.append(f"`{arm.name}({', '.join(field_parts)})`")
		return out

	def validate_no_recursive_value_types(self, *, diagnostics: list[Diagnostic]) -> None:
		"""Reject struct/variant declarations whose field-type transitive closure
		forms a cycle in which every edge is by-value (no `Arc`/`Array`/`&`/etc.
		indirection).

		Closes `issues/recursive-value-struct-accepted/`.

		Algorithm (kind-based, no name allowlist):

		1. For each STRUCT instance and each VARIANT instance in the type table,
		   build a directed by-value edge set. An edge `A → B` exists when `B`
		   is a STRUCT or VARIANT type id reachable from one of `A`'s field
		   types (struct field, or variant arm payload field) without crossing
		   an indirection-bearing kind: REF, RAW_PTR, ARRAY, FUNCTION, INTERFACE.
		2. Run Tarjan SCC on the resulting graph.
		3. Any SCC of size > 1, OR a single-node SCC with a self-loop, is a
		   recursive value-type cycle. Emit one diagnostic per offending type
		   in each cycle, naming the cycle members and suggesting an
		   indirection wrapper. The primary suggestion is `Arc<...>`; when
		   the offending field is `Optional<Self>`, the suggestion preserves
		   the user's `Optional` wrapper as `Optional<Arc<Self>>`.
		"""
		table = self.type_table
		if table is None:
			return

		_INDIRECTION_KINDS = {
			TypeKind.REF,
			TypeKind.RAW_PTR,
			TypeKind.ARRAY,
			TypeKind.FUNCTION,
			TypeKind.INTERFACE,
		}

		def _resolve_forward(tid: int) -> int:
			# Resolve FORWARD_NOMINAL to its concrete struct/variant tid if
			# the table has one registered for the same (module_id, name).
			seen: set[int] = set()
			cur = tid
			while cur not in seen:
				seen.add(cur)
				td = table.get(cur)
				if td.kind is not TypeKind.FORWARD_NOMINAL:
					return cur
				mod = getattr(td, "module_id", None)
				name = td.name
				nominal = (
					table.get_nominal(kind=TypeKind.STRUCT, module_id=mod, name=name)
					or table.get_nominal(kind=TypeKind.VARIANT, module_id=mod, name=name)
				)
				if nominal is None or nominal == cur:
					return cur
				cur = nominal
			return cur

		def _by_value_children(field_type_ids: list[int]) -> set[int]:
			"""For each field type id, classify and collect by-value
			STRUCT/VARIANT children (with FORWARD_NOMINAL resolved)."""
			out: set[int] = set()
			for ft in field_type_ids:
				if ft is None:
					continue
				resolved = _resolve_forward(ft)
				td = table.get(resolved)
				if td.kind in _INDIRECTION_KINDS:
					continue
				if td.kind is TypeKind.STRUCT or td.kind is TypeKind.VARIANT:
					out.add(int(resolved))
			return out

		# Build the by-value graph for every STRUCT/VARIANT instance.
		edges: dict[int, set[int]] = {}
		nodes: set[int] = set()

		for tid, inst in (getattr(table, "struct_instances", {}) or {}).items():
			node_id = int(tid)
			nodes.add(node_id)
			edges[node_id] = _by_value_children(list(getattr(inst, "field_types", []) or []))

		for tid, inst in (getattr(table, "variant_instances", {}) or {}).items():
			node_id = int(tid)
			nodes.add(node_id)
			arms_field_types: list[int] = []
			for arm in getattr(inst, "arms", []) or []:
				arms_field_types.extend(getattr(arm, "field_types", []) or [])
			edges[node_id] = _by_value_children(arms_field_types)

		if not nodes:
			return

		# Iterative Tarjan SCC. Avoids Python recursion on deep type graphs.
		index_of: dict[int, int] = {}
		lowlink: dict[int, int] = {}
		on_stack: set[int] = set()
		scc_stack: list[int] = []
		sccs: list[list[int]] = []
		next_index = 0

		# Each work-stack entry is (node, child_iter_state). State is the
		# index into the children list at which to resume the post-loop body.
		def _strongconnect(start: int) -> None:
			nonlocal next_index
			work: list[tuple[int, int]] = [(start, 0)]
			# Pre-visit setup for the root node.
			index_of[start] = next_index
			lowlink[start] = next_index
			next_index += 1
			scc_stack.append(start)
			on_stack.add(start)
			while work:
				v, idx = work[-1]
				children = sorted(edges.get(v, ()))
				if idx < len(children):
					work[-1] = (v, idx + 1)
					w = children[idx]
					if w not in index_of:
						index_of[w] = next_index
						lowlink[w] = next_index
						next_index += 1
						scc_stack.append(w)
						on_stack.add(w)
						work.append((w, 0))
					elif w in on_stack:
						if index_of[w] < lowlink[v]:
							lowlink[v] = index_of[w]
					continue
				# All children of v processed. If v is an SCC root, pop the SCC.
				if lowlink[v] == index_of[v]:
					component: list[int] = []
					while True:
						w = scc_stack.pop()
						on_stack.discard(w)
						component.append(w)
						if w == v:
							break
					sccs.append(component)
				work.pop()
				if work:
					parent = work[-1][0]
					if lowlink[v] < lowlink[parent]:
						lowlink[parent] = lowlink[v]

		for n in sorted(nodes):
			if n not in index_of:
				_strongconnect(n)

		# A cycle is any SCC with size > 1, OR a single-node SCC with a self-loop.
		cycles: list[list[int]] = []
		for scc in sccs:
			if len(scc) > 1:
				cycles.append(sorted(scc))
				continue
			only = scc[0]
			if only in edges.get(only, set()):
				cycles.append([only])

		if not cycles:
			return

		# Build user-facing names and emit diagnostics.
		def _type_name(tid: int) -> str:
			td = table.get(tid)
			mod = getattr(td, "module_id", None)
			name = getattr(td, "name", None) or "<anonymous>"
			if mod:
				return f"{mod}::{name}"
			return name

		def _suggest_indirection(field_decl_type_expr: object | None, self_type_name: str) -> str:
			"""Return the suggested replacement for an offending field type.

			The primary suggestion is `Box<Self>` — the unique-ownership,
			value-semantic heap indirection (`core.Box`), which is the natural
			fix for breaking a value-type layout cycle.  (`Arc<Self>` is the
			shared-ownership alternative when aliasing is wanted.)

			- If the field type is `Optional<...Self...>`, suggest
			  `Optional<Box<Self>>` (preserving the user's wrapper).
			- Otherwise the primary suggestion is `Box<Self>`.
			"""
			if field_decl_type_expr is not None:
				expr_name = getattr(field_decl_type_expr, "name", None)
				if expr_name == "Optional":
					return f"Optional<Box<{self_type_name}>>"
			return f"Box<{self_type_name}>"

		def _offending_field_for(tid: int, cycle_set: set[int]) -> tuple[str | None, object | None, object | None]:
			"""Return (field_name, type_expr, decl_loc) for the field on `tid`
			that creates a by-value edge into `cycle_set`.

			- field_name and type_expr are used for the diagnostic message and
			  suggestion shape (e.g. preserving an Optional<...> wrapper).
			- decl_loc is the source loc of the *containing* struct/variant
			  declaration; the schema layer does not retain field-local locs,
			  so the diagnostic anchors at the declaration that holds the
			  offending field.
			"""
			td = table.get(tid)
			if td.kind is TypeKind.STRUCT:
				schema = (getattr(table, "struct_bases", {}) or {}).get(tid)
				inst = (getattr(table, "struct_instances", {}) or {}).get(tid)
				if schema is None or inst is None:
					return (None, None, None)
				field_names = list(getattr(inst, "field_names", []) or [])
				field_types = list(getattr(inst, "field_types", []) or [])
				for fname, fty in zip(field_names, field_types):
					resolved = _resolve_forward(fty)
					if int(resolved) in cycle_set:
						type_expr: object | None = None
						for fs in getattr(schema, "fields", []) or []:
							if fs.name == fname:
								type_expr = fs.type_expr
								break
						return (fname, type_expr, getattr(schema, "decl_loc", None))
				return (None, None, getattr(schema, "decl_loc", None))
			if td.kind is TypeKind.VARIANT:
				schema = (getattr(table, "variant_schemas", {}) or {}).get(tid)
				inst = (getattr(table, "variant_instances", {}) or {}).get(tid)
				if schema is None or inst is None:
					return (None, None, None)
				for arm_inst in getattr(inst, "arms", []) or []:
					for fname, fty in zip(getattr(arm_inst, "field_names", []) or [], getattr(arm_inst, "field_types", []) or []):
						resolved = _resolve_forward(fty)
						if int(resolved) in cycle_set:
							qualified = f"{arm_inst.name}.{fname}"
							type_expr2: object | None = None
							for arm_s in getattr(schema, "arms", []) or []:
								if arm_s.name == arm_inst.name:
									for fs2 in arm_s.fields:
										if fs2.name == fname:
											type_expr2 = fs2.type_expr
											break
									break
							return (qualified, type_expr2, getattr(schema, "decl_loc", None))
				return (None, None, getattr(schema, "decl_loc", None))
			return (None, None, None)

		def _is_toolchain_type(tid: int) -> bool:
			"""User diagnostics should anchor at user-defined types, not at
			toolchain-provided types like `lang.core::Optional` that the
			user merely *uses*. This predicate identifies cycle members
			that should be deprioritized for anchor selection.
			"""
			td = table.get(tid)
			mod = getattr(td, "module_id", None)
			if mod is None:
				return False
			return mod.startswith("lang.")

		# Emit one diagnostic per cycle. Anchor selection rules:
		#   1. Prefer user-defined types (module_id not under `lang.*`).
		#   2. Within that preference class, pick the lex-smallest type
		#      name for determinism.
		# This keeps diagnostics pointing at the user's declaration even
		# when the cycle physically includes a toolchain type like
		# `lang.core::Optional` that the user only used as a wrapper.
		for cycle in cycles:
			cycle_set = set(cycle)
			user_members = [c for c in cycle if not _is_toolchain_type(c)]
			candidates = user_members if user_members else list(cycle)
			anchor_tid = min(candidates, key=_type_name)
			anchor_name = _type_name(anchor_tid)
			offending_field_name, offending_type_expr, anchor_decl_loc = _offending_field_for(anchor_tid, cycle_set)
			suggestion = _suggest_indirection(offending_type_expr, anchor_name)
			field_phrase = (
				f" through field '{offending_field_name}'"
				if offending_field_name is not None
				else ""
			)
			suggestion_phrase = (
				f"; suggestion: wrap the offending field in `{suggestion}`"
			)
			# Build the cycle path starting at the anchor for stable display.
			anchor_idx = cycle.index(anchor_tid) if anchor_tid in cycle else 0
			rotated = cycle[anchor_idx:] + cycle[:anchor_idx]
			cycle_names = " → ".join(_type_name(c) for c in rotated)
			if len(cycle) > 1:
				message = (
					f"recursive value type: '{anchor_name}' participates in a "
					f"by-value cycle ({cycle_names} → {anchor_name})"
					f"{field_phrase}; every cycle must contain at least one "
					f"indirection (Box, Arc, &, Array, RawPtr)"
					f"{suggestion_phrase}"
				)
			else:
				message = (
					f"recursive value type: '{anchor_name}' is infinitely recursive"
					f"{field_phrase}; the field must contain at least one "
					f"indirection (Box, Arc, &, Array, RawPtr)"
					f"{suggestion_phrase}"
				)
			# Anchor the diagnostic at the containing struct/variant
			# declaration loc. The schema layer does not retain field-local
			# locs, so the message names the field but the span points at
			# the declaration line.
			diag_span = Span.from_loc(anchor_decl_loc) if anchor_decl_loc is not None else Span()
			diagnostics.append(
				_tc_diag(
					message=message,
					code="E_RECURSIVE_VALUE_TYPE",
					severity="error",
					span=diag_span,
				)
			)

	def validate_interface_schemas(self, *, diagnostics: list[Diagnostic]) -> None:
		def _fixed_width_allowed(module_name: str | None) -> bool:
			if module_name is None:
				return False
			return module_name.startswith("lang.abi.") or module_name.startswith("std.")

		def _scan_generic(expr: object, *, module_name: str | None, span: Span | None) -> None:
			if not isinstance(expr, GenericTypeExpr):
				return
			if expr.name == "Self":
				return
			if expr.param_index is not None:
				return
			if expr.name in FIXED_WIDTH_TYPE_NAMES and not _fixed_width_allowed(module_name):
				diagnostics.append(
					_tc_diag(
						message=f"fixed-width type '{expr.name}' is reserved in v1; use Int/Uint/Float or Byte",
						code="E_FIXED_WIDTH_RESERVED",
						severity="error",
						span=span or Span(),
					)
				)
			for arg in expr.args:
				_scan_generic(arg, module_name=module_name, span=span)

		for _base_id, schema in (getattr(self.type_table, "interface_bases", {}) or {}).items():
			module_id = schema.module_id
			methods = list(getattr(schema, "methods", []) or [])
			for method in methods:
				seen_params: set[str] = set()
				for param in method.params:
					if param.name in seen_params:
						diagnostics.append(
							_tc_diag(
								message=f"duplicate parameter '{param.name}' in interface method '{method.name}'",
								code="E_DUPLICATE_PARAM",
								severity="error",
								span=None,
							)
						)
						continue
					seen_params.add(param.name)
					if param.name == "self":
						if not isinstance(param.type_expr, GenericTypeExpr) or param.type_expr.name not in {"&", "&mut"}:
							diagnostics.append(
								_tc_diag(
									message=f"interface method '{method.name}' must take self by reference",
									severity="error",
									span=None,
								)
							)
						elif not param.type_expr.args or param.type_expr.args[0].name != "Self":
							diagnostics.append(
								_tc_diag(
									message=f"interface method '{method.name}' must use '&Self' or '&mut Self' for self",
									severity="error",
									span=None,
								)
							)
					else:
						if isinstance(param.type_expr, GenericTypeExpr) and param.type_expr.name == "Self":
							diagnostics.append(
								_tc_diag(
									message=f"interface method '{method.name}' parameter '{param.name}' cannot use Self",
									severity="error",
									span=None,
								)
							)
					_scan_generic(param.type_expr, module_name=module_id, span=None)
				_scan_generic(method.return_type, module_name=module_id, span=None)
				if isinstance(method.return_type, GenericTypeExpr) and method.return_type.name == "Self":
					diagnostics.append(
						_tc_diag(
							message=f"interface method '{method.name}' return type cannot be Self in v1",
							severity="error",
							span=None,
						)
					)

				total_params = len(schema.type_params) + len(method.type_params)
				if total_params:
					owner = FunctionId(
						module="lang.__internal",
						name=f"__interface_{schema.module_id}::{schema.name}::{method.name}",
						ordinal=0,
					)
					type_args = [
						self.type_table.ensure_typevar(TypeParamId(owner=owner, index=i))
						for i in range(total_params)
					]
				else:
					type_args = []

				for param in method.params:
					if param.name == "self":
						continue
					ty = self.type_table._eval_generic_type_expr(param.type_expr, type_args, module_id=schema.module_id)
					if self.type_table.get(ty).kind is TypeKind.UNKNOWN:
						diagnostics.append(
							_tc_diag(
								message=f"unknown type in interface method '{method.name}' parameter '{param.name}'",
								code="E_TYPE_UNKNOWN",
								severity="error",
								span=None,
							)
						)
				# Phase 1 v3 of terminal-`throws`: bare-terminal interface
				# methods (`fn f() throws`) carry `return_type=None` on the
				# schema. They have no return type to validate; skip the
				# return-type kind check. Phase 2 will introduce a separate
				# terminal-form validation.
				if not getattr(method, "declared_terminal_throws", False) and method.return_type is not None:
					ret_ty = self.type_table._eval_generic_type_expr(method.return_type, type_args, module_id=schema.module_id)
					if self.type_table.get(ret_ty).kind is TypeKind.UNKNOWN:
						diagnostics.append(
							_tc_diag(
								message=f"unknown return type in interface method '{method.name}'",
								code="E_TYPE_UNKNOWN",
								severity="error",
								span=None,
							)
						)
			parent_ids = list(getattr(schema, "parent_base_ids", []) or [])
			if len(parent_ids) != len(set(parent_ids)):
				diagnostics.append(
					_tc_diag(
						message=f"interface '{schema.name}' has duplicate parent entries",
						severity="error",
						span=None,
					)
				)
			for pid in parent_ids:
				pdef = self.type_table.get(pid)
				if pdef.kind is not TypeKind.INTERFACE:
					diagnostics.append(
						_tc_diag(
							message=f"interface '{schema.name}' parent must be an interface type",
							severity="error",
							span=None,
						)
					)
			try:
				linear = self.type_table.interface_linearization(_base_id)
			except ValueError as err:
				diagnostics.append(
					_tc_diag(
						message=str(err),
						severity="error",
						span=None,
					)
				)
				continue
			seen_methods: dict[str, TypeId] = {}
			for owner_id in linear:
				owner_schema = self.type_table.interface_bases.get(owner_id)
				for m in list(getattr(owner_schema, "methods", []) or []):
					prev = seen_methods.get(m.name)
					if prev is None:
						seen_methods[m.name] = owner_id
						continue
					if prev != owner_id:
						diagnostics.append(
							_tc_diag(
								message=f"interface '{schema.name}' has duplicate method '{m.name}' across parents",
								severity="error",
								span=None,
							)
						)

	def _iface_rel_key(self, ty: TypeId) -> str:
		try:
			return self.type_table.type_key_string(ty)
		except Exception:
			return f"tid:{ty}"

	def _record_iface_impl_relation(self, impl: "ImplMeta", *, resolved_trait_ty: TypeId | None = None) -> None:
		"""Record one impl into the implements relation used by interface
		coercions (borrowed views + owned-upcast verification) and by
		`Arc.as_interface`, as an exact (iface_base, target_type_id) pair. A
		generic header is a rejected program and proves nothing, so it is
		never recorded."""
		if impl.trait_expr is None or impl.impl_type_params:
			return
		trait_ty = resolved_trait_ty
		if trait_ty is None:
			# Lazy world-seed path resolves for itself; the
			# validate_interface_impls path passes its already-resolved
			# tid (re-resolving here proved fragile in the
			# stubbed-compile context — the local generic instance
			# failed to resolve and the impl silently went unrecorded).
			try:
				trait_ty = resolve_opaque_type(impl.trait_expr, self.type_table, module_id=impl.def_module)
			except Exception:
				return
		inst = self.type_table.get_interface_instance(trait_ty)
		iface_base = inst.base_id if inst is not None else trait_ty
		if self.type_table.get(iface_base).kind is not TypeKind.INTERFACE:
			return
		if inst is not None and getattr(inst, "type_args", None):
			# Concrete impl of a GENERIC INTERFACE INSTANCE
			# (`implement Sink<Int> for Box`): key on the exact instance
			# so `&Box` widens to `&Sink<Int>` but NEVER to
			# `&Sink<String>` — collapsing to the base here would be a
			# cross-instance soundness hole.
			pair = (self._iface_rel_key(trait_ty), self._iface_rel_key(impl.target_type_id))
		else:
			pair = (self._iface_rel_key(iface_base), self._iface_rel_key(impl.target_type_id))
		self._iface_impl_pairs.add(pair)
		if getattr(impl, "require_expr", None) is not None:
			self._iface_conditional_impl_pairs.add(pair)

	def _ensure_iface_impl_relation(self) -> None:
		"""Lazily seed the implements relation from the semantic world's
		module exports. The CLI's main-flow checker never runs
		`validate_interface_impls` (that happens in the stubbed-compile
		instance), so without this its relation would be empty and every
		interface coercion would wrongly reject."""
		if self._iface_impl_relation_seeded:
			return
		self._iface_impl_relation_seeded = True
		exports = getattr(self.semantic_world, "module_exports", None)
		if isinstance(exports, dict):
			for exp in exports.values():
				if not isinstance(exp, dict):
					continue
				for impl in exp.get("impls", []) or []:
					if isinstance(impl, ImplMeta):
						self._record_iface_impl_relation(impl)
		# PACKAGE-loaded impls are NOT in `module_exports` (that map holds
		# source-parsed modules only) — they arrive as `external_impl_metas`
		# on the world (driftc CLI sets it after package loading). Without
		# this walk, `implement pkgA.Sink<Int> for Box` living in pkg B was
		# invisible to the relation and cross-package widening rejected
		# (the A/B/C topology pin).
		for impl in getattr(self.semantic_world, "external_impl_metas", None) or []:
			if isinstance(impl, ImplMeta):
				self._record_iface_impl_relation(impl)

	def generic_interface_impl_diagnostics(self, impls: Iterable[object], *, external: bool = False) -> list[Diagnostic]:
		"""Reject `implement<...> I for ...` when `I` is an interface: an
		interface value needs the vtable of one concrete implementation, and
		there is no applicability solver that could instantiate a family.
		One diagnostic per header, at the header. The interface is looked up
		by its declaration, so a header with a wrong interface arity (which
		does not resolve to a type) is still recognized. `external` impls come
		from packages: their span has no file, so the message names the module
		and package instead of blaming the consumer's source."""
		diags: list[Diagnostic] = []
		for impl in impls:
			if not isinstance(impl, ImplMeta) or not impl.impl_type_params or impl.trait_expr is None:
				continue
			if self.type_table.get_interface_base(module_id=getattr(impl.trait_expr, "module_id", None) or impl.def_module, name=impl.trait_expr.name) is None:
				continue
			message = f"`implement<{', '.join(impl.impl_type_params)}>` cannot implement interface '{impl.trait_expr.name}': an interface is implemented for one concrete type at a time (write `implement` without type parameters for each concrete type, or use a trait for a generic implementation)"
			span = impl.loc or Span()
			if external:
				package = (getattr(self.type_table, "module_packages", None) or {}).get(impl.def_module)
				where = f"module '{impl.def_module}'" + (f" of package '{package}'" if package else "") + (f", line {span.line}" if span.line is not None else "")
				message, span = f"in {where}: {message}", Span()
			diags.append(_tc_diag(message=message, code="E_GENERIC_INTERFACE_IMPL", severity="error", span=span))
		return diags

	def validate_interface_impls(
		self,
		impls: Sequence[ImplMeta],
		*,
		signatures_by_id: Mapping[FunctionId, FnSignature],
		diagnostics: list[Diagnostic],
	) -> None:
		diagnostics.extend(self.generic_interface_impl_diagnostics(impls))
		for impl in impls:
			if impl.trait_expr is None or impl.impl_type_params:
				continue  # inherent impl; generic trait impl; generic interface header (reported above)
			trait_type_id = resolve_opaque_type(impl.trait_expr, self.type_table, module_id=impl.def_module)
			interface_inst = self.type_table.get_interface_instance(trait_type_id)
			_rel_trait_ty = trait_type_id  # pre-rebase tid for the implements relation
			trait_td = self.type_table.get(trait_type_id)
			if trait_td.kind is not TypeKind.INTERFACE:
				if interface_inst is None:
					continue
				trait_type_id = interface_inst.base_id
				trait_td = self.type_table.get(trait_type_id)
				if trait_td.kind is not TypeKind.INTERFACE:
					continue
			# Record the implements relation for coercion checking
			# (borrowed views + owned-upcast verification) BEFORE the
			# schema gate: generic-INSTANCE trait tids have no entry in
			# `interface_bases` (keyed by base), so the `schema is None`
			# continue below would skip them and the relation would be
			# missing in this checker (the widen-then-reject split the
			# 0.33.77 research traced).
			self._record_iface_impl_relation(impl, resolved_trait_ty=_rel_trait_ty)
			schema = self.type_table.interface_bases.get(trait_type_id)
			if schema is None:
				continue
			interface_type_args = list(getattr(interface_inst, "type_args", []) or [])
			try:
				linear = self.type_table.interface_linearization(trait_type_id)
			except Exception:
				linear = [trait_type_id]
			inst_map: dict[TypeId, TypeId] = {}
			try:
				inst_map = self.type_table.interface_instance_view_map(trait_type_id)
			except Exception:
				inst_map = {}
			method_schemas: dict[str, tuple[TypeId, InterfaceMethodSchema]] = {}
			for owner_id in linear:
				owner_schema = self.type_table.interface_bases.get(owner_id)
				for m in list(getattr(owner_schema, "methods", []) or []):
					method_schemas.setdefault(m.name, (owner_id, m))
			impl_method_names = {m.name for m in impl.methods}
			for method_name in method_schemas:
				if method_name not in impl_method_names:
					diagnostics.append(
						_tc_diag(
							message=f"interface impl for '{schema.name}' missing method '{method_name}'",
							code="E_INTERFACE_METHOD_MISSING",
							severity="error",
							span=impl.loc or Span(),
						)
					)
			if schema.type_params and not interface_type_args:
				diagnostics.append(
					_tc_diag(
						message=f"interface impl for '{schema.name}' must specify type arguments",
						code="E_INTERFACE_IMPL_MISSING_TYPE_ARGS",
						severity="error",
						span=impl.loc or Span(),
					)
				)
				continue
			for method in impl.methods:
				method_owner = method_schemas.get(method.name)
				if method_owner is None:
					diagnostics.append(
						_tc_diag(
							message=f"method '{method.name}' not declared in interface '{schema.name}'",
							code="E_INTERFACE_METHOD_UNKNOWN",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)
					continue
				owner_id, method_schema = method_owner
				if method_schema.type_params:
					diagnostics.append(
						_tc_diag(
							message=f"interface method '{method.name}' type parameters are not supported in impls yet",
							code="E_INTERFACE_METHOD_TYPE_PARAMS_UNSUPPORTED",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)
					continue
				sig = signatures_by_id.get(method.fn_id)
				if sig is None or sig.param_type_ids is None:
					continue
				# Terminal-throws impls have return_type_id=None; allow that.
				if sig.return_type_id is None and not bool(getattr(sig, "declared_terminal_throws", False)):
					continue
				# Terminal-throws compatibility check (before return-type comparison).
				iface_terminal = bool(getattr(method_schema, "declared_terminal_throws", False))
				impl_terminal = bool(getattr(sig, "declared_terminal_throws", False))
				if iface_terminal != impl_terminal:
					if iface_terminal:
						_msg = (
							f"interface impl method '{method.name}' must use bare terminal "
							f"`throws` to match interface declaration (no return type allowed)"
						)
					else:
						_msg = (
							f"interface impl method '{method.name}' uses bare terminal "
							f"`throws` but interface declaration expects a return type"
						)
					diagnostics.append(
						_tc_diag(
							message=_msg,
							code="E_INTERFACE_METHOD_TERMINAL_THROWS_MISMATCH",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)
					continue
				if len(sig.param_type_ids) != len(method_schema.params):
					diagnostics.append(
						_tc_diag(
							message=f"interface method '{method.name}' parameter count does not match interface '{schema.name}'",
							code="E_INTERFACE_METHOD_PARAM_COUNT",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)
					continue
				type_args = list(interface_type_args)
				owner_inst_id = inst_map.get(owner_id)
				if owner_inst_id is not None:
					owner_inst = self.type_table.get_interface_instance(owner_inst_id)
					if owner_inst is not None:
						type_args = list(owner_inst.type_args)
				for idx, param in enumerate(method_schema.params):
					if param.name == "self":
						if sig.param_names and idx < len(sig.param_names) and sig.param_names[idx] != "self":
							diagnostics.append(
								_tc_diag(
									message=f"interface method '{method.name}' must use 'self' as the receiver parameter",
									code="E_INTERFACE_METHOD_SELF_NAME",
									severity="error",
									span=method.loc or impl.loc or Span(),
								)
							)
						continue
					expected = self.type_table._eval_generic_type_expr(
						param.type_expr,
						type_args,
						module_id=self.type_table.interface_bases.get(owner_id).module_id if self.type_table.interface_bases.get(owner_id) is not None else schema.module_id,
					)
					if expected != sig.param_type_ids[idx]:
						diagnostics.append(
							_tc_diag(
								message=(
									f"interface method '{method.name}' parameter '{param.name}' "
									f"expects {self._pretty_type_name(expected, current_module=schema.module_id)} "
									f"but got {self._pretty_type_name(sig.param_type_ids[idx], current_module=schema.module_id)}"
								),
								code="E_INTERFACE_METHOD_PARAM_MISMATCH",
								severity="error",
								span=method.loc or impl.loc or Span(),
							)
						)
				owner_schema = self.type_table.interface_bases.get(owner_id)
				owner_module = owner_schema.module_id if owner_schema is not None else schema.module_id
				# Terminal-throws compatibility: interface and impl must match
				# exactly, same as trait methods (Phase 3.5).
				iface_terminal = bool(getattr(method_schema, "declared_terminal_throws", False))
				impl_terminal = bool(getattr(sig, "declared_terminal_throws", False))
				if iface_terminal != impl_terminal:
					if iface_terminal:
						_msg = (
							f"interface impl method '{method.name}' must use bare terminal "
							f"`throws` to match interface declaration (no return type allowed)"
						)
					else:
						_msg = (
							f"interface impl method '{method.name}' uses bare terminal "
							f"`throws` but interface declaration expects a return type"
						)
					diagnostics.append(
						_tc_diag(
							message=_msg,
							code="E_INTERFACE_METHOD_TERMINAL_THROWS_MISMATCH",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)
					continue
				# Terminal-throws methods have no return type to compare.
				if iface_terminal:
					continue
				expected_ret = self.type_table._eval_generic_type_expr(
					method_schema.return_type,
					type_args,
					module_id=owner_module,
				)
				if expected_ret != sig.return_type_id:
					diagnostics.append(
						_tc_diag(
							message=(
								f"interface method '{method.name}' return type expects "
								f"{self._pretty_type_name(expected_ret, current_module=schema.module_id)} "
								f"but got {self._pretty_type_name(sig.return_type_id, current_module=schema.module_id)}"
							),
							code="E_INTERFACE_METHOD_RETURN_MISMATCH",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)

	def validate_trait_impls(
		self,
		impls: Sequence[ImplMeta],
		*,
		signatures_by_id: Mapping[FunctionId, FnSignature],
		trait_index: GlobalTraitIndex | None,
		diagnostics: list[Diagnostic],
	) -> None:
		def _dealias_zero_param_type(ty: TypeId, *, _seen: set[tuple[str | None, str]] | None = None) -> TypeId:
			seen = _seen if _seen is not None else set()
			td = self.type_table.get(ty)
			if td.kind is TypeKind.REF and td.param_types:
				inner = _dealias_zero_param_type(td.param_types[0], _seen=seen)
				return self.type_table.ensure_ref_mut(inner) if td.ref_mut else self.type_table.ensure_ref(inner)
			if td.kind is TypeKind.ARRAY and td.param_types:
				elem = _dealias_zero_param_type(td.param_types[0], _seen=seen)
				return self.type_table.new_array(elem)
			inst = self.type_table.get_struct_instance(ty)
			if inst is not None and inst.type_args:
				new_args = [_dealias_zero_param_type(arg, _seen=seen) for arg in inst.type_args]
				if any(self.type_table.has_typevar(arg) for arg in new_args):
					return self.type_table.ensure_struct_template(inst.base_id, new_args)
				return self.type_table.ensure_struct_instantiated(inst.base_id, new_args)
			vinst = self.type_table.get_variant_instance(ty)
			if vinst is not None and vinst.type_args:
				new_args = [_dealias_zero_param_type(arg, _seen=seen) for arg in vinst.type_args]
				if any(self.type_table.has_typevar(arg) for arg in new_args):
					return self.type_table.ensure_variant_template(vinst.base_id, new_args)
				return self.type_table.ensure_variant_instantiated(vinst.base_id, new_args)
			mod = td.module_id
			name = td.name
			alias_def = self.type_table.lookup_type_alias(module_id=mod, name=name)
			if alias_def is None:
				return ty
			alias_params, alias_target, _loc = alias_def
			if alias_params:
				return ty
			alias_key = (mod, name)
			if alias_key in seen:
				return ty
			resolved = resolve_opaque_type(alias_target, self.type_table, module_id=mod, type_params=None, allow_generic_base=True)
			return _dealias_zero_param_type(resolved, _seen=seen | {alias_key})

		# Collect the set of (module_id, name) pairs for types that have
		# an explicit `implement Copy for T` in the current compilation.
		# Struct fields whose type is a struct NOT in this set are
		# non-Copy — even if their internal layout is raw-pointer-only
		# (e.g. Arc wraps a RawBuffer of raw ptrs, but Arc itself is
		# Destructible and must not be bit-copied).
		_copy_declared: set[tuple[str | None, str]] = set()
		for _impl in impls:
			_tk = getattr(_impl, "trait_key", None)
			if _tk is None:
				continue
			if _is_core_copy_trait_key(_tk):
				_ttd = self.type_table.get(_impl.target_type_id)
				_copy_declared.add((_ttd.module_id, _ttd.name))

		# Compiler-known Copy types whose Copy semantics are not
		# expressible by the structural prover (refcount-backed values
		# behaving as O(1) bit-copyable at the source level).  These
		# are the only types allowed to declare `implement Copy` without
		# passing the field-level structural check.
		# Slice 7c-3 (ABI 14): `TypeKind.DIAGNOSTICVALUE` deleted —
		# `String` is the only remaining compiler-known Copy scalar.
		_COMPILER_KNOWN_COPY_KINDS: set[TypeKind] = set()
		_COMPILER_KNOWN_COPY_SCALARS = {"String"}

		def _is_compiler_known_copy(tid: TypeId) -> bool:
			td = self.type_table.get(tid)
			if td.kind in _COMPILER_KNOWN_COPY_KINDS:
				return True
			if td.kind is TypeKind.SCALAR and td.name in _COMPILER_KNOWN_COPY_SCALARS:
				return True
			return False

		def _is_structurally_copy(tid: TypeId, *, seen: set[TypeId], covered_tparams: frozenset[TypeParamId] = frozenset()) -> bool:
			td = self.type_table.get(tid)
			if _is_compiler_known_copy(tid):
				return True
			if td.kind is TypeKind.SCALAR:
				return td.name != "String"
			if td.kind in (TypeKind.REF, TypeKind.RAW_PTR, TypeKind.FUNCTION, TypeKind.VOID):
				return True
			if td.kind is TypeKind.TYPEVAR:
				# A TYPEVAR T is treated as Copy only when the enclosing
				# generic impl's `require T is Copy` clause covers it.
				# This is the single gate that lets generic Copy impls
				# pass the structural prover: no require clause → any T
				# in a stored field flips this to non-Copy and rejects
				# the impl, matching how concrete instantiations behave.
				return td.type_param_id is not None and td.type_param_id in covered_tparams
			if td.kind in (TypeKind.ARRAY, TypeKind.FNRESULT, TypeKind.ERROR, TypeKind.UNKNOWN, TypeKind.FORWARD_NOMINAL):
				return False
			if td.kind is TypeKind.INTERFACE:
				return False
			if tid in seen:
				return False
			seen.add(tid)
			try:
				if td.kind is TypeKind.STRUCT:
					# If this struct doesn't have its own Copy impl, it's
					# non-Copy — don't look through its field layout.
					if (td.module_id, td.name) not in _copy_declared:
						return False
					inst = self.type_table.get_struct_instance(tid)
					if inst is None:
						return False
					return all(_is_structurally_copy(fty, seen=seen, covered_tparams=covered_tparams) for fty in inst.field_types)
				if td.kind is TypeKind.VARIANT:
					inst = self.type_table.get_variant_instance(tid)
					if inst is None:
						return False
					for arm in inst.arms:
						for fty in arm.field_types:
							if not _is_structurally_copy(fty, seen=seen, covered_tparams=covered_tparams):
								return False
					return True
				return False
			finally:
				seen.discard(tid)

		_copy_validate_module_packages = getattr(self.type_table, "module_packages", None)
		_copy_validate_default_package = getattr(self.type_table, "package_id", None)

		def _collect_copy_covered_tparams(expr: object, *, default_module: str | None) -> frozenset[TypeParamId]:
			# Walk conjunctive `require` facts to find `T is Copy` clauses
			# whose trait resolves to std.core.Copy specifically.
			# Name-only matching would let a shadowing local `trait Copy`
			# in the impl's module satisfy a `require T is Copy` clause
			# on a `core.Copy` impl — unsound.  Resolving via
			# `trait_key_from_expr` anchors to the canonical trait key.
			# Disjunctions and negations don't give us an unconditional
			# Copy guarantee for any single subject, so ignore them.
			covered: set[TypeParamId] = set()
			def _walk(e: object) -> None:
				if isinstance(e, parser_ast.TraitIs):
					subj = e.subject
					if not isinstance(subj, TypeParamId):
						return
					key = trait_key_from_expr(
						e.trait,
						default_module=default_module,
						default_package=_copy_validate_default_package,
						module_packages=_copy_validate_module_packages,
					)
					if key is None:
						return
					if _is_core_copy_trait_key(key):
						covered.add(subj)
					return
				if isinstance(e, parser_ast.TraitAnd):
					_walk(e.left)
					_walk(e.right)
			if expr is not None:
				_walk(expr)
			return frozenset(covered)

		if trait_index is None:
			return
		for impl in impls:
			trait_key = getattr(impl, "trait_key", None)
			if trait_key is None:
				continue
			if _is_core_copy_trait_key(trait_key):
				# Generic Copy impls (e.g. `implement<T> Copy for
				# Optional<T> require T is Copy`) still go through the
				# structural prover — the prover treats TYPEVARs
				# covered by a `require T is Copy` clause as Copy, and
				# rejects any stored-field TYPEVAR not so covered.
				# Phantom generic structs (no stored T) pass with no
				# require clause.  Structs with wrappers that don't
				# propagate Copy-dep (RawPtr<T>, &T, fn ptrs) also
				# pass without require clauses.
				covered = _collect_copy_covered_tparams(
					getattr(impl, "require_expr", None),
					default_module=getattr(impl, "def_module", None),
				)
				if not _is_structurally_copy(impl.target_type_id, seen=set(), covered_tparams=covered):
					diagnostics.append(
						_tc_diag(
							message="core.Copy impl target must be structurally Copy in v1",
							code="E_COPY_IMPL_NONCOPY_TARGET",
							severity="error",
							span=impl.loc or Span(),
						)
					)
			trait_def = trait_index.traits_by_id.get(trait_key)
			if trait_def is None:
				continue
			trait_module_for_types = getattr(trait_key, "module", None) or getattr(trait_def, "module_id", None) or impl.def_module
			method_sigs = {m.name: m for m in list(getattr(trait_def, "methods", []) or [])}
			for method in impl.methods:
				trait_method = method_sigs.get(method.name)
				if trait_method is None:
					continue
				sig = signatures_by_id.get(method.fn_id)
				if sig is None or sig.param_type_ids is None:
					continue
				# Terminal-throws impls have return_type_id=None; allow that.
				if sig.return_type_id is None and not bool(getattr(sig, "declared_terminal_throws", False)):
					continue
				type_params: dict[str, TypeId] = {"Self": impl.target_type_id}
				trait_param_names = list(getattr(trait_def, "type_params", []) or [])
				trait_args = list(getattr(impl, "trait_args", []) or [])
				for idx, tp_name in enumerate(trait_param_names):
					if idx < len(trait_args):
						type_params[tp_name] = trait_args[idx]
				def _resolve_trait_method_type(raw_expr: object) -> TypeId:
					expr_mod = getattr(raw_expr, "module_id", None)
					expr_alias = getattr(raw_expr, "module_alias", None)
					resolve_mod = expr_mod
					if resolve_mod is None and isinstance(expr_alias, str) and expr_alias:
						resolve_mod = expr_alias
					if resolve_mod is None:
						resolve_mod = trait_module_for_types
					return resolve_opaque_type(
						raw_expr,
						self.type_table,
						module_id=resolve_mod,
						type_params=type_params,
					)
				expected_params: list[TypeId] = []
				for p in list(getattr(trait_method, "params", []) or []):
					expected_params.append(_resolve_trait_method_type(p.type_expr))
				expected_ret = _resolve_trait_method_type(getattr(trait_method, "return_type", None))
				if len(expected_params) != len(sig.param_type_ids):
					diagnostics.append(
						_tc_diag(
							message=(
								f"trait impl method '{method.name}' parameter count does not match trait "
								f"'{getattr(trait_key, 'module', None)}.{getattr(trait_key, 'name', None)}'"
							),
							code="E_TRAIT_METHOD_PARAM_COUNT",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)
					continue
				param_mismatch = False
				for idx, (want, have) in enumerate(zip(expected_params, sig.param_type_ids)):
					want_cmp = _dealias_zero_param_type(want)
					have_cmp = _dealias_zero_param_type(have)
					if want_cmp != have_cmp:
						param_mismatch = True
						diagnostics.append(
							_tc_diag(
								message=(
									f"trait impl method '{method.name}' parameter {idx + 1} expects "
									f"{self._pretty_type_name(want, current_module=impl.def_module)} but got "
									f"{self._pretty_type_name(have, current_module=impl.def_module)}"
								),
								code="E_TRAIT_METHOD_PARAM_MISMATCH",
								severity="error",
								span=method.loc or impl.loc or Span(),
							)
						)
						break
				if param_mismatch:
					continue
				# Phase 3.5: terminal-throws compatibility check runs before
				# the return type comparison. A terminal-throws mismatch (one
				# side bare `throws`, the other `-> T`) produces a more specific
				# diagnostic than the generic return-type mismatch, and the
				# return-type difference is a consequence of the terminal shape
				# difference. Check first, continue on mismatch.
				trait_terminal = bool(getattr(trait_method, "declared_terminal_throws", False))
				impl_terminal = bool(getattr(sig, "declared_terminal_throws", False))
				if trait_terminal != impl_terminal:
					if trait_terminal:
						_msg = (
							f"trait impl method '{method.name}' must use bare terminal "
							f"`throws` to match trait declaration (no return type allowed)"
						)
					else:
						_msg = (
							f"trait impl method '{method.name}' uses bare terminal "
							f"`throws` but trait declaration expects a return type"
						)
					diagnostics.append(
						_tc_diag(
							message=_msg,
							code="E_TRAIT_METHOD_TERMINAL_THROWS_MISMATCH",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)
					continue
				# Both sides agree on terminal shape — if both are terminal
				# throws, there is no return type to compare; skip straight
				# to nothrow/throws checking.
				if trait_terminal:
					continue
				expected_ret_cmp = _dealias_zero_param_type(expected_ret)
				actual_ret_cmp = _dealias_zero_param_type(sig.return_type_id)
				if expected_ret_cmp != actual_ret_cmp:
					diagnostics.append(
						_tc_diag(
							message=(
								f"trait impl method '{method.name}' return type expects "
								f"{self._pretty_type_name(expected_ret, current_module=impl.def_module)} but got "
								f"{self._pretty_type_name(sig.return_type_id, current_module=impl.def_module)}"
							),
							code="E_TRAIT_METHOD_RETURN_MISMATCH",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)
					continue
				declared_nothrow = bool(getattr(trait_method, "declared_nothrow", False))
				declared_throws = bool(getattr(trait_method, "declared_throws", False))
				actual_can_throw = bool(getattr(sig, "declared_can_throw", False))
				# Trait impl methods inherit trait nothrow when omitted in source:
				# omitted marker => declared_can_throw defaults True, declared_throws=False.
				# Preserve explicit `throws` mismatch reporting by only inheriting on omitted throws.
				if declared_nothrow and not declared_throws and actual_can_throw and not bool(getattr(sig, "declared_throws", False)):
					actual_can_throw = False
				# Compatibility rule:
				# - Trait `nothrow` methods require non-throwing impl methods.
				# - Throw-capable trait methods may be implemented by either
				#   throw-capable or nothrow impl methods.
				if declared_nothrow and not declared_throws and actual_can_throw:
					diagnostics.append(
						_tc_diag(
							message=(
								f"trait impl method '{method.name}' throw behavior does not match trait declaration"
							),
							code="E_TRAIT_METHOD_THROW_MISMATCH",
							severity="error",
							span=method.loc or impl.loc or Span(),
						)
					)

	def check_function(
		self,
		fn_id: FunctionId,
		body: H.HBlock,
		param_types: Mapping[str, TypeId] | None = None,
		param_mutable: Mapping[str, bool] | None = None,
		return_type: TypeId | None = None,
		preseed_type_params: Mapping[str, TypeId] | None = None,
		preseed_binding_types: Mapping[int, TypeId] | None = None,
		preseed_binding_names: Mapping[int, str] | None = None,
		preseed_binding_mutable: Mapping[int, bool] | None = None,
		preseed_binding_place_kind: Mapping[int, PlaceKind] | None = None,
		preseed_scope_env: Mapping[str, TypeId] | None = None,
		preseed_scope_bindings: Mapping[str, int] | None = None,
		signatures_by_id: Mapping[FunctionId, FnSignature] | None = None,
		function_keys_by_fn_id: Mapping[FunctionId, FunctionKey] | None = None,
		callable_registry: CallableRegistry | None = None,
		impl_index: GlobalImplIndex | None = None,
		trait_index: GlobalTraitIndex | None = None,
		trait_impl_index: GlobalTraitImplIndex | None = None,
		trait_scope_by_module: Mapping[str, list[TraitKey]] | None = None,
		trait_key_for_id: Callable[[int], TraitKey | None] | None = None,
		linked_world: LinkedWorld | None = None,
		require_env: RequireEnv | None = None,
		visible_modules: Optional[Tuple[ModuleId, ...]] = None,
		current_module: ModuleId = 0,
		visibility_provenance: Mapping[ModuleId, tuple[str, ...]] | None = None,
		visibility_imports: set[str] | None = None,
		preseed_explicit_capture_kinds: Mapping[int, str] | None = None,
	) -> TypeCheckResult:
		# Best-effort current module id in canonical string form.
		#
		# This is required for correct module-scoped nominal type resolution
		# (e.g., `Point(...)` inside module `a.geom` must refer to `a.geom:Point`
		# even if another module also defines `Point`).
		current_module_name: str | None = None
		current_module_name = fn_id.module or "main"
		# Typed-catch binders are FUNCTION-scoped: binding ids are reset per
		# function (see `_next_binding_id` reset below), so an accumulating
		# dict would let one function's catch binder id collide with an
		# unrelated binding in the next, falsely tagging it as catch-provenance
		# (which previously cascaded false constructor mismatches into stdlib).
		# Reset at entry so `self._typed_catch_binders` only ever holds the
		# current function's binders.
		self._typed_catch_binders = {}
		sig = signatures_by_id.get(fn_id) if signatures_by_id is not None else None
		if isinstance(signatures_by_id, ChainMap):
			derived_sig = signatures_by_id.maps[0].get(fn_id)
			base_sig = signatures_by_id.maps[1].get(fn_id)
			if derived_sig is not None:
				sig = derived_sig
			elif base_sig is not None:
				sig = base_sig
		fn_sig = sig

		def _fixed_width_allowed(module_name: str | None) -> bool:
			if module_name is None:
				return False
			return module_name.startswith("lang.abi.") or module_name.startswith("std.")

		def _reject_fixed_width_type_expr(raw: object, module_name: str | None, span: Span | None) -> bool:
			# Return True if a fixed-width type was rejected.
			if raw is None:
				return False
			name = None
			args = None
			if hasattr(raw, "name") and hasattr(raw, "args"):
				name = getattr(raw, "name", None)
				args = getattr(raw, "args", None)
			elif isinstance(raw, str):
				name = raw
				args = None
			if name in FIXED_WIDTH_TYPE_NAMES and not _fixed_width_allowed(module_name):
				diagnostics.append(
					_tc_diag(
						message=f"fixed-width type '{name}' is reserved in v1; use Int/Uint/Float or Byte",
						code="E_FIXED_WIDTH_RESERVED",
						severity="error",
						span=span or Span(),
					)
				)
				return True
			if args:
				for arg in list(args):
					if _reject_fixed_width_type_expr(arg, module_name, span):
						return True
			return False
		visibility_provenance = visibility_provenance or {}
		visibility_imports = visibility_imports if visibility_imports is not None else None
		self._seed_binding_id_counter(body)
		if preseed_binding_types:
			max_preseed = max(preseed_binding_types)
			if self._next_binding_id <= max_preseed:
				self._next_binding_id = max_preseed + 1
		# The parameters' DECLARED binding ids: the map the caller supplies,
		# else the one stage 1 recorded on the function's block.  They are
		# RESERVED here, before any fresh id is allocated: a parameter that the
		# body never reads has no `HVar` for `_seed_binding_id_counter` to see,
		# so a fresh id for a catch binder or a temporary could otherwise be
		# the parameter's own.  Two bindings with one id share every side
		# table, and MIR lowering gives them one slot.
		declared_param_ids: Mapping[str, int] | None = preseed_scope_bindings if preseed_scope_bindings else getattr(body, "param_binding_ids", None)
		for reserved_ids in (preseed_scope_bindings, declared_param_ids):
			for reserved in (reserved_ids or {}).values():
				if isinstance(reserved, int) and self._next_binding_id <= reserved:
					self._next_binding_id = reserved + 1
		if callable_registry is not None:
			# Fill ONLY missing callsite ids; trust the unique ids already
			# assigned upstream (parse / normalize via assign_callsite_ids +
			# validate_callsite_ids).  Previously this blanket-renumbered every
			# call (H.assign_callsite_ids), which silently renumbered any
			# duplicate ids away — masking upstream uniqueness failures.  With
			# fill-missing, a duplicate that survives to the side-table recorder
			# (_record_call_info) is surfaced as a hard invariant failure instead
			# of being repaired in place.  For real bodies (already dense+unique)
			# this is a no-op; freshly-synthesized nodes still get ids allocated
			# above the high-water mark.
			#
			# Called UNCONDITIONALLY (not gated by a hand-rolled "has any call"
			# scan): `assign_missing_callsite_ids` walks the body with the
			# canonical `iter_hir_walk`, so it covers calls in every position —
			# including nested-block statement children that the previous
			# `_scan_*` gate did not descend into.  A gate built on that
			# incomplete walker could report "no calls" for a body whose calls
			# all live in nested blocks, skip the fill, and let a synthesized
			# generic call reach `record_instantiation` with `callsite_id=None`
			# (losing the monomorphization request).  The full-walk fill is
			# itself a no-op when there are no missing ids, so the gate bought
			# nothing.
			assign_missing_callsite_ids(body)

		# EXPLICIT owner of the per-function mutable checker state that the
		# deferred-call probe can roll back: the recorder side tables, the
		# diagnostics list, and the allocator cells.  The locals declared
		# below ALIAS the owner's objects, so all existing writers go
		# through the transaction-aware tables.  See FnCheckState.
		fn_state = FnCheckState(self)

		def _begin_defer_probe_txn(probe_expr: object) -> CheckerStateTxn:
			return fn_state.begin_txn(probe_expr)

		def _max_callsite_id(block: H.HBlock) -> int:
			# Must use the SAME complete HIR traversal as
			# `node_ids.assign_callsite_ids` (which seeds the parse-time
			# ids) so the high-water mark covers every call node — the
			# previous hand-rolled `__dict__` walker skipped statement
			# children of nested blocks (`HLet`/`HLoop` inside a for-in
			# desugaring), so a body whose calls all live inside for-in
			# blocks reported -1.  `_alloc_callsite_id` then started at 0,
			# colliding with existing ids and triggering a cascade of
			# `_record_call_info` reassignments that desynced node
			# callsite_ids from the instantiation / call-info maps (the
			# generic for-in `iter()` inheriting the following `next()`
			# monomorphization).  Reuse the canonical iterative walker.
			highest = -1
			for obj in iter_hir_walk(block):
				if isinstance(obj, (H.HCall, H.HMethodCall, H.HInvoke)):
					csid = getattr(obj, "callsite_id", None)
					if isinstance(csid, int):
						highest = max(highest, csid)
			return highest

		def _alloc_callsite_id() -> int:
			# Allocator cell lives on the owner so probe transactions can
			# save/restore it (no stray callsite ids from rolled-back probes).
			if fn_state.next_callsite_id is None:
				fn_state.next_callsite_id = _max_callsite_id(body) + 1
			csid = fn_state.next_callsite_id
			fn_state.next_callsite_id += 1
			return csid

		def _format_visibility_chain(chain: tuple[str, ...], max_hops: int = 4) -> str:
			if not chain:
				return "<unknown>"
			if len(chain) == 1:
				return f"{chain[0]} (self)"
			nodes = list(chain)
			if len(nodes) - 1 > max_hops:
				nodes = list(chain[: max_hops + 1])
				nodes.append("...")
			parts = [nodes[0]]
			for idx in range(1, len(nodes)):
				if idx == 1:
					if visibility_imports is None:
						label = "visible->"
					else:
						label = "import->" if nodes[idx] in visibility_imports else "reexport->"
				else:
					label = "reexport->"
				parts.append(f"{label} {nodes[idx]}")
			return " ".join(parts)

		def _visibility_note(module_id: ModuleId) -> str | None:
			chain = visibility_provenance.get(module_id)
			if not chain:
				return None
			return f"visible via: {_format_visibility_chain(chain)}"

		# Arc runtime boundary — central helpers for intrinsic-aware
		# call-info writes.
		#
		# Several sites in this file (plus `driftc.py::_rewrite_call_
		# targets`) override `call_info_by_callsite_id[csid]` with a
		# `CallTarget.direct(__inst__fn_id)` after monomorphization
		# decides on a concrete template instance.  For `@intrinsic`
		# generic methods (Arc.clone / Arc.get /
		# Arc::Destructible::destroy / Arc.as_interface) the template
		# has no body; their call sites must retain the INTRINSIC
		# target set by method-resolution rewrite so hir_to_mir can
		# redirect to the matching `_arc_*_impl<T>` helper.
		#
		# `_template_is_intrinsic_generic` is the single predicate
		# every override site consults.  `_write_call_info_respecting_
		# intrinsic` is the single writer: if the existing CallInfo
		# already has an INTRINSIC target (or the template is known-
		# intrinsic) it leaves the entry alone; otherwise it performs
		# the override.
		def _template_is_intrinsic_generic(template_key: "FunctionKey | None") -> bool:
			if template_key is None or signatures_by_id is None:
				return False
			for _fid, _sig in signatures_by_id.items():
				if _fid.module != template_key.module_path:
					continue
				if _fid.name != template_key.name:
					continue
				return bool(getattr(_sig, "is_intrinsic", False))
			return False

		def _write_call_info_respecting_intrinsic(
			csid: int,
			new_info: CallInfo,
			*,
			template_key: "FunctionKey | None" = None,
		) -> None:
			# Preserve intrinsic dispatch: if the method-resolution
			# rewrite left an INTRINSIC target at this callsite, do
			# NOT overwrite with a monomorphized Direct target.
			existing = call_info_by_callsite_id.get(csid)
			if existing is not None and existing.target.kind is CallTargetKind.INTRINSIC:
				return
			if _template_is_intrinsic_generic(template_key):
				return
			call_info_by_callsite_id[csid] = new_info

		def _mark_mutable_reborrows(expr: H.HExpr, info: CallInfo) -> None:
			"""Mark the bare names and fields that a call reborrows `&mut`: a `&mut T` value given to a `&mut` parameter or
			receiver.  An owned value gets an `HBorrow` there instead, and a constructor takes the reference itself."""
			if info.target.kind is CallTargetKind.CONSTRUCTOR:
				return
			for arg, param_ty in zip(call_arg_exprs_for_param_layout(expr, info), info.sig.param_types):
				if isinstance(arg, (H.HVar, H.HField)):
					param_def = self.type_table.get(param_ty)
					arg.reborrowed_mut = param_def.kind is TypeKind.REF and bool(param_def.ref_mut)

		def _record_call_info(expr: H.HExpr, info: CallInfo) -> int:
			_mark_mutable_reborrows(expr, info)
			csid = getattr(expr, "callsite_id", None)
			if not isinstance(csid, int):
				csid = _alloc_callsite_id()
				expr.callsite_id = csid
			node_id = getattr(expr, "node_id", None)
			node_key = int(node_id) if isinstance(node_id, int) else -1
			owner = callsite_owner_node_id.get(csid)
			if owner is None:
				# First call node to claim this callsite_id.
				call_info_by_callsite_id[csid] = info
				callsite_owner_node_id[csid] = node_key
				return csid
			if owner == node_key:
				# The SAME node re-recording — a later resolution pass refining
				# this call's CallInfo.  Update in place; the id is unchanged.
				call_info_by_callsite_id[csid] = info
				return csid
			# A DIFFERENT node claims a callsite_id already owned by another
			# node.  Collision identity is the OWNER node, never CallInfo
			# equality: two distinct calls sharing an id is illegal even if
			# their CallInfo happens to match.  callsite_ids are assigned
			# uniquely and densely upstream (node_ids.assign_callsite_ids +
			# validate_callsite_ids), and the in-function fill only covers
			# MISSING ids above the high-water mark — so a collision here means
			# an upstream uniqueness invariant failed.  It is NOT recoverable:
			# the owner may already have written into the per-callsite side
			# tables (call_info_by_callsite_id, instantiations_by_callsite_id)
			# during its own resolution, and there is no reliable way to tell
			# which node a recorded instantiation belongs to.  Reassigning or
			# tolerating the collision can cross-attach those entries (the LB-8
			# generic-for-in mistargeting).  Fail at the first broken invariant.
			raise AssertionError(
				f"internal: duplicate callsite_id {csid} in "
				f"'{function_symbol(fn_id)}' claimed by two distinct call nodes "
				f"(owner node_id={owner}, conflicting node_id={node_key}); "
				"callsite_ids must be unique per node — this indicates an "
				"upstream normalization invariant failure, not a recoverable "
				"collision"
			)

		module_ids_by_name: dict[str, ModuleId] = {}
		for mod_id, chain in visibility_provenance.items():
			if chain:
				module_ids_by_name.setdefault(chain[-1], mod_id)
		prelude_module_id = module_ids_by_name.get("lang.core")

		def _visible_modules_for_free_call(module_name: str | None) -> tuple[ModuleId, ...]:
			if module_name is not None:
				mod_id = module_ids_by_name.get(module_name)
				if mod_id is not None:
					return (mod_id,)
				if module_packages is not None and module_name in module_packages:
					return tuple(visible_modules or (current_module,))
				# When no provenance map exists (unit-test harness), fall back to
				# the provided visible module set instead of hard-failing.
				if not visibility_provenance:
					return tuple(visible_modules or (current_module,))
				return ()
			modules = [current_module]
			if prelude_module_id is not None and prelude_module_id != current_module:
				modules.append(prelude_module_id)
			return tuple(modules)

		fn_state.next_node_id = assign_node_ids(body)
		def _assign_node_id(node: H.HNode) -> None:
			# Allocator cell lives on the owner so probe transactions can
			# save/restore it (no node-id movement from rolled-back probes).
			if getattr(node, "node_id", 0):
				return
			if is_dataclass(node) and getattr(node, "__dataclass_params__", None) and node.__dataclass_params__.frozen:
				object.__setattr__(node, "node_id", fn_state.next_node_id)
			else:
				node.node_id = fn_state.next_node_id
			fn_state.next_node_id += 1

		def _assign_place_expr_ids(place_expr: H.HPlaceExpr) -> None:
			_assign_node_id(place_expr)
			for proj in place_expr.projections:
				_assign_node_id(proj)
		scope_env: List[Dict[str, TypeId]] = [dict()]
		scope_bindings: List[Dict[str, int]] = [dict()]
		# Recorder side tables: aliases of the OWNER's transaction-aware
		# tables (FnCheckState) — same objects, undo-logged while a
		# deferred-call probe transaction is open.
		expr_types = fn_state.expr_types
		iface_coercions = fn_state.iface_coercions
		borrowed_iface_coercions = fn_state.borrowed_iface_coercions
		ptr_to_ref_coercions = fn_state.ptr_to_ref_coercions
		binding_for_var: Dict[int, int] = {}
		binding_types: Dict[int, TypeId] = {}
		binding_names: Dict[int, str] = {}
		# G3: bindings introduced by `match &Variant { Ctor(x) => ... }`
		# whose type is `Ref<Copy>` (e.g. binder for an `Int` payload
		# field).  At three syntactic positions inside the arm body,
		# a bare `HVar` referring to such a binder is rewritten to
		# `HUnary(DEREF, HVar)` so HIR→MIR's existing DEREF lowering
		# emits a `LoadRef`:
		#   - HBinary operands (`n + 1`, `n > 0`).
		#   - HTernary condition (`b ? a : c`).
		#   - Match arm result / trailing expr (`val k: Int = match
		#     &v { Active(n) => { n } }`).
		# Other contexts — function arguments, return statements,
		# nested `match` over the binder, taking its address — are
		# *not* rewritten.  Those uses see the strict `&FieldType`
		# binder type and obey the usual borrow rules.  Stdlib's
		# existing `*code` form continues to work because the
		# binder's stored type is unchanged (`Ref<Copy>`).
		copy_arm_binder_ids: Set[int] = set()
		# Binding mutability (val/var) keyed by binding id.
		#
		# MVP borrow rules depend on this:
		#   - `&mut x` requires `x` to be declared mutable (`var`).
		binding_mutable: Dict[int, bool] = {}
		# Binding identity kind (param vs local). Binding ids share a single counter,
		# but we still track the origin kind to keep place reasoning explicit.
		binding_place_kind: Dict[int, PlaceKind] = {}
		# Pending stored lambdas: EXPLICIT owner (mutation-site transaction
		# barrier).  All registration/resolution/consumption/drain routes
		# through it; see PendingLambdaOwner.  The predicate reads the live
		# FnCheckState probe-transaction depth.
		pending_lambdas = PendingLambdaOwner(txn_active=lambda: fn_state._txn_depth > 0)
		# binding id -> (fn_ref, call_sig) for finalized captureless pending
		# lambdas; consumed by Callback wrap splicing (see
		# `_record_finalized_fnptr`).
		finalized_fnptr_by_binding: dict[int, tuple] = {}

		def _classify_and_type_pending(bid: int, lam: "H.HLambda", contextual_fn: "tuple[list[TypeId], TypeId, bool] | None", *, context_caused: bool = False) -> TypeId:
			"""The ONE total pending-lambda outcome — shared by ALL four
			consumers (HVar value-use finalizer, direct HCall callee, direct
			HInvoke callee, end-of-function drain):

			- capturing (borrow OR value captures): ONE approved primary —
			  the v1 non-escaping/bare-storage rejection — and the binding is
			  diagnosed Unknown; the lambda is NEVER typed through callback
			  construction, so no capture effects begin (v1: effects happen
			  only at construction of a SUPPORTED wrapper).
			- unconstrained params with NO contextual function shape: the
			  clean cannot-infer primary; diagnosed Unknown; crucially the
			  lambda is NOT typed, so no `LambdaFnSpec` with Unknown ABI
			  types can be published.
			- otherwise: typed exactly once (with the contextual function
			  expectation when supplied).  A CONCRETE function type is
			  installed.  A residual Unknown component (parameter or return)
			  installs a POISONED Unknown binding instead — never the
			  Unknown-component function type — and RETRACTS the
			  publication `type_expr` made (the `LambdaFnSpec` and the
			  node-keyed fnptr const), so no Unknown-ABI contract is
			  lowering-consumable.  The residual primary is emitted only
			  when the Unknown is not already causally explained (the
			  typing itself emitted a primary, or `context_caused` says the
			  caller's Unknown context slots are all caused).

			Writes `binding_types[bid]` and returns the installed type.
			"""
			caps = list(getattr(lam, "captures", []) or [])
			if not caps and lam.explicit_captures is None:
				res = discover_captures(lam, match_consumes=match_consumes_capture(binding_types, self.type_table))
				diagnostics.extend(res.diagnostics)
				caps = res.captures
				lam.captures = res.captures
			if caps or lam.explicit_captures:
				all_caps = list(caps) + list(lam.explicit_captures or [])
				if any(_capture_kind_is_borrow(getattr(c, "kind", None)) for c in all_caps):
					# BORROW captures may not outlive the statement (v0 rule) —
					# same rejection as the invoked form.
					diagnostics.append(
						_tc_diag(
							message="closures with borrowed captures are non-escaping in v0; only immediate invocation or proven non-retaining params are supported",
							severity="error",
							span=getattr(lam, "loc", Span()),
							notes=["wrap it like: (|...| => ...)(...)"],
						)
					)
				else:
					# v1 RULING (2026-08-03): a bare stored capturing lambda is
					# invalid even when never invoked — v1 has no anonymous
					# closure-value type or runtime representation.  "Value
					# captures may escape" means copy/move/share captures are
					# eligible to escape through a SUPPORTED representation
					# (core.callbackN(...) / an accepted Fn-bounded
					# conversion), not through an untyped bare closure value.
					diagnostics.append(
						_tc_diag(
							message="bare capturing lambdas cannot be stored in v1; wrap with core.callbackN(...) or invoke immediately",
							severity="error",
							span=getattr(lam, "loc", Span()),
						)
					)
				binding_types[bid] = self._unknown
				_mark_binding_unknown_cause(bid, "capturing-lambda-rejected", getattr(lam, "node_id", None))
				return self._unknown
			unannotated = [p.name for p in lam.params if getattr(p, "type", None) is None]
			if unannotated and contextual_fn is None:
				diagnostics.append(
					_tc_diag(
						message=(
							f"cannot infer type for lambda parameter(s) {', '.join(repr(n) for n in unannotated)}: "
							f"the lambda is never invoked, so no call site constrains them; add parameter annotations"
						),
						severity="error",
						span=getattr(lam, "loc", Span()),
					)
				)
				binding_types[bid] = self._unknown
				_mark_binding_unknown_cause(bid, "unconstrained-lambda-rejected", getattr(lam, "node_id", None))
				return self._unknown
			_typing_watermark = len(diagnostics)
			_param_annotated = [getattr(p, "type", None) is not None for p in lam.params]
			if contextual_fn is not None:
				ctx_params, ctx_ret, ctx_throw = contextual_fn
				if any(
					(i >= len(ctx_params) or ctx_params[i] == self._unknown)
					for i, _ann in enumerate(_param_annotated)
					if not _ann
				):
					# An UNANNOTATED param's context slot is Unknown (or
					# missing): the lambda's type can never resolve.  Poison
					# WITHOUT typing — no Unknown-ABI spec is ever published
					# and the body is never checked against Unknown params
					# (which would cascade).  The residual primary is
					# emitted only when the caller's Unknown context is not
					# itself causally explained.
					if not context_caused:
						diagnostics.append(
							_tc_diag(
								message="cannot infer this lambda's function type (an unresolved parameter or return type remains); add annotations",
								severity="error",
								span=getattr(lam, "loc", Span()),
							)
						)
					binding_types[bid] = self._unknown
					_mark_binding_unknown_cause(bid, "pending-finalization-failed", getattr(lam, "node_id", None))
					return self._unknown
				setattr(lam, "expected_fn_inferred", True)
				exp_fn_ty = self.type_table.ensure_function(list(ctx_params), ctx_ret, can_throw=bool(ctx_throw))
				new_ty = type_expr(lam, expected_type=exp_fn_ty)
			else:
				new_ty = type_expr(lam)
			residual_unknown = False
			if new_ty is not None:
				new_def = self.type_table.get(new_ty)
				if new_def.kind is TypeKind.FUNCTION and getattr(lam, "can_throw_effective", None) is False and new_def.can_throw():
					params = list(new_def.param_types[:-1]) if new_def.param_types else []
					ret = new_def.param_types[-1] if new_def.param_types else self._unknown
					new_ty = self.type_table.ensure_function(params, ret, can_throw=False)
					new_def = self.type_table.get(new_ty)
				# `param_types` on FUNCTION includes the return as its last
				# element, so this covers both components.
				if new_def.kind is TypeKind.FUNCTION and any(t == self._unknown for t in (new_def.param_types or [])):
					residual_unknown = True
			if new_ty is None or new_ty == self._unknown or residual_unknown:
				if residual_unknown:
					_typing_errored = any(
						getattr(d, "severity", None) == "error" for d in list(diagnostics)[_typing_watermark:]
					)
					if not _typing_errored and not context_caused:
						diagnostics.append(
							_tc_diag(
								message="cannot infer this lambda's function type (an unresolved parameter or return type remains); add annotations",
								severity="error",
								span=getattr(lam, "loc", Span()),
							)
						)
				# Retract the invalid-ABI publication `type_expr` made: an
				# Unknown-component LambdaFnSpec / fnptr const must never
				# stay lowering-consumable behind the poisoned binding.
				_enclosing = function_symbol(fn_id).replace("::", "_").replace("#", "_")
				_lam_fn_id = FunctionId(module=current_module_name, name=f"__lambda_fn_{_enclosing}_{getattr(lam, 'node_id', None)}", ordinal=0)
				self._lambda_fn_specs.pop(_lam_fn_id, None)
				fnptr_consts_by_node_id.pop(getattr(lam, "node_id", None), None)
				binding_types[bid] = self._unknown
				_mark_binding_unknown_cause(bid, "pending-finalization-failed", getattr(lam, "node_id", None))
				return self._unknown
			binding_types[bid] = new_ty
			_clear_binding_unknown_cause(bid)
			return new_ty

		def _finalize_pending_value_use(binding_id: int | None, expected_type: TypeId | None) -> TypeId | None:
			"""Pending finalization at a semantic VALUE USE of the binding
			(ordinary HVar reads — covering alias, return, argument, move and
			borrow subjects, and discarded reads).  Direct HCall/HInvoke
			callee pre-resolution and the end-of-function drain route
			through the SAME `_classify_and_type_pending` outcome — the
			classifier is total across all four consumers.  Enters the pending
			owner's `begin_resolution` barrier BEFORE any mutation, so a
			speculative probe defers instead of leaking (probe-rollback
			contract).  Returns the newly installed binding type, or None
			when the binding was not pending.
			"""
			pending = pending_lambdas.begin_resolution(binding_id)
			if pending is None:
				return None
			new_ty = _classify_and_type_pending(binding_id, pending, _expected_function_shape(expected_type))
			pending_lambdas.retire(binding_id)
			_record_finalized_fnptr(binding_id, pending)
			return new_ty

		def _record_finalized_fnptr(binding_id: int | None, lam: "H.HLambda") -> None:
			# Successful captureless finalization registered the lambda's
			# static fnptr const (keyed by its node id); remember it by
			# BINDING so a later Callback wrap of an fn-typed HVar (alias
			# into a Callback slot / bare-pending call argument) can splice
			# the STATIC HFnPtrConst — MIR's callback construction is
			# static-only in v1 (no runtime-fn-pointer callback ABI).
			if binding_id is None:
				return
			fp = fnptr_consts_by_node_id.get(getattr(lam, "node_id", None))
			if fp is not None:
				finalized_fnptr_by_binding[binding_id] = fp

		def _fnptr_const_for_binding(binding_id: int | None):
			if binding_id is None:
				return None
			return finalized_fnptr_by_binding.get(binding_id)
		# Block-scope const binding ids: these re-materialize at each use site,
		# so the Copy check is skipped (non-Copy types like String are allowed).
		local_const_binding_ids: Set[int] = set()
		# Block-scope const VALUES (binding_id → (declared TypeId, evaluated value)),
		# so a const used as a scalar-match pattern resolves to the same value its
		# expression form would — and lexical (local) consts shadow module consts.
		local_const_values: dict[int, tuple] = {}
		# Track whether a binding was declared as &mut T (param-only for now).
		binding_param_ref_mut: Dict[int, bool] = {}
		if preseed_binding_place_kind:
			for bid, kind in preseed_binding_place_kind.items():
				binding_place_kind[bid] = kind
		if preseed_binding_types:
			for bid, ty in preseed_binding_types.items():
				binding_types[bid] = ty
				binding_place_kind.setdefault(bid, PlaceKind.LOCAL)
		if preseed_binding_names:
			for bid, name in preseed_binding_names.items():
				binding_names[bid] = name
		if preseed_binding_mutable:
			for bid, is_mut in preseed_binding_mutable.items():
				binding_mutable[bid] = bool(is_mut)
		if preseed_scope_env:
			scope_env[-1].update(preseed_scope_env)
		if preseed_scope_bindings:
			scope_bindings[-1].update(preseed_scope_bindings)
		def _receiver_base_lookup(hv: object) -> Optional[PlaceBase]:
			bid = getattr(hv, "binding_id", None)
			if bid is None:
				return None
			kind = binding_place_kind.get(bid, PlaceKind.LOCAL)
			name = hv.name if hasattr(hv, "name") else str(hv)
			return PlaceBase(kind=kind, local_id=bid, name=name)

		def _receiver_place(expr: H.HExpr) -> Optional[Place]:
			if isinstance(expr, H.HBorrow):
				return place_from_expr(expr.subject, base_lookup=_receiver_base_lookup)
			return place_from_expr(expr, base_lookup=_receiver_base_lookup)

		def _receiver_can_mut_borrow(expr: H.HExpr, place: Optional[Place], recv_ty_hint: Optional[TypeId] = None) -> bool:
			ref_ty = recv_ty_hint if recv_ty_hint is not None else type_expr(expr, used_as_value=False)
			if ref_ty is not None:
				ref_def = self.type_table.get(ref_ty)
				if ref_def.kind is TypeKind.REF and bool(ref_def.ref_mut):
					return True
			if hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
				base_ty = type_expr(expr.base, used_as_value=False)
				if base_ty is not None:
					base_def = self.type_table.get(base_ty)
					if base_def.kind is TypeKind.REF and bool(base_def.ref_mut):
						return True
			if isinstance(expr, H.HBorrow):
				return bool(expr.is_mut)
			if place is None:
				return False
			if place.base.local_id is not None:
				base_ty = binding_types.get(place.base.local_id)
				if base_ty is not None:
					base_def = self.type_table.get(base_ty)
					if base_def.kind is TypeKind.REF and bool(base_def.ref_mut):
						return True
			has_deref = any(isinstance(p, DerefProj) for p in place.projections)
			if not has_deref:
				if place.base.local_id is None:
					return False
				return bool(binding_mutable.get(place.base.local_id, False))
			if hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
				# Special-case Error.attrs["key"] in place-expr form.
				for idx, proj in enumerate(expr.projections):
					if not (isinstance(proj, H.HPlaceField) and proj.name == "attrs"):
						continue
					if idx + 1 >= len(expr.projections) or not isinstance(expr.projections[idx + 1], H.HPlaceIndex):
						continue
					# Only support direct Error.attrs["key"] access (no trailing projections).
					if idx + 2 != len(expr.projections):
						continue
					key_proj = expr.projections[idx + 1]
					sub_ty = type_expr(expr.base, used_as_value=False)
					sub_def = self.type_table.get(sub_ty)
					if sub_def.kind is TypeKind.REF and sub_def.param_types:
						sub_ty = sub_def.param_types[0]
						sub_def = self.type_table.get(sub_ty)
					if sub_def.kind is TypeKind.ERROR:
						key_ty = type_expr(key_proj.index)
						if self.type_table.get(key_ty).name != "String":
							diagnostics.append(
								_tc_diag(
									message="Error.attrs expects a String key",
									severity="error",
									span=getattr(key_proj.index, "loc", Span()),
									code="E-ERROR-ATTR-KEY-NOT-STRING",
								)
							)
						# Slice 7c-3 (ABI 14, 2026-05-06): with the DV
						# substrate gone, this path only fires after the
						# upstream `E_EXC_ATTRS_REMOVED` rejection has
						# been emitted in HField/HIndex.  Return type is
						# `Unknown` — compilation has already failed and
						# no later check consumes the result.
						return record_expr(expr, self._unknown)
					diagnostics.append(
						_tc_diag(
							message="attrs access is only supported on Error values",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)

				cur = type_expr(expr.base, used_as_value=False)
				for pr in expr.projections:
					if isinstance(pr, H.HPlaceDeref):
						if cur is None:
							return False
						ptr_def = self.type_table.get(cur)
						if ptr_def.kind is not TypeKind.REF or not ptr_def.ref_mut:
							return False
						cur = ptr_def.param_types[0] if ptr_def.param_types else None
					elif isinstance(pr, H.HPlaceField):
						if cur is None:
							return False
						td = self.type_table.get(cur)
						if td.kind is TypeKind.STRUCT:
							info = self.type_table.struct_field(cur, pr.name)
							if info is not None:
								_, cur = info
					elif isinstance(pr, H.HPlaceIndex):
						if cur is None:
							return False
						td = self.type_table.get(cur)
						if td.kind is TypeKind.ARRAY and td.param_types:
							cur = td.param_types[0]
				return True
			if isinstance(expr, H.HUnary) and expr.op is H.UnaryOp.DEREF:
				ptr_ty = type_expr(expr.expr, used_as_value=False)
				if ptr_ty is None:
					return False
				ptr_def = self.type_table.get(ptr_ty)
				return ptr_def.kind is TypeKind.REF and ptr_def.ref_mut
			return True

		def _receiver_preference(
			self_mode: SelfMode | None,
			*,
			receiver_is_lvalue: bool,
			receiver_can_mut_borrow: bool,
			autoborrow: Optional[SelfMode],
		) -> int | None:
			if self_mode is None:
				return None
			if not receiver_is_lvalue:
				if self_mode is SelfMode.SELF_BY_VALUE:
					return 1
				if self_mode is SelfMode.SELF_BY_REF:
					# Phase 1: allow auto-borrow of rvalue receivers for &self methods.
					return 0
				return -1
			if self_mode is SelfMode.SELF_BY_REF:
				return 1
			if self_mode is SelfMode.SELF_BY_REF_MUT:
				if autoborrow is SelfMode.SELF_BY_REF_MUT and not receiver_can_mut_borrow:
					return -1
				return 2
			if self_mode is SelfMode.SELF_BY_VALUE:
				return 0
			return None

		def _infer_receiver_arg_type(
			self_mode: SelfMode | None,
			recv_ty: TypeId,
			*,
			receiver_is_lvalue: bool,
			receiver_can_mut_borrow: bool,
		) -> TypeId:
			if self_mode is None:
				return recv_ty
			td_recv = self.type_table.get(recv_ty)
			if self_mode is SelfMode.SELF_BY_REF:
				if td_recv.kind is TypeKind.REF and not td_recv.ref_mut:
					return recv_ty
				return self.type_table.ensure_ref(recv_ty)
			if self_mode is SelfMode.SELF_BY_REF_MUT:
				if td_recv.kind is TypeKind.REF and td_recv.ref_mut:
					return recv_ty
				if receiver_can_mut_borrow:
					return self.type_table.ensure_ref_mut(recv_ty)
				return recv_ty
			return recv_ty

		def _self_mode_from_sig(sig: FnSignature) -> SelfMode:
			param_type_ids = getattr(sig, "param_type_ids", None)
			if param_type_ids is None:
				param_type_ids = list(getattr(sig, "param_types", ()) or ())
			if param_type_ids:
				param0 = self.type_table.get(param_type_ids[0])
				if param0.kind is TypeKind.REF:
					return SelfMode.SELF_BY_REF_MUT if param0.ref_mut else SelfMode.SELF_BY_REF
			return SelfMode.SELF_BY_VALUE
		# Borrow exclusivity (MVP): tracked within a single statement/expression.
		#
		# Key by Place (not binding id) so this mechanism naturally extends to
		# projections once we support borrowing from `x.field`, `arr[i]`, `*p`.
		#
		# Value is "shared" or "mut". This is intentionally shallow (no lifetimes)
		# but prevents the worst footguns:
		#   - multiple `&x` in a statement is OK
		#   - `&mut x` conflicts with any other borrow of `x` in the same statement
		#   - `&x` conflicts with a prior `&mut x` in the same statement
		borrows_in_stmt: Dict[Place, str] = {}
		borrow_expr_ids_in_stmt: set[int] = set()
		def _ref_param_info(param_ty: TypeId) -> tuple[bool, TypeId] | None:
			pdef = self.type_table.get(param_ty)
			if pdef.kind is not TypeKind.REF or not pdef.param_types:
				return None
			return bool(pdef.ref_mut), pdef.param_types[0]

		def _borrowed_iface_view_target(param_ty: TypeId, arg_ty: TypeId) -> TypeId | None:
			"""`&Concrete` → `&Interface` borrowed-view eligibility (0.33.77).

			Returns the target REF(Interface) TypeId when `arg_ty` is a
			reference to a concrete type with a proven NON-generic
			`implement Interface for Concrete` and `param_ty` is a
			reference to that interface with compatible mutability
			(`&mut` arg reborrows to `&` param; never the reverse).
			Iface-to-iface reference widening is out of scope here
			(owned iface values already upcast via IfaceUpcast; a ref
			view of a different segment needs its own design). Returns
			None (no match) in every other case — conservative.
			"""
			pdef = self.type_table.get(param_ty)
			adef = self.type_table.get(arg_ty)
			if pdef.kind is not TypeKind.REF or adef.kind is not TypeKind.REF:
				return None
			if not pdef.param_types or not adef.param_types:
				return None
			if bool(pdef.ref_mut) and not bool(adef.ref_mut):
				return None
			p_inner = pdef.param_types[0]
			a_inner = adef.param_types[0]
			if self.type_table.get(p_inner).kind is not TypeKind.INTERFACE:
				return None
			if self.type_table.get(a_inner).kind is TypeKind.INTERFACE:
				return None
			inst = self.type_table.get_interface_instance(p_inner)
			# Generic interface INSTANCES participate (0.33.77 follow-up):
			# the relation is keyed on the exact canonical instance
			# (`implement Sink<Int> for Box` widens `&Box` to `&Sink<Int>`
			# and NEVER to `&Sink<String>`), and the codegen impl index is
			# instance-keyed to match.
			self._ensure_iface_impl_relation()
			iface_base = inst.base_id if inst is not None else p_inner
			_a_key = self._iface_rel_key(a_inner)
			if (
				(self._iface_rel_key(p_inner), _a_key) not in self._iface_impl_pairs
				and (self._iface_rel_key(iface_base), _a_key) not in self._iface_impl_pairs
			):
				return None
			return param_ty

		def _dealias_zero_param_type(ty: TypeId, *, _seen: set[tuple[str | None, str]] | None = None) -> TypeId:
			seen = _seen if _seen is not None else set()
			td = self.type_table.get(ty)
			if td.kind is TypeKind.REF and td.param_types:
				inner = _dealias_zero_param_type(td.param_types[0], _seen=seen)
				return self.type_table.ensure_ref_mut(inner) if td.ref_mut else self.type_table.ensure_ref(inner)
			if td.kind is TypeKind.ARRAY and td.param_types:
				elem = _dealias_zero_param_type(td.param_types[0], _seen=seen)
				return self.type_table.new_array(elem)
			inst = self.type_table.get_struct_instance(ty)
			if inst is not None and inst.type_args:
				new_args = [_dealias_zero_param_type(arg, _seen=seen) for arg in inst.type_args]
				return self.type_table.ensure_struct_template(inst.base_id, new_args) if any(self.type_table.has_typevar(arg) for arg in new_args) else self.type_table.ensure_struct_instantiated(inst.base_id, new_args)
			vinst = self.type_table.get_variant_instance(ty)
			if vinst is not None and vinst.type_args:
				new_args = [_dealias_zero_param_type(arg, _seen=seen) for arg in vinst.type_args]
				return self.type_table.ensure_variant_template(vinst.base_id, new_args) if any(self.type_table.has_typevar(arg) for arg in new_args) else self.type_table.ensure_variant_instantiated(vinst.base_id, new_args)
			mod = td.module_id
			name = td.name
			alias_def = self.type_table.lookup_type_alias(module_id=mod, name=name)
			if alias_def is None:
				return ty
			alias_params, alias_target, _loc = alias_def
			if alias_params:
				return ty
			alias_key = (mod, name)
			if alias_key in seen:
				return ty
			resolved = resolve_opaque_type(alias_target, self.type_table, module_id=mod, type_params=None, allow_generic_base=True)
			return _dealias_zero_param_type(resolved, _seen=seen | {alias_key})

		def _coerce_args_for_params(params: list[TypeId], args: list[TypeId]) -> list[TypeId]:
			if len(params) != len(args):
				return list(args)
			coerced = list(args)
			for idx, (param_ty, arg_ty) in enumerate(zip(params, args)):
				if arg_ty is None:
					continue
				if arg_ty != param_ty and self.type_table.get(param_ty).kind is TypeKind.INTERFACE:
					if self.type_table.get(arg_ty).kind is not TypeKind.INTERFACE:
						coerced[idx] = param_ty
					continue
				ref_info = _ref_param_info(param_ty)
				if ref_info is None:
					continue
				ref_mut, _inner = ref_info
				arg_def = self.type_table.get(arg_ty)
				if arg_def.kind is TypeKind.REF:
					continue
				coerced[idx] = self.type_table.ensure_ref_mut(arg_ty) if ref_mut else self.type_table.ensure_ref(arg_ty)
			return coerced

		def _args_match_params(params: list[TypeId], args: list[TypeId]) -> bool:
			if len(params) != len(args):
				return False
			for param_ty, arg_ty in zip(params, args):
				if arg_ty is None:
					return False
				if arg_ty == self._unknown:
					param_def = self.type_table.get(param_ty)
					if param_def.kind is TypeKind.INTERFACE and param_def.name in ("Callback0", "Callback1", "Callback2", "CallbackThrow0", "CallbackThrow1", "CallbackThrow2"):
						continue
				param_cmp = _dealias_zero_param_type(param_ty)
				arg_cmp = _dealias_zero_param_type(arg_ty)
				if param_cmp == arg_cmp:
					continue
				ref_info = _ref_param_info(param_cmp)
				if ref_info is not None and arg_cmp == ref_info[1]:
					continue
				param_def = self.type_table.get(param_cmp)
				arg_def = self.type_table.get(arg_cmp)
				if param_def.kind is TypeKind.REF and arg_def.kind is TypeKind.REF and arg_def.param_types and arg_def.param_types[0] == param_cmp:
					continue
				# Implicit reborrow: &mut T matches where &T is expected.
				if (
					arg_def.kind is TypeKind.REF and param_def.kind is TypeKind.REF
					and arg_def.ref_mut is True and param_def.ref_mut is False
					and arg_def.param_types and param_def.param_types
					and arg_def.param_types[0] == param_def.param_types[0]
				):
					continue
				# Borrowed interface view: &Concrete matches &Interface
				# (and &mut → &mut) when Concrete implements Interface —
				# `_coerce_args_for_params` records the view coercion.
				if _borrowed_iface_view_target(param_cmp, arg_cmp) is not None:
					continue
				return False
			return True

		# Symmetric `&T → T` / `&mut T → T` coercion: a separate
		# (secondary) check the free-function / method resolver runs
		# ONLY when strict `_args_match_params` finds no candidates.
		# Mirrors the borrowed field-projection auto-dup at
		# type_checker.py:8645-8646, but kept out of the strict path
		# so existing overload disambiguation (`pick(&s)` choosing
		# `pick(s: &String)` over `pick(s: String)`) keeps working —
		# the exact `&T → &T` match must win.
		def _can_ref_to_value_coerce(params: list[TypeId], args: list[TypeId]) -> bool:
			if len(params) != len(args):
				return False
			saw_ref_to_value = False
			for param_ty, arg_ty in zip(params, args):
				if arg_ty is None:
					return False
				param_cmp = _dealias_zero_param_type(param_ty)
				arg_cmp = _dealias_zero_param_type(arg_ty)
				if param_cmp == arg_cmp:
					continue
				ref_info = _ref_param_info(param_cmp)
				if ref_info is not None and arg_cmp == ref_info[1]:
					continue
				param_def = self.type_table.get(param_cmp)
				arg_def = self.type_table.get(arg_cmp)
				if param_def.kind is TypeKind.REF and arg_def.kind is TypeKind.REF and arg_def.param_types and arg_def.param_types[0] == param_cmp:
					continue
				if (
					arg_def.kind is TypeKind.REF and param_def.kind is TypeKind.REF
					and arg_def.ref_mut is True and param_def.ref_mut is False
					and arg_def.param_types and param_def.param_types
					and arg_def.param_types[0] == param_def.param_types[0]
				):
					continue
				if (
					arg_def.kind is TypeKind.REF and param_def.kind is not TypeKind.REF
					and arg_def.param_types and arg_def.param_types[0] == param_cmp
				):
					inner = param_cmp
					if self.type_table.copy_status(inner) is True or _proves_const_share(inner):
						saw_ref_to_value = True
						continue
				return False
			return saw_ref_to_value

		def _apply_autoborrow_args(
			args: list[H.HExpr],
			arg_types: list[TypeId],
			param_types: list[TypeId],
			*,
			span: Span,
			skip_first: bool = False,
			declared_ref_mask: list[bool] | None = None,
			param_names: list[str | None] | None = None,
			synth_cache: dict | None = None,
		) -> tuple[list[TypeId], bool]:
			_AUTOBORROW_MUT_GENERIC = "cannot auto-borrow as &mut; argument is not mutable"

			def _autoborrow_mut_failure(place_expr: H.HExpr, place: Place) -> str | None:
				"""None when a &mut auto-borrow of the place is permitted;
				otherwise the cause-specific rejection message (the `var`
				hint only where a `var` declaration is actually the fix)."""
				base_name = None
				if hasattr(H, "HPlaceExpr") and isinstance(place_expr, getattr(H, "HPlaceExpr")):
					if isinstance(place_expr.base, H.HVar):
						base_name = user_facing_binding_name(place_expr.base.name)
				elif isinstance(place_expr, H.HVar):
					base_name = user_facing_binding_name(place_expr.name)
				has_deref = any(isinstance(p, DerefProj) for p in place.projections)
				if not has_deref:
					if place.base.local_id is None:
						return _AUTOBORROW_MUT_GENERIC
					base_ty = binding_types.get(place.base.local_id)
					if base_ty is not None:
						base_def = self.type_table.get(base_ty)
						if base_def.kind is TypeKind.REF:
							if bool(base_def.ref_mut):
								return None
							if base_name:
								return (f"cannot auto-borrow as &mut through '{base_name}': "
								        f"'{base_name}' is not a mutable reference (&mut T)")
							return _AUTOBORROW_MUT_GENERIC
					if bool(binding_mutable.get(place.base.local_id, False)):
						return None
					if base_name:
						return (f"cannot auto-borrow '{base_name}' as &mut: "
						        f"'{base_name}' is an immutable binding; declare it with `var`")
					return _AUTOBORROW_MUT_GENERIC
				if not hasattr(H, "HPlaceExpr") or not isinstance(place_expr, getattr(H, "HPlaceExpr")):
					return _AUTOBORROW_MUT_GENERIC
				cur = type_expr(place_expr.base, used_as_value=False)
				if cur is None:
					return _AUTOBORROW_MUT_GENERIC
				for hop, pr in enumerate(place_expr.projections):
					if isinstance(pr, H.HPlaceDeref):
						ptr_def = self.type_table.get(cur)
						if ptr_def.kind is not TypeKind.REF or not ptr_def.ref_mut:
							if hop == 0 and base_name:
								return (f"cannot auto-borrow as &mut through *{base_name}: "
								        f"'{base_name}' is not a mutable reference (&mut T)")
							return ("cannot auto-borrow as &mut: the place passes through "
							        "a shared reference; a mutable reference (&mut T) "
							        "source is required")
						cur = ptr_def.param_types[0] if ptr_def.param_types else None
						if cur is None:
							return _AUTOBORROW_MUT_GENERIC
					elif isinstance(pr, H.HPlaceField):
						td = self.type_table.get(cur)
						if td.kind is not TypeKind.STRUCT:
							return _AUTOBORROW_MUT_GENERIC
						info = self.type_table.struct_field(cur, pr.name)
						if info is None:
							return _AUTOBORROW_MUT_GENERIC
						_, cur = info
					elif isinstance(pr, H.HPlaceIndex):
						td = self.type_table.get(cur)
						if td.kind is not TypeKind.ARRAY or not td.param_types:
							return _AUTOBORROW_MUT_GENERIC
						cur = td.param_types[0]
				return None

			def _try_borrow_coerce(
				idx: int,
				arg_ty: TypeId,
				param_ty: TypeId,
				arg_expr: H.HExpr,
				ref_mut: bool,
			) -> bool:
				method_name = "borrow_mut" if ref_mut else "borrow"
				call_expr = H.HMethodCall(
					receiver=arg_expr,
					method_name=method_name,
					args=[],
				)
				call_expr.callsite_id = _alloc_callsite_id()
				_assign_node_id(call_expr)
				start = len(diagnostics)
				coerced_ty = type_expr(call_expr, expected_type=param_ty)
				if coerced_ty is None or coerced_ty != param_ty:
					del diagnostics[start:]
					return False
				args[idx] = call_expr
				updated_types[idx] = coerced_ty
				return True

			def _operand_source_text(borrow: "H.HBorrow") -> str | None:
				# Slice the borrow's own span (& token through operand end) and
				# strip the leading `&`/`&mut` — reliable for every operand
				# shape (HField/HIndex carry no own loc). Falls back to the
				# place's base name (package-decoded HIR has no SourceManager
				# entry for producer sources).
				sp = getattr(borrow, "loc", None)
				text = None
				if sp is not None:
					try:
						text = self.type_table.source_slice_from_span(sp)
					except Exception:
						text = None
				if text:
					t = text.strip()
					if t.startswith("&"):
						t = t[1:].lstrip()
						if t.startswith("mut") and (len(t) == 3 or not (t[3].isalnum() or t[3] == "_")):
							t = t[3:].lstrip()
					if t:
						return t
				subj = getattr(borrow, "subject", None)
				return getattr(getattr(subj, "base", None), "name", None)

			def _policy_classify_source_borrow(
				idx: int,
				borrow: "H.HBorrow",
				arg_ty: TypeId,
				param_ty: TypeId,
				ref_mut: bool,
				inner: TypeId,
			) -> bool:
				"""W0 policy for a source-written borrow argument at a
				syntactically declared `&`/`&mut` formal. Stamps
				`policy_class`; returns True iff the argument was rejected.
				Redundancy = deletion-equivalence: the operand alone would
				satisfy the formal (bare auto-borrow, already-&T value, or
				&mut-typed value reborrowing to a shared formal). Borrows
				whose deletion changes typing (interface widening, Borrow-
				trait coercions) classify as "coercion" and stay legal."""
				if borrow.is_mut and getattr(borrow, "materialized_rvalue", False):
					borrow.policy_class = "mut_rvalue_binding"
					diagnostics.append(
						_mut_rvalue_binding_required_diag(
							"mutable borrow of a temporary in argument position; bind it to a `var` first",
							getattr(borrow, "loc", span),
						)
					)
					return True
				operand_ty = None
				if arg_ty is not None:
					adef = self.type_table.get(arg_ty)
					if adef.kind is TypeKind.REF and adef.param_types:
						operand_ty = adef.param_types[0]
				redundant = False
				if operand_ty is not None:
					if operand_ty == inner or operand_ty == param_ty:
						redundant = True
					else:
						odef = self.type_table.get(operand_ty)
						if (
							odef.kind is TypeKind.REF
							and odef.param_types
							and odef.param_types[0] == inner
							and bool(odef.ref_mut)
							and not ref_mut
						):
							redundant = True
				if not redundant:
					borrow.policy_class = "coercion"
					return False
				borrow.policy_class = "redundant"
				operand = _operand_source_text(borrow)
				pname = None
				if param_names is not None and idx < len(param_names):
					pname = param_names[idx]
				pdef = self.type_table.get(param_ty)
				if pdef.kind is TypeKind.REF and pdef.param_types:
					_amp = "&mut " if bool(pdef.ref_mut) else "&"
					pty = _amp + self._pretty_type_name(pdef.param_types[0], current_module=current_module_name)
				else:
					pty = self._pretty_type_name(param_ty, current_module=current_module_name)
				slot = f"'{pname}: {pty}'" if pname else f"{idx + 1} of type '{pty}'"
				remedy = f"pass '{operand}' directly" if operand else "drop the borrow and pass the value directly"
				diagnostics.append(
					_tc_diag(
						message=(
							f"redundant borrow for parameter {slot}; {remedy} "
							f"— the parameter declaration spells the borrow"
						),
						code="E_REDUNDANT_ARG_BORROW",
						severity="error",
						phase="typecheck",
						span=getattr(borrow, "loc", span),
					)
				)
				return True

			if len(args) != len(param_types) or len(arg_types) != len(param_types):
				return list(arg_types), False
			updated_types = list(arg_types)
			had_error = False
			for idx, (param_ty, arg_ty, arg_expr) in enumerate(zip(param_types, arg_types, args)):
				if arg_ty is None:
					if self.type_table.get(param_ty).kind is TypeKind.INTERFACE and isinstance(arg_expr, H.HLambda):
						inst = self.type_table.get_interface_instance(param_ty)
						base_id = inst.base_id if inst is not None else param_ty
						base_def = self.type_table.interface_bases.get(base_id)
						if base_def is not None and base_def.name.startswith("Callback"):
							record_iface_coercion(arg_expr, param_ty)
							updated_types[idx] = param_ty
							continue
					ref_info = _ref_param_info(param_ty)
					if ref_info is None:
						continue
					ref_mut, inner = ref_info
					place_expr = place_expr_from_lvalue_expr(arg_expr)
					if place_expr is None:
						if ref_mut:
							# Bare `&mut`-formal auto-borrow of a non-place (rvalue) argument:
							# bind-first, SAME stable category as the explicit `&mut <rvalue>`
							# form (message stays context-appropriate).
							diagnostics.append(
								_mut_rvalue_binding_required_diag(
									"borrow requires an addressable place; bind to a local first",
									getattr(arg_expr, "loc", span),
								)
							)
							had_error = True
							continue
						borrow_expr = H.HBorrow(subject=arg_expr, is_mut=False, allow_rvalue=True)
						_assign_node_id(borrow_expr)
						args[idx] = borrow_expr
						updated_types[idx] = type_expr(borrow_expr)
						continue
					_assign_place_expr_ids(place_expr)
					if ref_mut:
						place = place_from_expr(place_expr, base_lookup=_receiver_base_lookup)
						_mut_fail = (_AUTOBORROW_MUT_GENERIC if place is None
						             else _autoborrow_mut_failure(place_expr, place))
						if _mut_fail is not None:
							diagnostics.append(
								_tc_diag(
									message=_mut_fail,
									severity="error",
									phase="typecheck",
									span=getattr(arg_expr, "loc", span),
								)
							)
							had_error = True
							continue
					borrow_expr = H.HBorrow(subject=place_expr, is_mut=ref_mut)
					_assign_node_id(borrow_expr)
					args[idx] = borrow_expr
					updated_types[idx] = type_expr(borrow_expr)
					continue
				if arg_ty is not None and arg_ty != param_ty and self.type_table.get(param_ty).kind is TypeKind.INTERFACE:
					inst = self.type_table.get_interface_instance(param_ty)
					base_id = inst.base_id if inst is not None else param_ty
					base_def = self.type_table.interface_bases.get(base_id)
					if base_def is not None and base_def.name.startswith("Callback") and isinstance(arg_expr, H.HLambda):
						continue
					if self.type_table.get(arg_ty).kind is TypeKind.INTERFACE:
						if iface_assignable(arg_ty, param_ty):
							record_iface_coercion(arg_expr, param_ty)
							updated_types[idx] = param_ty
							continue
					else:
						# Verify the implements relation BEFORE recording
						# (0.33.77): an unverified record used to surface
						# as a codegen ICE ("interface impl not found for
						# interface value"). Defer for unresolved/typevar
						# args; only reject concrete nominal/scalar args
						# with no impl.
						self._ensure_iface_impl_relation()
						_arg_cmp_v = _dealias_zero_param_type(arg_ty)
						_arg_rel_key = self._iface_rel_key(_arg_cmp_v)
						_param_inst_v = self.type_table.get_interface_instance(param_ty)
						if (
							not (_param_inst_v is not None and getattr(_param_inst_v, "type_args", None))
							and (self._iface_rel_key(param_ty), _arg_rel_key) not in self._iface_impl_pairs
							and (self._iface_rel_key(base_id), _arg_rel_key) not in self._iface_impl_pairs
							and not self.type_table.has_typevar(_arg_cmp_v)
							and self.type_table.get(_arg_cmp_v).kind in (TypeKind.STRUCT, TypeKind.VARIANT, TypeKind.SCALAR)
						):
							diagnostics.append(
								_tc_diag(
									message=(
										f"'{self._pretty_type_name(_arg_cmp_v, current_module=current_module_name)}' does not implement "
										f"interface '{self._pretty_type_name(param_ty, current_module=current_module_name)}'"
									),
									severity="error",
									phase="typecheck",
									span=getattr(arg_expr, "loc", span),
								)
							)
							had_error = True
							continue
						record_iface_coercion(arg_expr, param_ty)
						updated_types[idx] = param_ty
						continue
				if arg_ty is not None and arg_ty != param_ty:
					# Borrowed interface view (0.33.77): `&Concrete` widens
					# to `&Interface` when Concrete implements Interface.
					# Lowering materializes a non-owning fat view temp and
					# passes its address; the caller keeps ownership.
					_view_target = _borrowed_iface_view_target(param_ty, arg_ty)
					if _view_target is not None:
						if isinstance(arg_expr, H.HBorrow) and getattr(arg_expr, "source_written", False):
							# D7(a): borrow+widen — deletion would not
							# type-check, so the borrow is NOT redundant.
							arg_expr.policy_class = "coercion"
						record_borrowed_iface_coercion(arg_expr, _view_target)
						updated_types[idx] = param_ty
						continue
				ref_info = _ref_param_info(param_ty)
				if ref_info is None:
					# Symmetric arg coercion: &T → T (and &mut T → T)
					# when T is Copy or proves ConstShare.  Mirrors
					# borrowed field-projection auto-dup at
					# type_checker.py:8645-8646.  Inserts an explicit
					# deref HIR node; for non-Copy ConstShare T, also
					# wraps in `.const_share()` so HIR→MIR sees the
					# fully-resolved owned-value shape.
					arg_def = self.type_table.get(arg_ty)
					if (
						arg_def.kind is TypeKind.REF and arg_def.param_types
						and arg_def.param_types[0] == param_ty
					):
						# Idempotency: re-resolution passes can hand us
						# STALE arg_types against the already-mutated args
						# list — the slot may already hold the deref /
						# const_share wrap we synthesized (possibly REBUILT
						# by normalize, so no node identity survives).
						# Wrapping a second deref around a by-value node
						# would then "deref a non-reference". Skip when the
						# node's FRESH type already matches the formal.
						if isinstance(arg_expr, (H.HUnary, H.HMethodCall, H.HVar, H.HField, H.HIndex)):
							if type_expr(arg_expr, used_as_value=False) == param_ty:
								updated_types[idx] = param_ty
								continue
						inner = param_ty
						if self.type_table.copy_status(inner) is True or _proves_const_share(inner):
							deref_expr = H.HUnary(op=H.UnaryOp.DEREF, expr=arg_expr)
							_assign_node_id(deref_expr)
							coerced_ty = type_expr(deref_expr, expected_type=inner)
							if coerced_ty == inner:
								args[idx] = deref_expr
								updated_types[idx] = coerced_ty
								# For non-Copy ConstShare T, wrap the
								# deref node in `.const_share()` so
								# HIR→MIR sees the fully-resolved owned
								# shape.  Plain Copy T (Int, String,
								# etc.) needs no wrap — the deref load
								# itself produces an owned value
								# (the ownership pipeline retains via Copy
								# semantics for String).  Reuses the
								# `_implicit_const_share_marks` cell
								# directly rather than the
								# `_is_suppression_marked` helper
								# (peer-closure name resolution).
								if (
									self.type_table.copy_status(inner) is not True
									and _proves_const_share(inner)
								):
									wrap = H.HMethodCall(
										receiver=deref_expr,
										method_name="const_share",
										args=[],
										kwargs=[],
										origin="implicit_const_share",
										loc=getattr(arg_expr, "loc", Span()),
									)
									wrap.callsite_id = _alloc_callsite_id()
									_assign_node_id(wrap)
									_implicit_const_share_marks.discard(int(deref_expr.node_id))
									wrap_ty = type_expr(wrap)
									args[idx] = wrap
									updated_types[idx] = wrap_ty
					continue
				ref_mut, inner = ref_info
				if isinstance(arg_expr, H.HBorrow) and getattr(arg_expr, "source_written", False):
					if declared_ref_mask is not None and idx < len(declared_ref_mask):
						if declared_ref_mask[idx]:
							if _policy_classify_source_borrow(idx, arg_expr, arg_ty, param_ty, ref_mut, inner):
								had_error = True
								continue
						elif getattr(arg_expr, "policy_class", None) is None:
							# Mask-known-False = a POSITIVELY classified
							# generic-by-value formal — the borrow is the
							# argument value, not a spelling. Paths with NO
							# mask stamp nothing: an unclassified survivor
							# trips the totality validator instead of being
							# silently exempted.
							arg_expr.policy_class = "exempt"
				if arg_ty == param_ty:
					continue
				arg_def = self.type_table.get(arg_ty)
				if arg_def.kind is TypeKind.REF and arg_def.param_types:
					arg_inner = arg_def.param_types[0]
					if arg_inner == param_ty:
						# Idempotency: re-resolution passes can hand us
						# STALE arg_types against the already-mutated
						# args list — the slot already holds the deref
						# we synthesized (possibly REBUILT by normalize,
						# so no node marker survives), and wrapping a
						# second deref around it would deref INTO the
						# pointee (non-Copy pointees then fail the copy
						# gate). Structural check: an existing deref
						# that already types to the formal needs no
						# further coercion. Also covers a SOURCE-written
						# `f(*rr)` that already matches — same no-op.
						if isinstance(arg_expr, H.HUnary) and arg_expr.op is H.UnaryOp.DEREF:
							if type_expr(arg_expr) == param_ty:
								updated_types[idx] = param_ty
								continue
						# Allow implicit single deref for nested refs in call arguments,
						# e.g. passing &&T where &T is required.
						deref_expr = H.HUnary(op=H.UnaryOp.DEREF, expr=arg_expr)
						_assign_node_id(deref_expr)
						coerced_ty = type_expr(deref_expr, expected_type=param_ty)
						if coerced_ty == param_ty:
							args[idx] = deref_expr
							updated_types[idx] = coerced_ty
							continue
				if not (skip_first and idx == 0):
					if _try_borrow_coerce(idx, arg_ty, param_ty, arg_expr, ref_mut):
						continue
				if arg_ty != inner:
					continue
				place_expr = place_expr_from_lvalue_expr(arg_expr)
				if place_expr is None:
					if ref_mut:
						# Bare `&mut`-formal auto-borrow of a non-place (rvalue) argument:
						# bind-first, SAME stable category as the explicit `&mut <rvalue>`
						# form (message stays context-appropriate).
						diagnostics.append(
							_mut_rvalue_binding_required_diag(
								"borrow requires an addressable place; bind to a local first",
								getattr(arg_expr, "loc", span),
							)
						)
						had_error = True
						continue
					borrow_expr = H.HBorrow(subject=arg_expr, is_mut=False, allow_rvalue=True)
					_assign_node_id(borrow_expr)
					args[idx] = borrow_expr
					updated_types[idx] = type_expr(borrow_expr)
					continue
				_assign_place_expr_ids(place_expr)
				if ref_mut:
					place = place_from_expr(place_expr, base_lookup=_receiver_base_lookup)
					_mut_fail = (_AUTOBORROW_MUT_GENERIC if place is None
					             else _autoborrow_mut_failure(place_expr, place))
					if _mut_fail is not None:
						diagnostics.append(
							_tc_diag(
								message=_mut_fail,
								severity="error",
								phase="typecheck",
								span=getattr(arg_expr, "loc", span),
							)
						)
						had_error = True
						continue
				# Idempotent synthesis keyed on (call node, slot): calls can
				# be resolved more than once (speculative + final passes), and
				# a fresh HBorrow per pass would self-conflict in the
				# same-statement borrow window. Distinct slots stay distinct so
				# genuine same-place conflicts (f(a, a) at two &mut params)
				# are still caught.
				_cached = synth_cache.get(idx) if synth_cache is not None else None
				if _cached is not None and _cached.is_mut == ref_mut:
					args[idx] = _cached
					updated_types[idx] = type_expr(_cached)
					continue
				borrow_expr = H.HBorrow(subject=place_expr, is_mut=ref_mut)
				_assign_node_id(borrow_expr)
				# Same-statement window identity: speculative resolution (UFCS
				# probes, overload retries) clones call nodes but SHARES the
				# argument children, so a fresh borrow per attempt would
				# self-conflict. The window keys synthesized borrows by the
				# ORIGINAL argument node — stable across probe clones, and
				# still distinct for genuinely distinct arguments (f(a, a)
				# has two HVar occurrences → two keys → conflict preserved).
				_origin_id = getattr(arg_expr, "node_id", None)
				if _origin_id is not None:
					borrow_expr._ab_origin_arg = _origin_id
				if synth_cache is not None:
					synth_cache[idx] = borrow_expr
				args[idx] = borrow_expr
				updated_types[idx] = type_expr(borrow_expr)
			return updated_types, had_error
		# Ref origin tracking (MVP escape policy):
		#
		# When a binding has a reference type, record whether it is ultimately
		# derived from a single reference *parameter* binding. This lets us enforce
		# "return refs only derived from a ref param" without a full lifetime model.
		#
		# Value is the binding_id of the originating ref param, or None when the
		# reference points at local/temporary storage.
		ref_origin_param: Dict[int, Optional[int]] = {}
		# Inferred-lambda return reconciliation state.  While a lambda BODY is
		# being typed, the innermost lambda's collector sits on top of this
		# stack and `type_stmt(HReturn)` records each return's ONE-PASS
		# effective type into it as `(has_value, effective_type, span)`.
		# A nested HLambda pushes its own list (function boundary — its
		# returns never enter the outer lambda's observations); named
		# functions and the standalone hidden-function re-check see an EMPTY
		# stack and record nothing.  The collector is ephemeral inference
		# state only: reconciliation reads these captured results and never
		# re-types a return expression.
		lambda_return_observation_stack: list[list[tuple[bool, TypeId, Span]]] = []
		def _same_normalized_type(lhs: TypeId, rhs: TypeId) -> bool:
			# One equality for the return contract: TypeId identity, else
			# normalized type-key equality (package FORWARD_NOMINAL
			# placeholders, alias chains).  Shared by `_type_return_value`'s
			# mismatch ladder and inferred-lambda return reconciliation.
			if lhs == rhs:
				return True
			try:
				return _normalize_type_key(type_key_from_typeid(self.type_table, lhs)) == _normalize_type_key(
					type_key_from_typeid(self.type_table, rhs)
				)
			except Exception:
				return False
		# Both checks keep the storage type in binding_types. The capture
		# mode supplies the body binding, including after extraction to a
		# hidden function where the enclosing HLambda is no longer present.
		explicit_capture_stack: list[Mapping[int, str]] = []

		def _capture_binding_type(kind: str, storage_ty: TypeId) -> TypeId:
			if kind == "ref_mut":
				return self.type_table.ensure_ref_mut(storage_ty)
			if kind == "ref":
				return self.type_table.ensure_ref(storage_ty)
			return storage_ty

		if preseed_explicit_capture_kinds:
			explicit_capture_stack.append(preseed_explicit_capture_kinds)
			for bid, kind in preseed_explicit_capture_kinds.items():
				if bid in binding_types and bid in binding_names:
					scope_env[-1][binding_names[bid]] = _capture_binding_type(kind, binding_types[bid])

		def _explicit_capture_kind(binding_id: int | None) -> str | None:
			if binding_id is None:
				return None
			for scope in reversed(explicit_capture_stack):
				kind = scope.get(binding_id)
				if kind is not None:
					return kind
			return None
		# Owner-aliased (transaction-aware) sinks — see FnCheckState above.
		diagnostics = fn_state.diagnostics
		deferred_guard_diags: Dict[DeferredGuardKey, List[Diagnostic]] = {}
		guard_outcomes: Dict[GuardKey, ProofStatus] = {}
		call_resolutions = fn_state.call_resolutions
		call_info_by_callsite_id = fn_state.call_info_by_callsite_id
		callsite_owner_node_id = fn_state.callsite_owner_node_id
		fnptr_consts_by_node_id = fn_state.fnptr_consts_by_node_id
		instantiations_by_callsite_id = fn_state.instantiations_by_callsite_id
		instantiations_by_node_id = fn_state.instantiations_by_node_id
		unknown_cause_by_binding = fn_state.unknown_cause_by_binding
		unknown_cause_by_node = fn_state.unknown_cause_by_node

		def _mark_binding_unknown_cause(binding_id: int | None, category: str, producer_node_id: int | None = None) -> None:
			# A binding is marked ONLY when its current Unknown is causally
			# explained by a specific primary failure — never inferred from
			# "some earlier diagnostic exists".  Preseeded Unknown bindings
			# are never seeded automatically.
			if binding_id is not None:
				unknown_cause_by_binding[int(binding_id)] = (category, producer_node_id)

		def _clear_binding_unknown_cause(binding_id: int | None) -> None:
			if binding_id is not None:
				unknown_cause_by_binding.pop(int(binding_id), None)

		def _binding_has_unknown_cause(binding_id: int | None) -> bool:
			return binding_id is not None and int(binding_id) in unknown_cause_by_binding

		def _mark_node_unknown_cause(node_id: int | None, category: str) -> None:
			if node_id is not None:
				unknown_cause_by_node[int(node_id)] = (category, node_id)

		def _node_has_unknown_cause(node_id: int | None) -> bool:
			return node_id is not None and int(node_id) in unknown_cause_by_node

		def _expr_unknown_is_caused(expr: object) -> bool:
			# EXACT causal predicate for an Unknown-typed value: the
			# expression node carries a propagated cause, or it is a direct
			# HVar read of a caused binding.  Anything else stays a
			# tripwire (fail toward diagnosing).
			if _node_has_unknown_cause(getattr(expr, "node_id", None)):
				return True
			if isinstance(expr, H.HVar) and _binding_has_unknown_cause(getattr(expr, "binding_id", None)):
				return True
			if (
				isinstance(expr, getattr(H, "HPlaceExpr", ()))
				and not getattr(expr, "projections", None)
			):
				# A projection-less canonical place (normalized move/borrow
				# operand) is a pure read wrapper over its base — exactly as
				# transparent as the bare HVar.  Projected places stay
				# tripwire (a field of a caused Unknown is NOT explained).
				return _expr_unknown_is_caused(expr.base)
			return False
		trait_worlds = getattr(self.type_table, "trait_worlds", {}) or {}
		def _world_has_trait_data(world: TraitWorld) -> bool:
			return bool(
				world.traits
				or world.impls
				or world.requires_by_struct
				or world.requires_by_fn
			)
		has_trait_worlds = isinstance(trait_worlds, dict) and any(
			_world_has_trait_data(world) for world in trait_worlds.values()
		)
		linked = linked_world
		if linked is None and has_trait_worlds:
			linked = link_trait_worlds(trait_worlds)
		global_trait_world: TraitWorld | None = linked.global_world if linked is not None else None
		visible_trait_world: TraitWorld | None = None
		if linked is not None and visible_modules is not None:
			module_name_by_id: dict[ModuleId, str] = {}
			if callable_registry is not None and signatures_by_id is not None:
				for fn_key, sig in signatures_by_id.items():
					decl = callable_registry.get_by_fn_id(fn_key)
					mod_name = getattr(sig, "module", None)
					if decl is None or mod_name is None:
						continue
					prev = module_name_by_id.get(decl.module_id)
					if prev is None:
						module_name_by_id[decl.module_id] = mod_name
					elif prev != mod_name:
						# Keep the first mapping; conflicting module ids are a bug upstream.
						module_name_by_id[decl.module_id] = prev
			visible_names: list[str] = []
			missing_modules: list[ModuleId] = []
			for mid in visible_modules:
				chain = visibility_provenance.get(mid)
				if chain:
					visible_names.append(chain[-1])
				elif current_module_name is not None and mid == current_module:
					visible_names.append(current_module_name)
				elif mid in module_name_by_id:
					visible_names.append(module_name_by_id[mid])
				else:
					missing_modules.append(mid)
			if missing_modules:
				if visibility_provenance:
					diagnostics.append(
						_tc_diag(
							message=(
								"internal: missing visibility provenance for module ids "
								+ ", ".join(str(mid) for mid in missing_modules)
							),
							severity="error",
							span=Span.from_loc(getattr(body, "loc", None)),
						)
					)
			if not visible_names and current_module_name is not None:
				visible_names.append(current_module_name)
			visible_trait_world = linked.visible_world(visible_names)
		default_package = getattr(self.type_table, "package_id", None)
		module_packages = getattr(self.type_table, "module_packages", None)
		require_env_local = require_env
		if require_env_local is None and linked_world is not None:
			require_env_local = build_require_env(linked_world, default_package=default_package, module_packages=module_packages or {})
		if require_env_local is None and has_trait_worlds:
			require_env_local = RequireEnv(
				requires_by_fn={},
				requires_by_struct={},
				default_package=default_package,
				module_packages=module_packages or {},
			)
		type_param_map: dict[str, TypeParamId] = {}
		type_param_names: dict[TypeParamId, str] = {}
		fn_require_assumed: set[tuple[object, TraitKey]] = set()
		if preseed_type_params:
			for _name, _tid in preseed_type_params.items():
				type_param_map[_name] = _tid

		def _require_for_fn(fid: FunctionId) -> parser_ast.TraitExpr | None:
			if require_env_local is not None:
				return require_env_local.requires_by_fn.get(fid)
			return None

		def _require_for_struct(key: TypeKey) -> parser_ast.TraitExpr | None:
			if require_env_local is not None:
				return require_env_local.requires_by_struct.get(key)
			return None

		def _collect_trait_is(expr: parser_ast.TraitExpr, out: list[parser_ast.TraitIs]) -> None:
			if isinstance(expr, parser_ast.TraitIs):
				out.append(expr)
				return
			if isinstance(expr, (parser_ast.TraitAnd, parser_ast.TraitOr)):
				_collect_trait_is(expr.left, out)
				_collect_trait_is(expr.right, out)
				return
			if isinstance(expr, parser_ast.TraitNot):
				_collect_trait_is(expr.expr, out)

		def _extract_conjunctive_facts(expr: parser_ast.TraitExpr) -> list[parser_ast.TraitIs]:
			if isinstance(expr, parser_ast.TraitIs):
				return [expr]
			if isinstance(expr, parser_ast.TraitAnd):
				return _extract_conjunctive_facts(expr.left) + _extract_conjunctive_facts(expr.right)
			if isinstance(expr, (parser_ast.TraitOr, parser_ast.TraitNot)):
				return []
			return []

		def _subject_name(subject: object) -> str | None:
			if isinstance(subject, parser_ast.SelfRef):
				return "Self"
			if isinstance(subject, parser_ast.TypeNameRef):
				return subject.name
			if isinstance(subject, str):
				return subject
			return None

		def _subject_lookup_key(subject: object) -> object:
			name = _subject_name(subject)
			return name if name is not None else subject

		def _is_self_subject(subject: object) -> bool:
			return isinstance(subject, parser_ast.SelfRef) or subject == "Self"

		def _resolve_trait_subjects_for_type_params(
			expr: parser_ast.TraitExpr,
			map_by_name: dict[str, TypeParamId],
		) -> parser_ast.TraitExpr:
			if isinstance(expr, parser_ast.TraitIs):
				subj_name = _subject_name(expr.subject)
				if subj_name is not None and subj_name in map_by_name:
					return parser_ast.TraitIs(
						loc=expr.loc,
						subject=map_by_name[subj_name],
						trait=expr.trait,
					)
				return expr
			if isinstance(expr, parser_ast.TraitAnd):
				return parser_ast.TraitAnd(
					loc=expr.loc,
					left=_resolve_trait_subjects_for_type_params(expr.left, map_by_name),
					right=_resolve_trait_subjects_for_type_params(expr.right, map_by_name),
				)
			if isinstance(expr, parser_ast.TraitOr):
				return parser_ast.TraitOr(
					loc=expr.loc,
					left=_resolve_trait_subjects_for_type_params(expr.left, map_by_name),
					right=_resolve_trait_subjects_for_type_params(expr.right, map_by_name),
				)
			if isinstance(expr, parser_ast.TraitNot):
				return parser_ast.TraitNot(
					loc=expr.loc,
					expr=_resolve_trait_subjects_for_type_params(expr.expr, map_by_name),
				)
			return expr

		def _normalize_type_key(key: object) -> object:
			if isinstance(key, TypeKey):
				return normalize_type_key(
					key,
					module_name=current_module_name,
					default_package=getattr(self.type_table, "package_id", None),
					module_packages=getattr(self.type_table, "module_packages", None),
				)
			return key

		def _type_key_label(key: object) -> str:
			pkg = getattr(key, "package_id", None)
			module = getattr(key, "module", None)
			name = getattr(key, "name", "")
			base = f"{module}.{name}" if module else name
			if pkg:
				base = f"{pkg}::{base}"
			args = getattr(key, "args", None) or ()
			if not args:
				return base
			inner = ", ".join(_type_key_label(a) for a in args)
			return f"{base}<{inner}>"

		def _trait_label(trait_key: TraitKey) -> str:
			base = f"{trait_key.module}.{trait_key.name}" if trait_key.module else trait_key.name
			if trait_key.package_id and not base.startswith(f"{trait_key.package_id}."):
				return f"{trait_key.package_id}::{base}"
			return base

		def _trait_expr_label(expr: parser_ast.TraitExpr) -> str:
			if isinstance(expr, parser_ast.TraitIs):
				subj = expr.subject
				subj_name = _subject_name(subj)
				if subj_name is None:
					if isinstance(subj, TypeParamId):
						subj_name = type_param_names.get(subj, "T")
					elif isinstance(subj, TypeKey):
						subj_name = _type_key_label(subj)
					else:
						subj_name = str(subj)
				trait_key = trait_key_from_expr(
					expr.trait,
					default_module=current_module_name,
					default_package=default_package,
					module_packages=module_packages,
				)
				return f"{subj_name} is {_trait_label(trait_key)}"
			if isinstance(expr, parser_ast.TraitAnd):
				return f"({_trait_expr_label(expr.left)} and {_trait_expr_label(expr.right)})"
			if isinstance(expr, parser_ast.TraitOr):
				return f"({_trait_expr_label(expr.left)} or {_trait_expr_label(expr.right)})"
			if isinstance(expr, parser_ast.TraitNot):
				return f"not ({_trait_expr_label(expr.expr)})"
			return "<trait expr>"

		def _type_has_typevar(ty_id: TypeId) -> bool:
			seen: set[TypeId] = set()
			stack = [ty_id]
			while stack:
				cur = stack.pop()
				if cur in seen:
					continue
				seen.add(cur)
				td = self.type_table.get(cur)
				if td.kind is TypeKind.TYPEVAR:
					return True
				inst = None
				if td.kind is TypeKind.STRUCT:
					inst = self.type_table.get_struct_instance(cur)
				elif td.kind is TypeKind.VARIANT:
					inst = self.type_table.get_variant_instance(cur)
				elif td.kind is TypeKind.INTERFACE:
					inst = self.type_table.get_interface_instance(cur)
				if inst is not None:
					stack.extend(list(inst.type_args))
				for child in getattr(td, "param_types", []) or []:
					stack.append(child)
			return False

		def _is_zero_sized_type(ty_id: TypeId) -> bool:
			seen: set[TypeId] = set()
			stack = [ty_id]
			while stack:
				cur = stack.pop()
				if cur in seen:
					continue
				seen.add(cur)
				td = self.type_table.get(cur)
				if td.kind in (TypeKind.TYPEVAR, TypeKind.SCALAR, TypeKind.REF, TypeKind.RAW_PTR, TypeKind.ARRAY, TypeKind.ERROR, TypeKind.VARIANT, TypeKind.FNRESULT):
					return False
				if td.kind is TypeKind.STRUCT:
					if not td.param_types:
						continue
					stack.extend(list(td.param_types))
					continue
				return False
			return True

		def _check_shift_literal_count(count: H.HExpr, operand_ty: TypeId | None) -> None:
			"""Reject a shift whose count is written as an integer literal at or
			above the operand's bit width (spec 3.1.1).  Any other count is
			accepted: lowering makes an over-wide one yield 0."""
			if operand_ty not in (self._uint, self._uint64):
				return
			if not isinstance(count, (H.HLiteralInt, H.HLiteralUint, H.HLiteralUint64)):
				return
			width = 64 if operand_ty == self._uint64 else self.type_table.word_bits
			if count.value < width:
				return
			diagnostics.append(
				_tc_diag(
					message=f"shift count {count.value} is out of range: '{self.type_table.get(operand_ty).name}' is {width} bits wide, so a literal count must be less than {width}",
					severity="error",
					span=getattr(count, "loc", Span()),
					code="E-SHIFT-COUNT-RANGE",
				)
			)

		def _reject_zst_array(elem: TypeId, *, span: Span) -> bool:
			if _is_zero_sized_type(elem):
				diagnostics.append(
					_tc_diag(
						message="arrays of zero-sized element types are not supported in v1",
						code="E_ARRAY_ZST_UNSUPPORTED",
						severity="error",
						span=span,
					)
				)
				return True
			return False

		def _is_map_like_target_type(ty_id: TypeId | None) -> bool:
			if ty_id is None:
				return False
			td = self.type_table.get(ty_id)
			# v1 map literal typing bridge:
			# accept explicit targets named like map containers until a dedicated
			# map-literal desugaring/typeclass path lands.
			if td.name in {"Map", "HashMap", "HashMapCore", "TreeMap"}:
				return True
			return False

		# TypeIds temporarily exempt from Copy enforcement.  Used when an array
		# element is being accessed for field projection (entries[i].name) — the
		# element itself doesn't need to be Copy, only the projected field does.
		_suppress_copy_type_ids: set = set()

		# Phase 5 implicit ConstShare duplication — node_ids of HVar/HPlaceExpr
		# reads at value-position sites where the type is non-Copy but proves
		# `shareable.ConstShare`.  Recorded by `_require_copy_value` so its
		# parent slot (HLet.value, HReturn.value, HCall.args[i], etc.) can
		# wrap with `HMethodCall(receiver=..., method_name="const_share")`
		# and re-route through `resolve_method_call`.  The wrapped call runs
		# through the same call-resolution path user-written `.const_share()`
		# does, so call_info / callsite_id tables are populated identically
		# and HIR→MIR sees a fully-resolved call.  See
		# `lang/tests/driver/test_const_share_phase5_implicit_duplication.py`.
		_implicit_const_share_marks: set[int] = set()

		def _proves_const_share(ty_id: TypeId | None) -> bool:
			"""Returns True iff `ty_id` proves `std.core.shareable.ConstShare`
			in the current function's visible trait world."""
			if ty_id is None:
				return False
			if linked is None:
				return False
			if global_trait_world is None and visible_trait_world is None:
				return False
			cs_key = None
			search_world = visible_trait_world if visible_trait_world is not None else global_trait_world
			if search_world is None:
				return False
			for k in getattr(search_world, "traits", {}).keys():
				if k.module == "std.core.shareable" and k.name == "ConstShare":
					cs_key = k
					break
			if cs_key is None:
				return False
			try:
				ty_key = type_key_from_typeid(self.type_table, ty_id)
			except Exception:
				return False
			env = TraitEnv(
				default_module=current_module_name,
				default_package=default_package,
				module_packages=module_packages or {},
				type_table=self.type_table,
			)
			res = prove_is(search_world, env, {}, ty_key, cs_key)
			return res.status is ProofStatus.PROVED

		def _ref_to_value_coerce_applies(ref_ty: TypeId | None, inner_ty: TypeId | None) -> bool:
			"""True iff `ref_ty` is `&T`, `inner_ty == T`, and `T` is
			`Copy` or proves `ConstShare`.  Companion to
			`_can_ref_to_value_coerce` (used by the call-arg coercion
			path at line ~2256); this primitive lets non-call slots —
			`let`/`var` init, `return` value, binary-op operand —
			share the same Copy/ConstShare gate without going through
			the call-arg signature shape.
			"""
			if ref_ty is None or inner_ty is None:
				return False
			rd = self.type_table.get(ref_ty)
			if rd.kind is not TypeKind.REF or not rd.param_types:
				return False
			if rd.param_types[0] != inner_ty:
				return False
			return self.type_table.copy_status(inner_ty) is True or _proves_const_share(inner_ty)

		def _slot_type_mismatch_message(slot: str, have_ty: TypeId, declared_ty: TypeId) -> str:
			"""Message for a value that does not fit its declared slot
			(`slot` is "return" or "initializer").  A `&T` offered to an
			owned `T` slot was refused by `_ref_to_value_coerce_applies`
			because `T` may not be duplicated: say so, instead of naming
			the reference."""
			have = self.type_table.get(have_ty)
			if have.kind is TypeKind.REF and list(have.param_types or []) == [declared_ty] and self.type_table.copy_status(declared_ty) is False:
				return f"cannot copy value of type '{self._pretty_type_name(declared_ty, current_module=current_module_name)}' (use move <expr>)"
			return f"{slot} type '{self._pretty_type_name(have_ty, current_module=current_module_name)}' does not match declared type '{self._pretty_type_name(declared_ty, current_module=current_module_name)}'"

		def _rewrite_ref_to_value(expr: H.HExpr, inner_ty: TypeId) -> H.HExpr | None:
			"""Wrap `expr` (whose type is `&inner_ty`) into an
			`HUnary(DEREF, expr)` value-position expression of type
			`inner_ty`.  For non-Copy ConstShare `inner_ty`, wrap the
			deref in `.const_share()` so the produced value owns a
			fresh share (mirrors the 0.31.68 call-arg path).
			Returns the rewritten node, or `None` if the synthesized
			deref didn't type as `inner_ty` (defensive — should not
			happen given `_ref_to_value_coerce_applies` already
			vetted the shape).
			"""
			deref_expr = H.HUnary(op=H.UnaryOp.DEREF, expr=expr)
			_assign_node_id(deref_expr)
			coerced_ty = type_expr(deref_expr, expected_type=inner_ty)
			if coerced_ty != inner_ty:
				return None
			if (
				self.type_table.copy_status(inner_ty) is not True
				and _proves_const_share(inner_ty)
			):
				wrap = H.HMethodCall(
					receiver=deref_expr,
					method_name="const_share",
					args=[],
					kwargs=[],
					origin="implicit_const_share",
					loc=getattr(expr, "loc", Span()),
				)
				wrap.callsite_id = _alloc_callsite_id()
				_assign_node_id(wrap)
				_implicit_const_share_marks.discard(int(deref_expr.node_id))
				type_expr(wrap)
				return wrap
			return deref_expr

		def _require_copy_value(
			ty_id: TypeId | None,
			*,
			span: Span,
			name: str | None = None,
			used_as_value: bool = True,
			expr: object | None = None,
		) -> None:
			if not used_as_value:
				return
			if ty_id is not None and ty_id in _suppress_copy_type_ids:
				return
			if ty_id is None:
				return
			td = self.type_table.get(ty_id)
			if td.kind is TypeKind.TYPEVAR:
				# Defer Copy requirements for unresolved type parameters to instantiation.
				return
			if ty_id == self._unknown and _expr_unknown_is_caused(expr):
				# Cascade suppression by EXACT causal provenance: this
				# specific Unknown is explained by an already-diagnosed
				# primary on THIS binding/expression (rejected capturing
				# lambda, unknown name, propagated poison) — "cannot copy:
				# type 'Unknown'" over it is noise.  An Unknown WITHOUT a
				# recorded cause stays the last-line tripwire, regardless of
				# unrelated earlier diagnostics.
				return
			copy_status = self.type_table.copy_status(ty_id)
			if copy_status is True:
				return
			# Phase 5 implicit ConstShare duplication.  Non-Copy values that
			# prove `shareable.ConstShare` are accepted at value-position
			# binding-reads instead of erroring "use move"; a parent slot
			# that cares (HLet.value, HReturn.value, HCall.args[i], etc.)
			# wraps the marked node into `HMethodCall(receiver=...,
			# method_name="const_share")` and re-routes through the normal
			# call resolver.  Trigger condition is purely type-based
			# (no liveness): explicit `move` is the user's escape hatch
			# (HMove sets used_as_value=False, so this hook never fires
			# under move; same for borrows).  Marker uses node_id so
			# the parent slot can match by identity, which survives
			# Python attribute mutations elsewhere in typecheck.
			if (
				copy_status is False
				and expr is not None
				and getattr(expr, "node_id", None) is not None
				and _proves_const_share(ty_id)
			):
				_implicit_const_share_marks.add(int(expr.node_id))
				return
			# G4: route binder name through user_facing_binding_name so
			# the internal `__match_binder_.<n>_<src>` form never leaks
			# into copy diagnostics for match-arm binders.
			user_name = user_facing_binding_name(name) if name else name
			if copy_status is None:
				pretty = self._pretty_type_name(ty_id, current_module=current_module_name)
				reason = self.type_table.copy_unknown_reason(ty_id)
				if user_name:
					msg = f"cannot copy '{user_name}': type '{pretty}' Copy is unknown ({reason})"
				else:
					msg = f"cannot copy value of type '{pretty}': Copy is unknown ({reason})"
				diagnostics.append(
					_tc_diag(
						message=msg,
						code="E-COPY-UNKNOWN",
						severity="error",
						span=span,
					)
				)
				return
			pretty = self._pretty_type_name(ty_id, current_module=current_module_name)
			if user_name:
				msg = f"cannot copy '{user_name}': type '{pretty}' is not Copy (use move {user_name})"
			else:
				msg = f"cannot copy value of type '{pretty}' (use move <expr>)"
			diagnostics.append(
				_tc_diag(
					message=msg,
					severity="error",
					span=span,
				)
			)

		def _contains_interface_value(ty_id: TypeId | None, _seen: set | None = None) -> bool:
			"""True if `ty_id` is an INTERFACE value or transitively contains one
			by value (struct/variant fields, array elements).

			Mirrors the recursion of codegen's `_emit_copy_value`: INTERFACE is
			the kind that recursion cannot copy (no clone hook for dynamic
			payloads), so a field holding one gets its own guidance.
			References/pointers to interfaces are fine — the pointer itself is
			trivially copyable.
			"""
			if ty_id is None:
				return False
			seen = _seen if _seen is not None else set()
			if ty_id in seen:
				return False
			seen.add(ty_id)
			td = self.type_table.get(ty_id)
			if td.kind is TypeKind.INTERFACE:
				return True
			if td.kind is TypeKind.STRUCT:
				inst = self.type_table.get_struct_instance(ty_id)
				fields = list(inst.field_types) if inst is not None else list(td.param_types or [])
				return any(_contains_interface_value(f, seen) for f in fields)
			if td.kind is TypeKind.VARIANT:
				inst = self.type_table.get_variant_instance(ty_id)
				if inst is None:
					return False
				return any(
					_contains_interface_value(f, seen)
					for arm in inst.arms
					for f in (arm.field_types or [])
				)
			if td.kind is TypeKind.ARRAY and td.param_types:
				return _contains_interface_value(td.param_types[0], seen)
			return False

		def _owned_field_text(expr: H.HExpr) -> str | None:
			"""Source text of a field chain rooted at a binding (`h.res`, `xs[..].res`); None when the root is a
			temporary, which has no name to borrow or replace through."""
			if isinstance(expr, H.HVar):
				return user_facing_binding_name(expr.name)
			if isinstance(expr, H.HField):
				subject = _owned_field_text(expr.subject)
				return None if subject is None else f"{subject}.{expr.name}"
			if isinstance(expr, H.HIndex):
				subject = _owned_field_text(expr.subject)
				return None if subject is None else f"{subject}[..]"
			if isinstance(expr, H.HUnary) and expr.op is H.UnaryOp.DEREF:
				subject = _owned_field_text(expr.expr)
				return None if subject is None else f"(*{subject})"
			return None

		def _owned_field_must_copy(ty: TypeId) -> bool:
			"""True when a by-value use of a field of type `ty` needs a Copy check now.  A type with an unresolved type
			parameter is checked in each instantiation instead."""
			return ty != self._unknown and self.type_table.copy_status(ty) is not True and not self.type_table.has_typevar(ty)

		def _field_read_through_ref(expr: H.HField) -> bool:
			"""True when a step of the already-typed field chain `expr` goes through a reference."""
			node = expr.subject
			while True:
				ty = expr_types.get(node.node_id)
				if ty is not None and self.type_table.get(ty).kind is TypeKind.REF:
					return True
				if not isinstance(node, (H.HField, H.HIndex)):
					return isinstance(node, H.HUnary) and node.op is H.UnaryOp.DEREF
				node = node.subject

		def _require_owned_field_copy(expr: H.HField, field_ty: TypeId, *, span: Span) -> None:
			"""A by-value read of `expr` (a field of a value owned here, not reached through a reference) must
			duplicate the field: the subject keeps it and still destroys it.  Only a Copy type may be duplicated
			(spec §1.3, §4.1), and moving one field out is not supported (§4.13.1)."""
			status = self.type_table.copy_status(field_ty)
			if status is True or (status is None and not _contains_interface_value(field_ty)):
				# Copy: accepted.  Undecided: the general rule defers it to the instantiation or reports it.
				_require_copy_value(field_ty, span=span)
				return
			pretty = self._pretty_type_name(field_ty, current_module=current_module_name)
			place = _owned_field_text(expr)
			if _contains_interface_value(field_ty):
				code = "E_IFACE_FIELD_COPY"
				message = (
					f"cannot copy field '{expr.name}' out of an owned struct: type "
					f"'{pretty}' contains an interface value, which is not Copy and "
					"cannot be cloned. Borrow the field, call through it directly "
					f"(e.g. subject.{expr.name}.method(...)), move the whole struct, or take the field with std.mem.replace"
				)
			else:
				code = "E_OWNED_FIELD_COPY"
				if place is None:
					hint = f"bind the whole value with var first, then borrow its field or take it with std.mem.replace(value.{expr.name}, <new value>)"
				else:
					hint = f"borrow it with &{place}, move the whole struct, or take the field with std.mem.replace({place}, <new value>)"
				message = f"cannot copy field '{place or expr.name}': type '{pretty}' is not Copy ({hint})"
			# One read can be judged twice: an expression may be typed again, and a call judges its operands.
			if not any(d.code == code and d.span == span and d.message == message for d in diagnostics):
				diagnostics.append(_tc_diag(message=message, severity="error", code=code, span=span))

		def _require_int_index_type(idx_ty: TypeId | None, *, span: Span) -> bool:
			if idx_ty is None:
				return True
			td_idx = self.type_table.get(idx_ty)
			if td_idx.kind is not TypeKind.TYPEVAR and idx_ty != self._int:
				diagnostics.append(
					_tc_diag(
						message="array index must be an Int",
						severity="error",
						span=span,
					)
				)
				return False
			return True

		def _array_element_type(container_ty: TypeId | None, *, span: Span) -> TypeId | None:
			if container_ty is None:
				return None
			td = self.type_table.get(container_ty)
			if td.kind is TypeKind.REF and td.param_types:
				td = self.type_table.get(td.param_types[0])
			if td.kind is TypeKind.ARRAY and td.param_types:
				return td.param_types[0]
			diagnostics.append(
				_tc_diag(
					message="indexing requires an Array value",
					severity="error",
					span=span,
				)
			)
			return None

		def _deref_inner_type(ptr_ty: TypeId | None, *, span: Span) -> TypeId | None:
			if ptr_ty is None:
				return None
			td = self.type_table.get(ptr_ty)
			if td.kind is not TypeKind.REF or not td.param_types:
				diagnostics.append(
					_tc_diag(
						message="deref requires a reference value",
						severity="error",
						span=span,
					)
				)
				return None
			return td.param_types[0]

		self_type_id: TypeId | None = None

		def _guard_assumptions(
			expr: parser_ast.TraitExpr,
			*,
			subst: dict[object, object],
		) -> set[tuple[object, TraitKey]]:
			out: set[tuple[object, TraitKey]] = set()
			for atom in _extract_conjunctive_facts(expr):
				subj = atom.subject
				trait_key = trait_key_from_expr(
					atom.trait,
					default_module=current_module_name,
					default_package=default_package,
					module_packages=module_packages,
				)
				if _is_self_subject(subj):
					if self_type_id is None:
						continue
					subj_type_id = self_type_id
					subj_def = self.type_table.get(subj_type_id)
					if subj_def.kind is TypeKind.REF and subj_def.param_types:
						subj_type_id = subj_def.param_types[0]
					self_def = self.type_table.get(subj_type_id)
					if self_def.kind is TypeKind.TYPEVAR and self_def.type_param_id is not None:
						out.add((self_def.type_param_id, trait_key))
						tp_name = type_param_names.get(self_def.type_param_id)
						ty_id = self.type_table.ensure_typevar(self_def.type_param_id, name=tp_name)
						key = _normalize_type_key(type_key_from_typeid(self.type_table, ty_id))
						out.add((key, trait_key))
					else:
						key = _normalize_type_key(type_key_from_typeid(self.type_table, subj_type_id))
						out.add((key, trait_key))
					continue
				if isinstance(subj, TypeParamId):
					out.add((subj, trait_key))
					tp_name = type_param_names.get(subj)
					ty_id = self.type_table.ensure_typevar(subj, name=tp_name)
					key = _normalize_type_key(type_key_from_typeid(self.type_table, ty_id))
					out.add((key, trait_key))
					continue
				lookup_key = _subject_lookup_key(subj)
				key = subst.get(lookup_key)
				if key is not None:
					out.add((key, trait_key))
				elif isinstance(subj, TypeKey):
					out.add((_normalize_type_key(subj), trait_key))
			return out

		guard_trait_scopes: list[list[TraitKey]] = []

		def _with_guard_assumptions(assumed: set[tuple[object, TraitKey]], block: H.HBlock) -> None:
			if not assumed:
				type_block(block)
				return
			added = {a for a in assumed if a not in fn_require_assumed}
			if added:
				fn_require_assumed.update(added)
			guard_traits = sorted({trait for _subj, trait in assumed}, key=_trait_label)
			if guard_traits:
				guard_trait_scopes.append(guard_traits)
			try:
				type_block(block)
			finally:
				for item in added:
					fn_require_assumed.discard(item)
				if guard_traits:
					guard_trait_scopes.pop()

		def _guard_key(expr: H.HTraitExpr) -> GuardKey:
			return int(getattr(expr, "node_id", 0) or 0)

		def _type_block_defer_diags(
			block: H.HBlock,
			*,
			guard_key: GuardKey,
			branch: str,
			assumed: set[tuple[object, TraitKey]] | None = None,
		) -> None:
			start = len(diagnostics)
			if assumed:
				_with_guard_assumptions(assumed, block)
			else:
				type_block(block)
			if len(diagnostics) > start:
				key = (guard_key, branch)
				deferred_guard_diags.setdefault(key, []).extend(diagnostics[start:])
				del diagnostics[start:]

		sig: FnSignature | None = None
		if signatures_by_id is not None:
			sig = signatures_by_id.get(fn_id)
			if sig is not None:
				for p in (list(getattr(sig, "impl_type_params", []) or []) + list(getattr(sig, "type_params", []) or [])):
					if p.name not in type_param_map:
						type_param_map[p.name] = p.id
				type_param_names = {p.id: p.name for p in (list(getattr(sig, "impl_type_params", []) or []) + list(getattr(sig, "type_params", []) or []))}
		unsafe_allowed_module = self._allow_unsafe or self._is_toolchain_trusted_module(current_module_name) or self._is_pkg_unsafe_allowed(current_module_name)
		unsafe_context = bool(getattr(sig, "is_unsafe", False)) if sig is not None else False
		allow_unsafe_without_block_local = self._allow_unsafe_without_block or self._is_toolchain_trusted_module(current_module_name)
		if unsafe_context and not unsafe_allowed_module:
			diagnostics.append(_tc_diag(message="unsafe fn requires --allow-unsafe", severity="error", span=Span.from_loc(getattr(sig, "loc", None))))

		def _traits_in_scope() -> list[TraitKey]:
			extra: list[TraitKey] = []
			for scope in guard_trait_scopes:
				extra.extend(scope)
			core_borrow = trait_key_from_expr(
				parser_ast.TypeExpr(name="Borrow", module_id="std.core"),
				default_module=current_module_name,
				default_package=default_package,
				module_packages=module_packages,
			)
			core_borrow_mut = trait_key_from_expr(
				parser_ast.TypeExpr(name="BorrowMut", module_id="std.core"),
				default_module=current_module_name,
				default_package=default_package,
				module_packages=module_packages,
			)
			if trait_impl_index is not None and fn_id is not None and hasattr(trait_impl_index, "trait_key_for_fn_id"):
				impl_trait = trait_impl_index.trait_key_for_fn_id(fn_id)
				if impl_trait is not None and impl_trait not in extra:
					extra.append(impl_trait)
			if trait_scope_by_module:
				traits = list(trait_scope_by_module.get(current_module_name, []))
				for trait in extra:
					if trait not in traits:
						traits.append(trait)
				if core_borrow not in traits:
					traits.append(core_borrow)
				if core_borrow_mut not in traits:
					traits.append(core_borrow_mut)
				return traits
			traits = list(extra)
			if core_borrow not in traits:
				traits.append(core_borrow)
			if core_borrow_mut not in traits:
				traits.append(core_borrow_mut)
			return traits

		def _resolve_self_type_id() -> TypeId | None:
			if param_types and "self" in param_types:
				return param_types.get("self")
			if sig is not None and sig.param_names and sig.param_type_ids:
				for name, ty_id in zip(sig.param_names, sig.param_type_ids):
					if name == "self":
						return ty_id
			if sig is not None and sig.is_method and sig.param_type_ids:
				return sig.param_type_ids[0]
			return None

		self_type_id = _resolve_self_type_id()
		req = _require_for_fn(fn_id)
		if req is not None:
			for atom in _extract_conjunctive_facts(req):
				subj = atom.subject
				subj_name = _subject_name(subj)
				if subj_name is not None and subj_name in type_param_map:
					subj = type_param_map[subj_name]
				if isinstance(subj, TypeParamId):
					trait_key = trait_key_from_expr(
						atom.trait,
						default_module=current_module_name,
						default_package=default_package,
						module_packages=module_packages,
					)
					fn_require_assumed.add((subj, trait_key))
					tp_name = type_param_names.get(subj)
					ty_id = self.type_table.ensure_typevar(subj, name=tp_name)
					key = _normalize_type_key(type_key_from_typeid(self.type_table, ty_id))
					fn_require_assumed.add((key, trait_key))
		if trait_impl_index is not None and fn_id is not None and hasattr(trait_impl_index, "require_for_fn_id"):
			impl_req = trait_impl_index.require_for_fn_id(fn_id)
			if impl_req is not None:
				for atom in _extract_conjunctive_facts(impl_req):
					subj = atom.subject
					subj_name = _subject_name(subj)
					if subj_name is not None and subj_name in type_param_map:
						subj = type_param_map[subj_name]
					if isinstance(subj, TypeParamId):
						trait_key = trait_key_from_expr(
							atom.trait,
							default_module=current_module_name,
							default_package=default_package,
							module_packages=module_packages,
						)
						fn_require_assumed.add((subj, trait_key))
						tp_name = type_param_names.get(subj)
						ty_id = self.type_table.ensure_typevar(subj, name=tp_name)
						key = _normalize_type_key(type_key_from_typeid(self.type_table, ty_id))
						fn_require_assumed.add((key, trait_key))

		copy_type_params = frozenset(
			self.type_table.ensure_typevar(subj, name=type_param_names.get(subj))
			for subj, trait_key in fn_require_assumed
			if isinstance(subj, TypeParamId) and _is_core_copy_trait_key(trait_key)
		)

		def _function_ref_candidates(
			name: str,
			module_name: str | None,
		) -> list[tuple[FunctionId, FnSignature]]:
			if callable_registry is not None:
				candidates = callable_registry.get_free_candidates(
					name=name,
					visible_modules=_visible_modules_for_free_call(module_name),
					include_private_in=current_module if module_name is None else None,
				)
				sigs: list[tuple[FunctionId, FnSignature]] = []
				for cand in candidates:
					if cand.fn_id is None or signatures_by_id is None:
						continue
					sig = signatures_by_id.get(cand.fn_id)
					if sig is not None and not getattr(sig, "is_method", False):
						sigs.append((cand.fn_id, sig))
				return sigs
			return []

		def _expected_function_shape(expected_type: TypeId | None) -> tuple[list[TypeId], TypeId, bool] | None:
			if expected_type is None:
				return None
			td = self.type_table.get(expected_type)
			if td.kind is TypeKind.INTERFACE:
				inst = self.type_table.get_interface_instance(expected_type)
				base_id = inst.base_id if inst is not None else expected_type
				base_def = self.type_table.interface_bases.get(base_id)
				if base_def is None:
					return None
				args = list(inst.type_args) if inst is not None else []
				# Table-driven over `Callback{N}` / `CallbackThrow{N}` —
				# the iface's type-args layout is `<P1, ..., PN, R>`,
				# generic over arity.  Adding a new arity is a one-line
				# change in `call_resolver._CALLBACK_ROWS`.
				from lang.driftc.checker.call_resolver import _CALLBACK_KIND_BY_IFACE
				kind = _CALLBACK_KIND_BY_IFACE.get(base_def.name)
				if kind is not None:
					arity, is_throw = kind
					if len(args) >= arity + 1:
						return list(args[:arity]), args[arity], is_throw
			if td.kind is not TypeKind.FUNCTION or not td.param_types:
				return None
			params = list(td.param_types[:-1])
			ret = td.param_types[-1]
			can_throw = td.can_throw()
			return params, ret, can_throw

		def _fn_trait_expected(trait_name: str) -> tuple[int, bool] | None:
			# Returns `(arity_plus_one, is_throw)` — the trait `Fn{N}` /
			# `FnThrow{N}` corresponds to a function with N params + 1
			# return type (so `arity_plus_one == N + 1`).  Table-driven
			# from the central `_CALLBACK_ROWS` enumeration in
			# `call_resolver.py` so a new arity adds a row there and
			# nothing else.
			from lang.driftc.checker.call_resolver import _CALLBACK_ROWS
			for r in _CALLBACK_ROWS:
				if trait_name == r["fn_trait"]:
					return (r["arity"] + 1, False)
				if trait_name == r["fn_throw_trait"]:
					return (r["arity"] + 1, True)
			return None

		# Option B: boundary ABI functions collapsed. No cross-package
		# wrapper upgrade or forced can_throw.
		def _force_boundary_can_throw(sig, fn_id):
			return False

		def _method_boundary_visible(sig, fn_id):
			return False

		def _apply_method_boundary(
			expr: H.HMethodCall,
			*,
			target_fn_id: FunctionId,
			sig_for_throw: FnSignature | None,
			call_can_throw: bool,
		) -> tuple[FunctionId, bool] | None:
			# Option B: no boundary wrapper upgrade. Return target as-is.
			return target_fn_id, call_can_throw

		def _call_sig_for_fn_ref(sig: FnSignature) -> tuple[list[TypeId], TypeId, bool] | None:
			if getattr(sig, "type_params", None):
				return None
			if sig.param_type_ids is None or sig.return_type_id is None:
				return None
			if sig.declared_can_throw is None:
				diagnostics.append(
					_tc_diag(
						message="internal: signature missing declared_can_throw (checker bug)",
						severity="error",
						span=Span.from_loc(getattr(sig, "loc", None)),
					)
				)
				can_throw = True
			else:
				can_throw = bool(sig.declared_can_throw)
			if getattr(sig, "is_exported_entrypoint", False) or getattr(sig, "is_extern", False):
				# Exported / extern fn-refs flow through the OK-wrap or
				# boundary thunk at the construction site (lines
				# 3395-3400 below), which canonicalizes the cross-
				# package ABI to `FnResult<T, Error>`.  The TypeId
				# must report `can_throw=True` so direct call sites
				# like `val fp = a.id; try fp(1) catch {...}` keep
				# their FnResult unwrap semantics intact.
				#
				# The callback-wrap path (`core.callback{N}(pkg.fn)`)
				# requires the user-declared `nothrow` bit instead —
				# `Fn{N}.call` is declared nothrow, and the wrap
				# embeds the original function (not the OK-wrap thunk)
				# in the Fn{N} interface impl, so FnResult adaptation
				# is irrelevant.  That site is handled separately at
				# `call_resolver.py` in the `callback{N}` intrinsic
				# resolver: when the side-table entry in
				# `fnptr_consts_by_node_id` for the arg has
				# `kind=THUNK_OK_WRAP`, the resolver rewrites the
				# entry in place to point at the underlying impl
				# (recovered via `find_thunk_spec_by_id`) before
				# the `fn_throws` check.  `_apply_fnptr_consts`
				# later materializes the rewritten entry, so the
				# `HFnPtrConst` that reaches HIR→MIR carries the
				# original-function `FunctionRefId` (IMPL kind),
				# not the thunk.
				can_throw = True
			return list(sig.param_type_ids), sig.return_type_id, can_throw

		def _ensure_ok_wrap_thunk(
			target_fn_id: FunctionId,
			params: list[TypeId],
			ret: TypeId,
		) -> FunctionRefId:
			key = (ThunkKind.OK_WRAP, target_fn_id, tuple(params), ret)
			spec = self._thunk_specs.get(key)
			if spec is not None:
				return FunctionRefId(fn_id=spec.thunk_fn_id, kind=FunctionRefKind.THUNK_OK_WRAP)
			thunk_fn_id = FunctionId(
				module="lang.__internal",
				name=f"__thunk_ok_wrap::{function_symbol(target_fn_id)}",
				ordinal=0,
			)
			spec = ThunkSpec(
				thunk_fn_id=thunk_fn_id,
				target_fn_id=target_fn_id,
				param_types=tuple(params),
				return_type=ret,
				kind=ThunkKind.OK_WRAP,
			)
			self._thunk_specs[key] = spec
			return FunctionRefId(fn_id=thunk_fn_id, kind=FunctionRefKind.THUNK_OK_WRAP)

		def _ensure_boundary_thunk(
			target_fn_id: FunctionId,
			params: list[TypeId],
			ret: TypeId,
		) -> FunctionRefId:
			key = (ThunkKind.BOUNDARY, target_fn_id, tuple(params), ret)
			spec = self._thunk_specs.get(key)
			if spec is not None:
				return FunctionRefId(fn_id=spec.thunk_fn_id, kind=FunctionRefKind.THUNK_BOUNDARY)
			thunk_fn_id = FunctionId(
				module="lang.__internal",
				name=f"__thunk_boundary::{function_symbol(target_fn_id)}",
				ordinal=0,
			)
			spec = ThunkSpec(
				thunk_fn_id=thunk_fn_id,
				target_fn_id=target_fn_id,
				param_types=tuple(params),
				return_type=ret,
				kind=ThunkKind.BOUNDARY,
			)
			self._thunk_specs[key] = spec
			return FunctionRefId(fn_id=thunk_fn_id, kind=FunctionRefKind.THUNK_BOUNDARY)

		@dataclass
		class _FnRefResolution:
			fn_ref: FunctionRefId | None
			call_sig: CallSig | None
			fn_type: TypeId | None

		def _resolve_function_reference_value(
			*,
			name: str,
			module_name: str | None,
			expected_type: TypeId | None,
			span: Span,
			diag_mode: str,
			allow_thunk: bool,
		) -> _FnRefResolution | None:
			fn_candidates = _function_ref_candidates(name, module_name)
			if not fn_candidates:
				return None
			expected_fn = _expected_function_shape(expected_type)
			candidate_labels: list[str] = []
			matches: list[tuple[FunctionId, FnSignature, tuple[list[TypeId], TypeId, bool]]] = []
			thunk_candidates: list[tuple[FunctionId, FnSignature, tuple[list[TypeId], TypeId, bool]]] = []
			throw_mismatch_only = False

			def _build_resolution(
				fn_id: FunctionId,
				sig: FnSignature,
				call_sig_tuple: tuple[list[TypeId], TypeId, bool],
			) -> _FnRefResolution:
				params, ret, can_throw = call_sig_tuple
				call_sig = CallSig(param_types=tuple(params), user_ret_type=ret, can_throw=bool(can_throw))
				is_exported = bool(getattr(sig, "is_exported_entrypoint", False))
				is_extern = bool(getattr(sig, "is_extern", False))
				if is_exported or is_extern:
					# Nothrow exported targets use OK_WRAP: call __impl directly,
					# wrap bare return into FnResult.  Throwing targets use BOUNDARY:
					# passthrough of the FnResult the target already returns.
					if bool(getattr(sig, "declared_can_throw", False)):
						fn_ref = _ensure_boundary_thunk(fn_id, params, ret)
					else:
						fn_ref = _ensure_ok_wrap_thunk(fn_id, params, ret)
				else:
					fn_ref = FunctionRefId(fn_id=fn_id, kind=FunctionRefKind.IMPL, has_wrapper=False)
				fn_ty = self.type_table.ensure_function(params, ret, can_throw=bool(can_throw))
				return _FnRefResolution(fn_ref=fn_ref, call_sig=call_sig, fn_type=fn_ty)

			for fn_id, sig in fn_candidates:
				cs = _call_sig_for_fn_ref(sig)
				if cs is None:
					continue
				params, ret, can_throw = cs
				cand_ty = self.type_table.ensure_function(params, ret, can_throw=bool(can_throw))
				candidate_labels.append(self._pretty_type_name(cand_ty, current_module=current_module_name))
				if expected_fn is None:
					continue
				exp_params, exp_ret, exp_throw = expected_fn
				if params == exp_params and ret == exp_ret:
					if can_throw != exp_throw:
						throw_mismatch_only = True
						if exp_throw and not can_throw:
							thunk_candidates.append((fn_id, sig, cs))
					else:
						matches.append((fn_id, sig, cs))

			if expected_fn is None:
				if len(fn_candidates) > 1:
					diagnostics.append(
						_tc_diag(
							message=f"ambiguous function reference '{name}'; add a type annotation",
							severity="error",
							span=span,
						)
					)
					return _FnRefResolution(fn_ref=None, call_sig=None, fn_type=None)
				chosen_fn_id, chosen_sig = fn_candidates[0]
				call_sig_tuple = _call_sig_for_fn_ref(chosen_sig)
				if call_sig_tuple is None:
					diag = (
						f"function reference '{name}' requires explicit type arguments"
						if getattr(chosen_sig, "type_params", None)
						else "function reference lacks resolved parameter types (compiler bug)"
					)
					diagnostics.append(
						_tc_diag(
							message=diag,
							severity="error",
							span=span,
						)
					)
					return _FnRefResolution(fn_ref=None, call_sig=None, fn_type=None)
				return _build_resolution(chosen_fn_id, chosen_sig, call_sig_tuple)

			if not matches:
				if allow_thunk and expected_fn is not None and len(thunk_candidates) == 1:
					chosen_fn_id, chosen_sig, cs = thunk_candidates[0]
					params, ret, _can_throw = cs
					thunk_ref = _ensure_ok_wrap_thunk(chosen_fn_id, params, ret)
					call_sig = CallSig(param_types=tuple(params), user_ret_type=ret, can_throw=True)
					fn_ty = self.type_table.ensure_function(params, ret, can_throw=True)
					return _FnRefResolution(fn_ref=thunk_ref, call_sig=call_sig, fn_type=fn_ty)
				if diag_mode == "cast":
					pretty = self._pretty_type_name(expected_type, current_module=current_module_name)
					exp_params, exp_ret, exp_throw = expected_fn
					params_s = ", ".join(self._pretty_type_name(p, current_module=current_module_name) for p in exp_params)
					if not params_s:
						params_s = "()"
					ret_s = self._pretty_type_name(exp_ret, current_module=current_module_name)
					throw_label = "nothrow" if not exp_throw else "can-throw"
					notes: list[str] = []
					if candidate_labels:
						notes.append(f"candidates: {'; '.join(candidate_labels)}")
					if throw_mismatch_only:
						notes.append("note: throw-mode differs; thunking (nothrow -> can-throw) is not supported yet")
					diagnostics.append(
						_tc_diag(
							message=(
								f"cannot cast function '{name}' to {pretty}: no overload matches "
								f"(expected params: {params_s}, returns: {ret_s}, {throw_label})"
							),
							severity="error",
							span=span,
							notes=notes,
						)
					)
				else:
					pretty = self._pretty_type_name(expected_type, current_module=current_module_name)
					diagnostics.append(
						_tc_diag(
							message=f"no overload of '{name}' matches function type {pretty}",
							severity="error",
							span=span,
						)
					)
				return _FnRefResolution(fn_ref=None, call_sig=None, fn_type=None)

			if len(matches) > 1:
				if diag_mode == "cast":
					pretty = self._pretty_type_name(expected_type, current_module=current_module_name)
					notes = [f"candidates: {'; '.join(candidate_labels)}"] if candidate_labels else []
					diagnostics.append(
						_tc_diag(
							message=f"cannot cast function '{name}' to {pretty}: ambiguous overload resolution",
							severity="error",
							span=span,
							notes=notes,
						)
					)
				else:
					diagnostics.append(
						_tc_diag(
							message=f"ambiguous function reference '{name}'; add a type annotation to disambiguate",
							severity="error",
							span=span,
						)
					)
				return _FnRefResolution(fn_ref=None, call_sig=None, fn_type=None)

			chosen_fn_id, chosen_sig, call_sig_tuple = matches[0]
			return _build_resolution(chosen_fn_id, chosen_sig, call_sig_tuple)

		def _lambda_can_throw(lam: H.HLambda, call_info: Mapping[int, CallInfo] | None) -> bool:
			# Shared throw-effect authority (stage1.hir_flow): one deliberate,
			# boundary-aware HIR traversal instead of a local walker copy (the
			# local copies drifted and shipped the match-arm/nested-block
			# nothrow-misclassification SIGABRT).  Only the CALL decision is
			# ours: CallInfo lookup + the direct-target nothrow refinement.
			if call_info is None:
				call_info = {}
			def _treat_can_throw(info: CallInfo) -> bool:
				if not info.sig.can_throw:
					return False
				if info.target.kind is CallTargetKind.DIRECT and signatures_by_id is not None and info.target.symbol is not None:
					sig = signatures_by_id.get(info.target.symbol)
					if sig is not None:
						if not bool(getattr(sig, "declared_can_throw", False)):
							return False
						wrapped = getattr(sig, "wraps_target_fn_id", None)
						if wrapped is not None:
							inner = signatures_by_id.get(wrapped)
							if inner is not None and not bool(getattr(inner, "declared_can_throw", False)):
								return False
				return True
			def _call_can_throw(expr: H.HExpr) -> bool:
				info = call_info.get(getattr(expr, "callsite_id", None))
				if info is None:
					# Unresolved callsite: conservative may-throw.
					return True
				return _treat_can_throw(info)
			return hir_flow.lambda_body_can_throw(lam, call_can_throw=_call_can_throw)

		def _loc_from_span(span: Span) -> parser_ast.Located:
			return parser_ast.Located(line=span.line or 0, column=span.column or 0)

		def _trait_subject_to_parser(subject: object) -> object:
			if isinstance(subject, H.HSelfRef):
				return parser_ast.SelfRef(loc=_loc_from_span(subject.loc))
			if isinstance(subject, H.HTypeNameRef):
				# Forward `module_id` so qualified subjects round-
				# trip H → parser_ast without losing the qualifier.
				# Same drop-shape as the `_to_jsonable` TypeNameRef
				# collision closed at 0.31.28 and the AST→HIR drop
				# closed at 0.31.29; this site is the matching
				# back-conversion leg.
				return parser_ast.TypeNameRef(
					name=subject.name,
					loc=_loc_from_span(subject.loc),
					module_id=getattr(subject, "module_id", None),
				)
			return subject

		def _trait_expr_to_parser(expr: H.HTraitExpr) -> parser_ast.TraitExpr:
			if isinstance(expr, H.HTraitIs):
				loc = _loc_from_span(expr.loc)
				return parser_ast.TraitIs(
					loc=loc,
					subject=_trait_subject_to_parser(expr.subject),
					trait=expr.trait,
				)
			if isinstance(expr, H.HTraitAnd):
				loc = _loc_from_span(expr.loc)
				return parser_ast.TraitAnd(loc=loc, left=_trait_expr_to_parser(expr.left), right=_trait_expr_to_parser(expr.right))
			if isinstance(expr, H.HTraitOr):
				loc = _loc_from_span(expr.loc)
				return parser_ast.TraitOr(loc=loc, left=_trait_expr_to_parser(expr.left), right=_trait_expr_to_parser(expr.right))
			if isinstance(expr, H.HTraitNot):
				loc = _loc_from_span(expr.loc)
				return parser_ast.TraitNot(loc=loc, expr=_trait_expr_to_parser(expr.expr))
			raise TypeError(f"unsupported trait expr node: {type(expr).__name__}")

		def _collect_trait_subjects(expr: parser_ast.TraitExpr, out: set[object]) -> None:
			if isinstance(expr, parser_ast.TraitIs):
				subj = expr.subject
				if isinstance(subj, TypeParamId):
					out.add(subj)
				subj_name = _subject_name(subj)
				if subj_name is not None:
					out.add(subj_name)
				def _collect_trait_args(arg: parser_ast.TypeExpr) -> None:
					if not getattr(arg, "args", None):
						out.add(arg.name)
						return
					for child in (getattr(arg, "args", []) or []):
						_collect_trait_args(child)
				for arg in (getattr(expr.trait, "args", []) or []):
					_collect_trait_args(arg)
				return
				out.add(subj)
			elif isinstance(expr, (parser_ast.TraitAnd, parser_ast.TraitOr)):
				_collect_trait_subjects(expr.left, out)
				_collect_trait_subjects(expr.right, out)
			elif isinstance(expr, parser_ast.TraitNot):
				_collect_trait_subjects(expr.expr, out)

		def _first_obligation_failure(
			*,
			req_expr: parser_ast.TraitExpr,
			subst: dict[object, object],
			origin: ObligationOrigin,
			span: Span,
			env: TraitEnv,
			world: TraitWorld | None,
		) -> ProofFailure | None:
			if world is None:
				return None
			atoms: list[parser_ast.TraitIs] = []
			_collect_trait_is(req_expr, atoms)
			def _resolve_trait_arg(arg: parser_ast.TypeExpr) -> TypeKey:
				if not getattr(arg, "args", None):
					subj = subst.get(arg.name)
					if isinstance(subj, TypeKey):
						return subj
					if arg.name == "Self":
						subj = subst.get("Self")
						if isinstance(subj, TypeKey):
							return subj
				key = type_key_from_expr(
					arg,
					default_module=env.default_module,
					default_package=env.default_package,
					module_packages=env.module_packages,
				)
				if not getattr(arg, "args", None):
					return key
				args = tuple(_resolve_trait_arg(a) for a in (getattr(arg, "args", []) or []))
				if args == key.args:
					return key
				return TypeKey(package_id=key.package_id, module=key.module, name=key.name, args=args)
			for atom in atoms:
				trait_key = trait_key_from_expr(
					atom.trait,
					default_module=env.default_module,
					default_package=env.default_package,
					module_packages=env.module_packages,
				)
				trait_args = tuple(
					_resolve_trait_arg(a) for a in (getattr(atom.trait, "args", []) or [])
				)
				lookup_key = _subject_lookup_key(atom.subject)
				subject_key = subst.get(lookup_key)
				if subject_key is None and isinstance(lookup_key, TypeParamId):
					subject_key = subst.get(lookup_key)
				if subject_key is None:
					continue
				obl = Obligation(
					subject=subject_key,
					trait=trait_key,
					trait_args=trait_args,
					origin=origin,
					span=span,
				)
				failure = prove_obligation(world, env, obl)
				if failure is not None:
					return failure
			return None

		def _failure_reason_for_status(status: ProofStatus) -> ProofFailureReason:
			if status is ProofStatus.AMBIGUOUS:
				return ProofFailureReason.AMBIGUOUS_IMPL
			if status is ProofStatus.UNKNOWN:
				return ProofFailureReason.UNKNOWN
			return ProofFailureReason.NO_IMPL

		def _require_failure(
			*,
			req_expr: parser_ast.TraitExpr,
			subst: dict[object, object],
			origin: ObligationOrigin,
			span: Span,
			env: TraitEnv,
			world: TraitWorld | None,
			result: ProofResult | None = None,
		) -> ProofFailure | None:
			if world is None:
				return None
			res = result or prove_expr(world, env, subst, req_expr)
			if res.status is ProofStatus.PROVED:
				return None
			reason = _failure_reason_for_status(res.status)
			if isinstance(req_expr, parser_ast.TraitOr):
				left_res = prove_expr(world, env, subst, req_expr.left)
				right_res = prove_expr(world, env, subst, req_expr.right)
				notes: list[str] = []
				left_failure = _require_failure(
					req_expr=req_expr.left,
					subst=subst,
					origin=origin,
					span=span,
					env=env,
					world=world,
					result=left_res,
				)
				if left_failure is not None:
					notes.append(_format_failure_message(left_failure))
				right_failure = _require_failure(
					req_expr=req_expr.right,
					subst=subst,
					origin=origin,
					span=span,
					env=env,
					world=world,
					result=right_res,
				)
				if right_failure is not None:
					notes.append(_format_failure_message(right_failure))
				base_failure = _first_obligation_failure(
					req_expr=req_expr,
					subst=subst,
					origin=origin,
					span=span,
					env=env,
					world=world,
				)
				message = f"requirement not satisfied: expected {_trait_expr_label(req_expr)}"
				if base_failure is not None:
					obl = Obligation(
						subject=base_failure.obligation.subject,
						trait=base_failure.obligation.trait,
						trait_args=base_failure.obligation.trait_args,
						origin=origin,
						span=span,
						notes=notes,
					)
					return ProofFailure(
						obligation=obl,
						reason=reason,
						impl_ids=base_failure.impl_ids,
						details=tuple(res.reasons),
						message_override=message,
					)
				placeholder = Obligation(
					subject=TypeKey(package_id=None, module=None, name="<unknown>", args=()),
					trait=TraitKey(package_id=None, module=None, name="<unknown>"),
					origin=origin,
					span=span,
					notes=notes,
				)
				return ProofFailure(
					obligation=placeholder,
					reason=reason,
					details=tuple(res.reasons),
					message_override=message,
				)
			if isinstance(req_expr, parser_ast.TraitNot):
				message = f"requirement not satisfied: expected {_trait_expr_label(req_expr)}"
				notes = list(res.reasons)
				base_failure = _first_obligation_failure(
					req_expr=req_expr,
					subst=subst,
					origin=origin,
					span=span,
					env=env,
					world=world,
				)
				if base_failure is not None:
					obl = Obligation(
						subject=base_failure.obligation.subject,
						trait=base_failure.obligation.trait,
						trait_args=base_failure.obligation.trait_args,
						origin=origin,
						span=span,
						notes=notes,
					)
					return ProofFailure(
						obligation=obl,
						reason=reason,
						impl_ids=base_failure.impl_ids,
						details=tuple(res.reasons),
						message_override=message,
					)
				placeholder = Obligation(
					subject=TypeKey(package_id=None, module=None, name="<unknown>", args=()),
					trait=TraitKey(package_id=None, module=None, name="<unknown>"),
					origin=origin,
					span=span,
					notes=notes,
				)
				return ProofFailure(
					obligation=placeholder,
					reason=reason,
					details=tuple(res.reasons),
					message_override=message,
				)
			failure = _first_obligation_failure(
				req_expr=req_expr,
				subst=subst,
				origin=origin,
				span=span,
				env=env,
				world=world,
			)
			if failure is not None:
				return ProofFailure(
					obligation=failure.obligation,
					reason=reason,
					impl_ids=failure.impl_ids,
					details=failure.details,
				)
			atoms: list[parser_ast.TraitIs] = []
			_collect_trait_is(req_expr, atoms)
			for atom in atoms:
				trait_key = trait_key_from_expr(
					atom.trait,
					default_module=env.default_module,
					default_package=env.default_package,
					module_packages=env.module_packages,
				)
				def _resolve_trait_arg(arg: parser_ast.TypeExpr) -> TypeKey:
					if not getattr(arg, "args", None):
						subj = subst.get(arg.name)
						if isinstance(subj, TypeKey):
							return subj
						if arg.name == "Self":
							subj = subst.get("Self")
							if isinstance(subj, TypeKey):
								return subj
					key = type_key_from_expr(
						arg,
						default_module=env.default_module,
						default_package=env.default_package,
						module_packages=env.module_packages,
					)
					if not getattr(arg, "args", None):
						return key
					args = tuple(_resolve_trait_arg(a) for a in (getattr(arg, "args", []) or []))
					if args == key.args:
						return key
					return TypeKey(package_id=key.package_id, module=key.module, name=key.name, args=args)
				trait_args = tuple(
					_resolve_trait_arg(a) for a in (getattr(atom.trait, "args", []) or [])
				)
				lookup_key = _subject_lookup_key(atom.subject)
				subject_key = subst.get(lookup_key)
				if subject_key is None and isinstance(lookup_key, TypeParamId):
					subject_key = subst.get(lookup_key)
				if subject_key is None:
					continue
				obl = Obligation(
					subject=subject_key,
					trait=trait_key,
					trait_args=trait_args,
					origin=origin,
					span=span,
					notes=list(res.reasons),
				)
				return ProofFailure(
					obligation=obl,
					reason=reason,
					details=tuple(res.reasons),
				)
			return None

		def _format_failure_message(failure: ProofFailure) -> str:
			if failure.message_override:
				msg = failure.message_override
			else:
				subj = _type_key_label(failure.obligation.subject)
				trait = _trait_label(failure.obligation.trait)
				if failure.reason is ProofFailureReason.AMBIGUOUS_IMPL:
					msg = f"requirement is ambiguous: {subj} is {trait}"
				elif failure.reason is ProofFailureReason.UNKNOWN:
					msg = f"requirement cannot be proven: {subj} is {trait}"
				else:
					msg = f"requirement not satisfied: {subj} is {trait}"
			label = failure.obligation.origin.label
			if label:
				msg = f"{msg} (required by {label})"
			return msg

		def _failure_code(failure: ProofFailure) -> str:
			if failure.reason is ProofFailureReason.AMBIGUOUS_IMPL:
				return "E_REQUIREMENT_AMBIGUOUS"
			if failure.reason is ProofFailureReason.UNKNOWN:
				return "E_REQUIREMENT_UNKNOWN"
			return "E_REQUIREMENT_NOT_SATISFIED"

		def _requirement_notes(failure: ProofFailure) -> list[str]:
			notes = list(getattr(failure.obligation, "notes", []) or [])
			notes.append(f"requirement_trait={_trait_label(failure.obligation.trait)}")
			notes.append(f"requirement_subject={_type_key_label(failure.obligation.subject)}")
			notes.append(f"requirement_reason={failure.reason.name.lower()}")
			label = failure.obligation.origin.label
			if label:
				notes.append(f"requirement_origin={label}")
			return notes

		def _pick_best_failure(failures: list[ProofFailure]) -> ProofFailure | None:
			if not failures:
				return None
			priority = {
				ProofFailureReason.AMBIGUOUS_IMPL: 0,
				ProofFailureReason.UNKNOWN: 1,
				ProofFailureReason.NO_IMPL: 2,
			}
			def _key(f: ProofFailure) -> tuple[int, str, str, str]:
				return (
					priority.get(f.reason, 9),
					_trait_label(f.obligation.trait),
					_type_key_label(f.obligation.subject),
					f.obligation.origin.label or "",
				)
			return sorted(failures, key=_key)[0]

		def _candidate_key_for_decl(decl: CallableDecl) -> object:
			return decl.fn_id if decl.fn_id is not None else ("callable", decl.callable_id)

		def _param_scope_map(sig: FnSignature | None) -> dict[TypeParamId, tuple[str, int]]:
			scope: dict[TypeParamId, tuple[str, int]] = {}
			if sig is None:
				return scope
			for idx, tp in enumerate(getattr(sig, "impl_type_params", []) or []):
				scope[tp.id] = ("impl", idx)
			for idx, tp in enumerate(getattr(sig, "type_params", []) or []):
				scope[tp.id] = ("fn", idx)
			return scope

		def _dedupe_by_key(items: list[tuple], key_fn) -> list[tuple]:
			seen: set[object] = set()
			out: list[tuple] = []
			for item in items:
				key = key_fn(item)
				if key in seen:
					continue
				seen.add(key)
				out.append(item)
			return out

		def _pick_most_specific_items(
			items: list[tuple],
			key_fn,
			require_info: dict[object, tuple[parser_ast.TraitExpr, dict[object, object], str, dict[TypeParamId, tuple[str, int]]]],
		) -> list[tuple]:
			if len(items) <= 1:
				return items
			if require_env_local is None:
				return items
			formulas: dict[object, object] = {}
			for item in items:
				key = key_fn(item)
				info = require_info.get(key)
				if info is None:
					formula = BOOL_TRUE
				else:
					req_expr, subst, def_mod, scope_map = info
					formula = require_env_local.normalized(
						req_expr,
						subst=subst,
						default_module=def_mod,
						param_scope_map=scope_map,
					)
				formulas[key] = formula
			winners: list[tuple] = []
			for item in items:
				key = key_fn(item)
				base = formulas.get(key, BOOL_TRUE)
				is_dominated = False
				for other in items:
					other_key = key_fn(other)
					if other_key == key:
						continue
					other_formula = formulas.get(other_key, BOOL_TRUE)
					if require_env_local.implies(other_formula, base) and not require_env_local.implies(base, other_formula):
						is_dominated = True
						break
				if not is_dominated:
					winners.append(item)
			return winners

		def _combine_require(
			left: parser_ast.TraitExpr | None,
			right: parser_ast.TraitExpr | None,
		) -> parser_ast.TraitExpr | None:
			if left is None:
				return right
			if right is None:
				return left
			loc = getattr(left, "loc", None) or getattr(right, "loc", None)
			return parser_ast.TraitAnd(loc=loc, left=left, right=right)

		def _label_typeid(tid: TypeId) -> str:
			return _type_key_label(type_key_from_typeid(self.type_table, tid))

		def _format_infer_failure(ctx: InferContext, res: InferResult) -> tuple[str, list[str]]:
			return format_infer_failure(ctx, res, label_typeid=_label_typeid)

		def _infer(ctx: InferContext) -> InferResult:
			trace = InferTrace()
			type_param_ids = list(ctx.type_param_ids)
			if not type_param_ids:
				return InferResult(
					ok=True,
					subst=None,
					inst_params=list(ctx.param_types),
					inst_return=ctx.return_type,
					trace=trace,
					context=ctx,
				)
			type_param_set = set(type_param_ids)
			if len(ctx.param_types) != len(ctx.arg_types):
				return InferResult(
					ok=False,
					subst=None,
					inst_params=None,
					inst_return=None,
					trace=trace,
					error=InferError(kind=InferErrorKind.ARITY),
					context=ctx,
				)
			constraints: list[InferConstraint] = []
			for idx, (p, a) in enumerate(zip(ctx.param_types, ctx.arg_types)):
				origin = None
				if ctx.call_kind == "ctor" and ctx.param_names and idx < len(ctx.param_names):
					origin = InferConstraintOrigin(kind="ctor_field", name=ctx.param_names[idx])
				elif ctx.receiver_type is not None and idx == 0:
					origin = InferConstraintOrigin(kind="receiver")
				else:
					name = ctx.param_names[idx] if ctx.param_names and idx < len(ctx.param_names) else None
					origin = InferConstraintOrigin(kind="arg", index=idx, name=name)
				# Auto-borrow-aware inference (top-level argument slots only,
				# never nested, never ctor fields/receivers): a declared
				# `&X`/`&mut X` formal unifies with a BARE argument by peeling
				# the formal's reference — the parameter-directed borrow is
				# synthesized after instantiation, so inference must see
				# through it.  Also the implicit `&mut T → &T` reborrow.
				if (
					origin.kind == "arg"
					and ctx.call_kind in ("free", "method", "ufcs")
					and a is not None
				):
					_pd = self.type_table.get(p)
					if _pd.kind is TypeKind.REF and _pd.param_types:
						_ad = self.type_table.get(a)
						if _ad.kind is not TypeKind.REF:
							p = _pd.param_types[0]
						elif (
							_pd.ref_mut is False
							and _ad.ref_mut is True
							and _ad.param_types
						):
							p = _pd.param_types[0]
							a = _ad.param_types[0]
				constraints.append(
					InferConstraint(lhs=p, rhs=a, origin=origin, span=ctx.span)
				)
			if ctx.expected_return is not None and ctx.return_type is not None:
				constraints.append(
					InferConstraint(
						lhs=ctx.return_type,
						rhs=ctx.expected_return,
						origin=InferConstraintOrigin(kind="expected_return"),
						span=ctx.span,
					)
				)

			bindings: dict[TypeParamId, TypeId] = {}

			def _record_binding(tp_id: TypeParamId, actual: TypeId, origin: InferConstraintOrigin, span: Span) -> None:
				trace.bindings.setdefault(tp_id, []).append(
					InferBindingEvidence(param_id=tp_id, bound_to=actual, origin=origin, span=span)
				)

			def _record_conflict(lhs: TypeId, rhs: TypeId, origin: InferConstraintOrigin, span: Span, param_id: TypeParamId | None = None) -> None:
				trace.conflicts.append(
					InferConflictEvidence(lhs=lhs, rhs=rhs, origin=origin, span=span, param_id=param_id)
				)

			def _bind_typevar(tp_id: TypeParamId, actual: TypeId, origin: InferConstraintOrigin, span: Span) -> bool:
				if actual == self._unknown:
					return True
				prev = bindings.get(tp_id)
				if prev is None or prev == self._unknown:
					bindings[tp_id] = actual
					_record_binding(tp_id, actual, origin, span)
					return True
				if prev == actual:
					return True
				_record_conflict(prev, actual, origin, span, param_id=tp_id)
				return False

			def unify(param_ty: TypeId, actual_ty: TypeId, origin: InferConstraintOrigin, span: Span) -> bool:
				if param_ty == actual_ty:
					return True
				pd = self.type_table.get(param_ty)
				ad = self.type_table.get(actual_ty)
				if pd.kind is TypeKind.TYPEVAR and pd.type_param_id in type_param_set:
					return _bind_typevar(pd.type_param_id, actual_ty, origin, span)
				if ad.kind is TypeKind.TYPEVAR and ad.type_param_id in type_param_set:
					return _bind_typevar(ad.type_param_id, param_ty, origin, span)
				if pd.kind != ad.kind:
					_record_conflict(param_ty, actual_ty, origin, span)
					return False
				if pd.kind in (TypeKind.ARRAY, TypeKind.FNRESULT):
					if len(pd.param_types) != len(ad.param_types):
						_record_conflict(param_ty, actual_ty, origin, span)
						return False
					return all(unify(p, a, origin, span) for p, a in zip(pd.param_types, ad.param_types))
				if pd.kind is TypeKind.REF:
					if pd.ref_mut != ad.ref_mut or not pd.param_types or not ad.param_types:
						_record_conflict(param_ty, actual_ty, origin, span)
						return False
					return unify(pd.param_types[0], ad.param_types[0], origin, span)
				if pd.kind is TypeKind.STRUCT:
					p_inst = self.type_table.get_struct_instance(param_ty)
					a_inst = self.type_table.get_struct_instance(actual_ty)
					if p_inst is not None or a_inst is not None:
						p_base = p_inst.base_id if p_inst is not None else param_ty
						a_base = a_inst.base_id if a_inst is not None else actual_ty
						if p_base != a_base:
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						p_args = list(p_inst.type_args) if p_inst is not None else []
						a_args = list(a_inst.type_args) if a_inst is not None else []
						if len(p_args) != len(a_args):
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						return all(unify(p, a, origin, span) for p, a in zip(p_args, a_args))
					if pd.name != ad.name or pd.module_id != ad.module_id:
						_record_conflict(param_ty, actual_ty, origin, span)
						return False
					return True
				if pd.kind is TypeKind.INTERFACE:
					p_inst = self.type_table.get_interface_instance(param_ty)
					a_inst = self.type_table.get_interface_instance(actual_ty)
					if p_inst is not None or a_inst is not None:
						p_base = p_inst.base_id if p_inst is not None else param_ty
						a_base = a_inst.base_id if a_inst is not None else actual_ty
						if p_base != a_base:
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						p_args = list(p_inst.type_args) if p_inst is not None else []
						a_args = list(a_inst.type_args) if a_inst is not None else []
						if len(p_args) != len(a_args):
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						return all(unify(p, a, origin, span) for p, a in zip(p_args, a_args))
					if pd.name != ad.name or pd.module_id != ad.module_id:
						_record_conflict(param_ty, actual_ty, origin, span)
						return False
					return True
				if pd.kind is TypeKind.VARIANT:
					p_inst = self.type_table.get_variant_instance(param_ty)
					a_inst = self.type_table.get_variant_instance(actual_ty)
					if p_inst is None and a_inst is not None and pd.param_types:
						base_id = self.type_table.get_variant_base(
							module_id=pd.module_id or "", name=pd.name
						)
						if base_id is None or base_id != a_inst.base_id:
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						p_args = list(pd.param_types)
						a_args = list(a_inst.type_args)
						if len(p_args) != len(a_args):
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						return all(unify(p, a, origin, span) for p, a in zip(p_args, a_args))
					if p_inst is not None and a_inst is None and ad.param_types:
						base_id = self.type_table.get_variant_base(
							module_id=ad.module_id or "", name=ad.name
						)
						if base_id is None or base_id != p_inst.base_id:
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						p_args = list(p_inst.type_args)
						a_args = list(ad.param_types)
						if len(p_args) != len(a_args):
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						return all(unify(p, a, origin, span) for p, a in zip(p_args, a_args))
					if p_inst is not None or a_inst is not None:
						p_base = p_inst.base_id if p_inst is not None else param_ty
						a_base = a_inst.base_id if a_inst is not None else actual_ty
						if p_base != a_base:
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						p_args = list(p_inst.type_args) if p_inst is not None else []
						a_args = list(a_inst.type_args) if a_inst is not None else []
						if len(p_args) != len(a_args):
							_record_conflict(param_ty, actual_ty, origin, span)
							return False
						return all(unify(p, a, origin, span) for p, a in zip(p_args, a_args))
					if pd.name != ad.name or pd.module_id != ad.module_id:
						_record_conflict(param_ty, actual_ty, origin, span)
						return False
					return True
				if pd.kind is TypeKind.FUNCTION:
					p_throw = pd.can_throw()
					a_throw = ad.can_throw()
					if p_throw != a_throw:
						_record_conflict(param_ty, actual_ty, origin, span)
						return False
					if len(pd.param_types) != len(ad.param_types):
						_record_conflict(param_ty, actual_ty, origin, span)
						return False
					return all(unify(p, a, origin, span) for p, a in zip(pd.param_types, ad.param_types))
				_record_conflict(param_ty, actual_ty, origin, span)
				return False

			for _ in range(2):
				for constraint in constraints:
					if not unify(constraint.lhs, constraint.rhs, constraint.origin, constraint.span):
						return InferResult(
							ok=False,
							subst=None,
							inst_params=None,
							inst_return=None,
							trace=trace,
							error=InferError(kind=InferErrorKind.CONFLICT, conflicts=trace.conflicts),
							context=ctx,
						)

			args: list[TypeId] = []
			missing: list[TypeParamId] = []
			for pid in type_param_ids:
				bound = bindings.get(pid)
				if bound is None:
					missing.append(pid)
					continue
				args.append(bound)
			if missing:
				return InferResult(
					ok=False,
					subst=None,
					inst_params=None,
					inst_return=None,
					trace=trace,
					error=InferError(kind=InferErrorKind.CANNOT_INFER, missing_params=missing),
					context=ctx,
				)

			subst = Subst(owner=type_param_ids[0].owner, args=args)
			inst_params = [apply_subst(p, subst, self.type_table) for p in ctx.param_types]
			inst_return = apply_subst(ctx.return_type, subst, self.type_table) if ctx.return_type is not None else None
			return InferResult(
				ok=True,
				subst=subst,
				inst_params=inst_params,
				inst_return=inst_return,
				trace=trace,
				context=ctx,
			)

		def _instantiate_sig_with_subst(
			*,
			sig: FnSignature,
			arg_types: list[TypeId],
			expected_type: TypeId | None,
			explicit_type_args: list[TypeId] | None,
			allow_infer: bool,
			require_expr: parser_ast.TraitExpr | None = None,
			diag_span: Span | None = None,
			call_kind: str = "call",
			call_name: str = "",
			receiver_type: TypeId | None = None,
		) -> InferResult:
			if sig.param_type_ids is None or sig.return_type_id is None:
				return InferResult(
					ok=False,
					subst=None,
					inst_params=None,
					inst_return=None,
					error=InferError(kind=InferErrorKind.NO_TYPES),
				)
			if explicit_type_args:
				if not sig.type_params:
					return InferResult(
						ok=False,
						subst=None,
						inst_params=None,
						inst_return=None,
						error=InferError(kind=InferErrorKind.NO_TYPEPARAMS),
					)
				if len(explicit_type_args) != len(sig.type_params):
					return InferResult(
						ok=False,
						subst=None,
						inst_params=None,
						inst_return=None,
						error=InferError(
							kind=InferErrorKind.TYPEARG_COUNT,
							expected_count=len(sig.type_params),
						),
					)
				subst = Subst(owner=sig.type_params[0].id.owner, args=list(explicit_type_args))
				for arg in subst.args:
					_enforce_struct_requires(arg, diag_span or Span())
				inst_params = [apply_subst(p, subst, self.type_table) for p in sig.param_type_ids]
				inst_return = apply_subst(sig.return_type_id, subst, self.type_table)
				return InferResult(
					ok=True,
					subst=subst,
					inst_params=inst_params,
					inst_return=inst_return,
					context=None,
				)
			if sig.type_params:
				if not allow_infer:
					return InferResult(
						ok=False,
						subst=None,
						inst_params=None,
						inst_return=None,
						error=InferError(kind=InferErrorKind.CANNOT_INFER),
					)
				if require_expr is not None and sig.param_type_ids is not None:
					type_param_ids = [p.id for p in sig.type_params]
					bindings: dict[TypeParamId, TypeId] = {}
					for idx, p in enumerate(sig.param_type_ids):
						if idx >= len(arg_types):
							break
						pd = self.type_table.get(p)
						if pd.kind is TypeKind.TYPEVAR and pd.type_param_id in type_param_ids:
							bindings[pd.type_param_id] = arg_types[idx]
					name_to_id = {p.name: p.id for p in sig.type_params}
					for atom in _extract_conjunctive_facts(require_expr):
						if not isinstance(atom, parser_ast.TraitIs):
							continue
						trait_name = getattr(atom.trait, "name", None)
						exp = _fn_trait_expected(trait_name) if trait_name is not None else None
						if exp is None:
							continue
						need, trait_can_throw = exp
						if trait_name in ("Fn0", "FnThrow0") and len(arg_types) == 1 and len(type_param_ids) >= 2:
							ad = self.type_table.get(arg_types[0])
							if ad.kind is TypeKind.FUNCTION and ad.can_throw() == trait_can_throw:
								bindings.setdefault(type_param_ids[0], arg_types[0])
								bindings.setdefault(type_param_ids[1], ad.param_types[-1])
						subj = atom.subject
						subj_id = None
						if isinstance(subj, TypeParamId):
							subj_id = subj
						elif isinstance(subj, parser_ast.TypeNameRef):
							subj_id = name_to_id.get(subj.name)
						if subj_id is None:
							continue
						subj_ty = bindings.get(subj_id)
						if subj_ty is None:
							continue
						td = self.type_table.get(subj_ty)
						if td.kind is not TypeKind.FUNCTION:
							continue
						if td.can_throw() != trait_can_throw:
							continue
						fn_parts = list(td.param_types)
						if len(fn_parts) != need:
							continue
						trait_args = list(getattr(atom.trait, "args", []) or [])
						if len(trait_args) != need:
							continue
						for targ, farg in zip(trait_args, fn_parts):
							if isinstance(targ, parser_ast.TypeNameRef):
								tp_id = name_to_id.get(targ.name)
								if tp_id is not None:
									bindings.setdefault(tp_id, farg)
					if bindings and len(bindings) == len(type_param_ids):
						subst = Subst(owner=type_param_ids[0].owner, args=[bindings[pid] for pid in type_param_ids])
						inst_params = [apply_subst(p, subst, self.type_table) for p in sig.param_type_ids]
						inst_return = apply_subst(sig.return_type_id, subst, self.type_table) if sig.return_type_id is not None else None
						return InferResult(
							ok=True,
							subst=subst,
							inst_params=inst_params,
							inst_return=inst_return,
							context=None,
						)
				type_param_names = {p.id: p.name for p in sig.type_params}
				expected_for_infer = expected_type
				if expected_for_infer is not None and sig.return_type_id is not None:
					def _expected_matches_return(exp: TypeId, ret: TypeId) -> bool:
						if exp == self._unknown or ret == self._unknown:
							return True
						exp_def = self.type_table.get(exp)
						ret_def = self.type_table.get(ret)
						if ret_def.kind is TypeKind.TYPEVAR:
							return True
						if exp_def.kind is TypeKind.REF and ret_def.kind is TypeKind.REF:
							if exp_def.param_types and ret_def.param_types:
								return _expected_matches_return(exp_def.param_types[0], ret_def.param_types[0])
							return True
						if exp_def.kind != ret_def.kind:
							return False
						if exp_def.kind in {TypeKind.STRUCT, TypeKind.VARIANT, TypeKind.ARRAY}:
							exp_base, _ = _struct_base_and_args(exp)
							ret_base, _ = _struct_base_and_args(ret)
							return exp_base == ret_base
						if exp_def.kind is TypeKind.INTERFACE:
							exp_base = self.type_table.interface_bases.get(exp)
							ret_base = self.type_table.interface_bases.get(ret)
							if exp_base is not None and ret_base is not None:
								return exp_base == ret_base
						return exp == ret
					if not _expected_matches_return(expected_for_infer, sig.return_type_id):
						expected_for_infer = None
				ctx = InferContext(
					call_kind="method" if call_kind == "method" else call_kind,
					call_name=call_name or sig.name,
					span=diag_span or Span(),
					type_param_ids=[p.id for p in sig.type_params],
					type_param_names=type_param_names,
					param_types=list(sig.param_type_ids),
					param_names=list(sig.param_names) if sig.param_names else None,
					return_type=sig.return_type_id,
					arg_types=list(arg_types),
					receiver_type=receiver_type,
					expected_return=expected_for_infer,
				)
				res = _infer(ctx)
				if not res.ok or res.subst is None:
					return res
				subst = res.subst
				inst_params = [apply_subst(p, subst, self.type_table) for p in sig.param_type_ids]
				inst_return = apply_subst(sig.return_type_id, subst, self.type_table)
				for arg in subst.args:
					_enforce_struct_requires(arg, diag_span or Span())
				res.inst_params = inst_params
				res.inst_return = inst_return
				return res
			return InferResult(
				ok=True,
				subst=None,
				inst_params=list(sig.param_type_ids),
				inst_return=sig.return_type_id,
			)

		def _instantiate_sig(
			*,
			sig: FnSignature,
			arg_types: list[TypeId],
			expected_type: TypeId | None,
			explicit_type_args: list[TypeId] | None,
			allow_infer: bool,
			require_expr: parser_ast.TraitExpr | None = None,
			diag_span: Span | None = None,
			call_kind: str = "call",
			call_name: str = "",
			receiver_type: TypeId | None = None,
		) -> InferResult:
			res = _instantiate_sig_with_subst(
				sig=sig,
				arg_types=arg_types,
				expected_type=expected_type,
				explicit_type_args=explicit_type_args,
				allow_infer=allow_infer,
				require_expr=require_expr,
				diag_span=diag_span,
				call_kind=call_kind,
				call_name=call_name,
				receiver_type=receiver_type,
			)
			return res

		def _receiver_compat(
			receiver_type: TypeId,
			param_self: TypeId,
			self_mode: SelfMode | None,
		) -> tuple[bool, Optional[SelfMode]]:
			def _generic_nominal_match(param_inner: TypeId, recv_inner: TypeId) -> bool:
				if not _type_has_typevar(param_inner):
					return False
				param_base, _ = _struct_base_and_args(param_inner)
				recv_base, _ = _struct_base_and_args(recv_inner)
				return param_base == recv_base

			if self_mode is None:
				return False, None
			if self_mode is SelfMode.SELF_BY_VALUE:
				if receiver_type == param_self:
					return True, None
				if _generic_nominal_match(param_self, receiver_type):
					return True, None
				return False, None
			td_param = self.type_table.get(param_self)
			td_recv = self.type_table.get(receiver_type)
			if self_mode is SelfMode.SELF_BY_REF:
				if receiver_type == param_self and td_recv.kind is TypeKind.REF and td_recv.ref_mut is False:
					return True, None
				if td_param.kind is TypeKind.REF and td_param.ref_mut is False and td_param.param_types:
					param_inner = td_param.param_types[0]
					if param_inner == receiver_type or _generic_nominal_match(param_inner, receiver_type):
						return True, SelfMode.SELF_BY_REF
					if td_recv.kind is TypeKind.REF and td_recv.ref_mut is True and td_recv.param_types and td_param.param_types[0] == td_recv.param_types[0]:
						return True, SelfMode.SELF_BY_REF
					if td_recv.kind is TypeKind.REF and td_recv.ref_mut is True and td_recv.param_types and _generic_nominal_match(param_inner, td_recv.param_types[0]):
						return True, SelfMode.SELF_BY_REF
				return False, None
			if self_mode is SelfMode.SELF_BY_REF_MUT:
				if receiver_type == param_self and td_recv.kind is TypeKind.REF and td_recv.ref_mut is True:
					return True, None
				if td_param.kind is TypeKind.REF and td_param.ref_mut is True and td_param.param_types:
					param_inner = td_param.param_types[0]
					if td_recv.kind is TypeKind.REF and td_recv.ref_mut is True and td_recv.param_types:
						recv_inner = td_recv.param_types[0]
						if param_inner == recv_inner or _generic_nominal_match(param_inner, recv_inner):
							return True, None
					if param_inner == receiver_type or _generic_nominal_match(param_inner, receiver_type):
						return True, SelfMode.SELF_BY_REF_MUT
				return False, None
			return False, None

		def _unwrap_ref_type(ty: TypeId) -> TypeId:
			td = self.type_table.get(ty)
			if td.kind is TypeKind.REF and td.param_types:
				return td.param_types[0]
			inst = self.type_table.get_struct_instance(ty)
			if inst is not None and len(inst.type_args) == 1:
				base_td = self.type_table.get(inst.base_id)
				if base_td.module_id in ("std.core", "core") and base_td.name in ("Ref", "RefMut"):
					return inst.type_args[0]
			return ty

		def _dealias_zero_param(ty: TypeId, *, _seen: set[tuple[str | None, str]] | None = None) -> TypeId:
			seen = _seen if _seen is not None else set()
			td = self.type_table.get(ty)
			if td.kind is TypeKind.REF and td.param_types:
				inner = _dealias_zero_param(td.param_types[0], _seen=seen)
				return self.type_table.ensure_ref_mut(inner) if td.ref_mut else self.type_table.ensure_ref(inner)
			if td.kind is TypeKind.ARRAY and td.param_types:
				elem = _dealias_zero_param(td.param_types[0], _seen=seen)
				return self.type_table.new_array(elem)
			inst = self.type_table.get_struct_instance(ty)
			if inst is not None and inst.type_args:
				new_args = [_dealias_zero_param(arg, _seen=seen) for arg in inst.type_args]
				return self.type_table.ensure_struct_template(inst.base_id, new_args) if any(self.type_table.has_typevar(arg) for arg in new_args) else self.type_table.ensure_struct_instantiated(inst.base_id, new_args)
			vinst = self.type_table.get_variant_instance(ty)
			if vinst is not None and vinst.type_args:
				new_args = [_dealias_zero_param(arg, _seen=seen) for arg in vinst.type_args]
				return self.type_table.ensure_variant_template(vinst.base_id, new_args) if any(self.type_table.has_typevar(arg) for arg in new_args) else self.type_table.ensure_variant_instantiated(vinst.base_id, new_args)
			mod = td.module_id
			name = td.name
			alias_def = self.type_table.lookup_type_alias(module_id=mod, name=name)
			if alias_def is None:
				return ty
			alias_params, alias_target, _loc = alias_def
			if alias_params:
				return ty
			alias_key = (mod, name)
			if alias_key in seen:
				return ty
			resolved = resolve_opaque_type(
				alias_target,
				self.type_table,
				module_id=mod,
				type_params=None,
				allow_generic_base=True,
			)
			return _dealias_zero_param(resolved, _seen=seen | {alias_key})

		def _resolve_forward_nominal(ty: TypeId) -> TypeId:
			"""K26: resolve FORWARD_NOMINAL TypeId to its concrete counterpart."""
			td = self.type_table.get(ty)
			if td.kind is not TypeKind.FORWARD_NOMINAL:
				return ty
			# Try exact module match first, then cross-module lookup for package types.
			resolved_nom = (
				self.type_table.get_nominal(kind=TypeKind.STRUCT, module_id=td.module_id, name=td.name)
				or self.type_table.get_nominal(kind=TypeKind.VARIANT, module_id=td.module_id, name=td.name)
				or self.type_table.get_nominal(kind=TypeKind.INTERFACE, module_id=td.module_id, name=td.name)
			)
			if resolved_nom is None or resolved_nom == ty:
				resolved_nom = (
					self.type_table.find_unique_nominal_by_name(kind=TypeKind.STRUCT, name=td.name)
					or self.type_table.find_unique_nominal_by_name(kind=TypeKind.VARIANT, name=td.name)
					or self.type_table.find_unique_nominal_by_name(kind=TypeKind.INTERFACE, name=td.name)
				)
			if resolved_nom is None or resolved_nom == ty:
				return ty
			if td.param_types:
				canon_args = [_resolve_forward_nominal(a) for a in td.param_types]
				try:
					if resolved_nom in self.type_table.struct_bases:
						return self.type_table.ensure_struct_instantiated(resolved_nom, canon_args)
					if resolved_nom in getattr(self.type_table, "variant_schemas", {}):
						return self.type_table.ensure_variant_instantiated(resolved_nom, canon_args)
				except (ValueError, KeyError):
					return ty
			return resolved_nom

		def _struct_base_and_args(ty: TypeId) -> tuple[TypeId, list[TypeId]]:
			inst = self.type_table.get_struct_instance(ty)
			if inst is not None:
				return inst.base_id, list(inst.type_args)
			vinst = self.type_table.get_variant_instance(ty)
			if vinst is not None:
				return vinst.base_id, list(vinst.type_args)
			td = self.type_table.get(ty)
			if td.kind is TypeKind.ARRAY and td.param_types:
				return self.type_table.array_base_id(), [td.param_types[0]]
			# K26: FORWARD_NOMINAL types from package-consumer parsing may not
			# have been resolved to their concrete struct/variant counterparts.
			# Resolve them here so method lookup can find generic impl methods.
			if td.kind is TypeKind.FORWARD_NOMINAL:
				resolved = _resolve_forward_nominal(ty)
				if resolved != ty:
					return _struct_base_and_args(resolved)
			if td.kind is TypeKind.STRUCT:
				param_ids = self.type_table.get_struct_type_param_ids(ty)
				if param_ids:
					schema = self.type_table.struct_bases.get(ty)
					names = list(schema.type_params) if schema is not None else []
					typevars: list[TypeId] = []
					for idx, pid in enumerate(param_ids):
						name = names[idx] if idx < len(names) else None
						typevars.append(self.type_table.ensure_typevar(pid, name=name))
					return ty, typevars
			if td.kind in {TypeKind.STRUCT, TypeKind.VARIANT, TypeKind.SCALAR}:
				return ty, []
			return ty, []

		def _enforce_struct_requires(ty: TypeId, span: Span) -> None:
			base_id, args = _struct_base_and_args(ty)
			base_def = self.type_table.get(base_id)
			if base_def.kind is not TypeKind.STRUCT:
				return
			if any(_type_has_typevar(a) for a in args):
				return
			base_mod = getattr(base_def, "module_id", None)
			base_pkg = (
				getattr(self.type_table, "module_packages", {}).get(base_mod, getattr(self.type_table, "package_id", None))
				if base_mod is not None
				else None
			)
			struct_key = TypeKey(package_id=base_pkg, module=base_mod, name=getattr(base_def, "name", ""), args=())
			req = _require_for_struct(struct_key)
			if req is None:
				return
			param_ids = self.type_table.get_struct_type_param_ids(base_id) or []
			subst: dict[object, object] = {}
			if param_ids and len(param_ids) == len(args):
				for pid, arg in zip(param_ids, args):
					key = _normalize_type_key(type_key_from_typeid(self.type_table, arg))
					subst[pid] = key
			schema = self.type_table.get_struct_schema(base_id)
			if schema is not None and schema.type_params and args:
				for name, arg in zip(schema.type_params, args):
					subst.setdefault(name, _normalize_type_key(type_key_from_typeid(self.type_table, arg)))
			subst.setdefault("Self", _normalize_type_key(type_key_from_typeid(self.type_table, ty)))
			env = TraitEnv(
				default_module=struct_key.module or current_module_name,
				default_package=default_package,
				module_packages=module_packages or {},
				assumed_true=set(fn_require_assumed),
				type_table=self.type_table,
			)
			res = prove_expr(global_trait_world, env, subst, req) if global_trait_world is not None else None
			failure = _require_failure(
				req_expr=req,
				subst=subst,
				origin=ObligationOrigin(
					kind=ObligationOriginKind.CALLEE_REQUIRE,
					label=f"struct '{struct_key.name}'",
					span=Span.from_loc(getattr(req, "loc", None)),
				),
				span=span,
				env=env,
				world=global_trait_world,
				result=res,
			)
			if failure is not None:
				diagnostics.append(
					_tc_diag(
						message=_format_failure_message(failure),
						code=_failure_code(failure),
						severity="error",
						span=span,
						notes=_requirement_notes(failure),
					)
				)

		sig_span = Span()
		if signatures_by_id is not None:
			fn_sig = signatures_by_id.get(fn_id)
			if fn_sig is not None:
				sig_span = Span.from_loc(getattr(fn_sig, "loc", None))
		if param_types:
			for ty in param_types.values():
				_enforce_struct_requires(ty, sig_span)
		if return_type is not None:
			_enforce_struct_requires(return_type, sig_span)

		def _match_impl_type_args(
			*,
			template_args: list[TypeId],
			recv_args: list[TypeId],
			impl_type_params: list[TypeParam],
		) -> Subst | None:
			if not impl_type_params:
				return None
			if len(template_args) != len(recv_args):
				return None
			owner = impl_type_params[0].id.owner
			bindings: list[TypeId | None] = [None] * len(impl_type_params)
			def _bind_typevar(param_id: TypeParamId, recv: TypeId) -> bool:
				if param_id.owner != owner:
					return False
				idx = int(param_id.index)
				if idx < 0 or idx >= len(bindings):
					return False
				if bindings[idx] is None:
					bindings[idx] = recv
					return True
				return bindings[idx] == recv

			def _match_type(tmpl: TypeId, recv: TypeId) -> bool:
				tdef = self.type_table.get(tmpl)
				if tdef.kind is TypeKind.TYPEVAR and tdef.type_param_id is not None:
					return _bind_typevar(tdef.type_param_id, recv)
				if tmpl == recv:
					return True
				rdef = self.type_table.get(recv)
				if tdef.kind is not rdef.kind:
					return False
				if tdef.kind is TypeKind.REF:
					if tdef.ref_mut != rdef.ref_mut:
						return False
					if len(tdef.param_types) != len(rdef.param_types):
						return False
					return _match_type(tdef.param_types[0], rdef.param_types[0])
				if tdef.kind in {TypeKind.ARRAY, TypeKind.FNRESULT, TypeKind.FUNCTION}:
					if tdef.kind is TypeKind.FUNCTION:
						t_throw = tdef.can_throw()
						r_throw = rdef.can_throw()
						if t_throw != r_throw:
							return False
					if len(tdef.param_types) != len(rdef.param_types):
						return False
					for sub_t, sub_r in zip(tdef.param_types, rdef.param_types):
						if not _match_type(sub_t, sub_r):
							return False
					return True
				if tdef.kind is TypeKind.STRUCT:
					tmpl_inst = self.type_table.get_struct_instance(tmpl)
					recv_inst = self.type_table.get_struct_instance(recv)
					if tmpl_inst is None and recv_inst is None:
						return tmpl == recv
					if tmpl_inst is None or recv_inst is None:
						return False
					if tmpl_inst.base_id != recv_inst.base_id:
						return False
					if len(tmpl_inst.type_args) != len(recv_inst.type_args):
						return False
					for sub_t, sub_r in zip(tmpl_inst.type_args, recv_inst.type_args):
						if not _match_type(sub_t, sub_r):
							return False
					return True
				if tdef.kind is TypeKind.VARIANT:
					tmpl_inst = self.type_table.get_variant_instance(tmpl)
					recv_inst = self.type_table.get_variant_instance(recv)
					if tmpl_inst is None and recv_inst is None:
						return tmpl == recv
					if tmpl_inst is None or recv_inst is None:
						return False
					if tmpl_inst.base_id != recv_inst.base_id:
						return False
					if len(tmpl_inst.type_args) != len(recv_inst.type_args):
						return False
					for sub_t, sub_r in zip(tmpl_inst.type_args, recv_inst.type_args):
						if not _match_type(sub_t, sub_r):
							return False
					return True
				return False

			for tmpl, recv in zip(template_args, recv_args):
				if not _match_type(tmpl, recv):
					return None
			if any(b is None for b in bindings):
				return None
			return Subst(owner=owner, args=[b for b in bindings if b is not None])

		def _fn_id_for_decl(decl: CallableDecl) -> FunctionId | None:
			return decl.fn_id

		def _format_arg_types(arg_types: List[TypeId]) -> str:
			"""Human-readable arg list for overload diagnostics — NEVER raw
			TypeIds (the `args [2133]` bug, DriftQuery 2026-07-08)."""
			try:
				return "[" + ", ".join(self._pretty_type_name(a, current_module=current_module_name) for a in arg_types) + "]"
			except Exception:
				return str(arg_types)

		def _overload_mismatch_hint(candidates, arg_types: List[TypeId]) -> str:
			"""Targeted note for the `&Concrete` → `&Interface` shape: when a
			candidate fails ONLY because a concrete ref does not implement the
			interface behind a `&Interface` param, say so — instead of leaving
			the user to decode a generic overload failure."""
			try:
				for decl in candidates or []:
					params = None
					if decl.fn_id is not None and signatures_by_id is not None:
						sig = signatures_by_id.get(decl.fn_id)
						if sig is not None and sig.param_type_ids is not None:
							params = list(sig.param_type_ids)
					if params is None:
						params = list(getattr(decl.signature, "param_types", []) or [])
					if len(params) != len(arg_types):
						continue
					for p_ty, a_ty in zip(params, arg_types):
						if p_ty is None or a_ty is None:
							continue
						pdef = self.type_table.get(p_ty)
						adef = self.type_table.get(a_ty)
						if pdef.kind is not TypeKind.REF or adef.kind is not TypeKind.REF:
							continue
						if not pdef.param_types or not adef.param_types:
							continue
						p_inner = pdef.param_types[0]
						a_inner = adef.param_types[0]
						if self.type_table.get(p_inner).kind is not TypeKind.INTERFACE:
							continue
						if self.type_table.get(a_inner).kind is TypeKind.INTERFACE:
							continue
						if _borrowed_iface_view_target(p_ty, a_ty) is not None:
							continue  # would have coerced — mismatch is elsewhere
						if self.type_table.has_typevar(a_inner):
							return _iface_widen_type_param_note(a_inner, a_ty, p_ty, lambda t: self._pretty_type_name(t, current_module=current_module_name))
						return (
							f"; note: '{self._pretty_type_name(a_inner, current_module=current_module_name)}' does not implement "
							f"interface '{self._pretty_type_name(p_inner, current_module=current_module_name)}', so "
							f"'{self._pretty_type_name(a_ty, current_module=current_module_name)}' cannot widen to "
							f"'{self._pretty_type_name(p_ty, current_module=current_module_name)}'"
						)
			except Exception:
				pass
			return ""

		def _resolve_free_call_with_require(
			*,
			name: str,
			module_name: str | None,
			arg_types: List[TypeId],
			call_type_args: List[TypeId] | None = None,
			call_type_args_span: Span | None = None,
			expected_type: TypeId | None = None,
		) -> tuple[CallableDecl, CallableSignature, Subst | None]:
			if callable_registry is None:
				raise ResolutionError(f"no matching overload [TC5000] for function '{name}' with args {_format_arg_types(arg_types)}")
			include_private = current_module if module_name is None else None
			candidates = callable_registry.get_free_candidates(
				name=name,
				visible_modules=_visible_modules_for_free_call(module_name),
				include_private_in=include_private,
			)
			viable: List[tuple[CallableDecl, CallableSignature, Subst | None]] = []
			type_arg_counts: set[int] = set()
			saw_registry_only_with_type_args = False
			saw_typed_nongeneric_with_type_args = False
			saw_infer_incomplete = False
			saw_require_failed = False
			infer_failures: list[InferResult] = []
			for decl in candidates:
				sig = None
				if decl.fn_id is not None and signatures_by_id is not None:
					sig = signatures_by_id.get(decl.fn_id)

				if sig is None:
					if call_type_args:
						saw_registry_only_with_type_args = True
						continue
					params = list(decl.signature.param_types)
					result_type = decl.signature.result_type
					if len(params) != len(arg_types):
						continue
					if _args_match_params(list(params), arg_types):
						viable.append(
							(
								decl,
								CallableSignature(param_types=tuple(params), result_type=result_type),
								None,
							)
						)
					continue

				param_needs_resolve = sig.param_type_ids is None
				if not param_needs_resolve and sig.param_type_ids is not None:
					param_needs_resolve = any(p is None or p == self._unknown for p in sig.param_type_ids)
				if param_needs_resolve and sig.param_types is not None:
					local_type_params = {p.name: p.id for p in sig.type_params}
					param_type_ids = [
						resolve_opaque_type(p, self.type_table, module_id=sig.module, type_params=local_type_params)
						for p in sig.param_types
					]
					sig = replace(sig, param_type_ids=param_type_ids)

				return_needs_resolve = sig.return_type_id is None
				if not return_needs_resolve and sig.return_type_id is not None:
					ret_def = self.type_table.get(sig.return_type_id)
					if sig.return_type_id == self._unknown:
						return_needs_resolve = True
					elif ret_def.kind is TypeKind.STRUCT:
						base = self.type_table.struct_bases.get(sig.return_type_id)
						inst = self.type_table.get_struct_instance(sig.return_type_id)
						if inst is None and base is not None and base.type_params:
							return_needs_resolve = True
					elif ret_def.kind is TypeKind.INTERFACE:
						base = self.type_table.interface_bases.get(sig.return_type_id)
						inst = self.type_table.get_interface_instance(sig.return_type_id)
						if inst is None and base is not None and base.type_params:
							return_needs_resolve = True
					elif ret_def.kind is TypeKind.VARIANT:
						base = self.type_table.variant_schemas.get(sig.return_type_id)
						inst = self.type_table.get_variant_instance(sig.return_type_id)
						if inst is None and base is not None and base.type_params:
							return_needs_resolve = True
				if return_needs_resolve and sig.return_type is not None:
					local_type_params = {p.name: p.id for p in sig.type_params}
					ret_id = resolve_opaque_type(sig.return_type, self.type_table, module_id=sig.module, type_params=local_type_params)
					sig = replace(sig, return_type_id=ret_id)

				if sig.param_type_ids is None or sig.return_type_id is None:
					continue

				inst_arg_types = _coerce_args_for_params(list(sig.param_type_ids), arg_types)
				req_for_infer = None
				if decl.fn_id is not None:
					req_for_infer = _require_for_fn(decl.fn_id)
				inst_res = _instantiate_sig_with_subst(
					sig=sig,
					arg_types=inst_arg_types,
					expected_type=expected_type,
					explicit_type_args=call_type_args,
					allow_infer=True,
					require_expr=req_for_infer,
					diag_span=call_type_args_span,
					call_kind="free",
					call_name=name,
				)
				if inst_res.error and inst_res.error.kind is InferErrorKind.NO_TYPEPARAMS and call_type_args:
					saw_typed_nongeneric_with_type_args = True
					continue
				if inst_res.error and inst_res.error.kind is InferErrorKind.TYPEARG_COUNT and call_type_args:
					if inst_res.error.expected_count is not None:
						type_arg_counts.add(inst_res.error.expected_count)
					continue
				if inst_res.error and inst_res.error.kind in {InferErrorKind.CANNOT_INFER, InferErrorKind.CONFLICT}:
					saw_infer_incomplete = True
					infer_failures.append(inst_res)
					continue
				if inst_res.error:
					continue
				params = inst_res.inst_params
				result_type = inst_res.inst_return
				inst_subst = inst_res.subst

				if len(params) != len(arg_types):
					continue
				if _args_match_params(list(params), arg_types):
					viable.append(
						(
							decl,
							CallableSignature(param_types=tuple(params), result_type=result_type),
							inst_subst,
						)
					)
			if not viable:
				if call_type_args:
					if type_arg_counts:
						exp = ", ".join(str(n) for n in sorted(type_arg_counts))
						raise ResolutionError(
							f"type argument count mismatch for '{name}': expected one of ({exp}), got {len(call_type_args)}",
							span=call_type_args_span,
						)
					if saw_typed_nongeneric_with_type_args:
						raise ResolutionError(
							f"type arguments require a generic signature for function '{name}'",
							span=call_type_args_span,
						)
					if saw_registry_only_with_type_args:
						raise ResolutionError(
							f"type arguments require a typed signature for function '{name}'",
							span=call_type_args_span,
						)
					raise ResolutionError(f"no matching overload [TC5136] for function '{name}' with provided type arguments")
				if saw_infer_incomplete and infer_failures:
					failure = infer_failures[0]
					ctx = failure.context or InferContext(
						call_kind="free",
						call_name=name,
						span=call_type_args_span or Span(),
						type_param_ids=[],
						type_param_names={},
						param_types=[],
						param_names=None,
						return_type=None,
						arg_types=[],
					)
					msg, notes = _format_infer_failure(ctx, failure)
					raise ResolutionError(msg, span=call_type_args_span, notes=notes)
				if saw_infer_incomplete:
					ctx = InferContext(
						call_kind="free",
						call_name=name,
						span=call_type_args_span or Span(),
						type_param_ids=[],
						type_param_names={},
						param_types=[],
						param_names=None,
						return_type=None,
						arg_types=[],
					)
					res = InferResult(
						ok=False,
						subst=None,
						inst_params=None,
						inst_return=None,
						error=InferError(kind=InferErrorKind.CANNOT_INFER),
						context=ctx,
					)
					msg, notes = _format_infer_failure(ctx, res)
					raise ResolutionError(msg, span=call_type_args_span, notes=notes)
				raise ResolutionError(f"no matching overload [TC5174] for function '{name}' with args {_format_arg_types(arg_types)}{_overload_mismatch_hint(candidates, arg_types)}")
			world = None
			applicable: List[tuple[CallableDecl, CallableSignature, Subst | None]] = []
			require_info: dict[object, tuple[parser_ast.TraitExpr, dict[object, object], str, dict[TypeParamId, tuple[str, int]]]] = {}
			require_failures: list[ProofFailure] = []
			for decl, sig_inst, inst_subst in viable:
				cand_key = decl.fn_id if decl.fn_id is not None else ("callable", decl.callable_id)
				fn_id = _fn_id_for_decl(decl)
				if fn_id is None:
					applicable.append((decl, sig_inst, inst_subst))
					continue
				world = global_trait_world or visible_trait_world
				req = _require_for_fn(fn_id)
				if req is None:
					applicable.append((decl, sig_inst, inst_subst))
					continue
				if req is not None and len(arg_types) == 1:
					ad = self.type_table.get(arg_types[0])
					if ad.kind is TypeKind.FUNCTION:
						facts = _extract_conjunctive_facts(req)
						if facts:
							all_fn = True
							for atom in facts:
								if not isinstance(atom, parser_ast.TraitIs):
									all_fn = False
									break
								trait_name = getattr(atom.trait, "name", None)
								exp = _fn_trait_expected(trait_name) if trait_name is not None else None
								if exp is None:
									all_fn = False
									break
								expected, trait_can_throw = exp
								if ad.can_throw() != trait_can_throw:
									all_fn = False
									break
								if len(ad.param_types) != expected:
									all_fn = False
									break
							if all_fn:
								applicable.append((decl, sig_inst, inst_subst))
								continue
				subjects: set[object] = set()
				_collect_trait_subjects(req, subjects)
				subst: dict[object, object] = {}
				sig = None
				if decl.fn_id is not None and signatures_by_id is not None:
					sig = signatures_by_id.get(decl.fn_id)
				if sig and getattr(sig, "type_params", None):
					type_params = list(getattr(sig, "type_params", []) or [])
					if inst_subst is not None:
						for idx, tp in enumerate(type_params):
							if tp.id in subjects or tp.name in subjects:
								if idx < len(inst_subst.args):
									key = _normalize_type_key(type_key_from_typeid(self.type_table, inst_subst.args[idx]))
									subst[tp.id] = key
									subst[tp.name] = key
					if sig.param_type_ids and len(sig.param_type_ids) == len(arg_types):
						for idx, p in enumerate(sig.param_type_ids):
							pd = self.type_table.get(p)
							if pd.kind is TypeKind.TYPEVAR and pd.type_param_id is not None:
								tp_id = pd.type_param_id
								if tp_id in subjects or type_param_names.get(tp_id) in subjects:
									key = _normalize_type_key(type_key_from_typeid(self.type_table, arg_types[idx]))
									subst[tp_id] = key
									tp_name = type_param_names.get(tp_id)
									if tp_name is not None:
										subst[tp_name] = key
				if sig and sig.param_names:
					for idx, pname in enumerate(sig.param_names):
						if pname in subst:
							continue
						if pname in subjects and idx < len(arg_types):
							key = _normalize_type_key(type_key_from_typeid(self.type_table, arg_types[idx]))
							subst[pname] = key
				if sig and req is not None:
					for atom in _extract_conjunctive_facts(req):
						if not isinstance(atom, parser_ast.TraitIs):
							continue
						trait_name = getattr(atom.trait, "name", None)
						exp = _fn_trait_expected(trait_name) if trait_name is not None else None
						if exp is None:
							continue
						expected, trait_can_throw = exp
						subj = atom.subject
						subj_key = subst.get(subj)
						if subj_key is None and isinstance(subj, parser_ast.TypeNameRef):
							subj_key = subst.get(subj.name)
						if subj_key is None:
							subj_name = _subject_name(subj)
							if subj_name is not None and subj_name in type_param_map and len(arg_types) == 1:
								key = _normalize_type_key(type_key_from_typeid(self.type_table, arg_types[0]))
								tp_id = type_param_map[subj_name]
								subst[tp_id] = key
								subst[subj_name] = key
								subj_key = key
						if subj_key is None and isinstance(subj, TypeParamId) and len(arg_types) == 1:
							key = _normalize_type_key(type_key_from_typeid(self.type_table, arg_types[0]))
							subst[subj] = key
							tp_name = type_param_names.get(subj)
							if tp_name is not None:
								subst[tp_name] = key
							subj_key = key
						if subj_key is None and isinstance(subj, TypeKey):
							subj_key = subj
						if not isinstance(subj_key, TypeKey) or subj_key.name != "fn":
							continue
						fn_args = list(subj_key.args)
						if not fn_args:
							continue
						trait_args = list(getattr(atom.trait, "args", []) or [])
						if len(trait_args) != expected or len(fn_args) != expected:
							continue
						for targ, farg in zip(trait_args, fn_args):
							name = getattr(targ, "name", None)
							if name and name in type_param_map:
								tp_id = type_param_map[name]
								subst[tp_id] = farg
								subst[name] = farg
				if world is None:
					continue
				if req is not None:
					facts = _extract_conjunctive_facts(req)
					if facts:
						all_fn = True
						for atom in facts:
							if not isinstance(atom, parser_ast.TraitIs):
								all_fn = False
								break
							trait_name = getattr(atom.trait, "name", None)
							exp = _fn_trait_expected(trait_name) if trait_name is not None else None
							if exp is None:
								all_fn = False
								break
							expected, trait_can_throw = exp
							subj = atom.subject
							subj_key = subst.get(subj)
							if subj_key is None and isinstance(subj, parser_ast.TypeNameRef):
								subj_key = subst.get(subj.name)
							if subj_key is None and isinstance(subj, TypeKey):
								subj_key = subj
							if subj_key is None and len(arg_types) == 1:
								ad = self.type_table.get(arg_types[0])
								if ad.kind is TypeKind.FUNCTION:
									if ad.can_throw() != trait_can_throw:
										all_fn = False
										break
									if len(ad.param_types) != expected:
										all_fn = False
										break
									continue
							if subj_key is None and len(arg_types) == 1:
								subj_key = _normalize_type_key(type_key_from_typeid(self.type_table, arg_types[0]))
							if not isinstance(subj_key, TypeKey) or subj_key.name != "fn":
								all_fn = False
								break
							if subj_key.fn_throws is True and not trait_can_throw:
								all_fn = False
								break
							if subj_key.fn_throws is False and trait_can_throw:
								all_fn = False
								break
							if len(subj_key.args) != expected:
								all_fn = False
								break
						if all_fn:
							applicable.append((decl, sig_inst, inst_subst))
							scope_map = _param_scope_map(sig)
							require_info[cand_key] = (
								req,
								subst,
								fn_id.module or current_module_name,
								scope_map,
							)
							continue
				env = TraitEnv(
					default_module=fn_id.module or current_module_name,
					default_package=default_package,
					module_packages=module_packages or {},
					assumed_true=set(fn_require_assumed),
					type_table=self.type_table,
				)
				res = prove_expr(world, env, subst, req)
				if res.status is not ProofStatus.PROVED and len(arg_types) == 1:
					ad = self.type_table.get(arg_types[0])
					if ad.kind is TypeKind.FUNCTION:
						facts = _extract_conjunctive_facts(req)
						ok_fn = True
						for atom in facts:
							if not isinstance(atom, parser_ast.TraitIs):
								ok_fn = False
								break
							trait_name = getattr(atom.trait, "name", None)
							exp = _fn_trait_expected(trait_name) if trait_name is not None else None
							if exp is None:
								ok_fn = False
								break
							expected, trait_can_throw = exp
							if ad.can_throw() != trait_can_throw:
								ok_fn = False
								break
							if len(ad.param_types) != expected:
								ok_fn = False
								break
						if ok_fn:
							applicable.append((decl, sig_inst, inst_subst))
							scope_map = _param_scope_map(sig)
							require_info[cand_key] = (
								req,
								subst,
								fn_id.module or current_module_name,
								scope_map,
							)
							continue
				if res.status is ProofStatus.PROVED:
					applicable.append((decl, sig_inst, inst_subst))
					scope_map = _param_scope_map(sig)
					require_info[cand_key] = (
						req,
						subst,
						fn_id.module or current_module_name,
						scope_map,
					)
				else:
					saw_require_failed = True
					origin = ObligationOrigin(
						kind=ObligationOriginKind.CALLEE_REQUIRE,
						label=f"function '{name}'",
						span=Span.from_loc(getattr(req, "loc", None)),
					)
					failure = _require_failure(
						req_expr=req,
						subst=subst,
						origin=origin,
						span=call_type_args_span or Span(),
						env=env,
						world=world,
						result=res,
					)
					if failure is not None:
						require_failures.append(failure)
			if not applicable:
				if saw_require_failed:
					failure = _pick_best_failure(require_failures)
					if failure is not None:
						raise ResolutionError(
							_format_failure_message(failure),
							code=_failure_code(failure),
							span=call_type_args_span,
							notes=_requirement_notes(failure),
						)
					raise ResolutionError(f"trait requirements not met for function '{name}'")
				raise ResolutionError(f"no matching overload [TC5425] for function '{name}' with args {_format_arg_types(arg_types)}{_overload_mismatch_hint(candidates, arg_types)}")
			applicable = _dedupe_by_key(applicable, lambda item: _candidate_key_for_decl(item[0]))
			if len(applicable) == 1:
				return applicable[0][0], applicable[0][1], applicable[0][2]
			winners = _pick_most_specific_items(
				applicable,
				lambda item: _candidate_key_for_decl(item[0]),
				require_info,
			)
			if len(winners) != 1:
				raise ResolutionError(f"ambiguous call to function '{name}' with args {arg_types}")
			return winners[0]

		params: List[ParamId] = []
		param_bindings: List[int] = []
		locals: List[LocalId] = []
		param_binding_ids: dict[str, int] = {}
		if param_types:
			wanted = param_types.keys()
			if declared_param_ids:
				for name in wanted:
					bid = declared_param_ids.get(name)
					if bid is not None:
						param_binding_ids[name] = bid
			else:
				# No declaration map (HIR decoded from a package, a lambda
				# body, hand-built HIR): a parameter's id is the id of a read
				# of its name that is NOT a binding declared inside the body.
				# A nested `val e` that shadows an unread parameter `e` is a
				# binding of its own; taking its id for the parameter's made
				# the two share one identity and one MIR slot.
				declared_in_body: set[int] = set()
				for _decl in iter_hir_walk(body):
					if isinstance(_decl, (H.HLet, H.HLocalConst, H.HParam)) and _decl.binding_id is not None:
						declared_in_body.add(int(_decl.binding_id))
					elif isinstance(_decl, H.HMatchArm):
						declared_in_body.update(int(b) for b in _decl.binder_ids)
					elif isinstance(_decl, (H.HCatchArm, H.HTryExprArm)) and _decl.binder_id is not None:
						declared_in_body.add(int(_decl.binder_id))
				# A reference to a parameter is an `HVar` or an entry of a
				# capture list (`captures(copy e)`): the entry carries the
				# captured binding's id and may be its only use.
				def _scan_param_binds(obj: object) -> None:
					if isinstance(obj, (H.HVar, H.HExplicitCapture)) and obj.binding_id is not None and obj.name in wanted and int(obj.binding_id) not in declared_in_body:
						prev = param_binding_ids.get(obj.name)
						if prev is None or obj.binding_id < prev:
							param_binding_ids[obj.name] = obj.binding_id
					if isinstance(obj, H.HNode) or (is_dataclass(obj) and obj.__class__.__module__.startswith("lang.driftc.stage1")):
						if is_dataclass(obj):
							for f in fields(obj):
								_scan_param_binds(getattr(obj, f.name))
						else:
							for v in obj.__dict__.values():
								_scan_param_binds(v)
					elif isinstance(obj, list):
						for v in obj:
							_scan_param_binds(v)
					elif isinstance(obj, dict):
						for v in obj.values():
							_scan_param_binds(v)

				_scan_param_binds(body)
		# Whatever the source of a parameter's id, no fresh id may equal it.
		for reserved in param_binding_ids.values():
			if isinstance(reserved, int) and self._next_binding_id <= reserved:
				self._next_binding_id = reserved + 1
		self_binding_id = param_binding_ids.get("self")
		self_param_allows_mut_borrow = False
		if self_binding_id is not None and sig is not None:
			self_param_allows_mut_borrow = _self_mode_from_sig(sig) is SelfMode.SELF_BY_REF_MUT

		# Seed parameters if provided.
		for pname, pty in (param_types or {}).items():
			pid = param_binding_ids.get(pname) or self._alloc_param_id()
			params.append(pid)
			param_bindings.append(pid)
			scope_env[-1][pname] = pty
			scope_bindings[-1][pname] = pid
			binding_types[pid] = pty
			binding_names[pid] = pname
			binding_mutable[pid] = bool(param_mutable.get(pname, False)) if param_mutable else False
			if pname == "self" and self_param_allows_mut_borrow:
				binding_mutable[pid] = True
			binding_place_kind[pid] = PlaceKind.PARAM
			if pty is not None and self.type_table.get(pty).kind is TypeKind.REF:
				ref_origin_param[pid] = pid
				binding_param_ref_mut[pid] = bool(self.type_table.get(pty).ref_mut)
			elif pname == "self" and self_param_allows_mut_borrow:
				binding_param_ref_mut[pid] = True

		def record_expr(expr: H.HExpr, ty: TypeId) -> TypeId:
			if drift_debug.enabled("local_types_trace") and isinstance(expr, H.HLiteralBool) and ty != self._bool:
				td = self.type_table.get(ty)
				fn = fn_id
				span = getattr(expr, "loc", Span())
				print(f"[drift:debug][local_types_trace] fn={fn} record_expr=HLiteralBool node_id={expr.node_id} ty={ty}:{td.kind.name}:{td.name} span={span}", file=sys.stderr)
			expr_types[expr.node_id] = ty
			if self.type_table is not None and self.type_table.type_provenance_enabled():
				span = getattr(expr, "loc", None)
				self.type_table.record_type_provenance(
					ty,
					phase="typecheck",
					kind="expr",
					span=span,
					note=type(expr).__name__,
				)
			return ty

		def record_iface_coercion(expr: H.HExpr, target_iface: TypeId) -> None:
			iface_coercions[expr.node_id] = target_iface

		def record_borrowed_iface_coercion(expr: H.HExpr, target_ref: TypeId) -> None:
			borrowed_iface_coercions[expr.node_id] = target_ref

		def record_ptr_to_ref_coercion(expr: H.HExpr, target_ref: TypeId) -> None:
			ptr_to_ref_coercions[expr.node_id] = target_ref

		# Patch B Sites 5 & 6: when an iface_coercion target is a concrete
		# `Callback*` / `CallbackThrow*`, route through the canonical
		# `_implicit_callback_wrap` helper instead of recording a raw
		# coercion (which would lower as `M.ConstructIfaceValue` over a
		# lambda value, breaking codegen since lambdas don't implement
		# the iface). Returns a `CallbackWrapResult` — see the dataclass
		# in `call_resolver.py` for the WRAPPED / REJECTED / SKIP
		# contract. Caller MUST distinguish all three; in particular,
		# REJECTED forbids the raw `record_iface_coercion` fallback.
		# Built lazily so the adapter binds `type_expr` etc. after they
		# are defined later in this function.
		def _try_callback_wrap_for_iface_slot(arg: object, have_ty: TypeId | None, want_ty: TypeId):
			class _Ctx:
				pass
			c = _Ctx()
			c.type_table = self.type_table
			c.unknown_ty = self._unknown
			c.type_expr = type_expr
			c.alloc_callsite_id = _alloc_callsite_id
			c.alloc_node_id = _assign_node_id
			# Borrowed-capture rejection at this site is owned by
			# `type_expr(HLambda, expected_type=Callback*)` — see
			# `_expected_function_shape` and the captureless-coercion
			# branch below. The helper still returns REJECTED when it
			# detects an already-poisoned arg so the caller does not
			# record a raw iface_coercion over it.
			c.diagnostics = diagnostics
			c.tc_diag = _tc_diag
			c.fnptr_const_for_binding = _fnptr_const_for_binding
			return _try_wrap_arg_for_callback_field(c, arg=arg, have_ty=have_ty, want_ty=want_ty)

		def iface_assignable(src: TypeId, dst: TypeId) -> bool:
			if src == dst:
				return True
			src_def = self.type_table.get(src)
			dst_def = self.type_table.get(dst)
			if src_def.kind is not TypeKind.INTERFACE or dst_def.kind is not TypeKind.INTERFACE:
				return False
			try:
				dst_inst = self.type_table.get_interface_instance(dst)
				dst_base = dst_inst.base_id if dst_inst is not None else dst
				view_map = self.type_table.interface_instance_view_map(src)
				return view_map.get(dst_base) == dst
			except Exception:
				return False

		def record_call_info(
			expr: H.HCall,
			*,
			param_types: List[TypeId],
			return_type: TypeId,
			can_throw: bool,
			target: CallTarget,
			declared_terminal_throws: bool = False,
		) -> None:
			if target.kind is CallTargetKind.DIRECT and target.symbol is not None and signatures_by_id is not None and getattr(expr, "loc", None) is not None:
				sig = signatures_by_id.get(target.symbol)
				if sig is not None and bool(getattr(sig, "declared_unsafe", False)):
					_is_extern_c_call = bool(getattr(sig, "is_extern_c", False))
					if not unsafe_allowed_module and not allow_unsafe_without_block_local:
						if _is_extern_c_call:
							# For extern C: if the call IS in an unsafe block,
							# the only problem is the missing flag — don't also
							# claim the call lacks an unsafe block.
							if unsafe_context:
								diagnostics.append(_tc_diag(message="unsafe block requires --allow-unsafe", severity="error", span=getattr(expr, "loc", Span())))
							else:
								diagnostics.append(_tc_diag(message="call to extern C function requires unsafe block", severity="error", span=getattr(expr, "loc", Span())))
						else:
							diagnostics.append(_tc_diag(message="unsafe call requires --allow-unsafe", severity="error", span=getattr(expr, "loc", Span())))
					elif not unsafe_context and not allow_unsafe_without_block_local:
						if _is_extern_c_call:
							diagnostics.append(_tc_diag(message="call to extern C function requires unsafe block", severity="error", span=getattr(expr, "loc", Span())))
						else:
							diagnostics.append(_tc_diag(message="unsafe call requires unsafe block", severity="error", span=getattr(expr, "loc", Span())))
			if target.kind is CallTargetKind.DIRECT and target.symbol is not None and signatures_by_id is not None:
				sig = signatures_by_id.get(target.symbol)
				if _force_boundary_can_throw(sig, target.symbol):
					can_throw = True
			info = CallInfo(
				target=target,
				sig=CallSig(param_types=tuple(param_types), user_ret_type=return_type, can_throw=bool(can_throw), declared_terminal_throws=declared_terminal_throws),
			)
			if self.type_table is not None and self.type_table.type_provenance_enabled():
				span = getattr(expr, "loc", None)
				note = f"callsite:{getattr(expr, 'callsite_id', None)}"
				for tid in param_types:
					self.type_table.record_type_provenance(
						tid,
						phase="typecheck",
						kind="call_param",
						span=span,
						note=note,
					)
				self.type_table.record_type_provenance(
					return_type,
					phase="typecheck",
					kind="call_ret",
					span=span,
					note=note,
				)
			csid = getattr(expr, "callsite_id", None)
			if isinstance(csid, int):
				csid = _record_call_info(expr, info)
				if drift_debug.enabled("callsite"):
					try:
						fn = getattr(expr, "fn", None)
						fn_kind = type(fn).__name__ if fn is not None else None
						fn_name = getattr(fn, "name", None) or getattr(fn, "member", None)
						print(f"[callsite] record CallInfo fn={function_symbol(fn_id)} csid={csid} fn_kind={fn_kind} name={fn_name}", file=sys.stderr)
					except Exception:
						pass
			elif callable_registry is not None:
				diagnostics.append(
					_tc_diag(
						message="internal: missing callsite_id on call node",
						severity="error",
						span=getattr(expr, "span", Span()),
					)
				)

		def record_call_resolution(expr: H.HCall, resolution: CallableDecl | MethodResolution) -> None:
			call_resolutions[expr.node_id] = resolution

		def record_invoke_call_info(
			expr: "H.HInvoke",
			*,
			param_types: List[TypeId],
			return_type: TypeId,
			can_throw: bool,
		) -> None:
			info = CallInfo(
				target=CallTarget.indirect(expr.callee.node_id),
				sig=CallSig(
					param_types=tuple(param_types),
					user_ret_type=return_type,
					can_throw=bool(can_throw),
					includes_callee=False,
				),
			)
			if self.type_table is not None and self.type_table.type_provenance_enabled():
				span = getattr(expr, "loc", None)
				note = f"callsite:{getattr(expr, 'callsite_id', None)}"
				for tid in param_types:
					self.type_table.record_type_provenance(
						tid,
						phase="typecheck",
						kind="call_param",
						span=span,
						note=note,
					)
				self.type_table.record_type_provenance(
					return_type,
					phase="typecheck",
					kind="call_ret",
					span=span,
					note=note,
				)
			csid = getattr(expr, "callsite_id", None)
			if isinstance(csid, int):
				_record_call_info(expr, info)
			elif callable_registry is not None:
				diagnostics.append(
					_tc_diag(
						message="internal: missing callsite_id on invoke node",
						severity="error",
						span=getattr(expr, "span", Span()),
					)
				)

		def record_method_call_info(
			expr: H.HMethodCall,
			*,
			param_types: List[TypeId],
			return_type: TypeId,
			can_throw: bool,
			target: FunctionId,
		) -> None:
			info = CallInfo(
				target=CallTarget.direct(target),
				sig=CallSig(param_types=tuple(param_types), user_ret_type=return_type, can_throw=bool(can_throw)),
			)
			if self.type_table is not None and self.type_table.type_provenance_enabled():
				span = getattr(expr, "loc", None)
				note = f"callsite:{getattr(expr, 'callsite_id', None)}"
				for tid in param_types:
					self.type_table.record_type_provenance(
						tid,
						phase="typecheck",
						kind="call_param",
						span=span,
						note=note,
					)
				self.type_table.record_type_provenance(
					return_type,
					phase="typecheck",
					kind="call_ret",
					span=span,
					note=note,
				)
			csid = getattr(expr, "callsite_id", None)
			if isinstance(csid, int):
				# _record_call_info no longer reassigns callsite_ids (a
				# different-owner collision now fails loudly), so the returned
				# csid always equals expr.callsite_id — the obsolete
				# `prev_csid != csid` instantiation-migration is gone.
				csid = _record_call_info(expr, info)
				inst = instantiations_by_callsite_id.get(csid)
				if inst is None and isinstance(expr, H.HCall):
					callee_expr = getattr(expr, "fn", None)
					if isinstance(callee_expr, H.HTypeApply):
						type_app_node_id = getattr(callee_expr, "node_id", None)
						if isinstance(type_app_node_id, int):
							inst_node = instantiations_by_node_id.get(type_app_node_id)
							if inst_node is not None:
								instantiations_by_callsite_id[csid] = inst_node
								inst = inst_node
				if inst is None and isinstance(expr, H.HCall):
					explicit_type_args = list(getattr(expr, "type_args", None) or [])
					if explicit_type_args:
						target_sig = signatures_by_id.get(target) if signatures_by_id is not None else None
						target_tparams = list(getattr(target_sig, "type_params", None) or [])
						if target_tparams and len(explicit_type_args) == len(target_tparams):
							type_arg_ids = [
								resolve_opaque_type(
									targ,
									self.type_table,
									module_id=current_module_name,
									type_params=type_param_map,
								)
								for targ in explicit_type_args
							]
							if not any(self.type_table.has_typevar(tid) for tid in type_arg_ids):
								record_instantiation(
									callsite_id=csid,
									target_fn_id=target,
									impl_args=tuple(),
									fn_args=tuple(type_arg_ids),
									callsite_span=getattr(expr, "loc", None),
								)
								inst = instantiations_by_callsite_id.get(csid)
				if inst is not None:
					key = getattr(inst, "target_key", None)
					type_args = tuple(getattr(inst, "type_args", ()) or ())
					if isinstance(key, FunctionKey) and type_args:
						# Arc runtime boundary: if the callee is an
						# `@intrinsic` generic, keep the CallInfo at
						# `CallTarget.intrinsic(...)` (set just above
						# by the method-resolution intrinsic rewrite)
						# — do NOT overwrite it with the inst
						# Direct-target of a bodyless template.
						# Monomorphization is skipped for intrinsic
						# templates in driftc.py; the MIR lowering
						# redirects intrinsic calls to the matching
						# `_arc_*_impl<T>` helper.
						_rec_intrinsic = False
						if signatures_by_id is not None:
							for _fid, _sig in signatures_by_id.items():
								if _fid.module != key.module_path:
									continue
								if _fid.name != key.name:
									continue
								if bool(getattr(_sig, "is_intrinsic", False)):
									_rec_intrinsic = True
								break
						if not _rec_intrinsic:
							inst_key = build_instantiation_key(
								key,
								type_args,
								type_table=self.type_table,
								can_throw=bool(info.sig.can_throw),
							)
							inst_name = f"{key.name}__inst__{instantiation_key_hash(inst_key)}"
							inst_fn_id = FunctionId(module=key.module_path, name=inst_name, ordinal=0)
							call_info_by_callsite_id[csid] = CallInfo(
								target=CallTarget.direct(inst_fn_id),
								sig=info.sig,
							)
			elif callable_registry is not None:
				diagnostics.append(
					_tc_diag(
						message="internal: missing callsite_id on method call node",
						severity="error",
						span=getattr(expr, "span", Span()),
					)
				)

		def record_instantiation(
			*,
			callsite_id: int | None,
			node_id: int | None = None,
			target_fn_id: FunctionId | None,
			impl_args: Tuple[TypeId, ...],
			fn_args: Tuple[TypeId, ...],
			callsite_span: Span | None = None,
		) -> None:
			if target_fn_id is None or function_keys_by_fn_id is None:
				return
			key = function_keys_by_fn_id.get(target_fn_id)
			if key is None:
				return
			type_args = tuple(impl_args) + tuple(fn_args)
			if not type_args:
				return
			if isinstance(callsite_id, int):
				instantiations_by_callsite_id[callsite_id] = CallInstantiation(target_key=key, type_args=type_args)
				info = call_info_by_callsite_id.get(callsite_id)
				if info is not None:
					inst_can_throw = info.sig.can_throw
					if signatures_by_id is not None:
						sig = signatures_by_id.get(target_fn_id)
						if sig is not None and sig.declared_can_throw is not None:
							inst_can_throw = bool(sig.declared_can_throw)
					inst_key = build_instantiation_key(
						key,
						type_args,
						type_table=self.type_table,
						can_throw=bool(inst_can_throw),
					)
					inst_name = f"{key.name}__inst__{instantiation_key_hash(inst_key)}"
					inst_fn_id = FunctionId(module=key.module_path, name=inst_name, ordinal=0)
					_write_call_info_respecting_intrinsic(
						callsite_id,
						CallInfo(
							target=CallTarget.direct(inst_fn_id),
							sig=CallSig(
								param_types=info.sig.param_types,
								user_ret_type=info.sig.user_ret_type,
								can_throw=bool(inst_can_throw),
								includes_callee=info.sig.includes_callee,
								declared_terminal_throws=info.sig.declared_terminal_throws,
							),
						),
						template_key=key,
					)
			elif isinstance(node_id, int):
				instantiations_by_node_id[node_id] = CallInstantiation(target_key=key, type_args=type_args)
			elif callable_registry is not None:
				diagnostics.append(
					_tc_diag(
						message="internal: missing callsite_id on instantiation call node",
						severity="error",
						span=callsite_span or Span(),
					)
				)

		_intrinsic_method_fn_ids: dict[str, FunctionId] = {}

		def _intrinsic_method_fn_id(method_name: str) -> FunctionId:
			fn_id = _intrinsic_method_fn_ids.get(method_name)
			if fn_id is None:
				fn_id = FunctionId(module="lang.__intrinsic", name=f"__method::{method_name}", ordinal=0)
				_intrinsic_method_fn_ids[method_name] = fn_id
			return fn_id

		# (method_wrapper_by_target removed — Option B has no wrappers)

		# Precompute constructor-name visibility for diagnostics.
		#
		# MVP constructor resolution rule:
		# - Constructors are unqualified identifiers.
		# - Constructor calls in expression position require an *expected variant type*.
		# - Without an expected type, the compiler diagnoses instead of guessing.
		ctor_to_variant_bases: dict[str, list[TypeId]] = {}
		visible_ctor_module_ids = set(visible_modules or ())
		visible_ctor_module_ids.add(current_module)
		if prelude_module_id is not None:
			visible_ctor_module_ids.add(prelude_module_id)

		def _ctor_module_visible(module_name: str | None) -> bool:
			if module_name is None:
				return False
			if visibility_provenance:
				mod_id = module_ids_by_name.get(module_name)
				if mod_id is None:
					return False
				return mod_id in visible_ctor_module_ids
			# Best-effort fallback when no provenance is available: current module only.
			return module_name == current_module_name

		def _ensure_field_visible(struct_id: TypeId, field_name: str, span: Span) -> bool:
			td = self.type_table.get(struct_id)
			def_mod = td.module_id
			if def_mod is None or def_mod == current_module_name:
				return True
			info = self.type_table.struct_field_info(struct_id, field_name)
			if info is None:
				return True
			_is_pub = info[2]
			if _is_pub:
				return True
			diagnostics.append(
				_tc_diag(
					message=f"field '{field_name}' is private",
					severity="error",
					span=span,
					code="E-PRIVATE-FIELD",
				)
			)
			return False

		items = list(getattr(self.type_table, "variant_schemas", {}).items())
		items.sort(key=lambda kv: (kv[1].module_id, kv[1].name))
		for base_id, schema in items:
			if not _ctor_module_visible(schema.module_id):
				continue
			for arm in schema.arms:
				ctor_to_variant_bases.setdefault(arm.name, []).append(base_id)

		def _check_integer_divisor(lhs_ty: TypeId, rhs: H.HExpr) -> None:
			if lhs_ty in (self._int, self._uint, self._uint64) and isinstance(rhs, (H.HLiteralInt, H.HLiteralUint, H.HLiteralUint64)) and rhs.value == 0:
				diagnostics.append(_tc_diag(message="integer division or remainder by literal zero", code="E-INT-DIV-ZERO", severity="error", span=rhs.loc))

		def type_expr(
			expr: H.HExpr,
			*,
			allow_exception_init: bool = False,
			used_as_value: bool = True,
			defer_value_use: bool = False,
			expected_type: TypeId | None = None,
		) -> TypeId:
			# `used_as_value` = SEMANTIC value context: True means the
			# expression produces a value here, so value-control-flow
			# expressions (match / ternary) type to their arm result type
			# rather than Void.  `defer_value_use` = defer the value-USE
			# accounting (the Copy-value requirement) to a later phase.
			# A CALL ARGUMENT is semantically a value (used_as_value=True)
			# even though its move/borrow accounting is deferred to
			# autoborrow (defer_value_use=True) — the two must not be
			# conflated (a `match`/ternary in argument position is a value,
			# not a statement).  The two flags are independent; only the
			# Copy-value side effect below honors `defer_value_use`.
			_copy_use = used_as_value and not defer_value_use
			nonlocal return_type
			nonlocal catch_depth
			nonlocal unsafe_context
			# Auto-try contract state — must save/restore across lambda
			# boundaries so a `throws` outer fn does not leak its auto-try
			# context into a nothrow lambda body (Bug A — 0.31.38).
			nonlocal fn_declared_throws
			nonlocal try_block_depth
			def _resolve_struct_field_type(struct_id: TypeId, field_name: str) -> tuple[int, TypeId] | None:
				info = self.type_table.struct_field(struct_id, field_name)
				if info is not None:
					idx, field_ty = info
					field_def = self.type_table.get(field_ty)
					if field_def.kind is not TypeKind.UNKNOWN:
						return info
				schema = self.type_table.struct_bases.get(struct_id)
				if schema is None or not schema.type_params:
					return info
				type_args: list[TypeId] = []
				for tp_name in schema.type_params:
					tp_id = type_param_map.get(tp_name)
					if tp_id is None:
						type_args.append(self._unknown)
					else:
						type_args.append(self.type_table.ensure_typevar(tp_id, name=tp_name))
				# Closure-stable: read the current-function signature via
				# `fn_sig` (assigned in `check_function` and never rebound
				# inside `type_expr`).  Plain `sig` is locally rebound
				# elsewhere inside `type_expr` (e.g. the call-resolution
				# branches), which makes Python treat it as a local of
				# `type_expr`; the free-variable cell is unbound when
				# this fallback fires before the first rebind on a
				# given typecheck visit.  Pinned by
				# `lang/tests/driver/test_generic_impl_typevar_field_method.py`.
				if fn_sig is not None and fn_sig.impl_target_type_id == struct_id and fn_sig.impl_target_type_args and len(fn_sig.impl_target_type_args) == len(schema.type_params):
					for idx, arg in enumerate(fn_sig.impl_target_type_args):
						if idx < len(type_args) and type_args[idx] == self._unknown:
							type_args[idx] = arg
				inst_id = self.type_table.ensure_struct_template(struct_id, type_args) if any(self.type_table.has_typevar(t) for t in type_args) else self.type_table.ensure_struct_instantiated(struct_id, type_args)
				return self.type_table.struct_field(inst_id, field_name)

			def _expr_reads_through_ref_projection(node: H.HExpr) -> bool:
				if isinstance(node, H.HField):
					sub_ty = type_expr(node.subject, used_as_value=False)
					sub_td = self.type_table.get(sub_ty) if sub_ty is not None else None
					if sub_td is not None and sub_td.kind is TypeKind.REF:
						return True
					return _expr_reads_through_ref_projection(node.subject)
				if isinstance(node, H.HIndex):
					sub_ty = type_expr(node.subject, used_as_value=False)
					sub_td = self.type_table.get(sub_ty) if sub_ty is not None else None
					if sub_td is not None and sub_td.kind is TypeKind.REF:
						return True
					return _expr_reads_through_ref_projection(node.subject)
				if hasattr(H, "HPlaceExpr") and isinstance(node, getattr(H, "HPlaceExpr")):
					base_ty = type_expr(node.base, used_as_value=False)
					base_td = self.type_table.get(base_ty) if base_ty is not None else None
					if base_td is not None and base_td.kind is TypeKind.REF and len(getattr(node, "projections", []) or []) > 0:
						return True
				return False

			def _best_effort_span_for_expr(node: H.HExpr) -> Span:
				span = Span.from_loc(getattr(node, "loc", None))
				if span.line is not None:
					return span
				if isinstance(node, H.HField):
					return _best_effort_span_for_expr(node.subject)
				if isinstance(node, H.HIndex):
					sub_span = _best_effort_span_for_expr(node.subject)
					if sub_span.line is not None:
						return sub_span
					return Span.from_loc(getattr(node.index, "loc", None))
				if hasattr(H, "HPlaceExpr") and isinstance(node, getattr(H, "HPlaceExpr")):
					base_span = _best_effort_span_for_expr(node.base)
					if base_span.line is not None:
						return base_span
				return span
			# Literals.
			if isinstance(expr, H.HLiteralInt):
				if expected_type == self._uint:
					return record_expr(expr, self._uint)
				if expected_type == self._uint64:
					return record_expr(expr, self._uint64)
				if expected_type == self.type_table.ensure_byte():
					return record_expr(expr, expected_type)
				return record_expr(expr, self._int)
			if hasattr(H, "HLiteralUint") and isinstance(expr, getattr(H, "HLiteralUint")):
				_uint_max = self.type_table.uint_max
				_uint_bits = self.type_table.word_bits
				if expr.value < 0 or expr.value > _uint_max:
					diagnostics.append(_tc_diag(message=f"Uint literal {expr.value}u is out of range [0, 2^{_uint_bits}-1]", code="E-UINT-OVERFLOW", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, self._uint)
			if hasattr(H, "HLiteralUint64") and isinstance(expr, getattr(H, "HLiteralUint64")):
				if expr.value < 0 or expr.value > 0xFFFFFFFFFFFFFFFF:
					diagnostics.append(_tc_diag(message=f"Uint64 literal {expr.value}u64 is out of range [0, 2^64-1]", code="E-UINT64-OVERFLOW", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, self._uint64)
			if hasattr(H, "HLiteralFloat") and isinstance(expr, getattr(H, "HLiteralFloat")):
				return record_expr(expr, self._float)
			if isinstance(expr, H.HLiteralBool):
				return record_expr(expr, self._bool)
			if isinstance(expr, H.HTraitExpr):
				diagnostics.append(
					_tc_diag(
						message="trait propositions are only allowed in require clauses or if guards",
						code="E-TRAIT-PROP-VALUE-POS",
						severity="error",
						span=getattr(expr, "loc", Span()),
					)
				)
				return record_expr(expr, self._unknown)
			if isinstance(expr, H.HLiteralString):
				return record_expr(expr, self._string)
			if isinstance(expr, H.HFString):
				# f-strings are sugar that ultimately produce a String.
				#
				# MVP rules (from spec-change request):
				# - Each hole expression must be one of {Bool, Int, Uint, Float, String}.
				# - `:spec` is supported syntactically, but only the empty spec is
				#   accepted for now (future work will validate a richer subset).
				for hole in expr.holes:
					hole_ty = type_expr(hole.expr)
					if hole.spec:
						diagnostics.append(
							_tc_diag(
								message="E-FSTR-BAD-SPEC: non-empty :spec is not supported yet (MVP: empty only)",
								severity="error",
								span=getattr(hole, "loc", Span()),
							)
						)
					if hole_ty not in (self._bool, self._int, self._uint, self._float, self._string):
						pretty = self.type_table.get(hole_ty).name if hole_ty is not None else "Unknown"
						diagnostics.append(
							_tc_diag(
								message=f"E-FSTR-UNSUPPORTED-TYPE: f-string hole value is not formattable in v1 (have {pretty})",
								severity="error",
								span=getattr(hole, "loc", Span()),
							)
						)
				return record_expr(expr, self._string)

			if isinstance(expr, H.HCast):
				target_ty: TypeId | None = None
				try:
					_reject_fixed_width_type_expr(
						expr.target_type_expr,
						getattr(expr.target_type_expr, "module_id", None) or current_module_name,
						getattr(expr, "loc", Span()),
					)
					target_ty = resolve_opaque_type(expr.target_type_expr, self.type_table, module_id=current_module_name)
				except Exception:
					target_ty = None
				if target_ty is None:
					diagnostics.append(
						_tc_diag(
							message="cast<T>(...) has an invalid target type",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				target_def = self.type_table.get(target_ty)
				def _is_uint_scalar_type(tid: TypeId | None) -> bool:
					if tid is None:
						return False
					td = self.type_table.get(tid)
					return td.kind is TypeKind.SCALAR and td.name == "Uint"
				if target_def.kind is TypeKind.FUNCTION:
					expected_fn = _expected_function_shape(target_ty)
					if expected_fn is None:
						return record_expr(expr, self._unknown)
					if isinstance(expr.value, H.HVar) and expr.value.binding_id is None:
						name = expr.value.name
						is_bound = any(name in scope for scope in scope_env)
						is_const = False
						if not is_bound:
							const_mod = expr.value.module_id or current_module_name
							if const_mod is not None:
								is_const = self.type_table.lookup_const(f"{const_mod}::{name}") is not None
						if not is_bound and not is_const:
							resolution = _resolve_function_reference_value(
								name=name,
								module_name=expr.value.module_id,
								expected_type=target_ty,
								span=getattr(expr, "loc", Span()),
								diag_mode="cast",
								allow_thunk=False,
							)
							if resolution is not None:
								if resolution.fn_ref is None:
									return record_expr(expr, self._unknown)
								fnptr_consts_by_node_id[expr.node_id] = (resolution.fn_ref, resolution.call_sig)
								return record_expr(expr, target_ty)
					inner_ty = type_expr(expr.value, expected_type=None)
					if inner_ty != target_ty:
						inner_pretty = self._pretty_type_name(inner_ty, current_module=current_module_name) if inner_ty is not None else "Unknown"
						target_pretty = self._pretty_type_name(target_ty, current_module=current_module_name)
						diagnostics.append(
							_tc_diag(
								message=f"cannot cast expression of type {inner_pretty} to {target_pretty}",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					return record_expr(expr, target_ty)
				if target_def.kind is TypeKind.RAW_PTR:
					inner_ty = type_expr(expr.value, expected_type=None)
					if inner_ty is None:
						return record_expr(expr, self._unknown)
					inner_def = self.type_table.get(inner_ty)
					if inner_def.kind is TypeKind.RAW_PTR or _is_uint_scalar_type(inner_ty):
						return record_expr(expr, target_ty)
					inner_pretty = self._pretty_type_name(inner_ty, current_module=current_module_name)
					target_pretty = self._pretty_type_name(target_ty, current_module=current_module_name)
					diagnostics.append(
						_tc_diag(
							message=f"cannot cast expression of type {inner_pretty} to {target_pretty}",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if target_def.kind is TypeKind.SCALAR and target_def.name in ("Int", "Uint", "Uint64", "Int32", "Uint32", "Byte", "Bool"):
					inner_ty = type_expr(expr.value, expected_type=None)
					if inner_ty is None:
						return record_expr(expr, self._unknown)
					inner_def = self.type_table.get(inner_ty)
					if target_def.name == "Uint" and inner_def.kind is TypeKind.RAW_PTR:
						return record_expr(expr, target_ty)
					if inner_def.kind is TypeKind.SCALAR and inner_def.name in ("Int", "Uint", "Uint64", "Int32", "Uint32", "Byte", "Bool"):
						return record_expr(expr, target_ty)
					inner_pretty = self._pretty_type_name(inner_ty, current_module=current_module_name)
					target_pretty = self._pretty_type_name(target_ty, current_module=current_module_name)
					diagnostics.append(
						_tc_diag(
							message=f"cannot cast expression of type {inner_pretty} to {target_pretty}",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				pretty = self._pretty_type_name(target_ty, current_module=current_module_name)
				diagnostics.append(
					_tc_diag(
						message=(
							"cast<T>(...) is only supported for function or numeric scalar types in this build "
							f"(requested T = {pretty})"
						),
						severity="error",
						span=getattr(expr, "loc", Span()),
					)
				)
				return record_expr(expr, self._unknown)

			if isinstance(expr, H.HFnPtrConst):
				call_sig = getattr(expr, "call_sig", None)
				if call_sig is None:
					diagnostics.append(
						_tc_diag(
							message="internal: function pointer constant missing call signature",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				fn_ty = self.type_table.ensure_function(
					list(call_sig.param_types),
					call_sig.user_ret_type,
					can_throw=bool(call_sig.can_throw),
				)
				return record_expr(expr, fn_ty)

			# Names and bindings.
			if isinstance(expr, H.HVar):
				def _scope_lookup_binding_id(var_name: str) -> Optional[int]:
					for scope in reversed(scope_bindings):
						if var_name not in scope:
							continue
						cand_id = scope[var_name]
						cand_name = binding_names.get(cand_id)
						if cand_name is not None and cand_name != var_name:
							continue
						return cand_id
					return None
				if expr.binding_id is not None:
					bound_name = binding_names.get(expr.binding_id)
					if bound_name is not None and bound_name != expr.name:
						expr.binding_id = None
				if expr.module_id is None:
					scoped_id = _scope_lookup_binding_id(expr.name)
					if scoped_id is not None and expr.binding_id != scoped_id:
						expr.binding_id = scoped_id
					# Pending-lambda VALUE-USE finalization: the first semantic
					# value reference (alias initializer, return value, call
					# argument, move/borrow subject, discarded read) resolves
					# the deferred stored lambda through the shared total
					# outcome — captureless inferable installs the concrete
					# thin function type; capturing/unconstrained emits its ONE
					# approved primary and diagnoses the binding.  Runs through
					# the owner's transaction barrier, so speculative probes
					# defer instead of leaking.  Direct HCall/HInvoke callees
					# were already pre-resolved by their own consumers (the
					# binding is no longer pending here — no double handling).
					_pend_new_ty = _finalize_pending_value_use(getattr(expr, "binding_id", None), expected_type)
					if _pend_new_ty is not None:
						for _senv, _sbind in zip(reversed(scope_env), reversed(scope_bindings)):
							if _sbind.get(expr.name) == expr.binding_id:
								_senv[expr.name] = _pend_new_ty
								break
				if expr.binding_id is not None:
					bound = binding_types.get(expr.binding_id)
					if bound is None or self.type_table.get(bound).kind is TypeKind.UNKNOWN:
						if expr.module_id is None:
							candidate = _scope_lookup_binding_id(expr.name)
							if candidate is not None:
								cand_ty = binding_types.get(candidate)
								if cand_ty is not None and self.type_table.get(cand_ty).kind is not TypeKind.UNKNOWN:
									expr.binding_id = candidate
									bound = cand_ty
					if bound is not None:
						if self.type_table.get(bound).kind is TypeKind.UNKNOWN and _binding_has_unknown_cause(expr.binding_id):
							# Transparent value flow: a read of a causally diagnosed
							# Unknown binding carries the cause to the expression
							# node (HMove/ternary/HLet propagation reads it there).
							_mark_node_unknown_cause(getattr(expr, "node_id", None), "caused-binding-read")
						cap_kind = _explicit_capture_kind(expr.binding_id)
						if cap_kind in ("ref", "ref_mut"):
							# A dereference operand or reference initializer needs the
							# reference itself. Preserve existing value reads (e.g. x + 1).
							ref_ty = _capture_binding_type(cap_kind, bound)
							if not used_as_value or expected_type == ref_ty:
								bound = ref_ty
						binding_for_var[expr.node_id] = expr.binding_id
						_require_copy_value(bound, span=getattr(expr, "loc", Span()), name=expr.name, used_as_value=_copy_use, expr=expr)
						return record_expr(expr, bound)
				# Module-scoped compile-time constants.
				#
				# Consts live outside local scope bindings. We resolve them here so
				# later stages can:
				# - type-check `CONST` like a literal of its declared type,
				# - lower it to an immediate MIR/LLVM constant at each use site.
				#
				# Resolution order:
				#   1) local/param bindings (lexical scopes),
				#   2) module-qualified const symbols (`mod::NAME`) present in the TypeTable,
				#   3) unqualified const names resolved within the current module id.
				if expr.binding_id is None:
					const_mod = expr.module_id if expr.module_id is not None else current_module_name
					if const_mod is not None:
						cv = self.type_table.lookup_const(f"{const_mod}::{expr.name}")
						if cv is not None:
							ty_id, _val = cv
							# Stamp the resolved module on the node.  MIR
							# lowering re-resolves consts by name; without
							# the stamp it guesses the module from the
							# MirFunc name, which for interface-impl
							# methods ("Type::Iface::method") has no module
							# prefix — the lookup misses and strict typed
							# mode ICEs with "missing binding_id for local
							# read" (E-AUTO-91e8ffe5).
							expr.module_id = const_mod
							_require_copy_value(ty_id, span=getattr(expr, "loc", Span()), name=expr.name, used_as_value=_copy_use)
							return record_expr(expr, ty_id)
				if expr.module_id is None and expr.binding_id is None:
					scoped_id = _scope_lookup_binding_id(expr.name)
					if scoped_id is not None:
						expr.binding_id = scoped_id
				if expr.module_id is None:
					for scope in reversed(scope_env):
						if expr.name in scope:
							if expr.binding_id is not None:
								binding_for_var[expr.node_id] = expr.binding_id
							ty_id = scope[expr.name]
							# Local consts re-materialize at each use site; skip Copy check.
							if expr.binding_id is None or int(expr.binding_id) not in local_const_binding_ids:
								_require_copy_value(ty_id, span=getattr(expr, "loc", Span()), name=expr.name, used_as_value=_copy_use, expr=expr)
							return record_expr(expr, ty_id)
				# Function reference in value position (typed context preferred).
				resolution = _resolve_function_reference_value(
					name=expr.name,
					module_name=expr.module_id,
					expected_type=expected_type,
					span=getattr(expr, "loc", Span()),
					diag_mode="value",
					allow_thunk=True,
				)
				if resolution is not None:
					if resolution.fn_ref is None:
						return record_expr(expr, self._unknown)
					fnptr_consts_by_node_id[expr.node_id] = (resolution.fn_ref, resolution.call_sig)
					return record_expr(expr, resolution.fn_type)
				if expr.binding_id is None:
					for scope in reversed(scope_bindings):
						if expr.name in scope:
							expr.binding_id = scope[expr.name]
							binding_for_var[expr.node_id] = expr.binding_id
							bid_ty = binding_types.get(expr.binding_id, self._unknown)
							return record_expr(expr, bid_ty)
				# NO function-wide binding_names fallback here: names resolve
				# only through binding identity or the ACTIVE lexical scopes
				# above.  A function-wide name table is history, not a scope —
				# resolving through it rebound out-of-scope names (e.g. a
				# popped catch binder) to stale bindings and their stale
				# types, masking the required unknown-name diagnostic.
				if expr.binding_id is not None:
					bid_ty = binding_types.get(expr.binding_id)
					if bid_ty is not None:
						binding_for_var[expr.node_id] = expr.binding_id
						return record_expr(expr, bid_ty)
				diagnostics.append(
					_tc_diag(
						message=f"unknown name '{user_facing_binding_name(expr.name)}'",
						severity="error",
						span=getattr(expr, "loc", Span()),
						# Same stable code as the phase-2 checker's unknown-name
						# diagnostic — one meaning, one code, whichever phase
						# reaches the unresolved use first.
						code="E-UNKNOWN-NAME",
					)
				)
				# This Unknown IS causally explained (by the primary just
				# emitted): mark the node so downstream consumers suppress
				# exactly this poison, not any unrelated Unknown.
				_mark_node_unknown_cause(getattr(expr, "node_id", None), "unknown-name")
				return record_expr(expr, self._unknown)

			if isinstance(expr, H.HLambda):
				if expected_type is None and hasattr(expr, "expected_type_from_require"):
					expected_type = getattr(expr, "expected_type_from_require")
				expected_fn = _expected_function_shape(expected_type) if expected_type is not None else None
				lambda_type_error = False
				allow_capture_invoke = bool(getattr(expr, "allow_capture_invoke", False))
				if expected_fn is not None and len(expr.params) != len(expected_fn[0]):
					pretty = self._pretty_type_name(expected_type, current_module=current_module_name)
					diagnostics.append(
						_tc_diag(
							message=(
								f"lambda parameter count does not match expected function type {pretty} "
								f"(expected {len(expected_fn[0])}, got {len(expr.params)})"
							),
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				lambda_ret_type: TypeId | None = None
				if getattr(expr, "ret_type", None) is not None:
					try:
						lambda_ret_type = resolve_opaque_type(expr.ret_type, self.type_table, module_id=current_module_name)
					except Exception:
						lambda_ret_type = None
				if expected_fn is not None:
					exp_params, exp_ret, _exp_throw = expected_fn
					if lambda_ret_type is None and exp_ret != self._unknown:
						lambda_ret_type = exp_ret
					elif lambda_ret_type is not None and exp_ret != self._unknown and lambda_ret_type != exp_ret:
						ret_pretty = self._pretty_type_name(lambda_ret_type, current_module=current_module_name)
						exp_pretty = self._pretty_type_name(exp_ret, current_module=current_module_name)
						diagnostics.append(
							_tc_diag(
								message=f"lambda return type {ret_pretty} does not match expected {exp_pretty}",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						lambda_type_error = True
				scope_env.append({})
				scope_bindings.append({})
				if expr.explicit_captures is None:
					for outer_scope in scope_env[:-1]:
						for name, ty in outer_scope.items():
							scope_env[-1].setdefault(name, ty)
					for outer_scope in scope_bindings[:-1]:
						for name, bid in outer_scope.items():
							scope_bindings[-1].setdefault(name, bid)
					res = discover_captures(expr, match_consumes=match_consumes_capture(binding_types, self.type_table))
					if res.captures:
						outer_by_id: dict[int, str] = {}
						for outer_scope in scope_bindings[:-1]:
							for name, bid in outer_scope.items():
								outer_by_id[int(bid)] = name
						for cap in res.captures:
							bid = int(cap.key.root_local)
							name = outer_by_id.get(bid)
							if name is None:
								continue
							scope_bindings[-1].setdefault(name, bid)
							cap_ty = binding_types.get(bid, self._unknown)
							scope_env[-1].setdefault(name, cap_ty)
				lambda_param_types: list[TypeId] = []
				for param in expr.params:
					if getattr(param, "binding_id", None) is None:
						param.binding_id = self._alloc_param_id()
					param_type: TypeId = self._unknown
					if getattr(param, "type", None) is not None:
						try:
							param_type = resolve_opaque_type(param.type, self.type_table, module_id=current_module_name)
						except Exception:
							param_type = self._unknown
					if expected_fn is not None:
						exp_params, _exp_ret, _exp_throw = expected_fn
						exp_param = exp_params[len(lambda_param_types)]
						if getattr(param, "type", None) is None:
							param_type = exp_param
						elif param_type != exp_param:
							# Dealias both sides: a cross-package type alias
							# (e.g. mylib.Request → mylib.inner.Request) must be
							# transparent in lambda parameter annotations.
							if _dealias_zero_param_type(param_type) != _dealias_zero_param_type(exp_param):
								param_pretty = self._pretty_type_name(param_type, current_module=current_module_name)
								exp_pretty = self._pretty_type_name(exp_param, current_module=current_module_name)
								diagnostics.append(
									_tc_diag(
										message=(
											f"lambda parameter '{param.name}' has type {param_pretty} "
											f"but expected {exp_pretty}"
										),
										severity="error",
										span=getattr(param, "loc", Span()),
									)
								)
								lambda_type_error = True
							else:
								# Alias resolved to the same type — accept and use
								# the expected param so downstream checks are
								# consistent with the enclosing call's type.
								param_type = exp_param
					scope_env[-1][param.name] = param_type
					scope_bindings[-1][param.name] = param.binding_id
					binding_types[param.binding_id] = param_type
					binding_names[param.binding_id] = param.name
					binding_mutable[param.binding_id] = bool(getattr(param, "is_mutable", False))
					binding_place_kind[param.binding_id] = PlaceKind.PARAM
					lambda_param_types.append(param_type)
				capture_kinds: dict[int, str] = {}
				if expr.explicit_captures is not None:
					for cap in expr.explicit_captures:
						root_id = getattr(cap, "binding_id", None)
						if root_id is None and cap.name is not None:
							for scope in reversed(scope_bindings):
								if cap.name in scope:
									root_id = scope[cap.name]
									cap.binding_id = root_id
									break
						elif cap.name is not None:
							# A capture names the binding that is in scope where
							# the lambda stands, as a read of the name does
							# (`HVar` above).  The id stage 1 recorded is older
							# than the bindings the checker itself brings into
							# scope: in `catch e { (| | captures(copy e) ...) }`
							# stage 1 knew no binder and recorded an outer `e`.
							# The lambda's own scope (the last one) is skipped:
							# it holds the lambda's parameters and earlier
							# captures, not what the capture list can name.
							for scope in reversed(scope_bindings[:-1]):
								if cap.name not in scope:
									continue
								scoped_id = scope[cap.name]
								scoped_name = binding_names.get(scoped_id)
								if scoped_name is not None and scoped_name != cap.name:
									continue
								if scoped_id != root_id:
									root_id = scoped_id
									cap.binding_id = scoped_id
								break
						if root_id is None:
							continue
						capture_kinds[int(root_id)] = cap.kind
						root_ty = binding_types.get(root_id, self._unknown)
						if root_ty == self._unknown and cap.name is not None:
							for scope in reversed(scope_env):
								if cap.name in scope:
									root_ty = scope[cap.name]
									break
						if root_ty != self._unknown:
							binding_types[root_id] = root_ty
						if drift_debug.enabled("typecheck"):
							import sys
							print(f"[drift:debug] explicit capture '{cap.name}' root_id={root_id} root_ty={root_ty} fn={function_symbol(fn_id)}", file=sys.stderr)
						cap_ty = _capture_binding_type(cap.kind, root_ty)
						scope_env[-1][cap.name] = cap_ty
						scope_bindings[-1][cap.name] = root_id
						if cap.kind == "share":
							# `captures(share x)` requires `T: Share`.
							# Reject Copy types up-front (they should be
							# captured via `copy`) and types with no
							# registered Share impl.  HIR→MIR carries a
							# defensive assertion that enforces the same
							# precondition; this is the user-facing
							# diagnostic surface.
							#
							# `cap.binding_id` is the user's original local
							# (the `share x` captures the same `x` the user
							# spelled — the Share::share(&x) call evaluates
							# inline at env construction, returning a fresh
							# owner that goes into the env field).  So the
							# diagnostic reads the user-spelled local's type
							# directly off `binding_id` — no auxiliary
							# tracking required.
							# Default to False so the post-conditional
							# `if implements_share and ...` gate at the bottom
							# of this block is well-defined when `root_ty` is
							# unknown (we skip diagnostic + share_value
							# resolution entirely in that case — caller's
							# binding-type resolution failed upstream).
							implements_share = False
							if root_ty == self._unknown:
								pass
							else:
								# `is_share` runs against the trait prover via
								# the query hook installed at
								# `_build_linked_world` time — this is
								# available now (mid-typecheck), before the
								# trait-impl index used by HIR→MIR has been
								# populated.
								try:
									implements_share = bool(self.type_table.is_share(root_ty))
								except Exception:
									implements_share = False
								if not implements_share:
									ty_name = self.type_table.get(root_ty).name or f"typeid={root_ty}"
									is_copy = False
									try:
										is_copy = bool(self.type_table.copy_status(root_ty))
									except Exception:
										is_copy = False
									# Diagnostic-name hygiene: `cap.name` may be the
									# internal `__match_binder_.<N>_<source>` form when
									# the lambda lives inside a match-arm body and the
									# capture references an arm binder (rewritten by
									# `_rename_expr`'s HLambda branch in
									# `stage1/ast_to_hir.py`).  User-facing messages
									# must spell the source name -- see
									# `lang/driftc/checker/__init__.py:36` and
									# `lang/tests/driver/test_match_binder_diagnostic_hygiene.py`.
									user_cap_name = user_facing_binding_name(cap.name)
									if is_copy:
										diagnostics.append(
											_tc_diag(
												message=(
													f"E-CAPTURE-SHARE-NOT-SHARE: type "
													f"'{ty_name}' is `Copy`, not `Share`. "
													f"For value-like capture, use "
													f"`captures(copy {user_cap_name})`. `share` "
													f"is for non-Copy shared-owner types."
												),
												severity="error",
												span=getattr(cap, "span", None) or getattr(cap, "loc", Span()),
											)
										)
									else:
										diagnostics.append(
											_tc_diag(
												message=(
													f"E-CAPTURE-SHARE-NOT-SHARE: type "
													f"'{ty_name}' does not implement "
													f"`std.core.shareable.Share`. To "
													f"transfer ownership, use "
													f"`captures(move {user_cap_name})`. To enable "
													f"share-capture for '{ty_name}', "
													f"implement `std.core.shareable.Share` "
													f"for it (an inherent `.share()` method "
													f"does NOT satisfy `captures(share x)`)."
												),
												severity="error",
												span=getattr(cap, "span", None) or getattr(cap, "loc", Span()),
											)
										)
							# Type-check `cap.share_value` so the synthesized
							# `Share::share(&x)` HCall goes through the
							# normal call_resolver → instantiation pipeline.
							# Without this, the HCall has no CallInfo and
							# HIR→MIR's `lower_expr(cap.share_value)` would
							# lower to a generic Arc<T>::share call instead
							# of the monomorphized Arc<X>::share__inst__,
							# producing a struct-field type mismatch at
							# LLVM codegen.
							#
							# When `type_expr` raises, surface a span-anchored
							# internal-compiler-error diagnostic with the
							# underlying exception type and message.  The
							# previous form silently swallowed the exception,
							# which left the synthesized HCall with a
							# `callsite_id` but no `call_info_by_callsite_id`
							# entry; the post-typecheck guard at
							# `driftc.py:5273` then surfaced the unhelpful
							# `E_INTERNAL_MISSING_CALLSITE_CALLINFO` with no
							# source span.  Surfacing the real cause here
							# replaces a cryptic downstream error with an
							# actionable one anchored at the offending
							# capture clause.
							if implements_share and getattr(cap, "share_value", None) is not None:
								try:
									type_expr(cap.share_value)
								except Exception as _share_exc:
									try:
										_share_ty_name = self.type_table.get(root_ty).name or f"typeid={root_ty}"
									except Exception:
										_share_ty_name = f"typeid={root_ty}"
									_share_user_name = user_facing_binding_name(cap.name)
									diagnostics.append(
										_tc_diag(
											message=(
												f"internal: failed to type-check "
												f"synthesized `Share::share(&{_share_user_name})` "
												f"for type '{_share_ty_name}': "
												f"{type(_share_exc).__name__}: {_share_exc}"
											),
											code="E_INTERNAL_SHARE_VALUE_TYPECHECK_FAILED",
											severity="error",
											span=getattr(cap, "span", None) or getattr(cap, "loc", Span()),
										)
									)
				if capture_kinds:
					explicit_capture_stack.append(capture_kinds)
				saved_return_type = return_type
				return_type = lambda_ret_type
				# Auto-try lambda-boundary save/restore (Bug A — 0.31.38).
				# `_auto_try_context()` reads `fn_declared_throws` /
				# `try_block_depth` as closure-captured locals set by the
				# enclosing function's signature.  Without save/restore, a
				# nothrow lambda body nested inside a `throws` outer fn
				# would inherit `fn_declared_throws=True`, eager-unwrap
				# `Result<T,E>` bindings via `or_throw()` synthesis, and
				# break user code that explicitly matches on the Result
				# (`val r = call(); match &r { Ok(_)=>..., Err(_)=>... }`)
				# — the unwrapped `r: T` then fails the variant-scrutinee
				# check.  See `test_auto_try_lambda_boundary.py`.
				saved_fn_declared_throws = fn_declared_throws
				saved_try_block_depth = try_block_depth
				# Lambda body has its own throwable surface, distinct
				# from the outer fn:
				#   - explicit `nothrow` declaration → not throws
				#   - expected-fn shape (Callback*/CallbackThrow*) carries
				#     the throwability the call site demands
				#   - otherwise default to NOT throws (conservative —
				#     auto-try fires only when the user has explicitly
				#     opted into a throwable surface)
				if getattr(expr, "declared_nothrow", False):
					fn_declared_throws = False
				elif expected_fn is not None:
					fn_declared_throws = bool(expected_fn[2])
				else:
					fn_declared_throws = False
				# `try {}` blocks do NOT transit lambda boundaries — if
				# the lambda body wants try-semantics it must open its
				# own.
				try_block_depth = 0
				# ONE-PASS lambda body typing authority (0.34.2).  The lambda body is
				# typed in a SINGLE scope: prefix statements normally, and the final
				# VALUE-producing expression exactly once in value context — no second
				# pass over the tail (which previously typed it as a discarded statement
				# AND again as a value, duplicating diagnostics / copy-move accounting /
				# call resolution / expr_types).  Statement-form matches (parser-
				# authoritative HMatchExpr.statement_form) are NOT value-typed; their
				# result comes from the internal returns.  The authority also compares the
				# tail type against a declared/expected return type.
				def _first_valued_observation(observations: 'list[tuple[bool, TypeId, Span]]') -> 'TypeId | None':
					# Deterministic statement-body candidate: the first valued
					# `return`'s ONE-PASS effective type, read from the
					# collector filled during this lambda's body typing.
					# (Replaces the post-scope `_find_return_expr` AST walk —
					# a syntax traversal after typing could not represent all
					# exits, and nested-lambda isolation is now structural:
					# an inner lambda records to its OWN collector.)
					for _has_val, _obs_ty, _obs_span in observations:
						if _has_val:
							return _obs_ty
					return None
				def _terminal_throws_call(call_expr: 'H.HExpr') -> bool:
					# Terminal-`throws` call resolution for the shared flow
					# authority: same resolution ladder as the phase-2
					# checker's `_is_terminal_throws_call_expr` (DIRECT via
					# signatures; TRAIT/INDIRECT via the CallSig flag).
					if not isinstance(call_expr, (H.HCall, H.HMethodCall)):
						return False
					_csid = getattr(call_expr, "callsite_id", None)
					if _csid is None or call_info_by_callsite_id is None:
						return False
					_tinfo = call_info_by_callsite_id.get(_csid)
					if _tinfo is None:
						return False
					if _tinfo.target.kind in (CallTargetKind.TRAIT, CallTargetKind.INDIRECT):
						return bool(getattr(_tinfo.sig, "declared_terminal_throws", False))
					if _tinfo.target.kind is not CallTargetKind.DIRECT or _tinfo.target.symbol is None:
						return False
					_tsig = signatures_by_id.get(_tinfo.target.symbol) if signatures_by_id is not None else None
					return bool(getattr(_tsig, "declared_terminal_throws", False)) if _tsig is not None else False
				def _guard_call_can_throw(call_expr: 'H.HExpr') -> bool:
					# Effect decision for the flow authority's dead-catch-arm
					# gating: CallInfo when recorded, conservative may-throw
					# otherwise (unresolvable at guard time).
					_ci = (call_info_by_callsite_id or {}).get(getattr(call_expr, "callsite_id", None))
					return True if _ci is None else bool(_ci.sig.can_throw)
				def _body_diverges(b: 'H.HBlock') -> bool:
					# Shared terminal-flow authority (stage1.hir_flow — the same
					# semantics the phase-2 checker uses: literal-`if` folding,
					# try/catch with dead-arm gating, non-breaking loops,
					# statement-form matches, terminal-`throws` calls).  The
					# value-less-body guard may be skipped ONLY when every exit
					# throws: a bare `return;` exit or any fallthrough path
					# still rejects.
					return _body_exits(b) <= {hir_flow.Exit.THROWS}
				def _body_exits(b: 'H.HBlock') -> 'frozenset[hir_flow.Exit]':
					return hir_flow.block_exits(b, is_terminal_call=_terminal_throws_call, call_can_throw=_guard_call_can_throw)
				def _lambda_body_result(block, expected_ret, observations):
					scope_env.append(dict())
					scope_bindings.append(dict())
					try:
						_stmts = block.statements
						if not _stmts:
							# empty body: an unannotated lambda infers Void, never None (which
							# would decay to Unknown at the call boundary).  A declared
							# non-Void return over an empty body is the same undefined-value
							# hole as the value-less case below — reject it identically.
							if (
								expected_ret is not None
								and expected_ret != self._void
								and expected_ret != self._unknown
							):
								diagnostics.append(
									_tc_diag(
										message="lambda with explicit return type must return a value",
										severity="error",
										span=getattr(expr, 'loc', Span()),
									)
								)
							return self._void
						for _s in _stmts[:-1]:
							type_stmt(_s)
						_last = _stmts[-1]
						_result_ty = None
						_stmt_form = (isinstance(_last, H.HExprStmt)
							and isinstance(_last.expr, H.HMatchExpr)
							and getattr(_last.expr, 'statement_form', False))
						if isinstance(_last, H.HExprStmt) and not _stmt_form:
							# value-producing tail: typed EXACTLY ONCE, in value context, via the
							# shared return-value authority (auto-try + `&T->T` + interface/callback
							# coercion + declared/expected mismatch diagnosis).
							def _set_tail(_e):
								_last.expr = _e
							_result_ty = _type_return_value(
								_last.expr, expected_ret,
								used_as_value=True, set_value=_set_tail,
								span=getattr(_last, 'loc', None) or getattr(expr, 'loc', Span()))
							if _terminal_throws_call(_last.expr):
								# Terminal-`throws` tail call: control never returns
								# from it, so there is no tail VALUE.  Detectable only
								# AFTER the one-pass typing above recorded the call's
								# CallInfo; reclassify to the statement-form result
								# handling (a valued `return` elsewhere in the body
								# still provides the result; otherwise the divergence-
								# aware value-less handling below applies).
								_result_ty = _first_valued_observation(observations)
						else:
							# statement-form tail (statement-form match / explicit return / binding /
							# diverging): type as a statement.  Each internal `return` value's
							# effective type was captured at its single type_stmt visit; read the
							# first valued observation -- do NOT re-type it (its arm-local scope
							# may be popped).
							type_stmt(_last)
							_result_ty = _first_valued_observation(observations)
							if _result_ty not in (None, self._void, self._unknown) and expected_ret != self._void and hir_flow.Exit.FALLTHROUGH in _body_exits(block):
								# Some exits return a value and another runs off the end, so that exit has none to give
								# (spec §22.1.1).  A named function gets the same error from the terminal-flow check.
								diagnostics.append(
									_tc_diag(
										message="lambda must return a value on all paths (some paths fall through without `return` or `throw`)",
										severity="error",
										span=getattr(expr, 'loc', Span()),
										code="E-LAMBDA-MISSING-RETURN",
									)
								)
						if _result_ty is None:
							# value-less body (no trailing value, no valued return) infers Void.
							_result_ty = self._void
							if (
								expected_ret is not None
								and expected_ret != self._void
								and expected_ret != self._unknown
								and not _body_diverges(block)
							):
								# Declared non-Void return with a value-less body whose
								# exits are NOT throw-only (it can fall through, or exit
								# via bare `return;`): the call boundary would otherwise
								# yield an undefined value (certified 0.33.90 silently
								# compiled `|| -> Int => { val a = 5; }` to garbage).
								# Bodies whose every exit throws are accepted — lowering
								# marks their unreachable joins and they compile+run.
								# This guard moved from the phase-2 checker's (now
								# removed) CallInfo-less body re-inference — the
								# authority is its one home.
								diagnostics.append(
									_tc_diag(
										message="lambda with explicit return type must return a value",
										severity="error",
										span=getattr(expr, 'loc', Span()),
									)
								)
						return _result_ty
					finally:
						scope_env.pop()
						scope_bindings.pop()
				# Genuinely inferred iff no annotation AND no concrete
				# contextual return supplied one above.  Only such lambdas run
				# the post-body reconciliation; annotated/contextual lambdas'
				# valued returns already used `_type_return_value` with that
				# expectation (full lowering-visible coercion) at their visit.
				infer_return_from_body = lambda_ret_type is None
				_lambda_observations: list[tuple[bool, TypeId, Span]] = []
				lambda_return_observation_stack.append(_lambda_observations)
				body_result_ty: TypeId | None = None
				try:
					if expr.body_expr is not None:
						def _set_body_expr(_e):
							expr.body_expr = _e
						body_result_ty = _type_return_value(
							expr.body_expr, lambda_ret_type,
							used_as_value=True, set_value=_set_body_expr,
							span=getattr(expr.body_expr, 'loc', None) or getattr(expr, 'loc', Span()))
					elif expr.body_block is not None:
						body_result_ty = _lambda_body_result(expr.body_block, lambda_ret_type, _lambda_observations)
				finally:
					_popped = lambda_return_observation_stack.pop()
					assert _popped is _lambda_observations
				if lambda_ret_type is None and body_result_ty is not None:
					lambda_ret_type = body_result_ty
				if infer_return_from_body and lambda_ret_type is not None and lambda_ret_type != self._unknown:
					# Reconcile EVERY observed return against the deterministic
					# inferred candidate (value tail, else first valued return,
					# else Void).  Validation only: no re-typing, no late
					# coercion/LUB — with no declared or contextual target
					# there is no principled coercion destination, so differing
					# fully-inferred types are rejected.  Unknown on either
					# side is poison: suppressed to avoid cascades over an
					# already-diagnosed upstream failure.  The candidate stays
					# installed after diagnosing (poisoning it would create
					# unrelated cascades; compilation already fails).
					for _obs_has_val, _obs_ty, _obs_span in _lambda_observations:
						_obs_eff = _obs_ty if _obs_has_val else self._void
						if _obs_eff == self._unknown:
							continue
						if not _same_normalized_type(_obs_eff, lambda_ret_type):
							diagnostics.append(
								_tc_diag(
									message=(
										f"return type '{self.type_table.get(_obs_eff).name}' does not match "
										f"inferred lambda return type '{self.type_table.get(lambda_ret_type).name}'"
									),
									severity="error",
									span=_obs_span,
									code="E-LAMBDA-INFERRED-RETURN-MISMATCH",
								)
							)
				elif not infer_return_from_body and lambda_ret_type not in (self._void, self._unknown) and body_result_ty not in (None, self._void):
					# A declared or contextual return type: `_type_return_value` checked every valued return, a bare
					# `return;` has no value to check.  A body with no value at all is diagnosed in `_lambda_body_result`.
					for _obs_has_val, _obs_ty, _obs_span in _lambda_observations:
						if not _obs_has_val:
							diagnostics.append(_tc_diag(message="non-void lambda must return a value", severity="error", span=_obs_span, code="E-LAMBDA-MISSING-RETURN"))
				return_type = saved_return_type
				# Restore auto-try lambda-boundary state (Bug A — 0.31.38).
				fn_declared_throws = saved_fn_declared_throws
				try_block_depth = saved_try_block_depth
				if capture_kinds:
					explicit_capture_stack.pop()
				scope_env.pop()
				scope_bindings.pop()
				actual_can_throw = _lambda_can_throw(expr, call_info_by_callsite_id)
				expr.can_throw_effective = bool(actual_can_throw)
				if getattr(expr, "declared_nothrow", False) and actual_can_throw:
					diagnostics.append(
						_tc_diag(
							message="lambda is declared nothrow but may throw",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if expected_fn is not None:
					if allow_capture_invoke:
						if lambda_type_error:
							return record_expr(expr, self._unknown)
						exp_params, exp_ret, exp_throw = expected_fn
						if not exp_throw and actual_can_throw:
							pretty = self._pretty_type_name(expected_type, current_module=current_module_name)
							diagnostics.append(
								_tc_diag(
									message=f"lambda can throw but is expected to be nothrow for {pretty}",
									severity="error",
									span=getattr(expr, "loc", Span()),
								)
							)
							return record_expr(expr, self._unknown)
						if exp_ret == self._unknown and lambda_ret_type is not None:
							fn_ty = self.type_table.ensure_function(exp_params, lambda_ret_type, can_throw=bool(exp_throw))
							return record_expr(expr, fn_ty)
						return record_expr(expr, expected_type)
					# Captureless lambda -> function pointer coercion.
					if lambda_type_error:
						return record_expr(expr, self._unknown)
					captures = list(getattr(expr, "captures", []) or [])
					if expr.explicit_captures:
						if any(_capture_kind_is_borrow(getattr(c, "kind", None)) for c in expr.explicit_captures):
							diagnostics.append(
								_tc_diag(
									message="closures with borrowed captures are non-escaping in v0; only immediate invocation or proven non-retaining params are supported",
									severity="error",
									span=getattr(expr, "loc", Span()),
									notes=["wrap it like: (|...| => ...)(...)"],
								)
							)
							return record_expr(expr, self._unknown)
						diagnostics.append(
							_tc_diag(
								message="capturing lambdas cannot be coerced to function pointers",
								severity="error",
								span=getattr(expr, "loc", Span()),
								notes=["store it as a callback (val cb: core.CallbackN<...> = core.callbackN(...)) or invoke it immediately: (|...| => ...)(...)"],
							)
						)
						return record_expr(expr, self._unknown)
					if not captures:
						res = discover_captures(expr, match_consumes=match_consumes_capture(binding_types, self.type_table))
						diagnostics.extend(res.diagnostics)
						captures = res.captures
						expr.captures = res.captures
					if captures:
						if any(_capture_kind_is_borrow(getattr(c, "kind", None)) for c in captures):
							diagnostics.append(
								_tc_diag(
									message="closures with borrowed captures are non-escaping in v0; only immediate invocation or proven non-retaining params are supported",
									severity="error",
									span=getattr(expr, "loc", Span()),
									notes=["wrap it like: (|...| => ...)(...)"],
								)
							)
							return record_expr(expr, self._unknown)
						diagnostics.append(
							_tc_diag(
								message="capturing lambdas cannot be coerced to function pointers",
								severity="error",
								span=getattr(expr, "loc", Span()),
								notes=["store it as a callback (val cb: core.CallbackN<...> = core.callbackN(...)) or invoke it immediately: (|...| => ...)(...)"],
							)
						)
						return record_expr(expr, self._unknown)
					exp_params, exp_ret, exp_throw = expected_fn
					if getattr(expr, "expected_fn_inferred", False) and not actual_can_throw:
						exp_throw = False
					if exp_ret == self._unknown and lambda_ret_type is not None:
						exp_ret = lambda_ret_type
					if not exp_throw and actual_can_throw:
						pretty = self._pretty_type_name(expected_type, current_module=current_module_name)
						diagnostics.append(
							_tc_diag(
								message=f"lambda can throw but is expected to be nothrow for {pretty}",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					enclosing = function_symbol(fn_id).replace("::", "_").replace("#", "_")
					name = f"__lambda_fn_{enclosing}_{expr.node_id}"
					lambda_fn_id = FunctionId(module=current_module_name, name=name, ordinal=0)
					if lambda_fn_id not in self._lambda_fn_specs:
						self._lambda_fn_specs[lambda_fn_id] = LambdaFnSpec(
							fn_id=lambda_fn_id,
							origin_fn_id=fn_id,
							lambda_expr=expr,
							param_types=tuple(lambda_param_types),
							return_type=exp_ret,
							can_throw=exp_throw,
							call_info_by_callsite_id=call_info_by_callsite_id,
						)
					fn_ref = FunctionRefId(fn_id=lambda_fn_id, kind=FunctionRefKind.IMPL, has_wrapper=False)
					call_sig = CallSig(param_types=tuple(exp_params), user_ret_type=exp_ret, can_throw=bool(exp_throw))
					fnptr_consts_by_node_id[expr.node_id] = (fn_ref, call_sig)
					fn_ty = self.type_table.ensure_function(list(exp_params), exp_ret, can_throw=bool(exp_throw))
					return record_expr(expr, fn_ty)
				captures = list(getattr(expr, "captures", []) or [])
				if not captures and expr.explicit_captures is None:
					res = discover_captures(expr, match_consumes=match_consumes_capture(binding_types, self.type_table))
					diagnostics.extend(res.diagnostics)
					captures = res.captures
					expr.captures = res.captures
				if captures or expr.explicit_captures:
					return record_expr(expr, self._unknown)
				enclosing = function_symbol(fn_id).replace("::", "_").replace("#", "_")
				name = f"__lambda_fn_{enclosing}_{expr.node_id}"
				lambda_fn_id = FunctionId(module=current_module_name, name=name, ordinal=0)
				exp_params = list(lambda_param_types)
				exp_ret = lambda_ret_type if lambda_ret_type is not None else self._unknown
				exp_throw = bool(actual_can_throw)
				fn_ty = self.type_table.ensure_function(exp_params, exp_ret, can_throw=exp_throw)
				if lambda_fn_id not in self._lambda_fn_specs:
					self._lambda_fn_specs[lambda_fn_id] = LambdaFnSpec(
						fn_id=lambda_fn_id,
						origin_fn_id=fn_id,
						lambda_expr=expr,
						param_types=tuple(lambda_param_types),
						return_type=exp_ret,
						can_throw=exp_throw,
						call_info_by_callsite_id=call_info_by_callsite_id,
					)
				fn_ref = FunctionRefId(fn_id=lambda_fn_id, kind=FunctionRefKind.IMPL, has_wrapper=False)
				call_sig = CallSig(param_types=tuple(exp_params), user_ret_type=exp_ret, can_throw=exp_throw)
				fnptr_consts_by_node_id[expr.node_id] = (fn_ref, call_sig)
				return record_expr(expr, fn_ty)

			if hasattr(H, "HQualifiedMember") and isinstance(expr, getattr(H, "HQualifiedMember")):
				base_te = getattr(expr, "base_type_expr", None)
				if base_te is None or not getattr(base_te, "args", None):
					diagnostics.append(
						_tc_diag(
							message=(
								"E-QMEM-NOT-CALLABLE: qualified member reference is not a first-class value in v1; "
								"call it directly (e.g. `Type::Ctor(...)`)"
							),
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)

				base_tid = resolve_opaque_type(base_te, self.type_table, module_id=current_module_name, allow_generic_base=True)
				try:
					base_def = self.type_table.get(base_tid)
				except Exception:
					base_def = None
				if base_def is None or base_def.kind is not TypeKind.VARIANT:
					name = getattr(base_te, "name", None)
					if isinstance(name, str):
						vb = self.type_table.get_variant_base(module_id=current_module_name, name=name) or self.type_table.get_variant_base(
							module_id="lang.core", name=name
						)
						if vb is not None:
							base_tid = vb
							base_def = self.type_table.get(base_tid)
				if base_def is None or base_def.kind is not TypeKind.VARIANT:
					diagnostics.append(
						_tc_diag(
							message="E-QMEM-NONVARIANT: qualified member base is not a variant type",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)

				schema = self.type_table.get_variant_schema(base_tid)
				if schema is None:
					diagnostics.append(
						_tc_diag(
							message="internal: missing variant schema for qualified member base (compiler bug)",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				arm_schema = next((a for a in schema.arms if a.name == expr.member), None)
				if arm_schema is None:
					ctors = self._format_ctor_signature_list(schema=schema, instance=None, current_module=current_module_name)
					diagnostics.append(
						_tc_diag(
							message=(
								f"E-QMEM-NO-CTOR: constructor '{expr.member}' not found in variant "
								f"'{self._pretty_type_name(base_tid, current_module=current_module_name)}'. "
								f"Available constructors: {', '.join(ctors)}"
							),
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if expected_type is not None and not arm_schema.fields:
					# Short-circuit: when `expected_type` is exactly the variant
					# type the qualified member resolves to (same TypeId — the
					# concrete instance), accept it and record that type for the
					# expr.  `resolve_opaque_type(base_te, allow_generic_base=
					# True)` returns the instantiated variant TypeId when
					# base_te carries type args, so `expected_type == base_tid`
					# is the right same-shape predicate.  Pre-fix this line
					# referenced `TypeKind.VARIANT_INSTANCE` (does not exist —
					# only `TypeKind.VARIANT`) and `TypeDef.base_type_id` (no
					# such attribute); every no-fields qualified-member ref
					# typed with an expected variant type crashed with
					# AttributeError.  See
					# `test_qualified_member_no_fields_with_expected_type.py`.
					if expected_type == base_tid:
						return record_expr(expr, expected_type)

				type_params: list[TypeParam] = []
				typevar_ids: list[TypeId] = []
				if schema.type_params:
					owner = FunctionId(module="lang.__internal", name=f"__variant_{schema.module_id}::{schema.name}", ordinal=0)
					for idx, tp_name in enumerate(schema.type_params):
						param_id = TypeParamId(owner=owner, index=idx)
						type_params.append(TypeParam(id=param_id, name=tp_name, span=None))
						typevar_ids.append(self.type_table.ensure_typevar(param_id, name=tp_name))

				type_cache: dict[tuple[TypeId, tuple[TypeId, ...]], TypeId] = {}

				def _lower_generic_expr(expr: GenericTypeExpr) -> TypeId:
					if expr.param_index is not None:
						idx = int(expr.param_index)
						if 0 <= idx < len(typevar_ids):
							return typevar_ids[idx]
						return self._unknown
					name = expr.name
					if name in FIXED_WIDTH_TYPE_NAMES:
						if _fixed_width_allowed(expr.module_id or schema.module_id or current_module_name):
							return self.type_table.ensure_named(name, module_id=expr.module_id or schema.module_id)
						diagnostics.append(
							_tc_diag(
								message=(
									f"fixed-width type '{name}' is reserved in v1; "
									"use Int/Uint/Float or Byte"
								),
								code="E_FIXED_WIDTH_RESERVED",
								severity="error",
								span=Span.from_loc(getattr(expr, "loc", None)),
							)
						)
						return self._unknown
					if name == "Int":
						return self._int
					if name == "Uint":
						return self._uint
					if name == "Byte":
						return self.type_table.ensure_byte()
					if name == "Int32":
						return self.type_table.ensure_int32()
					if name == "Uint32":
						return self.type_table.ensure_uint32()
					if name == "Bool":
						return self._bool
					if name == "Float":
						return self._float
					if name == "String":
						return self._string
					if name == "Void":
						return self._void
					if name == "Error":
						return self._error
					if name == "Unknown":
						return self._unknown
					if name in {"&", "&mut"} and expr.args:
						inner = _lower_generic_expr(expr.args[0])
						return self.type_table.ensure_ref_mut(inner) if name == "&mut" else self.type_table.ensure_ref(inner)
					if name == "Array" and expr.args:
						elem = _lower_generic_expr(expr.args[0])
						span = Span.from_loc(getattr(expr.args[0], "loc", None)) if expr.args else Span()
						if _reject_zst_array(elem, span=span):
							return self._unknown
						return self.type_table.new_array(elem)
					origin_mod = expr.module_id or schema.module_id
					_name_qualified = getattr(expr, "module_id", None) is not None
					alias_def = self.type_table.lookup_type_alias(module_id=origin_mod, name=name)
					if alias_def is None and not _name_qualified and origin_mod is not None and not (
						self.type_table.get_struct_base(module_id=origin_mod, name=str(name))
						or self.type_table.get_variant_base(module_id=origin_mod, name=str(name))
						or self.type_table.get_interface_base(module_id=origin_mod, name=str(name))
					):
						# Bare-name precedence: a module-local nominal outranks a
						# UNIQUE cross-module re-export alias (a user `struct Box`
						# must not be hijacked by `std.core`'s re-exported `core.Box`).
						# Consult the unique-alias fallback ONLY when the name was
						# unqualified AND origin_mod declares neither an exact alias
						# nor an exact nominal of this name.
						unique_alias = self.type_table.find_unique_type_alias_by_name(name=name)
						if unique_alias is not None:
							origin_mod, alias_params_u, alias_target_u, alias_loc_u = unique_alias
							alias_def = (alias_params_u, alias_target_u, alias_loc_u)
					if alias_def is not None:
						alias_params, alias_target, _loc = alias_def
						if len(expr.args) != len(alias_params):
							return self._unknown
						type_param_bindings: dict[str, TypeId] = {}
						for idx, param_name in enumerate(alias_params):
							type_param_bindings[param_name] = _lower_generic_expr(expr.args[idx])
						return resolve_opaque_type(
							alias_target,
							self.type_table,
							module_id=origin_mod,
							type_params=type_param_bindings,
							allow_generic_base=True,
						)
					base_id = (
						self.type_table.get_nominal(kind=TypeKind.STRUCT, module_id=origin_mod, name=name)
						or self.type_table.get_nominal(kind=TypeKind.VARIANT, module_id=origin_mod, name=name)
						or self.type_table.get_nominal(kind=TypeKind.INTERFACE, module_id=origin_mod, name=name)
						or self.type_table.ensure_named(name, module_id=origin_mod)
					)
					if self.type_table.get(base_id).kind is TypeKind.FORWARD_NOMINAL:
						unique = (
							self.type_table.find_unique_nominal_by_name(kind=TypeKind.STRUCT, name=name)
							or self.type_table.find_unique_nominal_by_name(kind=TypeKind.VARIANT, name=name)
							or self.type_table.find_unique_nominal_by_name(kind=TypeKind.INTERFACE, name=name)
						)
						if unique is not None:
							base_id = unique
					if expr.args:
						if base_id in self.type_table.struct_bases:
							schema = self.type_table.struct_bases.get(base_id)
							if schema is not None and not schema.type_params:
								diagnostics.append(
									_tc_diag(
										message=f"type '{name}' is not generic",
										code="E-TYPE-NOT-GENERIC",
										severity="error",
										span=Span.from_loc(getattr(expr, "loc", None)),
									)
								)
								return self._unknown
						elif base_id in self.type_table.variant_schemas:
							schema = self.type_table.variant_schemas.get(base_id)
							if schema is not None and not schema.type_params:
								diagnostics.append(
									_tc_diag(
										message=f"type '{name}' is not generic",
										code="E-TYPE-NOT-GENERIC",
										severity="error",
										span=Span.from_loc(getattr(expr, "loc", None)),
									)
								)
								return self._unknown
						elif base_id in self.type_table.interface_bases:
							schema = self.type_table.interface_bases.get(base_id)
							if schema is not None and not schema.type_params:
								diagnostics.append(
									_tc_diag(
										message=f"type '{name}' is not generic",
										code="E-TYPE-NOT-GENERIC",
										severity="error",
										span=Span.from_loc(getattr(expr, "loc", None)),
									)
								)
								return self._unknown
						else:
							diagnostics.append(
								_tc_diag(
									message=f"unknown generic type '{name}'",
									code="E-TYPE-UNKNOWN",
									severity="error",
									span=Span.from_loc(getattr(expr, "loc", None)),
								)
							)
							return self._unknown
					if expr.args:
						arg_ids = [_lower_generic_expr(a) for a in expr.args]
						if base_id in self.type_table.variant_schemas:
							if any(self.type_table.get(a).kind is TypeKind.TYPEVAR for a in arg_ids):
								key = (base_id, tuple(arg_ids))
								if key not in type_cache:
									td = self.type_table.get(base_id)
									type_cache[key] = self.type_table._add(
										TypeKind.VARIANT,
										td.name,
										list(arg_ids),
										register_named=False,
										module_id=td.module_id,
									)
								return type_cache[key]
							return self.type_table.ensure_instantiated(base_id, arg_ids)
						if base_id in self.type_table.interface_bases:
							if any(self.type_table.get(a).kind is TypeKind.TYPEVAR for a in arg_ids):
								return self.type_table.ensure_interface_template(base_id, arg_ids)
							return self.type_table.ensure_interface_instantiated(base_id, arg_ids)
					return base_id

				param_type_ids: list[TypeId] = []
				for f in arm_schema.fields:
					param_type_ids.append(_lower_generic_expr(f.type_expr))
				ret_type_id = base_tid
				if schema.type_params:
					ret_type_id = _lower_generic_expr(
						GenericTypeExpr.named(schema.name, args=[GenericTypeExpr.param(i) for i in range(len(schema.type_params))], module_id=schema.module_id)
					)
				ctor_sig = FnSignature(
					name=expr.member,
					param_type_ids=param_type_ids,
					return_type_id=ret_type_id,
					type_params=type_params,
					module=current_module_name,
				)

				explicit_type_args = [
					resolve_opaque_type(t, self.type_table, module_id=current_module_name)
					for t in (base_te.args or [])
				]
				first_loc = getattr((base_te.args or [None])[0], "loc", None)
				call_type_args_span = Span.from_loc(first_loc) if first_loc is not None else None
				inst_res = _instantiate_sig(
					sig=ctor_sig,
					arg_types=[],
					expected_type=None,
					explicit_type_args=explicit_type_args,
					allow_infer=False,
					diag_span=call_type_args_span or getattr(expr, "loc", Span()),
					call_kind="ctor",
					call_name=expr.member,
				)
				if inst_res.error and inst_res.error.kind is InferErrorKind.TYPEARG_COUNT:
					diagnostics.append(
						_tc_diag(
							message=(
								f"E-QMEM-TYPEARGS-ARITY: expected {len(schema.type_params)} type arguments, got {len(explicit_type_args)}"
							),
							severity="error",
							span=call_type_args_span or getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if inst_res.error and inst_res.error.kind is InferErrorKind.NO_TYPEPARAMS:
					diagnostics.append(
						_tc_diag(
							message="constructor does not accept type arguments; use the non-generic form instead",
							severity="error",
							span=call_type_args_span or getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if inst_res.error:
					return record_expr(expr, self._unknown)
				if inst_res.inst_params is None or inst_res.inst_return is None:
					return record_expr(expr, self._unknown)
				inst_return = inst_res.inst_return

				return record_expr(expr, self.type_table.new_function(list(inst_res.inst_params), inst_res.inst_return))

			if hasattr(H, "HTypeApp") and isinstance(expr, getattr(H, "HTypeApp")):
				call_type_args_span = None
				if getattr(expr, "type_args", None):
					first_loc = getattr((expr.type_args or [None])[0], "loc", None)
					call_type_args_span = Span.from_loc(first_loc)
				type_arg_ids = [
					resolve_opaque_type(t, self.type_table, module_id=current_module_name, type_params=type_param_map)
					for t in (expr.type_args or [])
				]

				if isinstance(expr.fn, H.HVar):
					if callable_registry is not None:
						include_private = current_module if expr.fn.module_id is None else None
						candidates = callable_registry.get_free_candidates(
							name=expr.fn.name,
							visible_modules=_visible_modules_for_free_call(expr.fn.module_id),
							include_private_in=include_private,
						)
						viable: list[tuple[CallableDecl, FnSignature, list[TypeId], TypeId, bool]] = []
						type_arg_counts: set[int] = set()
						saw_registry_only = False
						saw_typed_nongeneric = False
						for decl in candidates:
							sig = None
							if decl.fn_id is not None and signatures_by_id is not None:
								sig = signatures_by_id.get(decl.fn_id)
							if sig is None:
								saw_registry_only = True
								continue
							if sig.param_type_ids is None and sig.param_types is not None:
								local_type_params = {p.name: p.id for p in sig.type_params}
								param_type_ids = [
									resolve_opaque_type(p, self.type_table, module_id=sig.module, type_params=local_type_params)
									for p in sig.param_types
								]
								sig = replace(sig, param_type_ids=param_type_ids)
							if sig.return_type_id is None and sig.return_type is not None:
								local_type_params = {p.name: p.id for p in sig.type_params}
								ret_id = resolve_opaque_type(sig.return_type, self.type_table, module_id=sig.module, type_params=local_type_params)
								sig = replace(sig, return_type_id=ret_id)
							if sig.param_type_ids is None or sig.return_type_id is None:
								continue
							inst_res = _instantiate_sig(
								sig=sig,
								arg_types=[],
								expected_type=None,
								explicit_type_args=type_arg_ids,
								allow_infer=False,
								diag_span=call_type_args_span or getattr(expr, "loc", Span()),
								call_kind="free",
								call_name=decl.name,
							)
							if inst_res.error is not None and sig.type_params and len(type_arg_ids) == len(sig.type_params) and sig.param_type_ids is not None and sig.return_type_id is not None:
								subst = Subst(owner=sig.type_params[0].id.owner, args=list(type_arg_ids))
								inst_params = [apply_subst(p, subst, self.type_table) for p in sig.param_type_ids]
								inst_return = apply_subst(sig.return_type_id, subst, self.type_table)
								inst_res = InferResult(
									ok=True,
									subst=subst,
									inst_params=inst_params,
									inst_return=inst_return,
									context=None,
									error=None,
								)
							if inst_res.error and inst_res.error.kind is InferErrorKind.NO_TYPEPARAMS:
								saw_typed_nongeneric = True
								continue
							if inst_res.error and inst_res.error.kind is InferErrorKind.TYPEARG_COUNT:
								if inst_res.error.expected_count is not None:
									type_arg_counts.add(inst_res.error.expected_count)
								continue
							if inst_res.error:
								continue
							if inst_res.inst_params is None or inst_res.inst_return is None:
								continue
							can_throw = True
							if sig.declared_can_throw is not None:
								can_throw = bool(sig.declared_can_throw)
							viable.append((decl, sig, list(inst_res.inst_params), inst_res.inst_return, can_throw))

						if len(viable) == 1:
							decl, sig, params, ret, can_throw = viable[0]
							if decl.fn_id is not None:
								concrete_type_args = not type_arg_ids or not any(self.type_table.has_typevar(t) for t in type_arg_ids)
								if concrete_type_args:
									ref_fn_id = decl.fn_id
									if type_arg_ids and function_keys_by_fn_id is not None:
										key = function_keys_by_fn_id.get(decl.fn_id)
										if key is not None:
											record_instantiation(
												callsite_id=getattr(expr, "callsite_id", None),
												node_id=expr.node_id,
												target_fn_id=decl.fn_id,
												impl_args=tuple(),
												fn_args=tuple(type_arg_ids),
												callsite_span=getattr(expr, "loc", None),
											)
											inst_key = build_instantiation_key(
												key,
												tuple(type_arg_ids),
												type_table=self.type_table,
												can_throw=bool(can_throw),
											)
											inst_name = f"{key.name}__inst__{instantiation_key_hash(inst_key)}"
											ref_fn_id = FunctionId(module=key.module_path, name=inst_name, ordinal=0)
									is_exported = bool(getattr(sig, "is_exported_entrypoint", False))
									is_extern = bool(getattr(sig, "is_extern", False))
									if (is_exported or is_extern) and ref_fn_id == decl.fn_id:
										if bool(getattr(sig, "declared_can_throw", False)):
											fn_ref = _ensure_boundary_thunk(ref_fn_id, params, ret)
										else:
											fn_ref = _ensure_ok_wrap_thunk(ref_fn_id, params, ret)
									else:
										fn_ref = FunctionRefId(fn_id=ref_fn_id, kind=FunctionRefKind.IMPL, has_wrapper=False)
									call_sig = CallSig(param_types=tuple(params), user_ret_type=ret, can_throw=bool(can_throw))
									fnptr_consts_by_node_id[expr.node_id] = (fn_ref, call_sig)
							return record_expr(expr, self.type_table.ensure_function(params, ret, can_throw=can_throw))
						if saw_registry_only:
							diagnostics.append(
								_tc_diag(
									message=f"type arguments require a typed signature for '{expr.fn.name}'",
									severity="error",
									span=call_type_args_span or getattr(expr, "loc", Span()),
								)
							)
							return record_expr(expr, self._unknown)
						if saw_typed_nongeneric:
							diagnostics.append(
								_tc_diag(
									message=f"type arguments require a generic signature for '{expr.fn.name}'",
									severity="error",
									span=call_type_args_span or getattr(expr, "loc", Span()),
								)
							)
							return record_expr(expr, self._unknown)
						if type_arg_counts:
							diagnostics.append(
								_tc_diag(
									message=(
										f"type argument count mismatch for '{expr.fn.name}': expected {sorted(type_arg_counts)}, "
										f"got {len(type_arg_ids)}"
									),
									severity="error",
									span=call_type_args_span or getattr(expr, "loc", Span()),
								)
							)
							return record_expr(expr, self._unknown)
						if len(viable) > 1:
							diagnostics.append(
								_tc_diag(
									message=f"ambiguous callable reference to '{expr.fn.name}'",
									severity="error",
									span=getattr(expr, "loc", Span()),
								)
							)
							return record_expr(expr, self._unknown)
					diagnostics.append(
						_tc_diag(
							message=f"unknown function '{expr.fn.name}'",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if hasattr(H, "HQualifiedMember") and isinstance(expr.fn, getattr(H, "HQualifiedMember")):
					preseed = preseed_type_params or {}
					call_ctx = make_call_ctx(type_table=self.type_table, diagnostics=diagnostics, current_module_name=current_module_name, current_module=current_module, default_package=default_package, module_packages=module_packages, type_param_map=type_param_map, preseed_type_params=preseed, type_param_names=type_param_names, current_fn_id=fn_id, int_ty=self._int, uint_ty=self._uint, uint64_ty=self._uint64, byte_ty=self.type_table.ensure_byte(), bool_ty=self._bool, float_ty=self._float, string_ty=self._string, void_ty=self._void, error_ty=self._error, unknown_ty=self._unknown, signatures_by_id=signatures_by_id, callable_registry=callable_registry, trait_index=trait_index, trait_impl_index=trait_impl_index, impl_index=impl_index, visible_modules=visible_modules, visible_trait_world=visible_trait_world, global_trait_world=global_trait_world, trait_scope_by_module=trait_scope_by_module, require_env_local=require_env_local, fn_require_assumed=fn_require_assumed, binding_mutable=binding_mutable, binding_id_by_name={name: bid for bid, name in binding_names.items()}, traits_in_scope=_traits_in_scope, trait_key_for_id=trait_key_for_id, tc_diag=_tc_diag, type_expr=type_expr, optional_variant_type=self._optional_variant_type, unwrap_ref_type=_unwrap_ref_type, struct_base_and_args=_struct_base_and_args, receiver_place=_receiver_place, receiver_can_mut_borrow=_receiver_can_mut_borrow, receiver_compat=_receiver_compat, receiver_preference=_receiver_preference, args_match_params=_args_match_params, coerce_args_for_params=_coerce_args_for_params, can_ref_to_value_coerce=_can_ref_to_value_coerce, ref_to_value_coerce_applies=_ref_to_value_coerce_applies, rewrite_ref_to_value=_rewrite_ref_to_value, find_thunk_spec_by_id=self.find_thunk_spec_by_id, fnptr_consts_by_node_id=fnptr_consts_by_node_id, infer_receiver_arg_type=_infer_receiver_arg_type, instantiate_sig_with_subst=_instantiate_sig_with_subst, apply_autoborrow_args=_apply_autoborrow_args, label_typeid=_label_typeid, trait_label=_trait_label, require_for_fn=_require_for_fn, extract_conjunctive_facts=_extract_conjunctive_facts, subject_name=_subject_name, normalize_type_key=_normalize_type_key, collect_trait_subjects=_collect_trait_subjects, require_failure=_require_failure, format_failure_message=_format_failure_message, failure_code=_failure_code, requirement_notes=_requirement_notes, pick_best_failure=_pick_best_failure, param_scope_map=_param_scope_map, candidate_key_for_decl=_candidate_key_for_decl, visibility_note=_visibility_note, intrinsic_method_fn_id=_intrinsic_method_fn_id, instantiate_sig=_instantiate_sig, self_mode_from_sig=_self_mode_from_sig, match_impl_type_args=_match_impl_type_args, fixed_width_allowed=_fixed_width_allowed, reject_zst_array=_reject_zst_array, pretty_type_name=self._pretty_type_name, format_ctor_signature_list=self._format_ctor_signature_list, enforce_struct_requires=_enforce_struct_requires, ensure_field_visible=_ensure_field_visible, visible_modules_for_free_call=_visible_modules_for_free_call, module_ids_by_name=module_ids_by_name, visibility_provenance=visibility_provenance, infer=_infer, format_infer_failure=_format_infer_failure, lambda_can_throw=_lambda_can_throw, record_call_resolution=record_call_resolution, record_iface_coercion=record_iface_coercion, record_ptr_to_ref_coercion=record_ptr_to_ref_coercion, iface_assignable=iface_assignable, record_instantiation=record_instantiation, alloc_callsite_id=_alloc_callsite_id, alloc_node_id=_assign_node_id, allow_unsafe=unsafe_allowed_module, unsafe_context=unsafe_context, allow_unsafe_without_block=allow_unsafe_without_block_local, allow_rawbuffer=self._is_toolchain_trusted_module(current_module_name), typed_catch_binder_ids=frozenset(self._typed_catch_binders), begin_state_txn=_begin_defer_probe_txn, fnptr_const_for_binding=_fnptr_const_for_binding, binding_unknown_cause=_binding_has_unknown_cause, mark_node_unknown_cause=_mark_node_unknown_cause, expr_unknown_is_caused=_expr_unknown_is_caused)
					ctor_res = resolve_qualified_member_call(
						make_resolver_ctx(call_ctx),
						expr.fn,
						arg_exprs=[],
						arg_types=[],
						kw_pairs=[],
						expected_type=None,
						type_arg_ids=type_arg_ids,
						allow_infer=False,
						call_type_args_span=call_type_args_span,
					)
					if ctor_res is not None and ctor_res.inst_params is not None and ctor_res.inst_return is not None:
						return record_expr(expr, self.type_table.new_function(list(ctor_res.inst_params), ctor_res.inst_return))
					diagnostics.append(
						_tc_diag(
							message="E-TYPEAPP-TARGET: type application requires a named callable target",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)


			# `match` expression (statement-form match is parsed separately; this
			# branch only handles expression-form matches).
			if hasattr(H, "HMatchExpr") and isinstance(expr, getattr(H, "HMatchExpr")):
				scrut_ty = type_expr(expr.scrutinee, used_as_value=False)
				# A bare `match r` on a named owner consumes it.  A field cannot be
				# consumed (§4.13.1), so matching one by value would have to copy it.
				if isinstance(expr.scrutinee, H.HField) and scrut_ty is not None and _owned_field_must_copy(scrut_ty) and not _field_read_through_ref(expr.scrutinee):
					_require_owned_field_copy(expr.scrutinee, scrut_ty, span=_best_effort_span_for_expr(expr.scrutinee))
				inst = None
				# Bool scrutinees (`match cond { true => ..., false => ... }`) are
				# NOT modeled as a variant: Bool is a Copy scalar, and fabricating a
				# fake VariantInstance for it risks leaking into the layout/package
				# paths (variant memory layout, tombstones, interface schemas).
				# Instead this flag steers the arm loop and exhaustiveness check to a
				# small Bool-specific path, and lowering branches on the bool value
				# directly via `_lower_bool_match`.
				is_bool_match = False
				# Integer scalar scrutinees (`match n { 0 => ..., default => ... }`).
				# Like Bool, NOT modeled as a variant; arms carry a checker-validated
				# `scalar_value` and lowering dispatches via an EQ chain in
				# `_lower_scalar_match`.  `scalar_scrut_ty` is the unwrapped scalar
				# TypeId used for per-arm signedness/range validation.
				is_scalar_match = False
				scalar_scrut_ty: TypeId | None = None
				scrut_ref_mut: bool | None = None
				if scrut_ty is not None:
					try:
						td_scrut = self.type_table.get(scrut_ty)
					except Exception:
						td_scrut = None
					if td_scrut is not None and td_scrut.kind is TypeKind.REF and td_scrut.param_types:
						inner = td_scrut.param_types[0]
						try:
							td_inner = self.type_table.get(inner)
						except Exception:
							td_inner = None
						if td_inner is not None and td_inner.kind is TypeKind.VARIANT:
							inst = self.type_table.get_variant_instance(inner)
							scrut_ref_mut = bool(td_scrut.ref_mut)
						elif inner == self._bool:
							# `match &b { true => ..., false => ... }`.  Lowering loads
							# the bool through the ref (Bool is Copy/POD, so the raw
							# load is sound); arms bind nothing.
							is_bool_match = True
						elif scalar_match_type_name(self.type_table, inner) is not None:
							# `match &n { 0 => ..., default => ... }` — scalar-int ref.
							is_scalar_match = True
							scalar_scrut_ty = inner
						else:
							diagnostics.append(
								_tc_diag(
									message="match scrutinee must be a variant type",
									severity="error",
									span=getattr(expr, "loc", Span()),
								)
							)
					elif scrut_ty == self._bool:
						is_bool_match = True
					elif scalar_match_type_name(self.type_table, scrut_ty) is not None:
						is_scalar_match = True
						scalar_scrut_ty = scrut_ty
					elif td_scrut is not None and td_scrut.kind is not TypeKind.VARIANT:
						diagnostics.append(
							_tc_diag(
								message="match scrutinee must be a variant type",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
					elif td_scrut is not None and td_scrut.kind is TypeKind.VARIANT:
						inst = self.type_table.get_variant_instance(scrut_ty)

				seen_default = False
				seen_default_span: Span | None = None
				seen_ctors: set[str] = set()
				seen_scalar_values: set[int] = set()
				result_ty: TypeId | None = None
				# Unknown-producing arm VALUE exprs, collected for the caused
				# join at the value return (see there).
				_match_unknown_results: list = []

				for idx, arm in enumerate(expr.arms):
					# A value-producing match arm must not ALSO reroute control flow
					# out of the value expression.  The contradiction "arm has a
					# trailing value expression AND control flow that escapes the
					# arm" is exactly the shape that ICE'd at MIR lowering
					# ("value-producing match arm has a result expression but its
					# block terminates").  Reject it here with a clear, intentional
					# diagnostic.  Scan the WHOLE prelude recursively (not just the
					# top level) so `{ if cond { return v; } 0 }` and nested
					# try/if/block forms are caught too; `break`/`continue` inside an
					# inner loop are excluded (they target that loop).  An arm that
					# terminates without a trailing value (`arm.result is None`) is a
					# legitimate statement-form arm (e.g. a bare-tail `match` whose
					# arms each `return`) and is left alone.  Inline `throw`/`rethrow`
					# STATEMENTS are control flow here and are banned; a throwing
					# *call* used as the arm value is an ordinary expression (declared
					# throw effect) and is NOT flagged — see _arm_control_flow_escape.
					if getattr(arm, "result", None) is not None:
						_escape = self._arm_control_flow_escape(getattr(arm, "block", None), in_inner_loop=False)
						if _escape is not None:
							_cf_kind, _cf_span = _escape
							if _cf_kind == "return":
								# `return match e { ... }` is a meaningful remedy only
								# for `return`.
								_cf_msg = (
									"`return` is not allowed inside an expression-form `match` "
									"arm (arms must produce a value); use a statement-form `match` "
									"where each arm returns, or return the whole match "
									"(`return match e { ... }`)"
								)
							elif _cf_kind in ("throw", "rethrow"):
								# An inline `throw`/`rethrow` statement reroutes out of the
								# value expression.  A throwing *call* used as the arm's
								# value is still fine (its throw effect propagates), so name
								# that carve-out alongside the statement-form remedy.
								_cf_msg = (
									f"an inline `{_cf_kind}` statement is not allowed inside an "
									"expression-form `match` arm (arms must produce a value); use "
									"a statement-form `match`, or make the arm's value a call that "
									"throws (e.g. `Err(e) => { fail(e) }`) — a throwing call is a "
									"normal expression, but a bare `throw`/`rethrow` reroutes out "
									"of the value expression"
								)
							else:
								# break / continue: name the form; the remedy is the
								# statement-form match (not `return match`).
								_cf_msg = (
									f"`{_cf_kind}` is not allowed inside an expression-form `match` "
									"arm — it would reroute control flow out of the value expression; "
									"use a statement-form `match`"
								)
							diagnostics.append(
								_tc_diag(
									message=_cf_msg,
									severity="error",
									span=_cf_span if _cf_span is not None else getattr(arm, "loc", Span()),
									code="E-MATCHEXPR-CONTROLFLOW",
								)
							)
					_scalar_kind = getattr(arm, "scalar_literal_kind", None)
					if is_scalar_match and _scalar_kind is not None:
						# Integer-literal arm.  Validate signedness + representability
						# against the scrutinee type (single source: scalar_pattern_value),
						# record the canonical `scalar_value` for stage2, and detect
						# duplicate literals by VALUE (not by ctor name).
						if seen_default:
							diagnostics.append(
								_tc_diag(
									message="match arms after default are unreachable",
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						sok, sval, serr = scalar_pattern_value(
							self.type_table,
							scalar_scrut_ty,
							_scalar_kind,
							int(getattr(arm, "scalar_literal_magnitude", 0) or 0),
						)
						if not sok:
							diagnostics.append(
								_tc_diag(
									message=serr,
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						else:
							if sval in seen_scalar_values:
								diagnostics.append(
									_tc_diag(
										message=f"E-MATCH-SCALAR-DUPLICATE: duplicate match arm for literal {sval}",
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
							seen_scalar_values.add(sval)
							arm.scalar_value = sval
					elif is_scalar_match and getattr(arm, "scalar_const_qual_name", None) is not None:
						# A QUALIFIED const reference (`tokens.TOK_EOF`) used as a scalar
						# match pattern.  DISTINCT from a variant `Base::Ctor` pattern
						# (which keeps `arm.ctor` set).  Resolution is through the named
						# module/export path ONLY — never lexical scope, never the current
						# module (that is the whole point of qualifying).  The parser pass
						# already mapped the alias to a module id in
						# `scalar_const_qual_base`; re-exports materialized into that
						# module's const table resolve through the same `lookup_const`.
						# Signedness/range validated by `scalar_const_pattern_value`;
						# value-dedup with literals and named consts.
						if seen_default:
							diagnostics.append(
								_tc_diag(
									message="match arms after default are unreachable",
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						_qmod = getattr(arm, "scalar_const_qual_base", None)
						_qname = getattr(arm, "scalar_const_qual_name", None)
						_qdisp = f"{_qmod}.{_qname}" if _qmod else str(_qname)
						_qcv = self.type_table.lookup_const(f"{_qmod}::{_qname}") if _qmod else None
						if _qcv is None:
							diagnostics.append(
								_tc_diag(
									message=(
										f"E-MATCH-SCALAR-CONST: '{_qdisp}' does not resolve to an "
										"integer scalar constant; scalar (integer) match arms must be "
										"integer literals, integer scalar constants, or `default`"
									),
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						else:
							_qty, _qval = _qcv
							if not (isinstance(_qval, int) and not isinstance(_qval, bool)):
								diagnostics.append(
									_tc_diag(
										message=(
											f"E-MATCH-SCALAR-CONST: constant '{_qdisp}' is not an integer "
											"scalar; scalar (integer) match arms require an integer constant"
										),
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
							else:
								qsok, qsval, qserr = scalar_const_pattern_value(
									self.type_table, scalar_scrut_ty, _qty, _qval,
								)
								if not qsok:
									diagnostics.append(
										_tc_diag(message=qserr, severity="error", span=getattr(arm, "loc", Span()))
									)
								else:
									if qsval in seen_scalar_values:
										diagnostics.append(
											_tc_diag(
												message=f"E-MATCH-SCALAR-DUPLICATE: duplicate match arm for literal {qsval}",
												severity="error",
												span=getattr(arm, "loc", Span()),
											)
										)
									seen_scalar_values.add(qsval)
									arm.scalar_value = qsval
					elif is_scalar_match and arm.ctor is not None:
						# A NAME in a scalar-match arm must resolve to a compile-time INTEGER
						# SCALAR constant.  Resolution follows normal lexical const scoping: a
						# local (block-scope) const SHADOWS a module const of the same name,
						# exactly as the expression `X` would resolve.  `val`/runtime locals are
						# NOT consts and are rejected.  The parser recorded only the raw name;
						# the checker evaluates the const and reuses the scalar pipeline.
						# Signedness is driven by the const's DECLARED type
						# (scalar_const_pattern_value), so an unsigned const can't match a signed
						# scrutinee and vice-versa.  Stage2 never sees the name.
						# Arms after `default` are unreachable — same rule as the literal and
						# variant branches (a named-const arm is no exception, else
						# `default => …, A => …` would lower to a switch where `A` is live).
						if seen_default:
							diagnostics.append(
								_tc_diag(
									message="match arms after default are unreachable",
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						_const_ty = None
						_const_val = None
						_resolved = False
						# 1) Lexical scope first: an unqualified name binding locally wins.
						if getattr(arm, "ctor_base", None) is None:
							# Inline lexical lookup (innermost scope first) — same rule as
							# the HVar resolver's `_scope_lookup_binding_id`, which is not in
							# scope from this branch.
							_lex_bid = None
							for _sc in reversed(scope_bindings):
								if arm.ctor in _sc:
									_cand = _sc[arm.ctor]
									_cn = binding_names.get(_cand)
									if _cn is not None and _cn != arm.ctor:
										continue
									_lex_bid = _cand
									break
							if _lex_bid is not None:
								_resolved = True  # binds locally; never fall through to module
								_lc = local_const_values.get(int(_lex_bid))
								if _lc is not None:
									_const_ty, _const_val = _lc
								else:
									diagnostics.append(
										_tc_diag(
											message=(
												f"E-MATCH-SCALAR-CONST: '{arm.ctor}' is a local binding, not a "
												"compile-time integer constant; scalar (integer) match arms must be "
												"integer literals, integer scalar constants, or `default`"
											),
											severity="error",
											span=getattr(arm, "loc", Span()),
										)
									)
						# 2) Module const (only if the name did not bind lexically).
						if not _resolved:
							# A QUALIFIED pattern (`a.X`) resolves ONLY in its named base
							# module — a current-module const of the same name must not
							# shadow it.  An unqualified name resolves in the current module
							# (lexical scope was already tried above).
							_cand_mods: list[str] = []
							_abase = getattr(arm, "ctor_base", None)
							if _abase is not None:
								_abm = getattr(_abase, "module_id", None) or getattr(_abase, "name", None)
								if isinstance(_abm, str) and _abm:
									_cand_mods.append(_abm)
							elif current_module_name is not None:
								_cand_mods.append(current_module_name)
							for _m in _cand_mods:
								_cv = self.type_table.lookup_const(f"{_m}::{arm.ctor}")
								if _cv is not None:
									_const_ty, _const_val = _cv
									_resolved = True
									break
							if not _resolved:
								diagnostics.append(
									_tc_diag(
										message=(
											f"E-MATCH-SCALAR-CONST: '{arm.ctor}' does not resolve to an "
											"integer scalar constant; scalar (integer) match arms must be "
											"integer literals, integer scalar constants, or `default`"
										),
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
						# 3) Validate the resolved const against the scrutinee and record it.
						if _const_val is not None:
							if not (isinstance(_const_val, int) and not isinstance(_const_val, bool)):
								diagnostics.append(
									_tc_diag(
										message=(
											f"E-MATCH-SCALAR-CONST: constant '{arm.ctor}' is not an integer "
											"scalar; scalar (integer) match arms require an integer constant"
										),
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
							else:
								csok, csval, cserr = scalar_const_pattern_value(
									self.type_table, scalar_scrut_ty, _const_ty, _const_val,
								)
								if not csok:
									diagnostics.append(
										_tc_diag(message=cserr, severity="error", span=getattr(arm, "loc", Span()))
									)
								else:
									if csval in seen_scalar_values:
										diagnostics.append(
											_tc_diag(
												message=f"E-MATCH-SCALAR-DUPLICATE: duplicate match arm for literal {csval}",
												severity="error",
												span=getattr(arm, "loc", Span()),
											)
										)
									seen_scalar_values.add(csval)
									arm.scalar_value = csval
					elif _scalar_kind is not None:
						# An integer-literal arm (`0 => ...`) whose scrutinee is NOT an
						# integer scalar (the is_scalar_match+_scalar_kind branch above did
						# not fire).  A scalar literal arm has `ctor is None`, so without
						# this guard it would be silently misread as a `default` arm below.
						diagnostics.append(
							_tc_diag(
								message=(
									"E-MATCH-SCALAR-SCRUTINEE: integer literal pattern is only valid "
									"when matching an integer scalar (Int/Uint/Int32/Uint32/Uint64/Byte)"
								),
								severity="error",
								span=getattr(arm, "loc", Span()),
							)
						)
					elif getattr(arm, "scalar_const_qual_name", None) is not None:
						# A qualified const pattern (`mod.X`) whose scrutinee is NOT an
						# integer scalar.  Qualified const refs are only valid in integer
						# scalar matches.  Without this guard `ctor is None` would make the
						# arm be misread as `default` below.
						_nqmod = getattr(arm, "scalar_const_qual_base", None)
						_nqname = getattr(arm, "scalar_const_qual_name", None)
						_nqdisp = f"{_nqmod}.{_nqname}" if _nqmod else str(_nqname)
						diagnostics.append(
							_tc_diag(
								message=(
									f"E-MATCH-SCALAR-CONST: qualified const pattern '{_nqdisp}' is only "
									"valid when matching an integer scalar (Int/Uint/Int32/Uint32/"
									"Uint64/Byte)"
								),
								severity="error",
								span=getattr(arm, "loc", Span()),
							)
						)
					elif arm.ctor is None:
						# default arm
						if seen_default:
							diagnostics.append(
								_tc_diag(
									message="match default arm may appear at most once",
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						seen_default = True
						seen_default_span = getattr(arm, "loc", Span())
					else:
						if seen_default:
							diagnostics.append(
								_tc_diag(
									message="match arms after default are unreachable",
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						if arm.ctor in seen_ctors:
							diagnostics.append(
								_tc_diag(
									message=f"duplicate match arm for constructor '{arm.ctor}'",
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						seen_ctors.add(arm.ctor)

					# If the pattern uses a qualified constructor base, validate it.
					# (Skipped for scalar matches — a name there is a const reference,
					# resolved in the scalar arm branch above, not a variant ctor base.)
					arm_ctor_base = getattr(arm, "ctor_base", None)
					if arm.ctor is not None and arm_ctor_base is not None and not is_scalar_match:
						base_tid = resolve_opaque_type(
							arm_ctor_base,
							self.type_table,
							module_id=current_module_name,
							allow_generic_base=True,
						)
						base_td = None
						try:
							base_td = self.type_table.get(base_tid)
						except Exception:
							base_td = None
						if base_td is None or base_td.kind is not TypeKind.VARIANT:
							diagnostics.append(
								_tc_diag(
									message=f"qualified constructor base '{arm_ctor_base}' is not a variant type",
									severity="error",
									span=getattr(arm, "loc", Span()),
								)
							)
						else:
							base_inst = self.type_table.get_variant_instance(base_tid)
							if base_inst is None:
								if inst is not None:
									if inst.base_id != base_tid:
										diagnostics.append(
											_tc_diag(
												message=(
													f"constructor '{arm.ctor}' is qualified by '{arm_ctor_base}', "
													"which does not match the match scrutinee type"
												),
												severity="error",
												span=getattr(arm, "loc", Span()),
											)
										)
								# If the base is a generic variant with no concrete instance yet,
								# defer resolution to the scrutinee instance (if any).
							else:
								if inst is None:
									inst = base_inst
								elif inst.base_id != base_inst.base_id:
									diagnostics.append(
										_tc_diag(
											message=(
												f"constructor '{arm.ctor}' is qualified by '{arm_ctor_base}', "
												"which does not match the match scrutinee type"
											),
											severity="error",
											span=getattr(arm, "loc", Span()),
										)
									)

					# Type-check arm body under a scope that includes constructor binders.
					scope_env.append(dict())
					scope_bindings.append(dict())
					try:
						if arm.ctor is not None and inst is not None:
							arm_def = inst.arms_by_name.get(arm.ctor)
							schema = self.type_table.get_variant_schema(inst.base_id)
							if schema is not None and schema.tombstone_ctor == arm.ctor:
								diagnostics.append(
									_tc_diag(
										message=f"E-MATCH-TOMBSTONE: tombstone constructor '{arm.ctor}' is internal and cannot be matched",
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
								continue
							if arm_def is None:
								diagnostics.append(
									_tc_diag(
										message=f"unknown constructor '{arm.ctor}' for this variant",
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
							else:
								form = getattr(arm, "pattern_arg_form", "positional")
								field_names = list(getattr(arm_def, "field_names", []) or [])
								field_types = list(arm_def.field_types)
								field_indices: list[int] = []

								if form == "bare":
									# Bare ctor patterns (`Ctor`) are allowed only for zero-field ctors.
									if field_types:
										diagnostics.append(
											_tc_diag(
												message=(
													f"E-MATCH-PAT-BARE: constructor pattern '{arm.ctor}' requires parentheses; "
													"use `Ctor()` to ignore payload fields"
												),
												severity="error",
												span=getattr(arm, "loc", Span()),
											)
										)
									if arm.binders:
										diagnostics.append(
											_tc_diag(
												message=f"E-MATCH-PAT-BARE: bare constructor pattern '{arm.ctor}' cannot bind fields",
												severity="error",
												span=getattr(arm, "loc", Span()),
											)
										)
								elif form == "paren":
									# `Ctor()` matches the tag only and ignores payload; it binds nothing.
									if arm.binders:
										diagnostics.append(
											_tc_diag(
												message=f"E-MATCH-PAT-PAREN: '{arm.ctor}()' pattern must not bind fields",
												severity="error",
												span=getattr(arm, "loc", Span()),
											)
										)
								elif form == "named":
									binder_fields = getattr(arm, "binder_fields", None)
									if binder_fields is None or len(binder_fields) != len(arm.binders):
										diagnostics.append(
											_tc_diag(
												message=f"internal: named constructor pattern missing binder field list (compiler bug)",
												severity="error",
												span=getattr(arm, "loc", Span()),
											)
										)
									else:
										seen_fields: set[str] = set()
										for fname, bname in zip(binder_fields, arm.binders):
											if fname in seen_fields:
												diagnostics.append(
													_tc_diag(
														message=f"duplicate field '{fname}' in constructor pattern '{arm.ctor}'",
														severity="error",
														span=getattr(arm, "loc", Span()),
													)
												)
												continue
											seen_fields.add(fname)
											if fname not in field_names:
												diagnostics.append(
													_tc_diag(
														message=(
															f"unknown field '{fname}' in constructor pattern '{arm.ctor}'; "
															f"available fields: {', '.join(field_names)}"
														),
														severity="error",
														span=getattr(arm, "loc", Span()),
													)
												)
												continue
											field_indices.append(field_names.index(fname))
								else:
									# Positional binders (exact arity in v1).
									if len(arm.binders) != len(field_types):
										diagnostics.append(
											_tc_diag(
												message=(
													f"constructor pattern '{arm.ctor}' expects {len(field_types)} binders, got {len(arm.binders)}"
												),
												severity="error",
												span=getattr(arm, "loc", Span()),
											)
										)
									field_indices = list(range(min(len(arm.binders), len(field_types))))

								# Store normalized binder→field-index mapping for stage2 lowering.
								if hasattr(arm, "binder_field_indices"):
									arm.binder_field_indices = list(field_indices)

								# Bind only the fields requested by the pattern form.
								binder_muts = list(getattr(arm, "binder_is_mutable", []) or [])
								if len(binder_muts) != len(arm.binders):
									binder_muts = [False for _ in arm.binders]
								# Use persistent binder IDs allocated at lower time
								# (`lower_match` in `lang/driftc/stage1/ast_to_hir.py`)
								# when available, so nested lambdas constructed in the
								# arm body — whose `HExplicitCapture.binding_id` and
								# `HVar.binding_id` were set against these IDs during
								# initial lowering — resolve through a single
								# persistent identity instead of relying on
								# post-arm-scope name lookups that the deferred
								# lambda-typing path can no longer satisfy.  Fall back
								# to fresh allocation only if the arm was constructed
								# without IDs (e.g., by an HIR reconstructor that
								# bypasses `lower_match`).
								persisted_ids = list(getattr(arm, "binder_ids", []) or [])
								for _bi, (bname, fidx, is_mut) in enumerate(zip(arm.binders, field_indices, binder_muts)):
									if fidx < 0 or fidx >= len(field_types):
										continue
									bty = field_types[fidx]
									# Track whether this binder's underlying
									# field is `Copy` and the scrutinee is a
									# *shared* by-ref match (G3 scope).  Used
									# below to autodref via HIR rewrite at
									# value-context use sites.
									_is_copy_arm_binder = (
										scrut_ref_mut is False
										and self.type_table.copy_status(bty) is True
									)
									if scrut_ref_mut is not None:
										bty = self.type_table.ensure_ref_mut(bty) if scrut_ref_mut else self.type_table.ensure_ref(bty)
									if drift_debug.enabled("match"):
										try:
											import sys
											print(f"[debug] match binder {bname} type={self._pretty_type_name(bty, current_module=current_module_name)} in {function_symbol(fn_id)} ctor={arm.ctor}", file=sys.stderr)
										except Exception:
											pass
									if _bi < len(persisted_ids):
										bid = persisted_ids[_bi]
									else:
										bid = self._alloc_local_id()
									locals.append(bid)
									scope_env[-1][bname] = bty
									scope_bindings[-1][bname] = bid
									binding_types[bid] = bty
									binding_names[bid] = bname
									binding_mutable[bid] = is_mut
									binding_place_kind[bid] = PlaceKind.LOCAL
									if _is_copy_arm_binder:
										copy_arm_binder_ids.add(bid)

						elif arm.ctor is not None and is_bool_match:
							# Bool arm: the only valid constructors are `true` and
							# `false`, and neither carries fields.  Reuse the generic
							# duplicate/default/exhaustiveness machinery (driven by
							# `seen_ctors`); only the constructor-name and binder
							# checks are Bool-specific here.
							if arm.ctor not in ("true", "false"):
								diagnostics.append(
									_tc_diag(
										message=(
											f"E-MATCH-BOOL-CTOR: '{arm.ctor}' is not a Bool pattern; "
											"match a Bool with `true` and `false`"
										),
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
							elif arm.binders or getattr(arm, "pattern_arg_form", "bare") != "bare":
								diagnostics.append(
									_tc_diag(
										message=f"E-MATCH-BOOL-BINDER: Bool match arm `{arm.ctor}` takes no fields",
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
							if hasattr(arm, "binder_field_indices"):
								arm.binder_field_indices = []

						type_block_in_scope(arm.block)

						# G3: rewrite a bare `HVar` arm result that refers
						# to a Copy match-arm binder as `HUnary(DEREF,
						# HVar)` so the arm value is the loaded Copy
						# value, not the borrow.  Closes the let-init
						# coercion gap (`val k: Int = match &v { Active(n)
						# => { n } }`) end-to-end at HIR→MIR via the
						# DEREF lowering.
						def _maybe_rewrite_arm_value_to_deref(slot_get, slot_set) -> None:
							e = slot_get()
							if not isinstance(e, H.HVar):
								return
							bid = getattr(e, "binding_id", None)
							if bid is None or bid not in copy_arm_binder_ids:
								return
							new_e = H.HUnary(op=H.UnaryOp.DEREF, expr=e)
							_assign_node_id(new_e)
							slot_set(new_e)
						arm_value_ty: TypeId | None = None
						# A `match` EXPRESSION types to its arm result ONLY in a value
						# context (`used_as_value`).  Value positions — arguments,
						# kwargs, constructor fields, method receivers — are typed by
						# their callers through `_type_user_arg` / receiver typing with
						# `used_as_value=True, defer_value_use=True`, so the arm loop
						# below sees the correct context.  `used_as_value=False` is
						# reserved for genuine non-value inspection (places, assignment
						# targets, scrutinees, documented probes); there a match is a
						# statement and types to Void (see the record step below).
						if arm.result is not None:
							arm_value_ty = type_expr(arm.result, expected_type=expected_type)
							_maybe_rewrite_arm_value_to_deref(
								lambda: arm.result,
								lambda new: setattr(arm, "result", new),
							)
							if arm.result is not None and isinstance(arm.result, H.HUnary):
								arm_value_ty = type_expr(arm.result, expected_type=expected_type)
							if arm_value_ty is None or arm_value_ty == self._unknown:
								_match_unknown_results.append(arm.result)
						elif used_as_value:
							# For value-block arms, allow a trailing expression statement to
							# supply the arm's result type.
							last = arm.block.statements[-1] if arm.block.statements else None
							if isinstance(last, H.HExprStmt):
								arm_value_ty = type_expr(last.expr, expected_type=expected_type)
								def _set_last_expr(new):
									last.expr = new
								_maybe_rewrite_arm_value_to_deref(
									lambda: last.expr,
									_set_last_expr,
								)
								if isinstance(last.expr, H.HUnary):
									arm_value_ty = type_expr(last.expr, expected_type=expected_type)
								if arm_value_ty is None or arm_value_ty == self._unknown:
									_match_unknown_results.append(last.expr)
							else:
								# Allow diverging arms to omit a value in v1. We treat a block as
								# diverging when it ends with a terminator statement.
								diverges = isinstance(last, (H.HReturn, H.HBreak, H.HContinue, H.HThrow, H.HRethrow))
								if not diverges:
									diagnostics.append(
										_tc_diag(
											message="E-MATCH-ARM-NO-VALUE: match arm must end with an expression when match result is used",
											severity="error",
											span=getattr(arm, "loc", Span()),
										)
									)
						if used_as_value and arm_value_ty is not None:
							if result_ty is None:
								result_ty = arm_value_ty
							else:
								arm_cmp_ty = _dealias_zero_param(arm_value_ty)
								result_cmp_ty = _dealias_zero_param(result_ty)
								if arm_cmp_ty == result_cmp_ty:
									continue
								arm_key = _normalize_type_key(type_key_from_typeid(self.type_table, arm_cmp_ty))
								result_key = _normalize_type_key(type_key_from_typeid(self.type_table, result_cmp_ty))
								if arm_key != result_key:
									diagnostics.append(
										_tc_diag(
											message=(
											"E-MATCH-ARM-TYPE: match arms must produce the same type when match result is used "
											f"(have {self.type_table.get(arm_value_ty).name}, expected {self.type_table.get(result_ty).name})"
										),
										severity="error",
										span=getattr(arm, "loc", Span()),
									)
								)
					finally:
						scope_env.pop()
						scope_bindings.pop()

				# Non-exhaustive matches require a default arm (MVP rule).
				if inst is not None and not seen_default:
					all_ctors = set(inst.arms_by_name.keys())
					schema = self.type_table.get_variant_schema(inst.base_id) if inst is not None else None
					if schema is not None and schema.tombstone_ctor:
						all_ctors.discard(schema.tombstone_ctor)
					if drift_debug.enabled("match"):
						try:
							import sys
							print(f"[debug] match in {function_symbol(fn_id)} inst={inst.base_id} arms={list(inst.arms_by_name.keys())} seen={sorted(seen_ctors)} all={sorted(all_ctors)}", file=sys.stderr)
						except Exception:
							pass
					missing = all_ctors - seen_ctors
					if missing:
						diagnostics.append(
							_tc_diag(
								message=f"E-MATCH-NONEXHAUSTIVE: non-exhaustive match must include default arm (missing: {', '.join(sorted(missing))})",
								severity="error",
								span=getattr(expr, "loc", Span()) if seen_default_span is None else seen_default_span,
							)
						)

				# Bool exhaustiveness: both `true` and `false` must be covered,
				# unless a `default` arm is present.
				if is_bool_match and not seen_default:
					missing = {"true", "false"} - seen_ctors
					if missing:
						diagnostics.append(
							_tc_diag(
								message=(
									"E-MATCH-NONEXHAUSTIVE: non-exhaustive Bool match must cover "
									f"`true` and `false` or include a default arm (missing: {', '.join(sorted(missing))})"
								),
								severity="error",
								span=getattr(expr, "loc", Span()) if seen_default_span is None else seen_default_span,
							)
						)

				# Scalar (integer) exhaustiveness: the domain is large (and even
				# Byte's 256 values are impractical to enumerate), so v1 ALWAYS
				# requires a `default` arm — no finite-domain exception.  Enforced
				# here AND in the stub Checker so lowering can rely on a default
				# existing (it never invents fallback behavior).
				if is_scalar_match and not seen_default:
					diagnostics.append(
						_tc_diag(
							message=(
								"E-MATCH-NONEXHAUSTIVE: scalar (integer) match must include a "
								"`default` arm"
							),
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)

				if not used_as_value:
					# Statement-context match (non-value inspection): types to Void.
					# Every VALUE position routes through a `used_as_value=True`
					# caller, so a match reaching here is genuinely a statement.
					return record_expr(expr, self._void)
				if result_ty is None:
					diagnostics.append(
						_tc_diag(
							message="E-MATCH-NO-VALUE: match result is used but no arm produces a value",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					# The no-value primary is ON this match node — record it
					# as the node's cause (the HLet watermark deliberately no
					# longer covers compound joins).
					_mark_node_unknown_cause(getattr(expr, "node_id", None), "caused-match-novalue")
					return record_expr(expr, self._unknown)
				if result_ty == self._unknown and _match_unknown_results and all(
					_expr_unknown_is_caused(e) for e in _match_unknown_results
				):
					# Caused join over ALL value-producing arms.  No scrutinee
					# folding: treating every arm as reachable can only
					# WITHHOLD suppression (any uncaused Unknown arm keeps the
					# downstream tripwire), so the conservative join fails
					# toward diagnosing — mirrors the HTernary join contract.
					_mark_node_unknown_cause(getattr(expr, "node_id", None), "caused-match")
				return record_expr(expr, result_ty)

			# Borrow.
			if isinstance(expr, H.HBorrow):
				borrow_span = _best_effort_span_for_expr(expr.subject)
				if borrow_span.line is None:
					borrow_span = _best_effort_span_for_expr(expr)
				expr_id = getattr(expr, "node_id", None)
				if expr_id is None:
					expr_id = id(expr)
				if not getattr(expr, "source_written", False):
					_origin = getattr(expr, "_ab_origin_arg", None)
					if _origin is not None:
						expr_id = ("ab-origin", _origin, bool(expr.is_mut))
				if expr_id in borrow_expr_ids_in_stmt:
					inner_ty = type_expr(expr.subject, used_as_value=True, defer_value_use=True)
					ref_ty = self.type_table.ensure_ref_mut(inner_ty) if expr.is_mut else self.type_table.ensure_ref(inner_ty)
					return record_expr(expr, ref_ty)
				# Guardrail (narrowed, DriftQuery 2026-07-09): reject borrows
				# that would alias the moved value ITSELF — turning an explicit
				# "consume + invalidate" into an implicit "store then borrow"
				# is a semantic expansion we keep explicit. The predicate walks
				# only result-forwarding shapes (projections, ternary branches,
				# copies, unary chains); moves inside call/ctor ARGUMENTS feed
				# the construction of a fresh result and do NOT trip it —
				# `&mk(move s)` materializes downstream exactly like
				# `&mk("x")` (and like auto-borrow already does).
				def _move_is_borrow_subject(node: H.HExpr) -> bool:
					if hasattr(H, "HMove") and isinstance(node, getattr(H, "HMove")):
						return True
					if hasattr(H, "HCopy") and isinstance(node, getattr(H, "HCopy")):
						return _move_is_borrow_subject(node.subject)
					if isinstance(node, H.HField):
						return _move_is_borrow_subject(node.subject)
					if isinstance(node, H.HIndex):
						return _move_is_borrow_subject(node.subject)
					if isinstance(node, H.HUnary):
						return _move_is_borrow_subject(node.expr)
					if isinstance(node, H.HTernary):
						return _move_is_borrow_subject(node.then_expr) or _move_is_borrow_subject(node.else_expr)
					# Block-expression RESULT SLOTS forward (see the
					# stage1 predicate's twin comment): match/try/unsafe
					# results and casts walk; calls/ctors stay
					# terminal fresh producers.
					if hasattr(H, "HMatchExpr") and isinstance(node, getattr(H, "HMatchExpr")):
						return any(
							arm.result is not None and _move_is_borrow_subject(arm.result)
							for arm in node.arms
						)
					if hasattr(H, "HTryExpr") and isinstance(node, getattr(H, "HTryExpr")):
						if _move_is_borrow_subject(node.attempt):
							return True
						return any(
							arm.result is not None and _move_is_borrow_subject(arm.result)
							for arm in node.arms
						)
					if hasattr(H, "HUnsafeExpr") and isinstance(node, getattr(H, "HUnsafeExpr")):
						return _move_is_borrow_subject(node.result)
					if hasattr(H, "HCast") and isinstance(node, getattr(H, "HCast")):
						return _move_is_borrow_subject(node.value)
					return False

				# DECISION (2026-07-09 review): `&mut mk(move s)` is NOT
				# special-cased — like every `&mut <rvalue>`, it is
				# temp-materialized by stage1 `borrow_materialize` (its
				# documented v1 design; `&mut mk("x")` already compiled this
				# way) BEFORE this checker sees it as a place. Only the
				# direct `&mut (move x)` shape gets this targeted rejection;
				# the addressable-place rejection below remains the backstop
				# for unmaterialized non-place forms.
				if expr.is_mut and _move_is_borrow_subject(expr.subject):
					diagnostics.append(
						_tc_diag(
							message="cannot take &mut of an expression containing move; assign to a var first",
							severity="error",
							span=borrow_span,
						)
					)
					return record_expr(expr, self._unknown)

				# A borrow does NOT consume/copy its subject (accounting deferred),
				# but an rvalue subject (match/ternary/try) must still type to the
				# VALUE it produces, not collapse to Void.
				inner_ty = type_expr(expr.subject, used_as_value=True, defer_value_use=True)
				if not expr.source_written:
					# A name captured `&x` or `&mut x` is a reference already.  Borrowing it to match a parameter yields a
					# reference to the captured value, not to the reference: `&&T` would be dereferenced again to `*(&x)`,
					# which the lambda body, where the name has the captured value's type, reads as the value itself.
					_borrowed_name = expr.subject.base if isinstance(expr.subject, H.HPlaceExpr) and not expr.subject.projections else expr.subject
					if isinstance(_borrowed_name, H.HVar) and _explicit_capture_kind(_borrowed_name.binding_id) in ("ref", "ref_mut"):
						inner_ty = binding_types.get(_borrowed_name.binding_id, inner_ty)
				# MVP: borrowing is only supported from addressable places, except
				# for shared borrows which may be materialized from rvalues.
				#
				# Current support:
				# - locals/params: `&x`, `&mut x`
				# - projections: `&x.field`, `&arr[i]`
				# - reborrow through a reference: `&*p`, `&mut *p`
				# - shared borrows of rvalues via temporary materialization
				#   (`&(make())` becomes `val tmp = make(); &tmp`).
				def _base_lookup(hv: object) -> Optional[PlaceBase]:
					bid = getattr(hv, "binding_id", None)
					if bid is None:
						return None
					kind = binding_place_kind.get(bid, PlaceKind.LOCAL)
					name = hv.name if hasattr(hv, "name") else str(hv)
					return PlaceBase(kind=kind, local_id=bid, name=name)

				place = place_from_expr(expr.subject, base_lookup=_base_lookup)
				if place is None:
					if expr.is_mut:
						diagnostics.append(
							_tc_diag(
								message="borrow operand must be an addressable place in v1 (local/param or deref place)",
								severity="error",
								span=borrow_span,
							)
						)
						return record_expr(expr, self._unknown)
					if _move_is_borrow_subject(expr.subject):
						# Direct `&(move x)` (shared): the borrow would alias
						# the moved-out value. This realizes the contract the
						# stage1 materializer guardrail always assumed ("the
						# typed checker rejects these with a targeted
						# diagnostic") — previously only the `&mut` form was
						# covered and shared borrows fell through to a
						# location-less generic rejection in the borrow
						# checker (DriftQuery 2026-07-09).
						diagnostics.append(
							_tc_diag(
								message="cannot borrow an expression that moves the borrowed value; bind it to a `val` first",
								severity="error",
								span=borrow_span,
							)
						)
						return record_expr(expr, self._unknown)
					# Borrowing an rvalue subject.  `defer_value_use=True` suppresses
					# the value-COPY gate (the subject is borrowed, not copied) — the
					# correct replacement for the old `used_as_value=False` copy-
					# suppression — while `used_as_value=True` still types an rvalue
					# subject (match/ternary/try, or a ref-returning base like
					# `&w.get().handle`) to the VALUE it produces rather than Void.
					# Mirrors `_split_lift_place_chain` in stage1 borrow materialize,
					# which lifts the rvalue base into a temp so the projection
					# becomes a valid place — that pass runs after the type-checker.
					# In a lambda the definition check precedes standalone borrow materialization.
					# Record this approved shared rvalue borrow so that check visits the operand
					# (including any moves) without demanding a place for the temporary.
					if lambda_return_observation_stack:
						expr.allow_rvalue = True
					inner_ty = type_expr(expr.subject, used_as_value=True, defer_value_use=True)
					ref_ty = self.type_table.ensure_ref(inner_ty) if inner_ty is not None else self._unknown
					return record_expr(expr, ref_ty)

				# MVP: we accept borrowing from nested projections (`x.field`, `arr[i]`,
				# `(*p).field`, etc.) as long as the operand is a real place.
				#
				# Note: rvalues are rejected above by `place_from_expr` returning None.
				# Auto-borrow is applied only at call sites; explicit `&x` is still
				# required when writing a borrow expression directly.

				if expr.is_mut:
					# `&mut x` requires `x` to be `var`.
					#
					# We enforce two invariants:
					#  - If the borrow is from owned storage (no deref projections), the base
					#    binding must be `var`. (Example: `&mut p.x` where `p` is a local.)
					#  - If the borrow goes through a deref projection (reborrow), mutability
					#    comes from the reference being dereferenced (Example: `&mut (*p).x`
					#    where `p: &mut Point`). In that case, the base binding does not need
					#    to be `var` (params are effectively `val`), but the dereferenced
					#    reference must be `&mut`.
					#  - If the place includes a deref projection, the reference being dereferenced
					#    must itself be mutable (`&mut`), i.e. a mutable reborrow.
					has_deref = any(isinstance(p, DerefProj) for p in place.projections)
					base_is_ref_mut = False
					base_ty = None
					if place.base.local_id is not None:
						base_ty = binding_types.get(place.base.local_id)
						base_def = self.type_table.get(base_ty) if base_ty is not None else None
						base_is_ref_mut = bool(base_def is not None and base_def.kind is TypeKind.REF and base_def.ref_mut)
					if (not has_deref) and place.base.local_id is not None and not binding_mutable.get(
						place.base.local_id, False
					):
						if self_binding_id is not None and place.base.local_id == self_binding_id and self_param_allows_mut_borrow:
							pass
						elif binding_param_ref_mut.get(place.base.local_id, False):
							pass
						elif base_ty is None:
							pass
						elif not base_is_ref_mut:
							diag = _tc_diag(
								message="cannot take &mut of an immutable binding; declare it with `var`",
								severity="error",
								span=borrow_span,
							)
							span = getattr(diag, "span", None)
							if span is not None and span.file is None and span.line is None and span.column is None:
								diag.notes.append(f"in '{function_symbol(fn_id)}'")
								diag.notes.append(f"borrow base '{user_facing_binding_name(place.base.name)}' (binding_id={place.base.local_id})")
							diagnostics.append(diag)
					# Detect a deref projection anywhere in the place and validate the corresponding
					# reference expression is `&mut`.
					#
					# We do a conservative check:
					#  - For canonical `HPlaceExpr` operands, walk projections and ensure each deref
					#    happens through `&mut`.
					#  - For legacy tree-shaped operands (`HUnary(DEREF, ...)`), walk the tree.
					def _validate_mutable_derefs(node: H.HExpr) -> None:
						if hasattr(H, "HPlaceExpr") and isinstance(node, getattr(H, "HPlaceExpr")):
							cur = type_expr(node.base, used_as_value=False)
							for pr in node.projections:
								if isinstance(pr, H.HPlaceDeref):
									ptr_def = self.type_table.get(cur)
									if ptr_def.kind is not TypeKind.REF or not ptr_def.ref_mut:
										diagnostics.append(
											_tc_diag(
												message="cannot take &mut through *p unless p is a mutable reference (&mut T)",
												severity="error",
												span=borrow_span,
											)
										)
										return
									if ptr_def.param_types:
										cur = ptr_def.param_types[0]
								elif isinstance(pr, H.HPlaceField):
									td = self.type_table.get(cur)
									if td.kind is TypeKind.STRUCT:
										info = self.type_table.struct_field(cur, pr.name)
										if info is not None:
											_, cur = info
								elif isinstance(pr, H.HPlaceIndex):
									td = self.type_table.get(cur)
									if td.kind is TypeKind.ARRAY and td.param_types:
										cur = td.param_types[0]
							return
						if isinstance(node, H.HUnary) and node.op is H.UnaryOp.DEREF:
							ptr_ty = type_expr(node.expr, used_as_value=False)
							ptr_def = self.type_table.get(ptr_ty)
							if ptr_def.kind is not TypeKind.REF or not ptr_def.ref_mut:
								diagnostics.append(
										_tc_diag(
											message="cannot take &mut through *p unless p is a mutable reference (&mut T)",
											severity="error",
											span=borrow_span,
										)
									)
							_validate_mutable_derefs(node.expr)
						elif isinstance(node, H.HField):
							_validate_mutable_derefs(node.subject)
						elif isinstance(node, H.HIndex):
							_validate_mutable_derefs(node.subject)
							_validate_mutable_derefs(node.index)

					_validate_mutable_derefs(expr.subject)
					conflict = False
					for existing, kind in borrows_in_stmt.items():
						if not places_overlap(place, existing):
							continue
						conflict = True
						diagnostics.append(
								_tc_diag(
									message="conflicting borrows in the same statement: cannot take &mut while borrowed",
									severity="error",
									span=borrow_span,
								)
							)
						break
					borrows_in_stmt[place] = "mut"
					borrow_expr_ids_in_stmt.add(expr_id)
				else:
					conflict = False
					for existing, kind in borrows_in_stmt.items():
						if not places_overlap(place, existing):
							continue
						if kind == "mut":
							conflict = True
							diagnostics.append(
									_tc_diag(
										message="conflicting borrows in the same statement: cannot take & while mutably borrowed",
										severity="error",
										span=borrow_span,
									)
								)
							break
					borrows_in_stmt.setdefault(place, "shared")
					borrow_expr_ids_in_stmt.add(expr_id)

				ref_ty = self.type_table.ensure_ref_mut(inner_ty) if expr.is_mut else self.type_table.ensure_ref(inner_ty)
				return record_expr(expr, ref_ty)

			# Explicit move.
			#
			# `move <place>` is a surface marker for ownership transfer. For MVP we
			# keep it deliberately strict:
			# - the operand must be an addressable place (same as borrow),
			# - the operand must be a *plain* binding (no projections) to avoid
			#   partial-move semantics before we have a real lifetime/ownership model.
			#
			# The borrow checker enforces:
			# - no moving while borrowed, and
			# - use-after-move until reinitialization.
			if hasattr(H, "HMove") and isinstance(expr, getattr(H, "HMove")):
				move_span = _best_effort_span_for_expr(expr.subject)
				if move_span.line is None:
					move_span = _best_effort_span_for_expr(expr)
				if isinstance(expr.subject, H.HVar) and expr.subject.binding_id is None:
					for scope in reversed(scope_bindings):
						if expr.subject.name in scope:
							expr.subject.binding_id = scope[expr.subject.name]
							break
				if hasattr(H, "HPlaceExpr") and isinstance(expr.subject, getattr(H, "HPlaceExpr")):
					base = expr.subject.base
					if isinstance(base, H.HVar) and base.binding_id is None:
						for scope in reversed(scope_bindings):
							if base.name in scope:
								base.binding_id = scope[base.name]
								break

				def _base_lookup(hv: object) -> Optional[PlaceBase]:
					bid = getattr(hv, "binding_id", None)
					if bid is None:
						return None
					kind = binding_place_kind.get(bid, PlaceKind.LOCAL)
					name = hv.name if hasattr(hv, "name") else str(hv)
					return PlaceBase(kind=kind, local_id=bid, name=name)

				place = place_from_expr(expr.subject, base_lookup=_base_lookup)
				if place is None:
					diagnostics.append(
						_tc_diag(
							message="move operand must be an addressable place in v1 (local/param)",
							severity="error",
							span=move_span,
						)
					)
					return record_expr(expr, self._unknown)
				if place.projections:
					diagnostics.append(
						_tc_diag(
							message="move of a projected place is not supported in v1; move a local/param or use swap/replace",
							severity="error",
							span=move_span,
						)
					)
					return record_expr(expr, self._unknown)
				subject_name = getattr(expr.subject, "name", None)
				if subject_name is None and hasattr(H, "HPlaceExpr") and isinstance(expr.subject, getattr(H, "HPlaceExpr")):
					subject_name = getattr(expr.subject.base, "name", None)
				if place.base.local_id is not None:
					is_implicit_move = bool(getattr(expr, "is_implicit", False))
					if is_implicit_move:
						# Implicit moves keep existing mutability rules.
						if not binding_mutable.get(place.base.local_id, False) and subject_name != "self":
							diagnostics.append(
								_tc_diag(
									message="move requires an owned mutable binding declared with var",
									severity="error",
									span=move_span,
								)
							)
							return record_expr(expr, self._unknown)
				inner_ty = type_expr(expr.subject, used_as_value=False)
				if inner_ty is not None:
					td = self.type_table.get(inner_ty)
					if td.kind is TypeKind.REF:
						# Skip the move-of-ref check in generic-instantiation
						# bodies.  The same `HMove` expression was already
						# accepted during the original generic body's
						# type-check (where the subject had a TypeVar type,
						# not REF).  Re-firing the check now that the
						# TypeVar has been monomorphized to a REF would
						# reject programs that the generic body *was*
						# type-checked to accept -- silently turning
						# `--entry` (full elaboration) into a strict
						# superset of `compile-check`.  Concrete carrier
						# (sgw 2026-05-17 #3): stdlib's
						# `Result<T, E>::or_throw` has
						# `Ok(v) => { return move v; }`; when the caller
						# does `lease.conn().or_throw()` where
						# `lease.conn(): Result<&mut Conn, ManagedError>`,
						# `T` instantiates to `&mut Conn` and the move
						# fires this branch at stdlib core.drift:333:27.
						# The original `move v` in the generic body is
						# semantically a no-op when `T = &mut Conn` (refs
						# are bit-patterns); skipping the strictness check
						# in instantiations preserves the user-source rule
						# (non-generic `move <ref>` still rejects, see
						# `move_from_ref_rejected` fixture) while letting
						# stdlib-generic monomorphizations through.
						_outer_sig = (
							signatures_by_id.get(fn_id)
							if signatures_by_id is not None
							else None
						)
						_in_instantiation = bool(getattr(_outer_sig, "is_instantiation", False)) if _outer_sig is not None else False
						if not _in_instantiation:
							diagnostics.append(
								_tc_diag(
									message="cannot move from a reference type; move requires owned storage",
									severity="error",
									span=move_span,
								)
							)
							return record_expr(expr, self._unknown)
				if inner_ty == self._unknown and _expr_unknown_is_caused(expr.subject):
					# Transparent wrapper: `move <caused Unknown>` carries the
					# cause (proven propagation shape; probe evidence).
					_mark_node_unknown_cause(getattr(expr, "node_id", None), "caused-move")
				return record_expr(expr, inner_ty)

			# Explicit copy.
			if hasattr(H, "HCopy") and isinstance(expr, getattr(H, "HCopy")):
				copy_span = _best_effort_span_for_expr(expr.subject)
				if copy_span.line is None:
					copy_span = _best_effort_span_for_expr(expr)
				def _base_lookup(hv: object) -> Optional[PlaceBase]:
					bid = getattr(hv, "binding_id", None)
					if bid is None:
						# Match binders may lack binding_id after normalization.
						# Accept them ONLY if the name is actually in scope as
						# a known binding — do not accept arbitrary names.
						name = getattr(hv, "name", None)
						if name is not None:
							for _scope in reversed(scope_env):
								if name in _scope:
									return PlaceBase(kind=PlaceKind.LOCAL, local_id=0, name=name)
						return None
					kind = binding_place_kind.get(bid, PlaceKind.LOCAL)
					name = hv.name if hasattr(hv, "name") else str(hv)
					return PlaceBase(kind=kind, local_id=bid, name=name)

				place = place_from_expr(expr.subject, base_lookup=_base_lookup)
				if place is None:
					diagnostics.append(
						_tc_diag(
							message="copy operand must be an addressable place in v1 (local/param/field/index)",
							severity="error",
							span=copy_span,
						)
					)
					return record_expr(expr, self._unknown)
				inner_ty = type_expr(expr.subject, used_as_value=False, expected_type=expected_type)
				if inner_ty is not None:
					copy_status = self.type_table.copy_status(inner_ty)
					if copy_status is None:
						pretty = self._pretty_type_name(inner_ty, current_module=current_module_name)
						reason = self.type_table.copy_unknown_reason(inner_ty)
						diagnostics.append(
							_tc_diag(
								message=f"cannot copy value of type '{pretty}': Copy is unknown ({reason})",
								code="E-COPY-UNKNOWN",
								severity="error",
								span=copy_span,
							)
						)
						return record_expr(expr, self._unknown)
					if not copy_status:
						pretty = self._pretty_type_name(inner_ty, current_module=current_module_name)
						diagnostics.append(
							_tc_diag(
								message=f"cannot copy value of type '{pretty}': type is not Copy",
								severity="error",
								span=copy_span,
							)
						)
						return record_expr(expr, self._unknown)
					# When subject is `&T`, HIR→MIR lowering
					# (`_visit_expr_HCopy` in stage2/hir_to_mir.py)
					# derefs through the ref and copies the inner
					# value — the produced MIR temp has type `T`,
					# not `&T`.  Record the HCopy expression type
					# to match; otherwise downstream coercion (e.g.
					# `&T → T` arg auto-dup) sees a ref type, wraps
					# another `HUnary(DEREF)` on top of an
					# already-dereffed value, and codegen emits
					# a bogus `load %DriftString, ptr <retain>`.
					recorded_ty = inner_ty
					if inner_ty is not None:
						td_inner = self.type_table.get(inner_ty)
						if td_inner.kind is TypeKind.REF and td_inner.param_types:
							recorded_ty = td_inner.param_types[0]
					return record_expr(expr, recorded_ty)

				# Calls.
			if isinstance(expr, H.HCall):
				# `share x` expression form (0.31.20): the AST→HIR
				# desugaring at `stage1/ast_to_hir.py::_visit_expr_Share`
				# synthesizes
				# `HCall(HQualifiedMember(Share-trait, "share"), [HBorrow(<local>)])`
				# with `origin="share_expr"` (NAME subject) or
				# `origin="share_expr_non_local"` (non-NAME subject).
				# Origin is used as the dispatch key because dynamic
				# attributes would be dropped by `normalize.py`'s
				# HCall rebuild — the `origin` dataclass field
				# survives normalization.
				#
				# This block emits the source-form-keyed diagnostics
				# (`E-SHARE-EXPR-SUBJECT-NOT-LOCAL`,
				# `E-SHARE-EXPR-NOT-SHARE`) BEFORE the trait-
				# resolution pipeline runs, so the user gets a clean
				# message instead of a raw "no matching method" or
				# "cannot copy value of type" complaint.
				#
				# Mirrors `E-CAPTURE-SHARE-NOT-SHARE` at lines
				# 6126-6164 above (lambda capture-share form), with
				# the call-site ergonomics:
				#   - non-NAME subject  → SUBJECT-NOT-LOCAL
				#   - Copy subject      → NOT-SHARE (copy hint)
				#   - non-Share subject → NOT-SHARE (move hint)
				_share_origin = getattr(expr, "origin", None)
				if _share_origin in ("share_expr", "share_expr_non_local"):
					# Dedup: `resolve_call_expr`'s fallback / retry paths
					# can re-enter type_expr on the SAME HCall object
					# (verified: same id() across visits within one
					# normalize-pass).  Without this guard, the
					# diagnostic fires twice per source `share x`.
					# We use a dynamic attribute because dedup is
					# per-HCall-instance — `normalize.py`'s rebuild
					# creates a new HCall, which gets its own dedup
					# slot by virtue of being a new object; the old
					# instance's flag is no longer reachable.
					if getattr(expr, "_share_expr_diagnosed", False):
						return record_expr(expr, self._unknown)
					_share_span = getattr(expr, "loc", None) or Span()
					if _share_origin == "share_expr_non_local":
						diagnostics.append(
							_tc_diag(
								message=(
									"E-SHARE-EXPR-SUBJECT-NOT-LOCAL: "
									"`share <expr>` requires a local "
									"binding subject (e.g. `share app`); "
									"computed expressions, calls, and "
									"projections are not supported in v1. "
									"Bind the value first: "
									"`val a = <expr>; share a;`"
								),
								severity="error",
								span=_share_span,
							)
						)
						expr._share_expr_diagnosed = True
						return record_expr(expr, self._unknown)
					# Subject is a NAME — extract the binding via the
					# HBorrow → HPlaceExpr → HVar chain that
					# `_visit_expr_Share` builds.
					_share_root_ty = self._unknown
					_share_root_name: str | None = None
					try:
						_borrow_arg = expr.args[0] if expr.args else None
						_place = getattr(_borrow_arg, "subject", None) if _borrow_arg is not None else None
						_base = getattr(_place, "base", None) if _place is not None else None
						_share_bid = getattr(_base, "binding_id", None) if _base is not None else None
						_share_root_name = getattr(_base, "name", None) if _base is not None else None
						if _share_bid is not None:
							_share_root_ty = binding_types.get(_share_bid, self._unknown)
					except Exception:
						pass
					if _share_root_ty != self._unknown:
						_implements_share = False
						try:
							_implements_share = bool(self.type_table.is_share(_share_root_ty))
						except Exception:
							_implements_share = False
						if not _implements_share:
							_ty_name = self.type_table.get(_share_root_ty).name or f"typeid={_share_root_ty}"
							_disp_name = user_facing_binding_name(_share_root_name) if _share_root_name else "x"
							_is_copy = False
							try:
								_is_copy = bool(self.type_table.copy_status(_share_root_ty))
							except Exception:
								_is_copy = False
							if _is_copy:
								diagnostics.append(
									_tc_diag(
										message=(
											f"E-SHARE-EXPR-NOT-SHARE: type "
											f"'{_ty_name}' is `Copy`, not "
											f"`Share`. For value-like "
											f"duplication, use "
											f"`copy {_disp_name}`. "
											f"`share` is for non-Copy "
											f"shared-owner types (e.g. "
											f"`Arc<T>`)."
										),
										severity="error",
										span=_share_span,
									)
								)
							else:
								diagnostics.append(
									_tc_diag(
										message=(
											f"E-SHARE-EXPR-NOT-SHARE: type "
											f"'{_ty_name}' does not "
											f"implement "
											f"`std.core.shareable.Share`. "
											f"To transfer ownership, use "
											f"`move {_disp_name}`. To "
											f"enable share-expr for "
											f"'{_ty_name}', implement "
											f"`std.core.shareable.Share` "
											f"for it (an inherent "
											f"`.share()` method does NOT "
											f"satisfy `share x`)."
										),
										severity="error",
										span=_share_span,
									)
								)
							expr._share_expr_diagnosed = True
							return record_expr(expr, self._unknown)
				if (
					isinstance(expr.fn, H.HVar)
					and expr.fn.binding_id is None
					and getattr(expr.fn, "module_id", None) is None
				):
					# An arm trailing-result `g()` can reach here with its callee
					# HVar not yet bid-linked to its lexical binding (the
					# `val g = <lambda>` in the same arm), so the deferred-lambda
					# resolution below would be skipped and the binding would stay
					# typed `Unknown`.  Resolve by name from the active lexical
					# scopes — the same lookup the HVar value-path uses.
					for _scope in reversed(scope_bindings):
						_cand = _scope.get(expr.fn.name)
						if _cand is not None and binding_names.get(_cand) in (None, expr.fn.name):
							expr.fn.binding_id = _cand
							break
				if isinstance(expr.fn, H.HVar) and expr.fn.binding_id is not None:
					pending = pending_lambdas.begin_resolution(expr.fn.binding_id)
					if pending is not None:
						# Direct-call callee resolution routes through the ONE
						# total classifier (same primaries, cause policy, and
						# residual-Unknown poisoning as value use / drain);
						# the callsite supplies the contextual function shape.
						arg_types = [type_expr(a) for a in expr.args]
						fn_params = [t if t is not None else self._unknown for t in arg_types]
						fn_ret = expected_type if expected_type is not None else self._unknown
						_unk_args = [a for a, t in zip(expr.args, arg_types) if t is None or t == self._unknown]
						_ctx_caused = bool(_unk_args) and all(_expr_unknown_is_caused(a) for a in _unk_args)
						_classify_and_type_pending(expr.fn.binding_id, pending, (fn_params, fn_ret, True), context_caused=_ctx_caused)
						pending_lambdas.retire(expr.fn.binding_id)
						_record_finalized_fnptr(expr.fn.binding_id, pending)
				preseed = preseed_type_params or {}
				call_ctx = make_call_ctx(type_table=self.type_table, diagnostics=diagnostics, current_module_name=current_module_name, current_module=current_module, default_package=default_package, module_packages=module_packages, type_param_map=type_param_map, preseed_type_params=preseed, type_param_names=type_param_names, current_fn_id=fn_id, int_ty=self._int, uint_ty=self._uint, uint64_ty=self._uint64, byte_ty=self.type_table.ensure_byte(), bool_ty=self._bool, float_ty=self._float, string_ty=self._string, void_ty=self._void, error_ty=self._error, unknown_ty=self._unknown, signatures_by_id=signatures_by_id, callable_registry=callable_registry, trait_index=trait_index, trait_impl_index=trait_impl_index, impl_index=impl_index, visible_modules=visible_modules, visible_trait_world=visible_trait_world, global_trait_world=global_trait_world, trait_scope_by_module=trait_scope_by_module, require_env_local=require_env_local, fn_require_assumed=fn_require_assumed, binding_mutable=binding_mutable, binding_id_by_name={name: bid for bid, name in binding_names.items()}, traits_in_scope=_traits_in_scope, trait_key_for_id=trait_key_for_id, tc_diag=_tc_diag, type_expr=type_expr, optional_variant_type=self._optional_variant_type, unwrap_ref_type=_unwrap_ref_type, struct_base_and_args=_struct_base_and_args, receiver_place=_receiver_place, receiver_can_mut_borrow=_receiver_can_mut_borrow, receiver_compat=_receiver_compat, receiver_preference=_receiver_preference, args_match_params=_args_match_params, coerce_args_for_params=_coerce_args_for_params, can_ref_to_value_coerce=_can_ref_to_value_coerce, ref_to_value_coerce_applies=_ref_to_value_coerce_applies, rewrite_ref_to_value=_rewrite_ref_to_value, find_thunk_spec_by_id=self.find_thunk_spec_by_id, fnptr_consts_by_node_id=fnptr_consts_by_node_id, infer_receiver_arg_type=_infer_receiver_arg_type, instantiate_sig_with_subst=_instantiate_sig_with_subst, apply_autoborrow_args=_apply_autoborrow_args, label_typeid=_label_typeid, trait_label=_trait_label, require_for_fn=_require_for_fn, extract_conjunctive_facts=_extract_conjunctive_facts, subject_name=_subject_name, normalize_type_key=_normalize_type_key, collect_trait_subjects=_collect_trait_subjects, require_failure=_require_failure, format_failure_message=_format_failure_message, failure_code=_failure_code, requirement_notes=_requirement_notes, pick_best_failure=_pick_best_failure, param_scope_map=_param_scope_map, candidate_key_for_decl=_candidate_key_for_decl, visibility_note=_visibility_note, intrinsic_method_fn_id=_intrinsic_method_fn_id, instantiate_sig=_instantiate_sig, self_mode_from_sig=_self_mode_from_sig, match_impl_type_args=_match_impl_type_args, fixed_width_allowed=_fixed_width_allowed, reject_zst_array=_reject_zst_array, pretty_type_name=self._pretty_type_name, format_ctor_signature_list=self._format_ctor_signature_list, enforce_struct_requires=_enforce_struct_requires, ensure_field_visible=_ensure_field_visible, visible_modules_for_free_call=_visible_modules_for_free_call, module_ids_by_name=module_ids_by_name, visibility_provenance=visibility_provenance, infer=_infer, format_infer_failure=_format_infer_failure, lambda_can_throw=_lambda_can_throw, record_call_resolution=record_call_resolution, record_iface_coercion=record_iface_coercion, record_ptr_to_ref_coercion=record_ptr_to_ref_coercion, iface_assignable=iface_assignable, record_instantiation=record_instantiation, alloc_callsite_id=_alloc_callsite_id, alloc_node_id=_assign_node_id, allow_unsafe=unsafe_allowed_module, unsafe_context=unsafe_context, allow_unsafe_without_block=allow_unsafe_without_block_local, allow_rawbuffer=self._is_toolchain_trusted_module(current_module_name), typed_catch_binder_ids=frozenset(self._typed_catch_binders), begin_state_txn=_begin_defer_probe_txn, fnptr_const_for_binding=_fnptr_const_for_binding, binding_unknown_cause=_binding_has_unknown_cause, mark_node_unknown_cause=_mark_node_unknown_cause, expr_unknown_is_caused=_expr_unknown_is_caused)
				return resolve_call_expr(call_ctx, expr, expected_type, record_expr=record_expr, record_call_info=record_call_info, record_invoke_call_info=record_invoke_call_info)
			if isinstance(expr, getattr(H, "HInvoke", ())):
				# D8(b): fn-value invocation is exempt from the redundant-
				# borrow rule; stamp for W0 totality.
				for _a in expr.args:
					if isinstance(_a, H.HBorrow) and getattr(_a, "source_written", False):
						_a.policy_class = "exempt"
				if drift_debug.enabled("call"):
					try:
						import sys
						print(f"[debug] HInvoke in {function_symbol(fn_id)} callee={expr.callee}", file=sys.stderr)
					except Exception:
						pass
				arg_types = [type_expr(a) for a in expr.args]
				if isinstance(expr.callee, H.HVar) and expr.callee.binding_id is not None:
					pending = pending_lambdas.begin_resolution(expr.callee.binding_id)
					if pending is not None:
						# Same ONE total classifier as the HCall callee path
						# (see there); `arg_types` was computed above.
						fn_params = [t if t is not None else self._unknown for t in arg_types]
						fn_ret = expected_type if expected_type is not None else self._unknown
						_unk_args = [a for a, t in zip(expr.args, arg_types) if t is None or t == self._unknown]
						_ctx_caused = bool(_unk_args) and all(_expr_unknown_is_caused(a) for a in _unk_args)
						_classify_and_type_pending(expr.callee.binding_id, pending, (fn_params, fn_ret, True), context_caused=_ctx_caused)
						pending_lambdas.retire(expr.callee.binding_id)
						_record_finalized_fnptr(expr.callee.binding_id, pending)
				kw_pairs = list(getattr(expr, "kwargs", []) or [])
				if getattr(expr, "type_args", None):
					diagnostics.append(
						_tc_diag(
							message="type arguments are not supported on function values; apply them on the named function",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if kw_pairs:
					diagnostics.append(
						_tc_diag(
							message="keyword arguments are not supported on function values in v1",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				callee_expected: TypeId | None = None
				if isinstance(expr.callee, H.HLambda):
					fn_params = [t if t is not None else self._unknown for t in arg_types]
					fn_ret = expected_type if expected_type is not None else self._unknown
					callee_expected = self.type_table.ensure_function(fn_params, fn_ret, can_throw=True)
					expr.callee.allow_capture_invoke = True
				callee_ty = type_expr(expr.callee, expected_type=callee_expected)
				if callee_ty is None:
					return record_expr(expr, self._unknown)
				callee_def = self.type_table.get(callee_ty)
				if callee_def.kind is TypeKind.FUNCTION:
					fn_params = list(callee_def.param_types[:-1]) if callee_def.param_types else []
					fn_ret = callee_def.param_types[-1] if callee_def.param_types else self._unknown
					if len(fn_params) != len(arg_types):
						diagnostics.append(
							_tc_diag(
								message=f"function value expects {len(fn_params)} arguments, got {len(arg_types)}",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, fn_ret)
					for want, have in zip(fn_params, arg_types):
						if have is not None and want != have:
							diagnostics.append(
								_tc_diag(
									message=(
										f"function value argument type mismatch (have {self.type_table.get(have).name}, "
										f"expected {self.type_table.get(want).name})"
									),
									severity="error",
									span=getattr(expr, "loc", Span()),
								)
							)
					invoke_can_throw = callee_def.can_throw()
					if isinstance(expr.callee, H.HLambda) and getattr(expr.callee, "can_throw_effective", None) is not None:
						invoke_can_throw = bool(expr.callee.can_throw_effective)
					record_invoke_call_info(
						expr,
						param_types=fn_params,
						return_type=fn_ret,
						can_throw=invoke_can_throw,
					)
					return record_expr(expr, fn_ret)
				callable_kind = getattr(TypeKind, "CALLABLE", None)
				callable_dyn_kind = getattr(TypeKind, "CALLABLE_DYN", None)
				if callable_kind is not None and callable_dyn_kind is not None and callee_def.kind in (callable_kind, callable_dyn_kind):
					diagnostics.append(
						_tc_diag(
							message="calling Callback values is not supported yet; use FnN values in v1",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if isinstance(expr.callee, H.HVar) and _binding_has_unknown_cause(getattr(expr.callee, "binding_id", None)):
					# Causal-parity with the HCall consumer: the callee's
					# Unknown is explained by ITS OWN diagnosed primary —
					# repeating the call-target message is noise.  Mark the
					# call node so the result binding can inherit the cause.
					_mark_node_unknown_cause(getattr(expr, "node_id", None), "caused-callee-invoke")
					return record_expr(expr, self._unknown)
				diagnostics.append(
					_tc_diag(
						message="call target is not a function value",
						severity="error",
						span=getattr(expr, "loc", Span()),
					)
				)
				if drift_debug.enabled("call"):
					try:
						diagnostics[-1].notes.append(f"in '{function_symbol(fn_id)}'")
					except Exception:
						pass
				return record_expr(expr, self._unknown)
	
			if isinstance(expr, H.HTryExpr):
				attempt_ty = type_expr(expr.attempt)
				result_ty = attempt_ty
				if attempt_ty is not None:
					td_attempt = self.type_table.get(attempt_ty)
					if td_attempt.kind is TypeKind.FNRESULT and td_attempt.param_types:
						result_ty = td_attempt.param_types[0]
				# Unknown-producing value contributors (attempt + value arms),
				# collected for the caused join at the record step.
				_try_unknown_contribs: list = []
				if result_ty is None or result_ty == self._unknown:
					_try_unknown_contribs.append(expr.attempt)
				for arm in expr.arms:
					catch_depth += 1
					scope_env.append(dict())
					scope_bindings.append(dict())
					try:
						# Slice 6 — typed catch binder boundary, expression-form
						# mirror.  Same gate as the HCatch (statement-form) path:
						# typed binding (`catch E(e) { ... }`) is only allowed
						# when E's Diagnostic projection is COMPILER-SYNTHESIZED.
						# When the user wrote a manual `implement core.Diagnostic
						# for E`, the typed binder's reverse projection cannot be
						# inferred — synthesis was skipped.  Without this mirror
						# the rejection at the statement-form site at line ~10493
						# was bypassable simply by rewriting `try { } catch X(e)
						# { ... }` to expression-form `try expr catch X(e) { ...
						# }`.  See test_pub_error_manual_diagnostic.py probe 4.
						_manual_owners_expr = getattr(self.type_table, "manual_diagnostic_pub_errors", None) or set()
						_typed_binder_rejected_expr = (
							arm.binder is not None
							and arm.event_fqn is not None
							and arm.event_fqn in _manual_owners_expr
						)
						if _typed_binder_rejected_expr:
							diagnostics.append(_tc_diag(
								message=(
									f"typed catch binding for `{arm.event_fqn}` "
									f"requires synthesized Diagnostic projection "
									f"— this `pub error` has a manual "
									f"`implement core.Diagnostic` impl"
								),
								code="E_TYPED_CATCH_BIND_REQUIRES_SYNTHESIZED",
								severity="error",
								span=getattr(arm, "loc", Span()),
								notes=[
									f"use binderless `catch {arm.event_fqn} {{ ... }}` "
									"for envelope-level handling; envelope access "
									"via `e.params.get(...)` remains available.",
									"manual reverse parsing (DiagnosticParse) is a "
									"future design track.",
								],
							))
						if arm.binder and not _typed_binder_rejected_expr:
							bid = self._alloc_local_id()
							locals.append(bid)
							scope_env[-1][arm.binder] = self._error
							scope_bindings[-1][arm.binder] = bid
							binding_types[bid] = self._error
							binding_names[bid] = arm.binder
							binding_mutable[bid] = False
							binding_place_kind[bid] = PlaceKind.LOCAL
							# Record the binder's binding identity ON THE ARM,
							# as the statement form does: MIR lowering names
							# the binder's slot from it.  Without it lowering
							# had to find the id by scanning the arm for a use
							# of the name, which found none for an unused
							# binder and none inside `throw`, so the binder
							# shared the slot of whatever else had its name.
							arm.binder_id = bid
							# Slice 7a (0.31.62, 2026-05-05): expression-form
							# `try expr catch X(e) { ... e.field ... }` must
							# register the typed-catch binder so HField on `e`
							# routes through schema-typed projection — same
							# behavior as the statement-form `try { } catch
							# X(e) { ... }` arm.  Without this registration the
							# alias guard fires on every `e.field` access in
							# the expression-form arm even though `e` IS the
							# immediate catch binder.
							if arm.event_fqn is not None:
								self._typed_catch_binders[bid] = self._canonical_pub_error_fqn(arm.event_fqn)
						type_block_in_scope(arm.block)
						if arm.result is not None:
							arm_result_ty = type_expr(arm.result, expected_type=result_ty)
							if arm_result_ty is None or arm_result_ty == self._unknown:
								_try_unknown_contribs.append(arm.result)
							# Explicit authoritative result-type contract: a value-
							# producing catch arm MUST produce the try's result type
							# (the attempt's success type).  Without this the mismatch
							# lowers to a hidden-local reload whose branches carry
							# different types — an LLVM `phi with mixed incoming types`
							# ICE.  Reject upstream with a clean diagnostic instead
							# (mirrors E-MATCH-ARM-TYPE).  Only fire when both sides are
							# concrete and genuinely differ.
							if arm_result_ty is not None and result_ty is not None:
								_arm_cmp = _dealias_zero_param(arm_result_ty)
								_res_cmp = _dealias_zero_param(result_ty)
								if _arm_cmp != _res_cmp:
									_arm_k = _normalize_type_key(type_key_from_typeid(self.type_table, _arm_cmp))
									_res_k = _normalize_type_key(type_key_from_typeid(self.type_table, _res_cmp))
									_arm_kind = self.type_table.get(_arm_cmp).kind
									_res_kind = self.type_table.get(_res_cmp).kind
									_soft = {TypeKind.UNKNOWN, TypeKind.TYPEVAR}
									if _arm_k != _res_k and _arm_kind not in _soft and _res_kind not in _soft:
										diagnostics.append(_tc_diag(
											message=(
												"E-TRY-ARM-TYPE: try/catch arms must produce the same type "
												f"(the attempt produces {self.type_table.get(result_ty).name}, "
												f"this catch arm produces {self.type_table.get(arm_result_ty).name})"
											),
											code="E-TRY-ARM-TYPE",
											severity="error",
											span=(getattr(arm.result, "loc", None)
											      or getattr(arm, "loc", None)
											      or getattr(expr, "loc", Span())),
										))
					finally:
						scope_env.pop()
						scope_bindings.pop()
						catch_depth -= 1
				if (result_ty is None or result_ty == self._unknown) and _try_unknown_contribs and all(
					_expr_unknown_is_caused(e) for e in _try_unknown_contribs
				):
					# Caused join over the attempt AND every value-producing
					# catch arm: all are potential result contributors, so
					# every Unknown-producing one must itself be caused —
					# any uncaused contributor keeps the downstream tripwire
					# (mirrors the HTernary/HMatchExpr join contract).
					_mark_node_unknown_cause(getattr(expr, "node_id", None), "caused-try")
				return record_expr(expr, result_ty or self._unknown)

			if hasattr(H, "HUnsafeExpr") and isinstance(expr, getattr(H, "HUnsafeExpr")):
				if not expr.is_unsafe:
					# Temporaries of a receiver: they stay in the surrounding scope.
					outer_borrows, outer_borrow_ids = dict(borrows_in_stmt), set(borrow_expr_ids_in_stmt)
					for stmt in expr.body.statements:
						type_stmt(stmt)
					borrows_in_stmt.clear()
					borrows_in_stmt.update(outer_borrows)
					borrow_expr_ids_in_stmt.clear()
					borrow_expr_ids_in_stmt.update(outer_borrow_ids)
					return record_expr(expr, type_expr(expr.result, used_as_value=used_as_value, expected_type=expected_type))
				if not unsafe_allowed_module:
					diagnostics.append(_tc_diag(message="unsafe block requires --allow-unsafe", severity="error", span=getattr(expr, "loc", Span())))
				prev_unsafe = unsafe_context
				unsafe_context = True
				scope_env.append(dict())
				scope_bindings.append(dict())
				try:
					type_block_in_scope(expr.body)
					result_ty = type_expr(expr.result)
				finally:
					unsafe_context = prev_unsafe
					scope_env.pop()
					scope_bindings.pop()
				return record_expr(expr, result_ty)

			if isinstance(expr, H.HMethodCall):
				if isinstance(expr.receiver, H.HVar) and expr.receiver.binding_id is None:
					recv_name = getattr(expr.receiver, "name", None)
					if recv_name is not None and module_ids_by_name is not None and recv_name in module_ids_by_name:
						free_call = H.HCall(
							fn=H.HVar(name=expr.method_name, binding_id=None, module_id=recv_name),
							args=list(expr.args),
							kwargs=list(getattr(expr, "kwargs", []) or []),
							type_args=list(getattr(expr, "type_args", []) or []) if getattr(expr, "type_args", None) else None,
							callsite_id=getattr(expr, "callsite_id", None),
						)
						return type_expr(free_call, expected_type=expected_type)
				# Slice 5 (pub-error track): `Result<T, E>.or_throw()` requires
				# `E` to be a `pub error` type — Phase 5a strict enforcement
				# (spec §3.2).  Run BEFORE method resolution so the diagnostic
				# surfaces without cascading `require E is Throw` failures and
				# without the legacy `Throw for Int/String/...` impls papering
				# over a non-error Err type.
				if expr.method_name == "or_throw":
					# The or_throw receiver is a VALUE position: an rvalue receiver
					# (match/ternary/try) must type to its Result, not collapse to
					# Void — else this preflight's public-error check is skipped and
					# resolution falls through to a weaker `E is Throw` requirement.
					_or_throw_recv_ty = type_expr(expr.receiver, used_as_value=True, defer_value_use=True)
					if _or_throw_recv_ty is not None:
						_or_throw_recv_unwrapped = _unwrap_ref_type(_or_throw_recv_ty)
						if _is_core_result_variant(_or_throw_recv_unwrapped):
							_or_throw_inst = self.type_table.variant_instances.get(_or_throw_recv_unwrapped)
							if _or_throw_inst is not None and len(_or_throw_inst.type_args) >= 2:
								_or_throw_e_ty = _or_throw_inst.type_args[1]
								_or_throw_e_def = self.type_table.get(_or_throw_e_ty)
								_or_throw_concrete = _or_throw_e_def.kind not in (TypeKind.TYPEVAR, TypeKind.UNKNOWN)
								if _or_throw_concrete:
									_or_throw_mod = getattr(_or_throw_e_def, "module_id", None)
									_or_throw_name = getattr(_or_throw_e_def, "name", None)
									_or_throw_fqn = f"{_or_throw_mod}:{_or_throw_name}" if (_or_throw_mod and _or_throw_name) else None
									_or_throw_kinds = getattr(self.type_table, "exception_kinds", {}) or {}
									if _or_throw_fqn is None or _or_throw_kinds.get(_or_throw_fqn) != "error":
										_pretty_e = self._pretty_type_name(_or_throw_e_ty, current_module=current_module_name)
										diagnostics.append(
											_tc_diag(
												message=(
													f"`or_throw()` requires the Err type of "
													f"`Result<T, E>` to be a `pub error` type "
													f"(got `{_pretty_e}`); Slice 5 spec §3.2"
												),
												severity="error",
												code="E_OR_THROW_NOT_ERROR_TYPE",
												span=getattr(expr, "loc", Span()),
											)
										)
										return record_expr(expr, self._unknown)
				preseed = preseed_type_params or {}
				call_ctx = make_call_ctx(type_table=self.type_table, diagnostics=diagnostics, current_module_name=current_module_name, current_module=current_module, default_package=default_package, module_packages=module_packages, type_param_map=type_param_map, preseed_type_params=preseed, type_param_names=type_param_names, current_fn_id=fn_id, int_ty=self._int, uint_ty=self._uint, uint64_ty=self._uint64, byte_ty=self.type_table.ensure_byte(), bool_ty=self._bool, float_ty=self._float, string_ty=self._string, void_ty=self._void, error_ty=self._error, unknown_ty=self._unknown, signatures_by_id=signatures_by_id, callable_registry=callable_registry, trait_index=trait_index, trait_impl_index=trait_impl_index, impl_index=impl_index, visible_modules=visible_modules, visible_trait_world=visible_trait_world, global_trait_world=global_trait_world, trait_scope_by_module=trait_scope_by_module, require_env_local=require_env_local, fn_require_assumed=fn_require_assumed, binding_mutable=binding_mutable, binding_id_by_name={name: bid for bid, name in binding_names.items()}, traits_in_scope=_traits_in_scope, trait_key_for_id=trait_key_for_id, tc_diag=_tc_diag, type_expr=type_expr, optional_variant_type=self._optional_variant_type, unwrap_ref_type=_unwrap_ref_type, struct_base_and_args=_struct_base_and_args, receiver_place=_receiver_place, receiver_can_mut_borrow=_receiver_can_mut_borrow, receiver_compat=_receiver_compat, receiver_preference=_receiver_preference, args_match_params=_args_match_params, coerce_args_for_params=_coerce_args_for_params, can_ref_to_value_coerce=_can_ref_to_value_coerce, ref_to_value_coerce_applies=_ref_to_value_coerce_applies, rewrite_ref_to_value=_rewrite_ref_to_value, find_thunk_spec_by_id=self.find_thunk_spec_by_id, fnptr_consts_by_node_id=fnptr_consts_by_node_id, infer_receiver_arg_type=_infer_receiver_arg_type, instantiate_sig_with_subst=_instantiate_sig_with_subst, apply_autoborrow_args=_apply_autoborrow_args, label_typeid=_label_typeid, trait_label=_trait_label, require_for_fn=_require_for_fn, extract_conjunctive_facts=_extract_conjunctive_facts, subject_name=_subject_name, normalize_type_key=_normalize_type_key, collect_trait_subjects=_collect_trait_subjects, require_failure=_require_failure, format_failure_message=_format_failure_message, failure_code=_failure_code, requirement_notes=_requirement_notes, pick_best_failure=_pick_best_failure, param_scope_map=_param_scope_map, candidate_key_for_decl=_candidate_key_for_decl, visibility_note=_visibility_note, intrinsic_method_fn_id=_intrinsic_method_fn_id, instantiate_sig=_instantiate_sig, self_mode_from_sig=_self_mode_from_sig, match_impl_type_args=_match_impl_type_args, fixed_width_allowed=_fixed_width_allowed, reject_zst_array=_reject_zst_array, pretty_type_name=self._pretty_type_name, format_ctor_signature_list=self._format_ctor_signature_list, enforce_struct_requires=_enforce_struct_requires, ensure_field_visible=_ensure_field_visible, visible_modules_for_free_call=_visible_modules_for_free_call, module_ids_by_name=module_ids_by_name, visibility_provenance=visibility_provenance, infer=_infer, format_infer_failure=_format_infer_failure, lambda_can_throw=_lambda_can_throw, record_call_resolution=record_call_resolution, record_iface_coercion=record_iface_coercion, record_ptr_to_ref_coercion=record_ptr_to_ref_coercion, iface_assignable=iface_assignable, record_instantiation=record_instantiation, alloc_callsite_id=_alloc_callsite_id, alloc_node_id=_assign_node_id, allow_unsafe=unsafe_allowed_module, unsafe_context=unsafe_context, allow_unsafe_without_block=allow_unsafe_without_block_local, allow_rawbuffer=self._is_toolchain_trusted_module(current_module_name), typed_catch_binder_ids=frozenset(self._typed_catch_binders), begin_state_txn=_begin_defer_probe_txn, fnptr_const_for_binding=_fnptr_const_for_binding, binding_unknown_cause=_binding_has_unknown_cause, mark_node_unknown_cause=_mark_node_unknown_cause, expr_unknown_is_caused=_expr_unknown_is_caused)
				method_ctx = make_method_ctx(call_ctx, diagnostics=diagnostics, traits_in_scope=_traits_in_scope, trait_key=None)
				method_res = resolve_method_call(method_ctx, expr, expected_type=expected_type)
				if method_res.call_info is None and method_res.resolution is not None and getattr(method_res.resolution, "decl", None) is not None:
					decl = method_res.resolution.decl
					fn_id_local = getattr(decl, "fn_id", None)
					if fn_id_local is not None:
						sig_for_throw = signatures_by_id.get(fn_id_local) if signatures_by_id is not None else None
						fallback_param_types = tuple(decl.signature.param_types) if decl.signature is not None else tuple()
						fallback_ret = decl.signature.result_type if decl.signature is not None else self._unknown
						if sig_for_throw is not None:
							if sig_for_throw.param_type_ids:
								fallback_param_types = tuple(sig_for_throw.param_type_ids)
							if sig_for_throw.return_type_id is not None:
								fallback_ret = sig_for_throw.return_type_id
						fallback_can_throw = bool(getattr(sig_for_throw, "declared_can_throw", False)) if sig_for_throw is not None else False
						fallback_terminal = bool(getattr(sig_for_throw, "declared_terminal_throws", False)) if sig_for_throw is not None else False
						method_res = MethodCallResult(
							method_res.return_type,
							CallInfo(
								target=CallTarget.direct(fn_id_local),
								sig=CallSig(
									param_types=fallback_param_types,
									user_ret_type=fallback_ret,
									can_throw=fallback_can_throw,
									includes_callee=False,
									declared_terminal_throws=fallback_terminal,
								),
							),
							method_res.resolution,
						)
				if (
					method_res.call_info is not None
					and method_res.resolution is not None
					and getattr(method_res.resolution, "decl", None) is not None
				):
					decl = method_res.resolution.decl
					fn_id_local = getattr(decl, "fn_id", None)
					if fn_id_local is not None and method_res.call_info.target.kind is CallTargetKind.INDIRECT:
						method_res = MethodCallResult(
							method_res.return_type,
							CallInfo(
								target=CallTarget.direct(fn_id_local),
								sig=CallSig(
									param_types=method_res.call_info.sig.param_types,
									user_ret_type=method_res.call_info.sig.user_ret_type,
									can_throw=bool(method_res.call_info.sig.can_throw),
									includes_callee=method_res.call_info.sig.includes_callee,
									declared_terminal_throws=method_res.call_info.sig.declared_terminal_throws,
								),
							),
							method_res.resolution,
						)
				# Arc runtime boundary (Stage 2) — method-resolution
				# intrinsic target rewrite.
				#
				# When the resolved method is `@intrinsic` with
				# `sig.intrinsic_kind` set (Arc.clone / Arc.get /
				# Arc::Destructible::destroy / Arc.as_interface),
				# the DIRECT target points at a bodyless template.
				# Rewriting to INTRINSIC lets
				# `_lower_method_call_with_info` redirect to the
				# `_arc_*_impl<T>` helper (concrete T, Stage 2) or
				# the fat-handle lowering (Stage 3).
				#
				# Must stay in sync with every `call_info_by_callsite_id`
				# override site — see `_write_call_info_respecting_intrinsic`.
				if (
					method_res.call_info is not None
					and method_res.resolution is not None
					and getattr(method_res.resolution, "decl", None) is not None
					and method_res.call_info.target.kind is CallTargetKind.DIRECT
				):
					_arc_decl = method_res.resolution.decl
					_arc_fn_id = getattr(_arc_decl, "fn_id", None)
					_arc_sig = signatures_by_id.get(_arc_fn_id) if _arc_fn_id is not None and signatures_by_id is not None else None
					if _arc_sig is not None and bool(getattr(_arc_sig, "is_intrinsic", False)):
						_arc_intrinsic_kind = getattr(_arc_sig, "intrinsic_kind", None)
						if _arc_intrinsic_kind is IntrinsicKind.ARC_AS_INTERFACE and not _check_arc_as_interface(expr, method_res.return_type):
							return record_expr(expr, self._unknown)
						if _arc_intrinsic_kind is not None:
							method_res = MethodCallResult(
								method_res.return_type,
								CallInfo(
									target=CallTarget.intrinsic(_arc_intrinsic_kind),
									sig=method_res.call_info.sig,
								),
								method_res.resolution,
							)
				if method_res.call_info is not None:
					if method_res.resolution is not None and getattr(method_res.resolution, "decl", None) is not None:
						decl_self_mode = getattr(method_res.resolution.decl, "self_mode", None)
						autoborrow_mode = getattr(method_res.resolution, "receiver_autoborrow", None)
						# Reject value-self method call on a non-Copy receiver
						# that reads through a borrow at any level of its
						# projection chain — covers both the inline-chain
						# form `w.get().handle.consume()` and the
						# lowering-equivalent named-intermediate form
						# `val r = w.get(); r.handle.consume();` (where
						# `r: &Inner`).  Both shapes would have to move
						# `Handle` out of a location read through a borrow
						# to satisfy ownership of `self: Handle`, which is
						# not legal — but pre-0.31.88 the compiler silently
						# accepted them and emitted an implicit move plus
						# drop-flag rescue (sound at runtime but left the
						# borrowed source partially-moved with no user
						# signal).
						#
						# Detection: reuse `_expr_reads_through_ref_projection`
						# (the same helper the HField/HIndex value-copy
						# gates use, defined below) — it walks
						# HField/HIndex/HPlaceExpr chains and returns True
						# if any subject types as `&T`.  Excludes:
						#   * direct rvalue calls — receiver IS an owned
						#     rvalue, not a projection through a borrow
						#   * explicit `move <expr>` — user is signalling
						#     intent; ownership checker validates the move
						#   * receivers whose type the checker has already
						#     classified as Copy (bitwise copy is fine)
						if (
							decl_self_mode is SelfMode.SELF_BY_VALUE
							and not isinstance(expr.receiver, (H.HCall, H.HMethodCall, H.HInvoke))
							and not isinstance(expr.receiver, getattr(H, "HMove", ()))
							and _expr_reads_through_ref_projection(expr.receiver)
						):
							_recv_ty_check = type_expr(expr.receiver, used_as_value=False)
							if _recv_ty_check is not None and self.type_table.copy_status(_recv_ty_check) is not True:
								_pretty_recv = self._pretty_type_name(_recv_ty_check, current_module=current_module_name)
								diagnostics.append(
									_tc_diag(
										message=(
											f"cannot consume non-Copy value of type '{_pretty_recv}' "
											f"through a borrowed projection: the method receiver "
											f"would move out of a location read through a borrow. "
											f"Refactor the method to take `self: &{_pretty_recv}` "
											f"(borrow), clone the value explicitly before calling, "
											f"or arrange for the source to be owned (move it in, "
											f"or use an owned-returning helper)."
										),
										code="E_CONSUME_THROUGH_BORROWED_PROJECTION",
										severity="error",
										phase="typecheck",
										span=getattr(expr.receiver, "loc", getattr(expr, "loc", Span())),
									)
								)
						if decl_self_mode is SelfMode.SELF_BY_REF and autoborrow_mode is None:
							recv_place = place_expr_from_lvalue_expr(expr.receiver)
							# Allow rvalue ref-returning calls as
							# receivers when no auto-borrow is needed —
							# the call already produced a `&T` value
							# that matches `&self: &T` directly; nothing
							# is being borrowed at the call site.
							# Symmetric to the auto-borrow path below
							# (lines ~8505) which permits HCall /
							# HMethodCall / HInvoke rvalues for the
							# shared receiver shape.
							allow_rvalue_receiver = _ultimate_base_is_rvalue_call(expr.receiver)
							if recv_place is None and not allow_rvalue_receiver and not isinstance(expr.receiver, H.HBorrow):
								diagnostics.append(
									_tc_diag(
										message="borrow requires an addressable place; bind to a local first",
										severity="error",
										phase="typecheck",
										span=getattr(expr.receiver, "loc", getattr(expr, "loc", Span())),
									)
								)
					if method_res.resolution is not None and getattr(method_res.resolution, "receiver_autoborrow", None) is not None:
						receiver_mode = method_res.resolution.receiver_autoborrow
						is_mut = receiver_mode is SelfMode.SELF_BY_REF_MUT
						if not is_mut:
							recv_place_expr = place_expr_from_lvalue_expr(expr.receiver)
							allow_rvalue_receiver = _ultimate_base_is_rvalue_call(expr.receiver)
							if recv_place_expr is None and not allow_rvalue_receiver and not isinstance(expr.receiver, H.HBorrow):
								diagnostics.append(
									_tc_diag(
										message="borrow requires an addressable place; bind to a local first",
										severity="error",
										phase="typecheck",
										span=getattr(expr.receiver, "loc", getattr(expr, "loc", Span())),
									)
								)
						recv_ty = type_expr(expr.receiver, used_as_value=True, defer_value_use=True)
						if recv_ty is not None:
							ref_info = _ref_param_info(recv_ty)
							if ref_info is not None:
								ref_mut, _inner = ref_info
								if not is_mut or ref_mut:
									pass
								else:
									ref_info = None
							if ref_info is not None:
								pass
							else:
								place_expr = place_expr_from_lvalue_expr(expr.receiver)
								if place_expr is None:
									if is_mut:
										diagnostics.append(
											_tc_diag(
												message="borrow requires an addressable place; bind to a local first",
												severity="error",
												phase="typecheck",
												span=getattr(expr.receiver, "loc", getattr(expr, "loc", Span())),
											)
										)
									else:
										allow_rvalue_receiver = _ultimate_base_is_rvalue_call(expr.receiver)
										if allow_rvalue_receiver:
											borrow_expr = H.HBorrow(subject=expr.receiver, is_mut=False, allow_rvalue=True)
											_assign_node_id(borrow_expr)
											expr.receiver = borrow_expr
											type_expr(borrow_expr)
										else:
											diagnostics.append(
												_tc_diag(
													message="borrow requires an addressable place; bind to a local first",
													severity="error",
													phase="typecheck",
													span=getattr(expr.receiver, "loc", getattr(expr, "loc", Span())),
												)
											)
								else:
									_assign_place_expr_ids(place_expr)
									borrow_expr = H.HBorrow(subject=place_expr, is_mut=is_mut)
									_assign_node_id(borrow_expr)
									expr.receiver = borrow_expr
									type_expr(borrow_expr)
					param_types = list(method_res.call_info.sig.param_types)
					if method_res.call_info.sig.includes_callee:
						param_types = param_types[1:]
					csid = getattr(expr, "callsite_id", None)
					fn_id_local = None
					decl_sig: FnSignature | None = None
					if method_res.resolution is not None and getattr(method_res.resolution, "decl", None) is not None:
						fn_id_local = getattr(method_res.resolution.decl, "fn_id", None)
					if fn_id_local is None and method_res.call_info is not None and method_res.call_info.target.kind is CallTargetKind.DIRECT:
						fn_id_local = method_res.call_info.target.symbol
					if fn_id_local is not None and signatures_by_id is not None:
						decl_sig = signatures_by_id.get(fn_id_local)
					if fn_id_local is not None:
						req = _require_for_fn(fn_id_local)
						if req is not None:
							local_type_params: dict[str, TypeId] = {}
							if signatures_by_id is not None and isinstance(csid, int):
								sig = signatures_by_id.get(fn_id_local)
								inst = instantiations_by_callsite_id.get(csid)
								if sig is not None and inst is not None:
									tp_names: list[str] = []
									for tp in (getattr(sig, "type_params", []) or []):
										tp_names.append(tp.name)
									for name, arg in zip(tp_names, getattr(inst, "type_args", ()) or ()):
										local_type_params[name] = arg
							if decl_sig is not None:
								recv_ty = type_expr(expr.receiver, used_as_value=True, defer_value_use=True)
								impl_target = getattr(decl_sig, "impl_target_type_id", None)
								if impl_target is not None and recv_ty is not None:
									_base_id, base_args = _struct_base_and_args(_unwrap_ref_type(recv_ty))
									for tp, arg in zip(getattr(decl_sig, "impl_type_params", []) or [], base_args):
										if tp.name not in local_type_params:
											local_type_params[tp.name] = arg
									base_def = self.type_table.get(_base_id)
									base_param_names: list[str] = []
									if base_def.kind is TypeKind.VARIANT:
										schema = self.type_table.variant_schemas.get(_base_id)
										if schema is not None:
											base_param_names = list(schema.type_params)
									elif base_def.kind is TypeKind.STRUCT:
										schema = self.type_table.struct_bases.get(_base_id)
										if schema is not None:
											base_param_names = list(schema.type_params)
									elif base_def.kind is TypeKind.INTERFACE:
										schema = self.type_table.interface_bases.get(_base_id)
										if schema is not None:
											base_param_names = list(schema.type_params)
									if base_param_names:
										for name, arg in zip(base_param_names, base_args):
											if name not in local_type_params:
												local_type_params[name] = arg
							facts = _extract_conjunctive_facts(req)
							if facts:
								for idx, arg in enumerate(expr.args):
									if idx >= len(param_types) or not isinstance(arg, H.HLambda):
										continue
									td = self.type_table.get(param_types[idx])
									sig_param_tp: TypeParamId | None = None
									if sig is not None and sig.param_type_ids:
										sig_idx = idx
										if sig.param_names and sig.param_names[0] == "self":
											sig_idx = idx + 1
										if sig_idx < len(sig.param_type_ids):
											sig_td = self.type_table.get(sig.param_type_ids[sig_idx])
											if sig_td.kind is TypeKind.TYPEVAR:
												sig_param_tp = sig_td.type_param_id
									if td.kind is TypeKind.TYPEVAR and td.type_param_id is not None:
										sig_param_tp = td.type_param_id
									for atom in facts:
										if not isinstance(atom, parser_ast.TraitIs):
											continue
										trait_name = getattr(atom.trait, "name", None)
										exp = _fn_trait_expected(trait_name) if trait_name is not None else None
										if exp is None:
											continue
										expected_arity, trait_can_throw = exp
										subj = atom.subject
										subj_name = _subject_name(subj)
										if isinstance(subj, TypeParamId):
											if sig_param_tp is None or subj != sig_param_tp:
												continue
										elif subj_name is not None:
											if sig_param_tp is None or subj_name != (type_param_names.get(sig_param_tp) or ""):
												continue
										else:
											continue
										trait_args = list(getattr(atom.trait, "args", []) or [])
										if len(trait_args) != expected_arity:
											continue
										arg_types: list[TypeId] = []
										for targ in trait_args:
											try:
												arg_types.append(resolve_opaque_type(targ, self.type_table, module_id=fn_id_local.module or current_module_name, type_params=local_type_params))
											except Exception:
												arg_types.append(self._unknown)
										if not arg_types:
											continue
										ret_ty = arg_types[-1]
										param_tys = arg_types[:-1]
										param_types[idx] = self.type_table.ensure_function(param_tys, ret_ty, can_throw=trait_can_throw)
										arg.expected_fn_inferred = True
										break
					for idx, arg in enumerate(expr.args):
						if idx < len(param_types):
							type_expr(arg, expected_type=param_types[idx], used_as_value=True, defer_value_use=True)
				if method_res.call_info is not None and method_res.resolution is not None and getattr(method_res.resolution, "decl", None) is not None:
					decl = method_res.resolution.decl
					fn_id_local = getattr(decl, "fn_id", None)
					if fn_id_local is not None and method_res.call_info.target.kind is CallTargetKind.DIRECT:
						sig_for_throw = signatures_by_id.get(fn_id_local) if signatures_by_id is not None else None
						boundary = _apply_method_boundary(expr, target_fn_id=fn_id_local, sig_for_throw=sig_for_throw, call_can_throw=method_res.call_info.sig.can_throw)
						if boundary is None:
							return record_expr(expr, self._unknown)
						wrap_id, call_can_throw = boundary
						if wrap_id != fn_id_local or call_can_throw != method_res.call_info.sig.can_throw:
							method_res = MethodCallResult(method_res.return_type, CallInfo(target=CallTarget.direct(wrap_id), sig=CallSig(param_types=method_res.call_info.sig.param_types, user_ret_type=method_res.call_info.sig.user_ret_type, can_throw=bool(call_can_throw), includes_callee=method_res.call_info.sig.includes_callee, declared_terminal_throws=method_res.call_info.sig.declared_terminal_throws)), method_res.resolution)
				if method_res.resolution is not None:
					call_resolutions[expr.node_id] = method_res.resolution
				csid = getattr(expr, "callsite_id", None)
				if method_res.call_info is not None:
					if isinstance(csid, int):
						if self.type_table is not None and self.type_table.type_provenance_enabled():
							span = getattr(expr, "loc", None)
							note = f"callsite:{getattr(expr, 'callsite_id', None)}"
							for tid in method_res.call_info.sig.param_types:
								self.type_table.record_type_provenance(
									tid,
									phase="typecheck",
									kind="call_param",
									span=span,
									note=note,
								)
							self.type_table.record_type_provenance(
								method_res.call_info.sig.user_ret_type,
								phase="typecheck",
								kind="call_ret",
								span=span,
								note=note,
							)
						csid = _record_call_info(expr, method_res.call_info)
						inst = instantiations_by_callsite_id.get(csid)
						if inst is not None:
							key = getattr(inst, "target_key", None)
							type_args = tuple(getattr(inst, "type_args", ()) or ())
							if isinstance(key, FunctionKey) and type_args:
								inst_key = build_instantiation_key(
									key,
									type_args,
									type_table=self.type_table,
									can_throw=bool(method_res.call_info.sig.can_throw),
								)
								# Arc runtime boundary: skip the
								# Direct(inst_fn_id) overwrite when
								# the template is `@intrinsic` —
								# keeps the CallInfo at
								# `CallTarget.intrinsic(...)` set
								# by the method-resolution rewrite
								# above.  Sibling to the same skip in
								# the free-function record path.
								_mth_rec_intrinsic = False
								if signatures_by_id is not None:
									for _fid2, _sig2 in signatures_by_id.items():
										if _fid2.module != key.module_path:
											continue
										if _fid2.name != key.name:
											continue
										if bool(getattr(_sig2, "is_intrinsic", False)):
											_mth_rec_intrinsic = True
										break
								if not _mth_rec_intrinsic:
									inst_name = f"{key.name}__inst__{instantiation_key_hash(inst_key)}"
									inst_fn_id = FunctionId(module=key.module_path, name=inst_name, ordinal=0)
									inst_can_throw = method_res.call_info.sig.can_throw
									if signatures_by_id is not None and method_res.resolution is not None:
										base_fn_id = getattr(method_res.resolution.decl, "fn_id", None)
										sig_for_throw = signatures_by_id.get(base_fn_id) if base_fn_id is not None else None
										if sig_for_throw is not None and sig_for_throw.declared_can_throw is not None:
											inst_can_throw = bool(sig_for_throw.declared_can_throw)
									call_info_by_callsite_id[csid] = CallInfo(
										target=CallTarget.direct(inst_fn_id),
										sig=CallSig(
											param_types=method_res.call_info.sig.param_types,
											user_ret_type=method_res.call_info.sig.user_ret_type,
											can_throw=bool(inst_can_throw),
											includes_callee=method_res.call_info.sig.includes_callee,
											declared_terminal_throws=method_res.call_info.sig.declared_terminal_throws,
										),
									)
					elif callable_registry is not None:
						diagnostics.append(_tc_diag(message="internal: missing callsite_id on method call node", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, method_res.return_type)

			if isinstance(expr, H.HField):
				# Suppress Copy checks on the element type when projecting a field
				# through array indexing (entries[i].name): the element is borrowed
				# for field access, not copied.  Scoped via try/finally to avoid
				# leaking the exemption beyond this field projection.
				_field_suppress_id = None
				if isinstance(expr.subject, H.HIndex):
					_idx_subj_ty_hint = None
					_idx_subj = expr.subject.subject
					if hasattr(_idx_subj, "node_id") and _idx_subj.node_id in expr_types:
						_idx_subj_ty_hint = expr_types[_idx_subj.node_id]
					else:
						_idx_subj_ty_hint = type_expr(_idx_subj, used_as_value=True, defer_value_use=True)
					if _idx_subj_ty_hint is not None:
						_arr_def = self.type_table.get(_idx_subj_ty_hint)
						if _arr_def.kind is TypeKind.REF and _arr_def.param_types:
							_arr_def = self.type_table.get(_arr_def.param_types[0])
						if _arr_def.kind is TypeKind.ARRAY and _arr_def.param_types:
							_field_suppress_id = _arr_def.param_types[0]
							_suppress_copy_type_ids.add(_field_suppress_id)
				try:
					# Projection base is a VALUE position: an rvalue (match/ternary/call)
					# subject types to its result, not Void.  Use accounting deferred.
					sub_ty = type_expr(expr.subject, used_as_value=True, defer_value_use=True)
				finally:
					if _field_suppress_id is not None:
						_suppress_copy_type_ids.discard(_field_suppress_id)
				inner_ty = sub_ty
				inner_def = self.type_table.get(inner_ty)
				subject_is_ref = False
				if inner_def.kind is TypeKind.REF and inner_def.param_types:
					subject_is_ref = True
					inner_ty = inner_def.param_types[0]
					inner_def = self.type_table.get(inner_ty)
				expr.computed = inner_def.kind in (TypeKind.ARRAY, TypeKind.ERROR) or inner_ty == self._string
				if inner_def.kind is TypeKind.STRUCT:
					info = _resolve_struct_field_type(inner_ty, expr.name)
					if info is not None:
						_, field_ty = info
						if not _ensure_field_visible(inner_ty, expr.name, getattr(expr, "loc", Span())):
							return record_expr(expr, self._unknown)
						if subject_is_ref or _expr_reads_through_ref_projection(expr.subject):
							_require_copy_value(field_ty, span=_best_effort_span_for_expr(expr), used_as_value=_copy_use)
						elif _copy_use:
							_require_owned_field_copy(expr, field_ty, span=_best_effort_span_for_expr(expr))
						return record_expr(expr, field_ty)
				if expr.name in ("len", "cap", "capacity", "gen"):
					# Array/String length/capacity/gen sugar returns Int.
					if inner_def.kind is TypeKind.ARRAY:
						return record_expr(expr, self._int)
					if expr.name == "len" and inner_ty == self._string:
						return record_expr(expr, self._int)
					if expr.name in ("cap", "capacity", "gen"):
						diagnostics.append(_tc_diag(message=f"{expr.name} is only supported on Array values", severity="error", span=getattr(expr, "loc", Span())))
					else:
						diagnostics.append(_tc_diag(message="len(x): unsupported argument type", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, self._unknown)
				if expr.name == "params" and inner_def.kind is TypeKind.ERROR:
					# Slice 1 of the DV→JSON diagnostics-context migration:
					# `<error>.params` returns an `ErrorParamsView` whose
					# `encode_compact()` method yields the canonical params
					# JSON document.  Construction is HIR→MIR-handled (see
					# field-access lowering); user code does not construct
					# the view directly.
					epv_ty = self.type_table.get_nominal(kind=TypeKind.STRUCT, module_id="std.core", name="ErrorParamsView")
					if epv_ty is None:
						raise AssertionError("std.core:ErrorParamsView not found in type table (compiler invariant)")
					return record_expr(expr, epv_ty)
				if expr.name == "context" and inner_def.kind is TypeKind.ERROR:
					# Slice 2: `<error>.context` returns an `ErrorContextView`
					# whose `encode_compact()` method yields the canonical
					# context JSON array.  Same compiler-handled construction
					# pattern as params.
					ecv_ty = self.type_table.get_nominal(kind=TypeKind.STRUCT, module_id="std.core", name="ErrorContextView")
					if ecv_ty is None:
						raise AssertionError("std.core:ErrorContextView not found in type table (compiler invariant)")
					return record_expr(expr, ecv_ty)
				if expr.name == "attrs":
					diagnostics.append(
						_tc_diag(
							message='attrs must be indexed: use error.attrs["key"]',
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if expr.name == "captures":
					diagnostics.append(
						_tc_diag(
							message='captures must be indexed: use error.captures["frame"]["key"]',
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				# Struct fields: `x.field`
				if inner_def.kind is TypeKind.STRUCT:
					if not _ensure_field_visible(inner_ty, expr.name, getattr(expr, "loc", Span())):
						return record_expr(expr, self._unknown)
					info = _resolve_struct_field_type(inner_ty, expr.name)
					if info is None:
						diagnostics.append(
							_tc_diag(
								message=f"unknown field '{expr.name}' on struct '{inner_def.name}'",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					_, field_ty = info
					if subject_is_ref or _expr_reads_through_ref_projection(expr.subject):
						_require_copy_value(field_ty, span=_best_effort_span_for_expr(expr), used_as_value=_copy_use)
					return record_expr(expr, field_ty)
				# Slice 5 (slice 3 of impl): typed catch binder field projection.
				# When the receiver is a typed catch binder (registered in
				# `self._typed_catch_binders` by the catch arm) and inner_def
				# is Error, route the field access via the matched event's
				# schema:
				#   * declared field name → typed projection from envelope
				#     params (type read from the Path-A co-registered struct)
				#   * unknown field → real diagnostic, not Unknown
				# In this direct-HField path the binder remains storage-
				# typed Error with no separate native struct local; each
				# read decodes from the envelope JSON per access.  Per
				# K's clarified model (spec §24): there is no native
				# exception object after throw -- the binder IS the
				# envelope plus typed schema projection.
				#
				# NOTE (2026-05-17, sgw #2 fix): the BORROW path
				# (`&e.field` via HPlaceExpr walker ~9170+) DOES
				# materialize a parallel native struct local so the
				# field can be addressable; see
				# `_get_or_materialize_typed_catch_storage` in
				# hir_to_mir.py.  That model is gated to
				# scalars-only schemas; mixed schemas reject with
				# E_TYPED_CATCH_BORROW_MIXED_SCHEMA.  HField direct-
				# read here is unchanged -- still per-access decode,
				# so it works for mixed schemas too.  Future
				# convergence onto the storage model (single decode
				# at first projection, both reads and borrows
				# project from the same struct local) is a follow-
				# up that requires extending the storage to handle
				# non-scalar fields.
				if inner_def.kind is TypeKind.ERROR:
					bid = expr.subject.binding_id if isinstance(expr.subject, H.HVar) else None
					if bid is not None and bid in self._typed_catch_binders:
						event_fqn = self._typed_catch_binders[bid]
						struct_id = None
						if ":" in event_fqn:
							mod_id, type_name = event_fqn.split(":", 1)
							struct_id = self.type_table.get_nominal(
								kind=TypeKind.STRUCT,
								module_id=mod_id,
								name=type_name,
							)
						if struct_id is not None:
							field_info = _resolve_struct_field_type(struct_id, expr.name)
							if field_info is not None:
								_, field_ty = field_info
								# Slice 3 first-pass scope cut: only scalar
								# field types (Int/Uint/Bool/Float/String) can
								# be typed-projected this slice.  Anything
								# else MUST be rejected at type-check rather
								# than annotated and let through to a
								# fall-through-to-garbage lowering.  K's
								# blocker (2026-05-04): "the checker must
								# reject unsupported typed-catch field
								# projections with a real diagnostic instead
								# of accepting them and letting lowering fall
								# through".
								supported_scalars = (
									self._int,
									self._uint,
									self._bool,
									self._float,
									self._string,
								)
								if field_ty not in supported_scalars:
									pretty = self._pretty_type_name(field_ty, current_module=current_module_name)
									diagnostics.append(
										_tc_diag(
											message=(
												f"typed catch projection for field '{expr.name}' "
												f"of `pub error` type '{event_fqn}' is unsupported "
												f"in this release (field type '{pretty}' is not one "
												f"of the supported scalars: Int / Uint / Bool / "
												f"Float / String).  Collection / nested-error / "
												f"struct field projection is a follow-up"
											),
											severity="error",
											code="E_TYPED_CATCH_FIELD_UNSUPPORTED_TYPE",
											span=getattr(expr, "loc", Span()),
										)
									)
									# Do NOT annotate typed_proj_event_fqn —
									# the lowering would otherwise return
									# None and silently fall through.
									return record_expr(expr, self._unknown)
								# Annotate so HIR→MIR lowering knows to emit
								# a compiler-owned typed projection from the
								# envelope's params JSON (compile-only proof
								# is not enough — see spec §24).
								expr.typed_proj_event_fqn = event_fqn
								return record_expr(expr, field_ty)
						# Field is NOT a declared schema field and was not
						# matched by the earlier Error envelope branches
						# (params/context/attrs/captures).  Reject with a
						# real diagnostic rather than falling through to
						# the permissive Unknown sentinel.
						diagnostics.append(
							_tc_diag(
								message=(
									f"field '{expr.name}' is not declared on `pub error` "
									f"type '{event_fqn}' and is not an Error envelope "
									f"method/field"
								),
								severity="error",
								code="E_TYPED_CATCH_FIELD_NOT_IN_SCHEMA",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					# Slice 3 alias guard (K, 2026-05-04): an Error value
					# that is NOT a typed catch binder (e.g. an alias like
					# `val ref = e; ref.offset`) used to fall through to
					# the permissive Unknown sentinel and silently compile
					# with wrong runtime behavior.  Reject with a diagnostic
					# so aliased uses fail clearly rather than lowering to
					# garbage.  The binder itself (`e.field`) remains the
					# only supported shape for typed-catch field projection
					# in this slice; aliasing is deferred follow-up.
					diagnostics.append(
						_tc_diag(
							message=(
								f"unknown field '{expr.name}' on Error value.  "
								f"Typed catch field projection is only supported on "
								f"the immediate catch binder in this release; aliases "
								f"(`val ref = e; ref.{expr.name}`) are deferred — "
								f"access the field directly on the catch binder"
							),
							severity="error",
							code="E_UNKNOWN_FIELD_ON_ERROR",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				return record_expr(expr, self._unknown)

			if hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
				cur = type_expr(expr.base, used_as_value=False)
				# A bare capture place (assignment or reborrow) addresses the
				# owner's storage. A projected place starts at the reference,
				# so a written * consumes exactly one reference level.
				if not expr.projections and isinstance(expr.base, H.HVar) and _explicit_capture_kind(expr.base.binding_id) in ("ref", "ref_mut"):
					cur = binding_types.get(expr.base.binding_id, cur)
				for proj in expr.projections:
					if isinstance(proj, H.HPlaceDeref):
						if cur is None:
							return record_expr(expr, self._unknown)
						inner = _deref_inner_type(cur, span=getattr(expr, "loc", Span()))
						if inner is None:
							return record_expr(expr, self._unknown)
						cur = inner
					elif isinstance(proj, H.HPlaceField):
						if cur is None:
							return record_expr(expr, self._unknown)
						td = self.type_table.get(cur)
						if td.kind is TypeKind.REF and td.param_types:
							cur = td.param_types[0]
							td = self.type_table.get(cur)
						if proj.name == "params" and td.kind is TypeKind.ERROR:
							# Slice 1 of the DV→JSON diagnostics-context migration:
							# `<error>.params` projects to `core.ErrorParamsView`.
							# Mirrors the HField special-case at type_checker.py
							# `if expr.name == "params" and inner_def.kind is
							# TypeKind.ERROR:`.  Reachable when the error binder
							# comes through HPlaceExpr (catch binders).
							epv_ty = self.type_table.get_nominal(kind=TypeKind.STRUCT, module_id="std.core", name="ErrorParamsView")
							if epv_ty is None:
								raise AssertionError("std.core:ErrorParamsView not found in type table (compiler invariant)")
							cur = epv_ty
							continue
						if proj.name == "context" and td.kind is TypeKind.ERROR:
							# Slice 2: `<error>.context` projects to
							# `core.ErrorContextView`.  Mirror of params.
							ecv_ty = self.type_table.get_nominal(kind=TypeKind.STRUCT, module_id="std.core", name="ErrorContextView")
							if ecv_ty is None:
								raise AssertionError("std.core:ErrorContextView not found in type table (compiler invariant)")
							cur = ecv_ty
							continue
						# Typed catch binder field projection -- parallel to
						# the HField fast-path at lines ~9020-9100.  Reached
						# when the base is a typed catch binder and we're
						# projecting a declared schema field through
						# HPlaceExpr (e.g. inside a borrow `&e.tag`).
						# Without this branch, the borrow case fell through
						# to the `not STRUCT` check below and emitted
						# `E-AUTO-69eb9f81` (sgw 2026-05-17 #2).
						#
						# Annotates the OUTER HPlaceExpr with
						# `typed_proj_event_fqn` so HIR->MIR lowering
						# routes via the materialized typed-catch-binder
						# struct local rather than the legacy per-access
						# JSON decode.  Single-projection only (scalar
						# field at the leaf); chained projections through
						# a scalar field would have failed the
						# supported-scalars check anyway.
						if td.kind is TypeKind.ERROR:
							base_bid = expr.base.binding_id if isinstance(expr.base, H.HVar) else None
							if (
								base_bid is not None
								and base_bid in self._typed_catch_binders
								and len(expr.projections) == 1
							):
								event_fqn = self._typed_catch_binders[base_bid]
								tcb_struct_id = None
								if ":" in event_fqn:
									tcb_mod_id, tcb_type_name = event_fqn.split(":", 1)
									tcb_struct_id = self.type_table.get_nominal(
										kind=TypeKind.STRUCT,
										module_id=tcb_mod_id,
										name=tcb_type_name,
									)
								if tcb_struct_id is not None:
									tcb_field_info = _resolve_struct_field_type(tcb_struct_id, proj.name)
									if tcb_field_info is not None:
										_, tcb_field_ty = tcb_field_info
										tcb_supported = (
											self._int,
											self._uint,
											self._bool,
											self._float,
											self._string,
										)
										if tcb_field_ty in tcb_supported:
											# Mixed-schema check.  The borrow
											# path materializes a parallel
											# struct storage local for the
											# whole `pub error` schema (not
											# just the borrowed field), and
											# registers the storage for scope
											# cleanup.  If ANY field on the
											# schema is non-scalar (nested
											# error, struct, variant, array,
											# optional, etc.), the materializer
											# would have to either decode it
											# (no helper exists today) or
											# zero-init it.  Zero-initialized
											# non-scalar slots that later flow
											# into the scope drop would invoke
											# the field type's destructor on
											# garbage memory -- silently UB.
											#
											# Reject up-front with a clear
											# diagnostic.  Long-term fix:
											# implement full typed-payload
											# materialization (or a different
											# storage model that doesn't
											# require fully-formed sibling
											# slots).  Until then, the borrow
											# path is gated to schemas that
											# are scalars-only.  The HField
											# direct-read path is unaffected
											# -- it decodes per-access and
											# never builds a sibling struct,
											# so mixed schemas still work for
											# by-value reads.
											tcb_inst_check = self.type_table.get_struct_instance(tcb_struct_id)
											tcb_mixed_field: tuple[str, TypeId] | None = None
											if tcb_inst_check is not None and tcb_inst_check.field_types:
												tcb_names_check = list(tcb_inst_check.field_names or [])
												for _i, _ft in enumerate(tcb_inst_check.field_types):
													if _ft not in tcb_supported:
														_fname = tcb_names_check[_i] if _i < len(tcb_names_check) else f"<field {_i}>"
														tcb_mixed_field = (_fname, _ft)
														break
											if tcb_mixed_field is not None:
												_mname, _mty = tcb_mixed_field
												_mpretty = self._pretty_type_name(_mty, current_module=current_module_name)
												diagnostics.append(
													_tc_diag(
														message=(
															f"cannot borrow field '{proj.name}' of `pub error` "
															f"type '{event_fqn}': borrow materialization for "
															f"typed catch binders requires every schema field to "
															f"be a supported scalar (Int / Uint / Bool / Float / "
															f"String), but field '{_mname}' has unsupported type "
															f"'{_mpretty}'.  Workaround: use by-value reads "
															f"(`val t: String = e.{proj.name};`); the borrow path "
															f"can be re-enabled once typed-payload materialization "
															f"supports non-scalar field shapes"
														),
														severity="error",
														code="E_TYPED_CATCH_BORROW_MIXED_SCHEMA",
														span=getattr(expr, "loc", Span()),
													)
												)
												return record_expr(expr, self._unknown)
											# Annotate the HPlaceExpr so
											# HBorrow lowering (and HField
											# lowering when reached through
											# this path) knows to route
											# through the binder's typed
											# storage local.
											expr.typed_proj_event_fqn = event_fqn
											expr.typed_proj_field_name = proj.name
											cur = tcb_field_ty
											continue
										# Same diagnostic as the HField
										# path -- non-scalar typed-catch
										# projections are deferred.
										tcb_pretty = self._pretty_type_name(tcb_field_ty, current_module=current_module_name)
										diagnostics.append(
											_tc_diag(
												message=(
													f"typed catch projection for field '{proj.name}' "
													f"of `pub error` type '{event_fqn}' is unsupported "
													f"in this release (field type '{tcb_pretty}' is not "
													f"one of the supported scalars: Int / Uint / Bool / "
													f"Float / String).  Collection / nested-error / "
													f"struct field projection is a follow-up"
												),
												severity="error",
												code="E_TYPED_CATCH_FIELD_UNSUPPORTED_TYPE",
												span=getattr(expr, "loc", Span()),
											)
										)
										return record_expr(expr, self._unknown)
						if td.kind is not TypeKind.STRUCT:
							diagnostics.append(_tc_diag(message="field access requires a struct value", severity="error", span=getattr(expr, "loc", Span())))
							return record_expr(expr, self._unknown)
						if not _ensure_field_visible(cur, proj.name, getattr(expr, "loc", Span())):
							return record_expr(expr, self._unknown)
						info = _resolve_struct_field_type(cur, proj.name)
						if info is None:
							diagnostics.append(_tc_diag(message=f"unknown field '{proj.name}' on struct '{td.name}'", severity="error", span=getattr(expr, "loc", Span())))
							return record_expr(expr, self._unknown)
						_, cur = info
					elif isinstance(proj, H.HPlaceIndex):
						if cur is None:
							return record_expr(expr, self._unknown)
						idx_ty = type_expr(proj.index)
						if not _require_int_index_type(idx_ty, span=getattr(proj.index, "loc", Span())):
							return record_expr(expr, self._unknown)
						elem_ty = _array_element_type(cur, span=_best_effort_span_for_expr(expr))
						if elem_ty is None:
							return record_expr(expr, self._unknown)
						cur = elem_ty
				if cur is None:
					return record_expr(expr, self._unknown)
				_require_copy_value(cur, span=_best_effort_span_for_expr(expr), used_as_value=_copy_use)
				return record_expr(expr, cur)

			if isinstance(expr, H.HIndex):
				# Slice 7c-3 (ABI 14, 2026-05-06): the legacy
				# `Error.captures["frame"]["key"]` user-source path is
				# rejected upstream with `E_EXC_CAPTURES_REMOVED` and the
				# match here exists only to attach diagnostics (key-type
				# checks, "captures only on Error" guard).  The fall-through
				# return type is `Unknown` because compilation has already
				# failed; users now use `e.context.encode_compact()` for
				# canonical context JSON.
				if (
					isinstance(expr.subject, H.HIndex)
					and (
						(
							isinstance(expr.subject.subject, H.HField)
							and expr.subject.subject.name == "captures"
						)
						or (
							hasattr(H, "HPlaceExpr")
							and isinstance(expr.subject.subject, getattr(H, "HPlaceExpr"))
							and len(expr.subject.subject.projections) == 1
							and isinstance(expr.subject.subject.projections[0], H.HPlaceField)
							and expr.subject.subject.projections[0].name == "captures"
						)
					)
				):
					if isinstance(expr.subject.subject, H.HField):
						err_base = expr.subject.subject.subject
					else:
						err_base = expr.subject.subject.base
					sub_ty = type_expr(err_base, used_as_value=False)
					frame_ty = type_expr(expr.subject.index)
					key_ty = type_expr(expr.index)
					sub_def = self.type_table.get(sub_ty)
					if sub_def.kind is TypeKind.REF and sub_def.param_types:
						sub_ty = sub_def.param_types[0]
						sub_def = self.type_table.get(sub_ty)
					if sub_def.kind is not TypeKind.ERROR:
						diagnostics.append(
							_tc_diag(
								message="captures access is only supported on Error values",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					_is_stdlib_caller = isinstance(current_module_name, str) and (
						current_module_name.startswith("std.") or current_module_name == "lang.thread"
					)
					if not _is_stdlib_caller:
						diagnostics.append(
							_tc_diag(
								message=(
									"`Error.captures[...]` is removed in 0.31.62; "
									"user code may not access the DV-typed captures view "
									"— use `e.context.encode_compact()` for canonical JSON"
								),
								severity="error",
								span=getattr(expr, "loc", Span()),
								code="E_EXC_CAPTURES_REMOVED",
							)
						)
					if self.type_table.get(frame_ty).name != "String":
						diagnostics.append(
							_tc_diag(
								message="Error.captures expects a String frame key",
								severity="error",
								span=getattr(expr.subject.index, "loc", Span()),
							)
						)
					if self.type_table.get(key_ty).name != "String":
						diagnostics.append(
							_tc_diag(
								message="Error.captures expects a String local key",
								severity="error",
								span=getattr(expr.index, "loc", Span()),
							)
						)
					return record_expr(expr, self._unknown)
				if isinstance(expr.subject, H.HField) and expr.subject.name == "captures":
					diagnostics.append(
						_tc_diag(
							message='captures frame must be indexed by key: use error.captures["frame"]["key"]',
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if (
					hasattr(H, "HPlaceExpr")
					and isinstance(expr.subject, getattr(H, "HPlaceExpr"))
					and len(expr.subject.projections) == 1
					and isinstance(expr.subject.projections[0], H.HPlaceField)
					and expr.subject.projections[0].name == "captures"
				):
					diagnostics.append(
						_tc_diag(
							message='captures frame must be indexed by key: use error.captures["frame"]["key"]',
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				# Slice 7c-3 (ABI 14, 2026-05-06): the legacy
				# `Error.attrs["key"]` user-source path is rejected
				# upstream with `E_EXC_ATTRS_REMOVED`; the match here only
				# attaches diagnostics (key-type check, "attrs only on
				# Error" guard) and returns `Unknown` after compilation
				# has already failed.  Users now use
				# `e.params.get(k).as_*()` to project params.
				if isinstance(expr.subject, H.HField) and expr.subject.name == "attrs":
					sub_ty = type_expr(expr.subject.subject, used_as_value=False)
					key_ty = type_expr(expr.index)
					sub_def = self.type_table.get(sub_ty)
					if sub_def.kind is TypeKind.REF and sub_def.param_types:
						sub_ty = sub_def.param_types[0]
						sub_def = self.type_table.get(sub_ty)
					if sub_def.kind is not TypeKind.ERROR:
						diagnostics.append(
							_tc_diag(
								message="attrs access is only supported on Error values",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					_is_stdlib_caller = isinstance(current_module_name, str) and (
						current_module_name.startswith("std.") or current_module_name == "lang.thread"
					)
					if not _is_stdlib_caller:
						diagnostics.append(
							_tc_diag(
								message=(
									"`Error.attrs[...]` is removed in 0.31.62; "
									"user code may not access the DV-typed attrs view "
									"— use `e.params.get(k)` (typed cursor) for params"
								),
								severity="error",
								span=getattr(expr, "loc", Span()),
								code="E_EXC_ATTRS_REMOVED",
							)
						)
					if self.type_table.get(key_ty).name != "String":
						diagnostics.append(
							_tc_diag(
								message="Error.attrs expects a String key",
								severity="error",
								span=getattr(expr, "loc", Span()),
								code="E-ERROR-ATTR-KEY-NOT-STRING",
							)
						)
					return record_expr(expr, self._unknown)
				if hasattr(H, "HPlaceExpr") and isinstance(expr.subject, getattr(H, "HPlaceExpr")):
					subject = expr.subject
					for idx, proj in enumerate(subject.projections):
						if isinstance(proj, H.HPlaceField) and proj.name == "captures":
							if idx + 1 >= len(subject.projections) or not isinstance(subject.projections[idx + 1], H.HPlaceIndex):
								continue
							if idx + 2 != len(subject.projections):
								continue
							frame_ty = type_expr(subject.projections[idx + 1].index)
							sub_ty = type_expr(subject.base, used_as_value=False)
							sub_def = self.type_table.get(sub_ty)
							if sub_def.kind is TypeKind.REF and sub_def.param_types:
								sub_ty = sub_def.param_types[0]
								sub_def = self.type_table.get(sub_ty)
							if sub_def.kind is not TypeKind.ERROR:
								diagnostics.append(
									_tc_diag(
										message="captures access is only supported on Error values",
										severity="error",
										span=getattr(expr, "loc", Span()),
									)
								)
								return record_expr(expr, self._unknown)
							_is_stdlib_caller = isinstance(current_module_name, str) and (
								current_module_name.startswith("std.") or current_module_name == "lang.thread"
							)
							if not _is_stdlib_caller:
								diagnostics.append(
									_tc_diag(
										message=(
											"`Error.captures[...]` is removed in 0.31.62; "
											"user code may not access the DV-typed captures view "
											"— use `e.context.encode_compact()` for canonical JSON"
										),
										severity="error",
										span=getattr(expr, "loc", Span()),
										code="E_EXC_CAPTURES_REMOVED",
									)
								)
							if self.type_table.get(frame_ty).name != "String":
								diagnostics.append(
									_tc_diag(
										message="Error.captures expects a String frame key",
										severity="error",
										span=getattr(subject.projections[idx + 1].index, "loc", Span()),
									)
								)
							key_ty = type_expr(expr.index)
							if self.type_table.get(key_ty).name != "String":
								diagnostics.append(
									_tc_diag(
										message="Error.captures expects a String local key",
										severity="error",
										span=getattr(expr.index, "loc", Span()),
									)
								)
							return record_expr(expr, self._unknown)
						if not (isinstance(proj, H.HPlaceField) and proj.name == "attrs"):
							continue
						if idx + 1 >= len(subject.projections) or not isinstance(subject.projections[idx + 1], H.HPlaceIndex):
							continue
						if idx + 2 != len(subject.projections):
							continue
						sub_ty = type_expr(subject.base, used_as_value=False)
						sub_def = self.type_table.get(sub_ty)
						if sub_def.kind is TypeKind.REF and sub_def.param_types:
							sub_ty = sub_def.param_types[0]
							sub_def = self.type_table.get(sub_ty)
						if sub_def.kind is not TypeKind.ERROR:
							diagnostics.append(
								_tc_diag(
									message="attrs access is only supported on Error values",
									severity="error",
									span=getattr(expr, "loc", Span()),
								)
							)
							return record_expr(expr, self._unknown)
						_is_stdlib_caller = isinstance(current_module_name, str) and (
							current_module_name.startswith("std.") or current_module_name == "lang.thread"
						)
						if not _is_stdlib_caller:
							diagnostics.append(
								_tc_diag(
									message=(
										"`Error.attrs[...]` is removed in 0.31.62; "
										"user code may not access the DV-typed attrs view "
										"— use `e.params.get(k)` (typed cursor) for params"
									),
									severity="error",
									span=getattr(expr, "loc", Span()),
									code="E_EXC_ATTRS_REMOVED",
								)
							)
						key_ty = type_expr(expr.index)
						if self.type_table.get(key_ty).name != "String":
							diagnostics.append(
								_tc_diag(
									message="Error.attrs expects a String key",
									severity="error",
									span=getattr(expr.index, "loc", Span()),
									code="E-ERROR-ATTR-KEY-NOT-STRING",
								)
							)
						return record_expr(expr, self._unknown)

				# Index base is a VALUE position (see HField subject above).
				sub_ty = type_expr(expr.subject, used_as_value=True, defer_value_use=True)
				idx_ty = type_expr(expr.index)
				if not _require_int_index_type(idx_ty, span=getattr(expr.index, "loc", getattr(expr, "loc", Span()))):
					return record_expr(expr, self._unknown)
				elem_ty = _array_element_type(sub_ty, span=_best_effort_span_for_expr(expr))
				if elem_ty is None:
					return record_expr(expr, self._unknown)
				# Copy check for array element access is deferred to MIR lowering,
				# which can distinguish field projection (borrow) from value use (copy).
				# Standalone non-Copy element reads are still caught by the MIR lowering
				# NotImplementedError for non-Copy array index access.
				return record_expr(expr, elem_ty)

			# Slice 7c-3 (ABI 14, 2026-05-06): the user-source
			# `e.attrs(...)` call form is rejected here; the legacy
			# attrs surface is fully retired (see
			# `E_EXC_ATTRS_REMOVED` for the indexed `e.attrs[...]`
			# form).  Throw-side params are now owned by
			# `core.Diagnostic.to_json_text(&E)` + `ExcSetParamsJson`.
			if isinstance(expr, H.HCall) and isinstance(expr.fn, H.HField) and expr.fn.name == "attrs":
				diagnostics.append(
					_tc_diag(
						message=(
							"`Error.attrs(...)` is removed in 0.31.62; throw-side "
							"params projection is owned by `core.Diagnostic for E` — "
							"declare `pub error E { ... }` (auto-synthesized) or "
							"`implement core.Diagnostic for E { fn to_json_text(self) -> String { ... } }`"
						),
						severity="error",
						span=getattr(expr, "loc", Span()),
						code="E_EXC_ATTRS_REMOVED",
					)
				)
				return record_expr(expr, self._unknown)

			# Unary/binary ops (MVP).
			if isinstance(expr, H.HUnary):
				sub_ty = type_expr(expr.expr, used_as_value=(expr.op is not H.UnaryOp.DEREF))
				if expr.op is H.UnaryOp.NEG:
					if sub_ty in (self._uint, self._uint64):
						_ty_name = "Uint64" if sub_ty == self._uint64 else "Uint"
						diagnostics.append(_tc_diag(message=f"unary negation is not supported on unsigned type {_ty_name}", code="E-NEG-UNSIGNED", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, self._unknown)
					return record_expr(expr, sub_ty if sub_ty in (self._int, self._float) else self._unknown)
				if expr.op in (H.UnaryOp.NOT,):
					return record_expr(expr, self._bool)
				if expr.op is H.UnaryOp.BIT_NOT:
					return record_expr(expr, sub_ty if sub_ty in (self._uint, self._uint64) else self._unknown)
				if expr.op is H.UnaryOp.DEREF:
					inner = _deref_inner_type(sub_ty, span=getattr(expr, "loc", Span()))
					if inner is None:
						return record_expr(expr, self._unknown)
					_require_copy_value(inner, span=getattr(expr, "loc", Span()), used_as_value=_copy_use)
					return record_expr(expr, inner)
				return record_expr(expr, self._unknown)

			if isinstance(expr, H.HBinary):
				left_expr = expr.left
				right_expr = expr.right
				if isinstance(left_expr, H.HLiteralInt) and not isinstance(right_expr, H.HLiteralInt):
					right_ty = type_expr(right_expr)
					left_ty = type_expr(left_expr, expected_type=right_ty)
				elif isinstance(right_expr, H.HLiteralInt) and not isinstance(left_expr, H.HLiteralInt):
					left_ty = type_expr(left_expr)
					right_ty = type_expr(right_expr, expected_type=left_ty)
				else:
					left_ty = type_expr(left_expr)
					right_ty = type_expr(right_expr)
				# G3: after operand type-check has resolved HVar
				# binding_id, rewrite any operand that is a bare HVar
				# referring to a Copy match-arm binder
				# (`Ref<Copy>`) as `HUnary(DEREF, HVar)`.  The HIR
				# now reflects the load explicitly; HIR→MIR lowering
				# at `_visit_expr_HUnary` (DEREF case) emits a
				# `LoadRef`.  Scoped to match-arm binders only via
				# `copy_arm_binder_ids` — `&Int` from any other
				# source is unchanged.
				def _maybe_deref_arm_binder(e: object, ty: TypeId | None) -> tuple[object, TypeId | None]:
					if not isinstance(e, H.HVar):
						return e, ty
					bid = getattr(e, "binding_id", None)
					if bid is None or bid not in copy_arm_binder_ids:
						return e, ty
					# Wrap and re-type so the new node has a recorded
					# type (Int/Uint/.../Bool, the inner Copy).
					new_e = H.HUnary(op=H.UnaryOp.DEREF, expr=e)
					_assign_node_id(new_e)
					new_ty = type_expr(new_e)
					return new_e, new_ty
				expr.left, left_ty = _maybe_deref_arm_binder(expr.left, left_ty)
				expr.right, right_ty = _maybe_deref_arm_binder(expr.right, right_ty)
				if expr.op in (H.BinaryOp.SHL, H.BinaryOp.SHR) and expr.left is not left_expr and isinstance(expr.right, H.HLiteralInt):
					# The count was typed against the binder's `&T`; type it
					# against the loaded value.
					right_ty = type_expr(expr.right, expected_type=left_ty)
				if expr.op in (H.BinaryOp.DIV, H.BinaryOp.MOD):
					_check_integer_divisor(left_ty, expr.right)
				if left_ty == self._string and right_ty == self._string:
					if expr.op is H.BinaryOp.ADD:
						return record_expr(expr, self._string)
					if expr.op in (
						H.BinaryOp.EQ,
						H.BinaryOp.NE,
						H.BinaryOp.LT,
						H.BinaryOp.LE,
						H.BinaryOp.GT,
						H.BinaryOp.GE,
					):
						return record_expr(expr, self._bool)
				if expr.op in (
					H.BinaryOp.ADD,
					H.BinaryOp.SUB,
					H.BinaryOp.MUL,
					H.BinaryOp.MOD,
				):
					# Integer arithmetic accepts Int, Uint and Uint64.
					if left_ty == self._int and right_ty == self._int:
						return record_expr(expr, self._int)
					if left_ty == self._uint and right_ty == self._uint:
						return record_expr(expr, self._uint)
					if left_ty == self._uint64 and right_ty == self._uint64:
						return record_expr(expr, self._uint64)
					if left_ty == self._float and right_ty == self._float:
						return record_expr(expr, self._float)
					if left_ty is not None and right_ty is not None and left_ty == right_ty:
						if left_ty == self._unknown:
							return record_expr(expr, self._unknown)
						if self.type_table.get(left_ty).kind is TypeKind.TYPEVAR:
							return record_expr(expr, self._unknown)
						diagnostics.append(
							_tc_diag(
								message=(
									"arithmetic operators require Int/Uint/Uint64/Float operands "
									f"(have {self._pretty_type_name(left_ty, current_module=current_module_name)})"
								),
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					if left_ty is not None and right_ty is not None and left_ty != right_ty:
						if left_ty == self._unknown or right_ty == self._unknown:
							return record_expr(expr, self._unknown)
						if self.type_table.get(left_ty).kind is TypeKind.TYPEVAR:
							return record_expr(expr, self._unknown)
						if self.type_table.get(right_ty).kind is TypeKind.TYPEVAR:
							return record_expr(expr, self._unknown)
						diagnostics.append(
							_tc_diag(
								message=(
									"arithmetic operators require matching Int/Uint/Uint64/Float operands "
									f"(have {self._pretty_type_name(left_ty, current_module=current_module_name)} "
									f"vs {self._pretty_type_name(right_ty, current_module=current_module_name)})"
								),
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
					return record_expr(expr, self._unknown)
				if expr.op in (H.BinaryOp.DIV,):
					if left_ty == self._int and right_ty == self._int:
						return record_expr(expr, self._int)
					if left_ty == self._uint and right_ty == self._uint:
						return record_expr(expr, self._uint)
					if left_ty == self._uint64 and right_ty == self._uint64:
						return record_expr(expr, self._uint64)
					if left_ty == self._float and right_ty == self._float:
						return record_expr(expr, self._float)
					if left_ty is not None and right_ty is not None and left_ty == right_ty:
						if left_ty == self._unknown:
							return record_expr(expr, self._unknown)
						if self.type_table.get(left_ty).kind is TypeKind.TYPEVAR:
							return record_expr(expr, self._unknown)
						diagnostics.append(
							_tc_diag(
								message=(
									"division requires Int/Uint/Uint64/Float operands "
									f"(have {self._pretty_type_name(left_ty, current_module=current_module_name)})"
								),
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					if left_ty is not None and right_ty is not None and left_ty != right_ty:
						if left_ty == self._unknown or right_ty == self._unknown:
							return record_expr(expr, self._unknown)
						if self.type_table.get(left_ty).kind is TypeKind.TYPEVAR:
							return record_expr(expr, self._unknown)
						if self.type_table.get(right_ty).kind is TypeKind.TYPEVAR:
							return record_expr(expr, self._unknown)
						diagnostics.append(
							_tc_diag(
								message=(
									"division requires matching Int/Uint/Uint64/Float operands "
									f"(have {self._pretty_type_name(left_ty, current_module=current_module_name)} "
									f"vs {self._pretty_type_name(right_ty, current_module=current_module_name)})"
								),
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
					return record_expr(expr, self._unknown)
				if expr.op in (
					H.BinaryOp.BIT_AND,
					H.BinaryOp.BIT_OR,
					H.BinaryOp.BIT_XOR,
					H.BinaryOp.SHL,
					H.BinaryOp.SHR,
				):
					if expr.op in (H.BinaryOp.SHL, H.BinaryOp.SHR) and left_ty == right_ty:
						_check_shift_literal_count(expr.right, left_ty)
					if left_ty == self._uint and right_ty == self._uint:
						return record_expr(expr, self._uint)
					if left_ty == self._uint64 and right_ty == self._uint64:
						return record_expr(expr, self._uint64)
					diagnostics.append(
						_tc_diag(
							message="bitwise operators require Uint or Uint64 operands",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if expr.op in (
					H.BinaryOp.EQ,
					H.BinaryOp.NE,
					H.BinaryOp.LT,
					H.BinaryOp.LE,
					H.BinaryOp.GT,
					H.BinaryOp.GE,
				):
					if left_ty is not None and right_ty is not None and left_ty != right_ty:
						if left_ty == self._unknown or right_ty == self._unknown:
							return record_expr(expr, self._bool)
						if self.type_table.get(left_ty).kind is TypeKind.TYPEVAR:
							return record_expr(expr, self._bool)
						if self.type_table.get(right_ty).kind is TypeKind.TYPEVAR:
							return record_expr(expr, self._bool)
						# Symmetric `&T == T` coercion (mirrors the
						# 0.31.68 call-arg / 0.31.75 let-init paths).
						# When exactly one operand is `&T` and the
						# other is `T` with `T` Copy or proves
						# ConstShare, deref the ref side so both
						# operands match.
						if _ref_to_value_coerce_applies(left_ty, right_ty):
							_rewritten_left = _rewrite_ref_to_value(expr.left, right_ty)
							if _rewritten_left is not None:
								expr.left = _rewritten_left
								return record_expr(expr, self._bool)
						if _ref_to_value_coerce_applies(right_ty, left_ty):
							_rewritten_right = _rewrite_ref_to_value(expr.right, left_ty)
							if _rewritten_right is not None:
								expr.right = _rewritten_right
								return record_expr(expr, self._bool)
						diagnostics.append(
							_tc_diag(
								message=(
									"comparison requires matching operand types "
									f"(have {self._pretty_type_name(left_ty, current_module=current_module_name)} "
									f"vs {self._pretty_type_name(right_ty, current_module=current_module_name)})"
								),
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					return record_expr(expr, self._bool)
				if expr.op in (H.BinaryOp.AND, H.BinaryOp.OR):
					return record_expr(expr, self._bool)
				return record_expr(expr, self._unknown)

			# Arrays/ternary.
			if isinstance(expr, H.HArrayLiteral):
				elem_types = [type_expr(e) for e in expr.elements]
				if drift_debug.enabled("array_literal_ty"):
					import sys as _sys
					if not elem_types:
						print(f"[drift:debug][array_literal_ty] array_literal node_id={expr.node_id} elem_types=[]", file=_sys.stderr)
					else:
						parts = []
						for t in elem_types:
							td = self.type_table.get(t)
							parts.append(f"{t}:{td.kind.name}:{td.name}:{td.module_id}")
						print(f"[drift:debug][array_literal_ty] array_literal node_id={expr.node_id} elem_types={','.join(parts)}", file=_sys.stderr)
				if not elem_types:
					if expected_type is not None:
						td = self.type_table.get(expected_type)
						if td.kind is TypeKind.ARRAY:
							return record_expr(expr, expected_type)
					if getattr(expr, "defer_infer_diag", False):
						return record_expr(expr, self._unknown)
					diagnostics.append(
						_tc_diag(
							message="cannot infer element type for array literal; add a type annotation",
							code="E-INFER-EXPECTED-LITERAL",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if elem_types and all(t == elem_types[0] for t in elem_types):
					if _reject_zst_array(elem_types[0], span=getattr(expr, "loc", Span())):
						return record_expr(expr, self._unknown)
					copy_status = self.type_table.copy_status(elem_types[0])
					if copy_status is None:
						reason = self.type_table.copy_unknown_reason(elem_types[0])
						diagnostics.append(
							_tc_diag(
								message=f"array literal element type Copy proof is unknown ({reason})",
								severity="error",
								span=getattr(expr, "loc", Span()),
								code="E-ARRAY-LITERAL-COPY-UNKNOWN",
							)
						)
						return record_expr(expr, self._unknown)
					if not copy_status:
						diagnostics.append(
							_tc_diag(
								message="array literals require Copy element type in v1",
								severity="error",
								span=getattr(expr, "loc", Span()),
							)
						)
						return record_expr(expr, self._unknown)
					return record_expr(expr, self.type_table.new_array(elem_types[0]))
				return record_expr(expr, self._unknown)

			if hasattr(H, "HMapLiteral") and isinstance(expr, getattr(H, "HMapLiteral")):
				key_types = [type_expr(entry.key) for entry in expr.entries]
				value_types = [type_expr(entry.value) for entry in expr.entries]
				def _request_map_insert_instantiation(map_ty: TypeId) -> None:
					if signatures_by_id is None:
						return
					map_inst = self.type_table.get_struct_instance(map_ty)
					if map_inst is None:
						return
					base_def = self.type_table.get(map_inst.base_id)
					if base_def.kind is not TypeKind.STRUCT or base_def.module_id != "std.containers":
						return
					insert_template_name = None
					if base_def.name == "HashMapCore":
						insert_template_name = "HashMapCore<K, V, B>::insert"
					elif base_def.name == "TreeMap":
						insert_template_name = "TreeMap<K, V>::insert"
					if insert_template_name is None:
						return
					insert_fn_id = None
					for cand_fn_id, cand_sig in signatures_by_id.items():
						if cand_fn_id.module != "std.containers":
							continue
						if cand_fn_id.name != insert_template_name:
							continue
						if getattr(cand_sig, "method_name", None) != "insert":
							continue
						insert_fn_id = cand_fn_id
						break
					if insert_fn_id is None:
						return
					record_instantiation(
						callsite_id=getattr(expr, "callsite_id", None),
						node_id=getattr(expr, "node_id", None),
						target_fn_id=insert_fn_id,
						impl_args=tuple(map_inst.type_args),
						fn_args=(),
						callsite_span=getattr(expr, "loc", None),
					)

				if not value_types:
					if _is_map_like_target_type(expected_type):
						return record_expr(expr, expected_type if expected_type is not None else self._unknown)
					if getattr(expr, "defer_infer_diag", False):
						return record_expr(expr, self._unknown)
					diagnostics.append(
						_tc_diag(
							message="cannot infer target type for empty map literal; add a type annotation",
							code="E-INFER-EXPECTED-LITERAL",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if not all(t == key_types[0] for t in key_types):
					diagnostics.append(
						_tc_diag(
							message="map literal keys do not have a consistent type",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if not all(t == value_types[0] for t in value_types):
					diagnostics.append(
						_tc_diag(
							message="map literal values do not have a consistent type",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return record_expr(expr, self._unknown)
				if _is_map_like_target_type(expected_type):
					if expected_type is not None and expr.entries:
						map_inst = self.type_table.get_struct_instance(expected_type)
						if map_inst is not None and len(map_inst.type_args) >= 2:
							key_ty = map_inst.type_args[0]
							value_ty = map_inst.type_args[1]
							inferred_key_ty = key_ty
							inferred_value_ty = value_ty
							key_td = self.type_table.get(key_ty)
							value_td = self.type_table.get(value_ty)
							if key_td.kind is TypeKind.TYPEVAR and key_types:
								inferred_key_ty = key_types[0]
							if value_td.kind is TypeKind.TYPEVAR and value_types:
								inferred_value_ty = value_types[0]
							if key_types and key_td.kind is not TypeKind.TYPEVAR and key_types[0] != key_ty:
								diagnostics.append(
									_tc_diag(
										message="map literal key type does not match target map key type",
										severity="error",
										span=getattr(expr, "loc", Span()),
									)
								)
								return record_expr(expr, self._unknown)
							if value_types and value_td.kind is not TypeKind.TYPEVAR and value_types[0] != value_ty:
								diagnostics.append(
									_tc_diag(
										message="map literal value type does not match target map value type",
										severity="error",
										span=getattr(expr, "loc", Span()),
									)
								)
								return record_expr(expr, self._unknown)
							inferred_args = list(map_inst.type_args)
							inferred_args[0] = inferred_key_ty
							inferred_args[1] = inferred_value_ty
							inferred_map_ty = self.type_table.ensure_struct_instantiated(map_inst.base_id, inferred_args)
							_request_map_insert_instantiation(inferred_map_ty)
							return record_expr(expr, inferred_map_ty)
						_request_map_insert_instantiation(expected_type)
					return record_expr(expr, expected_type if expected_type is not None else self._unknown)
				hash_map_core_base = self.type_table.ensure_named("HashMapCore", module_id="std.containers")
				default_hasher_ty = self.type_table.ensure_named("DefaultBuildHasher", module_id="std.core.hash")
				base_td = self.type_table.get(hash_map_core_base)
				if base_td.kind is TypeKind.STRUCT and hash_map_core_base in self.type_table.struct_bases:
					inferred_map_ty = self.type_table.ensure_struct_instantiated(hash_map_core_base, [key_types[0], value_types[0], default_hasher_ty])
					_request_map_insert_instantiation(inferred_map_ty)
					return record_expr(expr, inferred_map_ty)
				diagnostics.append(
					_tc_diag(
						message="cannot infer target type for map literal; add a type annotation",
						code="E-INFER-EXPECTED-LITERAL",
						severity="error",
						span=getattr(expr, "loc", Span()),
					)
				)
				return record_expr(expr, self._unknown)

			if isinstance(expr, H.HTernary):
				type_expr(expr.cond)
				# G3: rewrite a bare HVar ternary condition that
				# refers to a Copy match-arm binder (`Ref<Bool>`) as
				# `HUnary(DEREF, HVar)` so the lowered IR sees an
				# `i1` rather than a `ptr`.  Same shape as the
				# HBinary operand rewrite — see comments there.
				if isinstance(expr.cond, H.HVar):
					_bid = getattr(expr.cond, "binding_id", None)
					if _bid is not None and _bid in copy_arm_binder_ids:
						_new_cond = H.HUnary(op=H.UnaryOp.DEREF, expr=expr.cond)
						_assign_node_id(_new_cond)
						expr.cond = _new_cond
						type_expr(expr.cond)
				then_ty = type_expr(expr.then_expr)
				else_ty = type_expr(expr.else_expr)
				_tern_ty = then_ty if then_ty == else_ty else self._unknown
				if _tern_ty == self._unknown:
					# Reachability-aware caused join (fails toward the
					# tripwire): with a literal condition only the selected
					# arm is reachable (same folding rule as the shared
					# hir_flow authority); otherwise EVERY reachable
					# Unknown-producing arm must itself be caused.
					if isinstance(expr.cond, H.HLiteralBool):
						_reachable = [(expr.then_expr, then_ty)] if expr.cond.value else [(expr.else_expr, else_ty)]
					else:
						_reachable = [(expr.then_expr, then_ty), (expr.else_expr, else_ty)]
					_unknown_arms = [(e, t) for e, t in _reachable if t == self._unknown or t is None]
					if _unknown_arms and all(_expr_unknown_is_caused(e) for e, _t in _unknown_arms):
						_mark_node_unknown_cause(getattr(expr, "node_id", None), "caused-ternary")
				return record_expr(expr, _tern_ty)

			if isinstance(expr, H.HExceptionInit):
				from lang.driftc.core.exception_ctor_args import KwArg as _KwArg, resolve_exception_ctor_args

				schemas: dict[str, tuple[str, list[str]]] = getattr(self.type_table, "exception_schemas", {}) or {}
				schema = schemas.get(expr.event_fqn)
				decl_fields: list[str] | None
				if schema is None:
					decl_fields = None
				else:
					_decl_fqn, decl_fields = schema

				resolved, diags = resolve_exception_ctor_args(
					event_fqn=expr.event_fqn,
					declared_fields=decl_fields,
					pos_args=[(a, getattr(a, "loc", Span())) for a in expr.pos_args],
					kw_args=[
						_KwArg(name=kw.name, value=kw.value, name_span=getattr(kw, "loc", Span()))
						for kw in expr.kw_args
					],
					span=getattr(expr, "loc", Span()),
				)
				diagnostics.extend(diags)

				# Slice 7b unification (2026-05-05): post-Slice 7b every
				# `pub error E` with fields has a `core.Diagnostic` impl
				# (manual OR compiler-synthesized) and the throw lowering
				# routes through `_construct_error_via_diagnostic`, which
				# builds the Path-A struct and dispatches the impl's
				# `to_json_text(&E)` to project params JSON.  The
				# type-checker therefore no longer:
				#   - enforces per-field `is_diagnostic` (the decl-site
				#     `E_PUB_ERROR_FIELD_NOT_PROJECTABLE` already gates
				#     synthesis to projectable fields; the manual case
				#     owns its own validation),
				#   - auto-promotes scalar fields into `HDVInit`, or
				#   - wraps non-scalar fields in `DV::String(...)` (the
				#     variant-field double-quoting bug source — see
				#     `slice7-followups.md`).
				#
				# Slice 7b regression fix (K, 2026-05-06, LANGUAGE_BUG):
				# field-TYPE validation must remain.  Argument types
				# must match the Path-A co-registered struct's
				# declared field types — without this, a mismatched
				# value (e.g. a String literal where Int is declared)
				# silently reaches HIR→MIR's `ConstructStruct` and
				# crashes LLVM codegen with an internal "struct field
				# type mismatch" — a checker/lowering contract failure
				# that AGENTS forbids surfacing as a user diagnostic.
				if decl_fields is None:
					# No schema (synthetic stage2 test or unresolved
					# event_fqn): fall back to plain expression
					# type-checking; the Path-A struct lookup below
					# would fail anyway.
					for val_expr in (list(expr.pos_args) + [kw.value for kw in expr.kw_args]):
						type_expr(val_expr, used_as_value=True)
					return record_expr(expr, self._error)
				struct_id: TypeId | None = None
				if ":" in expr.event_fqn:
					_mod_id, _type_name = expr.event_fqn.split(":", 1)
					struct_id = self.type_table.get_nominal(
						kind=TypeKind.STRUCT, module_id=_mod_id, name=_type_name,
					)
				for field_name, val_expr in resolved:
					val_ty = type_expr(val_expr, used_as_value=True)
					if struct_id is None or val_ty is None or val_ty == self._unknown:
						continue
					field_info = self.type_table.struct_field(struct_id, field_name)
					if field_info is None:
						continue
					_idx, declared_ty = field_info
					if val_ty == declared_ty:
						continue
					# Strict nominal match — mirror the plain-struct
					# constructor contract.  Implicit borrow / numeric
					# promotion / interface coercion are intentionally
					# NOT applied here: the lowering hands the
					# resolved expression directly to
					# `M.ConstructStruct`, so any value type that
					# differs from the declared field type produces an
					# LLVM-codegen-time crash if it slipped past us.
					# K (2026-05-06) called out that an earlier draft
					# of this check accepted `&Declared` where
					# `Declared` was expected, which then crashed
					# codegen with `have ptr, expected drift.int`.
					# Rejection at type-check time is the safer
					# contract.  Users who want a borrow either
					# declare the field as `&T` or dereference at the
					# call site.
					def _ref_or_pretty(ty: TypeId) -> str:
						td = self.type_table.get(ty)
						if td.kind is TypeKind.REF and td.param_types:
							inner = self._pretty_type_name(td.param_types[0], current_module=current_module_name)
							prefix = "&mut " if getattr(td, "ref_mut", False) else "&"
							return f"{prefix}{inner}"
						return self._pretty_type_name(ty, current_module=current_module_name)
					declared_name = _ref_or_pretty(declared_ty)
					val_name = _ref_or_pretty(val_ty)
					message = (
						f"throw {expr.event_fqn.split(':', 1)[-1]}(...) field "
						f"'{field_name}' expects {declared_name} but got {val_name}"
					)
					val_def = self.type_table.get(val_ty)
					notes: list[str] = []
					if (
						val_def.kind is TypeKind.REF
						and val_def.param_types
						and val_def.param_types[0] == declared_ty
					):
						notes.append(
							f"pass an {declared_name} value for field "
							f"'{field_name}', not a reference"
						)
					diag_kwargs = dict(
						code="E_THROW_FIELD_TYPE_MISMATCH",
						message=message,
						severity="error",
						span=getattr(val_expr, "loc", getattr(expr, "loc", Span())),
					)
					if notes:
						diag_kwargs["notes"] = notes
					diagnostics.append(_tc_diag(**diag_kwargs))
				return record_expr(expr, self._error)

			# Slice 7c-2 (ABI 14, 2026-05-06): the `H.HDVInit` type-
			# check arm is deleted along with `H.HDVInit` itself.
			# User-source DV is rejected at the parser boundary
			# (Slice 7a `E_DV_PUBLIC_REMOVED`); no production path
			# can produce an HDVInit node anymore.

			# Result/try sugar.
			# Fallback: unknown type.
			return record_expr(expr, self._unknown)

		catch_depth = 0

		fn_declared_throws = bool(getattr(fn_sig, "declared_throws", False))
		if drift_debug.enabled("try_auto"):
			if fn_sig is None:
				print(f"[try_auto] fn={function_symbol(fn_id)} signature=missing", file=sys.stderr)
			else:
				print(f"[try_auto] fn={function_symbol(fn_id)} signature=present sig_id={id(fn_sig)} declared_throws_raw={getattr(fn_sig, 'declared_throws', None)}", file=sys.stderr)
			print(f"[try_auto] fn={function_symbol(fn_id)} sig_map_id={id(signatures_by_id)} sig_map_type={type(signatures_by_id).__name__}", file=sys.stderr)
			if getattr(fn_id, "module", None) == "m" and isinstance(signatures_by_id, ChainMap):
				derived_sig = signatures_by_id.maps[0].get(fn_id)
				base_sig = signatures_by_id.maps[1].get(fn_id)
				print(f"[try_auto] fn={function_symbol(fn_id)} derived_sig_id={id(derived_sig)} derived_declared_throws={getattr(derived_sig, 'declared_throws', None)}", file=sys.stderr)
				print(f"[try_auto] fn={function_symbol(fn_id)} base_sig_id={id(base_sig)} base_declared_throws={getattr(base_sig, 'declared_throws', None)}", file=sys.stderr)
			print(f"[try_auto] fn={function_symbol(fn_id)} declared_throws={fn_declared_throws}", file=sys.stderr)
		try_block_depth = 0
		def _is_core_result_variant(ty: TypeId) -> bool:
			if ty is None:
				return False
			schema = self.type_table.get_variant_schema(ty)
			if schema is not None:
				return schema.name == "Result" and schema.module_id in ("std.core", "core")
			# Fallback: annotations may resolve to a TypeDef that isn't yet
			# in variant_schemas/variant_instances (e.g. package-consumer
			# contexts create FORWARD_NOMINAL placeholders, or resolve_opaque_type
			# creates fresh instantiations).  Accept any TypeDef named
			# "Result" — in Drift, `Result` refers exclusively to
			# std.core.Result (no user-defined type is permitted to shadow it).
			try:
				td = self.type_table.get(ty)
			except Exception:
				return False
			if td.kind not in (TypeKind.VARIANT, TypeKind.FORWARD_NOMINAL):
				return False
			return td.name == "Result"

		def _auto_try_context() -> bool:
			return try_block_depth > 0 or fn_declared_throws

		def _should_auto_try(expr_ty: TypeId | None, expected_ty: TypeId | None) -> bool:
			if expr_ty is None:
				return False
			if not _auto_try_context():
				return False
			if not _is_core_result_variant(expr_ty):
				return False
			# Opt-out: an explicit `Result<T, E>` type annotation preserves
			# the Result object so the user can call `.or_throw()` / pattern
			# match explicitly.  Otherwise auto-try is eager — inside a
			# `throws` function or `try {}` block, unannotated local bindings,
			# return expressions, and discarded expression statements all
			# unwrap Result<T, E> to T via compiler-synthesized or_throw().
			if expected_ty is not None and _is_core_result_variant(expected_ty):
				return False
			return True

		def _wrap_auto_try(expr: H.HExpr) -> H.HExpr:
			# Auto-try synthesizes or_throw() — an inherent method on
			# Result<T, E> that requires no trait scope.
			call = H.HMethodCall(receiver=expr, method_name="or_throw", args=[], kwargs=[])
			call.callsite_id = _alloc_callsite_id()
			_assign_node_id(call)
			return call

		def _type_return_value(value_expr, expected_ret, *, used_as_value, set_value, span):
			# Shared return-value contract for HReturn AND lambda-tail returns: type the
			# value against the expected return, apply auto-try, `&T -> T` coercion, and
			# interface/callback coercion (recording the lowering-visible mark).  Returns
			# the resulting type (the expected interface when a concrete value coerced
			# into it).  Any type still incompatible after the coercion ladder is
			# diagnosed HERE — `type_expr(..., expected_type=...)` only shapes inference
			# (ordinary variables and literals ignore the expectation), so without this
			# authority a mismatched return reaches MIR/codegen (payload-mismatch ICE on
			# named fns, silent miscompile through a stored lambda's declared CallInfo).
			# The ladder and allowances mirror the HLet `val x: T = expr` initializer
			# check, INCLUDING its implements-relation probe: a concrete -> interface
			# return records the coercion only after the relation verifies (an
			# unverified record surfaced as a codegen ICE), else it diagnoses
			# "'X' does not implement interface 'Y'".
			# Callback-slot PRE-WRAP (return Site 6) — same wrap-BEFORE-typing
			# contract as the typed-let site: a bare lambda returned into a
			# declared Callback type is wrapped in the canonical
			# `core.callbackN(...)` first; the lambda is only typed inside
			# that construction (see the typed-let comment for the
			# re-check/label-leak failure this prevents).
			if (
				expected_ret is not None
				and isinstance(value_expr, H.HLambda)
				and self.type_table.get(expected_ret).kind is TypeKind.INTERFACE
			):
				_ret_pre_wrap = _try_callback_wrap_for_iface_slot(value_expr, None, expected_ret)
				if _ret_pre_wrap.is_wrapped:
					value_expr = _ret_pre_wrap.cb_call
					set_value(value_expr)
				elif _ret_pre_wrap.is_rejected:
					return self._unknown
			inferred = type_expr(value_expr, expected_type=expected_ret, used_as_value=used_as_value)
			if _should_auto_try(inferred, expected_ret):
				value_expr = _wrap_auto_try(value_expr)
				set_value(value_expr)
				inferred = type_expr(value_expr, expected_type=expected_ret, used_as_value=used_as_value)
			if (
				expected_ret is not None
				and inferred is not None
				and inferred != expected_ret
				and _ref_to_value_coerce_applies(inferred, expected_ret)
			):
				_rewritten_ret = _rewrite_ref_to_value(value_expr, expected_ret)
				if _rewritten_ret is not None:
					value_expr = _rewritten_ret
					set_value(value_expr)
					inferred = expected_ret
			if expected_ret is not None and inferred is not None and inferred != expected_ret:
				_same_type = _same_normalized_type
				if inferred == self._unknown or expected_ret == self._unknown:
					# Poisoned-type suppression FIRST: an Unknown must never reach
					# the interface branch (it would record a bogus coercion or
					# probe callback wrapping over a poisoned slot) nor the final
					# mismatch diagnosis (cascading noise).
					pass
				elif _same_type(inferred, expected_ret):
					# Distinct TypeIds for the same nominal type (package
					# FORWARD_NOMINAL placeholders, alias chains).
					inferred = expected_ret
				elif self.type_table.get(expected_ret).kind is TypeKind.INTERFACE:
					if self.type_table.get(inferred).kind is TypeKind.INTERFACE:
						if iface_assignable(inferred, expected_ret):
							record_iface_coercion(value_expr, expected_ret)
							inferred = expected_ret
						else:
							diagnostics.append(
								_tc_diag(
									message=_slot_type_mismatch_message("return", inferred, expected_ret),
									severity="error",
									span=span,
								)
							)
					else:
						# Patch B Site 6: prefer implicit Callback* wrap over a raw
						# iface_coercion when the declared return type is a concrete
						# callback iface and the returned expression is a bare lambda
						# / fn-typed value.
						_cb_res = _try_callback_wrap_for_iface_slot(value_expr, inferred, expected_ret)
						if _cb_res.is_wrapped:
							set_value(_cb_res.cb_call)
							inferred = _cb_res.cb_ty
						elif _cb_res.is_rejected:
							pass  # see Patch B Site 5 comment
						else:
							# Verify the implements relation BEFORE recording,
							# exactly as the HLet initializer path does (0.33.77):
							# an unverified record surfaces as a codegen ICE
							# ("interface impl not found").  Defer for typevar
							# sources.
							self._ensure_iface_impl_relation()
							_decl_inst_r = self.type_table.get_interface_instance(expected_ret)
							_decl_base_r = _decl_inst_r.base_id if _decl_inst_r is not None else expected_ret
							_src_cmp_r = _dealias_zero_param_type(inferred)
							_src_rel_key_r = self._iface_rel_key(_src_cmp_r)
							if (
								not (_decl_inst_r is not None and getattr(_decl_inst_r, "type_args", None))
								and (self._iface_rel_key(expected_ret), _src_rel_key_r) not in self._iface_impl_pairs
								and (self._iface_rel_key(_decl_base_r), _src_rel_key_r) not in self._iface_impl_pairs
								and not self.type_table.has_typevar(_src_cmp_r)
								and self.type_table.get(_src_cmp_r).kind in (TypeKind.STRUCT, TypeKind.VARIANT, TypeKind.SCALAR)
							):
								diagnostics.append(
									_tc_diag(
										message=(
											f"'{self._pretty_type_name(_src_cmp_r, current_module=current_module_name)}' does not implement "
											f"interface '{self._pretty_type_name(expected_ret, current_module=current_module_name)}'"
										),
										severity="error",
										span=span,
									)
								)
							else:
								record_iface_coercion(value_expr, expected_ret)
								inferred = expected_ret
				elif expected_ret == self._void:
					# Void-return-with-value is owned by the phase-2 checker's
					# return-shape validation; a second diagnostic here would duplicate.
					pass
				else:
					is_int_lit = isinstance(value_expr, H.HLiteralInt)
					is_uint_lit = hasattr(H, "HLiteralUint") and isinstance(value_expr, getattr(H, "HLiteralUint"))
					is_uint64_lit = hasattr(H, "HLiteralUint64") and isinstance(value_expr, getattr(H, "HLiteralUint64"))
					decl_name = self.type_table.get(expected_ret).name
					inf_name = self.type_table.get(inferred).name
					if not (is_int_lit and decl_name in ("Int", "Uint") and inf_name == "Int") and not (is_uint_lit and decl_name == "Uint" and inf_name == "Uint") and not (is_uint64_lit and decl_name == "Uint64" and inf_name == "Uint64"):
						diagnostics.append(
							_tc_diag(
								message=_slot_type_mismatch_message("return", inferred, expected_ret),
								severity="error",
								span=span,
							)
						)
			return inferred

		def _reject_non_trait_guard(guard: parser_ast.TraitExpr) -> bool:
			# A guard names traits only, like `require` (§5.7, §6.7).  Without
			# this an interface would silently select the `else` branch.
			rejected = False
			for atom in _all_trait_atoms(guard):
				if names_type_param(atom.trait, type_param_map):
					kind = "a type parameter"
				elif names_interface(atom.trait, self.type_table, default_module=current_module_name):
					kind = "an interface"
				else:
					continue
				rejected = True
				diagnostics.append(_tc_diag(message=not_a_trait_message("if", atom, kind), code=REQUIRE_NOT_A_TRAIT_CODE, severity="error", span=Span.from_loc(getattr(atom, "loc", None))))
			return rejected

		def _check_arc_as_interface(expr: H.HMethodCall, result_ty: TypeId) -> bool:
			# `a.as_interface<type I>()` (a: Arc<T>) is well-formed iff T
			# implements I (§6.16.1 item 2).  This is the only gate: lowering
			# builds the T-as-I vtable from the types recorded here, there is no
			# runtime fallback, and the declaration carries no `require`.
			#
			# In a generic template T or I may still be a type parameter; the
			# instantiated body is checked again with the concrete types.
			recv_ty = expr_types.get(expr.receiver.node_id)
			_, src_args = _struct_base_and_args(_unwrap_ref_type(recv_ty)) if recv_ty is not None else (None, None)
			_, dst_args = _struct_base_and_args(result_ty)
			if not src_args or not dst_args:
				raise AssertionError("Arc.as_interface: receiver or result is not an Arc instance (compiler invariant)")
			concrete_ty = _dealias_zero_param_type(src_args[0])
			iface_ty = _dealias_zero_param_type(dst_args[0])
			if self._unknown in (concrete_ty, iface_ty):
				return False  # already diagnosed where the type was written
			if self.type_table.has_typevar(concrete_ty) or self.type_table.has_typevar(iface_ty):
				return True
			concrete_name = self._pretty_type_name(concrete_ty, current_module=current_module_name)
			iface_name = self._pretty_type_name(iface_ty, current_module=current_module_name)
			span = getattr(expr, "loc", Span())
			if self.type_table.get(iface_ty).kind is not TypeKind.INTERFACE:
				diagnostics.append(_tc_diag(message=f"`as_interface` target '{iface_name}' is not an interface", code="E_AS_INTERFACE_TARGET", severity="error", span=span))
				return False
			if self.type_table.get(concrete_ty).kind is TypeKind.INTERFACE:
				# An `Arc<Interface>` is itself a view: its payload type is erased,
				# so there is no `T` to build a vtable for, whatever implements what.
				diagnostics.append(_tc_diag(message=f"`Arc<{concrete_name}>` is already an interface view: '{concrete_name}' is an interface, not a concrete type that implements '{iface_name}' (required by `as_interface<type {iface_name}>()`)", code="E_REQUIREMENT_NOT_SATISFIED", severity="error", span=span))
				return False
			self._ensure_iface_impl_relation()
			pair = (self._iface_rel_key(iface_ty), self._iface_rel_key(concrete_ty))
			if pair in self._iface_impl_pairs and pair not in self._iface_conditional_impl_pairs:
				return True
			hint = ""
			if pair in self._iface_conditional_impl_pairs:
				hint = " unconditionally; an `implement` header with a `require` clause does not prove a view yet"
			diagnostics.append(_tc_diag(message=f"'{concrete_name}' does not implement interface '{iface_name}'{hint} (required by `as_interface<type {iface_name}>()`)", code="E_REQUIREMENT_NOT_SATISFIED", severity="error", span=span))
			return False

		def _assignment_target_type(target: H.HExpr) -> TypeId:
			# Before place normalization the enclosing check can see a bare
			# HVar. Both = and op= write to the same captured storage as the
			# projection-free HPlaceExpr in the hidden function.
			if isinstance(target, H.HVar) and _explicit_capture_kind(target.binding_id) == "ref_mut":
				return type_expr(target, defer_value_use=True)
			return type_expr(target, used_as_value=False)

		def type_stmt(stmt: H.HStmt) -> None:
			nonlocal catch_depth
			nonlocal unsafe_context
			nonlocal try_block_depth
			# Borrow conflicts are diagnosed within a single statement.
			borrows_in_stmt.clear()
			borrow_expr_ids_in_stmt.clear()
			if isinstance(stmt, H.HLocalConst):
				# Block-scope constant: register in scope, no storage.
				if stmt.binding_id is None:
					stmt.binding_id = self._alloc_local_id()
				declared_ty = None
				if getattr(stmt, "declared_type_expr", None) is not None:
					try:
						declared_ty = resolve_opaque_type(
							stmt.declared_type_expr,
							self.type_table,
							module_id=current_module_name,
							type_params=type_param_map,
						)
					except Exception:
						declared_ty = None
				if declared_ty is not None:
					scope_env[-1][stmt.name] = declared_ty
					scope_bindings[-1][stmt.name] = stmt.binding_id
					binding_types[stmt.binding_id] = declared_ty
					binding_names[stmt.binding_id] = stmt.name
					binding_mutable[stmt.binding_id] = False
					binding_place_kind[stmt.binding_id] = PlaceKind.LOCAL
					# Mark as local const so use sites skip the Copy check.
					local_const_binding_ids.add(int(stmt.binding_id))
					# Record the evaluated value so a local const used as a scalar
					# match pattern resolves to the same value its expression form
					# would (and shadows any module const of the same name).
					try:
						from lang.driftc.checker import _eval_hir_const_value as _eval_const
						_lc_val = _eval_const(stmt.value)
					except Exception:
						_lc_val = None
					if _lc_val is not None:
						# Coerce against the declared type exactly as module consts are
						# (parser/checker run validate_const_value before define_const).
						# This unwraps UintConst/Uint64Const to a plain int, so an
						# unsigned local const (`const U: Uint = 1u`) is usable as a
						# scalar-match pattern — the pattern path requires a plain int.
						_vok, _vval, _ = validate_const_value(
							self.type_table, stmt.name, declared_ty, _lc_val
						)
						if _vok:
							local_const_values[int(stmt.binding_id)] = (declared_ty, _vval)
				return
			if isinstance(stmt, H.HLet):
				# Producer-local diagnostic watermark for causal attachment
				# (read at the binding write; every HLet path passes here).
				_let_diag_watermark = len(diagnostics)
				if stmt.binding_id is None:
					stmt.binding_id = self._alloc_local_id()
				elif stmt.binding_id in binding_names and binding_names.get(stmt.binding_id) != stmt.name:
					stmt.binding_id = self._alloc_local_id()
				locals.append(stmt.binding_id)
				declared_ty: TypeId | None = None
				if getattr(stmt, "declared_type_expr", None) is not None:
					try:
						_reject_fixed_width_type_expr(
							stmt.declared_type_expr,
							getattr(stmt.declared_type_expr, "module_id", None) or current_module_name,
							Span.from_loc(getattr(stmt.declared_type_expr, "loc", None)),
						)
						declared_ty = resolve_opaque_type(
							stmt.declared_type_expr,
							self.type_table,
							module_id=current_module_name,
							type_params=type_param_map,
						)
					except Exception:
						declared_ty = None
					if declared_ty is not None:
						_enforce_struct_requires(
							declared_ty,
							Span.from_loc(getattr(stmt.declared_type_expr, "loc", None)),
						)
				if (
					getattr(stmt, "declared_type_expr", None) is None
					and isinstance(stmt.value, H.HLambda)
					and not getattr(stmt, "is_placeholder", False)
				):
					val_ty = self._unknown
					pending_lambdas.register(stmt.binding_id, stmt.value)
					scope_env[-1][stmt.name] = val_ty
					scope_bindings[-1][stmt.name] = stmt.binding_id
					binding_types[stmt.binding_id] = val_ty
					binding_names[stmt.binding_id] = stmt.name
					binding_mutable[stmt.binding_id] = bool(getattr(stmt, "is_mutable", False))
					binding_place_kind[stmt.binding_id] = PlaceKind.LOCAL
					return
				# Callback-slot PRE-WRAP (typed-let Site 5, wrap-BEFORE-typing
				# contract): a bare lambda literal in a declared Callback slot
				# is wrapped in the canonical `core.callbackN(...)` call FIRST,
				# and the lambda is only ever typed INSIDE that construction.
				# Typing the bare lambda against the interface expectation
				# first was unsound across re-check passes: the callback
				# context stamped `allow_capture_invoke` on the shared node,
				# a later pass short-circuited to an interface LABEL with no
				# wrapper, the label made `inferred == declared` skip the
				# post-typing wrap branch below, and MIR received a raw
				# HLambda under an interface-typed binding (ICE).  Pre-wrap
				# makes every pass deterministic regardless of node-attribute
				# or splice persistence.  Fn-typed values (named fns,
				# fn-typed vars) still take the post-typing wrap below.
				if (
					declared_ty is not None
					and isinstance(stmt.value, H.HLambda)
					and self.type_table.get(declared_ty).kind is TypeKind.INTERFACE
				):
					_pre_wrap = _try_callback_wrap_for_iface_slot(stmt.value, None, declared_ty)
					if _pre_wrap.is_wrapped:
						stmt.value = _pre_wrap.cb_call
					elif _pre_wrap.is_rejected:
						# Diagnostic already emitted; bind as Unknown without
						# typing the poisoned bare lambda against the iface.
						# The rejection primary is this binding's cause — a
						# later read/call must not cascade past it.
						_mark_binding_unknown_cause(stmt.binding_id, "callback-wrap-rejected", getattr(stmt.value, "node_id", None))
						scope_env[-1][stmt.name] = self._unknown
						scope_bindings[-1][stmt.name] = stmt.binding_id
						binding_types[stmt.binding_id] = self._unknown
						binding_names[stmt.binding_id] = stmt.name
						binding_mutable[stmt.binding_id] = bool(getattr(stmt, "is_mutable", False))
						binding_place_kind[stmt.binding_id] = PlaceKind.LOCAL
						return
				# If the user provides a type annotation, treat it as the expected type
				# for the initializer. This enables constructor calls like:
				#   val x: Optional<Int> = Some(1)
				inferred_ty = type_expr(stmt.value, expected_type=declared_ty)
				if _should_auto_try(inferred_ty, declared_ty):
					stmt.value = _wrap_auto_try(stmt.value)
					inferred_ty = type_expr(stmt.value, expected_type=declared_ty)
				val_ty = inferred_ty
				if declared_ty is not None:
					# MVP: treat the declared type as authoritative for the binding.
					# If the initializer is obviously incompatible, emit a diagnostic.
					# Numeric literals are allowed to flow into Int/Uint without requiring
					# an explicit cast.
					if inferred_ty is not None and inferred_ty != declared_ty:
						def _same_type(lhs: TypeId, rhs: TypeId) -> bool:
							if lhs == rhs:
								return True
							try:
								return _normalize_type_key(type_key_from_typeid(self.type_table, lhs)) == _normalize_type_key(
									type_key_from_typeid(self.type_table, rhs)
								)
							except Exception:
								return False
						if _same_type(inferred_ty, declared_ty):
							inferred_ty = declared_ty
							val_ty = declared_ty
						if self.type_table.get(declared_ty).kind is TypeKind.INTERFACE:
							if self.type_table.get(inferred_ty).kind is TypeKind.INTERFACE:
								if iface_assignable(inferred_ty, declared_ty):
									record_iface_coercion(stmt.value, declared_ty)
								else:
									diagnostics.append(
										_tc_diag(
											message=_slot_type_mismatch_message("initializer", inferred_ty, declared_ty),
											severity="error",
											span=getattr(stmt, "loc", Span()),
										)
									)
							else:
								# Patch B Site 5: prefer implicit Callback* wrap over a raw
								# iface_coercion when the target is a concrete callback iface.
								_cb_res = _try_callback_wrap_for_iface_slot(stmt.value, inferred_ty, declared_ty)
								if _cb_res.is_wrapped:
									stmt.value = _cb_res.cb_call
									inferred_ty = _cb_res.cb_ty
								elif _cb_res.is_rejected:
									# Diagnostic already in stream (or arg already
									# poisoned upstream). Do NOT record a raw
									# iface_coercion over the failed slot.
									pass
								else:
									# Verify the implements relation BEFORE
									# recording (0.33.77): an unverified record
									# used to surface as a codegen ICE
									# ("interface impl not found"). Defer for
									# typevar sources.
									self._ensure_iface_impl_relation()
									_decl_inst_v = self.type_table.get_interface_instance(declared_ty)
									_decl_base_v = _decl_inst_v.base_id if _decl_inst_v is not None else declared_ty
									_src_cmp_v = _dealias_zero_param_type(inferred_ty)
									_src_rel_key = self._iface_rel_key(_src_cmp_v)
									if (
										not (_decl_inst_v is not None and getattr(_decl_inst_v, "type_args", None))
										and (self._iface_rel_key(declared_ty), _src_rel_key) not in self._iface_impl_pairs
										and (self._iface_rel_key(_decl_base_v), _src_rel_key) not in self._iface_impl_pairs
										and not self.type_table.has_typevar(_src_cmp_v)
										and self.type_table.get(_src_cmp_v).kind in (TypeKind.STRUCT, TypeKind.VARIANT, TypeKind.SCALAR)
									):
										diagnostics.append(
											_tc_diag(
												message=(
													f"'{self._pretty_type_name(_src_cmp_v, current_module=current_module_name)}' does not implement "
													f"interface '{self._pretty_type_name(declared_ty, current_module=current_module_name)}'"
												),
												severity="error",
												span=getattr(stmt, "loc", Span()),
											)
										)
									else:
										record_iface_coercion(stmt.value, declared_ty)
						else:
							is_int_lit = isinstance(stmt.value, H.HLiteralInt)
							is_uint_lit = hasattr(H, "HLiteralUint") and isinstance(stmt.value, getattr(H, "HLiteralUint"))
							is_uint64_lit = hasattr(H, "HLiteralUint64") and isinstance(stmt.value, getattr(H, "HLiteralUint64"))
							decl_name = self.type_table.get(declared_ty).name
							inf_name = self.type_table.get(inferred_ty).name
							if inferred_ty == self._unknown:
								pass  # upstream error already poisoned the expression; suppress cascading mismatch
							elif _ref_to_value_coerce_applies(inferred_ty, declared_ty):
								# `val name: T = expr_of_ref_T` — symmetric
								# with the 0.31.68 call-arg `&T → T`
								# coercion.  Synthesize an explicit
								# deref + optional const_share wrap so
								# HIR→MIR sees the unwrapped owned-value
								# shape.  No diagnostic.
								_rewritten = _rewrite_ref_to_value(stmt.value, declared_ty)
								if _rewritten is not None:
									stmt.value = _rewritten
									inferred_ty = declared_ty
							elif not (is_int_lit and decl_name in ("Int", "Uint") and inf_name == "Int") and not (is_uint_lit and decl_name == "Uint" and inf_name == "Uint") and not (is_uint64_lit and decl_name == "Uint64" and inf_name == "Uint64"):
								diagnostics.append(
									_tc_diag(
										message=_slot_type_mismatch_message("initializer", inferred_ty, declared_ty),
										severity="error",
										span=getattr(stmt, "loc", Span()),
									)
								)
					val_ty = declared_ty
				if getattr(stmt, "capture_alias", None) is not None and not bool(getattr(stmt, "capture", False)):
					diagnostics.append(
						_tc_diag(
							message='capture alias requires capture marker: use `val ^name as "alias" = ...`',
							severity="error",
							span=getattr(stmt, "loc", Span()),
						)
					)
				if bool(getattr(stmt, "capture", False)):
					cap_ty = val_ty
					if cap_ty is not None and cap_ty != self._unknown:
						allowed = {self._int, self._uint, self._bool, self._string, self._float}
						if cap_ty not in allowed:
							diagnostics.append(
								_tc_diag(
									message="captured locals currently support Int/Uint/Bool/Float/String only",
									severity="error",
									span=getattr(stmt, "loc", Span()),
								)
							)
				scope_env[-1][stmt.name] = val_ty
				scope_bindings[-1][stmt.name] = stmt.binding_id
				binding_types[stmt.binding_id] = val_ty
				# Causal attachment: an Unknown binding is marked ONLY when
				# its initializer's Unknown is causally explained — either by
				# propagation (the initializer node/HVar carries a cause) or
				# by the producer-LOCAL watermark (THIS initializer's typing
				# emitted a new primary).  A concrete type clears any stale
				# cause (recovery).  Never inferred from unrelated earlier
				# diagnostics.  The watermark applies to DIRECT producer
				# shapes only: a compound control-flow initializer (ternary /
				# match / try / block value) has its own explicit cause JOIN
				# during typing, and a primary from ONE arm must not mark the
				# whole result caused when another reachable arm's Unknown is
				# uncaused — the join's decision stands, failing toward the
				# tripwire.
				if val_ty == self._unknown:
					_init_caused = _expr_unknown_is_caused(stmt.value)
					_compound_join = isinstance(stmt.value, _COMPOUND_JOIN_SHAPES)
					_init_new_primary = any(
						getattr(d, "severity", None) == "error" for d in list(diagnostics)[_let_diag_watermark:]
					)
					if _init_caused or (_init_new_primary and not _compound_join):
						_mark_binding_unknown_cause(stmt.binding_id, "caused-initializer", getattr(stmt.value, "node_id", None))
				else:
					_clear_binding_unknown_cause(stmt.binding_id)
				binding_names[stmt.binding_id] = stmt.name
				binding_mutable[stmt.binding_id] = bool(getattr(stmt, "is_mutable", False))
				binding_place_kind[stmt.binding_id] = PlaceKind.LOCAL
				# Static fnptr provenance survives transparent alias hops
				# (`val g = f`) AND is seeded by a stored named-function
				# initializer (`val f = add1`, whose HVar node registered
				# its fnptr const at the name-as-value visit): MIR's
				# callback construction is static-only in v1, so a later
				# Callback consumer of the binding must reach
				# `_implicit_callback_wrap` with the static
				# (fn_ref, call_sig).  Immutable hops only — a `var` on
				# either side can be re-assigned away from the constant.
				if (
					isinstance(stmt.value, H.HVar)
					and val_ty is not None
					and val_ty != self._unknown
					and not bool(getattr(stmt, "is_mutable", False))
					and not binding_mutable.get(getattr(stmt.value, "binding_id", None), False)
				):
					_src_fp = _fnptr_const_for_binding(getattr(stmt.value, "binding_id", None))
					if _src_fp is None:
						_src_fp = fnptr_consts_by_node_id.get(getattr(stmt.value, "node_id", None))
					if _src_fp is not None:
						finalized_fnptr_by_binding[stmt.binding_id] = _src_fp
				if drift_debug.enabled("typecheck"):
					import sys
					try:
						pretty_val = self._pretty_type_name(val_ty, current_module=current_module_name)
					except Exception:
						pretty_val = str(val_ty)
					print(f"[drift:debug] let {stmt.name} id={stmt.binding_id} type={pretty_val} fn={function_symbol(fn_id)}", file=sys.stderr)
				if val_ty is not None:
					vd = self.type_table.get(val_ty)
					if vd.kind is TypeKind.ARRAY and vd.param_types:
						elem_ty = vd.param_types[0]
						elem_td = self.type_table.get(elem_ty)
						if elem_td.kind is TypeKind.STRUCT:
							elem_fields: list[TypeId] = []
							elem_inst = self.type_table.get_struct_instance(elem_ty)
							if elem_inst is not None:
								elem_fields = list(elem_inst.field_types)
							elif elem_td.param_types is not None:
								elem_fields = list(elem_td.param_types)
							if any(self.type_table.get(ft).kind is TypeKind.REF for ft in elem_fields):
								diagnostics.append(
									_tc_diag(
										message="owning Array cannot contain borrowed aggregate element type in v1",
										severity="error",
										span=getattr(stmt, "loc", Span()),
									)
								)
				# Track origin for ref-typed locals: allow propagation from an existing
				# ref binding, otherwise treat as local/temporary.
				if val_ty is not None and self.type_table.get(val_ty).kind is TypeKind.REF:
					origin: Optional[int] = None
					origin_known = False
					# val r = p;  (p is a ref param or a local ref derived from param)
					if isinstance(stmt.value, H.HVar) and getattr(stmt.value, "binding_id", None) is not None:
						if stmt.value.binding_id in ref_origin_param:
							origin = ref_origin_param.get(stmt.value.binding_id)
							origin_known = True
					# val r = &(*p).x;  (reborrow through a ref that derives from param)
					if isinstance(stmt.value, H.HBorrow):
						def _base_lookup(hv: object) -> Optional[PlaceBase]:
							bid = getattr(hv, "binding_id", None)
							if bid is None:
								return None
							kind = binding_place_kind.get(bid, PlaceKind.LOCAL)
							name = hv.name if hasattr(hv, "name") else str(hv)
							return PlaceBase(kind=kind, local_id=bid, name=name)

						sub_place = place_from_expr(stmt.value.subject, base_lookup=_base_lookup)
						if sub_place is not None and any(isinstance(p, DerefProj) for p in sub_place.projections):
							if sub_place.base.local_id in ref_origin_param:
								origin = ref_origin_param.get(sub_place.base.local_id)
								origin_known = True
						elif sub_place is not None:
							origin = None
							origin_known = True
					if origin_known:
						ref_origin_param[stmt.binding_id] = origin
			elif isinstance(stmt, H.HBlock):
				# Block statements introduce a nested lexical scope.
				#
				# This is used by desugarings like `for` which need to introduce hidden
				# temporaries without leaking them to the surrounding scope.
				scope_env.append(dict())
				scope_bindings.append(dict())
				try:
					for s in stmt.statements:
						type_stmt(s)
				finally:
					scope_env.pop()
					scope_bindings.pop()
			elif hasattr(H, "HUnsafeBlock") and isinstance(stmt, getattr(H, "HUnsafeBlock")):
				if not unsafe_allowed_module:
					diagnostics.append(_tc_diag(message="unsafe block requires --allow-unsafe", severity="error", span=getattr(stmt, "loc", Span())))
				scope_env.append(dict())
				scope_bindings.append(dict())
				prev_unsafe = unsafe_context
				unsafe_context = True
				try:
					for s in stmt.block.statements:
						type_stmt(s)
				finally:
					unsafe_context = prev_unsafe
					scope_env.pop()
					scope_bindings.pop()
			elif isinstance(stmt, H.HAssign):
				cap_bid = None
				cap_name = None
				if hasattr(H, "HPlaceExpr") and isinstance(stmt.target, getattr(H, "HPlaceExpr")) and not stmt.target.projections:
					if isinstance(stmt.target.base, H.HVar):
						cap_bid = getattr(stmt.target.base, "binding_id", None)
						cap_name = stmt.target.base.name
				elif isinstance(stmt.target, H.HVar):
					cap_bid = getattr(stmt.target, "binding_id", None)
					cap_name = stmt.target.name
				if cap_bid is not None and cap_name is not None:
					cap_kind = _explicit_capture_kind(cap_bid)
					if cap_kind == "ref":
						_user_cap_name = user_facing_binding_name(cap_name)
						diagnostics.append(
							_tc_diag(
								message=f"capture '{_user_cap_name}' is shared; capture &mut {_user_cap_name} to mutate",
								severity="error",
								span=getattr(stmt, "loc", Span()),
							)
						)
						return
				_assign_value_ty = type_expr(stmt.value)
				_assign_target_ty = _assignment_target_type(stmt.target)
				# Symmetric `&T → T` coercion at the assignment slot
				# (mirrors the 0.31.75 let-init / return / binop paths).
				# Pre-fix, `obj.field = ref_string` (target field
				# `String`, RHS `&String`) slipped past the checker
				# and surfaced in HIR→MIR / LLVM lowering as
				# `StoreRef value type mismatch (have ptr, expected
				# %DriftString)`.  Rewrite the RHS to insert a
				# `HUnary(DEREF)` (+ const_share wrap for non-Copy
				# ConstShare T) so the lowering sees a matched-type
				# store.
				if (
					_assign_value_ty is not None
					and _assign_target_ty is not None
					and _assign_value_ty != _assign_target_ty
					and _ref_to_value_coerce_applies(_assign_value_ty, _assign_target_ty)
				):
					_rewritten_rhs = _rewrite_ref_to_value(stmt.value, _assign_target_ty)
					if _rewritten_rhs is not None:
						stmt.value = _rewritten_rhs
						_assign_value_ty = _assign_target_ty
				# Reject any remaining ref-to-value mismatch with a
				# friendly diagnostic before the type / shape mismatch
				# surfaces in lowering (the prior failure mode was an
				# internal codegen ICE — `StoreRef value type
				# mismatch`).
				if (
					_assign_value_ty is not None
					and _assign_target_ty is not None
					and _assign_value_ty != _assign_target_ty
				):
					_v_def = self.type_table.get(_assign_value_ty)
					_t_def = self.type_table.get(_assign_target_ty)
					if (
						_v_def.kind is TypeKind.REF
						and _v_def.param_types
						and _v_def.param_types[0] == _assign_target_ty
						and _t_def.kind is not TypeKind.REF
					):
						_pretty_t = self._pretty_type_name(_assign_target_ty, current_module=current_module_name)
						diagnostics.append(
							_tc_diag(
								message=(
									f"cannot assign reference value to '{_pretty_t}' field: "
									f"type '{_pretty_t}' is not Copy (use move <expr>)"
								),
								severity="error",
								span=getattr(stmt, "loc", Span()),
							)
						)
				# Assignment target must be an addressable place.
				def _base_lookup(hv: object) -> Optional[PlaceBase]:
					bid = getattr(hv, "binding_id", None)
					if bid is None:
						return None
					kind = binding_place_kind.get(bid, PlaceKind.LOCAL)
					name = hv.name if hasattr(hv, "name") else str(hv)
					return PlaceBase(kind=kind, local_id=bid, name=name)

				if place_from_expr(stmt.target, base_lookup=_base_lookup) is None:
					diagnostics.append(
						_tc_diag(
							message="assignment target must be an addressable place",
							severity="error",
							span=getattr(stmt, "loc", Span()),
							)
						)
				# F1: assignment through a place rooted in a shared
				# reference (`&T`) is read-only.  Auto-deref through a
				# ref base for field / index projections, and explicit
				# `*p` deref, both require `&mut T`.  Without this check
				# the MIR-lowering contract at
				# `hir_to_mir.py:_lower_place_address` fires as
				# `mutable field place without &mut reached MIR
				# lowering (checker bug)` — an internal-form message
				# reaching the user.  Surfaces on the canonical shape
				# `match &r { Ok(x) => { x.status = 99; ... } }`.
				if (
					hasattr(H, "HPlaceExpr")
					and isinstance(stmt.target, getattr(H, "HPlaceExpr"))
					and stmt.target.projections
				):
					cur = type_expr(stmt.target.base, used_as_value=False)
					immut_ref_rejected = False
					for pr in stmt.target.projections:
						td = self.type_table.get(cur)
						# Auto-deref through a ref base for the next
						# projection step requires &mut.
						if td.kind is TypeKind.REF and td.param_types:
							if not td.ref_mut:
								diagnostics.append(
									_tc_diag(
										message=(
											"cannot assign through a shared reference (&T); "
											"the place is read-only — use a `&mut` reference to mutate"
										),
										severity="error",
										span=getattr(stmt, "loc", Span()),
									)
								)
								immut_ref_rejected = True
								break
							cur = td.param_types[0]
							td = self.type_table.get(cur)
						if isinstance(pr, H.HPlaceField):
							if td.kind is TypeKind.STRUCT:
								info = self.type_table.struct_field(cur, pr.name)
								if info is not None:
									_, cur = info
						elif isinstance(pr, H.HPlaceIndex):
							if td.kind is TypeKind.ARRAY and td.param_types:
								cur = td.param_types[0]
						elif isinstance(pr, H.HPlaceDeref):
							if td.kind is TypeKind.REF and td.param_types:
								if not td.ref_mut:
									diagnostics.append(
										_tc_diag(
											message="cannot assign through *p unless p is a mutable reference (&mut T)",
											severity="error",
											span=getattr(stmt, "loc", Span()),
										)
									)
									immut_ref_rejected = True
									break
								cur = td.param_types[0]
					if immut_ref_rejected:
						return
				# If assigning to a ref-typed binding, track origin (simple propagation).
				if isinstance(stmt.target, H.HVar) and getattr(stmt.target, "binding_id", None) is not None:
					tgt_bid = stmt.target.binding_id
					tgt_ty = binding_types.get(tgt_bid)
					if tgt_ty is not None and self.type_table.get(tgt_ty).kind is TypeKind.REF:
						origin: Optional[int] = None
						origin_known = False
						if isinstance(stmt.value, H.HVar) and getattr(stmt.value, "binding_id", None) is not None:
							if stmt.value.binding_id in ref_origin_param:
								origin = ref_origin_param.get(stmt.value.binding_id)
								origin_known = True
						if origin_known:
							ref_origin_param[tgt_bid] = origin
			elif hasattr(H, "HAugAssign") and isinstance(stmt, getattr(H, "HAugAssign")):
				"""
				Augmented assignment (`+=`) type rules (MVP).

				- Target must be an addressable place (same as `=`).
				- Operand types must match.
				- Division and remainder use the same integer types and literal context as their binary forms.

				We enforce *writability* here as well:
				- Writes to owned storage require a `var` base binding.
				- Writes through deref require a mutable reference (`&mut`) at each deref.
				"""
				cap_bid = None
				cap_name = None
				if hasattr(H, "HPlaceExpr") and isinstance(stmt.target, getattr(H, "HPlaceExpr")) and not stmt.target.projections:
					if isinstance(stmt.target.base, H.HVar):
						cap_bid = getattr(stmt.target.base, "binding_id", None)
						cap_name = stmt.target.base.name
				elif isinstance(stmt.target, H.HVar):
					cap_bid = getattr(stmt.target, "binding_id", None)
					cap_name = stmt.target.name
				if cap_bid is not None and cap_name is not None:
					cap_kind = _explicit_capture_kind(cap_bid)
					if cap_kind == "ref":
						_user_cap_name = user_facing_binding_name(cap_name)
						diagnostics.append(
							_tc_diag(
								message=f"capture '{_user_cap_name}' is shared; capture &mut {_user_cap_name} to mutate",
								severity="error",
								span=getattr(stmt, "loc", Span()),
							)
						)
						return
				tgt_ty = _assignment_target_type(stmt.target)
				is_div_rem = stmt.op in ("/=", "%=")
				if is_div_rem:
					_check_integer_divisor(tgt_ty, stmt.value)
				# An untyped literal count takes the target's type, as in `x << 3`.
				is_shift = stmt.op in ("<<=", ">>=")
				val_ty = type_expr(stmt.value, expected_type=tgt_ty if (is_div_rem or is_shift) and isinstance(stmt.value, H.HLiteralInt) else None)

				def _base_lookup(hv: object) -> Optional[PlaceBase]:
					bid = getattr(hv, "binding_id", None)
					if bid is None:
						return None
					kind = binding_place_kind.get(bid, PlaceKind.LOCAL)
					name = hv.name if hasattr(hv, "name") else str(hv)
					return PlaceBase(kind=kind, local_id=bid, name=name)

				tgt_place = place_from_expr(stmt.target, base_lookup=_base_lookup)
				if tgt_place is None:
					diagnostics.append(
						_tc_diag(
							message="assignment target must be an addressable place",
							severity="error",
							span=getattr(stmt, "loc", Span()),
						)
					)
					return

				# Writability: owned storage requires `var`; reborrow writes require `&mut`.
				has_deref = any(isinstance(p, DerefProj) for p in tgt_place.projections)
				if not has_deref and tgt_place.base.local_id is not None and not binding_mutable.get(tgt_place.base.local_id, False):
					diagnostics.append(
						_tc_diag(
							message="cannot assign through an immutable binding; declare it with `var`",
							severity="error",
							span=getattr(stmt, "loc", Span()),
						)
					)
				if has_deref and hasattr(H, "HPlaceExpr") and isinstance(stmt.target, getattr(H, "HPlaceExpr")):
					cur = type_expr(stmt.target.base, used_as_value=False)
					for pr in stmt.target.projections:
						if isinstance(pr, H.HPlaceDeref):
							ptr_def = self.type_table.get(cur)
							if ptr_def.kind is not TypeKind.REF or not ptr_def.ref_mut:
								diagnostics.append(
									_tc_diag(
										message="cannot assign through *p unless p is a mutable reference (&mut T)",
										severity="error",
										span=getattr(stmt, "loc", Span()),
									)
								)
								break
							if ptr_def.param_types:
								cur = ptr_def.param_types[0]
						elif isinstance(pr, H.HPlaceField):
							td = self.type_table.get(cur)
							if td.kind is TypeKind.STRUCT:
								info = self.type_table.struct_field(cur, pr.name)
								if info is not None:
									_, cur = info
						elif isinstance(pr, H.HPlaceIndex):
							td = self.type_table.get(cur)
							if td.kind is TypeKind.ARRAY and td.param_types:
								cur = td.param_types[0]

				arith_ops = {"+=", "-=", "*="}
				bit_ops = {"&=", "|=", "^=", "<<=", ">>="}
				# Type check: supported augmented assignment operators.
				if not is_div_rem and stmt.op not in (arith_ops | bit_ops):
					diagnostics.append(
						_tc_diag(
							message=f"unsupported augmented assignment operator '{stmt.op}'",
							severity="error",
							span=getattr(stmt, "loc", Span()),
						)
					)
				if tgt_ty != val_ty:
					diagnostics.append(
						_tc_diag(
							message="augmented assignment requires matching operand types",
							severity="error",
							span=getattr(stmt, "loc", Span()),
						)
					)
				if stmt.op in arith_ops:
					if tgt_ty not in (self._int, self._float):
						pretty = self.type_table.get(tgt_ty).name if tgt_ty is not None else "Unknown"
						diagnostics.append(
							_tc_diag(
								message=f"augmented assignment '{stmt.op}' is not supported for type '{pretty}' in v1",
								severity="error",
								span=getattr(stmt, "loc", Span()),
							)
						)
				elif is_div_rem:
					if tgt_ty not in (self._int, self._uint, self._uint64) and not (stmt.op == "/=" and tgt_ty == self._float):
						pretty = self.type_table.get(tgt_ty).name if tgt_ty is not None else "Unknown"
						diagnostics.append(
							_tc_diag(
								message=f"augmented assignment '{stmt.op}' is not supported for type '{pretty}' in v1",
								severity="error",
								span=getattr(stmt, "loc", Span()),
							)
						)
				elif stmt.op in bit_ops:
					if tgt_ty not in (self._uint, self._uint64):
						pretty = self.type_table.get(tgt_ty).name if tgt_ty is not None else "Unknown"
						diagnostics.append(
							_tc_diag(
								message=f"bitwise augmented assignment requires Uint or Uint64 operands (have '{pretty}')",
								severity="error",
								span=getattr(stmt, "loc", Span()),
							)
						)
					elif is_shift and val_ty == tgt_ty:
						_check_shift_literal_count(stmt.value, tgt_ty)
			elif isinstance(stmt, H.HExprStmt):
				# `h.res;` evaluates and drops the field, so it is a by-value read of it.
				expr_ty = type_expr(stmt.expr, used_as_value=isinstance(stmt.expr, H.HField))
				if _auto_try_context() and expr_ty is not None and _is_core_result_variant(expr_ty):
					stmt.expr = _wrap_auto_try(stmt.expr)
					type_expr(stmt.expr, used_as_value=False)
			elif isinstance(stmt, H.HAssert):
				cond_ty = type_expr(stmt.cond)
				if cond_ty is not None and cond_ty != self._bool:
					pretty = self._pretty_type_name(cond_ty, current_module=current_module_name)
					diagnostics.append(
						_tc_diag(
							message=f"assert condition must be Bool (have '{pretty}')",
							severity="error",
							span=getattr(stmt, "loc", Span()),
						)
					)
				if stmt.msg is not None:
					msg_ty = type_expr(stmt.msg)
					if msg_ty is not None and msg_ty != self._string:
						pretty = self._pretty_type_name(msg_ty, current_module=current_module_name)
						diagnostics.append(
							_tc_diag(
								message=f"assert message must be String (have '{pretty}')",
								severity="error",
								span=getattr(stmt, "loc", Span()),
							)
						)
			elif isinstance(stmt, H.HReturn):
				_ret_effective: TypeId = self._void
				if stmt.value is not None:
					used_as_value = True
					if (
						return_type is not None
						and self_binding_id is not None
						and isinstance(stmt.value, H.HVar)
						and stmt.value.binding_id == self_binding_id
					):
						bound_self = binding_types.get(self_binding_id)
						if bound_self is not None and bound_self == return_type:
							bound_def = self.type_table.get(bound_self)
							if bound_def.kind is TypeKind.REF and bound_def.ref_mut:
								used_as_value = False
					def _set_ret_value(_e):
						stmt.value = _e
					_ret_effective = _type_return_value(
						stmt.value,
						return_type,
						used_as_value=used_as_value,
						set_value=_set_ret_value,
						span=getattr(stmt, "loc", Span()),
					)
				if lambda_return_observation_stack:
					# Record the ONE-PASS effective type on the innermost
					# active lambda's collector.  Read `stmt.value` again:
					# auto-try / callback wrapping may have replaced the slot,
					# but only presence matters here (bare `return;` observes
					# Void).  The stored type already reflects any
					# expected-return coercion and stays valid after arm-local
					# scopes pop — never rediscovered from expr_types later.
					lambda_return_observation_stack[-1].append(
						(stmt.value is not None, _ret_effective if _ret_effective is not None else self._unknown, getattr(stmt, "loc", Span()))
					)
			elif isinstance(stmt, H.HIf):
				if isinstance(stmt.cond, H.HTraitExpr):
					parser_expr = _trait_expr_to_parser(stmt.cond)
					if _reject_non_trait_guard(parser_expr):
						return
					guard_key = _guard_key(stmt.cond)
					if type_param_map:
						parser_expr = _resolve_trait_subjects_for_type_params(parser_expr, type_param_map)
					subst: dict[object, object] = {}
					subjects: set[object] = set()
					_collect_trait_subjects(parser_expr, subjects)
					for subj in subjects:
						if subj == "Self":
							if self_type_id is None:
								continue
							subj_type_id = self_type_id
							subj_def = self.type_table.get(subj_type_id)
							if subj_def.kind is TypeKind.REF and subj_def.param_types:
								subj_type_id = subj_def.param_types[0]
								subj_def = self.type_table.get(subj_type_id)
							key = _normalize_type_key(type_key_from_typeid(self.type_table, subj_type_id))
							subst["Self"] = key
							if subj_def.kind is TypeKind.TYPEVAR and subj_def.type_param_id is not None:
								subst.setdefault(subj_def.type_param_id, key)
							continue
						for scope in reversed(scope_env):
							if subj in scope:
								subst[subj] = _normalize_type_key(type_key_from_typeid(self.type_table, scope[subj]))
								break
					world = global_trait_world or visible_trait_world
					if world is None:
						diagnostics.append(
							_tc_diag(
								message="trait guard cannot be evaluated without a trait world",
								severity="error",
								span=getattr(stmt.cond, "loc", Span()),
							)
						)
						type_block(stmt.then_block)
						if stmt.else_block:
							type_block(stmt.else_block)
					else:
						env = TraitEnv(
							default_module=current_module_name,
							default_package=default_package,
							module_packages=module_packages or {},
							assumed_true=set(fn_require_assumed),
							type_table=self.type_table,
						)
						res = prove_expr(world, env, subst, parser_expr)
						if res.status is ProofStatus.PROVED:
							guard_outcomes[guard_key] = res.status
							assumed = _guard_assumptions(parser_expr, subst=subst)
							_with_guard_assumptions(assumed, stmt.then_block)
						elif res.status is ProofStatus.REFUTED:
							guard_outcomes[guard_key] = res.status
							if stmt.else_block:
								type_block(stmt.else_block)
						else:
							if res.status is ProofStatus.AMBIGUOUS:
								guard_outcomes[guard_key] = res.status
								diagnostics.append(
									_tc_diag(
										message="trait guard is ambiguous at compile time",
										severity="error",
										span=getattr(stmt.cond, "loc", Span()),
									)
								)
								type_block(stmt.then_block)
								if stmt.else_block:
									type_block(stmt.else_block)
							else:
								is_generic_guard = False
								for subj in subjects:
									if isinstance(subj, TypeParamId):
										is_generic_guard = True
										break
									if isinstance(subj, str) and subj in type_param_map:
										is_generic_guard = True
										break
									if subj == "Self":
										if self_type_id is None:
											continue
										subj_type_id = self_type_id
										subj_def = self.type_table.get(subj_type_id)
										if subj_def.kind is TypeKind.REF and subj_def.param_types:
											subj_type_id = subj_def.param_types[0]
										if _type_has_typevar(subj_type_id):
											is_generic_guard = True
											break
								if not is_generic_guard:
									diagnostics.append(
										_tc_diag(
											message="internal: trait guard is not decidable for a concrete type",
											severity="error",
											span=getattr(stmt.cond, "loc", Span()),
											code="E-TRAIT-GUARD-NOT-DECIDABLE",
										)
									)
									type_block(stmt.then_block)
									if stmt.else_block:
										type_block(stmt.else_block)
								else:
									assumed = _guard_assumptions(parser_expr, subst=subst)
									_type_block_defer_diags(
										stmt.then_block,
										guard_key=guard_key,
										branch="then",
										assumed=assumed,
									)
									if stmt.else_block:
										_type_block_defer_diags(
											stmt.else_block,
											guard_key=guard_key,
											branch="else",
										)
				else:
					type_expr(stmt.cond)
					type_block(stmt.then_block)
					if stmt.else_block:
						type_block(stmt.else_block)
			elif isinstance(stmt, H.HLoop):
				type_block(stmt.body)
			elif isinstance(stmt, H.HTry):
				try_block_depth += 1
				type_block(stmt.body)
				try_block_depth -= 1
				for arm in stmt.catches:
					catch_depth += 1
					scope_env.append(dict())
					scope_bindings.append(dict())
					try:
						# Slice 6 — typed catch binder boundary.
						# Typed catch binding (`catch E(e) { ... }`) is
						# only allowed when E's Diagnostic projection is
						# COMPILER-SYNTHESIZED.  When the user wrote a
						# manual `implement core.Diagnostic for E`, the
						# typed binder's reverse projection (envelope
						# params JSON → typed E view) cannot be inferred
						# — synthesis was skipped, so the field-level
						# JSON shape is opaque to the compiler.  Reject
						# with `E_TYPED_CATCH_BIND_REQUIRES_SYNTHESIZED`.
						# Binderless `catch E { ... }` remains allowed
						# (the user reads via `e.params.get(...)` on the
						# envelope handle).  See spec §7.5.
						_manual_owners = getattr(self.type_table, "manual_diagnostic_pub_errors", None) or set()
						_typed_binder_rejected = (
							arm.binder is not None
							and arm.event_fqn is not None
							and arm.event_fqn in _manual_owners
						)
						if _typed_binder_rejected:
							diagnostics.append(_tc_diag(
								message=(
									f"typed catch binding for `{arm.event_fqn}` "
									f"requires synthesized Diagnostic projection "
									f"— this `pub error` has a manual "
									f"`implement core.Diagnostic` impl"
								),
								code="E_TYPED_CATCH_BIND_REQUIRES_SYNTHESIZED",
								severity="error",
								span=getattr(arm, "loc", Span()),
								notes=[
									f"use binderless `catch {arm.event_fqn} {{ ... }}` "
									"for envelope-level handling; envelope access "
									"via `e.params.get(...)` remains available.",
									"manual reverse parsing (DiagnosticParse) is a "
									"future design track.",
								],
							))
						if arm.binder and not _typed_binder_rejected:
							# Slice 5 (slice 3 of impl): typed catch binders.
							# Per K's clarified model (2026-05-03) — `pub error`
							# values are encoded into the generic Error envelope
							# at throw time; the binder IS the Error envelope,
							# not a re-materialized struct.  For typed catch
							# arms (arm.event_fqn set) we register the binder's
							# binding_id alongside the matched event_fqn so
							# HField on the binder can route between:
							#   * declared-schema field names → typed projection
							#     from the Error envelope's params JSON
							#   * Error envelope methods (encode_compact, params,
							#     context, …) → existing dispatch
							#   * anything else → diagnostic (no permissive
							#     fallback to Unknown)
							# The binder's storage type stays `Error` (no
							# separate native struct local).
							bid = self._alloc_local_id()
							locals.append(bid)
							scope_env[-1][arm.binder] = self._error
							scope_bindings[-1][arm.binder] = bid
							binding_types[bid] = self._error
							binding_names[bid] = arm.binder
							binding_mutable[bid] = False
							binding_place_kind[bid] = PlaceKind.LOCAL
							# Record the binder's binding identity ON THE ARM:
							# sibling arms may reuse the same source name, and
							# downstream name-keyed lookups would resolve to the
							# wrong arm's binding (spanless "uninitialized"
							# false positives in the borrow checker).
							arm.binder_id = bid
							if arm.event_fqn is not None:
								self._typed_catch_binders[bid] = self._canonical_pub_error_fqn(arm.event_fqn)
						type_block(arm.block)
					finally:
						scope_env.pop()
						scope_bindings.pop()
						catch_depth -= 1
			elif isinstance(stmt, H.HThrow):
				if isinstance(stmt.value, H.HMethodCall) and stmt.value.method_name == "unwrap_err":
					type_expr(stmt.value)
				else:
					# `throw h.err` gets its own diagnostic below, so it is not also
					# reported as a by-value field read.
					val_ty = type_expr(stmt.value, allow_exception_init=True, used_as_value=not isinstance(stmt.value, H.HField))
					# `throw e` with a bare name of a Copy type duplicates `e`
					# (spec §4.1: a bare read of a Copy value is an implicit
					# copy), it does not move it.  Stage1 wrapped the name in
					# `HMove` before the type was known: unwrap it here, in the
					# HIR, so the borrow checker keeps `e` usable and lowering
					# copies the value into the error.
					if stmt.bare_name and isinstance(stmt.value, H.HMove) and val_ty is not None and self.type_table.copy_status(val_ty) is True:
						_bare = stmt.value.subject
						if isinstance(_bare, getattr(H, "HPlaceExpr", ())) and not _bare.projections:
							_bare = _bare.base
						if isinstance(_bare, H.HVar):
							stmt.value = _bare
							val_ty = type_expr(stmt.value)
					# Accepted throw payloads:
					#   - an inline constructor `throw E(...)` (HExceptionInit);
					#   - an existing Error-envelope value (e.g. unwrap_err sugar);
					#   - a previously-constructed `pub error` value held by a
					#     BARE LOCAL, e.g. `val e = E(...); throw e;` — stage1
					#     wraps the local read in `HMove`, and the borrow checker
					#     enforces the consume; for a Copy error the read was
					#     just unwrapped to the bare name and duplicates.
					if not isinstance(stmt.value, H.HExceptionInit) and val_ty != self._error:
						if self._is_pub_error_struct_type(val_ty):
							# Bare-value throw of a declared error value.  Only a
							# bare local (now `HMove(HVar)`) is supported in v1.  A
							# projected place — `obj.field`, `arr[i]` — would
							# require moving a value OUT of an aggregate (partial
							# move), which v1 deliberately does not support (same
							# limitation as `move obj.field`).  Reject it clearly
							# instead of silently copying or routing it through the
							# unsupported projected-move path.
							# A bare local read is `HMove(HVar)`, which
							# `place_canonicalize` rewrites to
							# `HMove(HPlaceExpr(base=HVar, projections=[]))`.
							# Anything with projections (`obj.field`, `arr[i]`) is a
							# projected place and is rejected.
							_mv_subject = getattr(stmt.value, "subject", None) if isinstance(stmt.value, H.HMove) else None
							is_bare_local_move = stmt.bare_name and isinstance(stmt.value, H.HVar)
							if isinstance(_mv_subject, H.HVar):
								is_bare_local_move = True
							elif isinstance(_mv_subject, getattr(H, "HPlaceExpr", ())):
								is_bare_local_move = not getattr(_mv_subject, "projections", None)
							if not is_bare_local_move:
								diagnostics.append(
									_tc_diag(
										message=(
											"throw of a projected place is not supported in v1; "
											"bind the exception value to a local first "
											"(`val e = <expr>; throw e`) or throw an inline "
											"constructor `throw E(...)`"
										),
										severity="error",
										span=getattr(stmt, "loc", Span()),
									)
								)
						else:
							diagnostics.append(
								_tc_diag(
									message=(
										"throw payload must be an exception value: an inline "
										"constructor `throw E(...)`, or a bare local of a "
										"declared `error`/`pub error` type"
									),
									severity="error",
									span=getattr(stmt, "loc", Span()),
								)
							)
			elif isinstance(stmt, H.HRethrow):
				# Valid only inside a catch; outside catches it is reported here.
				if catch_depth == 0:
					diagnostics.append(
						_tc_diag(
							message="rethrow is only valid inside a catch block",
							severity="error",
							span=getattr(stmt, "loc", Span()),
						)
					)
			# HBreak/HContinue are typeless here.

		def type_block(block: H.HBlock) -> None:
			scope_env.append(dict())
			scope_bindings.append(dict())
			try:
				for s in block.statements:
					type_stmt(s)
			finally:
				scope_env.pop()
				scope_bindings.pop()

		def type_block_in_scope(block: H.HBlock) -> None:
			for s in block.statements:
				type_stmt(s)

		type_block(body)

		# Phase 5 implicit ConstShare duplication — post-typecheck rewrite.
		#
		# Walks the body and, at every expression slot the walker has
		# explicit slot-level handling for (see slot list below), if
		# the held expression is a bare `HVar` (or `HPlaceExpr` rooted
		# at `HVar` with no projections) AND its node_id was recorded
		# in `_implicit_const_share_marks` by `_require_copy_value`
		# (i.e., the typechecker silently accepted a non-Copy
		# ConstShare binding-read at value position) AND the parent
		# isn't `HMove`/`HCopy`/`HBorrow`, swaps the slot with a real
		# `HMethodCall(receiver=HVar, method_name="const_share")` and
		# re-routes through `type_expr` (which calls
		# `resolve_method_call`) so call_info / callsite_id /
		# call_resolutions tables are populated identically to
		# user-written `.const_share()`.  HIR→MIR sees a
		# fully-resolved method call, balanced refcounts.
		#
		# Owned-position slots the walker WRAPS at (each holds the
		# expression by-value; the walker installs the
		# `const_share()` HCall here when conditions hold):
		#   - HLet.value
		#   - HReturn.value
		#   - HAssign.value
		#   - HCall.args[i] and HCall.kwargs[i].value
		#   - HMethodCall.args[i] / HMethodCall.kwargs[i].value
		#     (receiver is borrow-position, skipped)
		#   - HInvoke.args[i] / HInvoke.kwargs[i].value
		#   - HMatchArm.result (value-form match arm result)
		#   - HTryExprArm.result, HUnsafeExpr.result
		#   - HTernary.then_expr / HTernary.else_expr
		#     (cond is bool, not wrapped)
		#
		# Slots the walker recurses INTO but never wraps:
		#   - HExprStmt.expr — `expr;` is typechecked with
		#     `used_as_value=False` so the typechecker doesn't mark
		#     it; per the mark-gating model below the walker doesn't
		#     wrap it either.  Borrow-check's existing implicit-move
		#     handling continues to apply for non-ConstShare types.
		#   - HMethodCall.receiver, HField.subject, HIndex.subject
		#     and similar borrow-positions (auto-borrowed).
		#   - HBorrow.subject (explicit `&` / `&mut`).
		#   - HMove/HCopy subjects (explicit user escape hatches).
		#
		# Wrap installation is gated on suppression-mark presence
		# (`_is_suppression_marked`).  The mark set is the single
		# source of truth for "this is an owned-position binding-
		# read of non-Copy ConstShare-provable type" and is
		# populated by TWO sources:
		#
		#   1. `_require_copy_value` at typecheck time — for slots
		#      typed with `used_as_value=True` (HLet.value,
		#      HReturn.value, HAssign.value,
		#      HTernary.then_expr/else_expr, HMatchArm.result, the
		#      regular HVar binding-read paths in `type_expr`).
		#
		#   2. The walker's `_consider_implicit_cs_mark_at` at
		#      typecheck-untyped owned-arg slots — for slots typed
		#      as VALUES but with `defer_value_use=True` (via
		#      `_type_user_arg`), so the call resolver determines
		#      per-param ownedness later (HCall.args[i],
		#      HMethodCall.args[i], HInvoke.args[i], and the
		#      corresponding kwargs[i].value).  `defer_value_use`
		#      keeps `_require_copy_value` from firing at typecheck,
		#      so these would never be marked by typecheck; the
		#      walker explicitly marks them just before the gated
		#      wrap fires.
		#
		# A node lacking a mark is never wrapped — that prevents
		# spurious `const_share()` calls at non-value-consumption
		# sites (HExprStmt.expr discard, borrow-positions).
		#
		# Borrow positions and explicit `move`/`copy`/`borrow`
		# wrappers are skipped — the user's escape hatch stays
		# intact and reuse-after-`move` errors continue to fire
		# from the borrow checker.
		#
		# Soundness discipline: any slot the walker doesn't enumerate
		# above but which `_require_copy_value` does suppress will
		# leave a leftover mark; the post-walk assertion converts
		# that into a clear "coverage gap in the walker" error
		# pointing at the offending HVar's name and span.  Add the
		# slot here; do not silently accept unwrapped HIR.
		def _implicit_cs_binding_type(slot: object) -> TypeId | None:
			"""Type of the binding at the root of `slot`, if `slot` is a
			bare HVar (no module-id, has binding_id) or HPlaceExpr-rooted-
			at-HVar with no projections."""
			if isinstance(slot, H.HVar):
				bid = slot.binding_id
				if bid is None:
					return None
				if getattr(slot, "module_id", None) is not None:
					return None
				return binding_types.get(int(bid))
			if isinstance(slot, H.HPlaceExpr):
				if getattr(slot, "projections", None):
					return None
				if isinstance(slot.base, H.HVar):
					bid = slot.base.binding_id
					if bid is None:
						return None
					if getattr(slot.base, "module_id", None) is not None:
						return None
					return binding_types.get(int(bid))
			return None

		def _is_suppression_marked(node: object) -> bool:
			"""True iff `node`'s node_id is in
			`_implicit_const_share_marks` — i.e., either
			`_require_copy_value` suppressed a "use move" diagnostic
			for this node at typecheck time (value-position binding-
			read with non-Copy ConstShare-provable type), or the
			walker's `_consider_implicit_cs_mark_at` populated the
			mark for an owned-position slot the typechecker doesn't
			Copy-check (HCall.args[i] etc.).  Wrap installation is
			gated on this so non-value-consumption sites
			(HExprStmt.expr, HBorrow.subject, etc.) — not enumerated
			by the walker AND not suppressed by the typechecker —
			are never rewritten.
			"""
			nid = getattr(node, "node_id", None)
			if nid is None:
				return False
			return int(nid) in _implicit_const_share_marks

		def _consume_implicit_cs_mark(node: object) -> None:
			nid = getattr(node, "node_id", None)
			if nid is not None:
				_implicit_const_share_marks.discard(int(nid))

		# Consume intrinsics: their declared param is consumed (moved)
		# at lowering, so an implicit-const-share wrap on the arg
		# would retain a +1 owner that the intrinsic destroys, leaving
		# the source local LIVE for cleanup_authoring.  See the gate
		# in `_walk_implicit_cs`'s HCall handler below.
		_CONSUME_INTRINSIC_KINDS = frozenset({
			IntrinsicKind.DROP_VALUE,
			IntrinsicKind.RAW_WRITE,
			IntrinsicKind.PTR_WRITE,
			IntrinsicKind.REPLACE,
			IntrinsicKind.MAYBE_WRITE,
			IntrinsicKind.RAW_DEALLOC,
		})

		# Every consume-intrinsic call of the body, at any depth, in walk order.
		_consume_intrinsic_calls: list[H.HCall] = []

		def _is_consume_intrinsic_call(node: object) -> bool:
			csid = getattr(node, "callsite_id", None)
			if csid is None:
				return False
			info = call_info_by_callsite_id.get(int(csid))
			if info is None:
				return False
			target = getattr(info, "target", None)
			if target is None or getattr(target, "kind", None) is not CallTargetKind.INTRINSIC:
				return False
			return getattr(target, "intrinsic", None) in _CONSUME_INTRINSIC_KINDS

		def _consider_implicit_cs_mark_at(slot: object) -> None:
			"""Walker-side mark population for owned-position slots
			the typechecker doesn't Copy-check at value position
			(HCall/HMethodCall/HInvoke args, HKwArg.value typed as
			VALUES with `defer_value_use=True` via `_type_user_arg`,
			so `_require_copy_value` is deferred).  If `slot` is a binding-read of a
			non-Copy ConstShare-provable type, add its node_id to
			the suppression marks set so the gated wrap helpers
			fire.  No-op if `slot` is not a binding-read or its type
			isn't eligible — keeps non-ConstShare consumption
			(borrow-check implicit move) untouched.
			"""
			if isinstance(slot, (H.HMove, H.HCopy, H.HBorrow)):
				return
			ty = _implicit_cs_binding_type(slot)
			if ty is None:
				return
			td = self.type_table.get(ty)
			if td.kind is TypeKind.TYPEVAR:
				return
			if self.type_table.copy_status(ty) is True:
				return
			if not _proves_const_share(ty):
				return
			nid = getattr(slot, "node_id", None)
			if nid is not None:
				_implicit_const_share_marks.add(int(nid))

		def _wrap_owned_slot(parent: object, attr: str) -> bool:
			cur = getattr(parent, attr, None)
			if cur is None:
				return False
			# Mark-gated: only wrap nodes that were actually
			# suppressed by `_require_copy_value`.  A node not in
			# the marks set was typechecked in a non-value-consumption
			# context and must not be rewritten.
			if not _is_suppression_marked(cur):
				return False
			if isinstance(cur, (H.HMove, H.HCopy, H.HBorrow)):
				return False
			ty = _implicit_cs_binding_type(cur)
			if ty is None:
				return False
			if self.type_table.copy_status(ty) is True:
				return False
			if not _proves_const_share(ty):
				return False
			wrap = H.HMethodCall(
				receiver=cur,
				method_name="const_share",
				args=[],
				kwargs=[],
				origin="implicit_const_share",
				loc=getattr(cur, "loc", Span()),
			)
			wrap.callsite_id = _alloc_callsite_id()
			_assign_node_id(wrap)
			setattr(parent, attr, wrap)
			_consume_implicit_cs_mark(cur)
			# Re-type the wrap so call_info gets registered.  Visiting
			# under typed scope re-uses the function-local resolver
			# context (linked_world, signatures_by_id, etc.).
			type_expr(wrap)
			return True

		def _wrap_owned_list_slot(holder: list, idx: int) -> bool:
			cur = holder[idx]
			if cur is None:
				return False
			if not _is_suppression_marked(cur):
				return False
			if isinstance(cur, (H.HMove, H.HCopy, H.HBorrow)):
				return False
			ty = _implicit_cs_binding_type(cur)
			if ty is None:
				return False
			if self.type_table.copy_status(ty) is True:
				return False
			if not _proves_const_share(ty):
				return False
			wrap = H.HMethodCall(
				receiver=cur,
				method_name="const_share",
				args=[],
				kwargs=[],
				origin="implicit_const_share",
				loc=getattr(cur, "loc", Span()),
			)
			wrap.callsite_id = _alloc_callsite_id()
			_assign_node_id(wrap)
			holder[idx] = wrap
			_consume_implicit_cs_mark(cur)
			type_expr(wrap)
			return True

		def _walk_implicit_cs(node: object) -> None:
			if node is None:
				return
			# Statement-level slots.
			if isinstance(node, H.HBlock):
				for s in node.statements:
					_walk_implicit_cs(s)
				return
			if isinstance(node, H.HLet):
				_wrap_owned_slot(node, "value")
				_walk_implicit_cs(node.value)
				return
			if isinstance(node, H.HReturn):
				if node.value is not None:
					_wrap_owned_slot(node, "value")
					_walk_implicit_cs(node.value)
				return
			if isinstance(node, H.HExprStmt):
				# `expr;` is typechecked with `used_as_value=False`
				# (`type_checker.py:9978`), so `_require_copy_value`
				# never suppresses for binding-reads in this slot.
				# Per Phase 5 walker discipline, no suppression =>
				# no wrap; recurse without wrapping the slot.
				_walk_implicit_cs(node.expr)
				return
			if isinstance(node, H.HAssign):
				_wrap_owned_slot(node, "value")
				_walk_implicit_cs(node.value)
				_walk_implicit_cs(node.target)
				return
			if isinstance(node, H.HIf):
				_walk_implicit_cs(node.cond)
				_walk_implicit_cs(node.then_block)
				if getattr(node, "else_block", None) is not None:
					_walk_implicit_cs(node.else_block)
				return
			if isinstance(node, H.HLoop):
				_walk_implicit_cs(node.body)
				return
			# Expression-level slots.  HCall / HMethodCall / HInvoke
			# args are typechecked as VALUES with `defer_value_use=
			# True` (via `_type_user_arg` — a match/ternary arg types
			# to its result, not Void), the call resolver determines
			# per-param ownedness later, and the borrow checker does
			# the implicit-move-in-consuming-position pass, so
			# `_require_copy_value` doesn't fire at typecheck time.
			# We mark walker-side via
			# `_consider_implicit_cs_mark_at` so the mark-gated wrap
			# helpers fire — keeping the mark set as the single
			# source of truth for "this is an owned-position
			# binding-read of non-Copy ConstShare type".
			if isinstance(node, H.HCall):
				# LANGUAGE_BUG (consume-intrinsic ownership, 2026-05-06):
				# Args to consume intrinsics (`core.drop_value`,
				# `mem.write`, `mem.maybe_write`, `mem.replace`,
				# `mem.ptr_write`) are CONSUMED by the intrinsic — the
				# source local must be moved out, not retained.  Without
				# this gate, the implicit-const-share walker rewrites a
				# ConstShare `inner` (HVar) to `inner.const_share()`
				# (HMethodCall) at the consume site, which retains a +1
				# owner that the intrinsic destroys — leaving the source
				# still LIVE.  (Before 0.40.0 this double-destroyed types
				# with a user `core.Destructible` impl, which could then
				# derive ConstShare; `const_share_synth.py` now excludes
				# them.)
				# `cleanup_authoring` then emits a redundant scope-exit
				# destructor → double-destroy / UAF when destroy()
				# touches heap.  Pinned by
				# `lang/tests/stage2/test_drop_value_intrinsic_ownership.py`,
				# `test_consume_intrinsic_ownership.py`, and
				# `test_maybe_uninit_local_lowering.py`.
				#
				# Skip implicit-const-share wrapping for args at
				# consume-intrinsic call sites.  A bare non-Copy name is
				# not a legal operand here (spec §1.3): the calls are
				# collected and gated below, next to the other by-value
				# argument checks.
				if _is_consume_intrinsic_call(node):
					_consume_intrinsic_calls.append(node)
					for i in range(len(node.args)):
						_walk_implicit_cs(node.args[i])
					for kw in (node.kwargs or []):
						_walk_implicit_cs(kw.value)
					_walk_implicit_cs(node.fn)
					return
				for i in range(len(node.args)):
					_consider_implicit_cs_mark_at(node.args[i])
					_wrap_owned_list_slot(node.args, i)
					_walk_implicit_cs(node.args[i])
				for kw in (node.kwargs or []):
					_consider_implicit_cs_mark_at(kw.value)
					_wrap_owned_slot(kw, "value")
					_walk_implicit_cs(kw.value)
				_walk_implicit_cs(node.fn)
				return
			if isinstance(node, H.HMethodCall):
				# receiver is borrow-position (auto-borrowed); do not wrap.
				_walk_implicit_cs(node.receiver)
				for i in range(len(node.args)):
					_consider_implicit_cs_mark_at(node.args[i])
					_wrap_owned_list_slot(node.args, i)
					_walk_implicit_cs(node.args[i])
				for kw in (getattr(node, "kwargs", []) or []):
					_consider_implicit_cs_mark_at(kw.value)
					_wrap_owned_slot(kw, "value")
					_walk_implicit_cs(kw.value)
				return
			if isinstance(node, H.HInvoke):
				_walk_implicit_cs(node.callee)
				for i in range(len(node.args)):
					_consider_implicit_cs_mark_at(node.args[i])
					_wrap_owned_list_slot(node.args, i)
					_walk_implicit_cs(node.args[i])
				for kw in (getattr(node, "kwargs", []) or []):
					_consider_implicit_cs_mark_at(kw.value)
					_wrap_owned_slot(kw, "value")
					_walk_implicit_cs(kw.value)
				return
			if isinstance(node, H.HMatchExpr):
				# Scrutinee is borrow-position (match takes &T or T owned;
				# arm binders project payload). Skip wrap on scrutinee.
				_walk_implicit_cs(node.scrutinee)
				for arm in node.arms:
					_walk_implicit_cs(arm.block)
					if arm.result is not None:
						_wrap_owned_slot(arm, "result")
						_walk_implicit_cs(arm.result)
				return
			if isinstance(node, H.HTryExpr):
				_walk_implicit_cs(node.attempt)
				for catch_arm in node.arms:
					_walk_implicit_cs(catch_arm.block)
					if catch_arm.result is not None:
						_wrap_owned_slot(catch_arm, "result")
						_walk_implicit_cs(catch_arm.result)
				return
			if isinstance(node, H.HUnsafeExpr):
				_walk_implicit_cs(node.body)
				_wrap_owned_slot(node, "result")
				_walk_implicit_cs(node.result)
				return
			if isinstance(node, H.HTernary):
				# `cond ? a : b` — both branches yield the ternary's
				# result value; `then_expr` and `else_expr` are owned
				# value positions and `_require_copy_value` will
				# suppress non-Copy ConstShare binding-reads in either
				# branch (HTernary is typed at
				# `type_checker.py:9262` with default
				# `used_as_value=True` for both branches).  Wrap each
				# branch independently — only one branch executes at
				# runtime, but both must produce a fresh-share owner
				# so the result is a valid owned value regardless of
				# which branch was taken.  `cond` is `Bool` and
				# never carries a ConstShare type, so it's recursed
				# without slot-level wrap.
				_walk_implicit_cs(node.cond)
				_wrap_owned_slot(node, "then_expr")
				_walk_implicit_cs(node.then_expr)
				_wrap_owned_slot(node, "else_expr")
				_walk_implicit_cs(node.else_expr)
				return
			# Generic dataclass walk for nodes we don't need slot-level
			# control over — recurse into HExpr/HBlock/HStmt/list children.
			# This recursion does NOT wrap; if a node not handled above
			# contains an owned-position binding-read of a ConstShare
			# type, `_require_copy_value` will have suppressed the
			# error and the post-walk discipline check below will
			# detect the gap and raise an AssertionError so the
			# missing slot is fixed instead of silently producing
			# unsound HIR.
			if is_dataclass(node):
				for f in fields(node):
					val = getattr(node, f.name, None)
					if isinstance(val, (H.HNode, list)):
						_walk_implicit_cs(val)
				return
			if isinstance(node, list):
				for item in node:
					_walk_implicit_cs(item)
				return

		_walk_implicit_cs(body)

		# Discipline check — every binding-read whose
		# `_require_copy_value` suppression accepted a non-Copy
		# ConstShare type at value position MUST have been wrapped
		# by the walker into a real `const_share()` call (mark gets
		# discarded by `_consume_implicit_cs_mark`).  Any leftover
		# mark means a parent slot is not in the walker's coverage
		# — `_require_copy_value` accepted the read but no
		# lowering-visible HCall was inserted.  That's a SOUNDNESS
		# bug: the borrow checker / HIR→MIR sees a bare HVar at
		# what should be a duplication site.  Fail loudly during
		# typecheck rather than ship unsound HIR.
		if _implicit_const_share_marks:
			# Locate one of the offending nodes for a clearer
			# diagnostic.  Walk the body again, find a HVar with
			# matching node_id, and report its name + span.
			leftover_id = next(iter(_implicit_const_share_marks))
			leftover_info: list[str] = []
			def _find_leftover(node: object) -> bool:
				if isinstance(node, H.HVar) and getattr(node, "node_id", None) == leftover_id:
					leftover_info.append(
						f"name={node.name!r} span={getattr(node, 'loc', None)}"
					)
					return True
				if is_dataclass(node):
					for f in fields(node):
						val = getattr(node, f.name, None)
						if isinstance(val, (H.HNode, list)):
							if _find_leftover(val):
								return True
				if isinstance(node, list):
					for item in node:
						if _find_leftover(item):
							return True
				return False
			_find_leftover(body)
			info_str = leftover_info[0] if leftover_info else f"node_id={leftover_id}"
			raise AssertionError(
				"implicit ConstShare wrap discipline violated: "
				f"_require_copy_value suppressed a non-Copy ConstShare "
				f"binding-read at value position but `_walk_implicit_cs` "
				f"did not install a wrap.  This is a coverage gap in the "
				f"walker — add slot-level handling for the parent HIR "
				f"container holding this read.  Leftover mark: "
				f"{info_str}; total leftover marks: {len(_implicit_const_share_marks)}."
			)

		def _apply_fnptr_consts(obj: object) -> object:
			if isinstance(obj, H.HNode):
				entry = fnptr_consts_by_node_id.get(obj.node_id)
				if entry is not None and not isinstance(obj, H.HFnPtrConst):
					fn_ref, call_sig = entry
					repl = H.HFnPtrConst(fn_ref=fn_ref, call_sig=call_sig)
					repl.node_id = obj.node_id
					return repl
			if is_dataclass(obj):
				updates: dict[str, object] = {}
				for f in fields(obj):
					val = getattr(obj, f.name)
					new_val = _apply_fnptr_consts(val)
					if new_val is not val:
						updates[f.name] = new_val
				if updates:
					if getattr(obj, "__dataclass_params__", None) and obj.__dataclass_params__.frozen:
						new_obj = replace(obj, **updates)
						if isinstance(obj, H.HNode):
							object.__setattr__(new_obj, "node_id", obj.node_id)
						return new_obj
					for name, val in updates.items():
						setattr(obj, name, val)
				return obj
			if isinstance(obj, list):
				for idx, val in enumerate(obj):
					new_val = _apply_fnptr_consts(val)
					if new_val is not val:
						obj[idx] = new_val
				return obj
			if isinstance(obj, dict):
				for key, val in list(obj.items()):
					new_val = _apply_fnptr_consts(val)
					if new_val is not val:
						obj[key] = new_val
				return obj
			return obj

		if drift_debug.enabled("local_types_trace") and getattr(fn_id, "module", None) == "main" and getattr(fn_id, "name", None) == "run":
			def _check_dup_expr_ids(tag: str) -> None:
				print(f"[drift:debug][local_types_trace] fn={fn_id} scan={tag}", file=sys.stderr)
				seen_expr_ids: Dict[int, tuple[str, object]] = {}
				def _walk_expr_ids(obj: object) -> None:
					if isinstance(obj, H.HExpr):
						node_id = getattr(obj, "node_id", 0)
						if node_id == 0:
							return
						kind = type(obj).__name__
						span = getattr(obj, "loc", Span())
						prev = seen_expr_ids.get(node_id)
						if prev is None:
							seen_expr_ids[node_id] = (kind, span)
						else:
							prev_kind, prev_span = prev
							if prev_kind != kind:
								print(f"[drift:debug][local_types_trace] fn={fn_id} {tag}_dup_node_id={node_id} prev={prev_kind} now={kind} prev_span={prev_span} now_span={span}", file=sys.stderr)
					if not (is_dataclass(obj) or isinstance(obj, (list, tuple, dict))):
						return
					if is_dataclass(obj):
						for f in fields(obj):
							_walk_expr_ids(getattr(obj, f.name))
						return
					if isinstance(obj, (list, tuple)):
						for item in obj:
							_walk_expr_ids(item)
						return
					if isinstance(obj, dict):
						for key in sorted(obj.keys(), key=repr):
							_walk_expr_ids(obj[key])
						return
				_walk_expr_ids(body)
			_check_dup_expr_ids("pre_fnptr")
		# Flush UNRESOLVED pending lambdas (`val t = <lambda>;` never invoked
		# in this body).  Pending resolution normally fires at the first call;
		# without it the binding stayed Unknown and the raw HLambda survived
		# to MIR lowering ("No MIR lowering for expr HLambda" ICE).  The flush
		# is TOTAL — every pending lambda either becomes a lowering-ready
		# fnptr spec or gets a clean source diagnostic:
		# 1. capturing -> the SAME rejection the invoked form gets (the
		#    no-expectation type_expr route stays silent on captures because
		#    callback-argument PROBES rely on that; the flush is a final
		#    verdict, not a probe, so it diagnoses here);
		# 2. unannotated params -> "cannot infer" (no call site will ever
		#    constrain them; emitting a spec with Unknown ABI types is not
		#    lowerable);
		# 3. otherwise -> ordinary no-expectation typing (LambdaFnSpec +
		#    fnptr const, rewritten below); an Unknown in the RESULT function
		#    type is diagnosed for the same ABI reason.
		for _pend_bid, _pend_lam in pending_lambdas.drain():
			# One shared total outcome with the value-use finalizer —
			# capture rejection / cannot-infer / typed thin function.
			_classify_and_type_pending(_pend_bid, _pend_lam, None)

		def _by_value_operands(call: H.HCall | H.HMethodCall | H.HInvoke) -> Iterable[H.HExpr]:
			"""The receiver and arguments that `call` takes by value.  Auto-borrowed operands are `HBorrow` by now; the
			parameter types cover the rest (the places of `mem.swap` / `mem.replace`)."""
			info = call_info_by_callsite_id.get(getattr(call, "callsite_id", None))
			if info is None:
				# The call did not resolve; its own error is reported.
				return
			param_types = explicit_arg_param_types(call, info)
			args = list(call.args) + [kw.value for kw in call.kwargs]
			if info.target.ctor_arg_field_indices is not None:
				# Constructor signatures list the types in field order.
				param_types = [param_types[idx] if idx < len(param_types) else None for idx in info.target.ctor_arg_field_indices]
			if isinstance(call, H.HMethodCall):
				resolution = call_resolutions.get(call.node_id)
				if isinstance(resolution, MethodResolution) and resolution.receiver_autoborrow is None:
					args.insert(0, call.receiver)
					param_types = [resolution.decl.signature.param_types[0], *param_types]
			for idx, arg in enumerate(args):
				param_ty = param_types[idx] if idx < len(param_types) else None
				if param_ty is None or self.type_table.get(param_ty).kind is not TypeKind.REF:
					yield arg

		def _check_owned_field_call_operands(root: H.HBlock) -> None:
			"""Reject `f(h.res)`, `h.res.consume()`, `xs.push(make().res)`: a by-value operand is a by-value read, but it
			is typed before the call decides whether it borrows, so the `HField` rule cannot judge it there.  The walk
			reaches every call, at any depth and inside lambda bodies."""
			for call in iter_hir_walk(root, should_descend=default_should_descend):
				if not isinstance(call, (H.HCall, H.HMethodCall, H.HInvoke)):
					continue
				for operand in _by_value_operands(call):
					if not isinstance(operand, H.HField):
						continue
					field_ty = expr_types.get(operand.node_id)
					if field_ty is None or not _owned_field_must_copy(field_ty) or _field_read_through_ref(operand):
						continue
					# A field node carries no location of its own; the root it reads from does.
					base = operand.subject
					while isinstance(base, (H.HField, H.HIndex)):
						base = base.subject
					base_span = Span.from_loc(getattr(base, "loc", None))
					_require_owned_field_copy(operand, field_ty, span=base_span if base_span.line is not None else Span.from_loc(getattr(call, "loc", None)))

		# Before the rewrite below: it takes stored lambda bodies out of this HIR.
		_check_owned_field_call_operands(body)
		if fnptr_consts_by_node_id:
			_apply_fnptr_consts(body)
		if drift_debug.enabled("local_types_trace") and getattr(fn_id, "module", None) == "main" and getattr(fn_id, "name", None) == "run":
			_check_dup_expr_ids("post_fnptr")

		def _owned_callsite_ids(finalized_body: H.HBlock) -> set[int]:
			# Finalized-body OWNERSHIP for callsite-indexed side tables: a
			# FULL post-rewrite walk that DOES descend into lambdas still
			# present in the HIR.  Immediate IIFEs / callback-argument
			# lambdas keep their entries on this function (the hidden-lambda
			# worklists read terminal-call CallInfo from the ORIGIN
			# function's map); a stored lambda EXTRACTED by
			# `_apply_fnptr_consts` is gone from this body, so its
			# callsites are not owned here — the extracted body is
			# independently re-checked as its own function and re-records
			# its own tables.  (This is deliberately NOT the lambda-skipping
			# completeness walker below: different question — ownership of
			# recorded entries, not coverage of source calls.)
			from lang.driftc.stage1.node_ids import default_should_descend, iter_hir_walk
			owned: set[int] = set()
			for _obj in iter_hir_walk(finalized_body, should_descend=default_should_descend):
				if isinstance(_obj, (H.HCall, H.HMethodCall)) or (hasattr(H, "HInvoke") and isinstance(_obj, H.HInvoke)):
					_csid = getattr(_obj, "callsite_id", None)
					if isinstance(_csid, int):
						owned.add(_csid)
			return owned

		_owned_csids = _owned_callsite_ids(body)

		typed = TypedFn(
			fn_id=fn_id,
			name=fn_id.name,
			params=params,
			param_bindings=param_bindings,
			locals=locals,
			body=body,
			# Owned (_TxnDict) tables are DETACHED into plain dicts here:
			# result objects must not retain the transaction wrappers
			# (each wrapper holds the FnCheckState owner, which holds
			# every table and the checker).  Pinned by the invariant
			# tooth's output-type test.
			expr_types={ref: ty for ref, ty in expr_types.items()},
			binding_for_var=binding_for_var,
			binding_types=binding_types,
			binding_names=binding_names,
			binding_mutable=binding_mutable,
			binding_place_kind=binding_place_kind,
			copy_type_params=copy_type_params,
			explicit_borrow_kinds={bid: kind for bid, kind in (preseed_explicit_capture_kinds or {}).items() if _capture_kind_is_borrow(kind)},
			call_resolutions=dict(call_resolutions),
			# Callsite-indexed tables are detached PARTITIONED by finalized-
			# body ownership (`_owned_callsite_ids` above): entries recorded
			# while a since-extracted stored lambda's body was typed in this
			# function's state must not travel on this TypedFn — the strict
			# reverse intrinsic validator correctly reported such orphans as
			# E_INTRINSIC_CALLINFO_MISSING_NODE on valid programs.  The LIVE
			# maps stay unpruned: LambdaFnSpec snapshots alias them for the
			# pre-recheck terminal-call classification.
			call_info_by_callsite_id={csid: info for csid, info in call_info_by_callsite_id.items() if csid in _owned_csids},
			instantiations_by_callsite_id={csid: inst for csid, inst in instantiations_by_callsite_id.items() if csid in _owned_csids},
			instantiations_by_node_id=dict(instantiations_by_node_id),
			iface_coercions=dict(iface_coercions),
			borrowed_iface_coercions=dict(borrowed_iface_coercions),
			ptr_to_ref_coercions=dict(ptr_to_ref_coercions),
			preseed_type_params=dict(preseed_type_params or {}),
		)
		if self.type_table is not None and self.type_table.type_provenance_enabled():
			for bid, bty in binding_types.items():
				note = binding_names.get(bid)
				self.type_table.record_type_provenance(
					bty,
					phase="typecheck",
					kind="binding",
					span=None,
					note=note,
				)

		if callable_registry is not None:
			missing_callsite_nodes: list[object] = []
			missing_info: list[int] = []
			callsite_nodes_by_id: dict[int, object] = {}

			def _collect_callsite_ids(block: H.HBlock) -> set[int]:
				# Uses the shared iterative HIR walker from
				# `stage1/node_ids.py` with a lambda-skipping
				# `should_descend` variant so the call collector does not
				# cross closure boundaries. Row #15 dedup pass.
				from lang.driftc.stage1.node_ids import default_should_descend, iter_hir_walk

				def _no_descend_into_lambda(obj: object) -> bool:
					if isinstance(obj, H.HLambda):
						return False
					return default_should_descend(obj)

				ids: set[int] = set()
				for obj in iter_hir_walk(block, should_descend=_no_descend_into_lambda):
					if isinstance(obj, (H.HCall, H.HMethodCall, H.HInvoke)):
						csid = getattr(obj, "callsite_id", None)
						if isinstance(csid, int):
							ids.add(csid)
							callsite_nodes_by_id.setdefault(csid, obj)
						else:
							missing_callsite_nodes.append(obj)
				return ids

			callsite_ids = _collect_callsite_ids(body)
			for csid in sorted(callsite_ids):
				if csid not in call_info_by_callsite_id:
					missing_info.append(csid)
			if (
				not any(getattr(d, "severity", None) == "error" for d in diagnostics)
				and not deferred_guard_diags
			):
				if missing_callsite_nodes:
					first_missing_node = missing_callsite_nodes[0]
					diagnostics.append(
						_tc_diag(
							message=(
								"internal: missing callsite_id on call nodes "
								f"in '{function_symbol(fn_id)}' (nodes: {sorted((getattr(n, 'node_id', -1) for n in missing_callsite_nodes))[:5]})"
							),
							severity="error",
							span=Span.from_loc(getattr(first_missing_node, "loc", None)),
						)
					)
				if missing_info:
					first_missing_info_node = callsite_nodes_by_id.get(sorted(missing_info)[0])
					diagnostics.append(
						_tc_diag(
							message=(
								"internal: missing CallInfo for callsite_id "
								f"in '{function_symbol(fn_id)}' (ids: {sorted(missing_info)[:5]})"
							),
							severity="error",
							span=Span.from_loc(getattr(first_missing_info_node, "loc", None)),
						)
					)
					if drift_debug.enabled("callsite"):
						for csid in sorted(missing_info)[:6]:
							node = callsite_nodes_by_id.get(csid)
							kind = type(node).__name__ if node is not None else "unknown"
							name = None
							fn_kind = None
							fn_mod = None
							if isinstance(node, H.HCall):
								fn = getattr(node, "fn", None)
								name = getattr(fn, "name", None) or getattr(fn, "member", None)
								fn_kind = type(fn).__name__ if fn is not None else None
								fn_mod = getattr(fn, "module_id", None)
							elif isinstance(node, H.HMethodCall):
								name = getattr(node, "method_name", None)
							print(f"[callsite] missing CallInfo fn={function_symbol(fn_id)} csid={csid} kind={kind} fn_kind={fn_kind} name={name} module_id={fn_mod}", file=sys.stderr)
		if callable_registry is not None:
			if not any(getattr(d, "severity", None) == "error" for d in diagnostics) and not deferred_guard_diags:
				sig_info = signatures_by_id.get(fn_id) if signatures_by_id is not None else None
				typed_validation = validate_typed_hir(
					body,
					call_info_by_callsite_id=call_info_by_callsite_id,
					expr_types=expr_types,
					type_table=self.type_table,
					tc_diag=_tc_diag,
					current_module_name=current_module_name,
					unsafe_trusted_modules=self._unsafe_trusted_modules,
					mir_bound=bool(getattr(sig_info, "is_mir_bound", False)) if sig_info is not None else False,
				)
				if typed_validation.diagnostics:
					diagnostics.extend(typed_validation.diagnostics)

		# Seed origin for reference parameters.
		for bid in param_bindings:
			pty = binding_types.get(bid)
			if pty is not None and self.type_table.get(pty).kind is TypeKind.REF:
				ref_origin_param[bid] = bid

		def _return_origin(expr: H.HExpr) -> Optional[int]:
			if isinstance(expr, H.HCall):
				if isinstance(expr.fn, H.HVar) and expr.fn.module_id == "std.mem" and expr.fn.name in ("ptr_at_ref", "ptr_at_mut"):
					if expr.args:
						return _return_origin(expr.args[0])
			if isinstance(expr, H.HMethodCall):
				origin = _return_origin(expr.receiver)
				if origin is not None:
					return origin
			# Returning an existing reference value (param or local ref).
			if isinstance(expr, H.HVar) and getattr(expr, "binding_id", None) is not None:
				return ref_origin_param.get(expr.binding_id)
			if hasattr(H, "HPlaceExpr") and isinstance(expr, getattr(H, "HPlaceExpr")):
				if isinstance(expr.base, H.HVar) and getattr(expr.base, "binding_id", None) is not None:
					return ref_origin_param.get(expr.base.binding_id)
			# Returning a borrow is only allowed when it reborrows through a ref
			# that originates from a reference parameter (e.g. &(*p).x).
			if isinstance(expr, H.HBorrow):
				def _base_lookup(hv: object) -> Optional[PlaceBase]:
					bid = getattr(hv, "binding_id", None)
					if bid is None:
						return None
					kind = binding_place_kind.get(bid, PlaceKind.LOCAL)
					name = hv.name if hasattr(hv, "name") else str(hv)
					return PlaceBase(kind=kind, local_id=bid, name=name)

				sub_place = place_from_expr(expr.subject, base_lookup=_base_lookup)
				if sub_place is None:
					return None
				if sub_place.base.local_id in ref_origin_param:
					return ref_origin_param.get(sub_place.base.local_id)
				if not any(isinstance(p, DerefProj) for p in sub_place.projections):
					return None
				return ref_origin_param.get(sub_place.base.local_id)
			return None

		def _struct_field_layout(struct_ty: TypeId) -> tuple[list[str], list[TypeId]] | None:
			inst = self.type_table.get_struct_instance(struct_ty)
			if inst is not None:
				return list(inst.field_names), list(inst.field_types)
			td = self.type_table.get(struct_ty)
			if td.kind is not TypeKind.STRUCT or td.field_names is None:
				return None
			return list(td.field_names), list(td.param_types)

		def _is_borrowed_aggregate_type(ty: TypeId) -> bool:
			td = self.type_table.get(ty)
			if td.kind is not TypeKind.STRUCT:
				return False
			layout = _struct_field_layout(ty)
			if layout is None:
				return False
			_field_names, field_types = layout
			return any(self.type_table.get(ft).kind is TypeKind.REF for ft in field_types)

		def _lambda_capture_root_ids(lam: H.HLambda) -> set[int]:
			out: set[int] = set()
			for cap in getattr(lam, "explicit_captures", None) or []:
				bid = getattr(cap, "binding_id", None)
				if bid is not None:
					out.add(int(bid))
			for cap in getattr(lam, "captures", []) or []:
				key = getattr(cap, "key", None)
				root = getattr(key, "root_local", None) if key is not None else None
				if root is not None:
					out.add(int(root))
			return out

		def _lambda_captures_borrowed_aggregate(lam: H.HLambda) -> bool:
			for bid in _lambda_capture_root_ids(lam):
				ty = binding_types.get(bid)
				if ty is not None and _is_borrowed_aggregate_type(ty):
					return True
			return False

		def _borrowed_aggregate_requires_mut_origin(ty: TypeId) -> bool:
			td = self.type_table.get(ty)
			if td.kind is not TypeKind.STRUCT:
				return False
			layout = _struct_field_layout(ty)
			if layout is None:
				return False
			_field_names, field_types = layout
			return any(self.type_table.get(ft).kind is TypeKind.REF and bool(getattr(self.type_table.get(ft), "ref_mut", False)) for ft in field_types)

		def _ctor_name(fn_expr: H.HExpr) -> Optional[str]:
			if isinstance(fn_expr, H.HQualifiedMember):
				return fn_expr.member
			if isinstance(fn_expr, H.HVar):
				return fn_expr.name
			return None

		def _arg_for_field(call: H.HCall, *, field_name: str, field_index: int) -> Optional[H.HExpr]:
			for kw in call.kwargs:
				if kw.name == field_name:
					return kw.value
			if field_index < len(call.args):
				return call.args[field_index]
			return None

		borrowed_return_origins_by_binding: Dict[int, Optional[set[int]]] = {}

		def _borrowed_aggregate_origins(expr: H.HExpr, expected_ty: TypeId) -> Optional[set[int]]:
			if not _is_borrowed_aggregate_type(expected_ty):
				return None
			# Method-call returning a borrowed aggregate: the borrow
			# source at the call site is the auto-borrowed receiver.
			# `_return_origin` already recurses through HMethodCall to
			# the receiver and returns the receiver's ref-param origin
			# (or None for a local).  Wire that into the borrowed-
			# aggregate origin set so the MVP escape rule treats
			# `c.view()` on a local `c` the same way it treats explicit
			# `view_of(&c)` / `View(source = &c)`: empty origin set
			# → rule fires the "must derive from a reference parameter"
			# diagnostic.  Without this, an HMethodCall returning a
			# borrowed aggregate slips past the rule because the early
			# `not isinstance(expr, H.HCall)` bail returned None,
			# which the caller's loop treats as "no constraint."
			# See `work/borrow-origin-method-call-escape/notes.md`.
			# Bug R2, 0.31.41.
			if isinstance(expr, H.HMethodCall):
				receiver_origin = _return_origin(expr.receiver)
				if receiver_origin is None:
					# Receiver doesn't trace to a ref-param (typically a
					# local); empty set signals "no valid origin" so
					# the caller emits the MVP-escape diagnostic.
					return set()
				return {receiver_origin}
			if not isinstance(expr, H.HCall):
				return None
			layout = _struct_field_layout(expected_ty)
			if layout is None:
				return None
			field_names, field_types = layout
			out: set[int] = set()
			for idx, fty in enumerate(field_types):
				ftd = self.type_table.get(fty)
				if ftd.kind is not TypeKind.REF:
					continue
				arg_expr = _arg_for_field(expr, field_name=field_names[idx], field_index=idx)
				if arg_expr is None:
					return None
				origin = _return_origin(arg_expr)
				if origin is None:
					if isinstance(arg_expr, H.HBorrow):
						return set()
					if isinstance(arg_expr, H.HVar) and getattr(arg_expr, "binding_id", None) is not None:
						if arg_expr.binding_id in ref_origin_param:
							return set()
					return None
				out.add(origin)
			return out

		def _return_borrowed_aggregate_origins(expr: H.HExpr, expected_ty: TypeId) -> Optional[set[int]]:
			d = self.type_table.get(expected_ty)
			if isinstance(expr, H.HVar) and getattr(expr, "binding_id", None) is not None:
				origins_cached = borrowed_return_origins_by_binding.get(int(expr.binding_id))
				if origins_cached is not None:
					return set(origins_cached)
			if hasattr(H, "HMove") and isinstance(expr, getattr(H, "HMove")):
				return _return_borrowed_aggregate_origins(expr.subject, expected_ty)
			if hasattr(H, "HCopy") and isinstance(expr, getattr(H, "HCopy")):
				return _return_borrowed_aggregate_origins(expr.subject, expected_ty)
			if _is_borrowed_aggregate_type(expected_ty):
				return _borrowed_aggregate_origins(expr, expected_ty)
			if d.kind is not TypeKind.VARIANT:
				return None
			inst = self.type_table.get_variant_instance(expected_ty)
			if inst is None:
				return None
			if not isinstance(expr, H.HCall):
				return None
			ctor = _ctor_name(expr.fn)
			if ctor is None:
				return None
			arm = inst.arms_by_name.get(ctor)
			if arm is None or len(arm.field_types) != 1:
				return None
			inner_ty = arm.field_types[0]
			if not _is_borrowed_aggregate_type(inner_ty):
				return None
			inner_arg = _arg_for_field(
				expr,
				field_name=arm.field_names[0] if arm.field_names else "value",
				field_index=0,
			)
			if inner_arg is None:
				return None
			return _borrowed_aggregate_origins(inner_arg, inner_ty)

		def _return_type_carries_borrowed_aggregate(ty: TypeId) -> tuple[bool, bool]:
			if _is_borrowed_aggregate_type(ty):
				return True, _borrowed_aggregate_requires_mut_origin(ty)
			td = self.type_table.get(ty)
			if td.kind is not TypeKind.VARIANT:
				return False, False
			inst = self.type_table.get_variant_instance(ty)
			if inst is None:
				return False, False
			for arm in inst.arms:
				if len(arm.field_types) != 1:
					continue
				inner_ty = arm.field_types[0]
				if _is_borrowed_aggregate_type(inner_ty):
					return True, _borrowed_aggregate_requires_mut_origin(inner_ty)
			return False, False

		def _merge_borrowed_origin_maps(
			left: dict[int, Optional[set[int]]], right: dict[int, Optional[set[int]]]
		) -> dict[int, Optional[set[int]]]:
			out: dict[int, Optional[set[int]]] = {}
			for bid in sorted(set(left.keys()) | set(right.keys())):
				lv = left.get(bid)
				rv = right.get(bid)
				if lv is None or rv is None:
					out[bid] = None
					continue
				if lv == rv:
					out[bid] = set(lv)
				else:
					out[bid] = None
			return out

		def _infer_borrowed_return_origins(block: H.HBlock) -> dict[int, Optional[set[int]]]:
			def _expr_origins(
				expr: H.HExpr,
				expected_ty: TypeId,
				env: dict[int, Optional[set[int]]],
			) -> Optional[set[int]]:
				if isinstance(expr, H.HVar) and getattr(expr, "binding_id", None) is not None:
					v = env.get(int(expr.binding_id))
					if v is None:
						return None
					return set(v)
				if hasattr(H, "HMove") and isinstance(expr, getattr(H, "HMove")):
					return _expr_origins(expr.subject, expected_ty, env)
				if hasattr(H, "HCopy") and isinstance(expr, getattr(H, "HCopy")):
					return _expr_origins(expr.subject, expected_ty, env)
				return _return_borrowed_aggregate_origins(expr, expected_ty)

			def _walk(cur: H.HBlock, in_env: dict[int, Optional[set[int]]]) -> dict[int, Optional[set[int]]]:
				env: dict[int, Optional[set[int]]] = {k: (None if v is None else set(v)) for k, v in in_env.items()}
				for s in cur.statements:
					if isinstance(s, H.HLet) and s.binding_id is not None:
						bid = int(s.binding_id)
						ty = binding_types.get(bid)
						if ty is not None and _return_type_carries_borrowed_aggregate(ty)[0]:
							env[bid] = _expr_origins(s.value, ty, env)
					elif isinstance(s, H.HAssign) and isinstance(s.target, H.HVar) and getattr(s.target, "binding_id", None) is not None:
						bid = int(s.target.binding_id)
						ty = binding_types.get(bid)
						if ty is not None and _return_type_carries_borrowed_aggregate(ty)[0]:
							env[bid] = _expr_origins(s.value, ty, env)
					elif isinstance(s, H.HBlock):
						env = _walk(s, env)
					elif isinstance(s, H.HIf):
						then_env = _walk(s.then_block, env)
						else_env = _walk(s.else_block, env) if s.else_block is not None else env
						env = _merge_borrowed_origin_maps(then_env, else_env)
					elif isinstance(s, H.HTry):
						body_env = _walk(s.body, env)
						cur_env = body_env
						for arm in s.catches:
							arm_env = _walk(arm.block, env)
							cur_env = _merge_borrowed_origin_maps(cur_env, arm_env)
						env = cur_env
					elif isinstance(s, H.HLoop):
						loop_env = _walk(s.body, env)
						env = _merge_borrowed_origin_maps(env, loop_env)
					elif hasattr(H, "HUnsafeBlock") and isinstance(s, getattr(H, "HUnsafeBlock")):
						env = _walk(s.block, env)
				return env

			return _walk(block, {})

		borrowed_return_origins_by_binding = _infer_borrowed_return_origins(body)

		def _decl_and_sig_for_call(expr: H.HExpr) -> tuple[CallableDecl | None, FnSignature | None]:
			resolution = call_resolutions.get(getattr(expr, "node_id", None))
			if isinstance(resolution, MethodResolution):
				decl = resolution.decl
			elif isinstance(resolution, CallableDecl):
				decl = resolution
			else:
				decl = None
			if decl is None:
				return None, None
			return decl, signatures_by_id.get(decl.fn_id) if signatures_by_id is not None else None

		def _param_index_for_call(sig: FnSignature, *, arg_index: int | None = None, kw_name: str | None = None) -> Optional[int]:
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

		def _nonretaining_param_state(sig: FnSignature, param_index: int, *, fn_id: FunctionId | None = None) -> Optional[bool]:
			from lang.driftc.borrow_checker import EscapeLevel
			# Production (world-backed): reads from SemanticWorld overlay.
			if self.semantic_world is not None and fn_id is not None:
				pel = self.semantic_world.get_signature_annotation(fn_id, "param_escape_level")
				if pel is None:
					return None
				if param_index >= len(pel) or pel[param_index] is None:
					return None
				lvl = pel[param_index]
				if lvl in (EscapeLevel.IMMEDIATE, EscapeLevel.LOCAL, EscapeLevel.SCOPED):
					return True
				return False
			# Test-only fallback: no SemanticWorld available.
			if sig.param_escape_level is not None and 0 <= param_index < len(sig.param_escape_level):
				lvl = sig.param_escape_level[param_index]
				if lvl is not None:
					if lvl in (EscapeLevel.IMMEDIATE, EscapeLevel.LOCAL, EscapeLevel.SCOPED):
						return True
					return False
			return None

		def _check_borrowed_arg_boundary(
			*,
			arg_expr: H.HExpr,
			param_ty: Optional[TypeId],
			nonretaining_state: Optional[bool],
			retaining_default: bool,
			target_name: str,
			target_module: str | None,
			param_label: str,
			span: Span,
		) -> None:
			if param_ty is None:
				return
			if target_name == "drop_value":
				return
			if isinstance(arg_expr, H.HLambda):
				param_td = self.type_table.get(param_ty)
				should_reject = (nonretaining_state is False) or retaining_default
				if param_td.kind is not TypeKind.REF and should_reject and _lambda_captures_borrowed_aggregate(arg_expr):
					diagnostics.append(
						_tc_diag(
							message=(
								f"lambda capturing borrowed aggregate cannot escape through retaining {param_label} of '{target_name}' "
								"(generic/default-retaining boundary); require explicit non-retaining parameter"
							),
							severity="error",
							span=span,
						)
					)
				return
			arg_ty = expr_types.get(getattr(arg_expr, "node_id", None))
			if arg_ty is None and isinstance(arg_expr, H.HVar) and getattr(arg_expr, "binding_id", None) is not None:
				arg_ty = binding_types.get(arg_expr.binding_id)
			if arg_ty is None and hasattr(H, "HMove") and isinstance(arg_expr, getattr(H, "HMove")):
				subj = arg_expr.subject
				arg_ty = expr_types.get(getattr(subj, "node_id", None))
				if arg_ty is None and isinstance(subj, H.HVar) and getattr(subj, "binding_id", None) is not None:
					arg_ty = binding_types.get(subj.binding_id)
			if arg_ty is None and hasattr(H, "HCopy") and isinstance(arg_expr, getattr(H, "HCopy")):
				subj = arg_expr.subject
				arg_ty = expr_types.get(getattr(subj, "node_id", None))
				if arg_ty is None and isinstance(subj, H.HVar) and getattr(subj, "binding_id", None) is not None:
					arg_ty = binding_types.get(subj.binding_id)
			if arg_ty is None:
				return
			if not _is_borrowed_aggregate_type(arg_ty):
				return
			param_td = self.type_table.get(param_ty)
			if param_td.kind is TypeKind.REF:
				return
			if nonretaining_state is True:
				return
			should_reject = (nonretaining_state is False) or retaining_default
			if not should_reject:
				return
			diagnostics.append(
				_tc_diag(
					message=(
						f"borrowed aggregate argument cannot flow through retaining {param_label} of '{target_name}' "
						"(generic/default-retaining boundary); require explicit non-retaining parameter"
					),
					severity="error",
					span=span,
				)
			)

		def _check_explicit_move_required_at_call_arg(
			*,
			arg_expr: H.HExpr,
			param_ty: Optional[TypeId],
			target_name: str,
			param_label: str,
			span: Span,
		) -> None:
			"""Enforce Drift's explicit-ownership-transfer rule at by-
			value owned call-arg slots.

			Per `doc/design/drift-lang-spec.md` §1.3: a bare named
			non-`Copy` owner at a by-value call-arg slot is a compile
			error.  Users must write `move <x>` (or `copy x` for Copy
			types, `share x` for Share types, `&x` / `&mut x` for
			borrows) to make the ownership intent explicit.  Owned
			temporaries (HCall, HArrayLiteral, ctor calls, etc.) at
			the same slot remain accepted — there is no named source
			binding to protect.

			This helper is the type-check-time gate that lands the
			rule UNIFORMLY at every call-arg position.  Pre-0.33.7
			the rule was enforced ONLY at statement-form (via the MIR
			validator's friendly diag) while value-position call args
			(`val r = consume(x);`, `val r = wrap(consume(x));`)
			silently emitted `MoveOut` in `_lower_call_arg`.  The
			validator only catches `LoadLocal` / `LoadRef` sources;
			moving the gate up to type-check time closes the
			asymmetry without touching MIR lowering.

			Gating contract:
			  * REF params (`&T`, `&mut T`) → return.  Auto-borrow
			    / auto-mut-borrow at call sites is intentional and
			    well-defined; ownership does not transfer.
			  * Param type is a TYPEVAR (generic) → return.  Defer
			    the check to instantiation; the instantiated call
			    sites get the check.
			  * Arg is anything OTHER than a bare `HVar`/projection-
			    free `HPlaceExpr` of a binding (e.g. `HMove`,
			    `HCopy`, `HBorrow`, `HCall`, `HField`, `HIndex`,
			    `HArrayLiteral`, literal) → return.  Those forms
			    already encode the source's transfer intent
			    explicitly (or are owned temporaries with no named
			    source binding to protect).  A non-Copy field of an owned
			    value is rejected by `_check_owned_field_call_operands`.
			  * Arg's binding type is `Copy` → return.  Implicit
			    duplication is the documented Copy behavior.
			  * `_implicit_const_share_marks` already covers the
			    arg's `node_id` → return.  Phase 5 auto-`ConstShare`
			    duplication is a permitted implicit duplication
			    path; the parent slot wraps the marked node into
			    `Share::share(&x)`.
			  * Otherwise → emit the friendly
			    `cannot copy 'X': type 'T' is not Copy (use move X)`
			    diagnostic.

			Pinned by
			`lang/tests/driver/test_value_position_call_arg_bare_hvar_rejected.py`
			(value-position) and the pre-existing
			`test_use_move_call_arg_friendly_diag.py` (statement-
			position; still relies on the MIR validator's
			downstream check as a defense-in-depth backstop).
			"""
			if param_ty is None:
				return
			param_td = self.type_table.get(param_ty)
			if param_td.kind is TypeKind.REF:
				return
			if param_td.kind is TypeKind.TYPEVAR:
				return
			# Unwrap a projection-free HPlaceExpr to its HVar base.
			base = arg_expr
			if hasattr(H, "HPlaceExpr") and isinstance(arg_expr, getattr(H, "HPlaceExpr")):
				if getattr(arg_expr, "projections", None):
					return
				base = arg_expr.base
			if not isinstance(base, H.HVar):
				return
			# Phase 5 implicit ConstShare duplication marker — if
			# the type-checker already accepted this node for
			# implicit duplication, do not re-emit "use move".
			if getattr(base, "node_id", None) in _implicit_const_share_marks:
				return
			bid = getattr(base, "binding_id", None)
			arg_ty: TypeId | None = None
			if bid is not None:
				arg_ty = binding_types.get(int(bid))
			if arg_ty is None:
				arg_ty = expr_types.get(getattr(base, "node_id", None))
			if arg_ty is None:
				return
			arg_td = self.type_table.get(arg_ty)
			if arg_td.kind is TypeKind.REF:
				return
			if arg_td.kind is TypeKind.TYPEVAR:
				return
			copy_status = self.type_table.copy_status(arg_ty)
			if copy_status is True:
				return
			if copy_status is None:
				return
			user_name = user_facing_binding_name(base.name) if base.name else base.name
			pretty = self._pretty_type_name(arg_ty, current_module=current_module_name)
			msg = (
				f"cannot copy '{user_name}': type '{pretty}' is not "
				f"Copy (use move {user_name})"
			)
			diagnostics.append(
				_tc_diag(
					message=msg,
					severity="error",
					span=span,
				)
			)

		def _check_call_expr_boundaries(expr: H.HExpr) -> None:
			if isinstance(expr, H.HCall):
				decl, sig = _decl_and_sig_for_call(expr)
				if decl is not None and sig is not None:
					for idx, arg in enumerate(expr.args):
						param_index = _param_index_for_call(sig, arg_index=idx)
						param_ty = None
						param_label = f"parameter #{param_index}" if param_index is not None else "parameter"
						nonret_state: Optional[bool] = None
						retaining_default = False
						if param_index is not None and sig.param_type_ids and param_index < len(sig.param_type_ids):
							param_ty = sig.param_type_ids[param_index]
							nonret_state = _nonretaining_param_state(sig, param_index, fn_id=getattr(decl, "fn_id", None) if decl is not None else None)
							retaining_default = self.type_table.get(param_ty).kind is TypeKind.TYPEVAR
							if sig.param_names and param_index < len(sig.param_names):
								param_label = f"parameter '{sig.param_names[param_index]}'"
						_check_borrowed_arg_boundary(
							arg_expr=arg,
							param_ty=param_ty,
							nonretaining_state=nonret_state,
							retaining_default=retaining_default,
							target_name=decl.fn_id.name,
							target_module=decl.fn_id.module,
							param_label=param_label,
							span=getattr(arg, "loc", getattr(expr, "loc", Span())),
						)
						_check_explicit_move_required_at_call_arg(
							arg_expr=arg,
							param_ty=param_ty,
							target_name=decl.fn_id.name,
							param_label=param_label,
							span=getattr(arg, "loc", getattr(expr, "loc", Span())),
						)
					for kw in expr.kwargs:
						param_index = _param_index_for_call(sig, kw_name=kw.name)
						param_ty = None
						param_label = f"parameter #{param_index}" if param_index is not None else "parameter"
						nonret_state: Optional[bool] = None
						retaining_default = False
						if param_index is not None and sig.param_type_ids and param_index < len(sig.param_type_ids):
							param_ty = sig.param_type_ids[param_index]
							nonret_state = _nonretaining_param_state(sig, param_index, fn_id=getattr(decl, "fn_id", None) if decl is not None else None)
							retaining_default = self.type_table.get(param_ty).kind is TypeKind.TYPEVAR
							if sig.param_names and param_index < len(sig.param_names):
								param_label = f"parameter '{sig.param_names[param_index]}'"
						_check_borrowed_arg_boundary(
							arg_expr=kw.value,
							param_ty=param_ty,
							nonretaining_state=nonret_state,
							retaining_default=retaining_default,
							target_name=decl.fn_id.name,
							target_module=decl.fn_id.module,
							param_label=param_label,
							span=getattr(kw.value, "loc", getattr(expr, "loc", Span())),
						)
						_check_explicit_move_required_at_call_arg(
							arg_expr=kw.value,
							param_ty=param_ty,
							target_name=decl.fn_id.name,
							param_label=param_label,
							span=getattr(kw.value, "loc", getattr(expr, "loc", Span())),
						)
					return
				call_info = call_info_by_callsite_id.get(getattr(expr, "callsite_id", None))
				if call_info is None:
					return
				if call_info.target.kind is CallTargetKind.INDIRECT:
					# Function-value / callable call (`f(x)` where `f` is
					# a function VALUE).  `_decl_and_sig_for_call` returns
					# (None, None) for these (no declared callee), so the
					# decl/sig path above is skipped.  Lowering routes the
					# args through `_lower_indirect_call` ->
					# `_lower_call_arg`, which would silent-move a bare
					# non-Copy HVar — the same explicit-ownership-transfer
					# hole this patch closes.  Gate the args here using the
					# resolved indirect-call signature's param types.
					_indirect_param_types = list(call_info.sig.param_types)
					for idx, arg in enumerate(expr.args):
						param_ty = _indirect_param_types[idx] if idx < len(_indirect_param_types) else None
						_check_explicit_move_required_at_call_arg(
							arg_expr=arg,
							param_ty=param_ty,
							target_name="callable",
							param_label=f"parameter #{idx}",
							span=getattr(arg, "loc", getattr(expr, "loc", Span())),
						)
					for kw in expr.kwargs:
						_check_explicit_move_required_at_call_arg(
							arg_expr=kw.value,
							param_ty=None,
							target_name="callable",
							param_label=f"parameter '{kw.name}'",
							span=getattr(kw.value, "loc", getattr(expr, "loc", Span())),
						)
					return
				if call_info.target.kind is CallTargetKind.CONSTRUCTOR:
					# Struct / variant constructor (`Config(ap)`,
					# `Some(ap)`).  `_decl_and_sig_for_call` returns
					# (None, None) for constructors, so the decl/sig path
					# above is skipped.  Constructor args lower through
					# `_lower_constructor_call` -> `_lower_call_arg`, which
					# would silent-move a bare non-Copy HVar into the field
					# slot — the same explicit-ownership-transfer hole this
					# patch closes for plain calls.  Spec §1.3 names
					# constructors explicitly: a bare named non-Copy owner
					# is never silently transferred into a field; the source
					# must spell `move x`.
					#
					# `call_info.sig.param_types` holds the field types in
					# FIELD order; `target.ctor_arg_field_indices` maps each
					# arg to its field index in the resolver's construction
					# order (positional args first, else keyword args — the
					# two are mutually exclusive at a constructor call).
					# Combine the args in that same order and resolve each
					# slot's field type, mirroring `_lower_constructor_call`.
					_ctor_field_types = list(call_info.sig.param_types)
					_ctor_field_indices = call_info.target.ctor_arg_field_indices
					_ctor_args = list(expr.args) + [kw.value for kw in expr.kwargs]
					if _ctor_field_indices is not None and len(_ctor_field_indices) == len(_ctor_args):
						for _i, _arg in enumerate(_ctor_args):
							_field_idx = _ctor_field_indices[_i]
							if _field_idx < 0 or _field_idx >= len(_ctor_field_types):
								continue
							_check_explicit_move_required_at_call_arg(
								arg_expr=_arg,
								param_ty=_ctor_field_types[_field_idx],
								target_name="constructor",
								param_label=f"field #{_field_idx}",
								span=getattr(_arg, "loc", getattr(expr, "loc", Span())),
							)
					return
				if call_info.target.kind is not CallTargetKind.INTRINSIC:
					return
				if call_info.target.intrinsic not in {
					IntrinsicKind.CALLBACK0,
					IntrinsicKind.CALLBACK1,
					IntrinsicKind.CALLBACK2,
					IntrinsicKind.CALLBACK_THROW0,
					IntrinsicKind.CALLBACK_THROW1,
					IntrinsicKind.CALLBACK_THROW2,
				}:
					return
				target_name = call_info.target.intrinsic.name if call_info.target.intrinsic is not None else "intrinsic"
				param_types = list(call_info.sig.param_types)
				for idx, arg in enumerate(expr.args):
					param_ty = param_types[idx] if idx < len(param_types) else None
					_check_borrowed_arg_boundary(
						arg_expr=arg,
						param_ty=param_ty,
						nonretaining_state=None,
						retaining_default=True,
						target_name=target_name,
						target_module=None,
						param_label=f"parameter #{idx}",
						span=getattr(arg, "loc", getattr(expr, "loc", Span())),
					)
				for kw in expr.kwargs:
					_check_borrowed_arg_boundary(
						arg_expr=kw.value,
						param_ty=None,
						nonretaining_state=None,
						retaining_default=False,
						target_name=target_name,
						target_module=None,
						param_label=f"parameter '{kw.name}'",
						span=getattr(kw.value, "loc", getattr(expr, "loc", Span())),
					)
			elif isinstance(expr, H.HMethodCall):
				decl, sig = _decl_and_sig_for_call(expr)
				if decl is not None and sig is not None:
					recv_param_ty = None
					recv_nonret_state: Optional[bool] = None
					recv_retaining_default = False
					if sig.is_method and sig.param_type_ids and len(sig.param_type_ids) > 0:
						recv_param_ty = sig.param_type_ids[0]
						recv_nonret_state = _nonretaining_param_state(sig, 0, fn_id=getattr(decl, "fn_id", None) if decl is not None else None)
						recv_retaining_default = self.type_table.get(recv_param_ty).kind is TypeKind.TYPEVAR
					_check_borrowed_arg_boundary(
						arg_expr=expr.receiver,
						param_ty=recv_param_ty,
						nonretaining_state=recv_nonret_state,
						retaining_default=recv_retaining_default,
						target_name=decl.fn_id.name,
						target_module=decl.fn_id.module,
						param_label="receiver parameter",
						span=getattr(expr.receiver, "loc", getattr(expr, "loc", Span())),
					)
					for idx, arg in enumerate(expr.args):
						param_index = _param_index_for_call(sig, arg_index=idx)
						param_ty = None
						param_label = f"parameter #{param_index}" if param_index is not None else "parameter"
						nonret_state: Optional[bool] = None
						retaining_default = False
						if param_index is not None and sig.param_type_ids and param_index < len(sig.param_type_ids):
							param_ty = sig.param_type_ids[param_index]
							nonret_state = _nonretaining_param_state(sig, param_index, fn_id=getattr(decl, "fn_id", None) if decl is not None else None)
							retaining_default = self.type_table.get(param_ty).kind is TypeKind.TYPEVAR
							if sig.param_names and param_index < len(sig.param_names):
								param_label = f"parameter '{sig.param_names[param_index]}'"
						_check_borrowed_arg_boundary(
							arg_expr=arg,
							param_ty=param_ty,
							nonretaining_state=nonret_state,
							retaining_default=retaining_default,
							target_name=decl.fn_id.name,
							target_module=decl.fn_id.module,
							param_label=param_label,
							span=getattr(arg, "loc", getattr(expr, "loc", Span())),
						)
						_check_explicit_move_required_at_call_arg(
							arg_expr=arg,
							param_ty=param_ty,
							target_name=decl.fn_id.name,
							param_label=param_label,
							span=getattr(arg, "loc", getattr(expr, "loc", Span())),
						)
					for kw in expr.kwargs:
						param_index = _param_index_for_call(sig, kw_name=kw.name)
						param_ty = None
						param_label = f"parameter #{param_index}" if param_index is not None else "parameter"
						nonret_state: Optional[bool] = None
						retaining_default = False
						if param_index is not None and sig.param_type_ids and param_index < len(sig.param_type_ids):
							param_ty = sig.param_type_ids[param_index]
							nonret_state = _nonretaining_param_state(sig, param_index, fn_id=getattr(decl, "fn_id", None) if decl is not None else None)
							retaining_default = self.type_table.get(param_ty).kind is TypeKind.TYPEVAR
							if sig.param_names and param_index < len(sig.param_names):
								param_label = f"parameter '{sig.param_names[param_index]}'"
						_check_borrowed_arg_boundary(
							arg_expr=kw.value,
							param_ty=param_ty,
							nonretaining_state=nonret_state,
							retaining_default=retaining_default,
							target_name=decl.fn_id.name,
							target_module=decl.fn_id.module,
							param_label=param_label,
							span=getattr(kw.value, "loc", getattr(expr, "loc", Span())),
						)
						_check_explicit_move_required_at_call_arg(
							arg_expr=kw.value,
							param_ty=param_ty,
							target_name=decl.fn_id.name,
							param_label=param_label,
							span=getattr(kw.value, "loc", getattr(expr, "loc", Span())),
						)
					return
				call_info = call_info_by_callsite_id.get(getattr(expr, "callsite_id", None))
				if call_info is None:
					return
				if call_info.target.kind is CallTargetKind.INDIRECT:
					# Interface-method dispatch (`t.take(x)` where `t` is an
					# interface value) and indirect method dispatch both
					# carry an INDIRECT target and lower their NON-receiver
					# args through `_lower_iface_call` / `_lower_indirect_call`
					# -> `_lower_call_arg` (which would silent-move a bare
					# non-Copy HVar).  `_decl_and_sig_for_call` returns
					# (None, None) for these (no concrete decl), so the
					# declared-method path above is skipped.  Gate the args
					# here.  The indirect/iface call sig indexes args
					# directly (`sig.param_types[idx]`, NO receiver offset --
					# matches `_lower_iface_call`).
					_indirect_param_types = list(call_info.sig.param_types)
					for idx, arg in enumerate(expr.args):
						param_ty = _indirect_param_types[idx] if idx < len(_indirect_param_types) else None
						_check_explicit_move_required_at_call_arg(
							arg_expr=arg,
							param_ty=param_ty,
							target_name=expr.method_name,
							param_label=f"parameter #{idx}",
							span=getattr(arg, "loc", getattr(expr, "loc", Span())),
						)
					return
				if call_info.target.kind is not CallTargetKind.INTRINSIC:
					return
				intr_name = call_info.target.intrinsic.name if call_info.target.intrinsic is not None else "intrinsic"
				param_types = list(call_info.sig.param_types)
				if param_types:
					_check_borrowed_arg_boundary(
						arg_expr=expr.receiver,
						param_ty=param_types[0],
						nonretaining_state=None,
						retaining_default=True,
						target_name=intr_name,
						target_module=None,
						param_label="receiver parameter",
						span=getattr(expr.receiver, "loc", getattr(expr, "loc", Span())),
					)
				for idx, arg in enumerate(expr.args):
					param_ty = param_types[idx + 1] if idx + 1 < len(param_types) else None
					_check_borrowed_arg_boundary(
						arg_expr=arg,
						param_ty=param_ty,
						nonretaining_state=None,
						retaining_default=True,
						target_name=intr_name,
						target_module=None,
						param_label=f"parameter #{idx + 1}",
						span=getattr(arg, "loc", getattr(expr, "loc", Span())),
					)
					_check_explicit_move_required_at_call_arg(
						arg_expr=arg,
						param_ty=param_ty,
						target_name=intr_name,
						param_label=f"parameter #{idx + 1}",
						span=getattr(arg, "loc", getattr(expr, "loc", Span())),
					)
			elif hasattr(H, "HInvoke") and isinstance(expr, getattr(H, "HInvoke")):
				# Function-value / callable invocation (`fn_value(x)`,
				# `cb.call(...)` lowered to HInvoke, etc.).  Lowering
				# routes HInvoke args through `_lower_call_arg`, which
				# would emit a silent `MoveOut` for a bare non-Copy
				# HVar — same explicit-ownership-transfer hole this
				# patch closes for HCall / HMethodCall.  Gate the
				# positional + keyword args here at type-check time
				# using the resolved call signature's param types.
				call_info = call_info_by_callsite_id.get(getattr(expr, "callsite_id", None))
				if call_info is None:
					return
				param_types = list(call_info.sig.param_types)
				for idx, arg in enumerate(expr.args):
					param_ty = param_types[idx] if idx < len(param_types) else None
					_check_explicit_move_required_at_call_arg(
						arg_expr=arg,
						param_ty=param_ty,
						target_name="callable",
						param_label=f"parameter #{idx}",
						span=getattr(arg, "loc", getattr(expr, "loc", Span())),
					)
				for kw in getattr(expr, "kwargs", []) or []:
					_check_explicit_move_required_at_call_arg(
						arg_expr=kw.value,
						param_ty=None,
						target_name="callable",
						param_label=f"parameter '{kw.name}'",
						span=getattr(kw.value, "loc", getattr(expr, "loc", Span())),
					)

		def _walk_expr_for_borrowed_boundaries(expr: H.HExpr) -> None:
			_check_call_expr_boundaries(expr)
			if isinstance(expr, H.HCall):
				_walk_expr_for_borrowed_boundaries(expr.fn)
				for a in expr.args:
					_walk_expr_for_borrowed_boundaries(a)
				for kw in expr.kwargs:
					_walk_expr_for_borrowed_boundaries(kw.value)
			elif isinstance(expr, H.HMethodCall):
				_walk_expr_for_borrowed_boundaries(expr.receiver)
				for a in expr.args:
					_walk_expr_for_borrowed_boundaries(a)
				for kw in expr.kwargs:
					_walk_expr_for_borrowed_boundaries(kw.value)
			elif hasattr(H, "HInvoke") and isinstance(expr, getattr(H, "HInvoke")):
				_walk_expr_for_borrowed_boundaries(expr.callee)
				for a in expr.args:
					_walk_expr_for_borrowed_boundaries(a)
				for kw in expr.kwargs:
					_walk_expr_for_borrowed_boundaries(kw.value)
			elif isinstance(expr, H.HBinary):
				_walk_expr_for_borrowed_boundaries(expr.left)
				_walk_expr_for_borrowed_boundaries(expr.right)
			elif isinstance(expr, H.HUnary):
				_walk_expr_for_borrowed_boundaries(expr.expr)
			elif isinstance(expr, H.HTernary):
				_walk_expr_for_borrowed_boundaries(expr.cond)
				_walk_expr_for_borrowed_boundaries(expr.then_expr)
				_walk_expr_for_borrowed_boundaries(expr.else_expr)
			elif isinstance(expr, H.HArrayLiteral):
				for el in expr.elements:
					_walk_expr_for_borrowed_boundaries(el)
			elif isinstance(expr, H.HMatchExpr):
				_walk_expr_for_borrowed_boundaries(expr.scrutinee)
				for arm in expr.arms:
					# E-population shape-2 fix (2026-07-13): statement-form
					# arm BODIES were never walked, so every call inside a
					# match arm escaped the explicit-move gate and the
					# borrowed-arg boundary checks — a bare non-Copy binder
					# at a by-value arg was then silently consumed by
					# `_lower_call_arg`'s internal MoveOut backstop and the
					# next use read zero-backed storage.
					if getattr(arm, "block", None) is not None:
						_walk_block_for_borrowed_boundaries(arm.block)
					if arm.result is not None:
						_walk_expr_for_borrowed_boundaries(arm.result)

		def _walk_block_for_borrowed_boundaries(block: H.HBlock) -> None:
			for s in block.statements:
				if isinstance(s, H.HLet):
					_walk_expr_for_borrowed_boundaries(s.value)
				elif isinstance(s, H.HAssign):
					_walk_expr_for_borrowed_boundaries(s.target)
					_walk_expr_for_borrowed_boundaries(s.value)
				elif isinstance(s, H.HExprStmt):
					_walk_expr_for_borrowed_boundaries(s.expr)
				elif isinstance(s, H.HReturn):
					if s.value is not None:
						_walk_expr_for_borrowed_boundaries(s.value)
				elif isinstance(s, H.HIf):
					_walk_expr_for_borrowed_boundaries(s.cond)
					_walk_block_for_borrowed_boundaries(s.then_block)
					if s.else_block is not None:
						_walk_block_for_borrowed_boundaries(s.else_block)
				elif isinstance(s, H.HLoop):
					_walk_block_for_borrowed_boundaries(s.body)
				elif isinstance(s, H.HTry):
					_walk_block_for_borrowed_boundaries(s.body)
					for arm in s.catches:
						_walk_block_for_borrowed_boundaries(arm.block)
				elif isinstance(s, H.HBlock):
					_walk_block_for_borrowed_boundaries(s)
				elif hasattr(H, "HUnsafeBlock") and isinstance(s, getattr(H, "HUnsafeBlock")):
					_walk_block_for_borrowed_boundaries(s.block)

		_walk_block_for_borrowed_boundaries(body)

		# A consume intrinsic takes its operand by value like any other callee: a
		# bare named non-Copy owner is an error, `move` spells the transfer (spec
		# §1.3).  Its declared parameter is the type variable `T`, so the
		# declared-callee gate above defers it; the resolved parameter types of the
		# call site decide here.  In a generic body `T` stays deferred to the
		# instantiation.  The calls come from `_walk_implicit_cs`, which reaches
		# every nested expression and lambda body.
		for _consume_call in _consume_intrinsic_calls:
			_consume_info = call_info_by_callsite_id[int(_consume_call.callsite_id)]
			for _arg, _param_ty in zip(_consume_call.args, _consume_info.sig.param_types):
				_check_explicit_move_required_at_call_arg(
					arg_expr=_arg,
					param_ty=_param_ty,
					target_name=_consume_info.target.intrinsic.value,
					param_label="parameter",
					span=getattr(_arg, "loc", getattr(_consume_call, "loc", Span())),
				)

		# MVP escape policy: reference returns must be derived from a single
		# reference parameter.
		if return_type is not None and self.type_table.get(return_type).kind is TypeKind.REF:

			def _walk_returns(block: H.HBlock, out: List[tuple[Optional[int], Span]]) -> None:
				for s in block.statements:
					if isinstance(s, H.HReturn) and s.value is not None:
						out.append((_return_origin(s.value), getattr(s, "loc", getattr(s.value, "loc", Span()))))
					elif isinstance(s, H.HIf):
						_walk_returns(s.then_block, out)
						if s.else_block:
							_walk_returns(s.else_block, out)
					elif isinstance(s, H.HLoop):
						_walk_returns(s.body, out)
					elif isinstance(s, H.HTry):
						_walk_returns(s.body, out)
						for arm in s.catches:
							_walk_returns(arm.block, out)

			returns: List[tuple[Optional[int], Span]] = []
			_walk_returns(body, returns)

			# Determine the single allowed origin param (if any).
			origin_param: Optional[int] = None
			for origin, span in returns:
				if origin is None:
					diagnostics.append(
						_tc_diag(
							message="reference return must be derived from a reference parameter (MVP escape rule)",
							severity="error",
							span=span,
						)
					)
					continue
				if self.type_table.get(return_type).ref_mut and not binding_param_ref_mut.get(origin, False):
					diagnostics.append(
						_tc_diag(
							message="mutable reference return must derive from an &mut parameter",
							severity="error",
							span=span,
						)
					)
				if origin_param is None:
					origin_param = origin
				elif origin != origin_param:
					diagnostics.append(
						_tc_diag(
							message="reference return must derive from a single reference parameter (cannot return from different params)",
							severity="error",
							span=span,
						)
					)

		# MVP borrowed-aggregate return policy:
		# - return must derive from reference parameter provenance
		# - exactly one origin parameter is allowed
		# - mutable borrowed fields require origin from an &mut parameter
		if return_type is not None:
			carries_borrowed_aggregate, requires_mut_origin = _return_type_carries_borrowed_aggregate(return_type)
			if carries_borrowed_aggregate:
				returns2: List[tuple[Optional[set[int]], Span]] = []

				def _walk_returns_borrowed(block: H.HBlock, out: List[tuple[Optional[set[int]], Span]]) -> None:
					for s in block.statements:
						if isinstance(s, H.HReturn) and s.value is not None:
							out.append(
								(
									_return_borrowed_aggregate_origins(s.value, return_type),
									getattr(s, "loc", getattr(s.value, "loc", Span())),
								)
							)
						elif isinstance(s, H.HIf):
							_walk_returns_borrowed(s.then_block, out)
							if s.else_block:
								_walk_returns_borrowed(s.else_block, out)
						elif isinstance(s, H.HLoop):
							_walk_returns_borrowed(s.body, out)
						elif isinstance(s, H.HTry):
							_walk_returns_borrowed(s.body, out)
							for arm in s.catches:
								_walk_returns_borrowed(arm.block, out)

				_walk_returns_borrowed(body, returns2)
				for origins, span in returns2:
					if origins is None:
						continue
					if len(origins) == 0:
						diagnostics.append(
							_tc_diag(
								message="borrowed aggregate return must derive from a reference parameter (MVP escape rule)",
								severity="error",
								span=span,
							)
						)
						continue
					if len(origins) != 1:
						diagnostics.append(
							_tc_diag(
								message="borrowed aggregate return must derive from a single reference parameter (cannot return from different params)",
								severity="error",
								span=span,
							)
						)
						continue
					origin = next(iter(origins))
					if requires_mut_origin and not binding_param_ref_mut.get(origin, False):
						diagnostics.append(
							_tc_diag(
								message="borrowed aggregate return with mutable references must derive from an &mut parameter",
								severity="error",
								span=span,
							)
						)

		for d in diagnostics:
			self._stamp_diag_phase(d)
		return TypeCheckResult(
			typed_fn=typed,
			# Detach the owned (_TxnList) sink into a plain list — the
			# result must not retain the transaction wrapper (see the
			# TypedFn detach note above).
			diagnostics=list(diagnostics),
			deferred_guard_diags=deferred_guard_diags,
			guard_outcomes=guard_outcomes,
		)

	def _alloc_param_id(self) -> ParamId:
		pid = self._next_binding_id
		self._next_binding_id += 1
		return pid

	def _alloc_local_id(self) -> LocalId:
		lid = self._next_binding_id
		self._next_binding_id += 1
		return lid


def validate_entrypoint(
	signatures_by_id: Mapping[FunctionId, FnSignature],
	type_table: TypeTable,
	diagnostics: list[Diagnostic],
	*,
	entry_module: str,
	entry_name: str,
	require_pub: bool = True,
) -> None:
	entry_defs: list[tuple[FunctionId, FnSignature]] = []
	for fn_id, sig in signatures_by_id.items():
		if sig.is_method:
			continue
		if fn_id.name != entry_name:
			continue
		if fn_id.module != entry_module:
			continue
		entry_defs.append((fn_id, sig))

	if not entry_defs:
		entry_label = entry_name
		missing_entry_span = Span()
		for _fid, sig in signatures_by_id.items():
			cand = Span.from_loc(getattr(sig, "loc", None))
			if cand.line is not None and cand.column is not None:
				missing_entry_span = cand
				break
		diagnostics.append(
			_tc_diag(
				message=f"missing entry point '{entry_label}' for code generation",
				severity="error",
				phase="typecheck",
				span=missing_entry_span,
			)
		)
		return

	def _span_for_sig(sig: FnSignature) -> Span:
		return Span.from_loc(getattr(sig, "loc", None))

	if len(entry_defs) > 1:
		first_id, first_sig = entry_defs[0]
		first_span = _span_for_sig(first_sig)
		for fn_id, sig in entry_defs[1:]:
			diagnostics.append(
				_tc_diag(
					message=f"duplicate entry point definition for '{entry_module}::{entry_name}'",
					severity="error",
					phase="typecheck",
					span=_span_for_sig(sig),
				)
			)
			diagnostics.append(
				_tc_diag(
					message="previous definition of 'main' is here",
					severity="note",
					phase="typecheck",
					span=first_span,
				)
			)
		return

	fn_id, sig = entry_defs[0]
	int_id = type_table.ensure_int()
	string_id = type_table.ensure_string()

	if require_pub and not bool(getattr(sig, "is_pub", False)):
		diagnostics.append(
			_tc_diag(
				message=f"entrypoint {entry_name} must be declared pub",
				severity="error",
				phase="typecheck",
				span=_span_for_sig(sig),
				notes=["declare the app entrypoint as 'pub fn main'"],
			)
		)

	ret_id = sig.return_type_id
	if ret_id is None and sig.return_type is not None:
		ret_id = resolve_opaque_type(sig.return_type, type_table, module_id=sig.module)
	param_ids = sig.param_type_ids
	if param_ids is None and sig.param_types is not None:
		param_ids = [resolve_opaque_type(p, type_table, module_id=sig.module) for p in sig.param_types]
	if param_ids is None:
		param_ids = []

	if ret_id != int_id:
		diagnostics.append(
			_tc_diag(
				message=f"entrypoint {entry_name} must return Int",
				severity="error",
				phase="typecheck",
				span=_span_for_sig(sig),
			)
		)

	params = list(param_ids or [])
	param_names = list(sig.param_names or [])
	if params:
		valid = False
		if len(params) == 1 and len(param_names) == 1 and param_names[0] == "argv":
			td = type_table.get(params[0])
			if td.kind is TypeKind.ARRAY and td.param_types and td.param_types[0] == string_id:
				valid = True
		if not valid:
			diagnostics.append(
				_tc_diag(
					message=f"entrypoint {entry_name} has invalid signature; expected fn() or fn(argv: Array<String>)",
					severity="error",
					phase="typecheck",
					span=_span_for_sig(sig),
				)
			)

	if sig.declared_can_throw is not False:
		diagnostics.append(
			_tc_diag(
				message=f"entrypoint {entry_name} must be declared nothrow (uncaught exceptions are not supported yet)",
				severity="error",
				phase="typecheck",
				span=_span_for_sig(sig),
				notes=["add 'nothrow' to main or handle failures explicitly"],
			)
		)


def validate_entrypoint_main(
	signatures_by_id: Mapping[FunctionId, FnSignature],
	type_table: TypeTable,
	diagnostics: list[Diagnostic],
	*,
	require_pub: bool = True,
) -> None:
	validate_entrypoint(
		signatures_by_id,
		type_table,
		diagnostics,
		entry_module="main",
		entry_name="main",
		require_pub=require_pub,
	)
