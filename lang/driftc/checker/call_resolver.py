from __future__ import annotations

import os
import sys

from dataclasses import dataclass, replace
from typing import Callable, Optional

from lang.driftc.infer import InferContext, InferError, InferErrorKind, InferResult
from lang.driftc import debug as drift_debug
from lang.driftc.checker import FnSignature, user_facing_binding_name
from lang.driftc.core.types_core import (
	FunctionId,
	GenericTypeExpr,
	TypeId,
	TypeKind,
	TypeParamId,
)
from lang.driftc.core.function_id import FunctionId, FunctionRefId, FunctionRefKind, method_wrapper_id
from lang.driftc.core.type_subst import Subst, apply_subst
from lang.driftc.checker import TypeParam
from lang.driftc.stage1.call_info import CallInfo, CallSig, CallTarget, CallTargetKind, IntrinsicKind
from lang.driftc.method_registry import CallableDecl, CallableSignature, CallableTemplateSignature, CallableKind, Visibility, SelfMode
from lang.driftc.checker.unsafe_gate import check_unsafe_call
from lang.driftc.traits.linked_world import BOOL_TRUE
from lang.driftc.traits.solver import Env as TraitEnv, Obligation, ObligationOrigin, ObligationOriginKind, ProofFailure, ProofFailureReason, ProofStatus, prove_expr, prove_obligation
from lang.driftc.traits.world import TraitKey
from lang.driftc.trait_index import TraitImplCandidate
from lang.driftc.traits.world import normalize_type_key, trait_key_from_expr, type_key_from_typeid
from lang.driftc.method_resolver import MethodResolution, ResolutionError
from lang.driftc.parser import ast as parser_ast
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.node_ids import default_should_descend, iter_hir_walk
from lang.driftc.stage1.place_expr import place_expr_from_lvalue_expr
from lang.driftc.core.span import Span
from lang.driftc.call_contract import CtorFieldSpec, ctor_call_issues, call_kwargs_issues, ARRAY_METHOD_ARITY_TABLE, ARRAY_MUTATING_METHODS, ARRAY_READING_METHODS
from lang.driftc.core.type_resolve_common import FIXED_WIDTH_TYPE_NAMES, resolve_opaque_type


def _type_user_arg(type_expr, arg, expected_type: TypeId | None = None) -> TypeId:
	"""Type a USER-WRITTEN expression that appears in a VALUE ARGUMENT position —
	a call/constructor argument, a keyword-argument value, or a constructor
	field.  (Method RECEIVERS go through `_type_user_receiver`, which applies the
	value contract only to a direct control-flow receiver.)

	Such an expression is semantically a VALUE: `used_as_value=True`, so a
	value-control-flow expression (a `match` / ternary) in this position
	types to its arm/branch RESULT rather than collapsing to Void.  Its
	ownership-USE accounting (the Copy-value requirement / the move) is
	DEFERRED to autoborrow: `defer_value_use=True`, so re-typing the same
	argument during overload resolution never consumes it.

	This is the single source of the value-context contract for user
	arguments.  Routing every real argument/kwarg/field through it keeps the
	whole call-resolution family from drifting back to the wrong
	`used_as_value=False` spelling (which reads as "statement / non-value
	inspection" and is reserved for places, assignment targets, scrutinees,
	and explicitly documented synthesized probes)."""
	return type_expr(arg, expected_type=expected_type, used_as_value=True, defer_value_use=True)


def _is_value_cf_receiver(expr) -> bool:
	"""A DIRECT value-control-flow receiver (match / ternary / try / unsafe-
	block) types to Void under used_as_value=False, so it must be value-typed to
	resolve its method.  EVERY other receiver — a place, a reference-typed
	binding, a call, or a projection (whose rvalue base is value-typed by the
	projection-subject path, not here) — keeps place semantics: value-typing an
	already-`&`-typed receiver would autoborrow a SECOND time (Ref<Ref<T>>)."""
	return isinstance(expr, (
		H.HMatchExpr,
		getattr(H, "HTernary", ()),
		getattr(H, "HTryExpr", ()),
		getattr(H, "HUnsafeExpr", ()),
	))


def _type_user_receiver(type_expr, receiver) -> TypeId:
	"""The single authority for typing a METHOD RECEIVER.  A DIRECT control-flow
	receiver is value-typed (via `_type_user_arg`) so it resolves its method
	instead of collapsing to Void; every other receiver keeps place semantics
	(`used_as_value=False`) so an already-`&`-typed receiver is not autoborrowed
	twice into `Ref<Ref<T>>`.  Encapsulates the CFV/place distinction so it lives
	in ONE place, not repeated at each call/method-resolution site."""
	if _is_value_cf_receiver(receiver):
		return _type_user_arg(type_expr, receiver)
	return type_expr(receiver, used_as_value=False)


def _fmt_overload_args(ctx: object, tys) -> str:
	"""Human-readable arg list for overload diagnostics — NEVER raw TypeIds
	(the `args [2133]` bug, DriftQuery 2026-07-08)."""
	try:
		cm = getattr(ctx, "current_module_name", None)
		return "[" + ", ".join(ctx.pretty_type_name(t, current_module=cm) for t in tys) + "]"
	except Exception:
		return str(tys)


def _iface_widen_type_param_note(a_inner, a_ty, p_ty, pretty) -> str:
	"""Note for a reference whose pointee still mentions a type parameter,
	offered where `&Interface` is expected. Whether the eventual type
	implements the interface is unknown here, so do not claim it does not."""
	return f"; note: '{pretty(a_ty)}' cannot widen to '{pretty(p_ty)}': '{pretty(a_inner)}' depends on a type parameter, and a reference widens to an interface only from a concrete type"


def _iface_ref_widen_hint(ctx: object, candidates, arg_types) -> str:
	"""Targeted note for the `&Concrete` → `&Interface` shape: when a
	candidate has a `&Interface` param where the arg is a `&Concrete`, name
	the missing implements relation instead of leaving a bare overload
	failure (reference widening requires a non-generic implement)."""
	try:
		tt = ctx.type_table
		cm = getattr(ctx, "current_module_name", None)
		for decl in candidates or []:
			params = None
			sig = None
			fn_id = getattr(decl, "fn_id", None)
			sigs = getattr(ctx, "signatures_by_id", None)
			if fn_id is not None and sigs is not None:
				sig = sigs.get(fn_id)
			if sig is not None and getattr(sig, "param_type_ids", None) is not None:
				params = list(sig.param_type_ids)
			if params is None:
				params = list(getattr(getattr(decl, "signature", None), "param_types", []) or [])
			if len(params) != len(arg_types):
				continue
			for p_ty, a_ty in zip(params, arg_types):
				if p_ty is None or a_ty is None:
					continue
				pdef = tt.get(p_ty)
				adef = tt.get(a_ty)
				if getattr(pdef, "kind", None) is not TypeKind.REF or getattr(adef, "kind", None) is not TypeKind.REF:
					continue
				if not pdef.param_types or not adef.param_types:
					continue
				p_inner = pdef.param_types[0]
				a_inner = adef.param_types[0]
				if tt.get(p_inner).kind is not TypeKind.INTERFACE:
					continue
				if tt.get(a_inner).kind is TypeKind.INTERFACE:
					continue
				if tt.has_typevar(a_inner):
					return _iface_widen_type_param_note(a_inner, a_ty, p_ty, lambda t: ctx.pretty_type_name(t, current_module=cm))
				return (
					f"; note: '{ctx.pretty_type_name(a_inner, current_module=cm)}' does not implement "
					f"interface '{ctx.pretty_type_name(p_inner, current_module=cm)}', so "
					f"'{ctx.pretty_type_name(a_ty, current_module=cm)}' cannot widen to "
					f"'{ctx.pretty_type_name(p_ty, current_module=cm)}' "
					f"(reference widening needs an `implement` of that exact interface instance for that type)"
				)
	except Exception:
		pass
	return ""


def _best_effort_span(*items: object | None) -> Span:
	for item in items:
		if item is None:
			continue
		if isinstance(item, Span):
			if item.line is not None and item.column is not None:
				return item
			continue
		loc = getattr(item, "loc", None)
		if isinstance(loc, Span) and loc.line is not None and loc.column is not None:
			return loc
	return Span()


### Callback / CallbackThrow arity surface — single source of truth.
#
# Every site in this file (and in traits/enforce.py, traits/solver.py,
# type_checker.py) that needs to enumerate the callback-family names
# MUST derive from `_CALLBACK_ARITIES` and the lookup tables below.
# Adding a new arity is a one-line change here; no further hardcoding.
#
# Arity cap is 6 in v1 (web-rest's middleware shape needs 3; 4-6 added
# pre-emptively so the next ergonomic ask doesn't reopen this file).
# If a 7+ arity is ever needed, pack into a struct — keep the cap.

_CALLBACK_ARITY_MAX = 6
_CALLBACK_ARITIES = tuple(range(_CALLBACK_ARITY_MAX + 1))

# Per-arity name table — every other set/dict here is derived from this.
_CALLBACK_ROWS = tuple(
	{
		"arity": n,
		"callback_name": f"callback{n}",
		"callback_throw_name": f"callback_throw{n}",
		"iface_name": f"Callback{n}",
		"iface_throw_name": f"CallbackThrow{n}",
		"fn_trait": f"Fn{n}",
		"fn_throw_trait": f"FnThrow{n}",
	}
	for n in _CALLBACK_ARITIES
)

# Membership sets — replace ad-hoc literal tuples / frozensets.
_CALLBACK_IFACE_NAMES = frozenset(
	name for r in _CALLBACK_ROWS for name in (r["iface_name"], r["iface_throw_name"])
)
_CALLBACK_INTRINSIC_NAMES = frozenset(
	name for r in _CALLBACK_ROWS for name in (r["callback_name"], r["callback_throw_name"])
)
_CALLBACK_THROW_INTRINSIC_NAMES = frozenset(r["callback_throw_name"] for r in _CALLBACK_ROWS)
_CALLBACK_THROW_IFACE_NAMES = frozenset(r["iface_throw_name"] for r in _CALLBACK_ROWS)
_CALLBACK_FN_TRAIT_NAMES = frozenset(r["fn_trait"] for r in _CALLBACK_ROWS)

# Lookup tables — replace explicit if-cascades.
_CALLBACK_KIND_BY_IFACE = {
	**{r["iface_name"]: (r["arity"], False) for r in _CALLBACK_ROWS},
	**{r["iface_throw_name"]: (r["arity"], True) for r in _CALLBACK_ROWS},
}
_CALLBACK_KIND_BY_INTRINSIC = {
	**{r["callback_name"]: (r["arity"], False) for r in _CALLBACK_ROWS},
	**{r["callback_throw_name"]: (r["arity"], True) for r in _CALLBACK_ROWS},
}
_CALLBACK_INTRINSIC_BY_KIND = {
	(r["arity"], False): r["callback_name"] for r in _CALLBACK_ROWS
}
_CALLBACK_INTRINSIC_BY_KIND.update({
	(r["arity"], True): r["callback_throw_name"] for r in _CALLBACK_ROWS
})
_CALLBACK_IFACE_BY_KIND = {
	(r["arity"], False): r["iface_name"] for r in _CALLBACK_ROWS
}
_CALLBACK_IFACE_BY_KIND.update({
	(r["arity"], True): r["iface_throw_name"] for r in _CALLBACK_ROWS
})

# Iface ↔ Fn-trait pairs (used by the Fn-bound-of-Callback resolver).
_CALLBACK_FN_PAIRS = frozenset(
	(r["iface_name"], r["fn_trait"]) for r in _CALLBACK_ROWS
) | frozenset(
	(r["iface_throw_name"], r["fn_throw_trait"]) for r in _CALLBACK_ROWS
)


def _callback_arity_from_intrinsic(name: str) -> int | None:
	kind = _CALLBACK_KIND_BY_INTRINSIC.get(name)
	return kind[0] if kind is not None else None


def _is_callback_throw_intrinsic(name: str) -> bool:
	return name in _CALLBACK_THROW_INTRINSIC_NAMES


def _is_callback_throw_iface(name: str) -> bool:
	return name in _CALLBACK_THROW_IFACE_NAMES


@dataclass(frozen=True)
class CallbackWrapResult:
	"""Outcome of `_try_wrap_arg_for_callback_field`.

	Three distinct shapes so callers don't conflate them:

	- WRAPPED  — `cb_call` and `cb_ty` are populated; caller splices.
	- REJECTED — a diagnostic has already been appended (or the input is
	  already poisoned); caller MUST NOT fall through to a raw
	  `iface_coercion` and SHOULD propagate the error path.
	- SKIP     — helper not applicable here (target isn't a concrete
	  Callback* iface, arg is already an explicit wrap, arity mismatch,
	  unresolved type vars). Caller continues with its existing
	  iface_coercion / type-mismatch / no-overload logic.
	"""
	status: str  # "wrapped" | "rejected" | "skip"
	cb_call: object | None = None
	cb_ty: TypeId | None = None

	@property
	def is_wrapped(self) -> bool:
		return self.status == "wrapped"

	@property
	def is_rejected(self) -> bool:
		return self.status == "rejected"


_WRAP_REJECTED = CallbackWrapResult(status="rejected")
_WRAP_SKIP = CallbackWrapResult(status="skip")


def _callback_param_kind(type_table: object, param_ty: TypeId) -> tuple[int, bool] | None:
	"""If `param_ty` is a concrete `Callback{N}` / `CallbackThrow{N}` interface
	with no unresolved type vars, return `(arity, is_throw)`. Else `None`.

	Used by Patch B sites to decide whether a bare-lambda / fn-typed arg
	should be implicitly wrapped via `_implicit_callback_wrap`.
	"""
	if type_table.has_typevar(param_ty):
		return None
	param_def = type_table.get(param_ty)
	if param_def.kind is not TypeKind.INTERFACE:
		return None
	schema_name = None
	try:
		schema = type_table.get_interface_schema(param_ty)
		schema_name = schema.name if schema is not None else None
	except Exception:
		schema_name = None
	if schema_name is None:
		schema_name = param_def.name
	return _CALLBACK_KIND_BY_IFACE.get(schema_name)


def _callback_param_kind_permissive(type_table: object, param_ty: TypeId) -> tuple[int, bool] | None:
	"""Like `_callback_param_kind`, but does NOT require `param_ty`'s
	type-args to be concrete.  Returns `(arity, is_throw)` for any
	`Callback{N}` / `CallbackThrow{N}` interface — including
	typevar-bearing instances like `Callback0<T>` from a generic
	signature `spawn_cb<T>(cb: Callback0<T>)`.

	Used by the fallback wrap path (`_wrap_explicit_capture_callbacks`)
	which must wrap regardless of whether the candidate's interface
	type-args are resolved at the wrap site, preserving legacy
	wrap-everything behavior for generic callback callees while still
	dispatching `is_throw` from the parameter's interface kind (the
	0.31.18 LANGUAGE_BUG fix authority).  Strict callers — e.g. the
	pre-typing concretization extension that overrides the lambda's
	expected param/return types from the interface's instantiated
	type-args — must keep using `_callback_param_kind`.
	"""
	if type_table is None:
		return None
	param_def = type_table.get(param_ty)
	if param_def.kind is not TypeKind.INTERFACE:
		return None
	schema_name = None
	try:
		schema = type_table.get_interface_schema(param_ty)
		schema_name = schema.name if schema is not None else None
	except Exception:
		schema_name = None
	if schema_name is None:
		schema_name = param_def.name
	return _CALLBACK_KIND_BY_IFACE.get(schema_name)


def _is_explicit_callback_wrap_call(arg: object) -> bool:
	"""True if `arg` is already a `core.callback{N}` / `core.callback_throw{N}`
	HCall (explicit wrap by the user, or a previously-inserted implicit
	wrap). Used for duplicate-wrap avoidance at Patch B sites."""
	if not isinstance(arg, H.HCall):
		return False
	fn = getattr(arg, "fn", None)
	if not isinstance(fn, H.HVar):
		return False
	return fn.module_id == "std.core" and fn.name in _CALLBACK_INTRINSIC_NAMES


def _try_wrap_arg_for_callback_field(
	ctx: object,
	*,
	arg: object,
	have_ty: TypeId | None,
	want_ty: TypeId,
) -> CallbackWrapResult:
	"""Schema-driven implicit wrap for ctor field / let / return slots.

	Returns one of `CallbackWrapResult` shapes — see that class. Callers
	MUST distinguish wrapped / rejected / skip; in particular, after a
	`rejected` outcome, the caller must NOT record a raw iface_coercion
	or otherwise treat the slot as if it had been silently coerced.
	"""
	if _is_explicit_callback_wrap_call(arg):
		return _WRAP_SKIP
	kind = _callback_param_kind(ctx.type_table, want_ty)
	if kind is None:
		return _WRAP_SKIP
	arity, is_throw = kind
	# Determine the arg's arity. HLambda: count params. fn-typed value: param count.
	arg_arity: int | None = None
	if isinstance(arg, H.HLambda):
		arg_arity = len(arg.params)
	elif have_ty is not None and have_ty != ctx.unknown_ty:
		have_def = ctx.type_table.get(have_ty)
		if have_def.kind is TypeKind.FUNCTION and have_def.param_types:
			arg_arity = len(have_def.param_types) - 1  # last is return
	if arg_arity is None or arg_arity != arity:
		return _WRAP_SKIP
	# Need type_expr to construct + type the wrap. Skip if missing.
	type_expr = getattr(ctx, "type_expr", None)
	if type_expr is None:
		return _WRAP_SKIP
	# Borrowed-capture escape rejection. Mirrors the explicit-form guard
	# at `resolve_call_expr` for `core.callback{N}(lambda)` (this file,
	# ~line 4806): same predicate (`explicit_captures` of kind ref or
	# ref_mut), same diagnostic text, same severity. Single canonical
	# rejection — without it, the implicit wrap would silently bypass
	# borrow enforcement at sites whose surrounding call has no escape
	# annotations (notably struct-ctor field args).
	#
	# Note for let-init / return-position: the same diagnostic is emitted
	# earlier inside `type_expr(HLambda, expected_type=Callback*)` via
	# `_expected_function_shape` → captureless-coercion branch
	# (`type_checker.py:6253`). When that has already poisoned the arg
	# (`have_ty == ctx.unknown_ty`), we MUST NOT duplicate the diagnostic;
	# we still return REJECTED so the caller does not record a raw
	# iface_coercion over the poisoned expression.
	if isinstance(arg, H.HLambda):
		_ec = getattr(arg, "explicit_captures", None) or []
		if any(getattr(c, "kind", None) in ("ref", "ref_mut") for c in _ec):
			diagnostics = getattr(ctx, "diagnostics", None)
			tc_diag = getattr(ctx, "tc_diag", None)
			if diagnostics is not None and tc_diag is not None:
				_msg = "closures with borrowed captures are non-escaping in v0; only immediate invocation or proven non-retaining params are supported"
				_span = getattr(arg, "loc", Span())
				# Dedup: if the upstream `type_expr(HLambda, expected_type=Callback*)`
				# path (`type_checker.py:6253`) already emitted the same diagnostic
				# at the same span, do not duplicate. Otherwise (notably the
				# struct-ctor field path, where pre-typing has no Callback*
				# expected_type), this is the canonical emission site.
				_already = any(
					getattr(d, "message", None) == _msg and getattr(d, "span", None) == _span
					for d in diagnostics
				)
				if not _already:
					diagnostics.append(tc_diag(
						message=_msg,
						severity="error",
						span=_span,
					))
			return _WRAP_REJECTED
	cb_call = _implicit_callback_wrap(
		ctx,
		arg=arg,
		callback_arity=arity,
		is_throw=is_throw,
		expected_type_hint=want_ty,
	)
	cb_ty = type_expr(cb_call, expected_type=want_ty, used_as_value=False)
	if cb_ty == ctx.unknown_ty:
		cb_ty = want_ty
	return CallbackWrapResult(status="wrapped", cb_call=cb_call, cb_ty=cb_ty)


def _implicit_callback_wrap(
	ctx: object,
	*,
	arg: object,
	callback_arity: int,
	is_throw: bool,
	expected_type_hint: TypeId | None = None,
) -> object:
	# Sole constructor for implicit `core.callback{N}` / `core.callback_throw{N}`
	# wrap nodes. The borrow checker recognises wraps by module_id="std.core"
	# + name in {callback0..callback_throw2}, not by _is_implicit_wrap; routing
	# every implicit-wrap site through this helper preserves that invariant.
	# Construct-only: caller types the result with type_expr and splices it
	# back into expr.args / arg_types.
	cb_name = _CALLBACK_INTRINSIC_BY_KIND.get((callback_arity, is_throw))
	if cb_name is None:
		raise AssertionError(
			f"_implicit_callback_wrap called with unsupported "
			f"(arity={callback_arity}, is_throw={is_throw}); "
			f"max arity is {_CALLBACK_ARITY_MAX}"
		)
	# Static-callback splice: MIR's callback construction is static-only in
	# v1 (fnptr const or lambda literal — no runtime-fn-pointer callback
	# ABI).  When the arg is an fn-typed HVar whose binding was finalized
	# from a captureless pending lambda, the static fnptr const IS known —
	# wrap that CONSTANT instead of the variable read.  Centralized here
	# because this helper is the sole constructor for implicit wrap nodes.
	if isinstance(arg, H.HVar):
		_fp_lookup = getattr(ctx, "fnptr_const_for_binding", None)
		if _fp_lookup is not None:
			_fp = _fp_lookup(getattr(arg, "binding_id", None))
			if _fp is not None:
				_fp_ref, _fp_sig = _fp
				arg = H.HFnPtrConst(fn_ref=_fp_ref, call_sig=_fp_sig)
	cb_var = H.HVar(name=cb_name, module_id="std.core")
	cb_call = H.HCall(fn=cb_var, args=[arg], kwargs=[])
	cb_call._is_implicit_wrap = True
	alloc_callsite = getattr(ctx, "alloc_callsite_id", None)
	if alloc_callsite is not None:
		cb_call.callsite_id = alloc_callsite()
	alloc_node = getattr(ctx, "alloc_node_id", None)
	if alloc_node is not None:
		alloc_node(cb_call)
	if expected_type_hint is not None:
		cb_call.expected_type_hint = expected_type_hint
	return cb_call


def _sig_from_decl_template(ctx: object, decl: CallableDecl, current_module_name: str) -> FnSignature | None:
	tpl = getattr(decl, "template_signature", None)
	if tpl is None:
		return None
	fn_id_local = decl.fn_id
	if fn_id_local is None:
		fn_id_local = FunctionId(module=current_module_name, name=f"__callable_{decl.callable_id}", ordinal=0)
	type_params: list[TypeParam] = []
	type_param_map: dict[str, TypeParamId] = {}
	for idx, name in enumerate(getattr(decl, "template_type_params", ()) or ()):
		param_id = TypeParamId(owner=fn_id_local, index=idx)
		type_params.append(TypeParam(id=param_id, name=name))
		type_param_map[name] = param_id
	impl_type_params: list[TypeParam] = []
	impl_param_map: dict[str, TypeParamId] = {}
	impl_names = getattr(decl, "template_impl_type_params", ()) or ()
	if impl_names:
		impl_owner = FunctionId(module=fn_id_local.module, name=f"{fn_id_local.name}::impl", ordinal=0)
		for idx, name in enumerate(impl_names):
			param_id = TypeParamId(owner=impl_owner, index=idx)
			impl_type_params.append(TypeParam(id=param_id, name=name))
			impl_param_map[name] = param_id
	local_type_params: dict[str, TypeParamId] = {}
	local_type_params.update(impl_param_map)
	local_type_params.update(type_param_map)
	module_for_types = fn_id_local.module or current_module_name
	param_type_ids = [
		resolve_opaque_type(p, ctx.type_table, module_id=module_for_types, type_params=local_type_params)
		for p in tpl.param_types
	]
	return_type_id = resolve_opaque_type(
		tpl.result_type,
		ctx.type_table,
		module_id=module_for_types,
		type_params=local_type_params,
	)
	self_mode = None
	if decl.self_mode is SelfMode.SELF_BY_VALUE:
		self_mode = "value"
	elif decl.self_mode is SelfMode.SELF_BY_REF:
		self_mode = "ref"
	elif decl.self_mode is SelfMode.SELF_BY_REF_MUT:
		self_mode = "ref_mut"
	return FnSignature(
		name=decl.name,
		method_name=decl.name,
		type_params=type_params,
		param_type_ids=param_type_ids,
		return_type_id=return_type_id,
		param_types=list(tpl.param_types),
		return_type=tpl.result_type,
		is_method=decl.kind is not CallableKind.FREE_FUNCTION,
		self_mode=self_mode,
		impl_target_type_id=decl.impl_target_type_id,
		impl_type_params=impl_type_params,
		module=module_for_types,
	)


def _candidate_visible(cand: CallableDecl, *, visible_modules_set: set, current_module_id: int | None) -> bool:
	return (cand.module_id in visible_modules_set and cand.visibility.is_public) or (current_module_id is not None and cand.module_id == current_module_id)


def _member_method_visible(cand: CallableDecl, *, current_module_id: int | None) -> bool:
	"""Whether an inherent or interface method may be called from this module (spec 7.0.1).

	A `pub` method is accessible outside its module, whatever the caller imports.  A private method is accessible only in
	its own module.  Whether the type itself is visible is a separate question (`_enclosing_type_private_to`).
	"""
	return cand.visibility.is_public or (current_module_id is not None and cand.module_id == current_module_id)


def _enclosing_type_private_to(target_type_id: TypeId | None, type_table: object, *, current_module_name: str | None) -> tuple[str, str] | None:
	"""(type name, module) when a method's enclosing type is not exported by its module and the caller is another module (spec 7.0.1).

	A caller can hold a value of such a type without naming it, e.g. as the result of a `pub` method.
	"""
	if target_type_id is None:
		return None
	td = type_table.get(target_type_id)
	while td.kind is TypeKind.REF and td.param_types:
		td = type_table.get(td.param_types[0])
	if td.kind not in (TypeKind.STRUCT, TypeKind.VARIANT, TypeKind.INTERFACE) or td.module_id is None or td.module_id == current_module_name:
		return None
	exported = type_table.exported_types_by_module.get(td.module_id)
	if exported is None or td.name in exported:
		return None
	return td.name, td.module_id


def _private_type_note(private_type: tuple[str, str]) -> str:
	return f"type '{private_type[0]}' is private to module '{private_type[1]}'"


def _trait_method_visible(cand: CallableDecl, trait_key: object | None, type_table: object, *, visible_modules_set: set, current_module_id: int | None) -> bool:
	"""Whether the module of a trait impl method is visible to the caller; whether the trait is in scope is a separate question (spec 5.6.1).

	An impl in the module of the trait or of the target type comes with that trait or type, which the caller already has.
	Any other module must be visible to the caller.
	"""
	if _candidate_visible(cand, visible_modules_set=visible_modules_set, current_module_id=current_module_id) or _is_prelude_type_method(cand, type_table):
		return True
	impl_module = getattr(cand.fn_id, "module", None)
	if impl_module is None or not cand.visibility.is_public:
		return False
	if getattr(trait_key, "module", None) == impl_module:
		return True
	return cand.impl_target_type_id is not None and type_table.get(cand.impl_target_type_id).module_id == impl_module


# Prelude visibility for pub trait methods on builtin/prelude types.
# (Inherent and interface methods need no exemption: `_member_method_visible`.)
#
# Builtin types (String, Int, Array, Optional, …) are always available without
# import.  The trait methods implemented for them in known stdlib modules must
# also be visible without an explicit import.  The predicate gates on BOTH the
# target type (module_id in {None, "lang.core"}) AND the defining module (must
# be a known stdlib implementation module), so a user-defined trait impl for a
# builtin type stays visible only where its module is.
_PRELUDE_TYPE_MODULES: frozenset[str | None] = frozenset({None, "lang.core"})
_PRELUDE_METHOD_SOURCE_MODULES: frozenset[str] = frozenset({"std.core", "std.iter", "std.containers", "lang.core"})
def _is_prelude_type_method(cand: CallableDecl, type_table: object) -> bool:
	if cand.impl_target_type_id is None or not cand.visibility.is_public:
		return False
	fn_id = cand.fn_id
	if fn_id is None:
		return False
	cand_module = getattr(fn_id, "module", None)
	if cand_module not in _PRELUDE_METHOD_SOURCE_MODULES:
		return False
	try:
		td = type_table.get(cand.impl_target_type_id)
	except (KeyError, IndexError):
		return False
	return td.module_id in _PRELUDE_TYPE_MODULES


@dataclass(frozen=True)
class VariantCtorResolveResult:
	inst_return: TypeId
	inst_params: list[TypeId]
	ctor_arg_field_indices: list[int]
	ctor_args: list[object]


@dataclass(frozen=True)
class StructCtorResolveResult:
	inst_return: TypeId
	inst_params: list[TypeId]
	ctor_arg_field_indices: list[int]
	ctor_args: list[object]


class _StructCtorErrored:
	"""Sentinel: `resolve_struct_ctor` recognised the call as a struct-ctor
	dispatch and emitted a diagnostic; caller MUST short-circuit instead
	of falling through to free-fn / kwargs resolution. Distinct from
	`None`, which other historical return paths use to mean
	`could-not-resolve`."""
	pass


_STRUCT_CTOR_ERRORED: object = _StructCtorErrored()


def _has_caused_unknown_arg(ctx: object, arg_exprs: list[object], arg_types: list[TypeId | None]) -> bool:
	"""Whether an argument is Unknown because of an error already reported for it.

	A call that fails to resolve with such an argument would only report the same error again.  Without the predicate
	the answer is no (diagnose).
	"""
	return any(_is_caused_unknown(ctx, arg, ty) for arg, ty in zip(arg_exprs, arg_types))


def _is_caused_unknown(ctx: object, arg: object, ty: TypeId | None) -> bool:
	caused = getattr(ctx, "expr_unknown_is_caused", None)
	return caused is not None and ty == ctx.unknown_ty and caused(arg)


def _assume_caused_args_match(ctx: object, arg_exprs: list[object], arg_types: list[TypeId], param_types: list[TypeId]) -> list[TypeId] | None:
	"""The argument types with every explained Unknown replaced by its parameter's type; None when there is none.

	A call that matches with these types fails only because of the errors already reported for those arguments.  Any
	other reason (another argument, the number of arguments, explicit type arguments) is an error of its own.
	"""
	if len(arg_types) != len(param_types) or not _has_caused_unknown_arg(ctx, arg_exprs, arg_types):
		return None
	return [param if _is_caused_unknown(ctx, arg, ty) else ty for arg, ty, param in zip(arg_exprs, arg_types, param_types)]


def _mentions_type_param(type_table: object, ty: TypeId, param_id: TypeParamId, _seen: set[TypeId] | None = None) -> bool:
	seen = _seen if _seen is not None else set()
	if ty in seen:
		return False
	seen.add(ty)
	td = type_table.get(ty)
	if td.kind is TypeKind.TYPEVAR:
		return td.type_param_id == param_id
	children = list(td.param_types or [])
	for inst in (type_table.get_struct_instance(ty), type_table.get_variant_instance(ty), type_table.get_interface_instance(ty)):
		if inst is not None:
			children.extend(inst.type_args)
	return any(_mentions_type_param(type_table, child, param_id, seen) for child in children)


def _infer_failure_beyond_caused_args(ctx: object, inst_res: InferResult, arg_exprs: list[object], arg_types: list[TypeId]) -> InferResult | None:
	"""What still keeps the type arguments from being inferred when arguments with an already reported error are left out.

	None when nothing does: inference then succeeds, or lacks only type parameters that those arguments would supply.
	"""
	context = inst_res.context
	if context is None or len(context.param_types) != len(context.arg_types) or not _has_caused_unknown_arg(ctx, arg_exprs, arg_types):
		return inst_res
	# An Unknown parameter accepts an Unknown argument and constrains nothing.
	retry = ctx.infer(replace(context, param_types=[ctx.unknown_ty if arg == ctx.unknown_ty else param for param, arg in zip(context.param_types, context.arg_types)]))
	if retry.error is None:
		return None
	left_out = [param for param, arg in zip(context.param_types, context.arg_types) if arg == ctx.unknown_ty]
	if retry.error.kind is InferErrorKind.CANNOT_INFER and all(any(_mentions_type_param(ctx.type_table, ty, missing) for ty in left_out) for missing in retry.error.missing_params):
		return None
	return retry


def _unmet_beyond_caused_args(ctx: object, req: parser_ast.TraitExpr, *, world: object, env: TraitEnv, subst: dict[object, object], sig: FnSignature | None, arg_exprs: list[object], arg_types: list[TypeId]) -> parser_ast.TraitExpr | None:
	"""The part of an unmet requirement that is not about the Unknown type of an argument with an already reported error; None when there is no such part."""
	if not _has_caused_unknown_arg(ctx, arg_exprs, arg_types):
		return req
	unknown_key = ctx.normalize_type_key(type_key_from_typeid(ctx.type_table, ctx.unknown_ty))
	# Inference leaves a type parameter that only such an argument would supply without a type.
	params = list(getattr(sig, "param_type_ids", None) or [])[-len(arg_types):]
	left_out = [param for param, ty in zip(params, arg_types) if ty == ctx.unknown_ty]
	unbound = {key for tp in getattr(sig, "type_params", None) or [] if any(_mentions_type_param(ctx.type_table, param, tp.id) for param in left_out) for key in (tp.id, tp.name)}
	def _about_unknown(expr: parser_ast.TraitExpr) -> bool:
		subjects: set[object] = set()
		ctx.collect_trait_subjects(expr, subjects)
		return any(subst.get(subject, unknown_key if subject in unbound else None) == unknown_key for subject in subjects)
	if not _about_unknown(req):
		return req
	for atom in ctx.extract_conjunctive_facts(req):
		if not _about_unknown(atom) and prove_expr(world, env, subst, atom).status is not ProofStatus.PROVED:
			return atom
	return None


def _mark_unknown_cause(ctx: object, expr: object, category: str) -> None:
	mark = getattr(ctx, "mark_node_unknown_cause", None)
	if mark is not None:
		mark(getattr(expr, "node_id", None), category)


@dataclass(frozen=True)
class MethodCallResult:
	return_type: TypeId
	call_info: object | None = None
	resolution: object | None = None


@dataclass
class CallIntent:
	expected_return: TypeId | None
	arg_expected_types: list[TypeId] | None = None


def _expected_arg_types_for_call(param_types: list[TypeId], arg_count: int) -> list[TypeId]:
	if not param_types:
		return []
	start_idx = 0
	if len(param_types) == arg_count + 1:
		start_idx = 1
	return list(param_types[start_idx:])


@dataclass(frozen=True)
class MethodResolverContext:
	type_table: object
	diagnostics: list
	current_module_name: str
	current_module: int
	default_package: Optional[str]
	module_packages: dict
	type_param_map: Optional[dict]
	preseed_type_params: Optional[dict]
	type_param_names: dict
	current_fn_id: FunctionId | None
	int_ty: TypeId
	uint_ty: TypeId
	byte_ty: TypeId
	bool_ty: TypeId
	float_ty: TypeId
	string_ty: TypeId
	void_ty: TypeId
	error_ty: TypeId
	unknown_ty: TypeId
	signatures_by_id: dict
	callable_registry: object
	trait_index: object
	trait_impl_index: object
	impl_index: object
	visible_modules: tuple
	visible_trait_world: object
	global_trait_world: object
	trait_scope_by_module: dict
	require_env_local: object
	fn_require_assumed: set
	traits_in_scope: Callable[[], list[TraitKey]]
	trait_key_for_id: Callable[[int], TraitKey | None] | None
	tc_diag: Callable[..., object]
	type_expr: Callable[..., TypeId]
	optional_variant_type: Callable[[TypeId], TypeId]
	unwrap_ref_type: Callable[[TypeId], TypeId]
	struct_base_and_args: Callable[[TypeId], tuple[TypeId, list[TypeId]]]
	receiver_place: Callable[[object], object | None]
	receiver_can_mut_borrow: Callable[[object, object | None], bool]
	receiver_compat: Callable[[TypeId, TypeId, object], tuple[bool, bool]]
	receiver_preference: Callable[[object, bool, bool, bool], int | None]
	args_match_params: Callable[[list[TypeId], list[TypeId]], bool]
	coerce_args_for_params: Callable[[list[TypeId], list[TypeId]], list[TypeId]]
	can_ref_to_value_coerce: Callable[[list[TypeId], list[TypeId]], bool]
	find_thunk_spec_by_id: Callable[[FunctionId], object | None]
	fnptr_consts_by_node_id: dict
	ref_to_value_coerce_applies: Callable[[TypeId | None, TypeId | None], bool]
	rewrite_ref_to_value: Callable[[object, TypeId], object | None]
	infer_receiver_arg_type: Callable[[object, TypeId, bool, bool], TypeId]
	instantiate_sig_with_subst: Callable[..., InferResult]
	apply_autoborrow_args: Callable[..., tuple[list[TypeId], bool]]
	label_typeid: Callable[[TypeId], str]
	trait_label: Callable[[TraitKey], str]
	require_for_fn: Callable[[FunctionId | None], parser_ast.TraitExpr | None]
	extract_conjunctive_facts: Callable[[parser_ast.TraitExpr], list[parser_ast.TraitExpr]]
	subject_name: Callable[[object], str | None]
	normalize_type_key: Callable[[str], str]
	collect_trait_subjects: Callable[[parser_ast.TraitExpr, set], None]
	require_failure: Callable[..., object | None]
	format_failure_message: Callable[[object], str]
	failure_code: Callable[[object], str | None]
	pick_best_failure: Callable[[list], object | None]
	requirement_notes: Callable[[object], list[str]] | None
	param_scope_map: Callable[[FnSignature], dict]
	candidate_key_for_decl: Callable[[CallableDecl], object]
	visibility_note: Callable[[int], str]
	intrinsic_method_fn_id: Callable[[str], FunctionId]
	instantiate_sig: Callable[..., object]
	self_mode_from_sig: Callable[[FnSignature], object]
	match_impl_type_args: Callable[..., object]
	format_infer_failure: Callable[..., tuple[str, list[str]]]
	visibility_provenance: dict | None = None
	module_ids_by_name: dict | None = None
	record_instantiation: Callable[[int | None, FunctionId | None, tuple[TypeId, ...], tuple[TypeId, ...]], None] | None = None
	alloc_callsite_id: Callable[[], int] | None = None
	alloc_node_id: Callable[[object], None] | None = None
	# Hard trait constraint for candidate selection.  When set, ONLY candidates
	# implementing this exact trait are eligible — inherent and unrelated-trait
	# methods of the same name are excluded during normal resolution.  Used by
	# the for-in (`for_iter`/`for_next`) desugaring to require std.iter.Iterable /
	# SinglePassIterator.  `traits_in_scope` alone does not exclude inherent.
	required_trait_key: TraitKey | None = None
	# Causal-Unknown cascade suppression (see the same fields on
	# CallResolverContext): absent predicates FAIL TOWARD THE TRIPWIRE.
	binding_unknown_cause: Callable[[int | None], bool] | None = None
	mark_node_unknown_cause: Callable[[int | None, str], None] | None = None
	expr_unknown_is_caused: Callable[[object], bool] | None = None
	infer: Callable[..., InferResult] | None = None


@dataclass(frozen=True)
class ResolverContext:
	type_table: object
	diagnostics: list
	current_module_name: str
	default_package: Optional[str]
	module_packages: dict
	type_param_map: Optional[dict]
	preseed_type_params: Optional[dict]
	signatures_by_id: dict
	int_ty: TypeId
	uint_ty: TypeId
	uint64_ty: TypeId
	byte_ty: TypeId
	bool_ty: TypeId
	float_ty: TypeId
	string_ty: TypeId
	void_ty: TypeId
	error_ty: TypeId
	unknown_ty: TypeId
	tc_diag: Callable[..., object]
	fixed_width_allowed: Callable[[str], bool]
	reject_zst_array: Callable[[TypeId, Span], bool]
	pretty_type_name: Callable[[TypeId, str], str]
	format_ctor_signature_list: Callable[..., list[str]]
	instantiate_sig: Callable[..., object]
	enforce_struct_requires: Callable[[TypeId, Span], None]
	ensure_field_visible: Callable[[TypeId, str, Span], bool]
	visible_modules_for_free_call: Callable[[str | None], tuple[int, ...]]
	struct_base_and_args: Callable[[TypeId], tuple[TypeId, list[TypeId]]]
	receiver_compat: Callable[[TypeId, TypeId, object], tuple[bool, bool]]
	args_match_params: Callable[[list[TypeId], list[TypeId]], bool]
	coerce_args_for_params: Callable[[list[TypeId], list[TypeId]], list[TypeId]]
	can_ref_to_value_coerce: Callable[[list[TypeId], list[TypeId]], bool]
	find_thunk_spec_by_id: Callable[[FunctionId], object | None]
	fnptr_consts_by_node_id: dict
	ref_to_value_coerce_applies: Callable[[TypeId | None, TypeId | None], bool]
	rewrite_ref_to_value: Callable[[object, TypeId], object | None]
	self_mode_from_sig: Callable[[FnSignature], object]
	match_impl_type_args: Callable[..., object]
	module_ids_by_name: dict
	visibility_provenance: dict
	infer: Callable[..., InferResult]
	format_infer_failure: Callable[..., tuple[str, list[str]]]
	lambda_can_throw: Callable[..., bool]
	record_iface_coercion: Callable[[object, TypeId], None] | None
	record_ptr_to_ref_coercion: Callable[[object, TypeId], None] | None
	iface_assignable: Callable[[TypeId, TypeId], bool] | None
	allow_unsafe: bool
	unsafe_context: bool
	allow_unsafe_without_block: bool
	allow_rawbuffer: bool
	# Patch B: needed by ctor resolvers to splice typed `_implicit_callback_wrap`
	# nodes into field args before iface_coercion fallback fires.
	type_expr: Callable[..., TypeId] | None = None
	alloc_callsite_id: Callable[[], int] | None = None
	alloc_node_id: Callable[[object], None] | None = None
	# See the same field on CallResolverContext.
	expr_unknown_is_caused: Callable[[object], bool] | None = None


@dataclass(frozen=True)
class CallResolverContext:
	type_table: object
	diagnostics: list
	current_module_name: str
	current_module: int
	default_package: Optional[str]
	module_packages: dict
	type_param_map: Optional[dict]
	preseed_type_params: Optional[dict]
	type_param_names: dict
	current_fn_id: FunctionId | None
	int_ty: TypeId
	uint_ty: TypeId
	uint64_ty: TypeId
	byte_ty: TypeId
	bool_ty: TypeId
	float_ty: TypeId
	string_ty: TypeId
	void_ty: TypeId
	error_ty: TypeId
	unknown_ty: TypeId
	signatures_by_id: dict
	callable_registry: object
	trait_index: object
	trait_impl_index: object
	impl_index: object
	visible_modules: tuple
	visible_trait_world: object
	global_trait_world: object
	trait_scope_by_module: dict
	require_env_local: object
	fn_require_assumed: set
	binding_mutable: dict[int, bool]
	binding_id_by_name: dict[str, int] | None
	traits_in_scope: Callable[[], list[TraitKey]]
	trait_key_for_id: Callable[[int], TraitKey | None] | None
	tc_diag: Callable[..., object]
	type_expr: Callable[..., TypeId]
	optional_variant_type: Callable[[TypeId], TypeId]
	unwrap_ref_type: Callable[[TypeId], TypeId]
	struct_base_and_args: Callable[[TypeId], tuple[TypeId, list[TypeId]]]
	receiver_place: Callable[[object], object | None]
	receiver_can_mut_borrow: Callable[[object, object | None], bool]
	receiver_compat: Callable[[TypeId, TypeId, object], tuple[bool, bool]]
	receiver_preference: Callable[[object, bool, bool, bool], int | None]
	args_match_params: Callable[[list[TypeId], list[TypeId]], bool]
	coerce_args_for_params: Callable[[list[TypeId], list[TypeId]], list[TypeId]]
	can_ref_to_value_coerce: Callable[[list[TypeId], list[TypeId]], bool]
	find_thunk_spec_by_id: Callable[[FunctionId], object | None]
	fnptr_consts_by_node_id: dict
	ref_to_value_coerce_applies: Callable[[TypeId | None, TypeId | None], bool]
	rewrite_ref_to_value: Callable[[object, TypeId], object | None]
	infer_receiver_arg_type: Callable[[object, TypeId, bool, bool], TypeId]
	instantiate_sig_with_subst: Callable[..., InferResult]
	apply_autoborrow_args: Callable[..., tuple[list[TypeId], bool]]
	label_typeid: Callable[[TypeId], str]
	trait_label: Callable[[TraitKey], str]
	require_for_fn: Callable[[FunctionId | None], parser_ast.TraitExpr | None]
	extract_conjunctive_facts: Callable[[parser_ast.TraitExpr], list[parser_ast.TraitExpr]]
	subject_name: Callable[[object], str | None]
	normalize_type_key: Callable[[str], str]
	collect_trait_subjects: Callable[[parser_ast.TraitExpr, set], None]
	require_failure: Callable[..., object | None]
	format_failure_message: Callable[[object], str]
	failure_code: Callable[[object], str | None]
	pick_best_failure: Callable[[list], object | None]
	requirement_notes: Callable[[object], list[str]] | None
	param_scope_map: Callable[[FnSignature], dict]
	candidate_key_for_decl: Callable[[CallableDecl], object]
	visibility_note: Callable[[int], str]
	intrinsic_method_fn_id: Callable[[str], FunctionId]
	instantiate_sig: Callable[..., object]
	self_mode_from_sig: Callable[[FnSignature], object]
	match_impl_type_args: Callable[..., object]
	fixed_width_allowed: Callable[[str], bool]
	reject_zst_array: Callable[[TypeId, Span], bool]
	pretty_type_name: Callable[[TypeId, str], str]
	format_ctor_signature_list: Callable[..., list[str]]
	enforce_struct_requires: Callable[[TypeId, Span], None]
	ensure_field_visible: Callable[[TypeId, str, Span], bool]
	visible_modules_for_free_call: Callable[[str | None], tuple[int, ...]]
	module_ids_by_name: dict
	visibility_provenance: dict
	infer: Callable[..., InferResult]
	format_infer_failure: Callable[..., tuple[str, list[str]]]
	lambda_can_throw: Callable[..., bool]
	record_iface_coercion: Callable[[object, TypeId], None] | None
	record_ptr_to_ref_coercion: Callable[[object, TypeId], None] | None
	iface_assignable: Callable[[TypeId, TypeId], bool] | None
	allow_unsafe: bool
	unsafe_context: bool
	allow_unsafe_without_block: bool
	allow_rawbuffer: bool
	record_call_resolution: Callable[[object, object], None] | None
	record_instantiation: Callable[[int | None, FunctionId | None, tuple[TypeId, ...], tuple[TypeId, ...]], None] | None = None
	alloc_callsite_id: Callable[[], int] | None = None
	alloc_node_id: Callable[[object], None] | None = None
	# Binding ids of the CURRENT function's typed-catch binders (`catch E(e)`),
	# snapshotted at ctx-construction time.  Used ONLY to provenance-specialize
	# the variant-payload type-mismatch diagnostic (E_TYPED_CATCH_BINDER_NOT_VALUE)
	# at the constructor boundary; never affects acceptance.  Function-scoped on
	# the checker side (reset at check_function entry) so binding-id reuse across
	# functions cannot leak catch provenance.
	typed_catch_binder_ids: frozenset[int] | None = None
	# Checker-state transaction factory for the deferred-call probe (see
	# the `defer_infer_diag` block in `resolve_call_expr`).  Provided by
	# `TypeChecker.check_function`, whose EXPLICIT `FnCheckState` owner
	# holds the recorder side tables (undo-logged overlay containers), the
	# diagnostics sink, and the node/callsite/binding allocator cells —
	# the resolver never enumerates state channels itself.  Called as
	# `begin_state_txn(probe_expr)`; returns an object with `commit()` /
	# `rollback()` / `rollback_report_outer()` (roll back AND report
	# whether an enclosing probe transaction remains open — the
	# pending-lambda barrier's nested/outermost decision; depth stays
	# owned by the transaction layer).  A transaction lacking
	# `rollback_report_outer` makes the barrier handler FAIL CLOSED
	# (propagate, never silently convert).  None → the deferral falls back
	# to the legacy silent bail (no probe).
	begin_state_txn: Callable[[object], object] | None = None
	# Exact-binding lookup for the STATIC fnptr const of a binding finalized
	# from a captureless pending lambda (`binding_id -> (fn_ref, call_sig) |
	# None`).  Consumed by the implicit Callback wrap so an fn-typed HVar in
	# a Callback slot wraps the CONSTANT (MIR callback construction is
	# static-only in v1).  Optional: absent/None lookups leave the HVar
	# unspliced and MIR reports the v1 static-callback limitation.
	fnptr_const_for_binding: Callable[[int | None], object] | None = None
	# Exact-binding causal-Unknown predicate + node cause marker (causal
	# cascade suppression; see type_checker's unknown_cause tables).  Both
	# optional: absent predicates FAIL TOWARD THE TRIPWIRE (no suppression).
	binding_unknown_cause: Callable[[int | None], bool] | None = None
	mark_node_unknown_cause: Callable[[int | None, str], None] | None = None
	# Expression-level cause query (node cause OR caused-binding HVar read);
	# used by receiver-position suppression in `resolve_method_call`.
	expr_unknown_is_caused: Callable[[object], bool] | None = None
	# CallInfo recorded for a call node earlier in this check, or None.  A call
	# is typed again when its parameter type is known; an ordinary function it
	# already resolved to must not give way to a constructor of the same name.
	recorded_call_info: Callable[[object], object | None] | None = None


def _require_preseed_type_params(ctx: CallResolverContext) -> dict:
	if ctx.preseed_type_params is None:
		raise AssertionError("preseed_type_params missing in CallResolverContext (checker bug)")
	return ctx.preseed_type_params


def _make_resolver_ctx(ctx: CallResolverContext, **overrides) -> ResolverContext:
	preseed_type_params = _require_preseed_type_params(ctx)
	base = dict(type_table=ctx.type_table, diagnostics=ctx.diagnostics, current_module_name=ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages, type_param_map=ctx.type_param_map, preseed_type_params=preseed_type_params, signatures_by_id=ctx.signatures_by_id, int_ty=ctx.int_ty, uint_ty=ctx.uint_ty, uint64_ty=ctx.uint64_ty, byte_ty=ctx.byte_ty, bool_ty=ctx.bool_ty, float_ty=ctx.float_ty, string_ty=ctx.string_ty, void_ty=ctx.void_ty, error_ty=ctx.error_ty, unknown_ty=ctx.unknown_ty, tc_diag=ctx.tc_diag, fixed_width_allowed=ctx.fixed_width_allowed, reject_zst_array=ctx.reject_zst_array, pretty_type_name=ctx.pretty_type_name, format_ctor_signature_list=ctx.format_ctor_signature_list, instantiate_sig=ctx.instantiate_sig, enforce_struct_requires=ctx.enforce_struct_requires, ensure_field_visible=ctx.ensure_field_visible, visible_modules_for_free_call=ctx.visible_modules_for_free_call, struct_base_and_args=ctx.struct_base_and_args, receiver_compat=ctx.receiver_compat, args_match_params=ctx.args_match_params, coerce_args_for_params=ctx.coerce_args_for_params, can_ref_to_value_coerce=ctx.can_ref_to_value_coerce, ref_to_value_coerce_applies=ctx.ref_to_value_coerce_applies, rewrite_ref_to_value=ctx.rewrite_ref_to_value, find_thunk_spec_by_id=ctx.find_thunk_spec_by_id, fnptr_consts_by_node_id=ctx.fnptr_consts_by_node_id, self_mode_from_sig=ctx.self_mode_from_sig, match_impl_type_args=ctx.match_impl_type_args, module_ids_by_name=ctx.module_ids_by_name, visibility_provenance=ctx.visibility_provenance, infer=ctx.infer, format_infer_failure=ctx.format_infer_failure, lambda_can_throw=ctx.lambda_can_throw, record_iface_coercion=ctx.record_iface_coercion, record_ptr_to_ref_coercion=ctx.record_ptr_to_ref_coercion, iface_assignable=ctx.iface_assignable, allow_unsafe=ctx.allow_unsafe, unsafe_context=ctx.unsafe_context, allow_unsafe_without_block=ctx.allow_unsafe_without_block, allow_rawbuffer=ctx.allow_rawbuffer, type_expr=ctx.type_expr, alloc_callsite_id=ctx.alloc_callsite_id, alloc_node_id=ctx.alloc_node_id, expr_unknown_is_caused=ctx.expr_unknown_is_caused)
	base.update(overrides)
	return ResolverContext(**base)


def _make_method_ctx(ctx: CallResolverContext, *, diagnostics: list, traits_in_scope: Callable[[], list[TraitKey]], trait_key: TraitKey | None, required_trait_key: TraitKey | None = None) -> MethodResolverContext:
	preseed_type_params = _require_preseed_type_params(ctx)
	return MethodResolverContext(type_table=ctx.type_table, infer=ctx.infer, diagnostics=diagnostics, current_module_name=ctx.current_module_name, current_module=ctx.current_module, default_package=ctx.default_package, module_packages=ctx.module_packages, type_param_map=ctx.type_param_map, preseed_type_params=preseed_type_params, type_param_names=ctx.type_param_names, current_fn_id=ctx.current_fn_id, int_ty=ctx.int_ty, uint_ty=ctx.uint_ty, byte_ty=ctx.byte_ty, bool_ty=ctx.bool_ty, float_ty=ctx.float_ty, string_ty=ctx.string_ty, void_ty=ctx.void_ty, error_ty=ctx.error_ty, unknown_ty=ctx.unknown_ty, signatures_by_id=ctx.signatures_by_id, callable_registry=ctx.callable_registry, trait_index=ctx.trait_index, trait_impl_index=ctx.trait_impl_index, impl_index=ctx.impl_index, visible_modules=ctx.visible_modules, visible_trait_world=ctx.visible_trait_world, global_trait_world=ctx.global_trait_world, trait_scope_by_module=ctx.trait_scope_by_module, require_env_local=ctx.require_env_local, fn_require_assumed=ctx.fn_require_assumed, traits_in_scope=traits_in_scope, trait_key_for_id=ctx.trait_key_for_id, tc_diag=ctx.tc_diag, type_expr=ctx.type_expr, optional_variant_type=ctx.optional_variant_type, unwrap_ref_type=ctx.unwrap_ref_type, struct_base_and_args=ctx.struct_base_and_args, receiver_place=ctx.receiver_place, receiver_can_mut_borrow=ctx.receiver_can_mut_borrow, receiver_compat=ctx.receiver_compat, receiver_preference=ctx.receiver_preference, args_match_params=ctx.args_match_params, coerce_args_for_params=ctx.coerce_args_for_params, can_ref_to_value_coerce=ctx.can_ref_to_value_coerce, ref_to_value_coerce_applies=ctx.ref_to_value_coerce_applies, rewrite_ref_to_value=ctx.rewrite_ref_to_value, find_thunk_spec_by_id=ctx.find_thunk_spec_by_id, fnptr_consts_by_node_id=ctx.fnptr_consts_by_node_id, infer_receiver_arg_type=ctx.infer_receiver_arg_type, instantiate_sig_with_subst=ctx.instantiate_sig_with_subst, apply_autoborrow_args=ctx.apply_autoborrow_args, label_typeid=ctx.label_typeid, trait_label=ctx.trait_label, require_for_fn=ctx.require_for_fn, extract_conjunctive_facts=ctx.extract_conjunctive_facts, subject_name=ctx.subject_name, normalize_type_key=ctx.normalize_type_key, collect_trait_subjects=ctx.collect_trait_subjects, require_failure=ctx.require_failure, format_failure_message=ctx.format_failure_message, failure_code=ctx.failure_code, pick_best_failure=ctx.pick_best_failure, requirement_notes=ctx.requirement_notes, param_scope_map=ctx.param_scope_map, candidate_key_for_decl=ctx.candidate_key_for_decl, visibility_note=ctx.visibility_note, intrinsic_method_fn_id=ctx.intrinsic_method_fn_id, instantiate_sig=ctx.instantiate_sig, self_mode_from_sig=ctx.self_mode_from_sig, match_impl_type_args=ctx.match_impl_type_args, format_infer_failure=ctx.format_infer_failure, visibility_provenance=ctx.visibility_provenance, module_ids_by_name=ctx.module_ids_by_name, record_instantiation=ctx.record_instantiation, alloc_callsite_id=ctx.alloc_callsite_id, alloc_node_id=ctx.alloc_node_id, binding_unknown_cause=getattr(ctx, "binding_unknown_cause", None), mark_node_unknown_cause=getattr(ctx, "mark_node_unknown_cause", None), expr_unknown_is_caused=getattr(ctx, "expr_unknown_is_caused", None), required_trait_key=required_trait_key)


def declared_ref_formal(
	type_expr: object,
	resolved_tid: TypeId | None,
	type_table: object,
	*,
	generic_param_names: frozenset[str] | set[str] = frozenset(),
) -> bool:
	"""W0 declaration-origin classification, shared by every call family.

	A formal is a DECLARED reference iff its RESOLVED type is REF and its
	declared syntax is not a bare generic-parameter name — so alias-declared
	references (`type Handle = &String`, D6 transparency) count as declared,
	while `x: T` with `T` a trait/method/interface type parameter stays
	generic-by-value even when instantiated at a reference type.
	"""
	if resolved_tid is None:
		return False
	try:
		if type_table.get(resolved_tid).kind is not TypeKind.REF:
			return False
	except Exception:
		return False
	# Interface-schema type-param references carry `param_index`, and it is
	# AUTHORITATIVE: when present, name/args are ignored (see
	# core/generic_type_expr.py — producers differ in what they leave in
	# `name`: None, or "" for the builtin Callback* schemas. LANGUAGE_BUG
	# #5: gating this exemption on `name is None` made
	# `Callback1<&mut Scope, R>.call(&mut s)` read its generic slot as a
	# DECLARED `&mut` formal).
	if getattr(type_expr, "param_index", None) is not None:
		return False
	name = getattr(type_expr, "name", None)
	args = getattr(type_expr, "args", None) or []
	if name is not None and not args and name in generic_param_names:
		return False
	return True


def _generic_param_name(tp: object) -> str | None:
	return tp if isinstance(tp, str) else getattr(tp, "name", None)


def sig_generic_param_names(sig: object) -> frozenset[str]:
	"""Generic-parameter names of a FnSignature (own + impl-level)."""
	names = [
		_generic_param_name(tp)
		for tp in (list(getattr(sig, "type_params", []) or []) + list(getattr(sig, "impl_type_params", []) or []))
	]
	return frozenset(n for n in names if n) | frozenset(["Self"])


def build_declared_ref_mask(
	raw_type_exprs: list | None,
	resolved_param_ids: list,
	type_table: object,
	*,
	generic_param_names: frozenset[str] | set[str] = frozenset(),
	param_names: list | None = None,
	receiver_slot_exempt: bool = True,
) -> list[bool]:
	"""THE single W0 mask constructor. Every call family builds its
	declared-reference mask here (or, for fixed-signature builtins whose
	formals are the hardcoded declaration itself, documents why not).
	Slot 0 is forced False when it is the receiver (`self`) — receiver
	position is outside the rule."""
	mask: list[bool] = []
	for i, pid in enumerate(resolved_param_ids):
		te = raw_type_exprs[i] if raw_type_exprs is not None and i < len(raw_type_exprs) else None
		if (
			receiver_slot_exempt
			and i == 0
			and param_names
			and param_names[0] == "self"
		):
			mask.append(False)
			continue
		mask.append(
			declared_ref_formal(te, pid, type_table, generic_param_names=generic_param_names)
		)
	return mask


def _declared_ref_slots(sig: object, type_table: object) -> list[bool]:
	"""Per formal of the template `sig`: is it declared as a reference?  Unlike the W0 mask, a `self` slot is not
	exempt.  A slot that is False and has a reference type at the call takes the reference by value (spec §3.6)."""
	return build_declared_ref_mask(
		list(getattr(sig, "param_types", None) or []) or None,
		list(sig.param_type_ids),
		type_table,
		generic_param_names=sig_generic_param_names(sig),
		receiver_slot_exempt=False,
	)


def _impl_method_trait_key(ctx: object, fn_id: FunctionId | None, sig: object) -> object | None:
	"""The trait whose method `fn_id` implements (its template signature is `sig`); None for an inherent method and a
	free function."""
	trait_name = getattr(sig, "impl_trait_name", None) if sig is not None else None
	if trait_name is not None:
		return TraitKey(package_id=None, module=getattr(sig, "impl_trait_module", None), name=trait_name)
	if ctx.callable_registry is not None and fn_id is not None:
		reg_decl = ctx.callable_registry.get_by_fn_id(fn_id)
		if reg_decl is not None and reg_decl.kind is CallableKind.METHOD_TRAIT and reg_decl.trait_id is not None and ctx.trait_key_for_id is not None:
			return ctx.trait_key_for_id(reg_decl.trait_id)
	return None


def _trait_method_formals(ctx: object, trait_key: object | None, method_name: str | None, impl_module: str | None) -> tuple[list, frozenset[str]]:
	"""The parameters that the trait declares for `method_name`, and the names that are generic there (the type
	parameters of the trait and of the method, and `Self`).  Empty when the trait or the method is not found."""
	if ctx.trait_index is None or trait_key is None or method_name is None:
		return [], frozenset()
	trait_def = ctx.trait_index.traits_by_id.get(trait_key)
	if trait_def is None:
		# Synthesized keys may lack package_id/module (the signature
		# stores only the trait NAME); match by name, refining by
		# module when both sides carry one.
		want_mod = getattr(trait_key, "module", None)
		matches = [
			(k, v)
			for k, v in ctx.trait_index.traits_by_id.items()
			if getattr(k, "name", None) == getattr(trait_key, "name", None)
			and (want_mod is None or getattr(k, "module", None) == want_mod)
		]
		# One trait def can be registered under several keys (per-world
		# registration in harness pipelines) — dedup by definition identity.
		matches = list({id(v): (k, v) for k, v in reversed(matches)}.values())
		if len(matches) > 1 and want_mod is None and impl_module is not None:
			# Still ambiguous with a module-less key: prefer the trait
			# declared in the DIRECT impl fn own module (declaration
			# provenance follows the resolved impl).
			by_impl_mod = [(k, v) for k, v in matches if getattr(k, "module", None) == impl_module]
			if len(by_impl_mod) == 1:
				matches = by_impl_mod
		if len(matches) == 1:
			trait_def = matches[0][1]
	if trait_def is None:
		return [], frozenset()
	method_sig = next((m for m in getattr(trait_def, "methods", []) or [] if getattr(m, "name", None) == method_name), None)
	generic_names = frozenset(_generic_param_name(tp) for tp in [*(getattr(trait_def, "type_params", None) or []), *(getattr(method_sig, "type_params", None) or [])]) - {None}
	return list(getattr(method_sig, "params", None) or []), generic_names | {"Self"}


def make_call_ctx(**kwargs) -> CallResolverContext:
	ctx = CallResolverContext(**kwargs)
	_require_preseed_type_params(ctx)
	return ctx


def make_resolver_ctx(ctx: CallResolverContext, **overrides) -> ResolverContext:
	return _make_resolver_ctx(ctx, **overrides)


def make_method_ctx(ctx: CallResolverContext, *, diagnostics: list, traits_in_scope: Callable[[], list[TraitKey]], trait_key: TraitKey | None) -> MethodResolverContext:
	return _make_method_ctx(ctx, diagnostics=diagnostics, traits_in_scope=traits_in_scope, trait_key=trait_key)


def resolve_qualified_member_call(
	ctx: ResolverContext,
	qm: object,
	*,
	arg_exprs: list[object],
	arg_types: list[TypeId],
	kw_pairs: list[object],
	expected_type: TypeId | None,
	type_arg_ids: list[TypeId] | None,
	allow_infer: bool,
	call_type_args_span: Span | None,
) -> VariantCtorResolveResult | StructCtorResolveResult | None:
	base_te = getattr(qm, "base_type_expr", None)
	if base_te is None:
		return None
	base_kind = None
	base_name = getattr(base_te, "name", None)
	base_module = getattr(base_te, "module_id", None) or getattr(base_te, "module_alias", None) or ctx.current_module_name
	if base_kind is None:
		base_tid = resolve_opaque_type(base_te, ctx.type_table, module_id=base_module, type_params=ctx.type_param_map, allow_generic_base=True)
		if base_tid is not None:
			base_def = ctx.type_table.get(base_tid)
			if base_def.kind is TypeKind.VARIANT:
				base_kind = TypeKind.VARIANT
			elif base_def.kind is TypeKind.STRUCT:
				base_kind = TypeKind.STRUCT
	if base_kind is TypeKind.VARIANT:
		return resolve_variant_ctor(
			ctx,
			qm,
			arg_exprs=arg_exprs,
			arg_types=arg_types,
			kw_pairs=kw_pairs,
			expected_type=expected_type,
			type_arg_ids=type_arg_ids,
			allow_infer=allow_infer,
			call_type_args_span=call_type_args_span,
		)
	return None


def resolve_nonvariant_qualified_static_call(
	ctx: ResolverContext,
	qm: object,
	*,
	arg_types: list[TypeId],
	expected_type: TypeId | None,
	type_arg_ids: list[TypeId] | None,
	allow_infer: bool,
	call_type_args_span: Span | None,
) -> MethodCallResult | None:
	base_te = getattr(qm, "base_type_expr", None)
	if base_te is None:
		return None
	base_module = getattr(base_te, "module_id", None) or getattr(base_te, "module_alias", None) or ctx.current_module_name
	base_tid = resolve_opaque_type(base_te, ctx.type_table, module_id=base_module, type_params=ctx.type_param_map, allow_generic_base=True)
	if base_tid is None:
		return None
	base_def = ctx.type_table.get(base_tid)
	if base_def.kind is TypeKind.VARIANT:
		return None
	base_base_id, base_args = ctx.struct_base_and_args(base_tid)
	candidates_seen = False
	receiver_required = False
	infer_error = None
	for fn_id, sig in (ctx.signatures_by_id or {}).items():
		impl_tid = getattr(sig, "impl_target_type_id", None)
		if impl_tid is None:
			continue
		if (sig.method_name or sig.name) != qm.member:
			continue
		impl_base_id, _impl_args = ctx.struct_base_and_args(impl_tid)
		if impl_base_id != base_base_id:
			continue
		candidates_seen = True
		param_type_ids = list(getattr(sig, "param_type_ids", []) or [])
		ret_tid = getattr(sig, "return_type_id", None)
		if ret_tid is None:
			continue
		impl_target_type_args = list(getattr(sig, "impl_target_type_args", None) or [])
		impl_type_params = list(getattr(sig, "impl_type_params", None) or [])
		impl_subst = None
		if impl_target_type_args and impl_type_params:
			impl_subst = ctx.match_impl_type_args(template_args=impl_target_type_args, recv_args=list(base_args), impl_type_params=impl_type_params)
			if impl_subst is None:
				continue
		if impl_subst is None and impl_type_params and len(impl_type_params) == len(base_args):
			impl_subst = Subst(owner=impl_type_params[0].id.owner, args=list(base_args))
		if impl_subst is None and base_args and list(_impl_args) != list(base_args):
			continue
		if impl_subst is not None:
			param_type_ids = [apply_subst(p, impl_subst, ctx.type_table) for p in param_type_ids]
			ret_tid = apply_subst(ret_tid, impl_subst, ctx.type_table)
		self_mode = ctx.self_mode_from_sig(sig)
		if param_type_ids:
			compat_ok, _needs_autoborrow = ctx.receiver_compat(base_tid, param_type_ids[0], self_mode)
			if compat_ok:
				receiver_required = True
				continue
		sig_for_call = sig
		if impl_subst is not None:
			sig_for_call = replace(sig, param_type_ids=list(param_type_ids), return_type_id=ret_tid, impl_type_params=[], impl_target_type_args=[])
		inst_res = ctx.instantiate_sig(
			sig=sig_for_call,
			arg_types=arg_types,
			expected_type=expected_type,
			explicit_type_args=type_arg_ids,
			allow_infer=allow_infer,
			diag_span=call_type_args_span or getattr(qm, "loc", Span()),
			call_kind="associated",
			call_name=qm.member,
		)
		if inst_res.error:
			infer_error = inst_res
			continue
		if inst_res.inst_params is None or inst_res.inst_return is None:
			continue
		inst_params = list(inst_res.inst_params)
		inst_return = inst_res.inst_return
		coerced = list(arg_types)
		if not ctx.args_match_params(inst_params, coerced):
			coerced = ctx.coerce_args_for_params(inst_params, coerced)
		if not ctx.args_match_params(inst_params, coerced):
			continue
		can_throw = True
		if sig.declared_can_throw is not None:
			can_throw = bool(sig.declared_can_throw)
		info = CallInfo(target=CallTarget.direct(fn_id), sig=CallSig(param_types=tuple(inst_params), user_ret_type=inst_return, can_throw=can_throw, declared_terminal_throws=bool(getattr(sig, "declared_terminal_throws", False))))
		inferred_fn_args = tuple(getattr(getattr(inst_res, "subst", None), "args", []) or [])
		return MethodCallResult(inst_return, info, {"inferred_fn_args": inferred_fn_args})
	if receiver_required:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"E-QMEM-RECEIVER-REQUIRED: '{qm.member}' on type '{ctx.pretty_type_name(base_tid, current_module=ctx.current_module_name)}' requires a receiver argument",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return MethodCallResult(ctx.unknown_ty, None)
	if infer_error is not None:
		msg, notes = ctx.format_infer_failure(infer_error.context, infer_error)
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"cannot infer type arguments for associated function '{qm.member}'",
				severity="error",
				span=call_type_args_span or getattr(qm, "loc", Span()),
				notes=[msg] + list(notes),
				code=_infer_failure_code(infer_error),
			)
		)
		return MethodCallResult(ctx.unknown_ty, None)
	if candidates_seen:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"E-QMEM-NO-OVERLOAD: no overload of '{qm.member}' on type '{ctx.pretty_type_name(base_tid, current_module=ctx.current_module_name)}' matches provided arguments",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return MethodCallResult(ctx.unknown_ty, None)
	if base_def.kind in (TypeKind.STRUCT, TypeKind.ARRAY, TypeKind.REF):
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"E-QMEM-NO-MEMBER: member '{qm.member}' not found on type '{ctx.pretty_type_name(base_tid, current_module=ctx.current_module_name)}'",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return MethodCallResult(ctx.unknown_ty, None)
	return None


def resolve_variant_ctor(
	ctx: ResolverContext,
	qm: object,
	*,
	arg_exprs: list[object],
	arg_types: list[TypeId],
	kw_pairs: list[object],
	expected_type: TypeId | None,
	type_arg_ids: list[TypeId] | None,
	allow_infer: bool,
	call_type_args_span: Span | None,
) -> VariantCtorResolveResult | None:
	if drift_debug.enabled("call_resolve"):
		member = getattr(qm, "member", None)
		if member == "Next":
			base_te_dbg = getattr(qm, "base_type_expr", None)
			base_mod_dbg = getattr(base_te_dbg, "module_id", None) if base_te_dbg is not None else None
			print(
				f"[call_resolve_debug] resolve_variant_ctor member=Next base_mod={base_mod_dbg} current_module={ctx.current_module_name}",
				file=sys.stderr,
			)
	base_te = getattr(qm, "base_type_expr", None)
	if base_te is None:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message="E-QMEM-NONVARIANT: qualified member base is not a variant type",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return None
	base_tid = resolve_opaque_type(
		base_te,
		ctx.type_table,
		module_id=getattr(base_te, "module_id", None) or getattr(base_te, "module_alias", None) or ctx.current_module_name,
		type_params=ctx.type_param_map,
		allow_generic_base=True,
	)
	if base_tid is None:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message="E-QMEM-NONVARIANT: qualified member base is not a variant type",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return None
	if ctx.type_table.get(base_tid).kind is not TypeKind.VARIANT:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message="E-QMEM-NONVARIANT: qualified member base is not a variant type",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return None
	schema = ctx.type_table.get_variant_schema(base_tid)
	if schema is None:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message="internal: missing variant schema for qualified member base (compiler bug)",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return None
	arm_schema = next((a for a in schema.arms if a.name == qm.member), None)
	if arm_schema is None:
		ctors = ctx.format_ctor_signature_list(schema=schema, instance=None, current_module=ctx.current_module_name)
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=(
					f"E-QMEM-NO-CTOR: constructor '{qm.member}' not found in variant "
					f"'{ctx.pretty_type_name(base_tid, current_module=ctx.current_module_name)}'. "
					f"Available constructors: {', '.join(ctors)}"
				),
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return None
	if schema.tombstone_ctor == arm_schema.name:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"E-QMEM-TOMBSTONE: constructor '{arm_schema.name}' is internal and cannot be constructed",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return None
	if not arg_exprs and not kw_pairs and expected_type is not None and not type_arg_ids:
		exp_schema = ctx.type_table.get_variant_schema(expected_type)
		if exp_schema is not None:
			exp_arm = next((a for a in exp_schema.arms if a.name == qm.member), None)
			if exp_arm is not None and not exp_arm.fields:
				return VariantCtorResolveResult(expected_type, [], [], [])
	type_params: list[TypeParam] = []
	typevar_ids: list[TypeId] = []
	if schema.type_params:
		owner = FunctionId(module="lang.__internal", name=f"__variant_{schema.module_id}::{schema.name}", ordinal=0)
		for idx, tp_name in enumerate(schema.type_params):
			param_id = TypeParamId(owner=owner, index=idx)
			type_params.append(TypeParam(id=param_id, name=tp_name, span=None))
			typevar_ids.append(ctx.type_table.ensure_typevar(param_id, name=tp_name))
	type_cache: dict[tuple[TypeId, tuple[TypeId, ...]], TypeId] = {}

	def _lower_generic_expr(expr: GenericTypeExpr) -> TypeId:
		if expr.param_index is not None:
			idx = int(expr.param_index)
			if 0 <= idx < len(typevar_ids):
				return typevar_ids[idx]
			return ctx.unknown_ty
		name = expr.name
		if name in FIXED_WIDTH_TYPE_NAMES:
			if ctx.fixed_width_allowed(expr.module_id or schema.module_id or ctx.current_module_name):
				return ctx.type_table.ensure_named(name, module_id=expr.module_id or schema.module_id)
			ctx.diagnostics.append(
				ctx.tc_diag(
					message=(
						f"fixed-width type '{name}' is reserved in v1; "
						"use Int/Uint/Float or Byte"
					),
					code="E_FIXED_WIDTH_RESERVED",
					severity="error",
					span=_best_effort_span(expr),
				)
			)
			return ctx.unknown_ty
		if name == "Int":
			return ctx.int_ty
		if name == "Uint":
			return ctx.uint_ty
		if name in ("Uint64", "u64"):
			return ctx.uint64_ty
		if name == "Byte":
			return ctx.byte_ty
		if name == "Int32":
			return ctx.type_table.ensure_int32()
		if name == "Uint32":
			return ctx.type_table.ensure_uint32()
		if name == "Bool":
			return ctx.bool_ty
		if name == "Float":
			return ctx.float_ty
		if name == "String":
			return ctx.string_ty
		if name == "Void":
			return ctx.void_ty
		if name == "Error":
			return ctx.error_ty
		if name == "Unknown":
			return ctx.unknown_ty
		if name in {"&", "&mut"} and expr.args:
			inner = _lower_generic_expr(expr.args[0])
			return ctx.type_table.ensure_ref_mut(inner) if name == "&mut" else ctx.type_table.ensure_ref(inner)
		if name == "Array" and expr.args:
			elem = _lower_generic_expr(expr.args[0])
			span = Span.from_loc(getattr(expr.args[0], "loc", None)) if expr.args else Span()
			if ctx.reject_zst_array(elem, span=span):
				return ctx.unknown_ty
			return ctx.type_table.new_array(elem)
		origin_mod = expr.module_id or schema.module_id
		alias_def = ctx.type_table.lookup_type_alias(module_id=origin_mod, name=name)
		if alias_def is not None:
			alias_params, alias_target, _loc = alias_def
			if len(expr.args) != len(alias_params):
				return ctx.unknown_ty
			type_param_bindings: dict[str, TypeId] = {}
			for idx, param_name in enumerate(alias_params):
				type_param_bindings[param_name] = _lower_generic_expr(expr.args[idx])
			return resolve_opaque_type(
				alias_target,
				ctx.type_table,
				module_id=origin_mod,
				type_params=type_param_bindings,
				allow_generic_base=True,
			)
		base_id = (
			ctx.type_table.get_nominal(kind=TypeKind.STRUCT, module_id=origin_mod, name=name)
			or ctx.type_table.get_nominal(kind=TypeKind.VARIANT, module_id=origin_mod, name=name)
			or (ctx.type_table.ensure_optional_base() if name == "Optional" and expr.module_id is None else ctx.type_table.ensure_named(name, module_id=origin_mod))
		)
		if expr.args:
			if base_id in ctx.type_table.struct_bases:
				base_schema = ctx.type_table.struct_bases.get(base_id)
				if base_schema is not None and not base_schema.type_params:
					ctx.diagnostics.append(
						ctx.tc_diag(
							message=f"type '{name}' is not generic",
							code="E-TYPE-NOT-GENERIC",
							severity="error",
							span=Span.from_loc(getattr(expr, "loc", None)),
						)
					)
					return ctx.unknown_ty
			elif base_id in ctx.type_table.variant_schemas:
				base_schema = ctx.type_table.variant_schemas.get(base_id)
				if base_schema is not None and not base_schema.type_params:
					ctx.diagnostics.append(
						ctx.tc_diag(
							message=f"type '{name}' is not generic",
							code="E-TYPE-NOT-GENERIC",
							severity="error",
							span=Span.from_loc(getattr(expr, "loc", None)),
						)
					)
					return ctx.unknown_ty
			else:
				ctx.diagnostics.append(
					ctx.tc_diag(
						message=f"unknown generic type '{name}'",
						code="E-TYPE-UNKNOWN",
						severity="error",
						span=Span.from_loc(getattr(expr, "loc", None)),
					)
				)
				return ctx.unknown_ty
		if expr.args:
			arg_ids = [_lower_generic_expr(a) for a in expr.args]
			if base_id in ctx.type_table.variant_schemas:
				if any(ctx.type_table.get(a).kind is TypeKind.TYPEVAR for a in arg_ids):
					key = (base_id, tuple(arg_ids))
					if key not in type_cache:
						td = ctx.type_table.get(base_id)
						type_cache[key] = ctx.type_table._add(
							TypeKind.VARIANT,
							td.name,
							list(arg_ids),
							register_named=False,
							module_id=td.module_id,
						)
					return type_cache[key]
				return ctx.type_table.ensure_instantiated(base_id, arg_ids)
			# Symmetric struct path: a generic STRUCT field type (e.g.
			# `Pair<Int, String>`) must be INSTANTIATED with its supplied args,
			# not returned as the bare generic base.  Without this the arm field
			# type collapsed to `Pair<Unknown, Unknown>` (the base's unbound
			# typevars), which the strict constructor boundary then (correctly)
			# saw as a mismatch against the concrete argument.  Template form when
			# an arg still carries a typevar (the field references the enclosing
			# variant's own type params), else a concrete instantiation.
			if base_id in ctx.type_table.struct_bases:
				if any(ctx.type_table.has_typevar(a) for a in arg_ids):
					return ctx.type_table.ensure_struct_template(base_id, arg_ids)
				return ctx.type_table.ensure_struct_instantiated(base_id, arg_ids)
		return base_id

	param_type_ids: list[TypeId] = []
	for f in arm_schema.fields:
		param_type_ids.append(_lower_generic_expr(f.type_expr))
	ret_type_id = base_tid
	if schema.type_params:
		ret_type_id = _lower_generic_expr(
			GenericTypeExpr.named(
				schema.name,
				args=[GenericTypeExpr.param(i) for i in range(len(schema.type_params))],
				module_id=schema.module_id,
			)
		)
	if type_arg_ids is None and hasattr(base_te, "args") and getattr(base_te, "args"):
		try:
			type_arg_ids = [resolve_opaque_type(arg, ctx.type_table, module_id=ctx.current_module_name, type_params=ctx.type_param_map, allow_generic_base=True) for arg in getattr(base_te, "args", [])]
		except Exception:
			type_arg_ids = None
	elif type_arg_ids is not None and hasattr(base_te, "args") and getattr(base_te, "args"):
		ctx.diagnostics.append(
			ctx.tc_diag(
				message="E-QMEM-DUP-TYPEARGS: qualified constructor may specify type arguments only once",
				severity="error",
				span=call_type_args_span or getattr(qm, "loc", Span()),
			)
		)
		return None
	if schema.type_params and expected_type is None and not type_arg_ids and not arg_exprs:
		hint = (
			"Hint: qualify the constructor (e.g., `Optional<T>::None()` or `Optional::None<type T>()`)."
		)
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"E-QMEM-CANNOT-INFER: constructor '{qm.member}' needs an expected type to infer type parameters (underconstrained). {hint}",
				severity="error",
				span=getattr(qm, "loc", Span()),
				notes=[hint, "underconstrained"],
			)
		)
		return None
	if not schema.type_params and not arm_schema.fields and not arg_exprs and not kw_pairs and not type_arg_ids:
		return VariantCtorResolveResult(base_tid, [], [], [])
	ctor_sig = FnSignature(
		name=qm.member,
		param_type_ids=param_type_ids,
		return_type_id=ret_type_id,
		type_params=type_params,
		module=ctx.current_module_name,
	)
	_ctor_field_spec = CtorFieldSpec(field_names=tuple(f.name for f in arm_schema.fields))
	_ctor_pre = ctor_call_issues(len(arg_exprs), tuple(kw.name for kw in kw_pairs), _ctor_field_spec, ctor_label="variant", span=getattr(qm, "loc", Span()))
	_ctor_pre_codes = {i.code for i in _ctor_pre}
	if "E_CTOR_MIXED_ARGS" in _ctor_pre_codes:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message="E-QMEM-MIXED-ARGS: constructor calls cannot mix positional and named arguments in v1",
				severity="error",
				span=getattr(qm, "loc", Span()),
			)
		)
		return None
	# K42: canonicalize FORWARD_NOMINAL expected_type to actual VARIANT so
	# that instantiate_sig can unify the constructor return type with the
	# expected type and the fallback can find the variant instance.
	if expected_type is not None:
		_etd = ctx.type_table.get(expected_type)
		if _etd.kind is TypeKind.FORWARD_NOMINAL and _etd.param_types:
			_resolved_base = (
				ctx.type_table.get_nominal(kind=TypeKind.VARIANT, module_id=_etd.module_id, name=_etd.name)
				or ctx.type_table.find_unique_nominal_by_name(kind=TypeKind.VARIANT, name=_etd.name)
			)
			if _resolved_base is not None:
				_has_tv = any(ctx.type_table.has_typevar(p) for p in _etd.param_types)
				try:
					if _has_tv:
						expected_type = ctx.type_table.ensure_variant_template(_resolved_base, list(_etd.param_types))
					else:
						expected_type = ctx.type_table.ensure_variant_instantiated(_resolved_base, list(_etd.param_types))
				except (ValueError, KeyError):
					pass
	inst_res = ctx.instantiate_sig(
		sig=ctor_sig,
		arg_types=arg_types,
		expected_type=expected_type,
		explicit_type_args=type_arg_ids,
		allow_infer=allow_infer,
		diag_span=call_type_args_span or getattr(qm, "loc", Span()),
		call_kind="ctor",
		call_name=qm.member,
	)
	if inst_res.error and expected_type is not None and not type_arg_ids:
		exp_inst = ctx.type_table.get_variant_instance(expected_type)
		if exp_inst is not None and exp_inst.type_args:
			inst_res = ctx.instantiate_sig(
				sig=ctor_sig,
				arg_types=arg_types,
				expected_type=expected_type,
				explicit_type_args=list(exp_inst.type_args),
				allow_infer=allow_infer,
				diag_span=call_type_args_span or getattr(qm, "loc", Span()),
				call_kind="ctor",
				call_name=qm.member,
			)
	if inst_res.error and inst_res.error.kind is InferErrorKind.TYPEARG_COUNT:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=(
					f"E-QMEM-TYPEARGS-ARITY: expected {len(schema.type_params)} type arguments, got {len(type_arg_ids or [])}"
				),
				severity="error",
				span=call_type_args_span or getattr(qm, "loc", Span()),
			)
		)
		return None
	if inst_res.error and inst_res.error.kind is InferErrorKind.NO_TYPEPARAMS:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message="constructor does not accept type arguments; use the non-generic form instead",
				severity="error",
				span=call_type_args_span or getattr(qm, "loc", Span()),
			)
		)
		return None
	if inst_res.error:
		inst_res = _infer_failure_beyond_caused_args(ctx, inst_res, arg_exprs or [kw.value for kw in kw_pairs], arg_types)
		if inst_res is None:
			return None
		msg, notes = ctx.format_infer_failure(inst_res.context, inst_res)
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"cannot infer type arguments for variant '{schema.name}'",
				severity="error",
				span=call_type_args_span or getattr(qm, "loc", Span()),
				notes=[msg] + list(notes),
				code=_infer_failure_code(inst_res),
			)
		)
		return None
	if inst_res.inst_params is None or inst_res.inst_return is None:
		return None
	inst_return = inst_res.inst_return
	ctor_arg_field_indices: list[int] = []
	if kw_pairs:
		_kw_by_name = {kw.name: kw for kw in kw_pairs}
		for issue in _ctor_pre:
			if issue.code == "E_CTOR_UNKNOWN_FIELD":
				_fn = issue.notes[0].removeprefix("field=") if issue.notes else "?"
				_kw_obj = _kw_by_name.get(_fn)
				ctx.diagnostics.append(
					ctx.tc_diag(
						message=f"E-QMEM-NO-FIELD: constructor field '{_fn}' not found on '{qm.member}'",
						severity="error",
						span=getattr(_kw_obj, "loc", Span()) if _kw_obj else Span(),
					)
				)
				return None
			if issue.code == "E_CTOR_DUPLICATE_FIELD":
				_fn = issue.notes[0].removeprefix("field=") if issue.notes else "?"
				_kw_obj = _kw_by_name.get(_fn)
				ctx.diagnostics.append(
					ctx.tc_diag(
						message=f"E-QMEM-DUP-FIELD: duplicate constructor field '{_fn}' on '{qm.member}'",
						severity="error",
						span=getattr(_kw_obj, "loc", Span()) if _kw_obj else Span(),
					)
				)
				return None
			if issue.code == "E_CTOR_MISSING_FIELDS":
				# Mirror the struct-ctor missing-field diagnostic so a named
				# variant construction missing a payload reports the payload
				# name(s) clearly, instead of falling through to the internal
				# "CallInfo param layout mismatch (checker bug)" guard.
				_missing_names = [n.removeprefix("field=") for n in issue.notes]
				_first_kw = kw_pairs[0] if kw_pairs else None
				ctx.diagnostics.append(
					ctx.tc_diag(
						message=f"E-QMEM-MISSING-FIELD: missing payload field(s) for '{qm.member}': {', '.join(_missing_names)}",
						severity="error",
						span=getattr(_first_kw, "loc", Span()) if _first_kw else getattr(qm, "loc", Span()),
					)
				)
				return None
		field_indices = {f.name: idx for idx, f in enumerate(arm_schema.fields)}
		ordered_args: list[object] = []
		for kw in kw_pairs:
			ctor_arg_field_indices.append(field_indices[kw.name])
			ordered_args.append(kw.value)
		ctor_args = ordered_args
	else:
		ctor_arg_field_indices = list(range(len(arg_exprs)))
		ctor_args = arg_exprs
	return VariantCtorResolveResult(inst_return, list(inst_res.inst_params), ctor_arg_field_indices, ctor_args)


def _ctor_dealias_zero_param(type_table, ty: TypeId, *, _seen: set[tuple[str | None, str]] | None = None) -> TypeId:
	"""Canonical constructor-argument dealiasing (file-level; shared by the
	struct and variant constructor boundaries).  Strips zero-parameter type
	aliases and recurses structurally through refs / arrays / struct & variant
	instantiations so a `_ctor_same_type` comparison sees the underlying nominal
	identity rather than an alias spelling.  Lifted verbatim out of the struct
	constructor's former local closure so the variant boundary can reuse the
	exact same equivalence semantics (LANGUAGE_BUG: typed-catch `Error` binder
	accepted where a native error struct field is required)."""
	seen = _seen if _seen is not None else set()
	td = type_table.get(ty)
	if td.kind is TypeKind.REF and td.param_types:
		inner = _ctor_dealias_zero_param(type_table, td.param_types[0], _seen=seen)
		return type_table.ensure_ref_mut(inner) if td.ref_mut else type_table.ensure_ref(inner)
	if td.kind is TypeKind.ARRAY and td.param_types:
		elem = _ctor_dealias_zero_param(type_table, td.param_types[0], _seen=seen)
		return type_table.new_array(elem)
	inst = type_table.get_struct_instance(ty)
	if inst is not None and inst.type_args:
		new_args = [_ctor_dealias_zero_param(type_table, arg, _seen=seen) for arg in inst.type_args]
		return type_table.ensure_struct_template(inst.base_id, new_args) if any(type_table.has_typevar(arg) for arg in new_args) else type_table.ensure_struct_instantiated(inst.base_id, new_args)
	vinst = type_table.get_variant_instance(ty)
	if vinst is not None and vinst.type_args:
		new_args = [_ctor_dealias_zero_param(type_table, arg, _seen=seen) for arg in vinst.type_args]
		return type_table.ensure_variant_template(vinst.base_id, new_args) if any(type_table.has_typevar(arg) for arg in new_args) else type_table.ensure_variant_instantiated(vinst.base_id, new_args)
	mod = td.module_id
	name = td.name
	alias_def = type_table.lookup_type_alias(module_id=mod, name=name)
	if alias_def is None:
		return ty
	alias_params, alias_target, _loc = alias_def
	if alias_params:
		return ty
	alias_key = (mod, name)
	if alias_key in seen:
		return ty
	resolved = resolve_opaque_type(alias_target, type_table, module_id=mod, type_params=None, allow_generic_base=True)
	return _ctor_dealias_zero_param(type_table, resolved, _seen=seen | {alias_key})


def _ctor_same_type(type_table, a: TypeId, b: TypeId, *, current_module_name: str, default_package: Optional[str], module_packages: dict) -> bool:
	"""Canonical constructor-argument type equivalence (file-level; shared by
	the struct and variant constructor boundaries).  Compares two TypeIds after
	zero-parameter alias dealiasing, package-normalizing the type keys, with the
	same typevar-name and nothrow->throwing-fn subtyping carve-outs the struct
	constructor has always used.  Reused at the variant payload boundary so a
	type the inferencer unified loosely (e.g. a typed-catch `Error` projection
	view) but that is NOT the field type is rejected instead of miscompiled."""
	a = _ctor_dealias_zero_param(type_table, a)
	b = _ctor_dealias_zero_param(type_table, b)
	if a == b:
		return True
	key_a = normalize_type_key(
		type_key_from_typeid(type_table, a),
		module_name=current_module_name,
		default_package=default_package,
		module_packages=module_packages,
	)
	key_b = normalize_type_key(
		type_key_from_typeid(type_table, b),
		module_name=current_module_name,
		default_package=default_package,
		module_packages=module_packages,
	)
	if type_table.has_typevar(a) or type_table.has_typevar(b):
		if key_a.name == key_b.name and len(key_a.args) == len(key_b.args):
			return True
	if key_a == key_b:
		return True
	# nothrow fn is assignable to throwing fn type (subtyping):
	# Fn(...) nothrow -> R  ⊆  Fn(...) -> R
	if key_a.name == "fn" and key_b.name == "fn" and key_a.args == key_b.args and key_a.fn_throws is False and key_b.fn_throws is True:
		return True
	return False


def _ctor_canonical_identity(type_table, a: TypeId, b: TypeId, *, current_module_name: str, default_package: Optional[str], module_packages: dict) -> bool:
	"""Strict canonical type IDENTITY: zero-parameter alias dealiasing, exact
	TypeId match, and normalized TypeKey equality — and NOTHING else.

	Unlike `_ctor_same_type` this deliberately omits the same-named-typevar and
	nothrow->throwing-fn subtyping carve-outs: those are valid *assignment*
	relaxations for ordinary constructor arguments, but unsafe where pointee
	IDENTITY is required (the unsafe `Ptr<T> -> &T` / `Ptr<T> -> &mut T`
	coercion — a `Ptr<fn() nothrow>` is NOT the same referent as a `&fn()`, and
	`&mut` aliasing must not be widened by a subtype relation)."""
	a = _ctor_dealias_zero_param(type_table, a)
	b = _ctor_dealias_zero_param(type_table, b)
	if a == b:
		return True
	key_a = normalize_type_key(
		type_key_from_typeid(type_table, a),
		module_name=current_module_name,
		default_package=default_package,
		module_packages=module_packages,
	)
	key_b = normalize_type_key(
		type_key_from_typeid(type_table, b),
		module_name=current_module_name,
		default_package=default_package,
		module_packages=module_packages,
	)
	return key_a == key_b


def _ctor_whole_binder_binding_id(arg: object) -> int | None:
	"""Return the binding id of `arg` when it is a *whole-binder* use of a
	local — a bare var, a projection-free place, or a `move` of one — and None
	otherwise (a field projection like `e.msg` is NOT a whole-binder use).
	Used only to provenance-specialize the variant-payload mismatch diagnostic
	for typed-catch binders; never affects acceptance."""
	node = arg
	if isinstance(node, H.HMove):
		node = node.subject
	if isinstance(node, H.HPlaceExpr):
		if node.projections:
			return None
		node = node.base
	if isinstance(node, H.HVar):
		return node.binding_id
	return None


def resolve_struct_ctor(
	ctx: ResolverContext,
	*,
	struct_id: TypeId,
	struct_name: str,
	arg_exprs: list[object],
	arg_types: list[TypeId],
	kw_pairs: list[object],
	expected_type: TypeId | None,
	type_arg_ids: list[TypeId] | None,
	allow_infer: bool,
	call_type_args_span: Span | None,
	span: Span,
) -> StructCtorResolveResult | None:
	struct_def = ctx.type_table.get(struct_id)
	if struct_def.kind is not TypeKind.STRUCT:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"internal: struct schema '{struct_name}' is not a STRUCT TypeId",
				severity="error",
				span=span,
			)
		)
		return None
	struct_inst = ctx.type_table.get_struct_instance(struct_id)
	base_id = struct_inst.base_id if struct_inst is not None else struct_id
	schema = ctx.type_table.get_struct_schema(base_id)
	if schema is None:
		ctx.diagnostics.append(ctx.tc_diag(message=f"internal: missing schema for struct '{struct_name}'", severity="error", span=span))
		return _STRUCT_CTOR_ERRORED
	if expected_type is not None:
		exp_inst = ctx.type_table.get_struct_instance(expected_type)
		if exp_inst is not None and exp_inst.base_id == base_id:
			struct_id = expected_type
			struct_inst = exp_inst
	if struct_inst is not None:
		field_names = list(struct_inst.field_names)
		field_types = list(struct_inst.field_types)
	else:
		field_names = [f.name for f in schema.fields]
		field_types = list(struct_def.param_types)
	if struct_inst is None and schema.type_params:
		if (not type_arg_ids) and expected_type is not None:
			exp_inst = ctx.type_table.get_struct_instance(expected_type)
			if exp_inst is not None and exp_inst.base_id == base_id:
				type_arg_ids = list(exp_inst.type_args)
		param_ids = ctx.type_table.get_struct_type_param_ids(base_id) or []
		type_params: list[TypeParam] = []
		typevar_ids: list[TypeId] = []
		for idx, name in enumerate(schema.type_params):
			if idx < len(param_ids):
				param_id = param_ids[idx]
			else:
				param_id = TypeParamId(owner=FunctionId(module="lang.__internal", name=f"__struct_{schema.module_id}::{schema.name}", ordinal=0), index=idx)
			type_params.append(TypeParam(id=param_id, name=name, span=None))
			typevar_ids.append(ctx.type_table.ensure_typevar(param_id, name=name))
		local_type_param_map = {name: typevar_ids[idx] for idx, name in enumerate(schema.type_params) if idx < len(typevar_ids)}
		def _lower_generic_expr(expr: object) -> TypeId:
			if hasattr(expr, "param_index") and getattr(expr, "param_index", None) is not None:
				idx = int(getattr(expr, "param_index"))
				if 0 <= idx < len(typevar_ids):
					return typevar_ids[idx]
				return ctx.unknown_ty
			return resolve_opaque_type(expr, ctx.type_table, module_id=schema.module_id or ctx.current_module_name, type_params=local_type_param_map)
		field_types = [_lower_generic_expr(f.type_expr) for f in schema.fields]
		ret_type_id = ctx.type_table.ensure_struct_template(base_id, typevar_ids)
		ctor_sig = FnSignature(name=struct_name, param_type_ids=list(field_types), return_type_id=ret_type_id, type_params=list(type_params), param_names=list(field_names), module=schema.module_id or ctx.current_module_name)
		inst_res = ctx.instantiate_sig(sig=ctor_sig, arg_types=arg_types, expected_type=expected_type, explicit_type_args=type_arg_ids, allow_infer=allow_infer, diag_span=call_type_args_span or span, call_kind="ctor", call_name=struct_name)
		if inst_res.error and inst_res.error.kind is InferErrorKind.TYPEARG_COUNT:
			ctx.diagnostics.append(ctx.tc_diag(message=(f"type argument count mismatch for struct '{struct_name}': expected {len(schema.type_params)}, got {len(type_arg_ids or [])}"), severity="error", span=call_type_args_span or span))
			return _STRUCT_CTOR_ERRORED
		if inst_res.error and inst_res.error.kind is InferErrorKind.NO_TYPEPARAMS:
			ctx.diagnostics.append(ctx.tc_diag(message=f"struct '{struct_name}' does not accept type arguments", severity="error", span=call_type_args_span or span))
			return _STRUCT_CTOR_ERRORED
		if inst_res.error:
			inst_res = _infer_failure_beyond_caused_args(ctx, inst_res, arg_exprs or [kw.value for kw in kw_pairs], arg_types)
			if inst_res is None:
				return _STRUCT_CTOR_ERRORED
			msg, notes = ctx.format_infer_failure(inst_res.context, inst_res)
			field_notes = [f"field '{n}'" for n in field_names]
			ctx.diagnostics.append(ctx.tc_diag(message=f"cannot infer type arguments for struct '{struct_name}'", severity="error", span=call_type_args_span or span, notes=[msg] + list(notes) + field_notes, code=_infer_failure_code(inst_res)))
			return _STRUCT_CTOR_ERRORED
		if inst_res.inst_params is None or inst_res.inst_return is None:
			return None
		field_types = list(inst_res.inst_params)
		struct_id = inst_res.inst_return
	ctx.enforce_struct_requires(struct_id, span)
	for fname in field_names:
		ctx.ensure_field_visible(struct_id, fname, span)
	if len(field_names) != len(field_types):
		ctx.diagnostics.append(ctx.tc_diag(message=f"internal: struct '{struct_name}' schema/type mismatch", severity="error", span=span))
		return StructCtorResolveResult(struct_id, field_types, [], list(arg_exprs))
	def _dealias_zero_param(ty: TypeId, *, _seen: set[tuple[str | None, str]] | None = None) -> TypeId:
		return _ctor_dealias_zero_param(ctx.type_table, ty, _seen=_seen)
	def _same_type(a: TypeId, b: TypeId) -> bool:
		return _ctor_same_type(ctx.type_table, a, b, current_module_name=ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages)
	_struct_field_spec = CtorFieldSpec(field_names=tuple(field_names))
	_struct_pre = ctor_call_issues(len(arg_exprs), tuple(kw.name for kw in kw_pairs), _struct_field_spec, ctor_label="struct", span=span)
	_struct_pre_codes = {i.code for i in _struct_pre}
	if "E_CTOR_MIXED_ARGS" in _struct_pre_codes:
		ctx.diagnostics.append(ctx.tc_diag(message=f"cannot mix positional and named arguments for struct '{struct_name}'", severity="error", span=span))
		return _STRUCT_CTOR_ERRORED
	ctor_arg_field_indices: list[int] = []
	ctor_args: list[object] = []
	if arg_exprs:
		if "E_CTOR_ARITY_MISMATCH" in _struct_pre_codes:
			ctx.diagnostics.append(ctx.tc_diag(message=f"struct '{struct_name}' constructor expects {len(field_types)} args, got {len(arg_exprs)}", severity="error", span=span))
			return StructCtorResolveResult(struct_id, field_types, [], list(arg_exprs))
		ctor_arg_field_indices = list(range(len(arg_exprs)))
		ctor_args = list(arg_exprs)
		for idx, (have, want) in enumerate(zip(arg_types, field_types)):
			if ctx.type_table.has_typevar(have) or ctx.type_table.has_typevar(want):
				continue
			if _has_caused_unknown_arg(ctx, [arg_exprs[idx]], [have]):
				continue
			if not _same_type(have, want):
				# Patch B Site 2: bare lambda / fn-ref to a concrete `Callback*` /
				# `CallbackThrow*` field is implicitly wrapped here, before the
				# iface_coercion fallback fires (which would otherwise lower via
				# `M.ConstructIfaceValue` over a value that does not implement the
				# interface).
				_wrap_res = _try_wrap_arg_for_callback_field(ctx, arg=arg_exprs[idx], have_ty=have, want_ty=want)
				if _wrap_res.is_wrapped:
					arg_exprs[idx] = _wrap_res.cb_call
					ctor_args[idx] = _wrap_res.cb_call
					arg_types[idx] = _wrap_res.cb_ty
					continue
				if _wrap_res.is_rejected:
					# Diagnostic already in stream (or arg already poisoned);
					# return the ERRORED sentinel so the outer caller short-
					# circuits instead of falling through to free-fn / kwargs
					# resolution and emitting unrelated cascade noise.
					return _STRUCT_CTOR_ERRORED
				# `&T → T` coercion at struct ctor positional slots.
				if ctx.ref_to_value_coerce_applies(have, want):
					_rewritten_sc_pos = ctx.rewrite_ref_to_value(arg_exprs[idx], want)
					if _rewritten_sc_pos is not None:
						arg_exprs[idx] = _rewritten_sc_pos
						ctor_args[idx] = _rewritten_sc_pos
						arg_types[idx] = want
						continue
				want_def = ctx.type_table.get(want)
				have_def = ctx.type_table.get(have)
				if want_def.kind is TypeKind.INTERFACE:
					if have_def.kind is TypeKind.INTERFACE:
						if ctx.iface_assignable is not None and ctx.iface_assignable(have, want):
							if ctx.record_iface_coercion is not None:
								ctx.record_iface_coercion(arg_exprs[idx], want)
							continue
					else:
						if ctx.record_iface_coercion is not None:
							ctx.record_iface_coercion(arg_exprs[idx], want)
						continue
				ctx.diagnostics.append(ctx.tc_diag(message=(f"struct '{struct_name}' field '{field_names[idx]}' type mismatch (have {ctx.type_table.get(have).name}, expected {ctx.type_table.get(want).name})"), severity="error", span=getattr(arg_exprs[idx], "loc", Span())))
				return _STRUCT_CTOR_ERRORED
	else:
		_kw_by_name = {kw.name: kw for kw in kw_pairs}
		for issue in _struct_pre:
			if issue.code == "E_CTOR_UNKNOWN_FIELD":
				_fn = issue.notes[0].removeprefix("field=") if issue.notes else "?"
				_kw_obj = _kw_by_name.get(_fn)
				ctx.diagnostics.append(ctx.tc_diag(message=f"unknown field '{_fn}' for struct '{struct_name}'", severity="error", span=_best_effort_span(_kw_obj, _kw_obj.value if _kw_obj and hasattr(_kw_obj, "value") else None, span)))
				return _STRUCT_CTOR_ERRORED
			if issue.code == "E_CTOR_DUPLICATE_FIELD":
				_fn = issue.notes[0].removeprefix("field=") if issue.notes else "?"
				_kw_obj = _kw_by_name.get(_fn)
				ctx.diagnostics.append(ctx.tc_diag(message=f"duplicate field '{_fn}' for struct '{struct_name}'", severity="error", span=_best_effort_span(_kw_obj, _kw_obj.value if _kw_obj and hasattr(_kw_obj, "value") else None, span)))
				return _STRUCT_CTOR_ERRORED
			if issue.code == "E_CTOR_MISSING_FIELDS":
				_missing_names = [n.removeprefix("field=") for n in issue.notes]
				first_kw = kw_pairs[0] if kw_pairs else None
				ctx.diagnostics.append(ctx.tc_diag(message=f"missing field(s) for struct '{struct_name}': {', '.join(_missing_names)}", severity="error", span=_best_effort_span(first_kw, span)))
				return _STRUCT_CTOR_ERRORED
		for kw in kw_pairs:
			ctor_arg_field_indices.append(field_names.index(kw.name))
			ctor_args.append(kw.value)
		for idx, (have, field_idx) in enumerate(zip(arg_types, ctor_arg_field_indices)):
			want = field_types[field_idx]
			if ctx.type_table.has_typevar(have) or ctx.type_table.has_typevar(want):
				continue
			if _has_caused_unknown_arg(ctx, [ctor_args[idx]], [have]):
				continue
			if not _same_type(have, want):
				# Patch B Site 2 (named): same as positional branch above.
				_wrap_res = _try_wrap_arg_for_callback_field(ctx, arg=ctor_args[idx], have_ty=have, want_ty=want)
				if _wrap_res.is_wrapped:
					ctor_args[idx] = _wrap_res.cb_call
					arg_types[idx] = _wrap_res.cb_ty
					continue
				if _wrap_res.is_rejected:
					return _STRUCT_CTOR_ERRORED
				# `&T → T` coercion at struct ctor named slots.
				if ctx.ref_to_value_coerce_applies(have, want):
					_rewritten_sc_nam = ctx.rewrite_ref_to_value(ctor_args[idx], want)
					if _rewritten_sc_nam is not None:
						ctor_args[idx] = _rewritten_sc_nam
						arg_types[idx] = want
						continue
				want_def = ctx.type_table.get(want)
				have_def = ctx.type_table.get(have)
				if want_def.kind is TypeKind.INTERFACE:
					if have_def.kind is TypeKind.INTERFACE:
						if ctx.iface_assignable is not None and ctx.iface_assignable(have, want):
							if ctx.record_iface_coercion is not None:
								ctx.record_iface_coercion(ctor_args[idx], want)
							continue
					else:
						if ctx.record_iface_coercion is not None:
							ctx.record_iface_coercion(ctor_args[idx], want)
						continue
				ctx.diagnostics.append(ctx.tc_diag(message=(f"struct '{struct_name}' field '{field_names[field_idx]}' type mismatch (have {ctx.type_table.get(have).name}, expected {ctx.type_table.get(want).name})"), severity="error", span=getattr(ctor_args[idx], "loc", Span())))
				return _STRUCT_CTOR_ERRORED
	return StructCtorResolveResult(struct_id, field_types, ctor_arg_field_indices, ctor_args)


def resolve_unqualified_variant_ctor(ctx: ResolverContext, *, ctor_name: str, expected_type: TypeId, arg_exprs: list[object], kw_pairs: list[object], span: Span | None = None) -> VariantCtorResolveResult | None:
	try:
		exp_def = ctx.type_table.get(expected_type)
	except Exception:
		exp_def = None
	if exp_def is None or exp_def.kind is not TypeKind.VARIANT:
		return None
	inst = ctx.type_table.get_variant_instance(expected_type)
	if inst is None or ctor_name not in inst.arms_by_name:
		return None
	schema = ctx.type_table.get_variant_schema(inst.base_id)
	if schema is not None and schema.tombstone_ctor == ctor_name:
		ctx.diagnostics.append(
			ctx.tc_diag(
				message=f"E-CTOR-TOMBSTONE: constructor '{ctor_name}' is internal and cannot be constructed",
				severity="error",
				span=getattr(arg_exprs[0], "loc", Span()) if arg_exprs else Span(),
			)
		)
		return None
	arm_def = inst.arms_by_name[ctor_name]
	field_names = list(getattr(arm_def, "field_names", []) or [])
	field_types = list(arm_def.field_types)
	_uq_field_spec = CtorFieldSpec(field_names=tuple(field_names))
	_uq_pre = ctor_call_issues(len(arg_exprs), tuple(kw.name for kw in kw_pairs), _uq_field_spec, ctor_label="variant", span=_best_effort_span(kw_pairs[0] if kw_pairs else None, arg_exprs[0] if arg_exprs else None, span))
	_uq_pre_codes = {i.code for i in _uq_pre}
	if "E_CTOR_MIXED_ARGS" in _uq_pre_codes:
		ctx.diagnostics.append(ctx.tc_diag(message=f"constructor '{arm_def.name}' does not allow mixing positional and named arguments", severity="error", span=_best_effort_span(kw_pairs[0] if kw_pairs else None, arg_exprs[0] if arg_exprs else None, span)))
		return None
	if len(field_names) != len(field_types):
		ctx.diagnostics.append(ctx.tc_diag(message="internal: variant ctor schema/type mismatch (compiler bug)", severity="error", span=getattr(arg_exprs[0], "loc", Span()) if arg_exprs else Span()))
		return None
	ctor_arg_field_indices: list[int] = []
	ctor_args: list[object] = []
	if kw_pairs:
		_kw_by_name = {kw.name: kw for kw in kw_pairs}
		_had_field_error = False
		for issue in _uq_pre:
			if issue.code == "E_CTOR_UNKNOWN_FIELD":
				_fn = issue.notes[0].removeprefix("field=") if issue.notes else "?"
				_kw_obj = _kw_by_name.get(_fn)
				ctx.diagnostics.append(ctx.tc_diag(message=f"unknown field '{_fn}' for constructor '{arm_def.name}'", severity="error", span=_best_effort_span(_kw_obj, _kw_obj.value if _kw_obj and hasattr(_kw_obj, "value") else None)))
				_had_field_error = True
			elif issue.code == "E_CTOR_DUPLICATE_FIELD":
				_fn = issue.notes[0].removeprefix("field=") if issue.notes else "?"
				_kw_obj = _kw_by_name.get(_fn)
				ctx.diagnostics.append(ctx.tc_diag(message=f"duplicate field '{_fn}' for constructor '{arm_def.name}'", severity="error", span=_best_effort_span(_kw_obj, _kw_obj.value if _kw_obj and hasattr(_kw_obj, "value") else None)))
				_had_field_error = True
			elif issue.code == "E_CTOR_MISSING_FIELDS":
				_missing_names = [n.removeprefix("field=") for n in issue.notes]
				for _mf in _missing_names:
					ctx.diagnostics.append(ctx.tc_diag(message=f"missing field '{_mf}' for constructor '{arm_def.name}'", severity="error", span=_best_effort_span(kw_pairs[0] if kw_pairs else None, span)))
				_had_field_error = True
		if _had_field_error:
			return None
		for kw in kw_pairs:
			ctor_arg_field_indices.append(field_names.index(kw.name))
			ctor_args.append(kw.value)
	else:
		if "E_CTOR_ARITY_MISMATCH" in _uq_pre_codes:
			ctx.diagnostics.append(ctx.tc_diag(message=f"constructor '{arm_def.name}' expects {len(field_types)} arguments, got {len(arg_exprs)}", severity="error", span=getattr(arg_exprs[0], "loc", Span()) if arg_exprs else Span()))
			return None
		ctor_args = list(arg_exprs)
		ctor_arg_field_indices = list(range(len(field_types)))
	return VariantCtorResolveResult(expected_type, field_types, ctor_arg_field_indices, ctor_args)


def resolve_method_call(ctx: MethodResolverContext, expr: object, *, expected_type: TypeId | None) -> MethodCallResult:
	diagnostics = ctx.diagnostics
	_tc_diag = ctx.tc_diag
	type_expr = ctx.type_expr
	_optional_variant_type = ctx.optional_variant_type
	_unwrap_ref_type = ctx.unwrap_ref_type
	_struct_base_and_args = ctx.struct_base_and_args
	_receiver_place = ctx.receiver_place
	_receiver_can_mut_borrow = ctx.receiver_can_mut_borrow
	_receiver_compat = ctx.receiver_compat
	_receiver_preference = ctx.receiver_preference
	_label_typeid = ctx.label_typeid
	_trait_label = ctx.trait_label
	_require_for_fn = ctx.require_for_fn
	_extract_conjunctive_facts = ctx.extract_conjunctive_facts
	_subject_name = ctx.subject_name
	_normalize_type_key = ctx.normalize_type_key
	_collect_trait_subjects = ctx.collect_trait_subjects
	_require_failure = ctx.require_failure
	_format_failure_message = ctx.format_failure_message
	_failure_code = ctx.failure_code
	_pick_best_failure = ctx.pick_best_failure
	_param_scope_map = ctx.param_scope_map
	_candidate_key_for_decl = ctx.candidate_key_for_decl
	_visibility_note = ctx.visibility_note
	_intrinsic_method_fn_id = ctx.intrinsic_method_fn_id
	_instantiate_sig = ctx.instantiate_sig
	_self_mode_from_sig = ctx.self_mode_from_sig
	_match_impl_type_args = ctx.match_impl_type_args
	_format_infer_failure = ctx.format_infer_failure
	_infer_receiver_arg_type = ctx.infer_receiver_arg_type
	traits_in_scope = ctx.traits_in_scope
	current_module_name = ctx.current_module_name
	intent = CallIntent(expected_return=expected_type)
	debug_call_resolve = drift_debug.enabled("call_resolve")

	def _debug_call_resolve(msg: str) -> None:
		if not debug_call_resolve:
			return
		print(f"[call_resolve_debug] {msg}", file=sys.stderr)

	def _debug_if_target_call() -> None:
		if not debug_call_resolve:
			return
		method_name = getattr(expr, "method_name", None)
		if method_name not in ("throw_iterator_invalidated", "Next"):
			return
		_debug_call_resolve(
			f"method={method_name} current_module={current_module_name}"
		)

	_debug_if_target_call()
	call_type_args = list(getattr(expr, "type_args", None) or [])
	call_type_args_span = None
	if call_type_args:
		first_loc = getattr(call_type_args[0], "loc", None)
		if first_loc is not None:
			call_type_args_span = Span.from_loc(first_loc)
	type_arg_ids = [resolve_opaque_type(t, ctx.type_table, module_id=ctx.current_module_name, type_params=ctx.type_param_map) for t in call_type_args] if call_type_args else None

	def _call_info(param_types: list[TypeId], return_type: TypeId, can_throw: bool, target: FunctionId, declared_terminal_throws: bool = False) -> CallInfo:
		return CallInfo(target=CallTarget.direct(target), sig=CallSig(param_types=tuple(param_types), user_ret_type=return_type, can_throw=bool(can_throw), declared_terminal_throws=declared_terminal_throws))

	def _call_info_target(param_types: list[TypeId], return_type: TypeId, can_throw: bool, target: CallTarget, declared_terminal_throws: bool = False) -> CallInfo:
		return CallInfo(target=target, sig=CallSig(param_types=tuple(param_types), user_ret_type=return_type, can_throw=bool(can_throw), declared_terminal_throws=declared_terminal_throws))

	def _pick_most_specific_items(items: list[tuple], key_fn, require_info: dict[object, tuple[parser_ast.TraitExpr, dict[object, object], str, dict[TypeParamId, tuple[str, int]]]]) -> list[tuple]:
		if ctx.require_env_local is None:
			return items
		require_env_local = ctx.require_env_local
		formulas: dict[object, object] = {}
		for item in items:
			key = key_fn(item)
			info = require_info.get(key)
			if info is None:
				continue
			req_expr, subst, def_mod, scope_map = info
			formula = require_env_local.normalized(req_expr, subst=subst, default_module=def_mod, param_scope_map=scope_map)
			formulas[key] = formula
		winners: list[tuple] = []
		for item in items:
			key = key_fn(item)
			base = formulas.get(key)
			if base is None:
				winners.append(item)
				continue
			is_dominated = False
			for other in items:
				other_key = key_fn(other)
				if other_key == key:
					continue
				other_formula = formulas.get(other_key)
				if other_formula is None:
					continue
				if require_env_local.implies(other_formula, base) and not require_env_local.implies(base, other_formula):
					is_dominated = True
					break
			if not is_dominated:
				winners.append(item)
		return winners

	def _propagate_arg_expected_types(intent: CallIntent, arg_types: list[TypeId]) -> None:
		if not getattr(expr, "args", None):
			return
		expected_args = list(intent.arg_expected_types or [])
		if not expected_args:
			return
		for idx, arg in enumerate(expr.args):
			if idx >= len(expected_args):
				break
			if not isinstance(arg, (H.HCall, getattr(H, "HInvoke", ()), H.HMapLiteral, H.HArrayLiteral)):
				continue
			if getattr(arg, "_defer_probe_hard_error", False):
				# HARD_ERROR probe outcome: the argument's real diagnostics
				# are already committed; retrying with an expected type
				# would only duplicate them.
				continue
			exp_ty = expected_args[idx]
			arg.defer_infer_diag = False
			arg_ty = arg_types[idx] if idx < len(arg_types) else None
			if arg_ty is not None and arg_ty != ctx.unknown_ty and not ctx.type_table.has_typevar(arg_ty):
				continue
			arg_types[idx] = _type_user_arg(type_expr, arg, exp_ty)
			setattr(arg, "force_inferred_type", exp_ty)
			if arg_types[idx] is None or arg_types[idx] == ctx.unknown_ty:
				arg_types[idx] = exp_ty

	# Slice 3 of the DV→JSON diagnostics-context migration:
	# `<Error>.encode_compact()` returns the canonical full envelope
	# JSON document.  Compiler-handled — no real method body to
	# resolve.
	if getattr(expr, "method_name", None) == "encode_compact":
		_recv_ty = _type_user_receiver(type_expr, expr.receiver)
		_eff_ty = _recv_ty
		_eff_def = ctx.type_table.get(_eff_ty)
		while _eff_def.kind is TypeKind.REF and _eff_def.param_types:
			_eff_ty = _eff_def.param_types[0]
			_eff_def = ctx.type_table.get(_eff_ty)
		if _eff_def.kind is TypeKind.ERROR:
			if getattr(expr, "args", None):
				diagnostics.append(_tc_diag(message="Error.encode_compact takes no arguments", severity="error", span=getattr(expr, "loc", Span())))
				info = _call_info([_recv_ty], ctx.unknown_ty, False, _intrinsic_method_fn_id(expr.method_name))
				return MethodCallResult(ctx.unknown_ty, info)
			info = _call_info([_recv_ty], ctx.string_ty, False, _intrinsic_method_fn_id(expr.method_name))
			return MethodCallResult(ctx.string_ty, info)

	# Slice 7c-3 (ABI 14, 2026-05-06): the DiagnosticValue intrinsic
	# method block (`as_int`/`as_bool`/`as_float`/`as_string`/
	# `as_object`/`get`/`index`/`kind`/`len`/`entries`) is deleted
	# along with `TypeKind.DIAGNOSTICVALUE`.  Method names like
	# `as_int` / `get` still resolve through normal method dispatch
	# on non-DV receivers (e.g. `core.JsonCursor.get(k).as_int()`).

	if call_kwargs_issues("method calls", getattr(expr, "kwargs", None)):
		first = (getattr(expr, "kwargs", []) or [None])[0]
		diagnostics.append(_tc_diag(message="keyword arguments are not supported for method calls in v1", severity="error", span=_best_effort_span(first, expr)))
		return MethodCallResult(ctx.unknown_ty, None)

	recv_ty = getattr(expr, "receiver_type_id", None)
	if recv_ty is None:
		# A method receiver is a real VALUE position (the value is borrowed
		# for &self dispatch or consumed for by-value self); a match/ternary
		# receiver must type to its result, not Void.  Move accounting is
		# deferred to autoborrow.
		recv_ty = _type_user_receiver(type_expr, expr.receiver)
	for arg in expr.args:
		if isinstance(arg, (H.HCall, getattr(H, "HInvoke", ()), H.HMapLiteral, H.HArrayLiteral)):
			arg.defer_infer_diag = True
	arg_types = getattr(expr, "arg_type_ids", None)
	cur_sig = ctx.signatures_by_id.get(ctx.current_fn_id) if ctx.signatures_by_id is not None else None
	instantiation_mode = bool(cur_sig and getattr(cur_sig, "is_instantiation", False))
	is_generic_body = bool(cur_sig and ((getattr(cur_sig, "type_params", None) or []) or (getattr(cur_sig, "impl_type_params", None) or [])))
	if arg_types is None:
		arg_types = []
		for arg in expr.args:
			if isinstance(arg, H.HLambda):
				arg_types.append(ctx.unknown_ty)
				continue
			arg_types.append(_type_user_arg(type_expr, arg))
	for idx, arg in enumerate(expr.args):
		if isinstance(arg, H.HLambda):
			continue

	if recv_ty == ctx.unknown_ty:
		_caused_pred = getattr(ctx, "expr_unknown_is_caused", None)
		if _caused_pred is not None and _caused_pred(expr.receiver):
			# Causal suppression: the receiver's Unknown is already
			# explained by a diagnosed primary — a "no matching method"
			# on an Unknown receiver would be a cascade.  Placed AFTER
			# ordinary argument typing so independent argument primaries
			# still surface (only the receiver-derived resolution noise
			# is suppressed).  Mark the call node so downstream consumers
			# see the cause chain; an absent predicate FAILS TOWARD THE
			# TRIPWIRE (diagnose).
			_mark = getattr(ctx, "mark_node_unknown_cause", None)
			if _mark is not None:
				_mark(getattr(expr, "node_id", None), "caused-receiver-method")
			return MethodCallResult(ctx.unknown_ty, None)

	recv_def = ctx.type_table.get(recv_ty)
	# Borrowed interface receivers (&Interface, &mut Interface) are valid:
	# the existing recv_nominal unwrap (a few lines below) routes them to
	# the interface-dispatch branch.  HIR→MIR (`_lower_method_call_with_info`
	# in stage2/hir_to_mir.py) recognises REF<INTERFACE> too and emits
	# CallIface, which the LLVM `_lower_call_iface` lowering loads through.

	recv_nominal = _unwrap_ref_type(recv_ty)
	recv_nominal_def = ctx.type_table.get(recv_nominal)
	if expr.method_name == "call" and recv_nominal_def.kind is TypeKind.FUNCTION:
		# D8(b): fn-value invocation is exempt from the redundant-borrow rule;
		# stamp for W0 totality.
		for _a in expr.args:
			if isinstance(_a, H.HBorrow) and getattr(_a, "source_written", False):
				_a.policy_class = "exempt"
		if call_type_args:
			diagnostics.append(_tc_diag(message="function call does not accept type arguments", severity="error", span=call_type_args_span or getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		fn_sig_params = list(recv_nominal_def.param_types[:-1]) if recv_nominal_def.param_types else []
		fn_sig_ret = recv_nominal_def.param_types[-1] if recv_nominal_def.param_types else ctx.unknown_ty
		if len(fn_sig_params) != len(arg_types):
			diagnostics.append(_tc_diag(message=f"function value expects {len(fn_sig_params)} arguments, got {len(arg_types)}", severity="error", span=getattr(expr, "loc", Span())))
			return MethodCallResult(fn_sig_ret, None)
		for arg, want, have in zip(expr.args, fn_sig_params, arg_types):
			if have is not None and want != have and not _is_caused_unknown(ctx, arg, have):
				# Implicit reborrow: allow &mut T where &T is expected.
				have_def = ctx.type_table.get(have)
				want_def = ctx.type_table.get(want)
				if (have_def.kind is TypeKind.REF and want_def.kind is TypeKind.REF
						and have_def.ref_mut is True and want_def.ref_mut is False
						and have_def.param_types and want_def.param_types
						and have_def.param_types[0] == want_def.param_types[0]):
					continue
				diagnostics.append(_tc_diag(message=f"function value argument type mismatch (have {ctx.type_table.get(have).name}, expected {ctx.type_table.get(want).name})", severity="error", span=getattr(expr, "loc", Span())))
		call_can_throw = recv_nominal_def.can_throw()
		target_id = getattr(expr.receiver, "node_id", None)
		if target_id is None:
			target_id = getattr(expr, "node_id", None)
		info = _call_info_target(fn_sig_params, fn_sig_ret, bool(call_can_throw), CallTarget.indirect(target_id))
		return MethodCallResult(fn_sig_ret, info)
	if recv_nominal_def.kind is TypeKind.INTERFACE:
		interface_inst = ctx.type_table.get_interface_instance(recv_nominal)
		base_id = interface_inst.base_id if interface_inst is not None else recv_nominal
		schema = ctx.type_table.interface_bases.get(base_id)
		if schema is None:
			diagnostics.append(_tc_diag(message="interface method schema missing (compiler bug)", severity="error", span=getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		if call_type_args:
			diagnostics.append(_tc_diag(message="interface methods do not accept type arguments in v1", severity="error", span=call_type_args_span or getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		try:
			owner_id, method_schema = ctx.type_table.interface_method_lookup(base_id, expr.method_name)
		except KeyError:
			diagnostics.append(_tc_diag(message=f"unknown method '{expr.method_name}' on interface '{schema.name}'", severity="error", span=getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		if method_schema.type_params:
			diagnostics.append(_tc_diag(message=f"interface method '{expr.method_name}' type parameters are not supported in v1", severity="error", span=getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		type_args = list(getattr(interface_inst, "type_args", []) or [])
		try:
			inst_map = ctx.type_table.interface_instance_view_map(recv_nominal)
			owner_inst = ctx.type_table.get_interface_instance(inst_map.get(owner_id)) if inst_map else None
			if owner_inst is not None:
				type_args = list(owner_inst.type_args)
		except Exception:
			pass
		param_types = []
		for param in method_schema.params:
			if param.name == "self":
				# Interface CallInfo contains only explicit arguments. Keep the receiver mode on the call for
				# capture discovery, borrow checking and dispatch through the original storage.
				expr.mutates_receiver = param.type_expr.name == "&mut"
				if expr.mutates_receiver:
					can_mutate = recv_def.ref_mut if recv_def.kind is TypeKind.REF else _receiver_can_mut_borrow(expr.receiver, _receiver_place(expr.receiver), recv_ty)
					if not can_mutate:
						diagnostics.append(_tc_diag(message=f"{schema.name}.{expr.method_name}() requires a mutable receiver", severity="error", span=getattr(expr, "loc", Span())))
						return MethodCallResult(ctx.unknown_ty, None)
				continue
			param_types.append(ctx.type_table._eval_generic_type_expr(param.type_expr, type_args, module_id=ctx.type_table.interface_bases.get(owner_id).module_id if ctx.type_table.interface_bases.get(owner_id) is not None else schema.module_id))
		# Phase 1 v3 of terminal-`throws`: interface methods declared with the
		# bare terminal form (`fn f() throws`) carry `return_type=None` on the
		# schema. Phase 2 will model the call result as a non-returning
		# (terminal) expression. For Phase 1 we report Unknown so the call
		# checker doesn't crash, deferring real semantics to Phase 2.
		if getattr(method_schema, "declared_terminal_throws", False) or method_schema.return_type is None:
			ret_ty = ctx.unknown_ty
		else:
			ret_ty = ctx.type_table._eval_generic_type_expr(method_schema.return_type, type_args, module_id=ctx.type_table.interface_bases.get(owner_id).module_id if ctx.type_table.interface_bases.get(owner_id) is not None else schema.module_id)
		if len(arg_types) != len(param_types):
			diagnostics.append(_tc_diag(message=f"{schema.name}.{expr.method_name} expects {len(param_types)} argument(s)", severity="error", span=getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		# W2: parameter-directed borrowing on interface dispatch, via the same
		# W0 engine as direct calls. Declared mask from the schema shape: a
		# formal is declared-& iff it EVALUATES to REF and its type_expr is
		# not a bare interface-type-param reference (generic-by-value
		# exemption); alias-resolved REF counts per D6.
		_non_self_params = [p for p in method_schema.params if p.name != "self"]
		_iface_param_names = [getattr(_p, "name", None) for _p in _non_self_params]
		_declared_ref_mask = build_declared_ref_mask(
			[_p.type_expr for _p in _non_self_params],
			list(param_types),
			ctx.type_table,
			param_names=_iface_param_names,
		)
		updated_types, _had_ab_err = ctx.apply_autoborrow_args(
			expr.args,
			arg_types,
			list(param_types),
			span=getattr(expr, "loc", Span()),
			declared_ref_mask=_declared_ref_mask,
			param_names=_iface_param_names,
			synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
		)
		arg_types = list(updated_types)
		if _had_ab_err:
			return MethodCallResult(ctx.unknown_ty, None)
		for idx, (arg_ty, param_ty) in enumerate(zip(arg_types, param_types)):
			if arg_ty is not None and arg_ty != param_ty and ctx.type_table.get(param_ty).kind is not TypeKind.UNKNOWN and not _is_caused_unknown(ctx, expr.args[idx], arg_ty):
				# Implicit reborrow: allow &mut T where &T is expected.
				arg_def = ctx.type_table.get(arg_ty)
				param_def = ctx.type_table.get(param_ty)
				if (arg_def.kind is TypeKind.REF and param_def.kind is TypeKind.REF
						and arg_def.ref_mut is True and param_def.ref_mut is False
						and arg_def.param_types and param_def.param_types
						and arg_def.param_types[0] == param_def.param_types[0]):
					continue
				diagnostics.append(_tc_diag(message=f"{schema.name}.{expr.method_name} argument {idx + 1} type mismatch", severity="error", span=getattr(expr.args[idx], "loc", getattr(expr, "loc", Span()))))
				_mark_unknown_cause(ctx, expr, "argument-mismatch")
				return MethodCallResult(ctx.unknown_ty, None)
		_iface_terminal = bool(getattr(method_schema, "declared_terminal_throws", False))
		info = CallInfo(target=CallTarget.indirect(getattr(expr, "node_id", None)), sig=CallSig(param_types=tuple(param_types), user_ret_type=ret_ty, can_throw=not bool(method_schema.declared_nothrow), declared_terminal_throws=_iface_terminal))
		return MethodCallResult(ret_ty, info)

	if expr.method_name in ARRAY_READING_METHODS and len(expr.args) == (1 if expr.method_name == "get" else 0) and recv_nominal_def.kind is TypeKind.ARRAY and recv_def.kind is not TypeKind.REF and place_expr_from_lvalue_expr(expr.receiver) is None:
		# An rvalue receiver of a `&self` method is a temporary, borrowed for the call and destroyed at the end of its scope
		# (spec §3.6).  The borrow is a node of its own, so that the origin analysis, the borrow checker and MIR lowering see it.
		borrow_expr = H.HBorrow(subject=expr.receiver, is_mut=False, allow_rvalue=True, loc=getattr(expr.receiver, "loc", None) or getattr(expr, "loc", Span()))
		ctx.alloc_node_id(borrow_expr)
		recv_ty = type_expr(borrow_expr)
		if recv_ty == ctx.unknown_ty:
			# `(move a).len()`: the borrow is reported.
			_mark_unknown_cause(ctx, expr, "caused-receiver-method")
			return MethodCallResult(ctx.unknown_ty, None)
		expr.receiver = borrow_expr

	if expr.method_name == "dup" and not expr.args:
		recv_nominal = _unwrap_ref_type(recv_ty)
		recv_def = ctx.type_table.get(recv_nominal)
		if recv_def.kind is TypeKind.ARRAY and recv_def.param_types:
			elem_ty = recv_def.param_types[0]
			copy_status = ctx.type_table.copy_status(elem_ty)
			if copy_status is None:
				reason = ctx.type_table.copy_unknown_reason(elem_ty)
				diagnostics.append(
					_tc_diag(
						message=f"Array<T>.dup() requires element type to be Copy in v1 (Copy is unknown: {reason})",
						code="E-COPY-UNKNOWN",
						severity="error",
						span=getattr(expr, "loc", Span()),
					)
				)
				return MethodCallResult(ctx.unknown_ty, None)
			if not copy_status:
				diagnostics.append(
					_tc_diag(
						message="Array<T>.dup() requires element type to be Copy in v1",
						severity="error",
						span=getattr(expr, "loc", Span()),
					)
				)
				return MethodCallResult(ctx.unknown_ty, None)
			info = _call_info([recv_ty], recv_nominal, False, _intrinsic_method_fn_id(expr.method_name))
			return MethodCallResult(recv_nominal, info)

	# Bug 1 fix: route the method-call form `arr.len()` /
	# `.cap()` / `.capacity()` / `.gen()` through the same Array
	# intrinsic dispatch the field-access form (`arr.len`) uses.
	# Pre-fix, only the field-access path was wired in the checker
	# and `arr.len()` reported "no matching method 'len' for
	# receiver Array<T>" (and the same for `Ref<Array<T>>` and
	# `RefMut<Array<T>>`).  The lowering side mirrors this in
	# `_lower_array_intrinsic_method`.
	if expr.method_name in ("len", "cap", "capacity", "gen") and not expr.args:
		recv_nominal = _unwrap_ref_type(recv_ty)
		recv_def = ctx.type_table.get(recv_nominal)
		if recv_def.kind is TypeKind.ARRAY and recv_def.param_types:
			info = _call_info([recv_ty], ctx.int_ty, False, _intrinsic_method_fn_id(expr.method_name))
			return MethodCallResult(ctx.int_ty, info)

	if expr.method_name in ("push", "pop", "insert", "remove", "swap_remove", "swap", "clear", "reserve", "shrink_to_fit", "range", "range_mut", "get", "set", "extend", "truncate", "remove_range"):
		recv_nominal = _unwrap_ref_type(recv_ty)
		recv_def = ctx.type_table.get(recv_nominal)
		if recv_def.kind is TypeKind.ARRAY and recv_def.param_types:
			elem_ty = recv_def.param_types[0]
			recv_place = _receiver_place(expr.receiver)
			needs_mut = expr.method_name in ARRAY_MUTATING_METHODS
			expr.mutates_receiver = needs_mut
			expr.borrows_receiver = expr.method_name == "get"
			if needs_mut and not _receiver_can_mut_borrow(expr.receiver, recv_place, recv_ty):
				hint = ""
				if recv_place is None and ctx.type_table.get(recv_ty).kind is TypeKind.ARRAY:
					# A name that no local has is a module constant.
					hint = "; this one is a constant" if place_expr_from_lvalue_expr(expr.receiver) is not None else "; this one is a temporary: bind it to a `var` first"
				diagnostics.append(_tc_diag(message=f"Array.{expr.method_name}() requires a mutable Array receiver{hint}", severity="error", span=getattr(expr, "loc", Span())))
				return MethodCallResult(ctx.unknown_ty, None)
			expected_args = {**ARRAY_METHOD_ARITY_TABLE, "range": 0, "range_mut": 0}
			want = expected_args.get(expr.method_name)
			if want is not None and len(expr.args) != want:
				diagnostics.append(_tc_diag(message=f"Array.{expr.method_name}() expects {want} argument(s)", severity="error", span=getattr(expr, "loc", Span())))
				return MethodCallResult(ctx.unknown_ty, None)
			if expr.method_name == "extend":
				copy_status = ctx.type_table.copy_status(elem_ty)
				if copy_status is None:
					reason = ctx.type_table.copy_unknown_reason(elem_ty)
					diagnostics.append(_tc_diag(message=f"Array<T>.extend() requires element type to be Copy (Copy is unknown: {reason})", code="E-COPY-UNKNOWN", severity="error", span=getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None)
				if not copy_status:
					diagnostics.append(_tc_diag(message="Array<T>.extend() requires element type to be Copy", severity="error", span=getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None)
				# D2: extend's builtin formal is `src: &Array<T>` — run the
				# W0 engine so bare sources auto-borrow and source-written
				# borrows reject as redundant.
				if len(expr.args) == 1 and arg_types and arg_types[0] is not None:
					# The DECLARED formal is `src: &Array<recv-elem>` — built
					# from the receiver's element type, never from the actual
					# (a wrong-typed explicit borrow must fall through to the
					# type-mismatch diagnostics, not read as redundant).
					_e_updated, _e_err = ctx.apply_autoborrow_args(
						expr.args,
						arg_types,
						[ctx.type_table.ensure_ref(ctx.type_table.new_array(elem_ty))],
						span=getattr(expr, "loc", Span()),
						declared_ref_mask=[True],
						synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
					)
					arg_types = list(_e_updated)
					if _e_err:
						return MethodCallResult(ctx.unknown_ty, None)
					# LANGUAGE_BUG fix (2026-07-29, found in D2 review): the
					# source's element type was never checked — a mismatched
					# array lowered as a raw append (String payloads into an
					# Int array executed). Reject at typecheck.
					_want_src = ctx.type_table.ensure_ref(ctx.type_table.new_array(elem_ty))
					if arg_types and arg_types[0] is not None and arg_types[0] != _want_src and not _is_caused_unknown(ctx, expr.args[0], arg_types[0]):
						_got_d = ctx.type_table.get(arg_types[0])
						_got_inner = _got_d.param_types[0] if (_got_d.kind is TypeKind.REF and _got_d.param_types) else arg_types[0]
						diagnostics.append(_tc_diag(
							message=(
								f"Array<T>.extend() source element type mismatch: expected "
								f"'&{_label_typeid(ctx.type_table.new_array(elem_ty))}', got "
								f"'{_label_typeid(_got_inner)}'"
							),
							severity="error",
							span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span())),
						))
						return MethodCallResult(ctx.unknown_ty, None)
			# Cycle guard: same unguarded-deep-walk shape as the
			# `_has_owner_typevar` RecursionError (self-referential
			# structs make `param_types` cyclic); revisits return False.
			def _has_unknown(tid: TypeId, _seen: set | None = None) -> bool:
				if _seen is None:
					_seen = set()
				if tid in _seen:
					return False
				_seen.add(tid)
				td_local = ctx.type_table.get(tid)
				if td_local.kind is TypeKind.UNKNOWN:
					return True
				if td_local.kind is TypeKind.STRUCT:
					inst_local = ctx.type_table.get_struct_instance(tid)
					if inst_local is not None and any(_has_unknown(arg, _seen) for arg in inst_local.type_args):
						return True
				if td_local.kind is TypeKind.VARIANT:
					inst_local = ctx.type_table.get_variant_instance(tid)
					if inst_local is not None and any(_has_unknown(arg, _seen) for arg in inst_local.type_args):
						return True
				if td_local.kind is TypeKind.INTERFACE:
					inst_local = ctx.type_table.get_interface_instance(tid)
					if inst_local is not None and any(_has_unknown(arg, _seen) for arg in inst_local.type_args):
						return True
				for child in td_local.param_types:
					if _has_unknown(child, _seen):
						return True
				return False

			if expr.method_name == "push":
				arg_ty = arg_types[0] if arg_types else None
				if arg_ty is not None and arg_ty != elem_ty:
					elem_def = ctx.type_table.get(elem_ty)
					if arg_ty == ctx.unknown_ty or ctx.type_table.has_typevar(arg_ty) or ctx.type_table.has_typevar(elem_ty) or _has_unknown(arg_ty) or _has_unknown(elem_ty) or elem_def.name in ctx.type_param_map:
						pass
					elif ctx.normalize_type_key(type_key_from_typeid(ctx.type_table, arg_ty)) == ctx.normalize_type_key(
						type_key_from_typeid(ctx.type_table, elem_ty)
					):
						pass
					else:
						arg_name = ctx.type_table.get(arg_ty).name if arg_ty is not None else "Unknown"
						elem_name = ctx.type_table.get(elem_ty).name if elem_ty is not None else "Unknown"
						diagnostics.append(_tc_diag(message=f"Array element type mismatch (have {arg_name}, expected {elem_name})", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
						return MethodCallResult(ctx.unknown_ty, None)
			if expr.method_name == "set":
				# Public API contract: `arr.set(index, value)`.
				# Pre-fix the checker shared push's "args[0] is value"
				# validator with set, but set's args[0] is actually the
				# Int INDEX (the MIR lowering at
				# `_lower_array_intrinsic_method` already enforces this
				# order — args[0]=Int, args[1]=elem_ty).  Sharing the
				# push validator made `arr.set(0, name)` reject with
				# "Array element type mismatch (have Int, expected
				# String)" because the checker compared the literal `0`
				# against the element type.  Treat set like insert:
				# args[0] = Int index, args[1] = element value —
				# mirroring the `.set` reconciliation that landed
				# array_set in the ownership-transfer matrix.
				if len(arg_types) == 2:
					idx_ty, val_ty = arg_types
					if idx_ty is not None:
						td_idx = ctx.type_table.get(idx_ty)
						if td_idx.kind is not TypeKind.TYPEVAR and idx_ty != ctx.int_ty and not _is_caused_unknown(ctx, expr.args[0], idx_ty):
							diagnostics.append(_tc_diag(message="array index must be an Int", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
							return MethodCallResult(ctx.unknown_ty, None)
					if val_ty is not None and val_ty != elem_ty:
						elem_def = ctx.type_table.get(elem_ty)
						if val_ty == ctx.unknown_ty or ctx.type_table.has_typevar(val_ty) or ctx.type_table.has_typevar(elem_ty) or _has_unknown(val_ty) or _has_unknown(elem_ty) or elem_def.name in ctx.type_param_map:
							pass
						elif ctx.normalize_type_key(type_key_from_typeid(ctx.type_table, val_ty)) == ctx.normalize_type_key(
							type_key_from_typeid(ctx.type_table, elem_ty)
						):
							pass
						else:
							val_name = ctx.type_table.get(val_ty).name if val_ty is not None else "Unknown"
							elem_name = ctx.type_table.get(elem_ty).name if elem_ty is not None else "Unknown"
							diagnostics.append(_tc_diag(message=f"Array element type mismatch (have {val_name}, expected {elem_name})", severity="error", span=getattr(expr.args[1], "loc", getattr(expr, "loc", Span()))))
							return MethodCallResult(ctx.unknown_ty, None)
			if expr.method_name == "insert":
				if len(arg_types) == 2:
					idx_ty, val_ty = arg_types
					if idx_ty is not None:
						td_idx = ctx.type_table.get(idx_ty)
						if td_idx.kind is not TypeKind.TYPEVAR and idx_ty != ctx.int_ty and not _is_caused_unknown(ctx, expr.args[0], idx_ty):
							diagnostics.append(_tc_diag(message="array index must be an Int", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
							return MethodCallResult(ctx.unknown_ty, None)
					if val_ty is not None and val_ty != elem_ty:
						elem_def = ctx.type_table.get(elem_ty)
						# OK paths: type-var / unknown arg, or arg type
						# normalizes equal to elem_ty.  Fall through to
						# the unified info-building / return below
						# (mirrors the `push`/`set` branch above which
						# uses `pass` for these same conditions).
						# Pre-fix this branch tried to `return
						# MethodCallResult(recv_nominal, info)`, but
						# `info` is built at line 1833 (now ~end of
						# block), so the early return crashed with
						# UnboundLocalError on the OK path for
						# Array<DiagnosticEntry>.insert(idx, HVar) etc.
						# See issues/array_insert_diag_entry_checker_unbound/.
						if val_ty == ctx.unknown_ty or ctx.type_table.has_typevar(val_ty) or ctx.type_table.has_typevar(elem_ty) or _has_unknown(val_ty) or _has_unknown(elem_ty) or elem_def.name in ctx.type_param_map:
							pass
						elif ctx.normalize_type_key(type_key_from_typeid(ctx.type_table, val_ty)) == ctx.normalize_type_key(
							type_key_from_typeid(ctx.type_table, elem_ty)
						):
							pass
						else:
							val_name = ctx.type_table.get(val_ty).name if val_ty is not None else "Unknown"
							elem_name = ctx.type_table.get(elem_ty).name if elem_ty is not None else "Unknown"
							diagnostics.append(_tc_diag(message=f"Array element type mismatch (have {val_name}, expected {elem_name})", severity="error", span=getattr(expr.args[1], "loc", getattr(expr, "loc", Span()))))
							return MethodCallResult(ctx.unknown_ty, None)
			if expr.method_name in ("remove", "swap_remove", "get"):
				if arg_types:
					idx_ty = arg_types[0]
					if idx_ty is not None:
						td_idx = ctx.type_table.get(idx_ty)
						if td_idx.kind is not TypeKind.TYPEVAR and idx_ty != ctx.int_ty and not _is_caused_unknown(ctx, expr.args[0], idx_ty):
							diagnostics.append(_tc_diag(message="array index must be an Int", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
							return MethodCallResult(ctx.unknown_ty, None)
			if expr.method_name == "reserve" and arg_types:
				add_ty = arg_types[0]
				if add_ty is not None and add_ty != ctx.int_ty and not _is_caused_unknown(ctx, expr.args[0], add_ty):
					diagnostics.append(_tc_diag(message="reserve expects an Int size", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
					return MethodCallResult(ctx.unknown_ty, None)
			if expr.method_name in ("range", "range_mut"):
				range_name = "ArrayRangeMut" if expr.method_name == "range_mut" else "ArrayRange"
				range_base = ctx.type_table.get_nominal(kind=TypeKind.STRUCT, module_id="std.containers", name=range_name)
				if range_base is None:
					ret_ty = ctx.unknown_ty
				elif ctx.type_table.has_typevar(elem_ty):
					ret_ty = ctx.type_table.ensure_struct_template(range_base, [elem_ty])
				else:
					ret_ty = ctx.type_table.ensure_struct_instantiated(range_base, [elem_ty])
			elif expr.method_name == "get":
				ref_ty = ctx.type_table.ensure_ref(elem_ty)
				ret_ty = _optional_variant_type(ref_ty)
			elif expr.method_name == "pop":
				ret_ty = _optional_variant_type(elem_ty)
			elif expr.method_name in ("remove", "swap_remove"):
				ret_ty = elem_ty
			else:
				ret_ty = ctx.void_ty
			# An argument whose type waits for its parameter (`xs.push([])`) is
			# typed by the caller against the type recorded here.
			formal_types = {"push": [elem_ty], "insert": [ctx.int_ty, elem_ty], "set": [ctx.int_ty, elem_ty]}.get(expr.method_name, [])
			arg_types = [formal_types[i] if i < len(formal_types) and (t is None or _has_unknown(t)) else t for i, t in enumerate(arg_types)]
			info = _call_info([recv_ty] + arg_types, ret_ty, False, _intrinsic_method_fn_id(expr.method_name))
			return MethodCallResult(ret_ty, info)

	# FnResult intrinsic methods.
	if expr.method_name in ("is_err", "unwrap", "unwrap_err") and not expr.args:
		recv_def = ctx.type_table.get(recv_ty)
		if recv_def.kind is TypeKind.FNRESULT and recv_def.param_types:
			ok_ty = recv_def.param_types[0] if len(recv_def.param_types) > 0 else ctx.unknown_ty
			err_ty = recv_def.param_types[1] if len(recv_def.param_types) > 1 else ctx.error_ty
			if expr.method_name == "is_err":
				ret_ty = ctx.bool_ty
			elif expr.method_name == "unwrap":
				ret_ty = ok_ty
			else:
				ret_ty = err_ty
			info = _call_info([recv_ty], ret_ty, False, _intrinsic_method_fn_id(expr.method_name))
			return MethodCallResult(ret_ty, info)

	if ctx.callable_registry:
		_require_for_fn = ctx.require_for_fn
		_require_failure = ctx.require_failure
		_format_failure_message = ctx.format_failure_message
		_failure_code = ctx.failure_code
		_pick_best_failure = ctx.pick_best_failure
		call_type_args = getattr(expr, "type_args", None) or []
		type_arg_ids: list[TypeId] | None = None
		call_type_args_span = None
		if call_type_args:
			first_loc = getattr(call_type_args[0], "loc", None)
			if first_loc is not None:
				call_type_args_span = Span.from_loc(first_loc)
		type_arg_ids = [resolve_opaque_type(t, ctx.type_table, module_id=ctx.current_module_name, type_params=ctx.type_param_map) for t in call_type_args]
		if ctx.type_param_names and ctx.type_param_map and not is_generic_body:
			_recv_def = ctx.type_table.get(recv_ty)
			if _recv_def.kind is TypeKind.TYPEVAR:
				_recv_name = ctx.type_param_names.get(_recv_def.type_param_id)
				if _recv_name is not None and _recv_name in ctx.type_param_map:
					recv_ty = ctx.type_param_map[_recv_name]
		if isinstance(recv_ty, TypeParamId):
			_tp_name = ctx.type_param_names.get(recv_ty) if ctx.type_param_names else None
			recv_ty = ctx.type_table.ensure_typevar(recv_ty, name=_tp_name)
		receiver_nominal = _unwrap_ref_type(recv_ty)
		receiver_base, receiver_args = _struct_base_and_args(receiver_nominal)
		# K26: canonicalize FORWARD_NOMINAL receiver to concrete struct/variant instance
		# so downstream receiver_compat and get_struct_instance work with canonical TypeIds.
		if receiver_base is not None and receiver_args:
			_fwd_def = ctx.type_table.get(receiver_nominal)
			if _fwd_def.kind is TypeKind.FORWARD_NOMINAL:
				try:
					_canonical = ctx.type_table.ensure_struct_instantiated(receiver_base, list(receiver_args))
				except (ValueError, KeyError):
					try:
						_canonical = ctx.type_table.ensure_variant_instantiated(receiver_base, list(receiver_args))
					except (ValueError, KeyError):
						_canonical = receiver_nominal
				if _canonical != receiver_nominal:
					_old_nominal = receiver_nominal
					receiver_nominal = _canonical
					if recv_ty == _old_nominal:
						recv_ty = _canonical
					else:
						_rty_def = ctx.type_table.get(recv_ty)
						if _rty_def.kind is TypeKind.REF and _rty_def.param_types and _rty_def.param_types[0] == _old_nominal:
							recv_ty = ctx.type_table.ensure_ref(_canonical) if not _rty_def.ref_mut else ctx.type_table.ensure_ref_mut(_canonical)
		if receiver_args is None:
			recv_nominal_def = ctx.type_table.get(receiver_nominal)
			if recv_nominal_def.kind is TypeKind.ARRAY and recv_nominal_def.param_types:
				receiver_base = ctx.type_table.array_base_id()
				receiver_args = list(recv_nominal_def.param_types)
			else:
				recv_struct = ctx.type_table.get_struct_instance(receiver_nominal)
				if recv_struct is not None:
					receiver_base = recv_struct.base_id
					receiver_args = list(recv_struct.type_args)
				else:
					recv_variant = ctx.type_table.get_variant_instance(receiver_nominal)
					if recv_variant is not None:
						receiver_base = recv_variant.base_id
						receiver_args = list(recv_variant.type_args)
		recv_def = ctx.type_table.get(receiver_nominal)
		if receiver_args is None and recv_def.kind is TypeKind.ARRAY and recv_def.param_types:
			receiver_args = list(recv_def.param_types)
		if receiver_args is None:
			recv_def_full = ctx.type_table.get(recv_ty)
			if recv_def_full.kind is TypeKind.REF and recv_def_full.param_types:
				inner = recv_def_full.param_types[0]
				inner_def = ctx.type_table.get(inner)
				if inner_def.kind is TypeKind.ARRAY and inner_def.param_types:
					receiver_base = ctx.type_table.array_base_id()
					receiver_args = list(inner_def.param_types)
		recv_type_param_id = recv_def.type_param_id if recv_def.kind is TypeKind.TYPEVAR else None
		if recv_type_param_id is None and ctx.type_param_map and ctx.type_param_names:
			for _tp_id, _tp_name in ctx.type_param_names.items():
				if _tp_name in ctx.type_param_map and ctx.type_param_map[_tp_name] == receiver_nominal:
					recv_type_param_id = _tp_id
					break
		recv_type_key = None
		recv_tp_name = ctx.type_param_names.get(recv_type_param_id) if recv_type_param_id is not None and ctx.type_param_names else None
		if recv_tp_name is None and ctx.type_param_map:
			_recv_key = _normalize_type_key(type_key_from_typeid(ctx.type_table, receiver_nominal))
			for _name, _tid in ctx.type_param_map.items():
				if isinstance(_tid, TypeParamId):
					continue
				try:
					_mapped_key = _normalize_type_key(type_key_from_typeid(ctx.type_table, _tid))
				except KeyError:
					continue
				if _mapped_key == _recv_key:
					recv_tp_name = _name
					break
		if recv_tp_name is None and ctx.preseed_type_params:
			_recv_key = _normalize_type_key(type_key_from_typeid(ctx.type_table, receiver_nominal))
			for _name, _tid in ctx.preseed_type_params.items():
				if isinstance(_tid, TypeParamId):
					continue
				if _tid == receiver_nominal:
					recv_tp_name = _name
					break
				try:
					_recv_base, _recv_args = _struct_base_and_args(receiver_nominal)
					_map_base, _map_args = _struct_base_and_args(_tid)
				except Exception:
					_recv_base = None
					_map_base = None
				if _recv_base is not None and _map_base is not None and _recv_base == _map_base:
					recv_tp_name = _name
					break
				try:
					_mapped_key = _normalize_type_key(type_key_from_typeid(ctx.type_table, _tid))
				except KeyError:
					continue
				if _mapped_key == _recv_key:
					recv_tp_name = _name
					break
		if recv_tp_name is None and ctx.preseed_type_params:
			recv_def = ctx.type_table.get(receiver_nominal)
			for _name, _tid in ctx.preseed_type_params.items():
				if isinstance(_tid, TypeParamId):
					continue
				try:
					_def = ctx.type_table.get(_tid)
				except Exception:
					continue
				if _def.kind == recv_def.kind and _def.name == recv_def.name and getattr(_def, "module_id", None) == getattr(recv_def, "module_id", None):
					recv_tp_name = _name
					break
		receiver_is_type_param = recv_type_param_id is not None
		if receiver_is_type_param:
			recv_type_key = _normalize_type_key(type_key_from_typeid(ctx.type_table, receiver_nominal))
		receiver_place = _receiver_place(expr.receiver)
		receiver_is_lvalue = receiver_place is not None
		receiver_can_mut_borrow = _receiver_can_mut_borrow(expr.receiver, receiver_place, recv_ty)
		recv_def_full = ctx.type_table.get(recv_ty)
		recv_is_ref = recv_def_full.kind is TypeKind.REF
		if receiver_is_type_param:
			if ctx.trait_index is None:
				diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
				return MethodCallResult(ctx.unknown_ty, None)
			req_expr = _require_for_fn(ctx.current_fn_id)
			recv_owner = getattr(recv_type_param_id, "owner", None)
			trait_type_args_by_key: dict[TraitKey, list[TypeId]] = {}
			if req_expr is not None:
				for atom in _extract_conjunctive_facts(req_expr):
					subj = atom.subject
					subj_name = _subject_name(subj)
					if subj_name is None and isinstance(subj, TypeParamId):
						subj_name = ctx.type_param_names.get(subj)
					if subj_name is None and isinstance(subj, TypeParamId) and recv_tp_name is not None and recv_tp_name in ctx.type_param_map and not ctx.type_param_names:
						subj_name = recv_tp_name
					if recv_type_param_id is not None and isinstance(subj, TypeParamId) and recv_owner is not None and subj.index == recv_type_param_id.index and getattr(subj.owner, "module", None) == getattr(recv_owner, "module", None) and getattr(subj.owner, "name", None) == getattr(recv_owner, "name", None) and getattr(subj.owner, "ordinal", None) == getattr(recv_owner, "ordinal", None):
						subj = recv_type_param_id
					if subj_name is not None and ctx.type_param_map and subj_name in ctx.type_param_map:
						subj = ctx.type_param_map[subj_name]
					if subj != recv_type_param_id and (subj_name is None or recv_tp_name is None or subj_name != recv_tp_name):
						continue
					trait_key_req = trait_key_from_expr(atom.trait, default_module=ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages)
					arg_exprs = list(getattr(atom.trait, "args", []) or [])
					if arg_exprs:
						arg_ids = [resolve_opaque_type(a, ctx.type_table, module_id=trait_key_req.module or ctx.current_module_name, type_params=ctx.type_param_map) for a in arg_exprs]
					else:
						arg_ids = []
					trait_type_args_by_key[trait_key_req] = arg_ids
					if recv_type_param_id is not None:
						ctx.fn_require_assumed.add((recv_type_param_id, trait_key_req))
					if recv_type_key is not None:
						ctx.fn_require_assumed.add((recv_type_key, trait_key_req))
			if ctx.require_env_local is not None and ctx.require_env_local.trait_requires and ctx.trait_index is not None:
				for _base_key, _base_args in list(trait_type_args_by_key.items()):
					_req = ctx.require_env_local.trait_requires.get(_base_key)
					if _req is None:
						continue
					_trait_def = ctx.trait_index.traits_by_id.get(_base_key)
					_param_names = list(getattr(_trait_def, "type_params", []) or []) if _trait_def is not None else []
					_local_map = {name: _base_args[idx] for idx, name in enumerate(_param_names) if idx < len(_base_args)}
					for _atom in _extract_conjunctive_facts(_req):
						_req_key = trait_key_from_expr(_atom.trait, default_module=_base_key.module or ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages)
						_arg_exprs = list(getattr(_atom.trait, "args", []) or [])
						if _arg_exprs:
							_arg_ids = [resolve_opaque_type(a, ctx.type_table, module_id=_req_key.module or ctx.current_module_name, type_params=_local_map) for a in _arg_exprs]
						else:
							_arg_ids = []
						if _req_key not in trait_type_args_by_key:
							trait_type_args_by_key[_req_key] = _arg_ids
							if recv_type_param_id is not None:
								ctx.fn_require_assumed.add((recv_type_param_id, _req_key))
							if recv_type_key is not None:
								ctx.fn_require_assumed.add((recv_type_key, _req_key))
			missing_require_trait: TraitKey | None = None
			saw_method_in_scope = False
			matching_traits: list[TraitKey] = []
			scope_traits = traits_in_scope()
			_FN_SCOPE_TRAITS = frozenset(("std.core", n) for n in (_CALLBACK_FN_TRAIT_NAMES | frozenset(r["fn_throw_trait"] for r in _CALLBACK_ROWS)))
			_fn_require_keys = [k for k in trait_type_args_by_key if (getattr(k, "module", None), getattr(k, "name", None)) in _FN_SCOPE_TRAITS] if trait_type_args_by_key else []
			if not scope_traits and _fn_require_keys and (instantiation_mode or receiver_is_type_param):
				scope_traits = list(_fn_require_keys)
			elif receiver_is_type_param and not instantiation_mode and _fn_require_keys:
				_existing_keys = {(getattr(t, "module", None), getattr(t, "name", None)) for t in scope_traits}
				for _rk in _fn_require_keys:
					if (getattr(_rk, "module", None), getattr(_rk, "name", None)) not in _existing_keys:
						scope_traits.append(_rk)
			for trait_key in scope_traits:
				if ctx.trait_index.is_missing(trait_key):
					raise ResolutionError(f"missing trait metadata for '{_trait_label(trait_key)}'", span=getattr(expr, "loc", Span()))
				if not ctx.trait_index.has_method(trait_key, expr.method_name):
					continue
				saw_method_in_scope = True
				has_require_trait = (recv_type_param_id, trait_key) in ctx.fn_require_assumed or (recv_type_key, trait_key) in ctx.fn_require_assumed
				if not has_require_trait and ctx.fn_require_assumed:
					for _subj, _key in ctx.fn_require_assumed:
						if getattr(_key, "name", None) == getattr(trait_key, "name", None) and getattr(_key, "module", None) == getattr(trait_key, "module", None):
							has_require_trait = True
							break
				if not has_require_trait and trait_type_args_by_key:
					for _key in trait_type_args_by_key.keys():
						if getattr(_key, "name", None) == getattr(trait_key, "name", None) and getattr(_key, "module", None) == getattr(trait_key, "module", None):
							has_require_trait = True
							break
				if not has_require_trait and req_expr is not None:
					for _atom in _extract_conjunctive_facts(req_expr):
						_key = trait_key_from_expr(_atom.trait, default_module=ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages)
						if getattr(_key, "name", None) == getattr(trait_key, "name", None) and getattr(_key, "module", None) == getattr(trait_key, "module", None):
							has_require_trait = True
							break
				if not has_require_trait and ctx.trait_index is not None and ctx.fn_require_assumed:
					for _subj, _key in ctx.fn_require_assumed:
						if recv_type_param_id is not None and _subj != recv_type_param_id and _subj != recv_type_key:
							continue
						if recv_tp_name is not None and _subj == recv_tp_name:
							pass
						_trait_def = ctx.trait_index.traits_by_id.get(_key)
						_req_expr = getattr(_trait_def, "require_expr", None) if _trait_def is not None else None
						if _req_expr is None:
							continue
						for _atom in _extract_conjunctive_facts(_req_expr):
							_key2 = trait_key_from_expr(_atom.trait, default_module=_key.module or ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages)
							if getattr(_key2, "name", None) == getattr(trait_key, "name", None) and getattr(_key2, "module", None) == getattr(trait_key, "module", None):
								has_require_trait = True
								break
						if has_require_trait:
							break
				if not has_require_trait and instantiation_mode and req_expr is None and not ctx.fn_require_assumed and not trait_type_args_by_key:
					has_require_trait = True
				if not has_require_trait:
					if missing_require_trait is None:
						missing_require_trait = trait_key
					continue
				matching_traits.append(trait_key)
			if not matching_traits and instantiation_mode and ctx.trait_index is not None:
				if trait_type_args_by_key:
					for _key in trait_type_args_by_key.keys():
						if ctx.trait_index.has_method(_key, expr.method_name):
							matching_traits.append(_key)
					if matching_traits:
						pass
				inst_candidates: list[TraitKey] = []
				for _key in ctx.trait_index.traits_by_id.keys():
					if ctx.trait_index.has_method(_key, expr.method_name):
						inst_candidates.append(_key)
				if len(inst_candidates) == 1:
					matching_traits.append(inst_candidates[0])
				if not matching_traits and ctx.trait_impl_index is not None and receiver_nominal is not None and hasattr(ctx.trait_impl_index, "candidates_for_target_method"):
					for impl_cand in ctx.trait_impl_index.candidates_for_target_method(receiver_nominal, expr.method_name):
						if getattr(impl_cand, "trait", None) is not None:
							matching_traits.append(impl_cand.trait)
					if len(matching_traits) > 1:
						matching_traits = _dedupe_by_key(list(matching_traits), lambda item: getattr(item, "name", None) or item)
			if not matching_traits:
				if missing_require_trait is not None:
					diagnostics.append(_tc_diag(message=f"requirement not satisfied: expected {_trait_label(missing_require_trait)}", severity="error", span=getattr(expr, "loc", Span()), notes=[f"requirement_trait={_trait_label(missing_require_trait)}"]))
					return MethodCallResult(ctx.unknown_ty, None)
				if saw_method_in_scope:
					diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None)
				diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
				return MethodCallResult(ctx.unknown_ty, None)
			if len(matching_traits) > 1:
				names = ", ".join(sorted(_trait_label(tr) for tr in matching_traits))
				raise ResolutionError(f"ambiguous method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}; candidates from traits: {names}", span=getattr(expr, "loc", Span()), code="E-METHOD-AMBIGUOUS")
			trait_key = matching_traits[0]
			trait_def = ctx.trait_index.traits_by_id.get(trait_key)
			method_sig = None
			if trait_def is not None:
				for method in getattr(trait_def, "methods", []) or []:
					if getattr(method, "name", None) == expr.method_name:
						method_sig = method
						break
			if method_sig is None:
				diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
				return MethodCallResult(ctx.unknown_ty, None)
			method_type_params = list(getattr(method_sig, "type_params", []) or [])
			local_type_param_map: dict[str, TypeId] = {"Self": receiver_nominal}
			trait_type_params = list(getattr(trait_def, "type_params", []) or []) if trait_def is not None else []
			trait_type_args = trait_type_args_by_key.get(trait_key, [])
			if not trait_type_args and trait_type_args_by_key:
				for key, vals in trait_type_args_by_key.items():
					if getattr(key, "name", None) == getattr(trait_key, "name", None) and getattr(key, "module", None) == getattr(trait_key, "module", None):
						trait_type_args = vals
						break
			if trait_type_params:
				if len(trait_type_args) != len(trait_type_params):
					diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None)
				for idx, name in enumerate(trait_type_params):
					local_type_param_map[name] = trait_type_args[idx]
			if method_type_params:
				if not type_arg_ids or len(type_arg_ids) != len(method_type_params):
					diagnostics.append(_tc_diag(message=f"type argument count mismatch for method '{expr.method_name}'", severity="error", span=getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None)
				for idx, name in enumerate(method_type_params):
					local_type_param_map[name] = type_arg_ids[idx]
			param_type_ids: list[TypeId] = []
			for param in list(getattr(method_sig, "params", []) or []):
				if param.type_expr is None:
					if param.name == "self":
						param_type_ids.append(receiver_nominal)
						continue
					diagnostics.append(_tc_diag(message="method parameter type missing", severity="error", span=getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None)
				param_type_ids.append(resolve_opaque_type(param.type_expr, ctx.type_table, module_id=trait_key.module or ctx.current_module_name, type_params=local_type_param_map))
			ret_id = resolve_opaque_type(method_sig.return_type, ctx.type_table, module_id=trait_key.module or ctx.current_module_name, type_params=local_type_param_map)
			direct_fn_id = None
			concrete_receiver = None
			if recv_tp_name is not None and ctx.type_param_map and recv_tp_name in ctx.type_param_map:
				_mapped = ctx.type_param_map[recv_tp_name]
				if not isinstance(_mapped, TypeParamId) and not ctx.type_table.has_typevar(_mapped):
					concrete_receiver = _mapped
			if concrete_receiver is None and recv_tp_name is not None and ctx.preseed_type_params and recv_tp_name in ctx.preseed_type_params:
				_mapped = ctx.preseed_type_params[recv_tp_name]
				if not isinstance(_mapped, TypeParamId) and not ctx.type_table.has_typevar(_mapped):
					concrete_receiver = _mapped
			if instantiation_mode and concrete_receiver is None:
				diagnostics.append(_tc_diag(message=f"no implementation for method '{expr.method_name}' on receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
				return MethodCallResult(ctx.unknown_ty, None)
			if concrete_receiver is not None:
				_receiver_nominal_for_impl = _unwrap_ref_type(concrete_receiver)
				if ctx.trait_impl_index is not None and hasattr(ctx.trait_impl_index, "candidates_for_target_method"):
					for impl_cand in ctx.trait_impl_index.candidates_for_target_method(_receiver_nominal_for_impl, expr.method_name):
						if getattr(impl_cand, "trait", None) == trait_key:
							direct_fn_id = impl_cand.fn_id
							break
				if direct_fn_id is None and ctx.callable_registry is not None:
					diagnostics.append(_tc_diag(message=f"no implementation for method '{expr.method_name}' on receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None)
			call_target = CallTarget.direct(direct_fn_id) if direct_fn_id is not None else CallTarget.trait(trait_key, expr.method_name)
			_call_can_throw = not bool(getattr(method_sig, "declared_nothrow", False))
			_call_terminal = bool(getattr(method_sig, "declared_terminal_throws", False))
			# W0 wiring, require-bound trait dispatch: the TRAIT DECL's param
			# type_exprs are the declared shapes — `&`/`&mut`-named nodes are
			# declared formals (policy applies); bare trait-type-param names
			# (e.g. Fn1's `a: A`) are generic-by-value (exempt). Same engine
			# as every other family.
			_ns_pairs = [
				(p, pid)
				for p, pid in zip(list(getattr(method_sig, "params", []) or []), param_type_ids)
				if p.name != "self"
			]
			if len(_ns_pairs) == len(expr.args):
				_tr_generic_names = frozenset(
					[(tp if isinstance(tp, str) else getattr(tp, "name", None)) for tp in (list(getattr(trait_def, "type_params", []) or []) + list(getattr(method_sig, "type_params", []) or []))]
					+ ["Self"]
				) - {None}
				_tr_mask = build_declared_ref_mask(
					[p.type_expr for p, _pid in _ns_pairs],
					[_pid for _p, _pid in _ns_pairs],
					ctx.type_table,
					generic_param_names=_tr_generic_names,
					param_names=[p.name for p, _pid in _ns_pairs],
				)
				_tr_names = [p.name for p, _pid in _ns_pairs]
				_tr_params = [pid for _p, pid in _ns_pairs]
				_tr_updated, _tr_err = ctx.apply_autoborrow_args(
					expr.args,
					arg_types,
					_tr_params,
					span=getattr(expr, "loc", Span()),
					declared_ref_mask=_tr_mask,
					param_names=_tr_names,
					synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
				)
				arg_types = list(_tr_updated)
				if _tr_err:
					return MethodCallResult(ctx.unknown_ty, None)
			info = CallInfo(target=call_target, sig=CallSig(param_types=tuple(param_type_ids), user_ret_type=ret_id, can_throw=_call_can_throw, declared_terminal_throws=_call_terminal))
			return MethodCallResult(ret_id, info)
		else:
			receiver_nominal_for_lookup = receiver_base if receiver_base is not None and receiver_args is not None else receiver_nominal
			visible_modules_for_methods = ctx.visible_modules or (ctx.current_module,)
			if instantiation_mode and ctx.module_ids_by_name:
				visible_modules_for_methods = tuple(ctx.module_ids_by_name.values())
			if ctx.module_ids_by_name is not None and any(isinstance(m, str) for m in visible_modules_for_methods):
				mapped: list[int] = []
				for m in visible_modules_for_methods:
					if isinstance(m, str):
						mid = ctx.module_ids_by_name.get(m)
						if mid is not None:
							mapped.append(mid)
					elif isinstance(m, int):
						mapped.append(m)
				visible_modules_for_methods = tuple(mapped)
			visible_modules_set = set(visible_modules_for_methods)
			ignore_visibility = getattr(expr, "origin", None) in ("for_iter", "for_next", "wrapper_call", "implicit_const_share")
			def _collect_method_candidates(base_tid: TypeId) -> list[CallableDecl]:
				if ctx.callable_registry is None:
					return []
				cands = list(ctx.callable_registry.get_method_candidates_unscoped(receiver_nominal_type_id=base_tid, name=expr.method_name))
				if recv_is_ref and recv_ty != base_tid:
					cands.extend(ctx.callable_registry.get_method_candidates_unscoped(receiver_nominal_type_id=recv_ty, name=expr.method_name))
				if len(cands) <= 1:
					return cands
				seen: set[int] = set()
				deduped: list[CallableDecl] = []
				for cand in cands:
					cid = getattr(cand, "callable_id", None)
					key = cid if isinstance(cid, int) else id(cand)
					if key in seen:
						continue
					seen.add(key)
					deduped.append(cand)
				return deduped

			candidates = _collect_method_candidates(receiver_nominal_for_lookup)
			if not candidates and receiver_base is not None:
				candidates = _collect_method_candidates(receiver_base)
			if not candidates and ctx.impl_index is not None and receiver_nominal_for_lookup is not None and hasattr(ctx.impl_index, "get_candidates"):
				fallback_candidates: list[CallableDecl] = []
				for impl_cand in ctx.impl_index.get_candidates(receiver_nominal_for_lookup, expr.method_name):
					if impl_cand.fn_id is None:
						continue
					sig_local = ctx.signatures_by_id.get(impl_cand.fn_id) if ctx.signatures_by_id is not None else None
					if sig_local is None:
						continue
					if sig_local.return_type_id is None or sig_local.param_type_ids is None:
						continue
					self_mode = {
						"value": SelfMode.SELF_BY_VALUE,
						"ref": SelfMode.SELF_BY_REF,
						"ref_mut": SelfMode.SELF_BY_REF_MUT,
					}.get(sig_local.self_mode)
					if self_mode is None:
						continue
					template_signature = None
					if (sig_local.type_params or getattr(sig_local, "impl_type_params", [])) and sig_local.param_types is not None and sig_local.return_type is not None:
						template_signature = CallableTemplateSignature(param_types=tuple(sig_local.param_types), result_type=sig_local.return_type)
					fallback_candidates.append(
						CallableDecl(
							callable_id=impl_cand.impl_id,
							name=impl_cand.name,
							kind=CallableKind.METHOD_INHERENT,
							module_id=impl_cand.def_module_id,
							visibility=Visibility.public() if impl_cand.is_pub else Visibility.private(),
							signature=CallableSignature(param_types=tuple(sig_local.param_type_ids), result_type=sig_local.return_type_id),
							template_signature=template_signature,
							fn_id=impl_cand.fn_id,
							impl_id=impl_cand.impl_id,
							impl_target_type_id=receiver_nominal_for_lookup,
							self_mode=self_mode,
							template_type_params=tuple(tp.name for tp in (sig_local.type_params or [])),
							template_impl_type_params=tuple(tp.name for tp in (getattr(sig_local, "impl_type_params", []) or [])),
							is_generic=bool(sig_local.type_params or getattr(sig_local, "impl_type_params", [])),
						)
					)
				if fallback_candidates:
					candidates = fallback_candidates
			trait_candidates: list[CallableDecl] = []
			inherent_candidates: list[CallableDecl] = []
			iface_candidates: list[CallableDecl] = []
			traits_in_scope_set = set(traits_in_scope()) if traits_in_scope is not None else set()
			trait_impl_fn_id_to_trait: dict[FunctionId, TraitKey] = {}
			trait_impl_fn_id_to_require: dict[FunctionId, object] = {}
			if ctx.trait_impl_index is not None and receiver_nominal_for_lookup is not None and hasattr(ctx.trait_impl_index, "candidates_for_target_method"):
				for impl_cand in ctx.trait_impl_index.candidates_for_target_method(receiver_nominal_for_lookup, expr.method_name):
					trait_impl_fn_id_to_trait[impl_cand.fn_id] = impl_cand.trait
					if getattr(impl_cand, "require_expr", None) is not None:
						trait_impl_fn_id_to_require[impl_cand.fn_id] = impl_cand.require_expr
			is_generic_context = receiver_base is not None and receiver_args is not None and any(ctx.type_table.has_typevar(t) for t in receiver_args)
			hidden_candidates: list[tuple[CallableDecl, tuple[str, str] | None]] = []
			def _method_failed() -> MethodCallResult:
				# The error is reported; what uses the call's Unknown result adds nothing.
				_mark_unknown_cause(ctx, expr, "method-unresolved")
				return MethodCallResult(ctx.unknown_ty, None)
			for cand in candidates:
				inst_subst_args: list[TypeId] | None = None
				trait_key_for_cand = None
				if ctx.trait_impl_index is not None and cand.fn_id is not None and hasattr(ctx.trait_impl_index, "trait_key_for_fn_id"):
					trait_key_for_cand = ctx.trait_impl_index.trait_key_for_fn_id(cand.fn_id)
				if trait_key_for_cand is None and cand.fn_id is not None:
					trait_key_for_cand = trait_impl_fn_id_to_trait.get(cand.fn_id)
				if trait_key_for_cand is None and cand.fn_id is not None and ctx.trait_index is not None:
					name_parts = str(cand.fn_id.name).split("::")
					if len(name_parts) >= 3:
						trait_name = name_parts[-2]
						for _tkey in ctx.trait_index.traits_by_id.keys():
							if getattr(_tkey, "name", None) == trait_name:
								trait_key_for_cand = _tkey
								break
				# Interfaces (`pub interface`) are part of the structural API of a
				# type, unlike `pub trait`: their methods need no `use trait` (which
				# only accepts `pub trait` names) and follow the visibility rule of
				# inherent methods.
				_is_interface_trait = trait_key_for_cand is not None and ctx.type_table is not None and ctx.type_table.get_interface_base(
					module_id=getattr(trait_key_for_cand, "module", None),
					name=getattr(trait_key_for_cand, "name", None),
				) is not None
				if trait_key_for_cand is None and cand.kind is CallableKind.METHOD_INHERENT or _is_interface_trait:
					is_visible = _member_method_visible(cand, current_module_id=ctx.current_module)
				else:
					is_visible = _trait_method_visible(cand, trait_key_for_cand, ctx.type_table, visible_modules_set=visible_modules_set, current_module_id=ctx.current_module)
				# An instantiated body was checked as a template; the types it is instantiated with need not be visible to its module.
				private_type = None if instantiation_mode else _enclosing_type_private_to(cand.impl_target_type_id, ctx.type_table, current_module_name=ctx.current_module_name)
				is_visible = is_visible and private_type is None
				if not is_visible:
					hidden_candidates.append((cand, private_type))
				# Hard required-trait constraint (for-in for_iter/for_next): exclude any
				# candidate that is not an impl of the required trait — inherent methods
				# (trait_key_for_cand is None) and unrelated-trait `iter`/`next` methods.
				if ctx.required_trait_key is not None:
					_rtk = ctx.required_trait_key
					# Compare full canonical TraitKey identity (package_id + module +
					# name), not just module/name — a same-named trait from a
					# different package must not satisfy the constraint.
					if trait_key_for_cand is None or (
						getattr(trait_key_for_cand, "package_id", None),
						getattr(trait_key_for_cand, "module", None),
						getattr(trait_key_for_cand, "name", None),
					) != (
						getattr(_rtk, "package_id", None),
						getattr(_rtk, "module", None),
						getattr(_rtk, "name", None),
					):
						continue
				if trait_key_for_cand is not None and ctx.trait_index is not None and ctx.trait_index.is_missing(trait_key_for_cand):
					raise ResolutionError(f"missing trait metadata for '{_trait_label(trait_key_for_cand)}'", span=getattr(expr, "loc", Span()))
				if trait_key_for_cand is not None:
					# Trait-in-scope gate: compiler-generated calls (wrapper_call,
					# for_iter, for_next) bypass because they target known-valid
					# methods from the package compilation context.
					if not (ignore_visibility or _is_interface_trait or trait_key_for_cand in traits_in_scope_set):
						continue
					# Module visibility: for user-written code, also require
					# the impl-defining module is visible (K36 ensures package
					# modules are in the visible set).  Compiler-generated calls
					# bypass since the defining module may be internal to the package.
					if ignore_visibility or is_visible:
						if _is_interface_trait:
							# Interface methods are the structural API of the
							# concrete type -- they participate in overload
							# resolution as peers of inherent methods (matching
							# whole-source, where the interface-impl method is not
							# trait-tagged and so stays inherent).  Routing them to
							# a segregated bucket that the inherent-wins selection
							# below discards was the publish-boundary overload-merge
							# bug: a same-name inherent overload (e.g. a no-arg
							# convenience form) would hide the interface overload
							# once the type was consumed from a published package
							# (where trait_impl_index tags the interface-impl
							# fn_id, unlike a whole-source compile).
							iface_candidates.append(cand)
						else:
							trait_candidates.append(cand)
					continue
				is_visible = is_visible or ignore_visibility
				if cand.kind is CallableKind.METHOD_INHERENT:
					if is_visible:
						inherent_candidates.append(cand)
				else:
					if traits_in_scope_set and cand.kind is CallableKind.METHOD_TRAIT:
						if is_visible:
							trait_candidates.append(cand)
			if inherent_candidates or iface_candidates:
				# Inherent and interface-impl methods of the same name on the
				# concrete type form ONE overload set (whole-source parity).
				# `pub trait` candidates remain a fallback, consulted only when no
				# inherent/interface method matches -- preserving the existing
				# use-trait scoping semantics.
				candidates = inherent_candidates + iface_candidates
			elif trait_candidates:
				candidates = trait_candidates
			else:
				candidates = []
			require_failures: list[ProofFailure] = []
			require_info: dict[object, tuple[parser_ast.TraitExpr, dict[object, object], str, dict[TypeParamId, tuple[str, int]]]] = {}
			saw_require_failed = False
			require_failed_on_caused_arg = False
			require_missing_label: str | None = None
			if ctx.require_env_local is not None and candidates:
				filtered_candidates: list[CallableDecl] = []
				for cand in candidates:
					req_expr = trait_impl_fn_id_to_require.get(cand.fn_id) if cand.fn_id is not None else None
					if req_expr is None:
						req_expr = _require_for_fn(cand.fn_id if cand.fn_id is not None else None)
					if req_expr is None:
						filtered_candidates.append(cand)
						continue
					if any(isinstance(a, H.HLambda) for a in expr.args):
						atoms = _extract_conjunctive_facts(req_expr)
						if atoms and all(isinstance(a, parser_ast.TraitIs) and getattr(a.trait, "name", None) in (_CALLBACK_FN_TRAIT_NAMES | frozenset(r["fn_throw_trait"] for r in _CALLBACK_ROWS)) for a in atoms):
							filtered_candidates.append(cand)
							continue
					world = ctx.global_trait_world or ctx.visible_trait_world
					if world is None:
						filtered_candidates.append(cand)
						continue
					sig_local = ctx.signatures_by_id.get(cand.fn_id) if cand.fn_id is not None and ctx.signatures_by_id is not None else None
					if sig_local is None:
						sig_local = _sig_from_decl_template(ctx, cand, current_module_name)
					own_params = {key for tp in (getattr(sig_local, "type_params", None) or []) for key in (tp.id, tp.name)}
					if receiver_args and isinstance(req_expr, parser_ast.TraitIs) and (_subject_name(req_expr.subject) or req_expr.subject) not in own_params:
						# Shortcut for an impl-level clause.  A clause on the method's own
						# parameter says nothing about the receiver's type arguments.
						_req_key = trait_key_from_expr(req_expr.trait, default_module=ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages)
						if getattr(_req_key, "name", None) == "Copy" and ctx.type_table.is_copy(receiver_args[0]):
							filtered_candidates.append(cand)
							continue
					env = TraitEnv(default_module=(cand.fn_id.module if cand.fn_id is not None else ctx.current_module_name), default_package=ctx.default_package, module_packages=ctx.module_packages or {}, assumed_true=set(ctx.fn_require_assumed), type_table=ctx.type_table)
					subjects: set[object] = set()
					_collect_trait_subjects(req_expr, subjects)
					subst: dict[object, object] = {}
					impl_subst_req = None
					if sig_local and receiver_args is not None:
						impl_params = list(getattr(sig_local, "impl_type_params", []) or [])
						impl_args = list(getattr(sig_local, "impl_target_type_args", None) or [])
						if impl_args and impl_params:
							impl_subst_req = _match_impl_type_args(template_args=impl_args, recv_args=list(receiver_args), impl_type_params=impl_params)
						if impl_subst_req is None and impl_params and len(impl_params) == len(receiver_args):
							impl_subst_req = Subst(owner=impl_params[0].id.owner, args=list(receiver_args))
					if impl_subst_req is not None:
						for idx, tp in enumerate(impl_params):
							if idx < len(impl_subst_req.args):
								if ctx.type_table.has_typevar(impl_subst_req.args[idx]):
									continue
								key = _normalize_type_key(type_key_from_typeid(ctx.type_table, impl_subst_req.args[idx]))
								subst[tp.id] = key
								subst[tp.name] = key
					self_mode_for_infer = _self_mode_from_sig(sig_local) if sig_local is not None else None
					inferred_recv_ty = _infer_receiver_arg_type(self_mode_for_infer, recv_ty, receiver_is_lvalue=receiver_is_lvalue, receiver_can_mut_borrow=receiver_can_mut_borrow)
					arg_types_with_recv = [inferred_recv_ty] + list(arg_types)
					if sig_local and getattr(sig_local, "type_params", None) and receiver_args is not None:
						# The method's own type parameters come from the method's
						# instantiation, never from the receiver's type arguments
						# (those bind the impl's parameters above, and are applied to
						# the signature first so that they do not block inference).
						inst_sig = sig_local
						if impl_subst_req is not None and sig_local.param_type_ids is not None and sig_local.return_type_id is not None:
							inst_sig = replace(sig_local, param_type_ids=[apply_subst(p, impl_subst_req, ctx.type_table) for p in sig_local.param_type_ids], return_type_id=apply_subst(sig_local.return_type_id, impl_subst_req, ctx.type_table))
						inst_res = ctx.instantiate_sig_with_subst(sig=inst_sig, arg_types=arg_types_with_recv, expected_type=expected_type, explicit_type_args=type_arg_ids, allow_infer=True, diag_span=call_type_args_span, call_kind="method", call_name=expr.method_name, receiver_type=inferred_recv_ty)
						if getattr(inst_res, "subst", None) is not None:
							inst_args = list(getattr(inst_res.subst, "args", []) or [])
							for idx, tp in enumerate(list(getattr(sig_local, "type_params", []) or [])):
								if idx < len(inst_args):
									if ctx.type_table.has_typevar(inst_args[idx]):
										continue
									key = _normalize_type_key(type_key_from_typeid(ctx.type_table, inst_args[idx]))
									subst[tp.id] = key
									subst[tp.name] = key
					if sig_local and sig_local.param_names:
						for idx, pname in enumerate(sig_local.param_names):
							if pname in subst:
								continue
							if pname in subjects and idx < len(arg_types_with_recv):
								key = _normalize_type_key(type_key_from_typeid(ctx.type_table, arg_types_with_recv[idx]))
								subst[pname] = key
					if sig_local is not None and any(isinstance(a, H.HLambda) for a in expr.args):
						local_param_map: dict[str, TypeId] = {}
						if sig_local.impl_type_params and receiver_args is not None:
							for idx, tp in enumerate(sig_local.impl_type_params):
								if idx < len(receiver_args):
									local_param_map[tp.name] = receiver_args[idx]
						inst_res = None
						if sig_local is not None and getattr(sig_local, "type_params", None):
							inst_res = ctx.instantiate_sig_with_subst(sig=sig_local, arg_types=arg_types_with_recv, expected_type=expected_type, explicit_type_args=type_arg_ids, allow_infer=True, diag_span=call_type_args_span, call_kind="method", call_name=expr.method_name, receiver_type=inferred_recv_ty)
							if getattr(inst_res, "subst", None) is not None:
								inst_args = list(getattr(inst_res.subst, "args", []) or [])
								for idx, tp in enumerate(list(getattr(sig_local, "type_params", []) or [])):
									if idx < len(inst_args):
										local_param_map[tp.name] = inst_args[idx]
						def _fn_trait_expected(trait_name: str) -> tuple[int, bool] | None:
							# Table-driven via central _CALLBACK_ROWS.
							for r in _CALLBACK_ROWS:
								if trait_name == r["fn_trait"]:
									return (r["arity"], False)
								if trait_name == r["fn_throw_trait"]:
									return (r["arity"], True)
							return None
						def _param_index_for_subject(subj: object) -> int | None:
							if sig_local is None or not sig_local.param_type_ids:
								return None
							subj_name = _subject_name(subj)
							subj_id = subj if isinstance(subj, TypeParamId) else None
							for idx, tid in enumerate(sig_local.param_type_ids):
								td_local = ctx.type_table.get(tid)
								if td_local.kind is not TypeKind.TYPEVAR:
									continue
								tp_id = td_local.type_param_id
								if subj_id is not None and tp_id == subj_id:
									return idx
								if subj_name is not None:
									if ctx.type_param_names and tp_id in ctx.type_param_names and ctx.type_param_names[tp_id] == subj_name:
										return idx
									for tp in list(getattr(sig_local, "type_params", []) or []):
										if tp.id == tp_id and tp.name == subj_name:
											return idx
							return None
						for atom in _extract_conjunctive_facts(req_expr):
							if not isinstance(atom, parser_ast.TraitIs):
								continue
							trait_name = getattr(atom.trait, "name", None)
							expect = _fn_trait_expected(trait_name) if trait_name is not None else None
							if expect is None:
								continue
							param_count, can_throw = expect
							param_idx = _param_index_for_subject(atom.subject)
							if param_idx is None:
								continue
							arg_idx = param_idx
							if sig_local.param_names and sig_local.param_names[0] == "self":
								arg_idx = param_idx - 1
							if arg_idx < 0 or arg_idx >= len(expr.args):
								continue
							arg = expr.args[arg_idx]
							if not isinstance(arg, H.HLambda):
								continue
							arg_ty = arg_types[arg_idx] if arg_idx < len(arg_types) else None
							if arg_ty is not None and arg_ty != ctx.unknown_ty and not ctx.type_table.has_typevar(arg_ty):
								continue
							trait_args = list(getattr(atom.trait, "args", []) or [])
							if len(trait_args) != param_count + 1:
								continue
							param_types: list[TypeId] = []
							for texpr in trait_args[:param_count]:
								param_types.append(resolve_opaque_type(texpr, ctx.type_table, module_id=ctx.current_module_name, type_params=local_param_map))
							ret_ty = resolve_opaque_type(trait_args[param_count], ctx.type_table, module_id=ctx.current_module_name, type_params=local_param_map)
							arg_expected_type = ctx.type_table.ensure_function(param_types, ret_ty, can_throw=can_throw)
							arg.allow_capture_invoke = True
							arg.expected_fn_inferred = True
							arg.expected_type_from_require = arg_expected_type
							arg_types[arg_idx] = arg_expected_type
					if sig_local is not None and getattr(sig_local, "type_params", None) and arg_types:
						type_params = list(getattr(sig_local, "type_params", []) or [])
						name_to_idx = {tp.name: idx for idx, tp in enumerate(type_params)}
						id_to_idx = {tp.id: idx for idx, tp in enumerate(type_params)}
						fn_arg = arg_types[0]
						fn_def = ctx.type_table.get(fn_arg)
						if fn_def.kind is TypeKind.FUNCTION and fn_def.param_types:
							for atom in _extract_conjunctive_facts(req_expr):
								if not isinstance(atom, parser_ast.TraitIs):
									continue
								trait_name = getattr(atom.trait, "name", None)
								if trait_name not in (_CALLBACK_FN_TRAIT_NAMES | frozenset(r["fn_throw_trait"] for r in _CALLBACK_ROWS)):
									continue
								subj_idx = None
								if isinstance(atom.subject, TypeParamId) and atom.subject in id_to_idx:
									subj_idx = id_to_idx[atom.subject]
								else:
									subj_name = _subject_name(atom.subject)
									if subj_name is not None and subj_name in name_to_idx:
										subj_idx = name_to_idx[subj_name]
								if subj_idx is not None:
									subst[type_params[subj_idx].id] = _normalize_type_key(type_key_from_typeid(ctx.type_table, fn_arg))
									subst[type_params[subj_idx].name] = _normalize_type_key(type_key_from_typeid(ctx.type_table, fn_arg))
								trait_args = list(getattr(atom.trait, "args", []) or [])
								if not trait_args:
									continue
								ret_ty = fn_def.param_types[-1]
								arg0 = trait_args[0]
								arg0_name = getattr(arg0, "name", None)
								if arg0_name is not None and arg0_name in name_to_idx:
									tp_idx = name_to_idx[arg0_name]
									key = _normalize_type_key(type_key_from_typeid(ctx.type_table, ret_ty))
									subst[type_params[tp_idx].id] = key
									subst[type_params[tp_idx].name] = key
					res = prove_expr(world, env, subst, req_expr)
					if res.status is not ProofStatus.PROVED:
						if res.status is ProofStatus.UNKNOWN:
							if _require_unknown_defer(ctx, arg_types=arg_types, receiver_args=list(receiver_args) if receiver_args is not None else None, type_arg_ids=type_arg_ids):
								filtered_candidates.append(cand)
								cand_key = _candidate_key_for_decl(cand)
								if sig_local is not None:
									scope_map = _param_scope_map(sig_local)
								else:
									scope_map = {}
								req_mod = cand.fn_id.module if cand.fn_id is not None else ctx.current_module_name
								require_info[cand_key] = (req_expr, subst, req_mod, scope_map)
								continue
						saw_require_failed = True
						unmet = _unmet_beyond_caused_args(ctx, req_expr, world=world, env=env, subst=subst, sig=sig_local, arg_exprs=expr.args, arg_types=arg_types)
						if unmet is None:
							require_failed_on_caused_arg = True
							continue
						if unmet is not req_expr:
							req_expr, res = unmet, prove_expr(world, env, subst, unmet)
						if require_missing_label is None:
							_atoms = _extract_conjunctive_facts(req_expr)
							_req_type = _atoms[0].trait if _atoms else req_expr
							_req_key = trait_key_from_expr(_req_type, default_module=ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages)
							require_missing_label = _trait_label(_req_key)
						origin = ObligationOrigin(kind=ObligationOriginKind.CALLEE_REQUIRE, label=f"method '{expr.method_name}'", span=Span.from_loc(getattr(req_expr, "loc", None)))
						failure = _require_failure(req_expr=req_expr, subst=subst, origin=origin, span=call_type_args_span or getattr(expr, "loc", Span()), env=env, world=world, result=res)
						if failure is not None:
							require_failures.append(failure)
						continue
					filtered_candidates.append(cand)
					cand_key = _candidate_key_for_decl(cand)
					if sig_local is not None:
						scope_map = _param_scope_map(sig_local)
					else:
						scope_map = {}
					req_mod = cand.fn_id.module if cand.fn_id is not None else ctx.current_module_name
					require_info[cand_key] = (req_expr, subst, req_mod, scope_map)
				candidates = filtered_candidates
			subst_for_receiver: Subst | None = None
			receiver_inst_args: list[TypeId] | None = None
			if receiver_nominal is not None:
				receiver_inst_ty = ctx.unwrap_ref_type(receiver_nominal)
				receiver_inst = ctx.type_table.get_struct_instance(receiver_inst_ty)
				if receiver_inst is not None:
					receiver_inst_args = list(receiver_inst.type_args)
				else:
					receiver_vinst = ctx.type_table.get_variant_instance(receiver_inst_ty)
					if receiver_vinst is not None:
						receiver_inst_args = list(receiver_vinst.type_args)
			if receiver_base is not None and receiver_args is not None and receiver_args:
				param_ids = ctx.type_table.get_struct_type_param_ids(receiver_base)
				if param_ids and len(param_ids) == len(receiver_args):
					subst_for_receiver = Subst(owner=param_ids[0].owner, args=list(receiver_args))
			param_types_for_receiver: list[tuple[CallableDecl, CallableSignature, list[TypeId], Subst | None]] = []
			for cand in candidates:
				sig = cand.signature
				if sig is None:
					continue
				param_type_ids = list(sig.param_types or ())
				impl_subst: Subst | None = None
				if cand.fn_id is not None and receiver_args is not None:
					fn_sig = ctx.signatures_by_id.get(cand.fn_id) if ctx.signatures_by_id is not None else None
					if fn_sig is None:
						fn_sig = _sig_from_decl_template(ctx, cand, current_module_name)
					impl_args = list(getattr(fn_sig, "impl_target_type_args", None) or [])
					impl_type_params = list(getattr(fn_sig, "impl_type_params", None) or [])
					if impl_args and impl_type_params:
						impl_subst = _match_impl_type_args(template_args=impl_args, recv_args=list(receiver_args), impl_type_params=impl_type_params)
					if impl_subst is None and impl_type_params and receiver_args is not None and len(impl_type_params) == len(receiver_args):
						impl_subst = Subst(owner=impl_type_params[0].id.owner, args=list(receiver_args))
					if impl_subst is None and impl_type_params and receiver_inst_args is not None and len(impl_type_params) == len(receiver_inst_args):
						impl_subst = Subst(owner=impl_type_params[0].id.owner, args=list(receiver_inst_args))
					if impl_subst is not None:
						param_type_ids = [apply_subst(p, impl_subst, ctx.type_table) for p in param_type_ids]
				if subst_for_receiver is not None:
					param_type_ids = [apply_subst(p, subst_for_receiver, ctx.type_table) for p in param_type_ids]
				param_types_for_receiver.append((cand, sig, param_type_ids, impl_subst))
			# Tuple shape:
			#   0: cand                          (CallableDecl)
			#   1: sig                           (CallableSignature)
			#   2: param_type_ids                (list[TypeId], post-impl-subst)
			#   3: needs_autoborrow              (SelfMode | None)
			#   4: wants_mut_ref                 (bool)
			#   5: pref                          (int — receiver-preference rank)
			#   6: impl_subst                    (Subst | None)
			#   7: exact_param_match             (bool — non-receiver param-type match for the call's args)
			#   8: method_has_own_type_params    (bool — method-level <T>, not impl-block-level)
			receiver_candidates: list[tuple[CallableDecl, CallableSignature, list[TypeId], Optional[SelfMode], bool, int, Subst | None, bool, bool]] = []
			had_autoborrow_place_error = False
			saw_typed_nongeneric_with_type_args = False
			type_arg_counts: set[int] = set()
			for cand, sig, param_type_ids, impl_subst in param_types_for_receiver:
				if not param_type_ids:
					continue
				if type_arg_ids and sig is not None:
					fn_sig = ctx.signatures_by_id.get(cand.fn_id) if cand.fn_id is not None and ctx.signatures_by_id is not None else None
					if fn_sig is None:
						fn_sig = _sig_from_decl_template(ctx, cand, current_module_name)
					if fn_sig is not None:
						if not list(getattr(fn_sig, "type_params", []) or []):
							saw_typed_nongeneric_with_type_args = True
							continue
						if type_arg_ids and len(type_arg_ids) != len(getattr(fn_sig, "type_params", []) or []):
							type_arg_counts.add(len(getattr(fn_sig, "type_params", []) or []))
							continue
				self_mode = _self_mode_from_sig(sig)
				if len(param_type_ids) != len(arg_types) + 1:
					continue
				compat_ok, needs_autoborrow = _receiver_compat(recv_ty, param_type_ids[0], self_mode)
				if not compat_ok:
					continue
				if needs_autoborrow is not None and not receiver_is_lvalue:
					allow_rvalue_shared = (
						needs_autoborrow is SelfMode.SELF_BY_REF
						and isinstance(expr, H.HMethodCall)
					)
					if needs_autoborrow is SelfMode.SELF_BY_REF_MUT or not allow_rvalue_shared:
						if isinstance(expr, H.HMethodCall):
							had_autoborrow_place_error = True
						continue
				if self_mode is None:
					continue
				wants_mut_ref = self_mode.name == "SELF_BY_REF_MUT"
				pref = _receiver_preference(self_mode, receiver_is_lvalue=receiver_is_lvalue, receiver_can_mut_borrow=receiver_can_mut_borrow, autoborrow=needs_autoborrow)
				if pref is None:
					continue
				# Parameter-type overload disambiguation: an exact-match overload
				# is preferred over one that only matches by arity + receiver
				# compatibility.  This lets methods on the same receiver share a
				# name and disambiguate by argument types, the same way the
				# free-function overload resolver in lang/driftc/method_resolver.py
				# does.  See receiver_candidates[][7] consumer below.
				#
				# A non-receiver argument matches a parameter when either:
				#   (a) arg_type == param_type, OR
				#   (b) param_type is `&T` and arg_type == T (call-site auto-borrow).
				# Both forms count as "exact" for overload selection — what
				# matters is that the user-supplied argument unambiguously
				# identifies one overload regardless of whether they wrote `&x`
				# or `x`.
				#
				# Method-level generic methods (those with their OWN type
				# parameters, e.g. `pub fn pick<T>(self, x: T)`) are treated
				# as automatically passing the exact-match check, because
				# their parameter types contain unresolved type variables at
				# this point.  The downstream "concrete beats generic" filter
				# (see receiver_candidates[][7] consumer) will pick a more
				# specific concrete overload over the generic fallback when
				# both exist.  Impl-block-level generics (e.g.
				# `implement<T> Box<T> { fn poke(self, n: Int) }`) are NOT
				# treated as method-level generic — by this point param_type_ids
				# has already had impl_subst applied (line 2521), so the
				# regular exact-match check works on concrete types.
				#
				# Method-level type parameters live on the richer fn_sig from
				# ctx.signatures_by_id, not on the simple CallableSignature in
				# `sig` (which only has param_types/result_type).  We look up
				# fn_sig the same way the type_arg_ids block above does.
				def _arg_matches_param(_param_ty: TypeId, _arg_ty: TypeId) -> bool:
					if _param_ty == _arg_ty:
						return True
					_param_unwrapped = ctx.unwrap_ref_type(_param_ty)
					return _param_unwrapped == _arg_ty
				_fn_sig_for_overload = (
					ctx.signatures_by_id.get(cand.fn_id)
					if cand.fn_id is not None and ctx.signatures_by_id is not None
					else None
				)
				if _fn_sig_for_overload is None:
					_fn_sig_for_overload = _sig_from_decl_template(ctx, cand, current_module_name)
				method_has_own_type_params = bool(
					_fn_sig_for_overload is not None
					and (getattr(_fn_sig_for_overload, "type_params", None) or [])
				)
				if method_has_own_type_params:
					exact_param_match = True
				else:
					exact_param_match = all(
						_arg_matches_param(param_type_ids[1 + _i], arg_types[_i])
						for _i in range(len(arg_types))
					)
				receiver_candidates.append((cand, sig, param_type_ids, needs_autoborrow, wants_mut_ref, pref, impl_subst, exact_param_match, method_has_own_type_params))
			# Secondary receiver coercion: `&T -> T` for a by-value `self`, consulted
			# only when NO exact/borrow-compatible candidate matched.  Convert ONLY:
			#  - a for-in IMPLICIT borrow (`for x in v`, provenance flag) -> by value;
			#  - or an ordinary ref-valued receiver expression.
			# An explicit `for x in &v` (HBorrow without provenance) is NEVER converted,
			# so it stays borrow-mode and never falls back to `Iterable<V>`.
			secondary_recv_conv = None
			_recv_expr = getattr(expr, "receiver", None)
			_recv_implicit_borrow = isinstance(_recv_expr, H.HBorrow) and getattr(_recv_expr, "for_iter_implicit_borrow", False)
			_recv_explicit_borrow = isinstance(_recv_expr, H.HBorrow) and not getattr(_recv_expr, "for_iter_implicit_borrow", False)
			if not receiver_candidates and not _recv_explicit_borrow and ctx.ref_to_value_coerce_applies is not None:
				for cand, sig, param_type_ids, impl_subst in param_types_for_receiver:
					if not param_type_ids or len(param_type_ids) != len(arg_types) + 1:
						continue
					self_mode = _self_mode_from_sig(sig)
					if self_mode is None or self_mode is not SelfMode.SELF_BY_VALUE:
						continue
					_T = param_type_ids[0]
					if not ctx.ref_to_value_coerce_applies(recv_ty, _T):
						continue
					if _recv_implicit_borrow:
						conv = "copy" if (ctx.type_table.copy_status(_T) is True) else "constshare"
					else:
						conv = "ref_to_value"
					pref = _receiver_preference(self_mode, receiver_is_lvalue=receiver_is_lvalue, receiver_can_mut_borrow=receiver_can_mut_borrow, autoborrow=None)
					if pref is None:
						continue
					exact_param_match = all((param_type_ids[1 + _i] == arg_types[_i] or ctx.unwrap_ref_type(param_type_ids[1 + _i]) == arg_types[_i]) for _i in range(len(arg_types)))
					_fn_sig_sc = ctx.signatures_by_id.get(cand.fn_id) if (cand.fn_id is not None and ctx.signatures_by_id is not None) else None
					if _fn_sig_sc is None:
						_fn_sig_sc = _sig_from_decl_template(ctx, cand, current_module_name)
					_mhtp = bool(_fn_sig_sc is not None and (getattr(_fn_sig_sc, "type_params", None) or []))
					if _mhtp:
						exact_param_match = True
					receiver_candidates.append((cand, sig, param_type_ids, None, False, pref, impl_subst, exact_param_match, _mhtp))
					secondary_recv_conv = conv
			if not receiver_candidates:
				if getattr(expr, "origin", None) == "for_iter" and ctx.signatures_by_id is not None:
					array_base_id = ctx.type_table.array_base_id()
					local_receiver_args = receiver_args
					if local_receiver_args is None:
						recv_def_local = ctx.type_table.get(recv_ty)
						if recv_def_local.kind is TypeKind.REF and recv_def_local.param_types:
							inner = recv_def_local.param_types[0]
							inner_def = ctx.type_table.get(inner)
							if inner_def.kind is TypeKind.ARRAY and inner_def.param_types:
								local_receiver_args = list(inner_def.param_types)
					for fn_id, sig in ctx.signatures_by_id.items():
						if not getattr(sig, "is_method", False):
							continue
						if (sig.method_name or sig.name) != expr.method_name:
							continue
						impl_tid = sig.impl_target_type_id
						if impl_tid is None:
							continue
						impl_def = ctx.type_table.get(impl_tid)
						if impl_def.kind is TypeKind.REF and impl_def.param_types:
							impl_tid = impl_def.param_types[0]
							impl_def = ctx.type_table.get(impl_tid)
						if impl_def.kind is TypeKind.ARRAY:
							impl_tid = array_base_id
						if impl_tid != array_base_id:
							continue
						self_mode = _self_mode_from_sig(sig)
						if self_mode is None:
							continue
						param_type_ids = list(sig.param_type_ids or [])
						ret_id = sig.return_type_id or ctx.unknown_ty
						impl_subst = None
						impl_args = list(getattr(sig, "impl_target_type_args", None) or [])
						impl_type_params = list(getattr(sig, "impl_type_params", None) or [])
						if impl_args and impl_type_params and local_receiver_args is not None:
							impl_subst = _match_impl_type_args(template_args=impl_args, recv_args=list(local_receiver_args), impl_type_params=impl_type_params)
						if impl_subst is not None:
							param_type_ids = [apply_subst(p, impl_subst, ctx.type_table) for p in param_type_ids]
							ret_id = apply_subst(ret_id, impl_subst, ctx.type_table)
						compat_ok, needs_autoborrow = _receiver_compat(recv_ty, param_type_ids[0], self_mode)
						if not compat_ok:
							continue
						wants_mut_ref = self_mode.name == "SELF_BY_REF_MUT"
						pref = _receiver_preference(self_mode, receiver_is_lvalue=receiver_is_lvalue, receiver_can_mut_borrow=receiver_can_mut_borrow, autoborrow=needs_autoborrow)
						if pref is None:
							continue
						target_fn_id = fn_id
						can_throw = True
						if sig.declared_can_throw is not None:
							can_throw = bool(sig.declared_can_throw)
						info = _call_info_target(list(param_type_ids), ret_id, can_throw, CallTarget.direct(target_fn_id), declared_terminal_throws=bool(getattr(sig, "declared_terminal_throws", False)))
						return MethodCallResult(ret_id, info, None)
				if had_autoborrow_place_error:
					diagnostics.append(
						_tc_diag(
							message="borrow requires an addressable place; bind to a local first",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return _method_failed()
				if ctx.callable_registry is not None:
					if hidden_candidates:
						hidden_decl, hidden_type = hidden_candidates[0]
						label = None
						visibility_provenance = getattr(ctx, "visibility_provenance", None)
						mod_chain = visibility_provenance.get(hidden_decl.module_id) if visibility_provenance is not None else None
						mod_name = None
						if mod_chain:
							mod_name = mod_chain[-1]
						elif hidden_decl.fn_id is not None and getattr(hidden_decl.fn_id, "module", None):
							mod_name = hidden_decl.fn_id.module
						elif ctx.module_ids_by_name is not None:
							for name, mid in ctx.module_ids_by_name.items():
								if mid == hidden_decl.module_id:
									mod_name = name
									break
						if mod_name is None:
							mod_name = str(hidden_decl.module_id)
						if hidden_decl.kind is CallableKind.METHOD_TRAIT and hidden_decl.trait_id is not None and ctx.trait_key_for_id is not None:
							trait_key = ctx.trait_key_for_id(hidden_decl.trait_id)
							label = f"{_trait_label(trait_key)}@{mod_name}"
						elif label is None and ctx.trait_impl_index is not None and hidden_decl.fn_id is not None and hasattr(ctx.trait_impl_index, "trait_key_for_fn_id"):
							trait_key = ctx.trait_impl_index.trait_key_for_fn_id(hidden_decl.fn_id)
							if trait_key is not None:
								label = f"{_trait_label(trait_key)}@{mod_name}"
						elif mod_name:
							label = mod_name
						note = _visibility_note(hidden_decl.module_id) if hidden_decl is not None else None
						notes = [note] if note else []
						if hidden_type is not None:
							notes = [_private_type_note(hidden_type)]
						msg = f"method '{expr.method_name}' exists but is not visible here"
						if label:
							msg = f"{msg} ({label})"
						diagnostics.append(_tc_diag(message=msg, severity="error", span=getattr(expr, "loc", Span()), notes=notes))
						return _method_failed()
				if require_failed_on_caused_arg:
					return _method_failed()
				if saw_require_failed:
					if require_failures:
						failure = _pick_best_failure(require_failures)
						msg = _format_failure_message(failure) if failure is not None else "requirement not satisfied"
						notes = ctx.requirement_notes(failure) if failure is not None and getattr(ctx, "requirement_notes", None) is not None else []
						diagnostics.append(_tc_diag(message=msg, severity="error", span=getattr(expr, "loc", Span()), code=_failure_code(failure) if failure is not None else None, notes=notes))
					else:
						if require_missing_label is not None:
							diagnostics.append(_tc_diag(message=f"requirement not satisfied: expected {require_missing_label}", severity="error", span=getattr(expr, "loc", Span()), notes=[f"requirement_trait={require_missing_label}"]))
						else:
							diagnostics.append(_tc_diag(message="requirement not satisfied", severity="error", span=getattr(expr, "loc", Span())))
					return _method_failed()
				if type_arg_ids:
					if type_arg_counts:
						exp = ", ".join(str(n) for n in sorted(type_arg_counts))
						diagnostics.append(_tc_diag(message=f"type argument count mismatch for method '{expr.method_name}': expected one of ({exp}), got {len(type_arg_ids)}", severity="error", span=call_type_args_span or getattr(expr, "loc", Span())))
						return _method_failed()
					if saw_typed_nongeneric_with_type_args:
						diagnostics.append(_tc_diag(message=f"type arguments require a generic signature for method '{expr.method_name}'", severity="error", span=call_type_args_span or getattr(expr, "loc", Span())))
						return _method_failed()
				if ctx.trait_index is not None and traits_in_scope is not None:
					for _trait_key in traits_in_scope():
						if ctx.trait_index.is_missing(_trait_key):
							diagnostics.append(_tc_diag(message=f"missing trait metadata for '{_trait_label(_trait_key)}'", severity="error", span=getattr(expr, "loc", Span())))
							return _method_failed()
				diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
				return _method_failed()
			max_pref = max(item[5] for item in receiver_candidates)
			pref_candidates = [item for item in receiver_candidates if item[5] == max_pref]
			# Parameter-type overload disambiguation: if any surviving
			# candidate has an exact match on its non-receiver parameter
			# types, drop the candidates that only matched on arity +
			# receiver compatibility.  Receiver auto-borrow is silent
			# ergonomics; argument type at the call site is the stronger
			# expression of user intent, so param-type exact match
			# dominates.
			#
			# Among exact-match candidates, a method WITHOUT its own
			# type parameters always beats a METHOD-level generic
			# fallback.  Method-level generic candidates are flagged as
			# "tentatively exact" upstream (since their parameter types
			# contain unresolved type variables at this point), but the
			# user's concrete-typed argument is stronger evidence than
			# a tentative type-parameter binding.  This makes the
			# canonical "concrete + generic fallback" pattern resolve
			# correctly:
			#
			#     pub fn pick(self: &Box, k: &String) -> Int { ... }
			#     pub fn pick<T>(self: &Box, k: T) -> Int { ... }
			#     b.pick("hello")  // → concrete &String overload
			#     b.pick(42)       // → generic fallback
			#
			# Note: this preference uses METHOD-level type params only
			# (`sig.type_params`), not impl-block-level type params
			# (`sig.impl_type_params`).  Impl-block specificity (e.g.
			# `implement<T> Box<T>` vs `implement Box<Int>`) follows the
			# v1 spec: no ranking, ambiguous if both apply.  By the time
			# we reach this code, impl-block substitution has already
			# been applied to param_type_ids (see line ~2521), so the
			# regular exact-match check works correctly for impl-block
			# generics whose method bodies have concrete parameters.
			#
			# When all exact-match candidates are method-level generic,
			# the existing generic dispatch (type inference +
			# trait-bound checking) at the bottom of the function picks
			# among them.
			#
			# If multiple candidates have the same name/arity/receiver but
			# none has an exact parameter-type match for the call's args,
			# the user has called an overloaded method with arguments that
			# match no overload — that's "no matching overload", not
			# ambiguity.  Single-candidate cases fall through to existing
			# behavior unchanged.
			# item[7] = exact_param_match, item[8] = method_has_own_type_params
			exact_match_candidates = [item for item in pref_candidates if item[7]]
			if exact_match_candidates:
				method_concrete_exacts = [item for item in exact_match_candidates if not item[8]]
				if method_concrete_exacts:
					pref_candidates = method_concrete_exacts
				else:
					pref_candidates = exact_match_candidates
			elif len(pref_candidates) > 1 and any((assumed := _assume_caused_args_match(ctx, expr.args, arg_types, item[2][1:])) is not None and all(ty == p or ctx.unwrap_ref_type(p) == ty for ty, p in zip(assumed, item[2][1:])) for item in pref_candidates):
				return _method_failed()
			elif len(pref_candidates) > 1:
				arg_label = ", ".join(_label_typeid(t) for t in arg_types)
				diagnostics.append(_tc_diag(
					message=f"no matching overload for method '{expr.method_name}' on receiver {_label_typeid(recv_ty)} with args [{arg_label}]",
					severity="error",
					span=getattr(expr, "loc", Span()),
				))
				return _method_failed()
			if len(pref_candidates) > 1:
				wants_mut = [item for item in pref_candidates if item[4]]
				if wants_mut and len(wants_mut) != len(pref_candidates):
					pref_candidates = wants_mut
			if len(pref_candidates) > 1:
				pref_candidates = _pick_most_specific_items(pref_candidates, lambda item: _candidate_key_for_decl(item[0]), require_info)
				keys = {_candidate_key_for_decl(item[0]) for item in pref_candidates}
				if len(keys) > 1:
					trait_labels: list[str] = []
					if ctx.trait_impl_index is not None or trait_impl_fn_id_to_trait:
						for cand, _sig, _param_type_ids, _needs_autoborrow, _wants_mut_ref, _pref, _impl_subst, _exact_match, _method_tps in pref_candidates:
							trait_key = None
							if cand.fn_id is not None and hasattr(ctx.trait_impl_index, "trait_key_for_fn_id"):
								trait_key = ctx.trait_impl_index.trait_key_for_fn_id(cand.fn_id)
							if trait_key is None and cand.fn_id is not None:
								trait_key = trait_impl_fn_id_to_trait.get(cand.fn_id)
							if trait_key is None and cand.trait_id is not None and ctx.trait_key_for_id is not None:
								trait_key = ctx.trait_key_for_id(cand.trait_id)
							mod_name = cand.fn_id.module if cand.fn_id is not None and getattr(cand.fn_id, "module", None) else None
							if trait_key is not None:
								if mod_name:
									trait_labels.append(f"{_trait_label(trait_key)}@{mod_name}")
								else:
									trait_labels.append(_trait_label(trait_key))
					if trait_labels:
						arg_label = ", ".join(_label_typeid(t) for t in arg_types)
						msg = f"ambiguous method '{expr.method_name}' for receiver {_label_typeid(recv_ty)} and args [{arg_label}]; candidates from traits: {', '.join(sorted(set(trait_labels)))}"
						diagnostics.append(_tc_diag(message=msg, severity="error", span=getattr(expr, "loc", Span()), code="E-METHOD-AMBIGUOUS"))
						return MethodCallResult(ctx.unknown_ty, None)
					mod_names: set[str] = set()
					notes: list[str] = []
					note_by_name: dict[str, str] = {}
					visibility_provenance = getattr(ctx, "visibility_provenance", None)
					for cand, _sig, _param_type_ids, _needs_autoborrow, _wants_mut_ref, _pref, _impl_subst, _exact_match, _method_tps in pref_candidates:
						mod_name = None
						if cand.fn_id is not None and getattr(cand.fn_id, "module", None):
							mod_name = cand.fn_id.module
						elif cand.fn_id is not None and getattr(cand.fn_id, "name", None) and "::" in cand.fn_id.name:
							mod_name = cand.fn_id.name.split("::", 1)[0]
						elif visibility_provenance is not None:
							mod_chain = visibility_provenance.get(cand.module_id)
							if mod_chain:
								mod_name = mod_chain[-1]
						if mod_name is None and cand.module_id is not None and ctx.module_ids_by_name is not None:
							for _n, _mid in ctx.module_ids_by_name.items():
								if _mid == cand.module_id:
									mod_name = _n
									break
						if mod_name:
							mod_names.add(mod_name)
							_note_mod_id = cand.module_id
							if _note_mod_id is None and cand.fn_id is not None and getattr(cand.fn_id, "module", None) and ctx.module_ids_by_name is not None:
								_note_mod_id = ctx.module_ids_by_name.get(cand.fn_id.module)
							note = _visibility_note(_note_mod_id) if _note_mod_id is not None else None
							if note is None and visibility_provenance is not None and mod_name is not None:
								for _mid, _chain in visibility_provenance.items():
									if _chain and _chain[-1] == mod_name:
										note = _visibility_note(_mid)
										break
							if note is None and visibility_provenance is not None and mod_name is not None:
								for _chain in visibility_provenance.values():
									if _chain and _chain[-1] == mod_name:
										_parts = [_chain[0]]
										for _idx in range(1, len(_chain)):
											_label = "import->" if _idx == 1 else "reexport->"
											_parts.append(f"{_label} {_chain[_idx]}")
										note = f"visible via: {' '.join(_parts)}"
										break
							if note is not None:
								note_by_name.setdefault(mod_name, f"{mod_name} {note}")
					if note_by_name:
						for name in sorted(note_by_name.keys()):
							notes.append(note_by_name[name])
					if mod_names:
						mod_list = ", ".join(sorted(mod_names))
						msg = f"ambiguous method '{expr.method_name}' for receiver {_label_typeid(recv_ty)} (candidates: {mod_list})"
					else:
						msg = f"ambiguous method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}"
					diagnostics.append(_tc_diag(message=msg, severity="error", span=getattr(expr, "loc", Span()), notes=notes))
					return MethodCallResult(ctx.unknown_ty, None)
			cand, sig, param_type_ids, needs_autoborrow, wants_mut_ref, _pref, impl_subst, _exact_match, _method_tps = pref_candidates[0]
			if secondary_recv_conv is not None and _recv_expr is not None:
				_loc = getattr(_recv_expr, "loc", Span())
				if needs_autoborrow is not None:
					raise AssertionError("for-in secondary by-value candidate must not require autoborrow (inconsistent candidate metadata)")
				# The recorded HIR receiver changes from `&T` to a by-value `T` read.  Each
				# conversion is typed EXACTLY ONCE and that type becomes the candidate-local
				# effective receiver type used throughout the continuation (infer / instantiate
				# / autoborrow / args match).  const_share is resolved immediately (its callsite
				# + CallInfo must exist for lowering); it must NOT be re-typed below (a second
				# resolution would duplicate callsite/CallInfo state).
				converted_recv_ty = None
				if secondary_recv_conv in ("copy", "constshare"):
					# Undo the compiler-synthesized implicit borrow by reading the underlying
					# place by value (NOT an HCopy / source-level copy, never a deref).  The
					# desugar guarantees a local, or a field / index chain rooted at one: any
					# other iterable is first stored in `__for_iterable`.
					# Inside a lambda body the subject is not canonicalized yet.
					_subj = getattr(_recv_expr, "subject", None)
					if _subj is not None and not isinstance(_subj, H.HPlaceExpr):
						_subj = place_expr_from_lvalue_expr(_subj)
					_base = getattr(_subj, "base", None)
					if not (isinstance(_recv_expr, H.HBorrow) and getattr(_recv_expr, "for_iter_implicit_borrow", False) and isinstance(_subj, H.HPlaceExpr) and isinstance(_base, H.HVar)):
						raise AssertionError("for-in implicit-borrow receiver is not a local place read (violated for-in HIR invariant)")
					_base_loc = getattr(_base, "loc", _loc)
					_fresh: H.HExpr = H.HVar(name=_base.name, binding_id=_base.binding_id, module_id=getattr(_base, "module_id", None), loc=_base_loc)
					if ctx.alloc_node_id is not None:
						ctx.alloc_node_id(_fresh)
					for _proj in _subj.projections:
						if isinstance(_proj, H.HPlaceField):
							_fresh = H.HField(subject=_fresh, name=_proj.name)
						elif isinstance(_proj, H.HPlaceIndex):
							_fresh = H.HIndex(subject=_fresh, index=_proj.index)
						else:
							raise AssertionError("for-in implicit-borrow receiver has a deref projection (violated for-in HIR invariant)")
						if ctx.alloc_node_id is not None:
							ctx.alloc_node_id(_fresh)
					if secondary_recv_conv == "copy":
						# Bare Copy binding to a by-value parameter: defined implicit-copy semantics.
						if ctx.type_expr is not None:
							converted_recv_ty = ctx.type_expr(_fresh, expected_type=param_type_ids[0])
						expr.receiver = _fresh
					else:
						# ConstShare-only: synthesize const_share from the VALUE; the resolver
						# auto-borrows it for const_share(self: &T).  Type the WRAP once (its
						# receiver is used as a borrow, so no value-position implicit-CS mark).
						_cs = H.HMethodCall(receiver=_fresh, method_name="const_share", args=[], kwargs=[], origin="implicit_const_share", loc=_loc)
						if ctx.alloc_callsite_id is not None:
							_cs.callsite_id = ctx.alloc_callsite_id()
						if ctx.alloc_node_id is not None:
							ctx.alloc_node_id(_cs)
						if ctx.type_expr is not None:
							converted_recv_ty = ctx.type_expr(_cs)
						expr.receiver = _cs
				elif secondary_recv_conv == "ref_to_value" and ctx.rewrite_ref_to_value is not None:
					# Ordinary ref-valued receiver: rewrite_ref_to_value already types the node
					# as the inner value type, so no extra type_expr is needed.
					_rw = ctx.rewrite_ref_to_value(_recv_expr, param_type_ids[0])
					if _rw is not None:
						expr.receiver = _rw
						converted_recv_ty = param_type_ids[0]
				if converted_recv_ty is not None:
					if converted_recv_ty != param_type_ids[0]:
						raise AssertionError("for-in secondary receiver conversion did not produce the by-value receiver type T (violated for-in HIR invariant)")
					recv_ty = converted_recv_ty
			ret_id = sig.result_type or ctx.unknown_ty
			fn_sig = ctx.signatures_by_id.get(cand.fn_id) if cand.fn_id is not None and ctx.signatures_by_id is not None else None
			if fn_sig is None:
				fn_sig = _sig_from_decl_template(ctx, cand, current_module_name)
			if fn_sig is not None:
				if fn_sig.param_type_ids is None and fn_sig.param_types is not None:
					local_type_params = {p.name: p.id for p in fn_sig.type_params}
					fn_sig = replace(fn_sig, param_type_ids=[resolve_opaque_type(p, ctx.type_table, module_id=fn_sig.module, type_params=local_type_params) for p in fn_sig.param_types])
				if fn_sig.return_type_id is None and fn_sig.return_type is not None:
					local_type_params = {p.name: p.id for p in fn_sig.type_params}
					fn_sig = replace(fn_sig, return_type_id=resolve_opaque_type(fn_sig.return_type, ctx.type_table, module_id=fn_sig.module, type_params=local_type_params))
				if impl_subst is not None and fn_sig.param_type_ids is not None and fn_sig.return_type_id is not None:
					fn_sig = replace(fn_sig, param_type_ids=[apply_subst(p, impl_subst, ctx.type_table) for p in fn_sig.param_type_ids], return_type_id=apply_subst(fn_sig.return_type_id, impl_subst, ctx.type_table))
				self_mode_for_infer = _self_mode_from_sig(fn_sig)
				inferred_recv_ty = _infer_receiver_arg_type(self_mode_for_infer, recv_ty, receiver_is_lvalue=receiver_is_lvalue, receiver_can_mut_borrow=receiver_can_mut_borrow)
				inst_arg_types = [inferred_recv_ty] + list(arg_types)
				inst_res = ctx.instantiate_sig_with_subst(sig=fn_sig, arg_types=inst_arg_types, expected_type=expected_type, explicit_type_args=type_arg_ids, allow_infer=True, diag_span=call_type_args_span, call_kind="method", call_name=expr.method_name, receiver_type=inferred_recv_ty)
				if inst_res.error and inst_res.error.kind in {InferErrorKind.CANNOT_INFER, InferErrorKind.CONFLICT}:
					inst_res = _infer_failure_beyond_caused_args(ctx, inst_res, expr.args, arg_types)
					if inst_res is None:
						return _method_failed()
					msg, notes = _format_infer_failure(inst_res.context, inst_res)
					diagnostics.append(_tc_diag(message=msg, severity="error", span=getattr(expr, "loc", Span()), notes=notes))
					return _method_failed()
				if inst_res.error and inst_res.error.kind is InferErrorKind.NO_TYPEPARAMS and type_arg_ids:
					diagnostics.append(_tc_diag(message=f"type arguments require a generic signature for method '{expr.method_name}'", severity="error", span=call_type_args_span or getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None, None)
				if inst_res.error and inst_res.error.kind is InferErrorKind.TYPEARG_COUNT and type_arg_ids:
					exp = inst_res.error.expected_count if inst_res.error.expected_count is not None else len(type_arg_ids)
					diagnostics.append(_tc_diag(message=f"type argument count mismatch for method '{expr.method_name}': expected {exp}, got {len(type_arg_ids)}", severity="error", span=call_type_args_span or getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None, None)
				if inst_res.error and inst_res.error.kind is InferErrorKind.NO_TYPES:
					return MethodCallResult(ctx.unknown_ty, None, None)
				if inst_res.error:
					return MethodCallResult(ctx.unknown_ty, None, None)
				if inst_res.inst_params is not None:
					param_type_ids = list(inst_res.inst_params)
				if inst_res.inst_return is not None:
					ret_id = inst_res.inst_return
				if getattr(inst_res, "subst", None) is not None:
					inst_subst_args = list(getattr(inst_res.subst, "args", []) or [])
				if fn_sig is not None and receiver_args is not None and getattr(fn_sig, "impl_type_params", None):
					impl_params = list(getattr(fn_sig, "impl_type_params", []) or [])
					impl_owner = impl_params[0].id.owner if impl_params else None
					if impl_owner is not None and receiver_args and not any(ctx.type_table.has_typevar(t) for t in receiver_args):
						# The `param_types` graph is legitimately CYCLIC for
						# self-referential structs (`Node { children: Array<Node> }`
						# — the only shape recursive value types take, via a
						# container).  The walk needs a visited set or it recurses
						# to the interpreter limit (RecursionError on `Arc<T>.get()`
						# for any tree-shaped T; issues/arc-get-recursive-struct-
						# owner-typevar-recursion, 2026-07-10).  A revisit returns
						# False: it can never hide a typevar — the first visit
						# explores all children.
						def _has_owner_typevar(tid: TypeId, _seen: set | None = None) -> bool:
							if _seen is None:
								_seen = set()
							if tid in _seen:
								return False
							_seen.add(tid)
							td = ctx.type_table.get(tid)
							if td.kind is TypeKind.TYPEVAR and td.type_param_id is not None and td.type_param_id.owner == impl_owner:
								return True
							for sub in td.param_types or []:
								if _has_owner_typevar(sub, _seen):
									return True
							return False
						if any(_has_owner_typevar(t) for t in param_type_ids) or _has_owner_typevar(ret_id):
							fallback_subst = Subst(owner=impl_owner, args=list(receiver_args))
							param_type_ids = [apply_subst(p, fallback_subst, ctx.type_table) for p in param_type_ids]
							ret_id = apply_subst(ret_id, fallback_subst, ctx.type_table)
			if impl_subst is not None:
				ret_id = apply_subst(ret_id, impl_subst, ctx.type_table)
				if param_type_ids:
					param_type_ids = [apply_subst(p, impl_subst, ctx.type_table) for p in param_type_ids]
			if subst_for_receiver is not None:
				ret_id = apply_subst(ret_id, subst_for_receiver, ctx.type_table)
				if param_type_ids:
					param_type_ids = [apply_subst(p, subst_for_receiver, ctx.type_table) for p in param_type_ids]
			_ab_params_rotated = False
			if param_type_ids:
				recv_nom = _unwrap_ref_type(recv_ty)
				first_nom = _unwrap_ref_type(param_type_ids[0])
				last_nom = _unwrap_ref_type(param_type_ids[-1])
				if first_nom != recv_nom:
					recv_base, _ = _struct_base_and_args(recv_nom)
					last_base, _ = _struct_base_and_args(last_nom)
					if last_base is not None and recv_base == last_base:
						param_type_ids = [param_type_ids[-1]] + list(param_type_ids[:-1])
						_ab_params_rotated = True
			all_args = [expr.receiver] + list(expr.args)
			# W0 declared-reference mask from the TEMPLATE signature (typevar
			# formals False — generic-by-value exemption; alias-resolved REF
			# counts per D6). fn_sig keeps method-level typevars unsubstituted,
			# which is exactly the discriminator needed. Receiver slot is
			# forced False — receiver position is outside the rule.
			# For a trait-impl method the call-site contract is the TRAIT
			# declaration, as on the qualified path (`Trait::method(..)`): an
			# impl's concrete `&X` written for a generic trait formal `v: V`
			# does not read as declared.
			_declared_ref_mask = None
			_declared_slots = None
			_tmpl_param_names = None
			if fn_sig is not None and getattr(fn_sig, "param_type_ids", None):
				_tmpl_ids = list(fn_sig.param_type_ids)
				if len(_tmpl_ids) == len(all_args):
					_raw_tes = list(getattr(fn_sig, "param_types", None) or []) or None
					if _ab_params_rotated:
						_tmpl_ids = [_tmpl_ids[-1]] + list(_tmpl_ids[:-1])
						if _raw_tes is not None and len(_raw_tes) == len(all_args):
							_raw_tes = [_raw_tes[-1]] + list(_raw_tes[:-1])
					_names = list(getattr(fn_sig, "param_names", None) or [])
					if len(_names) == len(all_args):
						if _ab_params_rotated:
							_names = [_names[-1]] + list(_names[:-1])
						_tmpl_param_names = _names
					_declared_ref_mask = build_declared_ref_mask(
						_raw_tes if (_raw_tes is not None and len(_raw_tes) == len(all_args)) else None,
						_tmpl_ids,
						ctx.type_table,
						generic_param_names=sig_generic_param_names(fn_sig),
						param_names=_tmpl_param_names,
					)
					_declared_slots = _declared_ref_slots(fn_sig, ctx.type_table)
					if _ab_params_rotated:
						_declared_slots = [_declared_slots[-1]] + _declared_slots[:-1]
					_trait_formals, _trait_generic_names = _trait_method_formals(ctx, _impl_method_trait_key(ctx, cand.fn_id, fn_sig), expr.method_name, getattr(cand.fn_id, "module", None))
					if len(_trait_formals) == len(all_args):
						if _ab_params_rotated:
							_trait_formals = [_trait_formals[-1]] + _trait_formals[:-1]
						for _ti, _tf in enumerate(_trait_formals):
							if getattr(_tf.type_expr, "name", None) in _trait_generic_names and not getattr(_tf.type_expr, "args", None):
								_declared_ref_mask[_ti] = False
								_declared_slots[_ti] = False
					# Receiver slot is slot 0 on the method path regardless
					# of the recorded param name.
					_declared_ref_mask[0] = False
			updated_arg_types, had_autoborrow_error = ctx.apply_autoborrow_args(
				all_args,
				[recv_ty] + arg_types,
				param_type_ids,
				span=getattr(expr, "loc", Span()),
				skip_first=True,
				declared_ref_mask=_declared_ref_mask,
				declared_ref_slots=_declared_slots,
				param_names=_tmpl_param_names,
				synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
			)
			expr.receiver = all_args[0]
			expr.args = list(all_args[1:])
			if had_autoborrow_error:
				return MethodCallResult(ctx.unknown_ty, None, None)
			if updated_arg_types:
				recv_ty = updated_arg_types[0]
				arg_types = list(updated_arg_types[1:])
			expected_params = list(param_type_ids)
			if expected_params:
				recv_nom = _unwrap_ref_type(recv_ty)
				first_nom = _unwrap_ref_type(expected_params[0])
				if first_nom == recv_nom:
					expected_params = expected_params[1:]
				else:
					recv_base, _ = _struct_base_and_args(recv_nom)
					first_base, _ = _struct_base_and_args(first_nom)
					if recv_base == first_base:
						expected_params = expected_params[1:]
			for idx, arg in enumerate(expr.args):
				if isinstance(arg, H.HCall) and isinstance(arg.fn, H.HVar) and _is_std_core_module(arg.fn.module_id, ctx.module_ids_by_name, ctx.visibility_provenance) and arg.fn.name in _CALLBACK_INTRINSIC_NAMES:
					continue
				if idx >= len(expected_params):
					continue
				param_ty = expected_params[idx]
				schema = ctx.type_table.get_interface_schema(param_ty)
				schema_name = schema.name if schema is not None else None
				if schema_name is None:
					param_def = ctx.type_table.get(param_ty)
					if param_def.kind is TypeKind.INTERFACE:
						schema_name = param_def.name
				if schema_name not in _CALLBACK_IFACE_NAMES:
					continue
				arg_ty = arg_types[idx] if idx < len(arg_types) else None
				if not isinstance(arg, H.HLambda):
					if arg_ty is None:
						continue
					arg_def = ctx.type_table.get(arg_ty)
					if arg_def.kind is not TypeKind.FUNCTION or not arg_def.param_types:
						continue
				if isinstance(arg, H.HLambda):
					arity = len(arg.params)
				else:
					arity = len(arg_def.param_types) - 1
				is_throw = _is_callback_throw_iface(schema_name)
				cb_call = _implicit_callback_wrap(
					ctx,
					arg=arg,
					callback_arity=arity,
					is_throw=is_throw,
					expected_type_hint=param_ty,
				)
				expr.args[idx] = cb_call
				if idx < len(arg_types):
					cb_ty = type_expr(cb_call, expected_type=param_ty, used_as_value=False)
					arg_types[idx] = param_ty if cb_ty == ctx.unknown_ty else cb_ty
			intent.arg_expected_types = _expected_arg_types_for_call(expected_params, len(expr.args))
			_propagate_arg_expected_types(intent, arg_types)
			match_recv_ty = recv_ty
			if needs_autoborrow is not None and param_type_ids:
				match_recv_ty = param_type_ids[0]
			if not ctx.args_match_params([match_recv_ty] + arg_types, param_type_ids):
				alt_arg_types = list(arg_types)
				for idx, arg in enumerate(expr.args):
					if idx >= len(expected_params):
						continue
					param_ty = expected_params[idx]
					schema = ctx.type_table.get_interface_schema(param_ty)
					schema_name = schema.name if schema is not None else None
					if schema_name is None:
						param_def = ctx.type_table.get(param_ty)
						if param_def.kind is TypeKind.INTERFACE:
							schema_name = param_def.name
					if schema_name not in _CALLBACK_IFACE_NAMES:
						continue
					if isinstance(arg, H.HLambda):
						arity = len(arg.params)
						is_throw = _is_callback_throw_iface(schema_name)
						cb_call = _implicit_callback_wrap(
							ctx,
							arg=arg,
							callback_arity=arity,
							is_throw=is_throw,
							expected_type_hint=param_ty,
						)
						expr.args[idx] = cb_call
						cb_ty = type_expr(cb_call, expected_type=param_ty, used_as_value=False)
						alt_arg_types[idx] = param_ty if cb_ty == ctx.unknown_ty else cb_ty
					elif isinstance(arg, H.HCall):
						alt_arg_types[idx] = param_ty
				if ctx.args_match_params([match_recv_ty] + alt_arg_types, param_type_ids):
					arg_types = alt_arg_types
				elif (assumed := _assume_caused_args_match(ctx, expr.args, arg_types, param_type_ids[1:])) is not None and ctx.args_match_params([match_recv_ty] + assumed, param_type_ids):
					return _method_failed()
				else:
					diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
					return _method_failed()
			coerced_params = ctx.coerce_args_for_params([match_recv_ty] + arg_types, param_type_ids)
			ret_id = ret_id or ctx.unknown_ty
			target_fn_id = cand.fn_id
			can_throw = True
			if cand.fn_id is not None and ctx.signatures_by_id is not None:
				fn_sig = ctx.signatures_by_id.get(cand.fn_id)
				if fn_sig is not None:
					if fn_sig.declared_can_throw is not None:
						can_throw = bool(fn_sig.declared_can_throw)
					upgrade_boundary = False
					if getattr(fn_sig, "is_pub", False) and fn_sig.declared_can_throw is False:
						pass  # Option B: no boundary wrapper upgrade
			call_target = CallTarget.direct(target_fn_id)
			_cand_terminal = bool(getattr(fn_sig, "declared_terminal_throws", False)) if fn_sig is not None else bool(getattr(cand, "declared_terminal_throws", False))
			info = _call_info_target(list(coerced_params), ret_id, can_throw, call_target, declared_terminal_throws=_cand_terminal)
			expr.arg_type_ids = list(arg_types)
			receiver_autoborrow = None
			if needs_autoborrow:
				receiver_autoborrow = SelfMode.SELF_BY_REF_MUT if wants_mut_ref else SelfMode.SELF_BY_REF
			if ctx.record_instantiation is not None and target_fn_id is not None:
				impl_args = tuple(
					receiver_args
					or receiver_inst_args
					or (list(getattr(impl_subst, "args", []) or []) if impl_subst is not None else [])
				)
				if not impl_args and recv_ty is not None:
					recv_inst = ctx.type_table.get_struct_instance(ctx.unwrap_ref_type(recv_ty))
					if recv_inst is not None:
						impl_args = tuple(recv_inst.type_args)
					else:
						recv_vinst = ctx.type_table.get_variant_instance(ctx.unwrap_ref_type(recv_ty))
						if recv_vinst is not None:
							impl_args = tuple(recv_vinst.type_args)
				if not impl_args and param_type_ids:
					recv_inst = ctx.type_table.get_struct_instance(ctx.unwrap_ref_type(param_type_ids[0]))
					if recv_inst is not None:
						impl_args = tuple(recv_inst.type_args)
					else:
						recv_vinst = ctx.type_table.get_variant_instance(ctx.unwrap_ref_type(param_type_ids[0]))
						if recv_vinst is not None:
							impl_args = tuple(recv_vinst.type_args)
				fn_args = tuple(inst_subst_args or [])
				if (impl_args or fn_args) and not any(ctx.type_table.has_typevar(t) for t in list(impl_args) + list(fn_args)):
					csid = getattr(expr, "callsite_id", None)
					if drift_debug.enabled("instantiate") and target_fn_id is not None and "or_throw" in target_fn_id.name:
						try:
							import sys
							print(f"[debug] inst {target_fn_id} impl_args={impl_args} fn_args={fn_args}", file=sys.stderr)
						except Exception:
							pass
					ctx.record_instantiation(callsite_id=csid, target_fn_id=target_fn_id, impl_args=impl_args, fn_args=fn_args)
			return MethodCallResult(ret_id, info, MethodResolution(decl=cand, receiver_autoborrow=receiver_autoborrow, result_type=ret_id))

	diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
	return MethodCallResult(ctx.unknown_ty, None)


def _require_unknown_defer(ctx: MethodResolverContext, *, arg_types: list[TypeId], receiver_args: list[TypeId] | None = None, type_arg_ids: list[TypeId] | None = None) -> bool:
	if receiver_args is not None and any(ctx.type_table.has_typevar(t) for t in receiver_args):
		return True
	if arg_types and any(ctx.type_table.has_typevar(t) for t in arg_types):
		return True
	if type_arg_ids and any(ctx.type_table.has_typevar(t) for t in type_arg_ids):
		return True
	return False


def _unresolved_qualifier_diag(ctx: MethodResolverContext, base_te: object, base_tid: TypeId | None, qm: object) -> object:
	"""The error for a call `Base::member(...)` whose base is neither a type with such a member nor a trait known here."""
	name = getattr(base_te, "name", None)
	module = getattr(base_te, "module_id", None) or getattr(base_te, "module_alias", None)
	base_loc = getattr(base_te, "loc", None)
	span = Span.from_loc(base_loc) if base_loc is not None else getattr(qm, "loc", None) or Span()
	kind = ctx.type_table.get(base_tid).kind if base_tid is not None else None
	if kind is TypeKind.TYPEVAR:
		return ctx.tc_diag(message=f"type parameter '{name}' cannot qualify a call: write `value.{qm.member}(...)` or `Trait::{qm.member}(value, ...)`", severity="error", span=span, code="E-QMEM-TYPE-PARAM")
	if kind not in (None, TypeKind.UNKNOWN, TypeKind.FORWARD_NOMINAL):
		return ctx.tc_diag(message=f"E-QMEM-NO-MEMBER: member '{qm.member}' not found on type '{name}'", severity="error", span=span)
	if module is None:
		visible = {mod for mod, mod_id in (ctx.module_ids_by_name or {}).items() if mod_id in (ctx.visible_modules or ())}
		declared_in = sorted({key.module for key in ctx.trait_index.traits_by_id if key.name == name and key.module in visible})
		if declared_in:
			notes = [f"module '{mod}' declares a trait '{name}'; an exported trait is named with `use trait {mod}.{name};` or as `{mod}.{name}::{qm.member}(...)`" for mod in declared_in]
			return ctx.tc_diag(message=f"trait '{name}' is not in scope in '{name}::{qm.member}'", severity="error", span=span, code="E-QMEM-TRAIT-NOT-IN-SCOPE", notes=notes)
		typed_in = sorted(mod for mod in visible if any(ctx.type_table.get_nominal(kind=k, module_id=mod, name=name) is not None for k in (TypeKind.STRUCT, TypeKind.VARIANT, TypeKind.INTERFACE)) or ctx.type_table.lookup_type_alias(module_id=mod, name=name) is not None)
		type_notes = [f"module '{mod}' declares a type '{name}'; an import binds a module, not its types, and an exported type is named as `{mod}.{name}::{qm.member}(...)`" for mod in typed_in]
	else:
		type_notes = []
	spelled = f"{module}.{name}" if module is not None else name
	return ctx.tc_diag(message=f"unknown type or trait '{spelled}' in '{spelled}::{qm.member}'", severity="error", span=span, code="E-QMEM-UNKNOWN-BASE", notes=type_notes)


def resolve_qualified_member_ufcs(ctx: MethodResolverContext, expr: object, qm: object, *, expected_type: TypeId | None, type_arg_ids: list[TypeId] | None, call_type_args_span: Span | None, call_origin: str | None, recv_arg_type: TypeId | None, arg_type_ids: list[TypeId] | None) -> MethodCallResult | None:
	diagnostics = ctx.diagnostics
	_tc_diag = ctx.tc_diag
	base_te = getattr(qm, "base_type_expr", None)
	if base_te is None:
		return None
	trait_index = ctx.trait_index
	if trait_index is None:
		return None
	trait_key = trait_key_from_expr(base_te, default_module=ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages)
	if drift_debug.enabled("call_resolve") and getattr(qm, "member", None) in ("build", "hash", "finish", "eq"):
		try:
			scope_traits = list(ctx.traits_in_scope()) if ctx.traits_in_scope is not None else []
		except Exception:
			scope_traits = []
		print(
			f"[call_resolve] ufcs member={qm.member} base_mod={getattr(base_te, 'module_id', None)} base_alias={getattr(base_te, 'module_alias', None)} trait_key={trait_key} traits_in_scope={scope_traits}",
			file=sys.stderr,
		)
	if trait_key not in trait_index.traits_by_id:
		for _k in trait_index.traits_by_id:
			if getattr(_k, "module", None) == getattr(trait_key, "module", None) and getattr(_k, "name", None) == getattr(trait_key, "name", None):
				trait_key = _k
				break
	base_mod = getattr(base_te, "module_id", None) or getattr(base_te, "module_alias", None)
	base_name = getattr(base_te, "name", None)
	if call_origin in ("for_iter", "for_next") and getattr(expr, "args", None) and recv_arg_type is not None and ctx.unwrap_ref_type(recv_arg_type) == ctx.unknown_ty:
		_iter_src = expr.args[0].subject if isinstance(expr.args[0], (H.HBorrow, H.HMove)) else expr.args[0]
		if ctx.expr_unknown_is_caused is not None and ctx.expr_unknown_is_caused(_iter_src):
			_mark_unknown_cause(ctx, expr, "caused-iterable")
			return MethodCallResult(ctx.unknown_ty, None)
	if base_mod == "std.iter" and base_name == "Iterable" and qm.member == "iter" and ctx.signatures_by_id is not None and recv_arg_type is not None:
		recv_ty = recv_arg_type
		effective_recv_ty = recv_ty
		recv_def = ctx.type_table.get(recv_ty)
		receiver_args = None
		if recv_def.kind is TypeKind.REF and recv_def.param_types:
			inner = recv_def.param_types[0]
			inner_def = ctx.type_table.get(inner)
			# `for` desugaring passes a shared borrow by default. If the source value
			# is already a reference (for example `&Array<T>`), this yields `&&Array<T>`.
			# Nested-ref receivers are handled by the normal method-call path so it can
			# apply receiver coercions (e.g. implicit single deref `&&T -> &T`).
			if inner_def.kind is TypeKind.REF and inner_def.param_types:
				receiver_args = None
			elif inner_def.kind is TypeKind.ARRAY and inner_def.param_types:
				receiver_args = list(inner_def.param_types)
		elif recv_def.kind is TypeKind.ARRAY and recv_def.param_types:
			receiver_args = list(recv_def.param_types)
		if receiver_args is not None:
			array_base_id = ctx.type_table.array_base_id()
			for fn_id, sig in ctx.signatures_by_id.items():
				if not getattr(sig, "is_method", False):
					continue
				if (sig.method_name or sig.name) != qm.member:
					continue
				impl_tid = sig.impl_target_type_id
				if impl_tid is None:
					continue
				impl_def = ctx.type_table.get(impl_tid)
				if impl_def.kind is TypeKind.REF and impl_def.param_types:
					impl_tid = impl_def.param_types[0]
					impl_def = ctx.type_table.get(impl_tid)
				if impl_def.kind is TypeKind.ARRAY:
					impl_tid = array_base_id
				if impl_tid != array_base_id:
					continue
				if sig.param_type_ids is None or sig.return_type_id is None:
					continue
				param_type_ids = list(sig.param_type_ids)
				ret_id = sig.return_type_id
				impl_args = list(getattr(sig, "impl_target_type_args", None) or [])
				impl_type_params = list(getattr(sig, "impl_type_params", None) or [])
				impl_subst = None
				if impl_args and impl_type_params:
					impl_subst = ctx.match_impl_type_args(template_args=impl_args, recv_args=list(receiver_args), impl_type_params=impl_type_params)
				if impl_subst is not None:
					param_type_ids = [apply_subst(p, impl_subst, ctx.type_table) for p in param_type_ids]
					ret_id = apply_subst(ret_id, impl_subst, ctx.type_table)
				if not param_type_ids or param_type_ids[0] != effective_recv_ty:
					continue
				can_throw = True
				if sig.declared_can_throw is not None:
					can_throw = bool(sig.declared_can_throw)
				info = CallInfo(target=CallTarget.direct(fn_id), sig=CallSig(param_types=tuple(param_type_ids), user_ret_type=ret_id, can_throw=can_throw, declared_terminal_throws=bool(getattr(sig, "declared_terminal_throws", False))))
				if ctx.record_instantiation is not None and receiver_args is not None:
					impl_args = tuple(receiver_args)
					if impl_args and not any(ctx.type_table.has_typevar(t) for t in impl_args):
						csid = getattr(expr, "callsite_id", None)
						ctx.record_instantiation(callsite_id=csid, target_fn_id=fn_id, impl_args=impl_args, fn_args=tuple())
				return MethodCallResult(ret_id, info)
	base_args = list(getattr(base_te, "args", []) or [])
	if base_args and type_arg_ids is None:
		if call_type_args_span is None:
			first_loc = getattr(base_args[0], "loc", None)
			if first_loc is not None:
				call_type_args_span = Span.from_loc(first_loc)
		type_arg_ids = [
			resolve_opaque_type(a, ctx.type_table, module_id=base_mod or ctx.current_module_name, type_params=ctx.type_param_map)
			for a in base_args
		]
	if trait_key not in trait_index.traits_by_id:
		if call_origin == "for_iter" and base_mod == "std.iter" and base_name == "Iterable" and qm.member == "iter":
			diagnostics.append(_tc_diag(message="type is not iterable", code="E-NOT-ITERABLE", severity="error", span=getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		if call_origin == "for_next" and base_mod == "std.iter" and base_name == "SinglePassIterator" and qm.member == "next":
			diagnostics.append(_tc_diag(message="iter() result is not an iterator", code="E-ITER-RESULT-NOT-ITERATOR", severity="error", span=getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		base_tid = None
		try:
			base_tid = resolve_opaque_type(base_te, ctx.type_table, module_id=base_mod or ctx.current_module_name, type_params=ctx.type_param_map, allow_generic_base=True)
		except Exception:
			base_tid = None
		if base_tid is not None and ctx.type_table.get(base_tid).kind is TypeKind.INTERFACE:
			diagnostics.append(
				_tc_diag(
					message="UFCS interface dispatch is not supported yet; call through an interface value",
					severity="error",
					span=getattr(expr, "loc", Span()),
				)
			)
			return MethodCallResult(ctx.unknown_ty, None)
		# A variant names a constructor: its resolver has reported what is wrong, or an argument whose error is known is the reason.
		if base_tid is None or ctx.type_table.get(base_tid).kind is not TypeKind.VARIANT:
			diagnostics.append(_unresolved_qualifier_diag(ctx, base_te, base_tid, qm))
			_mark_unknown_cause(ctx, expr, "qualifier-unresolved")
			expr._defer_probe_hard_error = True  # diagnosed; an enclosing call does not type it again
		return MethodCallResult(ctx.unknown_ty, None)
	if not getattr(expr, "args", None):
		diagnostics.append(_tc_diag(message="UFCS call requires a receiver argument", severity="error", span=getattr(expr, "loc", Span())))
		return MethodCallResult(ctx.unknown_ty, None)
	trait_def = trait_index.traits_by_id.get(trait_key)
	if trait_def is None or not list(getattr(trait_def, "methods", []) or []):
		world = ctx.global_trait_world or ctx.visible_trait_world
		if world is not None:
			trait_def = world.traits.get(trait_key)
	trait_method_declared_nothrow: bool | None = None
	method_sig = None
	if trait_def is not None:
		for method in getattr(trait_def, "methods", []) or []:
			if getattr(method, "name", None) == qm.member:
				method_sig = method
				trait_method_declared_nothrow = bool(getattr(method, "declared_nothrow", False))
				break
	trait_type_params = list(getattr(trait_def, "type_params", []) or []) if trait_def is not None else []
	if method_sig is not None and (not trait_type_params or type_arg_ids):
		recv_ty = recv_arg_type if recv_arg_type is not None else _type_user_receiver(ctx.type_expr, expr.args[0])
		recv_nominal = ctx.unwrap_ref_type(recv_ty)
		# A type parameter, or a receiver whose error is already reported: no impl to look for, the trait's signature is what is known.
		receiver_source = expr.args[0].subject if isinstance(expr.args[0], (H.HBorrow, H.HMove)) else expr.args[0]
		receiver_is_abstract = ctx.type_table.get(recv_nominal).kind is TypeKind.TYPEVAR or _is_caused_unknown(ctx, receiver_source, recv_nominal)
		if trait_type_params and type_arg_ids and not receiver_is_abstract:
			world = ctx.global_trait_world or ctx.visible_trait_world
			if world is not None:
				subject_key = ctx.normalize_type_key(
					type_key_from_typeid(ctx.type_table, recv_nominal),
				)
				trait_args = tuple(
					ctx.normalize_type_key(type_key_from_typeid(ctx.type_table, tid))
					for tid in type_arg_ids
				)
				env = TraitEnv(
					assumed_true=set(),
					assumed_false=set(),
					default_module=trait_key.module or ctx.current_module_name,
					default_package=ctx.default_package,
					module_packages=ctx.module_packages,
					type_table=ctx.type_table,
				)
				obl = Obligation(
					subject=subject_key,
					trait=trait_key,
					trait_args=trait_args,
					origin=ObligationOrigin(kind=ObligationOriginKind.METHOD_CALL, label="trait call", span=getattr(expr, "loc", None)),
					span=getattr(expr, "loc", None),
				)
				if prove_obligation(world, env, obl) is not None:
					diagnostics.append(
						_tc_diag(
							message=f"no implementation for trait '{ctx.trait_label(trait_key)}' on receiver {ctx.label_typeid(recv_ty)}",
							severity="error",
							span=getattr(expr, "loc", Span()),
						)
					)
					return MethodCallResult(ctx.unknown_ty, None)
		local_type_param_map: dict[str, TypeId] = {"Self": recv_nominal}
		if trait_type_params:
			if not type_arg_ids or len(type_arg_ids) != len(trait_type_params):
				diagnostics.append(_tc_diag(message="type argument count mismatch for trait call", severity="error", span=getattr(expr, "loc", Span())))
				return MethodCallResult(ctx.unknown_ty, None)
			for idx, name in enumerate(trait_type_params):
				local_type_param_map[name] = type_arg_ids[idx]
		if receiver_is_abstract:
			param_type_ids: list[TypeId] = []
			for param in list(getattr(method_sig, "params", []) or []):
				if param.type_expr is None:
					if param.name == "self":
						param_type_ids.append(recv_nominal)
						continue
					diagnostics.append(_tc_diag(message="method parameter type missing", severity="error", span=getattr(expr, "loc", Span())))
					return MethodCallResult(ctx.unknown_ty, None)
				param_type_ids.append(resolve_opaque_type(param.type_expr, ctx.type_table, module_id=trait_key.module or ctx.current_module_name, type_params=local_type_param_map))
			ret_id = resolve_opaque_type(method_sig.return_type, ctx.type_table, module_id=trait_key.module or ctx.current_module_name, type_params=local_type_param_map)
			if recv_nominal == ctx.unknown_ty:
				_mark_unknown_cause(ctx, expr, "caused-receiver-method")
				return MethodCallResult(ret_id, None)
			call_target = CallTarget.trait(trait_key, qm.member)
			call_can_throw = not bool(getattr(method_sig, "declared_nothrow", False))
			if trait_method_declared_nothrow is not None:
				call_can_throw = not trait_method_declared_nothrow
			_call_terminal = bool(getattr(method_sig, "declared_terminal_throws", False))
			info = CallInfo(target=call_target, sig=CallSig(param_types=tuple(param_type_ids), user_ret_type=ret_id, can_throw=call_can_throw, declared_terminal_throws=_call_terminal))
			return MethodCallResult(ret_id, info)
		param_type_ids: list[TypeId] = []
		for param in list(getattr(method_sig, "params", []) or []):
			if param.type_expr is None:
				if param.name == "self":
					param_type_ids.append(recv_nominal)
					continue
				diagnostics.append(_tc_diag(message="method parameter type missing", severity="error", span=getattr(expr, "loc", Span())))
				return MethodCallResult(ctx.unknown_ty, None)
			param_type_ids.append(resolve_opaque_type(param.type_expr, ctx.type_table, module_id=trait_key.module or ctx.current_module_name, type_params=local_type_param_map))
		ret_id = resolve_opaque_type(method_sig.return_type, ctx.type_table, module_id=trait_key.module or ctx.current_module_name, type_params=local_type_param_map)
		receiver_base, receiver_args = ctx.struct_base_and_args(recv_nominal)
		if ctx.trait_impl_index is None:
			diagnostics.append(
				_tc_diag(
					message=f"no implementation for trait '{ctx.trait_label(trait_key)}' on receiver {ctx.label_typeid(recv_ty)}",
					severity="error",
					span=getattr(expr, "loc", Span()),
				)
			)
			return MethodCallResult(ctx.unknown_ty, None)
		candidates = list(ctx.trait_impl_index.get_candidates(trait_key, receiver_base, qm.member))
		if not candidates:
			diagnostics.append(
				_tc_diag(
					message=f"no implementation for trait '{ctx.trait_label(trait_key)}' on receiver {ctx.label_typeid(recv_ty)}",
					severity="error",
					span=getattr(expr, "loc", Span()),
				)
			)
			return MethodCallResult(ctx.unknown_ty, None)
		visible_candidates = [
			c for c in candidates
			if (ctx.current_module is not None and c.def_module_id == ctx.current_module) or c.is_pub
		]
		# As for a dot call: an instantiated body was checked as a template, and the loop protocol calls are not written by the user.
		cur_sig = ctx.signatures_by_id.get(ctx.current_fn_id) if ctx.signatures_by_id is not None else None
		private_type = None if getattr(cur_sig, "is_instantiation", False) or call_origin in ("for_iter", "for_next") else _enclosing_type_private_to(recv_nominal, ctx.type_table, current_module_name=ctx.current_module_name)
		if not visible_candidates or private_type is not None:
			diagnostics.append(
				_tc_diag(
					message=f"method '{qm.member}' exists but is not visible here",
					severity="error",
					span=getattr(expr, "loc", Span()),
					notes=[_private_type_note(private_type)] if private_type is not None else [],
				)
			)
			_mark_unknown_cause(ctx, expr, "method-unresolved")
			return MethodCallResult(ctx.unknown_ty, None)
		world = ctx.global_trait_world or ctx.visible_trait_world
		if world is None:
			diagnostics.append(_tc_diag(message="trait world missing (compiler bug)", severity="error", span=getattr(expr, "loc", Span())))
			return MethodCallResult(ctx.unknown_ty, None)
		env = TraitEnv(default_module=trait_key.module or ctx.current_module_name, default_package=ctx.default_package, module_packages=ctx.module_packages or {}, assumed_true=set(ctx.fn_require_assumed), type_table=ctx.type_table)
		for cand in visible_candidates:
			req_expr = getattr(cand, "require_expr", None)
			if req_expr is not None:
				subst: dict[object, object] = {}
				sig_local = ctx.signatures_by_id.get(cand.fn_id) if cand.fn_id is not None and ctx.signatures_by_id is not None else None
				impl_subst_req = None
				if sig_local and receiver_args is not None:
					impl_params = list(getattr(sig_local, "impl_type_params", []) or [])
					impl_args = list(getattr(sig_local, "impl_target_type_args", None) or [])
					if impl_args and impl_params:
						impl_subst_req = ctx.match_impl_type_args(template_args=impl_args, recv_args=list(receiver_args), impl_type_params=impl_params)
					if impl_subst_req is None and impl_params and len(impl_params) == len(receiver_args):
						impl_subst_req = Subst(owner=impl_params[0].id.owner, args=list(receiver_args))
				if impl_subst_req is not None:
					for idx, tp in enumerate(impl_params):
						if idx < len(impl_subst_req.args):
							if ctx.type_table.has_typevar(impl_subst_req.args[idx]):
								continue
							key = ctx.normalize_type_key(type_key_from_typeid(ctx.type_table, impl_subst_req.args[idx]))
							subst[tp.id] = key
							subst[tp.name] = key
				res = prove_expr(world, env, subst, req_expr)
				if res.status is not ProofStatus.PROVED:
					if res.status is ProofStatus.UNKNOWN:
						if _require_unknown_defer(ctx, arg_types=arg_type_ids or [], receiver_args=list(receiver_args) if receiver_args is not None else None):
							continue
					origin = ObligationOrigin(
						kind=ObligationOriginKind.CALLEE_REQUIRE,
						label=f"method '{qm.member}'",
						span=Span.from_loc(getattr(req_expr, "loc", None)),
					)
					failure = ctx.require_failure(req_expr=req_expr, subst=subst, origin=origin, span=getattr(expr, "loc", Span()), env=env, world=world, result=res)
					msg = ctx.format_failure_message(failure) if failure is not None else "requirement not satisfied"
					code = ctx.failure_code(failure) if failure is not None else None
					req_label = None
					if isinstance(req_expr, parser_ast.TraitIs):
						req_key = trait_key_from_expr(
							req_expr.trait,
							default_module=ctx.current_module_name,
							default_package=ctx.default_package,
							module_packages=ctx.module_packages,
						)
						req_label = ctx.trait_label(req_key)
					if req_label and req_label not in msg:
						msg = f"{msg}: expected {req_label}"
					diagnostics.append(_tc_diag(message=msg, severity="error", span=getattr(expr, "loc", Span()), code=code))
					return MethodCallResult(ctx.unknown_ty, None)
		target_fn_id = visible_candidates[0].fn_id
		call_target = CallTarget.direct(target_fn_id)
		call_can_throw = not bool(getattr(method_sig, "declared_nothrow", False))
		if trait_method_declared_nothrow is not None:
			call_can_throw = not trait_method_declared_nothrow
		elif target_fn_id is not None and ctx.signatures_by_id is not None:
			target_sig = ctx.signatures_by_id.get(target_fn_id)
			if target_sig is not None and target_sig.declared_can_throw is not None:
				call_can_throw = bool(target_sig.declared_can_throw)
		_trait_terminal = bool(getattr(method_sig, "declared_terminal_throws", False))
		info = CallInfo(target=call_target, sig=CallSig(param_types=tuple(param_type_ids), user_ret_type=ret_id, can_throw=call_can_throw, declared_terminal_throws=_trait_terminal))
		return MethodCallResult(ret_id, info)
	class _TmpMethodCall:
		def __init__(self, receiver: object, method_name: str, args: list[object], loc: Span, type_args: list[object] | None):
			self.receiver = receiver
			self.method_name = method_name
			self.args = args
			self.kwargs = []
			self.loc = loc
			self.type_args = type_args or []
			self.receiver_type_id = None
			self.arg_type_ids = None
	receiver_expr = expr.args[0]
	adjusted_recv_arg_type = recv_arg_type
	if call_origin == "for_iter" and recv_arg_type is not None:
		recv_def = ctx.type_table.get(recv_arg_type)
		if recv_def.kind is TypeKind.REF and recv_def.param_types:
			inner = recv_def.param_types[0]
			inner_def = ctx.type_table.get(inner)
			if inner_def.kind is TypeKind.REF:
				receiver_expr = H.HUnary(op=H.UnaryOp.DEREF, expr=receiver_expr)
				if ctx.alloc_node_id is not None:
					ctx.alloc_node_id(receiver_expr)
				expr.args[0] = receiver_expr
				adjusted_recv_arg_type = inner
	tmp_expr = _TmpMethodCall(receiver_expr, qm.member, list(expr.args[1:]), getattr(expr, "loc", Span()), getattr(expr, "type_args", None))
	tmp_expr.callsite_id = getattr(expr, "callsite_id", None)
	tmp_expr.origin = call_origin
	if adjusted_recv_arg_type is not None:
		tmp_expr.receiver_type_id = adjusted_recv_arg_type
	if arg_type_ids is not None:
		tmp_expr.arg_type_ids = list(arg_type_ids[1:])
	# for-in resolves strictly through the required trait (Iterable / SinglePassIterator):
	# a hard required_trait_key on the central resolver excludes inherent and
	# unrelated `iter`/`next` methods while preserving its compatibility checks,
	# requirements, ambiguity handling, generic substitution, auto-deref and the
	# selected declaration.  No custom candidate scan.
	_req_trait = trait_key if call_origin in ("for_iter", "for_next") else None
	tmp_ctx = _make_method_ctx(ctx, diagnostics=diagnostics, traits_in_scope=lambda: [trait_key], trait_key=trait_key, required_trait_key=_req_trait)
	if call_origin in ("for_iter", "for_next") and ctx.module_ids_by_name:
		tmp_ctx = replace(tmp_ctx, visible_modules=tuple(ctx.module_ids_by_name.values()))
	diag_len_before = len(diagnostics)
	method_res = resolve_method_call(tmp_ctx, tmp_expr, expected_type=expected_type)
	# Propagate any receiver rewrite the resolver made (auto-deref / ref->value)
	# back into the actual for-in call argument.
	if call_origin in ("for_iter", "for_next"):
		expr.args[0] = tmp_expr.receiver
	# Owned-temp move fallback: a non-Copy by-value Iterable cannot bind a shared
	# borrow.  If resolution failed and the source is the compiler-owned rvalue
	# temp, retry with it MOVED into iter() so the by-value impl matches (only the
	# marked temp is moved — never a user's bound local).
	if call_origin == "for_iter" and method_res.call_info is None:
		_a0 = expr.args[0]
		if isinstance(_a0, H.HBorrow) and getattr(_a0, "for_iter_owned_temp", False):
			_moved = H.HMove(subject=_a0.subject, loc=getattr(expr, "loc", None) or Span(), is_implicit=True)
			if ctx.alloc_node_id is not None:
				ctx.alloc_node_id(_moved)
			tmp_expr.receiver = _moved
			tmp_expr.receiver_type_id = None
			if len(diagnostics) > diag_len_before:
				del diagnostics[diag_len_before:]
			method_res = resolve_method_call(tmp_ctx, tmp_expr, expected_type=expected_type)
			expr.args[0] = tmp_expr.receiver
	# Concrete for-in calls require a DIRECT MIR target.  Retarget ONLY the call
	# target to the resolved concrete impl fn_id (keep the signature).  A MIR-bound
	# result with no concrete implementation is a resolver contract failure.
	if call_origin in ("for_iter", "for_next") and method_res.call_info is not None:
		_tgt = getattr(method_res.call_info, "target", None)
		if isinstance(_tgt, CallTarget) and _tgt.kind is CallTargetKind.TRAIT:
			_decl = getattr(method_res.resolution, "decl", None) if method_res.resolution is not None else None
			_fnid = getattr(_decl, "fn_id", None)
			if _fnid is None:
				raise AssertionError(f"for-in '{qm.member}' resolved to a trait method with no concrete impl fn_id (resolver contract failure)")
			method_res = MethodCallResult(method_res.return_type, replace(method_res.call_info, target=CallTarget.direct(_fnid)), method_res.resolution)
	if call_origin == "for_iter" and method_res.call_info is None:
		diagnostics.append(_tc_diag(message="type is not iterable", code="E-NOT-ITERABLE", severity="error", span=getattr(expr, "loc", Span())))
		return MethodCallResult(ctx.unknown_ty, None)
	if call_origin == "for_next" and method_res.call_info is None:
		diagnostics.append(_tc_diag(message="iter() result is not an iterator", code="E-ITER-RESULT-NOT-ITERATOR", severity="error", span=getattr(expr, "loc", Span())))
		return MethodCallResult(ctx.unknown_ty, None)
	if method_res.call_info is not None and call_origin in ("for_iter", "for_next"):
		def _receiver_inst_args(tid: TypeId) -> list[TypeId] | None:
			inst = ctx.type_table.get_struct_instance(tid)
			if inst is not None:
				return list(inst.type_args)
			vinst = ctx.type_table.get_variant_instance(tid)
			if vinst is not None:
				return list(vinst.type_args)
			td = ctx.type_table.get(tid)
			if td.kind is TypeKind.ARRAY and td.param_types:
				return list(td.param_types)
			return None
		target = getattr(method_res.call_info, "target", None)
		target_fn_id = target.symbol if isinstance(target, CallTarget) and target.kind is CallTargetKind.DIRECT else None
		if ctx.record_instantiation is not None and target_fn_id is not None:
			recv_ty = recv_arg_type if recv_arg_type is not None else _type_user_receiver(ctx.type_expr, expr.args[0])
			recv_nominal = ctx.unwrap_ref_type(recv_ty)
			receiver_args = _receiver_inst_args(recv_nominal)
			if receiver_args is None:
				_receiver_base, receiver_args = ctx.struct_base_and_args(recv_nominal)
			if receiver_args is not None:
				impl_args = tuple(receiver_args)
				if impl_args and not any(ctx.type_table.has_typevar(t) for t in impl_args):
					csid = getattr(expr, "callsite_id", None)
					ctx.record_instantiation(callsite_id=csid, target_fn_id=target_fn_id, impl_args=impl_args, fn_args=tuple())
	if method_res.call_info is not None:
		return method_res
	return method_res


def _is_std_core_module(mod_name: object | None, module_ids_by_name: dict[str, int] | None, visibility_provenance: dict[int, list[str]] | None) -> bool:
	if mod_name is None:
		return False
	if isinstance(mod_name, int):
		std_core_id = (module_ids_by_name or {}).get("std.core")
		return std_core_id is not None and mod_name == std_core_id
	if mod_name == "std.core":
		return True
	mod_id = (module_ids_by_name or {}).get(mod_name)
	if mod_id is None:
		return False
	std_core_id = (module_ids_by_name or {}).get("std.core")
	if std_core_id is not None and mod_id == std_core_id:
		return True
	chain = (visibility_provenance or {}).get(mod_id)
	if not chain:
		return False
	return "std.core" in chain or chain[-1] == "std.core"


# STRUCTURED outcome classification for the deferred-call probe: a failed
# probe is NEEDS_EXPECTED only when every new error diagnostic carries one
# of these codes — set at the emission sites, never inferred from message
# text.  UNDERDETERMINED = generic type parameters with no constraints (an
# expected type can supply them); EXPECTED-LITERAL = array/map literals
# whose element type an expected type would fix; E-CTOR-EXPECTED-TYPE =
# unqualified variant-ctor sugar, defined only under an expected type.
# Inference CONFLICTS are deliberately NOT here — conflicting constraints
# are a HARD error regardless of expected type.
_DEFER_NEEDS_EXPECTED_CODES = frozenset({
	"E-CTOR-EXPECTED-TYPE",
	"E-INFER-UNDERDETERMINED",
	"E-INFER-EXPECTED-LITERAL",
})


def _infer_failure_code(res: "InferResult") -> str | None:
	"""Structured code for an inference failure: UNDERDETERMINED (missing
	constraints — an expected type may supply them) vs CONFLICT (hard)."""
	err = getattr(res, "error", None)
	kind = getattr(err, "kind", None)
	if kind is InferErrorKind.CANNOT_INFER or err is None:
		return "E-INFER-UNDERDETERMINED"
	if kind is InferErrorKind.CONFLICT:
		return "E-INFER-CONFLICT"
	return None


# Fail-closed shape gate for the deferred-call probe: a subtree may be
# probed only when EVERY HIR node in it is of a kind whose typing writes
# exclusively through the FnCheckState-owned recorder tables, the allocator
# cells, and the probed subtree's own attributes.  Shapes that can create
# bindings or scopes (lambdas, match expressions, blocks, let/statements,
# try) — or any node kind not explicitly listed here, including future
# ones — are resolved live instead, never speculatively.  This is what makes the
# owner's table enumeration COMPLETE for probed shapes by construction.
_DEFER_PROBE_SAFE_NODES = (
	H.HCall, H.HInvoke, H.HMethodCall, H.HVar, H.HQualifiedMember,
	H.HBorrow, H.HMove, H.HCopy, H.HField, H.HIndex, H.HUnary, H.HBinary,
	H.HCast, H.HTernary, H.HKwArg, H.HSelfRef, H.HFnPtrConst,
	H.HLiteralBool, H.HLiteralFloat, H.HLiteralInt, H.HLiteralString,
	H.HLiteralUint, H.HLiteralUint64,
	H.HPlaceExpr, H.HPlaceField, H.HPlaceIndex, H.HPlaceDeref, H.HPlaceProj,
	H.HTypeApp, H.HTypeNameRef, H.HFString, H.HFStringHole,
	H.HMapLiteral, H.HMapEntry, H.HArrayLiteral, H.HUnsafeExpr,
)

class PendingLambdaBarrier(BaseException):
	"""Private structured transaction-barrier signal (NOT a diagnostic).

	Raised by the pending-lambda owner (`type_checker.PendingLambdaOwner`)
	when a mutating pending-lambda operation — stamp/type/pop/rebind or
	global spec publication — would run while a `CheckerStateTxn` probe is
	open.  Pending resolution mutates state OUTSIDE the transaction owner
	(the stored HLambda elsewhere in the function body, frame binding
	dicts, the checker-global `_lambda_fn_specs` registry), so a rollback
	would leak it; the barrier forces the probe to give up BEFORE any such
	mutation.

	Handling contract (probe machinery below): the probe that catches it
	rolls back; a NESTED probe re-raises so the signal reaches the
	OUTERMOST active probe, which alone resolves the call live, with no
	transaction open — no `rollbacks_exception` increment.
	Derives from BaseException deliberately so broad `except Exception`
	guards in typing code cannot swallow it.
	"""


# Probe frequency / outcome counters (perf + behavior measurement; read by
# tools and the corpus timing harness — cheap unconditional increments).
# Barrier counters are split so corpus deltas stay interpretable:
#   deferrals_pending_barrier — OUTERMOST probes ended by the
#     pending-lambda barrier (one per affected candidate; the live
#     resolution follows);
#   pending_barrier_nested — inner-probe plumbing re-raises only (never a
#     user-visible outcome by itself).
_DEFER_PROBE_STATS = {
	"probes": 0,
	"commits_complete": 0,
	"commits_hard_error": 0,
	"rollbacks_needs_expected": 0,
	"rollbacks_exception": 0,
	"deferrals_pending_barrier": 0,
	"pending_barrier_nested": 0,
	"gated_shape": 0,
	"legacy_no_txn": 0,
}


def _consume_pending_barrier(txn: object) -> bool:
	"""One probe's `PendingLambdaBarrier` handling (the production catch
	path delegates here so the branch is directly testable).

	Rolls the transaction back and returns True when the caller is the
	OUTERMOST probe and must resolve the call live, outside any
	transaction (counted `deferrals_pending_barrier`), or
	False when the caller must RE-RAISE: either a NESTED probe (counted
	`pending_barrier_nested`) or — FAIL CLOSED — a transaction object
	that does not implement `rollback_report_outer()`, in which case the
	plain rollback runs and NO counter moves (the barrier propagates
	rather than being silently converted on a guessed depth).  The
	nested/outermost decision itself is owned by the transaction layer
	(`CheckerStateTxn.rollback_report_outer`), never inferred here from
	private fields.
	"""
	_rb_report = getattr(txn, "rollback_report_outer", None)
	if _rb_report is None:
		txn.rollback()
		return False
	if _rb_report():
		_DEFER_PROBE_STATS["pending_barrier_nested"] += 1
		return False
	_DEFER_PROBE_STATS["deferrals_pending_barrier"] += 1
	return True


def _defer_probe_shape_safe(expr: object) -> bool:
	# Uses the CANONICAL HIR recognition predicate (`default_should_descend`
	# — any H.HNode plus any dataclass from a recognized HIR module,
	# including stage1.closures capture metadata) as the ONLY filter, so
	# EVERY canonically recognized but unapproved HIR shape is rejected —
	# including non-dataclass HNode subclasses, which an is_dataclass
	# prefilter would silently accept.
	for node in iter_hir_walk(expr):
		if not default_should_descend(node):
			continue
		if not isinstance(node, _DEFER_PROBE_SAFE_NODES):
			return False
	return True


def resolve_call_expr(
	ctx: CallResolverContext,
	expr: object,
	expected_type: TypeId | None,
	*,
	record_expr: Callable[[object, TypeId], TypeId],
	record_call_info: Callable[[object, list[TypeId], TypeId, bool, CallTarget], None],
	record_invoke_call_info: Callable[[object, list[TypeId], TypeId, bool], None],
) -> TypeId:
	_arg_names = getattr(expr, "ctor_arg_names", None)
	if _arg_names and not expr.kwargs and len(_arg_names) == len(expr.args):
		# A constructor typed before (`_set_ctor_args`): resolve the names again.
		expr.kwargs = [H.HKwArg(name=_name, value=_value, loc=_best_effort_span(_value)) for _name, _value in zip(_arg_names, expr.args)]
		expr.args = []
	diagnostics = ctx.diagnostics
	_tc_diag = ctx.tc_diag
	type_expr = ctx.type_expr
	_optional_variant_type = ctx.optional_variant_type
	_unwrap_ref_type = ctx.unwrap_ref_type
	_struct_base_and_args = ctx.struct_base_and_args
	_receiver_place = ctx.receiver_place
	_receiver_can_mut_borrow = ctx.receiver_can_mut_borrow
	_receiver_compat = ctx.receiver_compat
	_receiver_preference = ctx.receiver_preference
	_args_match_params = ctx.args_match_params
	_coerce_args_for_params = ctx.coerce_args_for_params
	_can_ref_to_value_coerce = ctx.can_ref_to_value_coerce
	_infer_receiver_arg_type = ctx.infer_receiver_arg_type
	_instantiate_sig_with_subst = ctx.instantiate_sig_with_subst
	_apply_autoborrow_args = ctx.apply_autoborrow_args
	_label_typeid = ctx.label_typeid
	_trait_label = ctx.trait_label
	_require_for_fn = ctx.require_for_fn
	_extract_conjunctive_facts = ctx.extract_conjunctive_facts
	_subject_name = ctx.subject_name
	_normalize_type_key = ctx.normalize_type_key
	_collect_trait_subjects = ctx.collect_trait_subjects
	_require_failure = ctx.require_failure
	_format_failure_message = ctx.format_failure_message
	_failure_code = ctx.failure_code
	_pick_best_failure = ctx.pick_best_failure
	_param_scope_map = ctx.param_scope_map
	_candidate_key_for_decl = ctx.candidate_key_for_decl
	_visibility_note = ctx.visibility_note
	_intrinsic_method_fn_id = ctx.intrinsic_method_fn_id
	_instantiate_sig = ctx.instantiate_sig
	_self_mode_from_sig = ctx.self_mode_from_sig
	_match_impl_type_args = ctx.match_impl_type_args
	_fixed_width_allowed = ctx.fixed_width_allowed
	_reject_zst_array = ctx.reject_zst_array
	_pretty_type_name = ctx.pretty_type_name
	_format_ctor_signature_list = ctx.format_ctor_signature_list
	_enforce_struct_requires = ctx.enforce_struct_requires
	_ensure_field_visible = ctx.ensure_field_visible
	_visible_modules_for_free_call = ctx.visible_modules_for_free_call
	_infer = ctx.infer
	_format_infer_failure = ctx.format_infer_failure
	_lambda_can_throw = ctx.lambda_can_throw
	module_ids_by_name = ctx.module_ids_by_name
	visibility_provenance = ctx.visibility_provenance
	current_module_name = ctx.current_module_name
	current_module = ctx.current_module
	_debug_stderr = sys.stderr
	type_param_map = ctx.type_param_map
	# Cycle guard (see `_has_owner_typevar`): `param_types` is cyclic
	# for self-referential structs; revisits return False.
	def _contains_foreign_typevar(ty: TypeId, allowed: set[TypeParamId], _seen: set | None = None) -> bool:
		if _seen is None:
			_seen = set()
		if ty in _seen:
			return False
		_seen.add(ty)
		td = ctx.type_table.get(ty)
		if td.kind is TypeKind.TYPEVAR:
			return td.type_param_id not in allowed
		if td.kind is TypeKind.STRUCT:
			inst = ctx.type_table.get_struct_instance(ty)
			if inst is not None:
				return any(_contains_foreign_typevar(arg, allowed, _seen) for arg in inst.type_args)
		if td.kind is TypeKind.VARIANT:
			inst = ctx.type_table.get_variant_instance(ty)
			if inst is not None:
				return any(_contains_foreign_typevar(arg, allowed, _seen) for arg in inst.type_args)
		if td.kind is TypeKind.INTERFACE:
			inst = ctx.type_table.get_interface_instance(ty)
			if inst is not None:
				return any(_contains_foreign_typevar(arg, allowed, _seen) for arg in inst.type_args)
		for child in td.param_types:
			if _contains_foreign_typevar(child, allowed, _seen):
				return True
		return False
	allowed_type_params = set(type_param_map.values()) if isinstance(type_param_map, dict) else set()
	if expected_type is not None and _contains_foreign_typevar(expected_type, allowed_type_params):
		expected_type = None
	intent = CallIntent(expected_return=expected_type)
	default_package = ctx.default_package
	module_packages = ctx.module_packages
	type_param_names = ctx.type_param_names
	fn_id = ctx.current_fn_id
	signatures_by_id = ctx.signatures_by_id
	callable_registry = ctx.callable_registry
	trait_index = ctx.trait_index
	trait_impl_index = ctx.trait_impl_index
	impl_index = ctx.impl_index
	visible_modules = ctx.visible_modules
	visible_trait_world = ctx.visible_trait_world
	global_trait_world = ctx.global_trait_world
	trait_scope_by_module = ctx.trait_scope_by_module
	require_env_local = ctx.require_env_local
	fn_require_assumed = ctx.fn_require_assumed
	_traits_in_scope = ctx.traits_in_scope
	debug_call_resolve = drift_debug.enabled("call_resolve")

	def _debug_call_resolve(msg: str) -> None:
		if not debug_call_resolve:
			return
		print(f"[call_resolve_debug] {msg}", file=_debug_stderr)

	def _debug_if_target_call() -> None:
		if not debug_call_resolve:
			return
		fn_obj = getattr(expr, "fn", None)
		if fn_obj is None:
			return
		fn_name = getattr(fn_obj, "name", None)
		if fn_name not in ("throw_iterator_invalidated", "Next"):
			return
		base_te = getattr(fn_obj, "base_type_expr", None)
		base_mod = getattr(base_te, "module_id", None) if base_te is not None else None
		if fn_name == "Next" and base_te is not None and base_mod != "std.err":
			return
		if fn_name == "throw_iterator_invalidated" and getattr(fn_obj, "module_id", None) != "std.err":
			return
		_debug_call_resolve(
			f"fn={fn_name} base_mod={base_mod} fn_mod={getattr(fn_obj, 'module_id', None)} "
			f"current_module={current_module_name} visible_modules={visible_modules} "
			f"module_ids_by_name_has={('std.err' in module_ids_by_name)}"
		)

	def _propagate_arg_expected_types(intent: CallIntent, arg_types: list[TypeId | None], *, keep_unknown: bool = False) -> None:
		# An argument that is still untyped counts as having the expected type,
		# unless `keep_unknown` asks to see it.
		if not getattr(expr, "args", None):
			return
		expected_args = list(intent.arg_expected_types or [])
		if not expected_args:
			return
		for idx, arg in enumerate(expr.args):
			if idx >= len(expected_args):
				break
			if not isinstance(arg, (H.HCall, getattr(H, "HInvoke", ()), H.HMapLiteral, H.HArrayLiteral)):
				continue
			if getattr(arg, "_defer_probe_hard_error", False):
				# HARD_ERROR probe outcome: the argument's real diagnostics
				# are already committed; retrying with an expected type
				# would only duplicate them.
				continue
			exp_ty = expected_args[idx]
			if ctx.type_table.has_typevar(exp_ty):
				continue
			arg.defer_infer_diag = False
			if idx < len(arg_types):
				arg_types[idx] = _type_user_arg(type_expr, arg, exp_ty)
				arg.force_inferred_type = exp_ty
				if not keep_unknown and (arg_types[idx] is None or arg_types[idx] == ctx.unknown_ty):
					arg_types[idx] = exp_ty
			else:
				ty = _type_user_arg(type_expr, arg, exp_ty)
				arg.force_inferred_type = exp_ty
	def _ref_param_info(param_ty: TypeId) -> tuple[bool, TypeId] | None:
		pdef = ctx.type_table.get(param_ty)
		if pdef.kind is not TypeKind.REF or not pdef.param_types:
			return None
		return bool(pdef.ref_mut), pdef.param_types[0]

	def _can_borrow_coerce(
		params: list[TypeId],
		arg_types: list[TypeId],
	) -> bool:
		world = global_trait_world or visible_trait_world
		if world is None:
			return False
		env = TraitEnv(
			default_module=current_module_name,
			default_package=default_package,
			module_packages=module_packages or {},
			assumed_true=set(fn_require_assumed),
			type_table=ctx.type_table,
		)
		saw_ref_mismatch = False
		for param_ty, arg_ty in zip(params, arg_types):
			if arg_ty is None:
				return False
			ref_info = _ref_param_info(param_ty)
			if ref_info is None:
				if arg_ty != param_ty:
					return False
				continue
			ref_mut, inner = ref_info
			if arg_ty == param_ty or arg_ty == inner:
				continue
			saw_ref_mismatch = True
			trait_name = "BorrowMut" if ref_mut else "Borrow"
			trait_key = trait_key_from_expr(
				parser_ast.TypeExpr(name=trait_name, module_id="std.core"),
				default_module=current_module_name,
				default_package=default_package,
				module_packages=module_packages,
			)
			subject_key = type_key_from_typeid(ctx.type_table, arg_ty)
			inner_key = type_key_from_typeid(ctx.type_table, inner)
			origin = ObligationOrigin(
				kind=ObligationOriginKind.CALLEE_REQUIRE,
				label=f"borrow coercion for '{trait_name}'",
				span=getattr(expr, "loc", Span()),
			)
			obligation = Obligation(
				subject=subject_key,
				trait=trait_key,
				origin=origin,
				trait_args=(inner_key,),
				span=getattr(expr, "loc", Span()),
			)
			failure = prove_obligation(world, env, obligation)
			if failure is not None:
				return False
		return saw_ref_mismatch

	def _type_expr_from_key(key: TypeKey) -> parser_ast.TypeExpr:
		return parser_ast.TypeExpr(
			name=key.name,
			args=[_type_expr_from_key(a) for a in key.args],
			module_id=key.module,
		)

	def _apply_typekey_subst(
		key: TypeKey,
		subst: dict[str, TypeKey],
		type_params: set[str],
	) -> TypeKey:
		if key.name in type_params and key.name in subst:
			return subst[key.name]
		if not key.args:
			return key
		return TypeKey(
			package_id=key.package_id,
			module=key.module,
			name=key.name,
			args=tuple(_apply_typekey_subst(a, subst, type_params) for a in key.args),
		)

	def _match_typekey(
		template: TypeKey,
		actual: TypeKey,
		subst: dict[str, TypeKey],
		type_params: set[str],
	) -> bool:
		if template.name in type_params:
			prev = subst.get(template.name)
			if prev is None:
				subst[template.name] = actual
				return True
			return prev == actual
		if template.name != actual.name or template.module != actual.module or len(template.args) != len(actual.args):
			return False
		return all(_match_typekey(t, a, subst, type_params) for t, a in zip(template.args, actual.args))

	def _borrow_inner_type(
		arg_ty: TypeId,
		*,
		trait_key: TraitKey,
	) -> TypeId | None:
		world = global_trait_world or visible_trait_world
		if world is None:
			return None
		subject_key = type_key_from_typeid(ctx.type_table, arg_ty)
		impl_ids = world.impls_by_trait_target.get((trait_key, subject_key.head()), [])
		for impl_id in impl_ids:
			impl = world.impls[impl_id]
			type_params = set(impl.type_params or [])
			subst: dict[str, TypeKey] = {}
			if not _match_typekey(impl.target, subject_key, subst, type_params):
				continue
			if not impl.trait_args:
				continue
			inner_key = _apply_typekey_subst(impl.trait_args[0], subst, type_params)
			inner_expr = _type_expr_from_key(inner_key)
			try:
				return resolve_opaque_type(inner_expr, ctx.type_table, module_id=current_module_name)
			except Exception:
				return None
		return None

	def _borrow_infer_arg_types(
		params: list[TypeId],
		arg_types: list[TypeId],
	) -> list[TypeId]:
		if len(params) != len(arg_types):
			return list(arg_types)
		out = list(arg_types)
		for idx, (param_ty, arg_ty) in enumerate(zip(params, arg_types)):
			if arg_ty is None:
				continue
			ref_info = _ref_param_info(param_ty)
			if ref_info is None:
				continue
			ref_mut, inner = ref_info
			if arg_ty == param_ty or arg_ty == inner:
				continue
			# Plain parameter-directed auto-borrow beats the Borrow-trait
			# coercion for typevar-bearing `&X<T>`/`&T` formals — but ONLY
			# when the borrowed view can actually unify, i.e. the formal's
			# inner is a bare typevar (`&T` binds T:=arg) or the arg's head
			# constructor matches the inner's (`&mut MutexGuard<T>` with a
			# MutexGuard<Counter> arg). A head MISMATCH (`&Mutex<T>` with an
			# Arc<Mutex<Counter>> arg) must keep the Borrow-trait rewrite:
			# wrapping the raw arg would pin the conflict it's meant to fix.
			# Borrow-trait rewriting also stays for concrete-inner formals
			# (`&T` with T concrete, arg Arc<T> etc.).
			if ctx.type_table.has_typevar(inner) and ctx.type_table.get(arg_ty).kind is not TypeKind.REF:
				_inner_def = ctx.type_table.get(inner)
				_head_ok = _inner_def.kind is TypeKind.TYPEVAR
				if not _head_ok and _inner_def.kind is ctx.type_table.get(arg_ty).kind:
					if _inner_def.kind is TypeKind.STRUCT:
						_ii = ctx.type_table.get_struct_instance(inner)
						_ai = ctx.type_table.get_struct_instance(arg_ty)
						_head_ok = (
							_ii is not None and _ai is not None and _ii.base_id == _ai.base_id
						) or (_ii is None and _ai is None and _inner_def.name == ctx.type_table.get(arg_ty).name)
					elif _inner_def.kind is TypeKind.VARIANT:
						_iv = ctx.type_table.get_variant_instance(inner) if hasattr(ctx.type_table, "get_variant_instance") else None
						_av = ctx.type_table.get_variant_instance(arg_ty) if hasattr(ctx.type_table, "get_variant_instance") else None
						_head_ok = (
							_iv is not None and _av is not None and _iv.base_id == _av.base_id
						) or (_iv is None and _av is None and _inner_def.name == ctx.type_table.get(arg_ty).name)
					else:
						# ARRAY/FUNCTION/etc.: same kind is head-compatible.
						_head_ok = True
				if _head_ok:
					out[idx] = ctx.type_table.ensure_ref_mut(arg_ty) if ref_mut else ctx.type_table.ensure_ref(arg_ty)
					continue
			trait_name = "BorrowMut" if ref_mut else "Borrow"
			trait_key = trait_key_from_expr(
				parser_ast.TypeExpr(name=trait_name, module_id="std.core"),
				default_module=current_module_name,
				default_package=default_package,
				module_packages=module_packages,
			)
			inner_ty = _borrow_inner_type(arg_ty, trait_key=trait_key)
			if inner_ty is None:
				continue
			out[idx] = ctx.type_table.ensure_ref_mut(inner_ty) if ref_mut else ctx.type_table.ensure_ref(inner_ty)
		return out

	if hasattr(H, "HTypeApp") and isinstance(expr.fn, getattr(H, "HTypeApp")):
		type_app = expr.fn
		if getattr(expr, "type_args", None):
			diagnostics.append(_tc_diag(message="E-TYPEARGS-DUP: duplicate type arguments on call", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		expr.type_args = list(type_app.type_args or [])
		expr.fn = type_app.fn
	if isinstance(expr.fn, H.HLambda):
		# Real user-value arguments defer ownership-use accounting to autoborrow
		# (`_type_user_arg`); HLambda args stay plain type_expr (callback probes).
		arg_types = [
			type_expr(a) if isinstance(a, H.HLambda) else _type_user_arg(type_expr, a)
			for a in expr.args
		]
		for idx, arg in enumerate(expr.args):
			if isinstance(arg, H.HLambda):
				ty = arg_types[idx]
				if ty is None or ty == ctx.unknown_ty:
					arg_types[idx] = type_expr(arg)
		for idx, arg in enumerate(expr.args):
			if isinstance(arg, H.HLambda):
				ty = arg_types[idx]
				if ty is None or ty == ctx.unknown_ty:
					arg_types[idx] = type_expr(arg)
		kw_pairs = list(getattr(expr, "kwargs", []) or [])
		if getattr(expr, "type_args", None):
			diagnostics.append(_tc_diag(message="type arguments are not supported on lambda calls; apply them on the named function", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		if kw_pairs:
			diagnostics.append(_tc_diag(message="keyword arguments are not supported on lambda calls in v1", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		# Expected param types: the lambda's own DECLARATIONS win over
		# arg-derived types (a bare place arg at a declared `&`/`&mut`
		# param would otherwise force a value-typed expectation and fail
		# lambda typing before auto-borrow can run — W5).
		fn_params = []
		_lam_decl_params = list(getattr(expr.fn, "params", []) or [])
		for _pi, _at in enumerate(arg_types):
			_decl_ty = None
			if _pi < len(_lam_decl_params):
				_dte = getattr(_lam_decl_params[_pi], "type", None)
				if _dte is not None:
					try:
						_decl_ty = resolve_opaque_type(_dte, ctx.type_table, module_id=current_module_name, type_params=type_param_map)
					except Exception:
						_decl_ty = None
			if _decl_ty is not None and _decl_ty != ctx.unknown_ty:
				fn_params.append(_decl_ty)
			else:
				fn_params.append(_at if _at is not None else ctx.unknown_ty)
		fn_ret = expected_type if expected_type is not None else ctx.unknown_ty
		callee_expected = ctx.type_table.ensure_function(fn_params, fn_ret, can_throw=True)
		expr.fn.allow_capture_invoke = True
		callee_ty = type_expr(expr.fn, expected_type=callee_expected)
		if callee_ty is None:
			return record_expr(expr, ctx.unknown_ty)
		callee_def = ctx.type_table.get(callee_ty)
		if callee_def.kind is not TypeKind.FUNCTION:
			if drift_debug.enabled("call"):
				try:
					print(f"[debug] call target not function (lambda-call) fn={expr.fn} module={current_module_name}", file=_debug_stderr)
				except Exception:
					pass
			diagnostics.append(_tc_diag(message="call target is not a function value", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		fn_sig_params = list(callee_def.param_types[:-1]) if callee_def.param_types else []
		fn_sig_ret = callee_def.param_types[-1] if callee_def.param_types else ctx.unknown_ty
		if len(fn_sig_params) != len(arg_types):
			diagnostics.append(_tc_diag(message=f"function value expects {len(fn_sig_params)} arguments, got {len(arg_types)}", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, fn_sig_ret)
		# W5: immediately-invoked lambdas — the lambda literal's param
		# declarations ARE the template (no typevars possible), so every
		# REF param is syntactically declared; same W0 engine as direct
		# calls (bare place auto-borrows; source-written borrow rejected).
		_lam_decl = list(getattr(expr.fn, "params", []) or [])
		_lam_names = [getattr(_p, "name", None) for _p in _lam_decl]
		if len(_lam_names) != len(fn_sig_params):
			_lam_names = None
		_lam_mask = build_declared_ref_mask(
			[getattr(_p, "type", None) for _p in _lam_decl] if len(_lam_decl) == len(fn_sig_params) else None,
			list(fn_sig_params),
			ctx.type_table,
			param_names=_lam_names,
		)
		updated_types, _had_ab_err = ctx.apply_autoborrow_args(
			expr.args,
			arg_types,
			list(fn_sig_params),
			span=getattr(expr, "loc", Span()),
			declared_ref_mask=_lam_mask,
			# Every reference parameter of a lambda is declared, whatever its name.
			declared_ref_slots=[True] * len(fn_sig_params),
			param_names=_lam_names,
			synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
		)
		arg_types = list(updated_types)
		if _had_ab_err:
			return record_expr(expr, fn_sig_ret)
		for arg, want, have in zip(expr.args, fn_sig_params, arg_types):
			if have is not None and want != have and not _is_caused_unknown(ctx, arg, have):
				diagnostics.append(_tc_diag(message=(f"function value argument type mismatch (have {ctx.type_table.get(have).name}, expected {ctx.type_table.get(want).name})"), severity="error", span=getattr(expr, "loc", Span())))
		call_can_throw = callee_def.can_throw()
		if getattr(expr.fn, "can_throw_effective", None) is not None:
			call_can_throw = bool(expr.fn.can_throw_effective)
		record_call_info(expr, param_types=fn_sig_params, return_type=fn_sig_ret, can_throw=call_can_throw, target=CallTarget.indirect(expr.fn.node_id))
		return record_expr(expr, fn_sig_ret)
	if isinstance(expr.fn, H.HField) and isinstance(expr.fn.subject, H.HVar) and (expr.fn.subject.binding_id is None or expr.fn.subject.module_id is not None):
		_module_id = expr.fn.subject.module_id or expr.fn.subject.name
		expr.fn = H.HVar(name=expr.fn.name, binding_id=None, module_id=_module_id)
	if getattr(expr, "type_args", None) and not (isinstance(expr.fn, H.HVar) or (hasattr(H, "HQualifiedMember") and isinstance(expr.fn, getattr(H, "HQualifiedMember")))):
		diagnostics.append(_tc_diag(message="E-TYPEARGS-NOT-ALLOWED: type arguments are only supported on named call targets", severity="error", span=getattr(expr, "loc", Span())))
		return record_expr(expr, ctx.unknown_ty)
	def _is_std_mem_module(mod_name: str | None) -> bool:
		if mod_name is None:
			return False
		if isinstance(mod_name, int):
			std_mem_id = module_ids_by_name.get("std.mem")
			return std_mem_id is not None and mod_name == std_mem_id
		if mod_name == "std.mem":
			return True
		mod_id = module_ids_by_name.get(mod_name)
		if mod_id is None:
			return False
		std_mem_id = module_ids_by_name.get("std.mem")
		if std_mem_id is not None and mod_id == std_mem_id:
			return True
		chain = visibility_provenance.get(mod_id)
		if not chain:
			return False
		return "std.mem" in chain or chain[-1] == "std.mem"
	def _rawbuffer_elem_type(tid: TypeId | None) -> TypeId | None:
		if tid is None:
			return None
		td = ctx.type_table.get(tid)
		if td.kind is TypeKind.REF:
			inner = td.param_types[0] if td.param_types else None
			if inner is None:
				return None
			tid = inner
		base_id, args = ctx.struct_base_and_args(tid)
		if base_id is None:
			return None
		base_td = ctx.type_table.get(base_id)
		if base_td.kind is not TypeKind.STRUCT or base_td.module_id != "std.mem" or base_td.name != "RawBuffer":
			return None
		return args[0] if args else None
	def _raw_ptr_elem_type(tid: TypeId | None, table: object) -> TypeId | None:
		if tid is None:
			return None
		td = table.get(tid)
		if td.kind is not TypeKind.RAW_PTR or not td.param_types:
			return None
		return td.param_types[0]
	def _mut_ref_inner(tid: TypeId | None) -> TypeId | None:
		if tid is None:
			return None
		td = ctx.type_table.get(tid)
		if td.kind is TypeKind.REF and td.ref_mut and td.param_types:
			return td.param_types[0]
		return None
	def _ref_inner(tid: TypeId | None) -> TypeId | None:
		if tid is None:
			return None
		td = ctx.type_table.get(tid)
		if td.kind is TypeKind.REF and not td.ref_mut and td.param_types:
			return td.param_types[0]
		return None
	def _maybe_uninit_inner(tid: TypeId | None) -> TypeId | None:
		if tid is None:
			return None
		td = ctx.type_table.get(tid)
		if td.kind is not TypeKind.REF or not td.param_types:
			return None
		inner = td.param_types[0]
		inner_td = ctx.type_table.get(inner)
		if inner_td.kind is not TypeKind.STRUCT or inner_td.name != "MaybeUninit" or inner_td.module_id != "std.mem":
			return None
		inst = ctx.type_table.get_struct_instance(inner)
		if inst is not None and inst.type_args:
			return inst.type_args[0]
		if inner_td.param_types:
			return inner_td.param_types[0]
		return None
	def _borrowed_place(arg: H.HExpr) -> H.HPlaceExpr | None:
		if isinstance(arg, H.HBorrow) and arg.is_mut:
			return place_expr_from_lvalue_expr(arg.subject)
		if isinstance(arg, H.HPlaceExpr):
			return arg
		return None
	def _canonical_tid(tid: TypeId | TypeParamId | None) -> TypeId | None:
		if tid is None:
			return None
		if isinstance(tid, TypeParamId):
			tp_name = ctx.type_param_names.get(tid) if ctx.type_param_names else None
			return ctx.type_table.ensure_typevar(tid, name=tp_name)
		return tid

	def _intrinsic_kind_for_decl(decl: CallableDecl, sig: object | None) -> IntrinsicKind | None:
		if sig is None or not getattr(sig, "is_intrinsic", False):
			return None
		return getattr(sig, "intrinsic_kind", None)

	if isinstance(expr.fn, H.HVar) and _is_std_mem_module(expr.fn.module_id) and expr.fn.name in ("alloc_uninit", "dealloc", "rawbuffer_ptr", "rawbuffer_cap", "rawbuffer_from_parts", "rawbuffer_empty", "ptr_at_ref", "ptr_at_mut", "write", "read", "ptr_from_ref", "ptr_from_ref_mut", "ptr_offset", "ptr_read", "ptr_write", "ptr_is_null", "replace", "swap", "maybe_uninit", "maybe_write", "maybe_assume_init_ref", "maybe_assume_init_mut", "maybe_assume_init_read"):
		rawbuffer_allowed = bool(ctx.allow_rawbuffer)
		if call_kwargs_issues(expr.fn.name, getattr(expr, "kwargs", None)):
			first_kw = (getattr(expr, "kwargs", []) or [None])[0]
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} does not support keyword arguments", severity="error", span=getattr(first_kw, "loc", getattr(expr, "loc", Span()))))
			return record_expr(expr, ctx.unknown_ty)
		if expr.fn.name in ("alloc_uninit", "dealloc", "ptr_at_ref", "ptr_at_mut", "write", "read", "ptr_from_ref", "ptr_from_ref_mut", "ptr_offset", "ptr_read", "ptr_write", "ptr_is_null", "maybe_uninit", "maybe_write", "maybe_assume_init_ref", "maybe_assume_init_mut", "maybe_assume_init_read"):
			rawbuffer_only = expr.fn.name in ("alloc_uninit", "dealloc", "ptr_at_ref", "ptr_at_mut", "write", "read")
			if not check_unsafe_call(allow_unsafe=ctx.allow_unsafe, allow_unsafe_without_block=ctx.allow_unsafe_without_block, unsafe_context=ctx.unsafe_context, trusted_module=rawbuffer_allowed, rawbuffer_only=rawbuffer_only, diagnostics=diagnostics, tc_diag=_tc_diag, span=getattr(expr, "loc", Span())):
				return record_expr(expr, ctx.unknown_ty)
		call_type_args = getattr(expr, "type_args", None) or []
		type_arg_ids = [resolve_opaque_type(t, ctx.type_table, module_id=current_module_name, type_params=type_param_map) for t in call_type_args]
		arg_types_local = [_type_user_arg(type_expr, a) for a in expr.args]
		# W3: parameter-directed borrowing on the std.mem strict-typed path.
		# The intrinsic formals below are syntactically declared `&`/`&mut`
		# in stdlib/std/mem/mem.drift; pre-normalize BEFORE the per-intrinsic
		# ad-hoc checks so (a) bare places auto-borrow (and the downstream
		# element-type inference that leans on ref-typed args keeps working)
		# and (b) source-written borrows get the W0 policy (redundant /
		# mut-rvalue-binding rejection). `swap`'s legacy structural
		# `&mut`-node requirement is retired by the same normalization
		# (type-based, 0.31.81 `replace` precedent).
		_MEM_REF_FORMAL_MODES: dict[str, tuple[str | None, ...]] = {
			"replace": ("mut", None),
			"swap": ("mut", "mut"),
			"write": ("mut", None, None),
			"read": ("mut", None),
			"ptr_at_ref": ("shared", None),
			"ptr_at_mut": ("mut", None),
			"rawbuffer_ptr": ("shared",),
			"rawbuffer_cap": ("shared",),
			"capacity": ("shared",),
			"ptr_from_ref": ("shared",),
			"ptr_from_ref_mut": ("mut",),
			"maybe_write": ("mut", None),
			"maybe_assume_init_ref": ("shared",),
			"maybe_assume_init_mut": ("mut",),
			"maybe_assume_init_read": ("mut",),
		}
		_mem_modes = _MEM_REF_FORMAL_MODES.get(expr.fn.name)
		if _mem_modes and len(expr.args) == len(_mem_modes):
			_synth_params: list[TypeId] = []
			_mem_mask: list[bool] = []
			for _mi, _mode in enumerate(_mem_modes):
				_at = arg_types_local[_mi]
				if _mode is None or _at is None:
					_synth_params.append(_at if _at is not None else ctx.unknown_ty)
					_mem_mask.append(False)
					continue
				_atd = ctx.type_table.get(_at)
				_inner = _atd.param_types[0] if (_atd.kind is TypeKind.REF and _atd.param_types) else _at
				_synth_params.append(
					ctx.type_table.ensure_ref_mut(_inner) if _mode == "mut" else ctx.type_table.ensure_ref(_inner)
				)
				_mem_mask.append(True)
			_updated, _had_mem_ab_err = ctx.apply_autoborrow_args(
				expr.args,
				arg_types_local,
				_synth_params,
				span=getattr(expr, "loc", Span()),
				declared_ref_mask=_mem_mask,
				synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
			)
			arg_types_local = list(_updated)
			if _had_mem_ab_err:
				return record_expr(expr, ctx.unknown_ty)
		ret_ty: TypeId | None = None
		param_types: list[TypeId] = []
		intrinsic_kind: IntrinsicKind | None = None
		if expr.fn.name == "alloc_uninit":
			if len(type_arg_ids) != 1:
				diagnostics.append(_tc_diag(message="E-RAWBUFFER-TYPEARGS: alloc_uninit<T> requires exactly one type argument", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			t_elem = type_arg_ids[0]
			rawbuf_tid = ctx.type_table.ensure_named("RawBuffer", module_id="std.mem")
			rawbuf_inst = ctx.type_table.ensure_struct_template(rawbuf_tid, [t_elem]) if ctx.type_table.has_typevar(t_elem) else ctx.type_table.ensure_struct_instantiated(rawbuf_tid, [t_elem])
			param_types = [ctx.int_ty]
			ret_ty = rawbuf_inst
			intrinsic_kind = IntrinsicKind.RAW_ALLOC
		elif expr.fn.name == "rawbuffer_empty":
			# `rawbuffer_empty<T>()` — drained-state sentinel.  No
			# args, one type arg.  Lowers to ConstructStruct with
			# null Ptr<Byte> + cap=0.  Pure compile-time constant
			# emit; no runtime symbol.  See the project memory entry
			# `project_typebox_owning_extraction.md` for the design.
			if len(expr.args) != 0:
				diagnostics.append(_tc_diag(message="rawbuffer_empty expects no arguments", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			if len(type_arg_ids) != 1:
				diagnostics.append(_tc_diag(message="rawbuffer_empty<T> requires exactly one type argument", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			t_elem = _canonical_tid(type_arg_ids[0])
			rawbuf_tid = ctx.type_table.ensure_named("RawBuffer", module_id="std.mem")
			rawbuf_inst = ctx.type_table.ensure_struct_template(rawbuf_tid, [t_elem]) if ctx.type_table.has_typevar(t_elem) else ctx.type_table.ensure_struct_instantiated(rawbuf_tid, [t_elem])
			param_types = []
			ret_ty = rawbuf_inst
			intrinsic_kind = IntrinsicKind.RAWBUFFER_EMPTY
		elif expr.fn.name in ("rawbuffer_ptr", "rawbuffer_cap", "rawbuffer_from_parts"):
			if expr.fn.name in ("rawbuffer_ptr", "rawbuffer_cap"):
				if len(expr.args) != 1:
					diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects one argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if len(type_arg_ids) > 1:
					diagnostics.append(_tc_diag(message=f"{expr.fn.name} accepts at most one type argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				t_elem = _rawbuffer_elem_type(arg_types_local[0])
				if t_elem is None and type_arg_ids:
					t_elem = type_arg_ids[0]
				t_elem = _canonical_tid(t_elem)
				if t_elem is None:
					diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects &RawBuffer<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				rawbuf_tid = ctx.type_table.ensure_named("RawBuffer", module_id="std.mem")
				rawbuf_inst = ctx.type_table.ensure_struct_template(rawbuf_tid, [t_elem]) if ctx.type_table.has_typevar(t_elem) else ctx.type_table.ensure_struct_instantiated(rawbuf_tid, [t_elem])
				param_types = [ctx.type_table.ensure_ref(rawbuf_inst)]
				if arg_types_local[0] is not None and arg_types_local[0] != param_types[0]:
					diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects &RawBuffer<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if expr.fn.name == "rawbuffer_ptr":
					ret_ty = ctx.type_table.new_ptr(ctx.byte_ty, module_id="std.mem")
					intrinsic_kind = IntrinsicKind.RAWBUFFER_PTR
				else:
					ret_ty = ctx.int_ty
					intrinsic_kind = IntrinsicKind.RAWBUFFER_CAP
			else:
				if len(expr.args) != 2:
					diagnostics.append(_tc_diag(message="rawbuffer_from_parts expects two arguments", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if len(type_arg_ids) != 1:
					diagnostics.append(_tc_diag(message="rawbuffer_from_parts<T> requires exactly one type argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				t_elem = _canonical_tid(type_arg_ids[0])
				rawbuf_tid = ctx.type_table.ensure_named("RawBuffer", module_id="std.mem")
				rawbuf_inst = ctx.type_table.ensure_struct_template(rawbuf_tid, [t_elem]) if ctx.type_table.has_typevar(t_elem) else ctx.type_table.ensure_struct_instantiated(rawbuf_tid, [t_elem])
				param_types = [ctx.type_table.new_ptr(ctx.byte_ty, module_id="std.mem"), ctx.int_ty]
				ret_ty = rawbuf_inst
				intrinsic_kind = IntrinsicKind.RAWBUFFER_FROM_PARTS
				if arg_types_local[0] is not None and arg_types_local[0] != param_types[0]:
					diagnostics.append(_tc_diag(message="rawbuffer_from_parts expects Ptr<Byte> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if arg_types_local[1] is not None and arg_types_local[1] != ctx.int_ty:
					diagnostics.append(_tc_diag(message="rawbuffer_from_parts expects Int as the second argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
		elif expr.fn.name in ("maybe_uninit", "maybe_write", "maybe_assume_init_ref", "maybe_assume_init_mut", "maybe_assume_init_read"):
			if len(type_arg_ids) > 1:
				diagnostics.append(_tc_diag(message=f"{expr.fn.name} accepts at most one type argument", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			t_elem = type_arg_ids[0] if type_arg_ids else None
			if expr.fn.name == "maybe_uninit":
				if len(expr.args) != 0:
					diagnostics.append(_tc_diag(message="maybe_uninit expects no arguments", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if t_elem is None:
					diagnostics.append(_tc_diag(message="maybe_uninit<T> requires a type argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				maybe_tid = ctx.type_table.ensure_named("MaybeUninit", module_id="std.mem")
				maybe_inst = ctx.type_table.ensure_struct_template(maybe_tid, [t_elem]) if ctx.type_table.has_typevar(t_elem) else ctx.type_table.ensure_struct_instantiated(maybe_tid, [t_elem])
				param_types = []
				ret_ty = maybe_inst
				intrinsic_kind = IntrinsicKind.MAYBE_UNINIT
			elif expr.fn.name == "maybe_write":
				if len(expr.args) != 2:
					diagnostics.append(_tc_diag(message="maybe_write expects two arguments", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if t_elem is None:
					t_elem = _maybe_uninit_inner(arg_types_local[0])
				if t_elem is None:
					diagnostics.append(_tc_diag(message="maybe_write expects &mut MaybeUninit<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				maybe_tid = ctx.type_table.ensure_named("MaybeUninit", module_id="std.mem")
				maybe_inst = ctx.type_table.ensure_struct_template(maybe_tid, [t_elem]) if ctx.type_table.has_typevar(t_elem) else ctx.type_table.ensure_struct_instantiated(maybe_tid, [t_elem])
				param_types = [ctx.type_table.ensure_ref_mut(maybe_inst), t_elem]
				if arg_types_local[0] is not None and arg_types_local[0] != param_types[0]:
					diagnostics.append(_tc_diag(message="maybe_write expects &mut MaybeUninit<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if arg_types_local[1] is not None and arg_types_local[1] != t_elem:
					diagnostics.append(_tc_diag(message="maybe_write value type does not match MaybeUninit<T>", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				ret_ty = ctx.type_table.ensure_ref_mut(t_elem)
				intrinsic_kind = IntrinsicKind.MAYBE_WRITE
			elif expr.fn.name in ("maybe_assume_init_ref", "maybe_assume_init_mut", "maybe_assume_init_read"):
				if len(expr.args) != 1:
					diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects one argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if t_elem is None:
					t_elem = _maybe_uninit_inner(arg_types_local[0])
				if t_elem is None:
					diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects a MaybeUninit<T> reference argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				maybe_tid = ctx.type_table.ensure_named("MaybeUninit", module_id="std.mem")
				maybe_inst = ctx.type_table.ensure_struct_template(maybe_tid, [t_elem]) if ctx.type_table.has_typevar(t_elem) else ctx.type_table.ensure_struct_instantiated(maybe_tid, [t_elem])
				if expr.fn.name == "maybe_assume_init_ref":
					param_types = [ctx.type_table.ensure_ref(maybe_inst)]
					ret_ty = ctx.type_table.ensure_ref(t_elem)
					intrinsic_kind = IntrinsicKind.MAYBE_ASSUME_INIT_REF
				elif expr.fn.name == "maybe_assume_init_mut":
					param_types = [ctx.type_table.ensure_ref_mut(maybe_inst)]
					ret_ty = ctx.type_table.ensure_ref_mut(t_elem)
					intrinsic_kind = IntrinsicKind.MAYBE_ASSUME_INIT_MUT
				else:
					param_types = [ctx.type_table.ensure_ref_mut(maybe_inst)]
					ret_ty = t_elem
					intrinsic_kind = IntrinsicKind.MAYBE_ASSUME_INIT_READ
				if arg_types_local[0] is not None and arg_types_local[0] != param_types[0]:
					diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects a MaybeUninit<T> reference argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
		elif expr.fn.name in ("dealloc", "ptr_at_ref", "ptr_at_mut", "write", "read", "ptr_from_ref", "ptr_from_ref_mut", "ptr_offset", "ptr_read", "ptr_write", "ptr_is_null", "replace", "swap"):
			if len(arg_types_local) < 1:
				diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects at least 1 argument", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			if expr.fn.name == "replace":
				mut_inner = _mut_ref_inner(arg_types_local[0])
				t_elem = _canonical_tid(type_arg_ids[0]) if type_arg_ids else _canonical_tid(mut_inner)
				if t_elem is None:
					diagnostics.append(_tc_diag(message="replace requires a concrete element type", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if len(arg_types_local) != 2:
					diagnostics.append(_tc_diag(message="replace expects two arguments", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if mut_inner is None:
					diagnostics.append(_tc_diag(message="replace expects &mut T as the first argument", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if arg_types_local[1] is not None and _canonical_tid(arg_types_local[1]) != _canonical_tid(t_elem):
					diagnostics.append(_tc_diag(message="cannot infer type arguments for 'replace': conflicting constraints", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				# The first-arg type-shape check above (line ~4668) is the
				# load-bearing correctness check: it rejects by-value T,
				# shared &T, and any other resolved type that isn't &mut T.
				# We additionally extract a place_expr for the inline-borrow
				# shape — used below to run a syntactic guardrail against
				# `*var` where `var: &T` (a shape the type system on the
				# arg alone can't disambiguate cleanly because it would
				# need to look "through" the HVar binding). When the arg
				# isn't a place form (HVar / HMethodCall / etc. resolving
				# to &mut T), place_expr is None — that is NOT a rejection
				# case, just a "no inline place to inspect". The named-ref
				# value is structurally indistinguishable from `&mut *x`
				# and is handled identically at lowering time.
				place_expr = _borrowed_place(expr.args[0])
				if place_expr is not None and any(isinstance(p, H.HPlaceDeref) for p in place_expr.projections) and isinstance(place_expr.base, H.HVar):
					base_ty = ctx.type_expr(place_expr.base, used_as_value=False)
					if base_ty is not None:
						base_def = ctx.type_table.get(base_ty)
						if base_def.kind is TypeKind.REF and not base_def.ref_mut:
							diagnostics.append(_tc_diag(message=f"cannot write through *{place_expr.base.name} unless {place_expr.base.name} is a mutable reference", severity="error", span=getattr(expr, "loc", Span())))
							return record_expr(expr, ctx.unknown_ty)
				param_types = [ctx.type_table.ensure_ref_mut(t_elem), t_elem]
				ret_ty = t_elem
				intrinsic_kind = IntrinsicKind.REPLACE
				record_call_info(expr, param_types=param_types, return_type=ret_ty, can_throw=False, target=CallTarget.intrinsic(intrinsic_kind))
				return record_expr(expr, ret_ty)
			if expr.fn.name == "swap":
				t_elem = _canonical_tid(type_arg_ids[0]) if type_arg_ids else _canonical_tid(_mut_ref_inner(arg_types_local[0]))
				if t_elem is None:
					diagnostics.append(_tc_diag(message="swap requires a concrete element type", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if len(arg_types_local) != 2:
					diagnostics.append(_tc_diag(message="swap expects two arguments", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if type_arg_ids and _canonical_tid(_mut_ref_inner(arg_types_local[0])) != _canonical_tid(t_elem):
					diagnostics.append(_tc_diag(message="cannot infer type arguments for 'swap': conflicting constraints", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if _mut_ref_inner(arg_types_local[0]) is None or _mut_ref_inner(arg_types_local[1]) is None:
					diagnostics.append(_tc_diag(message="swap expects &mut T arguments", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if _canonical_tid(_mut_ref_inner(arg_types_local[1])) != _canonical_tid(t_elem):
					diagnostics.append(_tc_diag(message="cannot infer type arguments for 'swap': conflicting constraints", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				left_place = _borrowed_place(expr.args[0])
				right_place = _borrowed_place(expr.args[1])
				if left_place is None or right_place is None:
					diagnostics.append(_tc_diag(message="swap expects &mut T arguments", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if left_place.base.binding_id == right_place.base.binding_id and left_place.projections == right_place.projections:
					diagnostics.append(_tc_diag(message="swap operands must be distinct non-overlapping places", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				if any(isinstance(p, H.HPlaceDeref) for p in left_place.projections) and isinstance(left_place.base, H.HVar):
					base_ty = ctx.type_expr(left_place.base, used_as_value=False)
					if base_ty is not None:
						base_def = ctx.type_table.get(base_ty)
						if base_def.kind is TypeKind.REF and not base_def.ref_mut:
							diagnostics.append(_tc_diag(message=f"cannot write through *{left_place.base.name} unless {left_place.base.name} is a mutable reference", severity="error", span=getattr(expr, "loc", Span())))
							return record_expr(expr, ctx.unknown_ty)
				if any(isinstance(p, H.HPlaceDeref) for p in right_place.projections) and isinstance(right_place.base, H.HVar):
					base_ty = ctx.type_expr(right_place.base, used_as_value=False)
					if base_ty is not None:
						base_def = ctx.type_table.get(base_ty)
						if base_def.kind is TypeKind.REF and not base_def.ref_mut:
							diagnostics.append(_tc_diag(message=f"cannot write through *{right_place.base.name} unless {right_place.base.name} is a mutable reference", severity="error", span=getattr(expr, "loc", Span())))
							return record_expr(expr, ctx.unknown_ty)
				param_types = [ctx.type_table.ensure_ref_mut(t_elem), ctx.type_table.ensure_ref_mut(t_elem)]
				ret_ty = ctx.void_ty
				intrinsic_kind = IntrinsicKind.SWAP
				record_call_info(expr, param_types=param_types, return_type=ret_ty, can_throw=False, target=CallTarget.intrinsic(intrinsic_kind))
				return record_expr(expr, ret_ty)
			if expr.fn.name in ("ptr_from_ref", "ptr_from_ref_mut", "ptr_offset", "ptr_read", "ptr_write", "ptr_is_null", "ptr_as_mut_ref"):
				t_elem = None
				if expr.fn.name in ("ptr_from_ref", "ptr_from_ref_mut"):
					if len(arg_types_local) != 1:
						diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects exactly one argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					t_elem = _ref_inner(arg_types_local[0]) if expr.fn.name == "ptr_from_ref" else _mut_ref_inner(arg_types_local[0])
					if t_elem is None:
						diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects a reference argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = [ctx.type_table.ensure_ref(t_elem)] if expr.fn.name == "ptr_from_ref" else [ctx.type_table.ensure_ref_mut(t_elem)]
					ret_ty = ctx.type_table.new_ptr(t_elem, module_id="std.mem")
					intrinsic_kind = IntrinsicKind.PTR_FROM_REF if expr.fn.name == "ptr_from_ref" else IntrinsicKind.PTR_FROM_REF_MUT
				elif expr.fn.name == "ptr_offset":
					if len(arg_types_local) != 2:
						diagnostics.append(_tc_diag(message="ptr_offset expects two arguments", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					t_elem = _raw_ptr_elem_type(arg_types_local[0], ctx.type_table)
					if t_elem is None:
						diagnostics.append(_tc_diag(message="ptr_offset expects Ptr<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = [ctx.type_table.new_ptr(t_elem, module_id="std.mem"), ctx.int_ty]
					ret_ty = ctx.type_table.new_ptr(t_elem, module_id="std.mem")
					intrinsic_kind = IntrinsicKind.PTR_OFFSET
				elif expr.fn.name == "ptr_read":
					if len(arg_types_local) != 1:
						diagnostics.append(_tc_diag(message="ptr_read expects exactly one argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					t_elem = _raw_ptr_elem_type(arg_types_local[0], ctx.type_table)
					if t_elem is None:
						diagnostics.append(_tc_diag(message="ptr_read expects Ptr<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = [ctx.type_table.new_ptr(t_elem, module_id="std.mem")]
					ret_ty = t_elem
					intrinsic_kind = IntrinsicKind.PTR_READ
				elif expr.fn.name == "ptr_write":
					t_elem = _raw_ptr_elem_type(arg_types_local[0], ctx.type_table)
					if t_elem is None:
						diagnostics.append(_tc_diag(message="ptr_write expects Ptr<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					if len(arg_types_local) != 2:
						diagnostics.append(_tc_diag(message="ptr_write expects two arguments", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					if arg_types_local[1] is not None and _canonical_tid(arg_types_local[1]) != _canonical_tid(t_elem):
						diagnostics.append(_tc_diag(message="ptr_write value type does not match Ptr<T>", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = [ctx.type_table.new_ptr(t_elem, module_id="std.mem"), t_elem]
					ret_ty = ctx.void_ty
					intrinsic_kind = IntrinsicKind.PTR_WRITE
				elif expr.fn.name == "ptr_is_null":
					if len(arg_types_local) != 1:
						diagnostics.append(_tc_diag(message="ptr_is_null expects exactly one argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					t_elem = _raw_ptr_elem_type(arg_types_local[0], ctx.type_table)
					if t_elem is None:
						diagnostics.append(_tc_diag(message="ptr_is_null expects Ptr<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = [ctx.type_table.new_ptr(t_elem, module_id="std.mem")]
					ret_ty = ctx.bool_ty
					intrinsic_kind = IntrinsicKind.PTR_IS_NULL
				elif expr.fn.name == "ptr_as_mut_ref":
					if len(arg_types_local) != 1:
						diagnostics.append(_tc_diag(message="ptr_as_mut_ref expects exactly one argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					t_elem = _raw_ptr_elem_type(arg_types_local[0], ctx.type_table)
					if t_elem is None:
						diagnostics.append(_tc_diag(message="ptr_as_mut_ref expects Ptr<T> as the first argument", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = [ctx.type_table.new_ptr(t_elem, module_id="std.mem")]
					ret_ty = ctx.type_table.ensure_ref_mut(t_elem)
					intrinsic_kind = IntrinsicKind.PTR_AS_MUT_REF
			else:
				t_elem = _rawbuffer_elem_type(arg_types_local[0])
				if t_elem is None and type_arg_ids:
					t_elem = type_arg_ids[0]
				t_elem = _canonical_tid(t_elem)
				if t_elem is None:
					diagnostics.append(_tc_diag(message=f"{expr.fn.name} requires RawBuffer<T> receiver", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
				rawbuf_tid = ctx.type_table.ensure_named("RawBuffer", module_id="std.mem")
				rawbuf_inst = ctx.type_table.ensure_struct_template(rawbuf_tid, [t_elem]) if ctx.type_table.has_typevar(t_elem) else ctx.type_table.ensure_struct_instantiated(rawbuf_tid, [t_elem])
				if expr.fn.name == "dealloc":
					param_types = [rawbuf_inst]
					ret_ty = ctx.void_ty
					intrinsic_kind = IntrinsicKind.RAW_DEALLOC
				elif expr.fn.name == "ptr_at_ref":
					param_types = [ctx.type_table.ensure_ref(rawbuf_inst), ctx.int_ty]
					ret_ty = ctx.type_table.ensure_ref(t_elem)
					intrinsic_kind = IntrinsicKind.RAW_PTR_AT_REF
				elif expr.fn.name == "ptr_at_mut":
					param_types = [ctx.type_table.ensure_ref_mut(rawbuf_inst), ctx.int_ty]
					ret_ty = ctx.type_table.ensure_ref_mut(t_elem)
					intrinsic_kind = IntrinsicKind.RAW_PTR_AT_MUT
				elif expr.fn.name == "write":
					if len(arg_types_local) != 3:
						diagnostics.append(_tc_diag(message="write expects three arguments", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = [ctx.type_table.ensure_ref_mut(rawbuf_inst), ctx.int_ty, t_elem]
					ret_ty = ctx.void_ty
					intrinsic_kind = IntrinsicKind.RAW_WRITE
					if arg_types_local[1] is not None and arg_types_local[1] != ctx.int_ty:
						diagnostics.append(_tc_diag(message="write expects Int as the index", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					if arg_types_local[2] is not None and _canonical_tid(arg_types_local[2]) != _canonical_tid(t_elem):
						# Allow value-type mismatch for generic MVP paths; field type checking is enforced at use-sites.
						return record_expr(expr, ret_ty)
				elif expr.fn.name == "read":
					if len(arg_types_local) != 2:
						diagnostics.append(_tc_diag(message="read expects two arguments", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = [ctx.type_table.ensure_ref_mut(rawbuf_inst), ctx.int_ty]
					ret_ty = t_elem
					intrinsic_kind = IntrinsicKind.RAW_READ
					if arg_types_local[1] is not None and arg_types_local[1] != ctx.int_ty:
						diagnostics.append(_tc_diag(message="read expects Int as the index", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
		if ret_ty is None:
			return record_expr(expr, ctx.unknown_ty)
		if intrinsic_kind is None:
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} intrinsic kind missing (checker bug)", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		record_call_info(expr, param_types=param_types, return_type=ret_ty, can_throw=False, target=CallTarget.intrinsic(intrinsic_kind))
		return record_expr(expr, ret_ty)

	if isinstance(expr.fn, H.HVar) and expr.fn.name in ("byte_length", "string_byte_at", "string_bytes_base", "string_eq", "string_concat"):
		if call_kwargs_issues(expr.fn.name, getattr(expr, "kwargs", None)):
			first_kw = (getattr(expr, "kwargs", []) or [None])[0]
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} does not support keyword arguments", severity="error", span=getattr(first_kw, "loc", getattr(expr, "loc", Span()))))
			return record_expr(expr, ctx.unknown_ty)
		if getattr(expr, "type_args", None):
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} does not accept type arguments", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		# String-builtin arguments are real user values (e.g. the &String receiver
		# of byte_length): defer ownership-use accounting to autoborrow.
		arg_types_local = [_type_user_arg(type_expr, a) for a in expr.args]
				# D2 (builtin formals count as declared): the ref-taking slots of
		# the string builtins run the same W0 engine — bare places
		# auto-borrow, source-written borrows are rejected as redundant.
		if expr.fn.name in ("byte_length", "string_byte_at", "string_bytes_base") and expr.args and arg_types_local and arg_types_local[0] is not None:
			# The DECLARED formal is fixed `&String` — never derived from the
			# actual (a wrong-typed explicit borrow is a type mismatch, not a
			# redundancy).
			_sb_params = [ctx.type_table.ensure_ref(ctx.string_ty)] + [
				(_t if _t is not None else ctx.unknown_ty) for _t in arg_types_local[1:]
			]
			_sb_mask = [True] + [False] * (len(expr.args) - 1)
			if len(_sb_params) == len(expr.args):
				_updated, _sb_err = ctx.apply_autoborrow_args(
					expr.args,
					arg_types_local,
					_sb_params,
					span=getattr(expr, "loc", Span()),
					declared_ref_mask=_sb_mask,
					synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
				)
				arg_types_local = list(_updated)
				if _sb_err:
					return record_expr(expr, ctx.unknown_ty)
		if expr.fn.name == "byte_length":
			if not (isinstance(current_module_name, str) and current_module_name.startswith("std.")):
				diagnostics.append(_tc_diag(message="global byte_length(...) is not exposed; use s.byte_length()", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			if len(arg_types_local) != 1:
				diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects 1 argument", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			arg_ty = arg_types_local[0]
			if arg_ty == ctx.string_ty:
				place_expr = place_expr_from_lvalue_expr(expr.args[0])
				if place_expr is None:
					expr.args[0] = H.HBorrow(subject=expr.args[0], is_mut=False, allow_rvalue=True)
				else:
					expr.args[0] = H.HBorrow(subject=place_expr, is_mut=False)
				param_types = [ctx.type_table.ensure_ref(ctx.string_ty)]
			else:
				param_types = [arg_ty] if arg_ty is not None else []
				if arg_ty is None:
					return record_expr(expr, ctx.unknown_ty)
				td = ctx.type_table.get(arg_ty)
				if td.kind is not TypeKind.REF or not td.param_types or td.param_types[0] != ctx.string_ty:
					diagnostics.append(_tc_diag(message=f"no matching overload for function '{expr.fn.name}' with args {_fmt_overload_args(ctx, arg_types_local)}", severity="error", span=getattr(expr, "loc", Span())))
					return record_expr(expr, ctx.unknown_ty)
			record_call_info(expr, param_types=param_types, return_type=ctx.int_ty, can_throw=False, target=CallTarget.intrinsic(IntrinsicKind.BYTE_LENGTH))
			return record_expr(expr, ctx.int_ty)
		if expr.fn.name == "string_byte_at":
			if len(arg_types_local) != 2:
				diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects 2 arguments", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			arg0_ty = arg_types_local[0]
			arg1_ty = arg_types_local[1]
			if arg0_ty == ctx.string_ty:
				place_expr = place_expr_from_lvalue_expr(expr.args[0])
				if place_expr is None:
					expr.args[0] = H.HBorrow(subject=expr.args[0], is_mut=False, allow_rvalue=True)
				else:
					expr.args[0] = H.HBorrow(subject=place_expr, is_mut=False)
				arg0_ty = ctx.type_table.ensure_ref(ctx.string_ty)
			if arg0_ty is None or arg1_ty is None:
				return record_expr(expr, ctx.unknown_ty)
			td0 = ctx.type_table.get(arg0_ty)
			if td0.kind is not TypeKind.REF or not td0.param_types or td0.param_types[0] != ctx.string_ty:
				diagnostics.append(_tc_diag(message=f"no matching overload for function '{expr.fn.name}' with args {_fmt_overload_args(ctx, arg_types_local)}", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			if arg1_ty != ctx.int_ty:
				diagnostics.append(_tc_diag(message=f"no matching overload for function '{expr.fn.name}' with args {_fmt_overload_args(ctx, arg_types_local)}", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			record_call_info(expr, param_types=[arg0_ty, arg1_ty], return_type=ctx.byte_ty, can_throw=False, target=CallTarget.intrinsic(IntrinsicKind.STRING_BYTE_AT))
			return record_expr(expr, ctx.byte_ty)
		if expr.fn.name == "string_bytes_base":
			# B5 §3.3: PRIVATE layout-authority intrinsic — a BORROWED
			# bytes-base pointer (storage + 16) with NO retain and no
			# stake materialization; the enclosing std.ffi helper holds
			# the String live for the pointer's valid window.  std.ffi-
			# internal only: the borrowed-window contract is carried by
			# the with_* wrappers, never exposed raw.
			if current_module_name != "std.ffi":
				diagnostics.append(_tc_diag(message="string_bytes_base is std.ffi-internal (use std.ffi.with_bytes)", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			if len(arg_types_local) != 1:
				diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects 1 argument", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			arg0_ty = arg_types_local[0]
			if arg0_ty == ctx.string_ty:
				place_expr = place_expr_from_lvalue_expr(expr.args[0])
				if place_expr is None:
					expr.args[0] = H.HBorrow(subject=expr.args[0], is_mut=False, allow_rvalue=True)
				else:
					expr.args[0] = H.HBorrow(subject=place_expr, is_mut=False)
				arg0_ty = ctx.type_table.ensure_ref(ctx.string_ty)
			if arg0_ty is None:
				return record_expr(expr, ctx.unknown_ty)
			td0 = ctx.type_table.get(arg0_ty)
			if td0.kind is not TypeKind.REF or not td0.param_types or td0.param_types[0] != ctx.string_ty:
				diagnostics.append(_tc_diag(message=f"no matching overload for function '{expr.fn.name}' with args {_fmt_overload_args(ctx, arg_types_local)}", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			_bytes_ret = ctx.type_table.new_ptr(ctx.byte_ty, module_id="std.mem")
			record_call_info(expr, param_types=[arg0_ty], return_type=_bytes_ret, can_throw=False, target=CallTarget.intrinsic(IntrinsicKind.STRING_BYTES_BASE))
			return record_expr(expr, _bytes_ret)
		if expr.fn.name in ("string_eq", "string_concat"):
			if len(arg_types_local) != 2:
				diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects 2 arguments", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			if arg_types_local[0] != ctx.string_ty or arg_types_local[1] != ctx.string_ty:
				diagnostics.append(_tc_diag(message=f"no matching overload for function '{expr.fn.name}' with args {_fmt_overload_args(ctx, arg_types_local)}", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
			ret_ty = ctx.string_ty if expr.fn.name == "string_concat" else ctx.bool_ty
			intrinsic = IntrinsicKind.STRING_CONCAT if expr.fn.name == "string_concat" else IntrinsicKind.STRING_EQ
			record_call_info(expr, param_types=[ctx.string_ty, ctx.string_ty], return_type=ret_ty, can_throw=False, target=CallTarget.intrinsic(intrinsic))
			return record_expr(expr, ret_ty)

	if isinstance(expr.fn, H.HVar) and _is_std_core_module(expr.fn.module_id, module_ids_by_name, visibility_provenance) and expr.fn.name in _CALLBACK_INTRINSIC_NAMES:
		if getattr(expr, "type_args", None):
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} does not accept type arguments", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		if call_kwargs_issues(expr.fn.name, getattr(expr, "kwargs", None)):
			first_kw = (getattr(expr, "kwargs", []) or [None])[0]
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} does not support keyword arguments", severity="error", span=getattr(first_kw, "loc", getattr(expr, "loc", Span()))))
			return record_expr(expr, ctx.unknown_ty)
		if len(expr.args) != 1:
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects exactly one argument", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		# Table-driven dispatch keyed on the central `_CALLBACK_KIND_BY_INTRINSIC`
		# table.  Adding a new arity is a one-line change in `_CALLBACK_ROWS`
		# at the top of this file plus an `IntrinsicKind` enum row.
		_kind = _CALLBACK_KIND_BY_INTRINSIC.get(expr.fn.name)
		if _kind is None:
			diagnostics.append(_tc_diag(message=f"unknown callback intrinsic '{expr.fn.name}' (compiler bug)", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		want_args, _is_throw_for_kind = _kind
		_iface_name = _CALLBACK_IFACE_BY_KIND[(want_args, _is_throw_for_kind)]
		cb_base = ctx.type_table.get_interface_base(module_id="std.core", name=_iface_name)
		intrinsic_kind = IntrinsicKind(expr.fn.name)
		expected_type_args = want_args + 1
		if cb_base is None:
			diagnostics.append(_tc_diag(message="callback interface type not found (compiler bug)", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		arg_expr = expr.args[0]
		arg_expected_type: TypeId | None = None
		if isinstance(arg_expr, H.HLambda):
			# Guard: reject user-written callback0(lambda_with_borrow).  Implicit
			# wraps (created by _wrap_explicit_capture_callbacks) skip this check;
			# escape enforcement for those is deferred to the borrow checker.
			if not getattr(expr, "_is_implicit_wrap", False):
				_ec = getattr(arg_expr, "explicit_captures", None) or []
				if any(getattr(c, "kind", None) in ("ref", "ref_mut") for c in _ec):
					diagnostics.append(_tc_diag(
						message="closures with borrowed captures are non-escaping in v0; only immediate invocation or proven non-retaining params are supported",
						severity="error",
						span=getattr(arg_expr, "loc", getattr(expr, "loc", Span())),
					))
					return record_expr(expr, ctx.unknown_ty)
			arg_expr.allow_capture_invoke = True
			arg_expr.capture_as_move = True
			is_throw = _is_callback_throw_intrinsic(expr.fn.name)
			if expected_type is None:
				hint = getattr(expr, "expected_type_hint", None)
				if hint is not None:
					expected_type = hint
			if expected_type is not None:
				inst = ctx.type_table.get_interface_instance(expected_type)
				if inst is None or inst.base_id != cb_base:
					hint = getattr(expr, "expected_type_hint", None)
					if hint is not None:
						expected_type = hint
						inst = ctx.type_table.get_interface_instance(expected_type)
				if inst is not None and inst.base_id == cb_base and len(inst.type_args) == expected_type_args:
					# Callback{N}<P1, ..., PN, R> — last type arg is the return,
					# the prefix is the param tuple.  Generic over arity via
					# `want_args = N`.
					param_types = list(inst.type_args[:want_args])
					ret_ty = inst.type_args[want_args]
					arg_expected_type = ctx.type_table.ensure_function(param_types, ret_ty, can_throw=is_throw)
			if arg_expected_type is None:
				fallback_params: list[TypeId] = []
				for p in arg_expr.params:
					if getattr(p, "type", None) is None:
						fallback_params.append(ctx.unknown_ty)
						continue
					try:
						fallback_params.append(resolve_opaque_type(p.type, ctx.type_table, module_id=current_module_name))
					except Exception:
						fallback_params.append(ctx.unknown_ty)
				if getattr(arg_expr, "ret_type", None) is not None:
					try:
						ret_ty = resolve_opaque_type(arg_expr.ret_type, ctx.type_table, module_id=current_module_name)
					except Exception:
						ret_ty = ctx.unknown_ty
				else:
					ret_ty = ctx.unknown_ty
				arg_expected_type = ctx.type_table.ensure_function(fallback_params, ret_ty, can_throw=is_throw)
				arg_expr.expected_fn_inferred = True
		if arg_expected_type is not None:
			arg_ty = _type_user_arg(type_expr, arg_expr, arg_expected_type)
		else:
			arg_ty = _type_user_arg(type_expr, arg_expr)
		if arg_ty is None:
			return record_expr(expr, ctx.unknown_ty)
		arg_def = ctx.type_table.get(arg_ty)
		if arg_def.kind is not TypeKind.FUNCTION:
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects a function value", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
			return record_expr(expr, ctx.unknown_ty)
		param_types = list(arg_def.param_types or [])
		if not param_types:
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects a function value", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
			return record_expr(expr, ctx.unknown_ty)
		ret_ty = param_types[-1]
		argc = len(param_types) - 1
		if argc != want_args:
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} expects a function with {want_args} argument(s)", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
			return record_expr(expr, ctx.unknown_ty)
		is_throw = _is_callback_throw_intrinsic(expr.fn.name)
		# Cross-module / cross-package exported nothrow named-fn
		# refs come in wrapped through `_ensure_ok_wrap_thunk` (see
		# `type_checker.py::_call_sig_for_fn_ref`).  The wrapped
		# TypeId reports `fn_throws=True` because the OK-wrap thunk
		# canonicalizes returns to `FnResult<T, Error>` for cross-
		# package ABI stability — correct for direct call sites
		# (`val fp = a.id; try fp(1) catch {…}`) but wrong for
		# `core.callback{N}(...)`, which wraps the function into an
		# `Fn{N}` interface impl (whose `call` method is itself
		# declared `nothrow`).
		#
		# The fn_ref + call_sig for a named-fn ref are recorded in
		# the side-table `fnptr_consts_by_node_id`; the actual
		# `HFnPtrConst` HIR replacement happens later in
		# `_apply_fnptr_consts`.  Rewrite the entry here to point
		# at the underlying impl with the declared (unwrapped)
		# signature — keeping the nothrow shape so the wrap
		# proceeds and HIR→MIR lowering emits `ConstructIface`
		# against the original function instead of the
		# `__thunk_ok_wrap` symbol (which codegen has no rule for).
		if not is_throw and arg_def.fn_throws:
			arg_nid = getattr(arg_expr, "node_id", None)
			entry = ctx.fnptr_consts_by_node_id.get(arg_nid) if arg_nid is not None else None
			if entry is not None:
				cur_fn_ref, _cur_call_sig = entry
				if cur_fn_ref.kind is FunctionRefKind.THUNK_OK_WRAP:
					spec = ctx.find_thunk_spec_by_id(cur_fn_ref.fn_id)
					if spec is not None:
						underlying_params = list(spec.param_types)
						underlying_ret = spec.return_type
						# `has_wrapper=True` resolves the fn-ref symbol
						# to `<base>__impl` — the bare-ABI body — which
						# is what `Fn{N}.call` expects.  `has_wrapper=
						# False` would resolve to bare `<base>`, i.e.
						# the public FnResult-returning boundary wrapper
						# emitted by `llvm_codegen.py:462-465` for every
						# exported entrypoint.  Mismatched ABIs at
						# Fn{N}.call's indirect site cause a runtime
						# SIGSEGV when the FnResult struct is misread as
						# a bare R (observed in the bookkeeper trace:
						# crash inside `__lambda_cb_dispatch_0_1` after
						# `task_middleware` returns through the wrong
						# symbol).
						new_fn_ref = FunctionRefId(
							fn_id=spec.target_fn_id,
							kind=FunctionRefKind.IMPL,
							has_wrapper=True,
						)
						new_call_sig = CallSig(
							param_types=tuple(underlying_params),
							user_ret_type=underlying_ret,
							can_throw=False,
						)
						ctx.fnptr_consts_by_node_id[arg_nid] = (new_fn_ref, new_call_sig)
						arg_ty = ctx.type_table.ensure_function(
							underlying_params,
							underlying_ret,
							can_throw=False,
						)
						arg_def = ctx.type_table.get(arg_ty)
						param_types = list(underlying_params) + [underlying_ret]
						ret_ty = underlying_ret
		if not is_throw and arg_def.fn_throws:
			diagnostics.append(_tc_diag(message=f"{expr.fn.name} requires a nothrow function", severity="error", span=getattr(expr.args[0], "loc", getattr(expr, "loc", Span()))))
			return record_expr(expr, ctx.unknown_ty)
		# Callback{N}<P1, ..., PN, R> — type args are the param tuple
		# followed by the return type.  Generic over arity via `want_args`.
		type_args = list(param_types[:want_args]) + [ret_ty]
		if any(ctx.type_table.has_typevar(t) for t in type_args):
			cb_ty = ctx.type_table.ensure_interface_template(cb_base, type_args)
		else:
			cb_ty = ctx.type_table.ensure_interface_instantiated(cb_base, type_args)
		if expected_type is not None:
			inst = ctx.type_table.get_interface_instance(expected_type)
			if inst is not None and inst.base_id == cb_base and len(inst.type_args) == expected_type_args:
				if not any(ctx.type_table.has_typevar(t) for t in inst.type_args):
					if list(inst.type_args) == list(type_args):
						cb_ty = expected_type
		record_call_info(expr, param_types=[arg_ty], return_type=cb_ty, can_throw=False, target=CallTarget.intrinsic(intrinsic_kind))
		return record_expr(expr, cb_ty)

	# NOTE: no `HCall(fn=HLambda)` handling here — the ONE live authority for
	# direct lambda calls is the branch earlier in this function (it types the
	# lambda with the call's expectation, extracts the function return, and
	# records CallInfo, returning on every path).  A historical duplicate
	# branch at this position was UNREACHABLE and was deleted (P1.3); pinned
	# by lang/tests/type_checker/test_lambda_callinfo_inference_boundary.py.

	def _set_ctor_args(ctor_res: object) -> None:
		"""Put the arguments of a resolved constructor in evaluation order.  The
		names of named arguments are kept: the call may be typed again, against a
		parameter, and has to find the same fields then."""
		if expr.kwargs:
			expr.ctor_arg_names = tuple(kw.name for kw in expr.kwargs)
		expr.args = list(ctor_res.ctor_args)
		expr.kwargs = []
		expr.ctor_arg_field_indices = list(ctor_res.ctor_arg_field_indices)

	def _retype_payloads(ctor_name: str, inst_params: list[TypeId], arg_types: list[TypeId | None], diag_base: int) -> bool:
		"""Last typing of the arguments of a variant constructor, against their
		fields; False when one still has no type.  Such a value (a capturing
		lambda, a conditional expression with a lambda in one branch) has no
		lowering, so it must not get past here unreported."""
		intent.arg_expected_types = [inst_params[_i] for _i in expr.ctor_arg_field_indices]
		_propagate_arg_expected_types(intent, arg_types, keep_unknown=True)
		_sig = ctx.signatures_by_id.get(ctx.current_fn_id) if ctx.signatures_by_id is not None else None
		if _sig is not None and not getattr(_sig, "is_instantiation", False) and (getattr(_sig, "type_params", None) or getattr(_sig, "impl_type_params", None)):
			return True  # a generic body is checked again for each instance
		for _arg, _arg_ty, _field_ty in zip(expr.args, arg_types, intent.arg_expected_types):
			if _arg_ty is not None and _arg_ty != ctx.unknown_ty:
				continue
			if _field_ty == ctx.unknown_ty or ctx.type_table.has_typevar(_field_ty):
				continue
			_caused = ctx.expr_unknown_is_caused is not None and ctx.expr_unknown_is_caused(_arg)
			if not _caused and not any(getattr(_d, "severity", "error") == "error" for _d in diagnostics[diag_base:]):
				_have, _notes = "a value whose type cannot be determined", []
				if isinstance(_arg, H.HLambda):
					_have, _notes = "capturing lambda", ["a callback payload is written core.callbackN(|...| => ...)"]
				elif isinstance(_arg, H.HTernary):
					_have, _notes = "conditional expression without a common type", ["both branches must have the type of the payload"]
				diagnostics.append(_tc_diag(message=f"variant '{ctor_name}' payload type mismatch (have {_have}, expected {ctx.type_table.get(_field_ty).name})", severity="error", span=_best_effort_span(_arg, expr), code="E_VARIANT_CTOR_ARG_TYPE", notes=_notes))
			return False
		return True

	def _accept_variant_payloads(ctor_name: str, inst_params: list[TypeId], arg_types: list[TypeId | None]) -> bool:
		"""Check the arguments of a resolved variant constructor, qualified or
		not, against the instantiated fields; False when one was rejected."""
		# `&T → T` coercion at ctor positional / kwarg slots
		# (mirrors the 0.31.75 let-init / return / binop paths
		# and the 0.31.68 call-arg path).  Without this, a
		# `Node::Tagged(s)` where `s: &String` and the payload
		# field is `String` was silently miscompiled: HIR→MIR
		# lowered the ref as a raw `load %DriftString, ptr %s`
		# with no `drift_string_retain`, the variant payload
		# aliased the caller's String buffer, and each subsequent
		# scope-exit release decremented the same refcount →
		# heap corruption (`malloc(): unaligned tcache chunk`).
		# The CallTarget metadata at this site carries
		# `ctor_arg_field_indices`, so each positional arg maps
		# unambiguously to its field type in `inst_params`.
		for _idx, _arg in enumerate(expr.args):
			if _idx >= len(expr.ctor_arg_field_indices):
				break
			_field_idx = expr.ctor_arg_field_indices[_idx]
			if _field_idx < 0 or _field_idx >= len(inst_params):
				continue
			_field_ty = inst_params[_field_idx]
			_arg_ty = arg_types[_idx] if _idx < len(arg_types) else None
			if ctx.ref_to_value_coerce_applies(_arg_ty, _field_ty):
				_rewritten = ctx.rewrite_ref_to_value(_arg, _field_ty)
				if _rewritten is not None:
					expr.args[_idx] = _rewritten
					if _idx < len(arg_types):
						arg_types[_idx] = _field_ty
		# Strict post-instantiation validation of every variant payload
		# against its INSTANTIATED field type.  `resolve_variant_ctor`
		# only checks arity/field-shape and accepts whatever
		# `instantiate_sig` unified; the `&T → T` rewrite above is the
		# sole coercion applied here.  So any argument whose (rewritten)
		# type is not the field type — but which the inferencer accepted
		# loosely — must be rejected now, before `record_call_info`,
		# rather than miscompiled downstream.  The motivating defect: a
		# typed-catch binder `e` has canonical type `Error` (a read-only
		# projection view over the in-flight error), but
		# `Result<T,E>::Err(e)` expects the native struct `E`; the checker
		# accepted the `Error → E` mismatch and LLVM's ConstructVariant
		# pointer autoload masked it into a double `drift_string_release`
		# (SIGSEGV on unwind).  Uses the SAME canonical equivalence helper
		# as the struct constructor's per-field gate, without duplicating
		# its callback-wrap / interface-boxing fallbacks (neither is
		# reachable-and-recorded for variant payloads in v1): a concrete
		# value requiring interface boxing is rejected until variant
		# interface coercion is implemented with recorded HIR metadata,
		# while an exact interface-typed value still matches by type and is
		# accepted.
		_tcb_ids = ctx.typed_catch_binder_ids
		for _vidx, _varg in enumerate(expr.args):
			if _vidx >= len(expr.ctor_arg_field_indices):
				break
			_vfield_idx = expr.ctor_arg_field_indices[_vidx]
			if _vfield_idx < 0 or _vfield_idx >= len(inst_params):
				continue
			_vfield_ty = inst_params[_vfield_idx]
			_varg_ty = arg_types[_vidx] if _vidx < len(arg_types) else None
			if _varg_ty is None:
				continue
			if _varg_ty == ctx.unknown_ty or _vfield_ty == ctx.unknown_ty:
				continue
			if ctx.type_table.has_typevar(_varg_ty) or ctx.type_table.has_typevar(_vfield_ty):
				continue
			if _ctor_same_type(ctx.type_table, _varg_ty, _vfield_ty, current_module_name=current_module_name, default_package=default_package, module_packages=module_packages):
				continue
			# Narrow, explicit, unsafe-only raw-pointer -> reference coercion:
			# a `Ptr<T>` may initialize a `&T` / `&mut T` payload slot ONLY
			# when the canonical POINTEES are identical AND we are in an unsafe
			# context (the `mem.ptr_*` intrinsics return raw pointers used to
			# seed reference fields, e.g. `Optional<&T>::Some(mem.ptr_at_ref(
			# ...))`).  Recorded as an explicit, audited coercion — NOT a
			# Ptr/Ref type equivalence; both are `ptr` values so lowering
			# needs no transform.  This rejects `&T -> &mut T` (have is REF,
			# not RAW_PTR), `Ptr<A> -> &B` (pointees differ), and unrelated
			# refs (fall through to the mismatch diagnostic below).
			_have_def = ctx.type_table.get(_varg_ty)
			_want_def = ctx.type_table.get(_vfield_ty)
			if (
				_have_def.kind is TypeKind.RAW_PTR
				and _want_def.kind is TypeKind.REF
				and _have_def.param_types
				and _want_def.param_types
				and ctx.unsafe_context
				and ctx.record_ptr_to_ref_coercion is not None
				and _ctor_canonical_identity(ctx.type_table, _have_def.param_types[0], _want_def.param_types[0], current_module_name=current_module_name, default_package=default_package, module_packages=module_packages)
			):
				ctx.record_ptr_to_ref_coercion(_varg, _vfield_ty)
				continue
			# Provenance-specialize ONLY when the argument is a whole-value
			# use (no field projection) of a CURRENT-function typed-catch
			# binder whose type is the `Error` projection view: such a
			# binder can never be the native error struct, so the remedy is
			# to reconstruct from its fields.  Any other mismatch gets the
			# ordinary variant-payload diagnostic.
			_binder_bid = _ctor_whole_binder_binding_id(_varg)
			_is_catch_binder = (
				_tcb_ids is not None
				and _binder_bid is not None
				and _binder_bid in _tcb_ids
				and ctx.type_table.get(_varg_ty).kind is TypeKind.ERROR
			)
			if _is_catch_binder:
				_binder_name = _varg.name if isinstance(_varg, H.HVar) else (_varg.subject.base.name if isinstance(_varg, H.HMove) and isinstance(_varg.subject, H.HPlaceExpr) else (_varg.base.name if isinstance(_varg, H.HPlaceExpr) else "e"))
				diagnostics.append(_tc_diag(
					message=(
						f"a typed-catch binder cannot be used as a `{ctx.type_table.get(_vfield_ty).name}` value: "
						f"the binder is a read-only view over the in-flight error, not the error struct itself "
						f"— reconstruct it from its fields (e.g. `{ctor_name}(field = {_binder_name}.field)`)"
					),
					severity="error",
					span=getattr(_varg, "loc", Span()),
					code="E_TYPED_CATCH_BINDER_NOT_VALUE",
				))
			else:
				diagnostics.append(_tc_diag(
					message=(
						f"variant '{ctor_name}' payload type mismatch "
						f"(have {ctx.type_table.get(_varg_ty).name}, expected {ctx.type_table.get(_vfield_ty).name})"
					),
					severity="error",
					span=getattr(_varg, "loc", Span()),
					code="E_VARIANT_CTOR_ARG_TYPE",
				))
			return False
		return True

	if hasattr(H, "HQualifiedMember") and isinstance(expr.fn, getattr(H, "HQualifiedMember")):
		qm = expr.fn
		kw_pairs = getattr(expr, "kwargs", []) or []
		arg_exprs = list(expr.args)
		for arg in arg_exprs:
			if isinstance(arg, (H.HCall, getattr(H, "HInvoke", ()))):
				# `f()(x)` is an HInvoke, which has a `callee` and no `fn`.
				arg.defer_infer_diag = isinstance(arg, H.HCall) and isinstance(arg.fn, H.HQualifiedMember)
			elif isinstance(arg, (H.HMapLiteral, H.HArrayLiteral)):
				arg.defer_infer_diag = True
		kw_value_types = [_type_user_arg(type_expr, kw.value) for kw in kw_pairs]
		call_type_args = getattr(expr, "type_args", None) or []
		call_type_args_span = None
		type_arg_ids: list[TypeId] | None = None
		if call_type_args:
			first_loc = getattr(call_type_args[0], "loc", None)
			if first_loc is not None:
				call_type_args_span = Span.from_loc(first_loc)
			type_arg_ids = [resolve_opaque_type(t, ctx.type_table, module_id=current_module_name, type_params=type_param_map) for t in call_type_args]
		ctor_res = None
		if not call_type_args and not getattr(expr, "kwargs", None) and not expr.args:
			base_te = getattr(qm, "base_type_expr", None)
			if base_te is not None:
				base_mod = getattr(base_te, "module_id", None) or getattr(base_te, "module_alias", None) or current_module_name
				base_tid = resolve_opaque_type(base_te, ctx.type_table, module_id=base_mod, type_params=type_param_map, allow_generic_base=True)
				if drift_debug.enabled("call_resolve") and getattr(qm, "member", None) in ("ReturnBusy", "Closed", "Cancelled", "Failed"):
					schema_dbg = ctx.type_table.get_variant_schema(base_tid) if base_tid is not None else None
					arm_names = [a.name for a in schema_dbg.arms] if schema_dbg is not None else None
					print(f"[call_resolve] qmem {qm.member} csid={getattr(expr, 'callsite_id', None)} base_mod={base_mod} base_tid={base_tid} arms={arm_names}", file=_debug_stderr)
				if base_tid is not None:
					schema = ctx.type_table.get_variant_schema(base_tid)
					if schema is not None and not schema.type_params:
						arm_schema = next((a for a in schema.arms if a.name == qm.member), None)
						if arm_schema is not None and not arm_schema.fields:
							if drift_debug.enabled("call_resolve") and getattr(qm, "member", None) in ("ReturnBusy", "Closed", "Cancelled", "Failed"):
								print(f"[call_resolve] qmem {qm.member} csid={getattr(expr, 'callsite_id', None)} ctor_res preset via zero-field fastpath", file=_debug_stderr)
							ctor_res = VariantCtorResolveResult(base_tid, [], [], [])
		_payload_diag_base = len(diagnostics)
		arg_types = [_type_user_arg(type_expr, a) for a in arg_exprs]
		for idx, arg in enumerate(arg_exprs):
			if isinstance(arg, H.HLambda):
				ty = arg_types[idx]
				if ty is None or ty == ctx.unknown_ty:
					arg_types[idx] = type_expr(arg)
		if kw_pairs and not arg_exprs:
			arg_types = list(kw_value_types)
		if ctor_res is None:
			ctor_res = resolve_qualified_member_call(_make_resolver_ctx(ctx, diagnostics=diagnostics, current_module_name=current_module_name, default_package=default_package, module_packages=module_packages, type_param_map=type_param_map, tc_diag=_tc_diag, fixed_width_allowed=_fixed_width_allowed, reject_zst_array=_reject_zst_array, pretty_type_name=_pretty_type_name, format_ctor_signature_list=_format_ctor_signature_list, instantiate_sig=_instantiate_sig, enforce_struct_requires=_enforce_struct_requires, ensure_field_visible=_ensure_field_visible, visible_modules_for_free_call=_visible_modules_for_free_call, module_ids_by_name=module_ids_by_name, visibility_provenance=visibility_provenance, infer=_infer, format_infer_failure=_format_infer_failure, lambda_can_throw=_lambda_can_throw), qm, arg_exprs=list(arg_exprs), arg_types=arg_types, kw_pairs=kw_pairs, expected_type=expected_type, type_arg_ids=type_arg_ids, allow_infer=True, call_type_args_span=call_type_args_span)
		if ctor_res is None:
			base_te = getattr(qm, "base_type_expr", None)
			if base_te is not None and not arg_exprs and not kw_pairs and not call_type_args:
				base_mod = getattr(base_te, "module_id", None) or getattr(base_te, "module_alias", None) or current_module_name
				base_tid = resolve_opaque_type(base_te, ctx.type_table, module_id=base_mod, type_params=type_param_map, allow_generic_base=True)
				if base_tid is not None:
					schema = ctx.type_table.get_variant_schema(base_tid)
					if schema is not None and not schema.type_params:
						arm_schema = next((a for a in schema.arms if a.name == qm.member), None)
						if arm_schema is not None and not arm_schema.fields:
							ctor_res = VariantCtorResolveResult(base_tid, [], [], [])
		if ctor_res is not None:
			inst_params = list(ctor_res.inst_params)
			inst_return = ctor_res.inst_return
			_set_ctor_args(ctor_res)
			if not _accept_variant_payloads(qm.member, inst_params, arg_types):
				expr._defer_probe_hard_error = True  # diagnosed; a method call does not type it again
				# Record the variant type so downstream sees a sane result type
				# (the error diagnostic already aborts the compile); returning
				# None here would cascade into unrelated free-fn / method
				# resolution noise.
				return record_expr(expr, inst_return)
			ctor_mod = getattr(qm.base_type_expr, "module_id", None) or getattr(qm.base_type_expr, "module_alias", None) or current_module_name
			# Pre-2026-05-15: this site rewrote `expr.fn` to
			# `H.HVar(name=qm.member, module_id=ctor_mod)` "to satisfy
			# typed-mode invariants."  That rewrite lost the
			# syntactic-category info (HCall has a qualified-member
			# constructor callee) needed by `normalize_hir`'s
			# rewriters to re-route through this same qmem branch
			# during generic instantiation: stage1 rebuilds HCall
			# objects without dynamic attrs (`_resolved_ctor_info`
			# / `_resolved_ctor_return`), so the instantiation pass
			# saw `expr.fn = HVar` with no cache and fell through to
			# the free-function lookup in the HVar branch — which
			# treated the ctor name (e.g. "Acquire") as a bare free
			# function and failed with E-AUTO-3e8a49cf "no matching
			# overload for function 'Acquire'".
			#
			# Pinned by
			# `lang/tests/driver/test_generic_fn_qualified_variant_ctor_resolution_blocker.py`
			# (LANGUAGE_BUG).  Keep `expr.fn` as `HQualifiedMember`
			# so re-resolution during instantiation re-enters this
			# branch and resolves cleanly.  The HVar-branch cache
			# attrs (`_resolved_ctor_info` / `_resolved_ctor_return`)
			# are no longer the load-bearing fast-path for ctor
			# calls — `record_call_info` + `record_expr` below carry
			# the resolution into typed side tables for downstream
			# consumers in the SAME pass; future visits re-resolve
			# through this qmem branch.
			setattr(expr, "_resolved_ctor_return", inst_return)
			setattr(expr, "_resolved_ctor_info", (tuple(inst_params), inst_return, tuple(ctor_res.ctor_arg_field_indices), qm.member))
			if not _retype_payloads(qm.member, inst_params, arg_types, _payload_diag_base):
				expr._defer_probe_hard_error = True
				return record_expr(expr, inst_return)
			record_call_info(expr, param_types=inst_params, return_type=inst_return, can_throw=False, target=CallTarget.constructor(ctor_res.inst_return, qm.member, ctor_arg_field_indices=tuple(ctor_res.ctor_arg_field_indices)))
			return record_expr(expr, inst_return)
		method_res = resolve_nonvariant_qualified_static_call(
			_make_resolver_ctx(ctx, diagnostics=diagnostics, current_module_name=current_module_name, default_package=default_package, module_packages=module_packages, type_param_map=type_param_map, tc_diag=_tc_diag, fixed_width_allowed=_fixed_width_allowed, reject_zst_array=_reject_zst_array, pretty_type_name=_pretty_type_name, format_ctor_signature_list=_format_ctor_signature_list, instantiate_sig=_instantiate_sig, enforce_struct_requires=_enforce_struct_requires, ensure_field_visible=_ensure_field_visible, visible_modules_for_free_call=_visible_modules_for_free_call, module_ids_by_name=module_ids_by_name, visibility_provenance=visibility_provenance, infer=_infer, format_infer_failure=_format_infer_failure, lambda_can_throw=_lambda_can_throw),
			qm,
			arg_types=arg_types,
			expected_type=expected_type,
			type_arg_ids=type_arg_ids,
			allow_infer=True,
			call_type_args_span=call_type_args_span,
		)
		if method_res is None:
			method_ctx = _make_method_ctx(ctx, diagnostics=diagnostics, traits_in_scope=_traits_in_scope, trait_key=None)
			method_res = resolve_qualified_member_ufcs(method_ctx, expr, qm, expected_type=expected_type, type_arg_ids=type_arg_ids, call_type_args_span=call_type_args_span, call_origin=getattr(expr, "origin", None), recv_arg_type=arg_types[0] if arg_types else None, arg_type_ids=arg_types)
		if method_res is not None and method_res.call_info is None and method_res.resolution is not None and getattr(method_res.resolution, "decl", None) is not None:
			decl = method_res.resolution.decl
			fn_id_local = getattr(decl, "fn_id", None)
			if fn_id_local is not None:
				sig_for_throw = signatures_by_id.get(fn_id_local) if signatures_by_id is not None else None
				fallback_param_types = tuple(decl.signature.param_types) if decl.signature is not None else tuple()
				fallback_ret = decl.signature.result_type if decl.signature is not None else ctx.unknown_ty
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
			method_res is not None
			and method_res.call_info is not None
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
							declared_terminal_throws=bool(getattr(method_res.call_info.sig, "declared_terminal_throws", False)),
						),
					),
					method_res.resolution,
				)
		if method_res is not None and method_res.call_info is not None:
			# W0 wiring for associated calls (`Type::fn(args)`): pre-rule this
			# path neither borrowed nor rejected a bare `T` at a declared
			# `&T` formal — viability accepted it and lowering emitted the
			# value where the signature needs ptr (e8d-class miscompile,
			# assoc flavor). Same engine + template mask as direct calls;
			# arity mismatch (UFCS shapes) skips the mask.
			if len(method_res.call_info.sig.param_types) == len(expr.args) and (
				method_res.call_info.target.kind is CallTargetKind.DIRECT
				or method_res.call_info.target.kind is CallTargetKind.TRAIT
			):
				_assoc_mask = None
				_assoc_declared = None
				_assoc_names = None
				_direct_trait_key = None
				if method_res.call_info.target.kind is CallTargetKind.DIRECT:
					_assoc_fn_id = method_res.call_info.target.symbol
					if _assoc_fn_id is not None and signatures_by_id is not None:
						_assoc_tmpl = signatures_by_id.get(_assoc_fn_id)
						# TRAIT-IMPL method resolved directly: the call-site
						# contract is the TRAIT declaration.
						_direct_trait_key = _impl_method_trait_key(ctx, _assoc_fn_id, _assoc_tmpl)
						if _direct_trait_key is None and _assoc_tmpl is not None and getattr(_assoc_tmpl, "param_type_ids", None):
							_tmpl_ids = list(_assoc_tmpl.param_type_ids)
							if len(_tmpl_ids) == len(expr.args):
								_names = list(getattr(_assoc_tmpl, "param_names", None) or [])
								if len(_names) == len(expr.args):
									_assoc_names = _names
								# UFCS shape: `Type::method(recv, …)` — the
								# builder exempts a `self`-named slot 0.
								_assoc_mask = build_declared_ref_mask(
									list(getattr(_assoc_tmpl, "param_types", None) or []) or None,
									_tmpl_ids,
									ctx.type_table,
									generic_param_names=sig_generic_param_names(_assoc_tmpl),
									param_names=_assoc_names or _names or None,
								)
								_assoc_declared = _declared_ref_slots(_assoc_tmpl, ctx.type_table)
				if _direct_trait_key is not None or method_res.call_info.target.kind is CallTargetKind.TRAIT:
					# Trait-qualified static (`Trait::method(recv, …)`) or a
					# directly-resolved trait-impl method: the TRAIT DECL's
					# param type_exprs are the declared shapes; the `self`
					# slot is receiver position (exempt), bare
					# trait-type-param names are generic-by-value (exempt).
					_tk = _direct_trait_key if _direct_trait_key is not None else getattr(method_res.call_info.target, "trait_key", None)
					_mn = getattr(method_res.call_info.target, "method_name", None) or qm.member
					_tparams, _tq_generic_names = _trait_method_formals(ctx, _tk, _mn, getattr(getattr(method_res.call_info.target, "symbol", None), "module", None))
					if _tparams and len(_tparams) == len(expr.args):
						_sig_ptypes = list(method_res.call_info.sig.param_types)
						_assoc_names = [p.name for p in _tparams]
						_assoc_mask = build_declared_ref_mask(
							[p.type_expr for p in _tparams],
							_sig_ptypes[: len(_tparams)],
							ctx.type_table,
							generic_param_names=_tq_generic_names,
							param_names=_assoc_names,
						)
						# Before the receiver exemption below: `self: Self`
						# at a reference type takes the reference by value.
						_assoc_declared = [
							declared_ref_formal(p.type_expr, tid, ctx.type_table, generic_param_names=_tq_generic_names)
							for p, tid in zip(_tparams, _sig_ptypes)
						]
						# Trait `self` can appear at any slot name; exempt
						# every self-named slot, not only slot 0.
						for _pi, _p in enumerate(_tparams):
							if _p.name == "self" and _pi < len(_assoc_mask):
								_assoc_mask[_pi] = False
				_updated, _had_assoc_ab_err = _apply_autoborrow_args(
					expr.args,
					arg_types,
					list(method_res.call_info.sig.param_types),
					span=getattr(expr, "loc", Span()),
					declared_ref_mask=_assoc_mask,
					declared_ref_slots=_assoc_declared,
					param_names=_assoc_names,
					synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
				)
				arg_types = list(_updated)
				if _had_assoc_ab_err:
					return record_expr(expr, ctx.unknown_ty)
			# Site 1 — assoc/static call (`Type::fn(...)`) canonical
			# Callback wrap.  Pre-fix, a bare lambda / fn-typed value at a
			# concrete `Callback*` param passed through
			# `coerce_args_for_params`' silent INTERFACE retyping with NO
			# wrapper: checker-clean, but lowering received a raw
			# non-interface value under an interface-typed slot — invalid
			# LLVM IR for lambdas, an internal vtable NotImplementedError
			# for named fns.  Route through the SAME wrapper authority as
			# ctor fields / typed-let / return (Sites 2/5/6).  A SKIP for
			# such an arg is an ARITY mismatch the silent retyping used to
			# swallow — fail closed with a real diagnostic instead of
			# emitting invalid IR.
			_s1_params = list(method_res.call_info.sig.param_types)
			if len(_s1_params) == len(expr.args):
				for _s1_idx, _s1_want in enumerate(_s1_params):
					_s1_kind = _callback_param_kind(ctx.type_table, _s1_want)
					if _s1_kind is None:
						continue
					_s1_arg = expr.args[_s1_idx]
					if _is_explicit_callback_wrap_call(_s1_arg):
						continue
					_s1_have = arg_types[_s1_idx] if _s1_idx < len(arg_types) else None
					_s1_have_def = ctx.type_table.get(_s1_have) if _s1_have is not None else None
					if not isinstance(_s1_arg, H.HLambda):
						_s1_fp = (ctx.fnptr_consts_by_node_id or {}).get(getattr(_s1_arg, "node_id", None))
						if _s1_fp is None and isinstance(_s1_arg, H.HVar):
							# Stored named-function / finalized-lambda
							# BINDING (`val f = add1; S::take_cb(f)`): the
							# static provenance lives on the binding, not
							# the argument node (the read was silently
							# labeled as the interface).
							_s1_fpb = getattr(ctx, "fnptr_const_for_binding", None)
							if _s1_fpb is not None:
								_s1_fp = _s1_fpb(getattr(_s1_arg, "binding_id", None))
						if _s1_fp is not None:
							# The name-as-value path already registered the arg's
							# STATIC fnptr const but recorded the interface label
							# (the silent coercion) — synthesize the thin fn type
							# from the const's call_sig so the wrap helper sees
							# the real arity.
							_s1_sig = _s1_fp[1]
							_s1_have = ctx.type_table.ensure_function(
								list(_s1_sig.param_types),
								_s1_sig.user_ret_type,
								can_throw=bool(_s1_sig.can_throw),
							)
							_s1_have_def = ctx.type_table.get(_s1_have)
						elif _s1_have is None or _s1_have == ctx.unknown_ty:
							# A bare fn NAME types as a fn value only under an
							# expected fn shape — derive it from the interface's
							# instantiated type args (params + return last;
							# throw-ness from the interface kind), the same
							# derivation as the free-fn candidate concretization.
							# This also registers the name's static fnptr const.
							_s1_arity, _s1_throw = _s1_kind
							_s1_inst = ctx.type_table.get_interface_instance(_s1_want)
							if (
								_s1_inst is not None
								and _s1_inst.type_args
								and len(_s1_inst.type_args) == _s1_arity + 1
							):
								_s1_exp_fn = ctx.type_table.ensure_function(
									list(_s1_inst.type_args[:-1]),
									_s1_inst.type_args[-1],
									can_throw=bool(_s1_throw),
								)
								_s1_have = type_expr(_s1_arg, expected_type=_s1_exp_fn)
								_s1_have_def = ctx.type_table.get(_s1_have) if _s1_have is not None else None
						if (
							_s1_fp is None
							and isinstance(_s1_arg, H.HVar)
							and _s1_have_def is not None
							and _s1_have_def.kind is TypeKind.INTERFACE
						):
							# The arg node was silently LABELED as the
							# interface; distinguish a genuine Callback value
							# (its binding types as the interface — no wrap
							# needed) from a runtime-only fn value (binding
							# types as a thin FUNCTION with no static const —
							# v1 cannot construct a callback from it; fail
							# closed HERE instead of reaching the MIR
							# iface-init invariant).
							_s1_probe = type_expr(_s1_arg)
							_s1_probe_def = ctx.type_table.get(_s1_probe) if _s1_probe is not None else None
							if _s1_probe_def is not None and _s1_probe_def.kind is TypeKind.FUNCTION:
								diagnostics.append(_tc_diag(
									message=(
										"callback argument must be a statically-known function in v1 "
										"(a lambda literal, a named function, or an immutable `val` binding of one); "
										"a mutable or runtime-computed function value cannot construct a callback"
									),
									severity="error",
									span=getattr(_s1_arg, "loc", None) or getattr(expr, "loc", Span()),
								))
								return record_expr(expr, ctx.unknown_ty)
						if not (_s1_have_def is not None and _s1_have_def.kind is TypeKind.FUNCTION):
							continue
					_s1_res = _try_wrap_arg_for_callback_field(ctx, arg=_s1_arg, have_ty=_s1_have, want_ty=_s1_want)
					if _s1_res.is_wrapped:
						expr.args[_s1_idx] = _s1_res.cb_call
						arg_types[_s1_idx] = _s1_res.cb_ty
						continue
					if _s1_res.is_rejected:
						return record_expr(expr, ctx.unknown_ty)
					diagnostics.append(_tc_diag(
						message=(
							f"function value arity does not match callback parameter "
							f"'{ctx.label_typeid(_s1_want)}'"
						),
						severity="error",
						span=getattr(_s1_arg, "loc", None) or getattr(expr, "loc", Span()),
					))
					return record_expr(expr, ctx.unknown_ty)
			intent.arg_expected_types = _expected_arg_types_for_call(list(method_res.call_info.sig.param_types), len(expr.args))
			_propagate_arg_expected_types(intent, arg_types)
			setattr(expr, "_resolved_method_call_info", (list(method_res.call_info.sig.param_types), method_res.return_type, bool(method_res.call_info.sig.can_throw), method_res.call_info.target, bool(getattr(method_res.call_info.sig, "declared_terminal_throws", False))))
			setattr(expr, "_resolved_method_return", method_res.return_type)
			record_call_info(expr, param_types=list(method_res.call_info.sig.param_types), return_type=method_res.return_type, can_throw=bool(method_res.call_info.sig.can_throw), target=method_res.call_info.target, declared_terminal_throws=bool(getattr(method_res.call_info.sig, "declared_terminal_throws", False)))
			if ctx.record_instantiation is not None and isinstance(getattr(method_res.call_info, "target", None), CallTarget):
				target = method_res.call_info.target
				target_fn_id = target.symbol if target.kind is CallTargetKind.DIRECT else None
				if target_fn_id is not None:
					receiver_args = None
					if arg_types:
						recv_nominal = _unwrap_ref_type(arg_types[0])
						inst = ctx.type_table.get_struct_instance(recv_nominal)
						if inst is not None:
							receiver_args = list(inst.type_args)
						else:
							vinst = ctx.type_table.get_variant_instance(recv_nominal)
							if vinst is not None:
								receiver_args = list(vinst.type_args)
							else:
								recv_def = ctx.type_table.get(recv_nominal)
								if recv_def.kind is TypeKind.ARRAY and recv_def.param_types:
									receiver_args = list(recv_def.param_types)
					if receiver_args is None:
						base_te = getattr(qm, "base_type_expr", None)
						if base_te is not None:
							base_mod = getattr(base_te, "module_id", None) or getattr(base_te, "module_alias", None) or current_module_name
							base_tid = resolve_opaque_type(base_te, ctx.type_table, module_id=base_mod, type_params=type_param_map, allow_generic_base=True)
							if base_tid is not None:
								base_inst = ctx.type_table.get_struct_instance(base_tid)
								if base_inst is not None:
									receiver_args = list(base_inst.type_args)
								else:
									base_vinst = ctx.type_table.get_variant_instance(base_tid)
									if base_vinst is not None:
										receiver_args = list(base_vinst.type_args)
									else:
										base_def = ctx.type_table.get(base_tid)
										if base_def.kind is TypeKind.ARRAY and base_def.param_types:
											receiver_args = list(base_def.param_types)
					if receiver_args:
						impl_args = tuple(receiver_args)
						if not any(ctx.type_table.has_typevar(t) for t in impl_args):
							csid = getattr(expr, "callsite_id", None)
							inferred_fn_args: tuple[TypeId, ...] = tuple()
							if isinstance(getattr(method_res, "resolution", None), dict):
								inferred_fn_args = tuple(getattr(method_res, "resolution", {}).get("inferred_fn_args", ()) or ())
							explicit_fn_args = tuple(type_arg_ids or [])
							fn_args = inferred_fn_args or explicit_fn_args
							ctx.record_instantiation(callsite_id=csid, target_fn_id=target_fn_id, impl_args=impl_args, fn_args=fn_args)
			return record_expr(expr, method_res.return_type)
		return record_expr(expr, ctx.unknown_ty)
	if isinstance(expr.fn, H.HVar):
		resolved_ctor_info = getattr(expr, "_resolved_ctor_info", None)
		if resolved_ctor_info is not None:
			param_types, ctor_return, ctor_arg_fields, ctor_name = resolved_ctor_info
			record_call_info(expr, param_types=list(param_types), return_type=ctor_return, can_throw=False, target=CallTarget.constructor(ctor_return, ctor_name, ctor_arg_field_indices=tuple(ctor_arg_fields)))
			return record_expr(expr, ctor_return)
		resolved_method_call = getattr(expr, "_resolved_method_call_info", None)
		if resolved_method_call is not None:
			if len(resolved_method_call) >= 5:
				param_types, ret_type, can_throw, target, _terminal = resolved_method_call
			else:
				param_types, ret_type, can_throw, target = resolved_method_call
				_terminal = False
			record_call_info(expr, param_types=list(param_types), return_type=ret_type, can_throw=bool(can_throw), target=target, declared_terminal_throws=bool(_terminal))
			return record_expr(expr, ret_type)
		resolved_ctor_return = getattr(expr, "_resolved_ctor_return", None)
		if resolved_ctor_return is not None:
			return record_expr(expr, resolved_ctor_return)
		def _names_contextual_ctor() -> bool:
			# True when this call can only be an unqualified variant constructor
			# (`Some(7)`), which has a type only under a variant expectation.
			#
			# PRECEDENCE: an arm-name match is not proof this call denotes
			# that constructor.  An ORDINARY candidate — a visible struct or
			# free function with this name — owns the call first (a user
			# `fn Some(...)` or `struct Some` resolves normally, and an
			# argument mismatch there gets ITS diagnostic, not this one).
			# Only a call no ordinary candidate claims falls through here.
			_fn_mod = getattr(expr.fn, "module_id", None)
			_sb = ctx.type_table.get_struct_base(module_id=_fn_mod or current_module_name, name=expr.fn.name)
			if _sb is None:
				_sb = ctx.type_table.get_nominal(kind=TypeKind.STRUCT, module_id=_fn_mod or current_module_name, name=expr.fn.name)
			if _sb is not None:
				return False
			elif getattr(ctx, "callable_registry", None) is not None:
				# Same registry authority the real free-call resolver consults
				# below — NO exception guard: `get_free_candidates` is a pure
				# lookup with no expected failure mode, and swallowing a
				# registry/visibility defect here would surface it as a false
				# user-facing E-CTOR-EXPECTED-TYPE (semantic masking).
				if ctx.callable_registry.get_free_candidates(
					name=expr.fn.name,
					visible_modules=_visible_modules_for_free_call(_fn_mod),
					include_private_in=ctx.current_module if _fn_mod is None else None,
				):
					return False
			for _base_id, schema in getattr(ctx.type_table, "variant_schemas", {}).items():
				if getattr(schema, "module_id", None) not in (current_module_name, "lang.core", "std.core", "core"):
					continue
				if any(getattr(arm, "name", None) == expr.fn.name for arm in getattr(schema, "arms", []) or []):
					return True
			return False
		if expected_type is None and getattr(expr, "defer_infer_diag", False):
			# Argument-position deferral (LANGUAGE_BUG fix, 2026-07-23; review
			# round 7: explicit-owner transaction).  The old early bail
			# returned Unknown UNCONDITIONALLY, silently un-typing nested
			# calls whose callee needs NO inference at all.  The deferral
			# exists only to let calls that genuinely need an expected type
			# wait for the enclosing call to retry them with the parameter
			# type.
			#
			# The probe models THREE outcomes explicitly, classified by
			# STRUCTURED diagnostic codes (never message text):
			#   COMPLETE       — resolves fully without an expected type
			#                    (non-Unknown result, no new error diags):
			#                    the live resolution stands; commit.
			#   NEEDS_EXPECTED — every new error carries a code from
			#                    _DEFER_NEEDS_EXPECTED_CODES (or resolution
			#                    returned Unknown silently): ROLLBACK — no
			#                    diagnostics, HIR rewrites, callsite metadata,
			#                    expression types, coercions, instantiations,
			#                    or allocator movement remain — then Unknown
			#                    is recorded and the enclosing call retries
			#                    or, when the failure was diagnosed, reports it.
			#   HARD_ERROR     — errors regardless of expected type (incl.
			#                    inference CONFLICTS): the live resolution
			#                    with its REAL diagnostics is committed; the
			#                    node is marked so the expected-type retry
			#                    cannot re-resolve and duplicate them.
			# UNEXPECTED EXCEPTIONS roll back and RE-RAISE (normal ICE
			# containment — a probe must never convert a compiler defect
			# into a silent retry).
			#
			# The transaction is the CHECKER-owned `CheckerStateTxn`
			# (type_checker.py): an undo-log overlay on the explicit
			# `FnCheckState` owner (recorder side tables + diagnostics +
			# allocator cells) plus a per-node attribute log for the probed
			# HIR subtree (descendant node identities preserved).  The
			# fail-closed `_defer_probe_shape_safe` gate admits only subtree
			# shapes whose typing writes exclusively through that owned
			# state; anything else — lambdas, match/block expressions,
			# statements, unknown future node kinds — is never probed and is
			# resolved live (`_resolve_live`).  Pinned by
			# test_nested_call_arg_defer_infer_regression.py and the
			# invariant tooth test_defer_probe_state_transaction.py.
			if getattr(expr, "_defer_probe_hard_error", False):
				# Probed and diagnosed on an earlier pass; never re-emit.
				return record_expr(expr, ctx.unknown_ty)
			_begin_txn = getattr(ctx, "begin_state_txn", None)
			def _resolve_live() -> TypeId:
				# No speculation is possible here, so the call is resolved the
				# way the same call is resolved as an argument of a free
				# function: once, live, without an expected type.  Answering
				# Unknown instead would rely on a retry that not every method
				# call makes, and an Unknown call with a raw lambda argument
				# has no lowering.
				#
				# An unqualified variant constructor is the exception: the
				# parameter is what gives it its type, so it waits for it.
				if _names_contextual_ctor():
					return record_expr(expr, ctx.unknown_ty)
				_live_base = len(ctx.diagnostics)
				expr.defer_infer_diag = False
				_live_result = resolve_call_expr(ctx, expr, None, record_expr=record_expr, record_call_info=record_call_info, record_invoke_call_info=record_invoke_call_info)
				if any(getattr(d, "severity", "error") == "error" for d in ctx.diagnostics[_live_base:]):
					expr._defer_probe_hard_error = True
					expr.defer_infer_diag = True  # keep enclosing overload wildcard matching
				return _live_result
			if _begin_txn is None:
				_DEFER_PROBE_STATS["legacy_no_txn"] += 1
				return record_expr(expr, ctx.unknown_ty)
			if not _defer_probe_shape_safe(expr):
				_DEFER_PROBE_STATS["gated_shape"] += 1
				return _resolve_live()
			_DEFER_PROBE_STATS["probes"] += 1
			_txn = _begin_txn(expr)
			_diag_base = len(ctx.diagnostics)
			expr.defer_infer_diag = False
			try:
				_probe_result = resolve_call_expr(ctx, expr, None, record_expr=record_expr, record_call_info=record_call_info, record_invoke_call_info=record_invoke_call_info)
			except PendingLambdaBarrier:
				# Pending-lambda transaction barrier: the candidate reached a
				# mutating pending-lambda resolution.  The shared authority
				# below rolls THIS probe back and decides nested/outermost;
				# True → outermost: no transaction is open any more, so the
				# call is resolved live; False → propagate to the enclosing
				# probe (or fail closed on an unsupported transaction object).
				if not _consume_pending_barrier(_txn):
					raise
				return _resolve_live()
			except BaseException:
				_DEFER_PROBE_STATS["rollbacks_exception"] += 1
				_txn.rollback()
				raise
			_new_errors = [d for d in ctx.diagnostics[_diag_base:] if getattr(d, "severity", "error") == "error"]
			if _probe_result != ctx.unknown_ty and not _new_errors:
				_DEFER_PROBE_STATS["commits_complete"] += 1
				_txn.commit()  # COMPLETE
				return _probe_result
			if _new_errors and not all(getattr(d, "code", None) in _DEFER_NEEDS_EXPECTED_CODES for d in _new_errors):
				# HARD_ERROR: keep the live state and its REAL diagnostics.
				# This is the STATED contract exactly: NEEDS_EXPECTED only
				# when EVERY new error carries an expected-dependent code —
				# a MIXED failure (expected-dependent plus hard) is HARD and
				# commits all of its diagnostics.  Pinned by the tooth's
				# mixed-outcome test.
				_DEFER_PROBE_STATS["commits_hard_error"] += 1
				_txn.commit()
				expr._defer_probe_hard_error = True
				expr.defer_infer_diag = True  # keep enclosing overload wildcard matching
				return _probe_result
			_DEFER_PROBE_STATS["rollbacks_needs_expected"] += 1
			_txn.rollback()  # NEEDS_EXPECTED (or silent Unknown)
			if _new_errors and not _names_contextual_ctor():
				# A parameter type does not supply type arguments, for a method
				# as for a free function: the method call reports this one.  (It
				# does supply the variant type of an unqualified constructor.)
				expr._defer_needs_expected = True
			return record_expr(expr, ctx.unknown_ty)
		if debug_call_resolve and expr.fn.name == "Next":
			_debug_call_resolve(
				f"HVar Next module_id={getattr(expr.fn, 'module_id', None)} expected_type={expected_type} "
				f"current_module={current_module_name} visible_modules={visible_modules}"
			)
		if drift_debug.enabled("call_resolve") and expr.fn.name in ("ReturnBusy", "Busy", "Timeout", "Failed", "VirtualThread", "Closed", "Cancelled"):
			print(
				f"[call_resolve] HVar {expr.fn.name} csid={getattr(expr, 'callsite_id', None)} module_id={getattr(expr.fn, 'module_id', None)} expected_type={expected_type} current_module={current_module_name}",
				file=_debug_stderr,
			)
		kw_pairs = getattr(expr, "kwargs", []) or []
		kw_value_types = [_type_user_arg(type_expr, kw.value) for kw in kw_pairs]
		call_type_args = list(getattr(expr, "type_args", None) or [])
		call_type_args_span = None
		if call_type_args:
			first_loc = getattr(call_type_args[0], "loc", None)
			if first_loc is not None:
				call_type_args_span = Span.from_loc(first_loc)
		call_type_arg_ids = [resolve_opaque_type(t, ctx.type_table, module_id=current_module_name, type_params=type_param_map) for t in call_type_args] if call_type_args else None
		if drift_debug.enabled("err_call") and isinstance(expr.fn, H.HVar) and expr.fn.name == "Err":
			try:
				print(f"[debug] Err call: binding_id={getattr(expr.fn,'binding_id',None)} expected_type={expected_type} module={current_module_name}", file=_debug_stderr)
			except Exception:
				pass
		binding_id = getattr(expr.fn, "binding_id", None)
		if binding_id is None and getattr(expr.fn, "module_id", None) is None:
			name_to_id = getattr(ctx, "binding_id_by_name", None)
			if name_to_id is not None:
				bid = name_to_id.get(expr.fn.name)
				if bid is not None:
					expr.fn.binding_id = bid
					binding_id = bid
		if drift_debug.enabled("call_resolve") and binding_id is None and expr.fn.name == "f":
			print(f"[call_resolve] HVar f with no binding_id module_id={getattr(expr.fn, 'module_id', None)} expected_type={expected_type} span={getattr(expr, 'loc', None)}", file=_debug_stderr)
		if binding_id is not None:
			fn_val_ty = type_expr(expr.fn, used_as_value=True)
			if fn_val_ty is not None:
				fn_def = ctx.type_table.get(fn_val_ty)
				if drift_debug.enabled("call_resolve"):
					print(f"[call_resolve] binding call name={expr.fn.name} binding_id={binding_id} fn_val_ty={fn_val_ty} fn_kind={fn_def.kind} param_types={getattr(fn_def, 'param_types', None)} args={len(expr.args)}", file=_debug_stderr)
				if fn_def.kind is TypeKind.FUNCTION and fn_def.param_types:
					if call_type_args:
						diagnostics.append(_tc_diag(message="type arguments are not supported on function values", severity="error", span=call_type_args_span or getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					if call_kwargs_issues("function values", getattr(expr, "kwargs", None)):
						# A zero-arg fn value passes the positional arity
						# check with the keyword ignored, surfacing later as
						# the typed-mode "kwargs survived" internal error
						# instead of a user diagnostic.
						diagnostics.append(_tc_diag(message="keyword arguments are not supported on function values in v1", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					param_types = list(fn_def.param_types[:-1])
					ret_type = fn_def.param_types[-1]
					# This branch never had argument types before (it checked
					# arity only — its own error message read a never-assigned
					# `arg_types`); place-typed args are required so the
					# auto-borrow below can borrow lvalues.
					arg_types = [_type_user_arg(type_expr, a) for a in expr.args]
					for _ai, _arg in enumerate(expr.args):
						if isinstance(_arg, H.HLambda):
							_ty = arg_types[_ai]
							if _ty is None or _ty == ctx.unknown_ty:
								arg_types[_ai] = type_expr(_arg)
					if drift_debug.enabled("call_resolve"):
						print(f"[call_resolve] binding call name={expr.fn.name} param_types={param_types} ret_type={ret_type} arg_count={len(expr.args)}", file=_debug_stderr)
					if len(param_types) != len(expr.args):
						if drift_debug.enabled("call_resolve"):
							print(f"[call_resolve] binding mismatch name={expr.fn.name} param_len={len(param_types)} arg_len={len(expr.args)} arg_types={arg_types}", file=_debug_stderr)
						diagnostics.append(_tc_diag(message=f"no matching overload for function '{user_facing_binding_name(expr.fn.name)}' with args {_fmt_overload_args(ctx, arg_types)}", severity="error", span=getattr(expr, "loc", Span())))
						return record_expr(expr, ctx.unknown_ty)
					# Parameter-directed auto-borrow, same engine as direct
					# calls: a bare place at a `&T`/`&mut T` fn-pointer param
					# gets a structural HBorrow in HIR.  Lowering consumes the
					# rewritten args, so the borrow must exist as a node here —
					# recording the call with unchecked args miscompiled
					# (indirect call received the value where the signature
					# needs ptr; clang rejected the module).
					# D8(b): fn-pointer invokes are EXEMPT from the redundant-
					# borrow rule (provenance undecidable — Fn(&T) vs generic
					# Fn(T) at &T are the same TypeId). Stamp the W0 class for
					# validator totality; no declared_ref_mask is passed.
					for _a in expr.args:
						if isinstance(_a, H.HBorrow) and getattr(_a, "source_written", False):
							_a.policy_class = "exempt"
					updated_types, had_autoborrow_error = ctx.apply_autoborrow_args(
						expr.args,
						arg_types,
						param_types,
						span=getattr(expr, "loc", Span()),
						synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
					)
					arg_types = list(updated_types)
					if had_autoborrow_error:
						return record_expr(expr, ctx.unknown_ty)
					for arg, want, have in zip(expr.args, param_types, arg_types):
						if have is not None and want != have and not _is_caused_unknown(ctx, arg, have):
							# Implicit reborrow: allow &mut T where &T is expected.
							have_def = ctx.type_table.get(have)
							want_def = ctx.type_table.get(want)
							if (have_def.kind is TypeKind.REF and want_def.kind is TypeKind.REF
									and have_def.ref_mut is True and want_def.ref_mut is False
									and have_def.param_types and want_def.param_types
									and have_def.param_types[0] == want_def.param_types[0]):
								continue
							diagnostics.append(_tc_diag(message=f"function value argument type mismatch (have {ctx.type_table.get(have).name}, expected {ctx.type_table.get(want).name})", severity="error", span=getattr(expr, "loc", Span())))
					if drift_debug.enabled("call_resolve"):
						print(f"[call_resolve] binding resolved name={expr.fn.name} csid={getattr(expr, 'callsite_id', None)} return={ret_type}", file=_debug_stderr)
					record_call_info(expr, param_types=param_types, return_type=ret_type, can_throw=fn_def.can_throw(), target=CallTarget.indirect(binding_id))
					return record_expr(expr, ret_type)
				if drift_debug.enabled("call"):
					try:
						print(f"[debug] call target not function (binding call) fn={expr.fn} module={current_module_name} binding_id={binding_id}", file=_debug_stderr)
					except Exception:
						pass
				# Independent argument primaries must surface even when the
				# call target itself is bad or causally suppressed: ONE
				# shared argument observation serving both the suppression
				# arm and the tripwire below (each returns; the FUNCTION
				# path above types args itself).  Bare lambda args are
				# skipped — without a callable target there is no context
				# to type them against, and an unconstrained-inference
				# error here would itself be a cascade.  Args whose FIRST
				# visit already produced a causal primary (marked node /
				# caused binding read) are skipped too: the pending-callee
				# consumer pre-types arguments, and re-visiting a diagnosed
				# arg would re-emit its primary.
				_arg_cause_q = getattr(ctx, "expr_unknown_is_caused", None)
				for _a in expr.args:
					if isinstance(_a, H.HLambda):
						continue
					if _arg_cause_q is not None and _arg_cause_q(_a):
						continue
					_type_user_arg(type_expr, _a)
				_cause_pred = getattr(ctx, "binding_unknown_cause", None)
				if fn_val_ty == ctx.unknown_ty and _cause_pred is not None and _cause_pred(binding_id):
					# Cascade suppression by EXACT causal provenance: THIS
					# callee binding's Unknown is explained by its own
					# already-diagnosed primary (rejected capturing lambda,
					# unknown name, propagated poison) — repeating "call
					# target is not a function value" over it is noise.  An
					# uncaused Unknown callee (or an absent predicate) falls
					# through to the tripwire below.  The call NODE inherits
					# the cause so a binding initialized from this result can
					# propagate it.
					_mark_cause = getattr(ctx, "mark_node_unknown_cause", None)
					if _mark_cause is not None:
						_mark_cause(getattr(expr, "node_id", None), "caused-callee-call")
					return record_expr(expr, ctx.unknown_ty)
				diagnostics.append(_tc_diag(message="call target is not a function value", severity="error", span=getattr(expr, "loc", Span())))
				return record_expr(expr, ctx.unknown_ty)
		_prior_info = ctx.recorded_call_info(expr) if expected_type is not None and ctx.recorded_call_info is not None else None
		_keeps_function = _prior_info is not None and _prior_info.target.kind is CallTargetKind.DIRECT and _prior_info.sig.user_ret_type == expected_type
		if expected_type is not None and not _keeps_function:
			ctor_res = resolve_unqualified_variant_ctor(_make_resolver_ctx(ctx, diagnostics=diagnostics, current_module_name=current_module_name, default_package=default_package, module_packages=module_packages, type_param_map=type_param_map, tc_diag=_tc_diag, fixed_width_allowed=_fixed_width_allowed, reject_zst_array=_reject_zst_array, pretty_type_name=_pretty_type_name, format_ctor_signature_list=_format_ctor_signature_list, instantiate_sig=_instantiate_sig, enforce_struct_requires=_enforce_struct_requires, ensure_field_visible=_ensure_field_visible, visible_modules_for_free_call=_visible_modules_for_free_call, module_ids_by_name=module_ids_by_name, visibility_provenance=visibility_provenance, infer=_infer, format_infer_failure=_format_infer_failure, lambda_can_throw=_lambda_can_throw), ctor_name=expr.fn.name, expected_type=expected_type, arg_exprs=list(expr.args), kw_pairs=kw_pairs, span=getattr(expr, "loc", None))
			if ctor_res is not None:
				_set_ctor_args(ctor_res)
				arg_exprs = list(expr.args)
				_payload_diag_base = len(diagnostics)
				arg_types = [_type_user_arg(type_expr, a) for a in arg_exprs]
				if not _retype_payloads(expr.fn.name, list(ctor_res.inst_params), arg_types, _payload_diag_base) or not _accept_variant_payloads(expr.fn.name, list(ctor_res.inst_params), arg_types):
					expr._defer_probe_hard_error = True  # diagnosed; a method call does not type it again
					return record_expr(expr, ctor_res.inst_return)
				record_call_info(expr, param_types=list(ctor_res.inst_params), return_type=ctor_res.inst_return, can_throw=False, target=CallTarget.constructor(ctor_res.inst_return, expr.fn.name, ctor_arg_field_indices=tuple(ctor_res.ctor_arg_field_indices)))
				return record_expr(expr, ctor_res.inst_return)
		if expected_type is None and getattr(expr.fn, "module_id", None):
			schema_map = getattr(ctx.type_table, "variant_schemas", {})
			candidate = None
			candidate_arm = None
			for _base_id, schema in getattr(schema_map, "items", lambda: [])():
				if getattr(schema, "module_id", None) != expr.fn.module_id:
					continue
				arm = next((a for a in getattr(schema, "arms", []) or [] if a.name == expr.fn.name), None)
				if arm is None:
					continue
				if schema.type_params:
					continue
				if candidate is not None:
					candidate = None
					candidate_arm = None
					break
				candidate = schema
				candidate_arm = arm
			if drift_debug.enabled("call_resolve") and expr.fn.name in ("Closed", "Cancelled", "Failed"):
				print(
					f"[call_resolve] HVar {expr.fn.name} module_id={expr.fn.module_id} candidate={getattr(candidate, 'name', None)}",
					file=_debug_stderr,
				)
			if candidate is not None:
				base_id = ctx.type_table.get_variant_base(module_id=candidate.module_id, name=candidate.name)
				if base_id is not None:
					inst = ctx.type_table.ensure_variant_instantiated(base_id, [])
					if candidate_arm is not None and not candidate_arm.fields:
						record_call_info(expr, param_types=[], return_type=inst, can_throw=False, target=CallTarget.constructor(inst, expr.fn.name, ctor_arg_field_indices=()))
						return record_expr(expr, inst)
					ctor_res = resolve_unqualified_variant_ctor(
						_make_resolver_ctx(
							ctx,
							diagnostics=diagnostics,
							current_module_name=current_module_name,
							default_package=default_package,
							module_packages=module_packages,
							type_param_map=type_param_map,
							tc_diag=_tc_diag,
							fixed_width_allowed=_fixed_width_allowed,
							reject_zst_array=_reject_zst_array,
							pretty_type_name=_pretty_type_name,
							format_ctor_signature_list=_format_ctor_signature_list,
							instantiate_sig=_instantiate_sig,
							enforce_struct_requires=_enforce_struct_requires,
							ensure_field_visible=_ensure_field_visible,
							visible_modules_for_free_call=_visible_modules_for_free_call,
							module_ids_by_name=module_ids_by_name,
							visibility_provenance=visibility_provenance,
							infer=_infer,
							format_infer_failure=_format_infer_failure,
							lambda_can_throw=_lambda_can_throw,
						),
						ctor_name=expr.fn.name,
						expected_type=inst,
						arg_exprs=list(expr.args),
						kw_pairs=kw_pairs,
						span=getattr(expr, "loc", None),
					)
					if ctor_res is not None:
						_set_ctor_args(ctor_res)
						record_call_info(
							expr,
							param_types=list(ctor_res.inst_params),
							return_type=ctor_res.inst_return,
							can_throw=False,
							target=CallTarget.constructor(ctor_res.inst_return, expr.fn.name, ctor_arg_field_indices=tuple(ctor_res.ctor_arg_field_indices)),
						)
						return record_expr(expr, ctor_res.inst_return)
		_exp_is_variant = False
		if expected_type is not None:
			_exp_is_variant = ctx.type_table.get(expected_type).kind is TypeKind.VARIANT
		if not _exp_is_variant:
			# An unqualified variant-constructor spelling (e.g. `Ok(v)` for
			# std.core.Result) used without a variant expectation — no
			# expected type at all, or a non-variant one (`throws -> Int`
			# does NOT supply an implicit Result expectation).  The
			# established ctor-context contract owns this rejection; falling
			# through produced an unhelpful "no matching overload for
			# function 'Ok'".  std.core arms (Result's Ok/Err, Optional's
			# Some/None) are recognized alongside current-module ones.
			#
			if _names_contextual_ctor():
				diagnostics.append(_tc_diag(message="E-CTOR-EXPECTED-TYPE: constructor calls require an expected variant type in v1", severity="error", span=getattr(expr, "loc", Span()), code="E-CTOR-EXPECTED-TYPE"))
				return record_expr(expr, ctx.unknown_ty)
		struct_base = ctx.type_table.get_struct_base(module_id=expr.fn.module_id or current_module_name, name=expr.fn.name)
		if struct_base is None:
			struct_base = ctx.type_table.get_nominal(kind=TypeKind.STRUCT, module_id=expr.fn.module_id or current_module_name, name=expr.fn.name)
		if struct_base is not None:
			struct_id = struct_base
			if call_type_arg_ids:
				struct_id = ctx.type_table.ensure_struct_template(struct_base, call_type_arg_ids) if any(ctx.type_table.has_typevar(t) for t in call_type_arg_ids) else ctx.type_table.ensure_struct_instantiated(struct_base, call_type_arg_ids)
			arg_exprs = list(expr.args)
			arg_types = [_type_user_arg(type_expr, a) for a in arg_exprs]
			for idx, arg in enumerate(arg_exprs):
				if isinstance(arg, H.HLambda):
					ty = arg_types[idx]
					if ty is None or ty == ctx.unknown_ty:
						arg_types[idx] = type_expr(arg)
			if kw_pairs and not arg_exprs:
				arg_types = list(kw_value_types)
			ctor_res = resolve_struct_ctor(_make_resolver_ctx(ctx, diagnostics=diagnostics, current_module_name=current_module_name, default_package=default_package, module_packages=module_packages, type_param_map=type_param_map, tc_diag=_tc_diag, fixed_width_allowed=_fixed_width_allowed, reject_zst_array=_reject_zst_array, pretty_type_name=_pretty_type_name, format_ctor_signature_list=_format_ctor_signature_list, instantiate_sig=_instantiate_sig, enforce_struct_requires=_enforce_struct_requires, ensure_field_visible=_ensure_field_visible, visible_modules_for_free_call=_visible_modules_for_free_call, module_ids_by_name=module_ids_by_name, visibility_provenance=visibility_provenance, infer=_infer, format_infer_failure=_format_infer_failure, lambda_can_throw=_lambda_can_throw), struct_id=struct_id, struct_name=expr.fn.name, arg_exprs=list(arg_exprs), arg_types=arg_types, kw_pairs=kw_pairs, expected_type=expected_type, type_arg_ids=call_type_arg_ids, allow_infer=True, call_type_args_span=call_type_args_span, span=getattr(expr, "loc", Span()))
			if ctor_res is _STRUCT_CTOR_ERRORED:
				# struct_ctor recognised the call AND its diagnostic is
				# already in the stream (e.g. a field type mismatch). Short-
				# circuit instead of falling through to free-fn / kwargs
				# resolution, which would tack on unrelated cascade noise
				# (e.g. "keyword arguments are only supported for ctors",
				# "no matching overload for function 'Holder'").
				_mark_unknown_cause(ctx, expr, "struct-ctor-rejected")
				return record_expr(expr, ctx.unknown_ty)
			if ctor_res is not None:
				_set_ctor_args(ctor_res)
				# `&T → T` coercion at struct ctor positional / kwarg
				# slots — symmetric with the variant-ctor handling
				# above (line ~5189).  Without this, `Holder(field =
				# s_ref)` where the field is `String` and the arg is
				# `&String` would silently miscompile via the same
				# raw-load-without-retain path that hit the variant
				# case.
				_inst_params_sc = list(ctor_res.inst_params)
				for _idx, _arg in enumerate(expr.args):
					if _idx >= len(expr.ctor_arg_field_indices):
						break
					_field_idx = expr.ctor_arg_field_indices[_idx]
					if _field_idx < 0 or _field_idx >= len(_inst_params_sc):
						continue
					_field_ty = _inst_params_sc[_field_idx]
					_arg_ty = arg_types[_idx] if _idx < len(arg_types) else None
					if ctx.ref_to_value_coerce_applies(_arg_ty, _field_ty):
						_rewritten = ctx.rewrite_ref_to_value(_arg, _field_ty)
						if _rewritten is not None:
							expr.args[_idx] = _rewritten
							if _idx < len(arg_types):
								arg_types[_idx] = _field_ty
				if drift_debug.enabled("call_resolve") and expr.fn.name in ("VirtualThread", "Busy", "Timeout", "Failed"):
					print(f"[call_resolve] struct/ctor resolved {expr.fn.name} csid={getattr(expr, 'callsite_id', None)} return={ctor_res.inst_return}", file=_debug_stderr)
				record_call_info(expr, param_types=_inst_params_sc, return_type=ctor_res.inst_return, can_throw=False, target=CallTarget.constructor_struct(ctor_res.inst_return, ctor_arg_field_indices=tuple(ctor_res.ctor_arg_field_indices)))
				return record_expr(expr, ctor_res.inst_return)
		# Whether the last failed resolution failed only on an argument whose error is already reported.
		failed_on_caused_arg = False
		def _resolve_free_call_with_require_local(*, name: str, module_name: str | None, arg_types: list[TypeId], call_type_args: list[TypeId] | None = None, call_type_args_span: Span | None = None, expected_type: TypeId | None = None) -> tuple[CallableDecl, CallableSignature, Subst | None, ResolutionError | None]:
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
			def _pick_most_specific_items(items: list[tuple], key_fn, require_info: dict[object, tuple[parser_ast.TraitExpr, dict[object, object], str, dict[TypeParamId, tuple[str, int]]]]) -> list[tuple]:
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
						formula = require_env_local.normalized(req_expr, subst=subst, default_module=def_mod, param_scope_map=scope_map)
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
			nonlocal failed_on_caused_arg
			failed_on_caused_arg = False
			def _matches_but_for_caused_args(params: list[TypeId]) -> bool:
				assumed = _assume_caused_args_match(ctx, expr.args, arg_types, params)
				return assumed is not None and (_args_match_params(params, assumed) or _can_borrow_coerce(params, assumed) or _can_ref_to_value_coerce(params, assumed))
			if callable_registry is None:
				raise ResolutionError(f"no matching overload for function '{name}' with args {_fmt_overload_args(ctx, arg_types)}")
			include_private = current_module if module_name is None else None
			candidates = callable_registry.get_free_candidates(name=name, visible_modules=_visible_modules_for_free_call(module_name), include_private_in=include_private)
			viable: list[tuple[CallableDecl, CallableSignature, Subst | None]] = []
			# Secondary `&T → T` / `&mut T → T` matches.  Promoted
			# to `viable` only when no strict/borrow candidates
			# exist, so exact `&T → &T` overloads always win.
			ref_value_only: list[tuple[CallableDecl, CallableSignature, Subst | None]] = []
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
					sig = _sig_from_decl_template(ctx, decl, current_module_name)
				if sig is None:
					if call_type_args:
						saw_registry_only_with_type_args = True
						continue
					params = list(decl.signature.param_types)
					result_type = decl.signature.result_type
					if len(params) != len(arg_types):
						continue
					# Substitute deferred-literal Unknown args with param types for matching.
					_match_args = list(arg_types)
					_local_arg_exprs = list(getattr(expr, "args", []) or [])
					for _di, _da in enumerate(_local_arg_exprs):
						if _di < len(_match_args) and _match_args[_di] == ctx.unknown_ty and getattr(_da, "defer_infer_diag", False) and _di < len(params):
							_match_args[_di] = params[_di]
					if _args_match_params(list(params), _match_args):
						viable.append((decl, CallableSignature(param_types=tuple(params), result_type=result_type), None))
					elif _can_borrow_coerce(list(params), arg_types):
						viable.append((decl, CallableSignature(param_types=tuple(params), result_type=result_type), None))
					elif _can_ref_to_value_coerce(list(params), arg_types):
						ref_value_only.append((decl, CallableSignature(param_types=tuple(params), result_type=result_type), None))
					elif _matches_but_for_caused_args(params):
						failed_on_caused_arg = True
					continue
				param_needs_resolve = sig.param_type_ids is None
				if not param_needs_resolve and sig.param_type_ids is not None:
					param_needs_resolve = any(p is None or p == ctx.unknown_ty for p in sig.param_type_ids)
				if param_needs_resolve and sig.param_types is not None:
					local_type_params = {p.name: p.id for p in sig.type_params}
					param_type_ids = [resolve_opaque_type(p, ctx.type_table, module_id=sig.module, type_params=local_type_params) for p in sig.param_types]
					sig = replace(sig, param_type_ids=param_type_ids)
				return_needs_resolve = sig.return_type_id is None
				if not return_needs_resolve and sig.return_type_id is not None:
					ret_def = ctx.type_table.get(sig.return_type_id)
					if sig.return_type_id == ctx.unknown_ty:
						return_needs_resolve = True
					elif ret_def.kind is TypeKind.STRUCT:
						base = ctx.type_table.struct_bases.get(sig.return_type_id)
						inst = ctx.type_table.get_struct_instance(sig.return_type_id)
						if inst is None and base is not None and base.type_params:
							return_needs_resolve = True
					elif ret_def.kind is TypeKind.INTERFACE:
						base = ctx.type_table.interface_bases.get(sig.return_type_id)
						inst = ctx.type_table.get_interface_instance(sig.return_type_id)
						if inst is None and base is not None and base.type_params:
							return_needs_resolve = True
					elif ret_def.kind is TypeKind.VARIANT:
						base = ctx.type_table.variant_schemas.get(sig.return_type_id)
						inst = ctx.type_table.get_variant_instance(sig.return_type_id)
						if inst is None and base is not None and base.type_params:
							return_needs_resolve = True
				if return_needs_resolve and sig.return_type is not None:
					local_type_params = {p.name: p.id for p in sig.type_params}
					ret_id = resolve_opaque_type(sig.return_type, ctx.type_table, module_id=sig.module, type_params=local_type_params)
					sig = replace(sig, return_type_id=ret_id)
				if sig.param_type_ids is None or sig.return_type_id is None:
					continue
				infer_arg_types = _borrow_infer_arg_types(list(sig.param_type_ids), arg_types)
				inst_arg_types = _coerce_args_for_params(list(sig.param_type_ids), infer_arg_types)
				req_for_infer = _require_for_fn(decl.fn_id) if decl.fn_id is not None else None
				inst_res = _instantiate_sig_with_subst(sig=sig, arg_types=inst_arg_types, expected_type=expected_type, explicit_type_args=call_type_args, allow_infer=True, require_expr=req_for_infer, diag_span=call_type_args_span, call_kind="free", call_name=name)
				needs_require_infer = False
				if inst_res.error and inst_res.error.kind is InferErrorKind.CANNOT_INFER:
					needs_require_infer = True
				elif inst_res.inst_return is not None and ctx.type_table.has_typevar(inst_res.inst_return):
					needs_require_infer = True
				elif inst_res.inst_params is not None and any(ctx.type_table.has_typevar(t) for t in inst_res.inst_params):
					needs_require_infer = True
				if needs_require_infer and not call_type_args:
					req_expr = _require_for_fn(decl.fn_id) if decl.fn_id is not None else None
					if req_expr is not None:
						type_params = list(getattr(sig, "type_params", []) or [])
						if type_params:
							name_to_idx = {tp.name: idx for idx, tp in enumerate(type_params)}
							id_to_idx = {tp.id: idx for idx, tp in enumerate(type_params)}
							inferred_args: list[TypeId | None] = [None for _ in type_params]
							if sig.param_type_ids:
								for idx, pty in enumerate(sig.param_type_ids):
									if idx >= len(inst_arg_types):
										break
									td = ctx.type_table.get(pty)
									if td.kind is TypeKind.TYPEVAR and td.type_param_id is not None:
										tp_idx = id_to_idx.get(td.type_param_id)
										if tp_idx is not None and inferred_args[tp_idx] is None:
											inferred_args[tp_idx] = inst_arg_types[idx]
							for atom in _extract_conjunctive_facts(req_expr):
								if not isinstance(atom, parser_ast.TraitIs):
									continue
								trait_name = getattr(atom.trait, "name", None)
								if trait_name not in _CALLBACK_FN_TRAIT_NAMES:
									continue
								subj_name = _subject_name(atom.subject)
								subj_idx = None
								if subj_name is not None and subj_name in name_to_idx:
									subj_idx = name_to_idx[subj_name]
								elif isinstance(atom.subject, TypeParamId) and atom.subject in id_to_idx:
									subj_idx = id_to_idx[atom.subject]
								if subj_idx is None:
									continue
								subj_ty = inferred_args[subj_idx]
								if subj_ty is None:
									continue
								subj_def = ctx.type_table.get(subj_ty)
								if subj_def.kind is not TypeKind.FUNCTION or not subj_def.param_types:
									continue
								ret_ty = subj_def.param_types[-1]
								trait_args = list(getattr(atom.trait, "args", []) or [])
								if not trait_args:
									continue
								arg0 = trait_args[0]
								arg0_name = getattr(arg0, "name", None)
								if arg0_name is not None and arg0_name in name_to_idx:
									tp_idx = name_to_idx[arg0_name]
									if inferred_args[tp_idx] is None:
										inferred_args[tp_idx] = ret_ty
							if all(arg is not None for arg in inferred_args):
								inst_res = _instantiate_sig_with_subst(
									sig=sig,
									arg_types=inst_arg_types,
									expected_type=expected_type,
									explicit_type_args=list(inferred_args),
									allow_infer=True,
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
					infer_failure = _infer_failure_beyond_caused_args(ctx, inst_res, expr.args, arg_types)
					if infer_failure is None:
						failed_on_caused_arg = True
					else:
						infer_failures.append(infer_failure)
					continue
				if inst_res.error:
					continue
				params = inst_res.inst_params
				result_type = inst_res.inst_return
				inst_subst = inst_res.subst
				if len(params) != len(arg_types):
					continue
				_match_args2 = list(arg_types)
				for _di2, _da2 in enumerate(expr.args):
					if _di2 < len(_match_args2) and _match_args2[_di2] == ctx.unknown_ty and getattr(_da2, "defer_infer_diag", False) and _di2 < len(params):
						_match_args2[_di2] = params[_di2]
				if _args_match_params(list(params), _match_args2):
					viable.append((decl, CallableSignature(param_types=tuple(params), result_type=result_type), inst_subst))
				elif _can_borrow_coerce(list(params), arg_types):
					viable.append((decl, CallableSignature(param_types=tuple(params), result_type=result_type), inst_subst))
				elif _can_ref_to_value_coerce(list(params), arg_types):
					# Secondary `&T → T` / `&mut T → T` coercion.  Only
					# kept as a fallback below — exact `&T → &T` /
					# `T → &T` matches must win.  Collected separately
					# so we can drop these if any strict viable exists.
					ref_value_only.append((decl, CallableSignature(param_types=tuple(params), result_type=result_type), inst_subst))
				elif _matches_but_for_caused_args(list(params)):
					failed_on_caused_arg = True
			if not viable and ref_value_only:
				viable = ref_value_only
			if viable:
				failed_on_caused_arg = False
			if not viable:
				if call_type_args:
					if type_arg_counts:
						exp = ", ".join(str(n) for n in sorted(type_arg_counts))
						raise ResolutionError(f"type argument count mismatch for '{name}': expected one of ({exp}), got {len(call_type_args)}", span=call_type_args_span)
					if saw_typed_nongeneric_with_type_args:
						raise ResolutionError(f"type arguments require a generic signature for function '{name}'", span=call_type_args_span)
					if saw_registry_only_with_type_args:
						raise ResolutionError(f"type arguments require a typed signature for function '{name}'", span=call_type_args_span)
					raise ResolutionError(f"no matching overload for function '{name}' with provided type arguments")
				if saw_infer_incomplete and infer_failures:
					failure = infer_failures[0]
					ctx_fail = failure.context or InferContext(call_kind="free", call_name=name, span=call_type_args_span or Span(), type_param_ids=[], type_param_names={}, param_types=[], param_names=None, return_type=None, arg_types=[])
					msg, notes = _format_infer_failure(ctx_fail, failure)
					raise ResolutionError(msg, span=call_type_args_span, notes=notes, code=_infer_failure_code(failure))
				if saw_infer_incomplete:
					ctx_fail = InferContext(call_kind="free", call_name=name, span=call_type_args_span or Span(), type_param_ids=[], type_param_names={}, param_types=[], param_names=None, return_type=None, arg_types=[])
					res = InferResult(ok=False, subst=None, inst_params=None, inst_return=None, error=InferError(kind=InferErrorKind.CANNOT_INFER), context=ctx_fail)
					msg, notes = _format_infer_failure(ctx_fail, res)
					raise ResolutionError(msg, span=call_type_args_span, notes=notes, code=_infer_failure_code(res))
					raise ResolutionError(f"no matching overload for function '{name}' with args {_fmt_overload_args(ctx, arg_types)}{_iface_ref_widen_hint(ctx, candidates, arg_types)}")
			world = None
			applicable: list[tuple[CallableDecl, CallableSignature, Subst | None]] = []
			require_rejected: list[tuple[CallableDecl, CallableSignature, Subst | None]] = []
			require_info: dict[object, tuple[parser_ast.TraitExpr, dict[object, object], str, dict[TypeParamId, tuple[str, int]]]] = {}
			require_failures: list[ProofFailure] = []
			for decl, sig_inst, inst_subst in viable:
				cand_key = decl.fn_id if decl.fn_id is not None else ("callable", decl.callable_id)
				fn_id_local = decl.fn_id
				if fn_id_local is None:
					applicable.append((decl, sig_inst, inst_subst))
					continue
				world = global_trait_world or visible_trait_world
				req = _require_for_fn(fn_id_local)
				if req is None:
					applicable.append((decl, sig_inst, inst_subst))
					continue
				if any(isinstance(a, H.HLambda) for a in expr.args):
					atoms = _extract_conjunctive_facts(req)
					if atoms and all(isinstance(a, parser_ast.TraitIs) and getattr(a.trait, "name", None) in _CALLBACK_FN_TRAIT_NAMES for a in atoms):
						applicable.append((decl, sig_inst, inst_subst))
						continue
				subjects: set[object] = set()
				_collect_trait_subjects(req, subjects)
				subst: dict[object, object] = {}
				sig_local = signatures_by_id.get(decl.fn_id) if decl.fn_id is not None and signatures_by_id is not None else None
				if sig_local is None:
					sig_local = _sig_from_decl_template(ctx, decl, current_module_name)
				if sig_local and getattr(sig_local, "type_params", None) and inst_subst is not None:
					type_params = list(getattr(sig_local, "type_params", []) or [])
					# Bind every instantiated type parameter, not just
					# those that appear as require-clause subjects: a
					# type parameter can also appear as a trait argument
					# (`F is core.Fn1<A, R>`).
					for idx, tp in enumerate(type_params):
						if idx < len(inst_subst.args):
							key = _normalize_type_key(type_key_from_typeid(ctx.type_table, inst_subst.args[idx]))
							subst[tp.id] = key
							subst[tp.name] = key
				if sig_local and getattr(sig_local, "type_params", None) and sig_local.param_type_ids:
					type_params = list(getattr(sig_local, "type_params", []) or [])
					type_param_ids = {tp.id for tp in type_params}
					for idx, pty in enumerate(sig_local.param_type_ids):
						if idx >= len(arg_types):
							break
						pdef = ctx.type_table.get(pty)
						if pdef.kind is not TypeKind.TYPEVAR or pdef.type_param_id not in type_param_ids:
							continue
						tp_id = pdef.type_param_id
						tp_name = next((tp.name for tp in type_params if tp.id == tp_id), None)
						if tp_id in subst or (tp_name is not None and tp_name in subst):
							continue
						key = _normalize_type_key(type_key_from_typeid(ctx.type_table, arg_types[idx]))
						subst[tp_id] = key
						if tp_name is not None:
							subst[tp_name] = key
				if sig_local and sig_local.param_names:
					for idx, pname in enumerate(sig_local.param_names):
						if pname in subst:
							continue
						if pname in subjects and idx < len(arg_types):
							key = _normalize_type_key(type_key_from_typeid(ctx.type_table, arg_types[idx]))
							subst[pname] = key
				if world is None:
					continue
				env = TraitEnv(default_module=fn_id_local.module or current_module_name, default_package=default_package, module_packages=module_packages or {}, assumed_true=set(fn_require_assumed), type_table=ctx.type_table)
				res = prove_expr(world, env, subst, req)
				if res.status is ProofStatus.PROVED:
					applicable.append((decl, sig_inst, inst_subst))
					scope_map = _param_scope_map(sig_local)
					require_info[cand_key] = (req, subst, fn_id_local.module or current_module_name, scope_map)
				else:
					if res.status is ProofStatus.UNKNOWN:
						if _require_unknown_defer(ctx, arg_types=arg_types, type_arg_ids=type_arg_ids):
							applicable.append((decl, sig_inst, inst_subst))
							scope_map = _param_scope_map(sig_local)
							require_info[cand_key] = (req, subst, fn_id_local.module or current_module_name, scope_map)
							continue
					saw_require_failed = True
					unmet = _unmet_beyond_caused_args(ctx, req, world=world, env=env, subst=subst, sig=sig_local, arg_exprs=expr.args, arg_types=arg_types)
					if unmet is None:
						failed_on_caused_arg = True
					elif unmet is not req:
						req, res = unmet, prove_expr(world, env, subst, unmet)
					origin = ObligationOrigin(kind=ObligationOriginKind.CALLEE_REQUIRE, label=f"function '{name}'", span=Span.from_loc(getattr(req, "loc", None)))
					failure = _require_failure(req_expr=req, subst=subst, origin=origin, span=call_type_args_span or Span(), env=env, world=world, result=res)
					if failure is not None:
						require_failures.append(failure)
					require_rejected.append((decl, sig_inst, inst_subst))
			if not applicable:
				if saw_require_failed and require_rejected:
					require_failure_error: ResolutionError | None = None
					failure = _pick_best_failure(require_failures)
					if failure is not None:
						require_failure_error = ResolutionError(_format_failure_message(failure), code=_failure_code(failure), span=call_type_args_span, notes=ctx.requirement_notes(failure) if ctx.requirement_notes is not None else list(getattr(failure.obligation, "notes", []) or []))
					else:
						require_failure_error = ResolutionError(f"trait requirements not met for function '{name}'")
					winners = _pick_most_specific_items(require_rejected, lambda item: _candidate_key_for_decl(item[0]), require_info)
					if len(winners) != 1:
						return require_rejected[0][0], require_rejected[0][1], require_rejected[0][2], require_failure_error
					return winners[0][0], winners[0][1], winners[0][2], require_failure_error
				if saw_require_failed:
					failure = _pick_best_failure(require_failures)
					if failure is not None:
						raise ResolutionError(_format_failure_message(failure), code=_failure_code(failure), span=call_type_args_span, notes=ctx.requirement_notes(failure) if ctx.requirement_notes is not None else list(getattr(failure.obligation, "notes", []) or []))
					raise ResolutionError(f"trait requirements not met for function '{name}'")
				raise ResolutionError(f"no matching overload for function '{name}' with args {_fmt_overload_args(ctx, arg_types)}{_iface_ref_widen_hint(ctx, candidates, arg_types)}")
			applicable = _dedupe_by_key(applicable, lambda item: _candidate_key_for_decl(item[0]))
			if len(applicable) == 1:
				return applicable[0][0], applicable[0][1], applicable[0][2], None
			winners = _pick_most_specific_items(applicable, lambda item: _candidate_key_for_decl(item[0]), require_info)
			if len(winners) != 1:
				raise ResolutionError(f"ambiguous call to function '{name}' with args {_fmt_overload_args(ctx, arg_types)}")
			return winners[0][0], winners[0][1], winners[0][2], None
		if call_kwargs_issues("constructors", kw_pairs):
			first = (kw_pairs or [None])[0]
			diagnostics.append(_tc_diag(message="keyword arguments are only supported for constructors in v1", severity="error", span=_best_effort_span(first, expr)))
			return record_expr(expr, ctx.unknown_ty)
		arg_types: list[TypeId | None] = []
		lambda_arg_indices: list[int] = []
		# Pre-scan: propagate expected Callback types to explicit callbackN(lambda)
		# args so the inner lambda gets concrete param types from the outer call
		# context. Without this, callback2(|req, ctx| ...) inside add_route(...)
		# leaves the lambda params as Unknown.
		_CB_NAMES_PRE = _CALLBACK_INTRINSIC_NAMES
		_CB_IFACE_NAMES = _CALLBACK_IFACE_NAMES
		if ctx.callable_registry is not None and any(
			isinstance(a, H.HCall) and isinstance(getattr(a, "fn", None), H.HVar) and a.fn.name in _CB_NAMES_PRE
			for a in expr.args
		):
			# Try to find the expected Callback type from function candidates.
			# If all candidates agree on the param type at a given index,
			# propagate it as expected_type_hint to the callbackN HCall.
			_pre_cands = list(ctx.callable_registry.get_free_candidates_unscoped(name=expr.fn.name))
			for idx, arg in enumerate(expr.args):
				if not isinstance(arg, H.HCall):
					continue
				if not isinstance(getattr(arg, "fn", None), H.HVar):
					continue
				if arg.fn.name not in _CB_NAMES_PRE:
					continue
				# Find the unique expected param type across all candidates.
				_expected_pty: TypeId | None = None
				_ambiguous = False
				for _pc in _pre_cands:
					_ps = _pc.signature
					if _ps is None or not _ps.param_types or idx >= len(_ps.param_types):
						continue
					_pty = _ps.param_types[idx]
					_ptd = ctx.type_table.get(_pty)
					if _ptd.kind is not TypeKind.INTERFACE or _ptd.name not in _CB_IFACE_NAMES:
						continue
					if _expected_pty is None:
						_expected_pty = _pty
					elif _expected_pty != _pty:
						_ambiguous = True
						break
				if _expected_pty is not None and not _ambiguous:
					# Only propagate if the Callback type has fully concrete
					# type args (no type variables). Generic callbacks like
					# Callback0<T> from spawn_cb<T> must not be propagated —
					# the type vars aren't resolved yet.
					_inst = ctx.type_table.get_interface_instance(_expected_pty)
					if _inst is not None and _inst.type_args and not any(ctx.type_table.has_typevar(ta) for ta in _inst.type_args):
						arg.expected_type_hint = _expected_pty
		# Candidate-driven concretization of bare HLambda args: for
		# each HLambda whose unique candidate parameter at that index
		# is a concrete `Callback*` / `CallbackThrow*` interface, derive
		# `(param_types, ret_ty, can_throw)` from the interface's type
		# args and use it as the expected function type for pre-typing.
		# Without this, untyped lambda params (`|req, ctx| => ...`)
		# would be pre-typed with `Fn(Unknown, Unknown) throws -> Unknown`,
		# leaving the lambda body type-checked with Unknown args and
		# emitting bogus "no matching overload" diagnostics that survive
		# the fallback wrap path.  Mirrors the explicit-wrap pre-scan
		# above (for `core.callback{N}(lambda)` HCall args) but for
		# bare lambdas.
		_lambda_pre_cands = list(ctx.callable_registry.get_free_candidates_unscoped(name=expr.fn.name)) if ctx.callable_registry is not None else []
		for idx, arg in enumerate(expr.args):
			if isinstance(arg, H.HLambda):
				lambda_arg_indices.append(idx)
				arg.allow_capture_invoke = True
				fallback_params: list[TypeId] = []
				for p in arg.params:
					if getattr(p, "type", None) is None:
						fallback_params.append(ctx.unknown_ty)
						continue
					try:
						fallback_params.append(resolve_opaque_type(p.type, ctx.type_table, module_id=current_module_name))
					except Exception:
						fallback_params.append(ctx.unknown_ty)
				if getattr(arg, "ret_type", None) is not None:
					try:
						ret_ty = resolve_opaque_type(arg.ret_type, ctx.type_table, module_id=current_module_name)
					except Exception:
						ret_ty = ctx.unknown_ty
				else:
					ret_ty = ctx.unknown_ty
				# Candidate-driven override.  Two axes, with different
				# uniqueness rules:
				#   (a) the wrap's `(arity, is_throw)` kind — derived from
				#       the interface BASE name; safe to share across
				#       overloads.  (Pre-typing doesn't construct the wrap,
				#       but tracking ambiguity here mirrors the fallback.)
				#   (b) the EXACT `param_ty` used to drive the lambda's
				#       expected `(param_types, ret_ty)` — must be unique,
				#       because two `CallbackThrow2<...>` overloads with
				#       different concrete arg/return types would otherwise
				#       silently concretize toward the first one seen.
				# If the param_ty is not unique, we fall through to the
				# lambda's own annotations and let overload resolution
				# emit the existing diagnostic.
				_cand_kind: tuple[int, bool] | None = None
				_cand_pty: TypeId | None = None
				_cand_kind_ambiguous = False
				_cand_pty_ambiguous = False
				for _pc in _lambda_pre_cands:
					_ps = _pc.signature
					if _ps is None or not _ps.param_types or idx >= len(_ps.param_types):
						continue
					_pty = _ps.param_types[idx]
					# Use the permissive kind detector here: the
					# `(arity, can_throw)` tuple is determined by the
					# interface BASE NAME (`Callback0` vs
					# `CallbackThrow0`) and is well-defined even when
					# the interface's type-args contain typevars
					# (e.g. `Callback0<T>` from generic
					# `conc.spawn<T>(cb: Callback0<T>)`).  The strict
					# `_callback_param_kind` would return None on any
					# typevar-bearing instance, leaving `_cand_kind`
					# None and forcing the fallback at line ~5983 to
					# default to `can_throw=True` — which silently flips
					# nothrow Callback inference to throws inside
					# generic call sites.  The concretization branch
					# below (line ~5960+) keeps using a separate
					# typevar gate, so this change does NOT widen
					# concretization to typevar-bearing instances —
					# only the kind/throwability detection.
					# Bug R1, 0.31.40.
					_k = _callback_param_kind_permissive(ctx.type_table, _pty)
					if _k is None:
						continue
					if _cand_kind is None:
						_cand_kind = _k
						_cand_pty = _pty
					else:
						if _cand_kind != _k:
							_cand_kind_ambiguous = True
						if _cand_pty != _pty:
							_cand_pty_ambiguous = True
						if _cand_kind_ambiguous and _cand_pty_ambiguous:
							break
				if (
					(not _cand_kind_ambiguous)
					and (not _cand_pty_ambiguous)
					and _cand_kind is not None
					and _cand_pty is not None
					and len(arg.params) == _cand_kind[0]
				):
					_inst_pre = ctx.type_table.get_interface_instance(_cand_pty)
					if _inst_pre is not None and len(_inst_pre.type_args) == _cand_kind[0] + 1 and not any(ctx.type_table.has_typevar(_ta) for _ta in _inst_pre.type_args):
						fallback_params = list(_inst_pre.type_args[:_cand_kind[0]])
						ret_ty = _inst_pre.type_args[_cand_kind[0]]
						arg_expected_type = ctx.type_table.ensure_function(fallback_params, ret_ty, can_throw=_cand_kind[1])
						arg.expected_fn_inferred = True
						arg_types.append(_type_user_arg(type_expr, arg, arg_expected_type))
						continue
				# Generic-Callback fallback: the candidate's `(arity,
				# can_throw)` kind is determined by the interface BASE
				# NAME (`Callback0` vs `CallbackThrow0`), not by its
				# type-args.  Even when the type-args contain typevars
				# and we can't resolve concrete `(param_types, ret_ty)`,
				# the `can_throw` bit is known from `_cand_kind[1]`.
				# Bug R1, 0.31.40: hardcoded `can_throw=True` here
				# silently flipped nothrow Callback inference to throws
				# during pre-typing of generic spawns
				# (`conc.spawn<T>(cb: Callback0<T>)`); my 0.31.38
				# lambda-boundary fix faithfully propagated the lie into
				# the lambda body via `expected_fn[2]`, so unannotated
				# Result-returning calls inside `conc.spawn(|| => {
				# val _ = conc.sleep(...); ... })` got auto-try'd, and
				# downstream `match cr { Ok... }` collapsed.
				_fb_can_throw = bool(_cand_kind[1]) if _cand_kind is not None else True
				arg_expected_type = ctx.type_table.ensure_function(fallback_params, ret_ty, can_throw=_fb_can_throw)
				arg.expected_fn_inferred = True
				arg_types.append(_type_user_arg(type_expr, arg, arg_expected_type))
			elif isinstance(arg, (H.HCall, getattr(H, "HInvoke", ()))):
				# `f()(x)` is an HInvoke, which has a `callee` and no `fn`.
				arg.defer_infer_diag = isinstance(arg, H.HCall) and isinstance(arg.fn, H.HQualifiedMember)
				arg_types.append(_type_user_arg(type_expr, arg))
			elif isinstance(arg, (H.HMapLiteral, H.HArrayLiteral)):
				arg.defer_infer_diag = True
				arg_types.append(_type_user_arg(type_expr, arg))
			else:
				arg_types.append(_type_user_arg(type_expr, arg))
		for idx, arg in enumerate(expr.args):
			if isinstance(arg, H.HLambda):
				# Gated retry: skip if the candidate-driven path above
				# (lines ~5896-5969) already handed the lambda a real
				# `expected_type`. Pass 1 returning Unknown there means
				# the body had a real error (e.g. throws-mismatch against
				# a nothrow CallbackN parameter); retrying with
				# `expected_type=None` rebinds every param to Unknown and
				# the body re-type-checks against Unknown receivers,
				# producing a flood of cascading "field access requires
				# struct value" / "Ref<Unknown>" / "no matching method
				# ... receiver Unknown" diagnostics that mask the precise
				# upstream error. Surfaced 2026-04-29 by bookkeeper /
				# web-rest 0.4.0 middleware report.
				if getattr(arg, "expected_fn_inferred", False):
					continue
				ty = arg_types[idx]
				if ty is None or ty == ctx.unknown_ty:
					arg_types[idx] = type_expr(arg)
		def _wrap_explicit_capture_callbacks() -> bool:
			# Fallback wrap path: invoked when the initial free-fn
			# resolution fails.  Walks each lambda / fn-typed arg
			# and wraps it with the implicit `core.callback{N}` /
			# `core.callback_throw{N}` thunk so a second resolution
			# attempt can match it against a `Callback*` /
			# `CallbackThrow*` parameter.
			#
			# Dispatch authority is the candidate parameter type,
			# not the lambda body's throws-ness.  Two axes are
			# tracked independently against the function's
			# candidate signatures (per-loop detail in the inner
			# block below):
			#
			#   (a) wrap kind `(arity, is_throw)` — derived from
			#       the interface BASE name via
			#       `_callback_param_kind_permissive`.  Permissive
			#       so generic `Callback*<T>` candidates (e.g.
			#       `spawn_cb<T>(cb: Callback0<T>)`) still drive
			#       the right wrap.  If kinds disagree across
			#       candidates we skip the wrap and let the
			#       existing "no matching overload" diagnostic
			#       fire.
			#
			#   (b) `expected_type_hint` / `expected_type` for
			#       inner-lambda concretization — requires the
			#       EXACT `param_ty` to be unique across
			#       same-kind candidates AND to be typevar-free.
			#       If multiple same-kind overloads differ in
			#       concrete arg/return types, we still wrap
			#       (legacy behavior) but skip expected-type
			#       propagation so the lambda is not silently
			#       locked to one overload's concrete types;
			#       the second resolution pass then surfaces
			#       the standard ambiguity diagnostic.
			changed = False
			_cands = list(ctx.callable_registry.get_free_candidates_unscoped(name=expr.fn.name)) if ctx.callable_registry is not None else []
			for idx, arg in enumerate(expr.args):
				arg_ty = arg_types[idx] if idx < len(arg_types) else None
				if not isinstance(arg, H.HLambda):
					if arg_ty is None:
						continue
					arg_def = ctx.type_table.get(arg_ty)
					if arg_def.kind is not TypeKind.FUNCTION or not arg_def.param_types:
						continue
				# Param-type-driven dispatch.  Two axes, with different
				# uniqueness rules — bug fix follow-up to the 2026-04-27
				# LANGUAGE_BUG patch (see helper header comment):
				#
				# (a) wrap kind `(arity, is_throw)` — derived via
				#     `_callback_param_kind_permissive` from the interface's
				#     BASE name only.  Safe to share across overloads, and
				#     deliberately permissive so generic `Callback*<T>` from
				#     candidates like `spawn_cb<T>(cb: Callback0<T>)` still
				#     drives the right wrap (legacy wrap-everything behavior
				#     for typevar-bearing instances is preserved).
				#
				# (b) `expected_type_hint` / `expected_type` propagation —
				#     requires the EXACT `param_ty` to be unique across all
				#     candidates that contributed to the wrap kind.  Two
				#     `CallbackThrow2<...>` overloads with different concrete
				#     arg/return types share the same kind; propagating the
				#     first-seen `param_ty` would silently concretize the
				#     lambda toward one overload.  When `param_ty` is not
				#     unique, we still wrap (legacy behavior) but skip
				#     expected-type propagation and let the second resolution
				#     pass disambiguate via the standard overload diagnostic.
				_kind: tuple[int, bool] | None = None
				_kind_param_ty: TypeId | None = None
				_kind_ambiguous = False
				_pty_ambiguous = False
				for _pc in _cands:
					_ps = _pc.signature
					if _ps is None or not _ps.param_types or idx >= len(_ps.param_types):
						continue
					_pty = _ps.param_types[idx]
					_k = _callback_param_kind_permissive(ctx.type_table, _pty)
					if _k is None:
						continue
					if _kind is None:
						_kind = _k
						_kind_param_ty = _pty
					else:
						if _kind != _k:
							_kind_ambiguous = True
						if _kind_param_ty != _pty:
							_pty_ambiguous = True
						if _kind_ambiguous and _pty_ambiguous:
							break
				if _kind_ambiguous or _kind is None:
					# No unique wrap kind at this index — skip the wrap; the
					# existing "no matching overload" diagnostic will fire on
					# the unresolved arg.
					continue
				_arity, _is_throw = _kind
				if isinstance(arg, H.HLambda):
					_arg_arity = len(arg.params)
				else:
					_arg_arity = len(arg_def.param_types) - 1
				if _arg_arity != _arity:
					continue
				# Propagate the resolved `Callback*` interface as the
				# expected type only when (1) it is unique across all
				# same-kind candidates and (2) its type-args are concrete
				# (typevar-bearing generic `Callback*<T>` cannot drive
				# concretization — type-arg inference happens during the
				# second `_resolve_free_call_with_require_local` pass).
				_concrete_param_ty = (
					_kind_param_ty
					if _kind_param_ty is not None
					and not _pty_ambiguous
					and not ctx.type_table.has_typevar(_kind_param_ty)
					else None
				)
				cb_call = _implicit_callback_wrap(
					ctx,
					arg=arg,
					callback_arity=_arity,
					is_throw=_is_throw,
					expected_type_hint=_concrete_param_ty,
				)
				expr.args[idx] = cb_call
				if _concrete_param_ty is not None:
					arg_types[idx] = type_expr(cb_call, expected_type=_concrete_param_ty, used_as_value=False)
				else:
					arg_types[idx] = type_expr(cb_call, used_as_value=False)
				changed = True
			return changed
		try:
			decl, sig_inst, inst_subst, require_error = _resolve_free_call_with_require_local(name=expr.fn.name, module_name=expr.fn.module_id, arg_types=arg_types, call_type_args=call_type_arg_ids, call_type_args_span=call_type_args_span, expected_type=expected_type)
		except ResolutionError as err:
			if expected_type is not None and lambda_arg_indices and str(err).startswith("cannot infer type arguments"):
				alt_arg_types = list(arg_types)
				for idx in lambda_arg_indices:
					if idx < len(alt_arg_types):
						alt_arg_types[idx] = ctx.unknown_ty
				try:
					decl, sig_inst, inst_subst, require_error = _resolve_free_call_with_require_local(name=expr.fn.name, module_name=expr.fn.module_id, arg_types=alt_arg_types, call_type_args=call_type_arg_ids, call_type_args_span=call_type_args_span, expected_type=expected_type)
					arg_types = alt_arg_types
				except ResolutionError:
					pass
				else:
					err = None
			if err is None:
				pass
			elif getattr(expr, "defer_infer_diag", False) and str(err).startswith("cannot infer type arguments"):
				fallback_params = [t if t is not None else ctx.unknown_ty for t in arg_types]
				record_call_info(expr, param_types=fallback_params, return_type=ctx.unknown_ty, can_throw=False, target=CallTarget.indirect(expr.node_id))
				return record_expr(expr, ctx.unknown_ty)
			elif _wrap_explicit_capture_callbacks():
				try:
					decl, sig_inst, inst_subst, require_error = _resolve_free_call_with_require_local(name=expr.fn.name, module_name=expr.fn.module_id, arg_types=arg_types, call_type_args=call_type_arg_ids, call_type_args_span=call_type_args_span, expected_type=expected_type)
				except ResolutionError as err2:
					if getattr(expr, "defer_infer_diag", False) and str(err2).startswith("cannot infer type arguments"):
						fallback_params = [t if t is not None else ctx.unknown_ty for t in arg_types]
						record_call_info(expr, param_types=fallback_params, return_type=ctx.unknown_ty, can_throw=False, target=CallTarget.indirect(expr.node_id))
						return record_expr(expr, ctx.unknown_ty)
					_mark_unknown_cause(ctx, expr, "call-unresolved")
					if failed_on_caused_arg:
						return record_expr(expr, ctx.unknown_ty)
					diagnostics.append(_tc_diag(message=str(err2), severity="error", span=getattr(expr, "loc", Span()), notes=list(getattr(err2, "notes", []) or []), code=getattr(err2, "code", None)))
					return record_expr(expr, ctx.unknown_ty)
			else:
				_mark_unknown_cause(ctx, expr, "call-unresolved")
				if failed_on_caused_arg:
					return record_expr(expr, ctx.unknown_ty)
				diagnostics.append(_tc_diag(message=str(err), severity="error", span=getattr(expr, "loc", Span()), notes=list(getattr(err, "notes", []) or []), code=getattr(err, "code", None)))
				return record_expr(expr, ctx.unknown_ty)
		if require_error is not None and not failed_on_caused_arg:
			diagnostics.append(_tc_diag(message=str(require_error), severity="error", span=getattr(expr, "loc", Span()), notes=list(getattr(require_error, "notes", []) or []), code=getattr(require_error, "code", None)))
		# Stage 3 direct `conc.arc<T=Interface>(...)` rejection.  The
		# stdlib `fn arc<T>(value: T) nothrow -> Arc<T>` body
		# constructs a thin `{buf}` `ArcBox<T>` — structurally
		# incompatible with the fat `{ctrl, data, vtable}` layout
		# specialization that fires for `Arc<I>` once
		# `STAGE3_FAT_ARC_ACTIVE` is on.  Let the thin construction
		# through and the result would be a value whose runtime
		# layout disagrees with the sink type.  Reject at call-site
		# resolution and direct users to the correct shape:
		# `arc(concrete).as_interface<type I>()`.
		if sig_inst is not None and decl.fn_id is not None:
			_fid = decl.fn_id
			if (getattr(_fid, "module", None) == "std.core.arc"
					and getattr(_fid, "name", None) == "arc"):
				_ret_ty = getattr(sig_inst, "result_type", None)
				if _ret_ty is not None and ctx.type_table.is_arc_interface_view_instance(_ret_ty):
					_inst = ctx.type_table.get_struct_instance(_ret_ty)
					_iface_ty = _inst.type_args[0] if (_inst is not None and _inst.type_args) else None
					_iface_def = ctx.type_table.get(_iface_ty) if _iface_ty is not None else None
					_iface_name = getattr(_iface_def, "name", None) or "<interface>"
					diagnostics.append(_tc_diag(
						message=(
							f"`conc.arc<T>(value)` cannot be called with T = interface '{_iface_name}'. "
							f"Use `conc.arc(concrete).as_interface<type {_iface_name}>()` instead — "
							f"the two-step form is the only construction path for a fat "
							f"`Arc<{_iface_name}>` handle."
						),
						code="E_ARC_OF_INTERFACE_DIRECT",
						severity="error",
						span=getattr(expr, "loc", Span()),
					))
					return record_expr(expr, ctx.unknown_ty)
		if ctx.record_call_resolution is not None:
			ctx.record_call_resolution(expr, decl)
		if sig_inst is not None:
			# Precompute which param indices have Fn*-trait bounds so TP4
			# can keep allow_capture_invoke=True only for those params.
			_fn_bounded_params: set[int] = set()
			if decl.fn_id is not None:
				_req_pre = _require_for_fn(decl.fn_id)
				if _req_pre is not None:
					_sig_pre = ctx.signatures_by_id.get(decl.fn_id) if ctx.signatures_by_id is not None else None
					_ptids_pre = list(getattr(_sig_pre, "param_type_ids", []) or []) if _sig_pre is not None else None
					_FN_TRAITS = (_CALLBACK_FN_TRAIT_NAMES | frozenset(r["fn_throw_trait"] for r in _CALLBACK_ROWS))
					if _ptids_pre is not None:
						for _atom in _extract_conjunctive_facts(_req_pre):
							if not isinstance(_atom, parser_ast.TraitIs):
								continue
							if getattr(_atom.trait, "name", None) not in _FN_TRAITS:
								continue
							_sn = _subject_name(_atom.subject)
							_sid = _atom.subject if isinstance(_atom.subject, TypeParamId) else None
							if _sn is None and _sid is None:
								continue
							for _pi, _tid in enumerate(_ptids_pre):
								_td = ctx.type_table.get(_tid)
								if _td.kind is not TypeKind.TYPEVAR:
									continue
								_tp_id = _td.type_param_id
								if _sid is not None and _tp_id == _sid:
									_fn_bounded_params.add(_pi)
									break
								if _sn is not None:
									if ctx.type_param_names and _tp_id in ctx.type_param_names and ctx.type_param_names[_tp_id] == _sn:
										_fn_bounded_params.add(_pi)
										break
									for _tp in list(getattr(_sig_pre, "type_params", []) or []):
										if _tp.id == _tp_id and _tp.name == _sn:
											_fn_bounded_params.add(_pi)
											break
			for idx, arg in enumerate(expr.args):
				if not isinstance(arg, H.HLambda):
					continue
				if idx >= len(sig_inst.param_types):
					continue
				param_ty = sig_inst.param_types[idx]
				param_def = ctx.type_table.get(param_ty)
				if param_def.kind is not TypeKind.FUNCTION:
					continue
				# For Fn-trait-bounded generic params with captures (any kind),
				# keep allow_capture_invoke=True. Borrowed captures are validated
				# by the borrow checker (SCOPED promotion). Copy/move captures
				# are auto-wrapped in callback_N() by TP5 (B2 path).
				_has_any_caps = bool(getattr(arg, "explicit_captures", None))
				if not (_has_any_caps and idx in _fn_bounded_params):
					arg.allow_capture_invoke = False
				arg.expected_fn_inferred = True
				arg.expected_type_from_require = param_ty
				arg_types[idx] = _type_user_arg(type_expr, arg, param_ty)
			# Re-type explicit callbackN(lambda) args with the expected
			# Callback type so the lambda inside gets concrete param types.
			# Without this, callback2(|req, ctx| ...) inside add_route(...)
			# leaves the lambda params as Unknown because callback2 is generic
			# and the expected type wasn't available during initial arg typing.
			_CB_NAMES = _CALLBACK_INTRINSIC_NAMES
			for idx, arg in enumerate(expr.args):
				if not isinstance(arg, H.HCall):
					continue
				if not isinstance(getattr(arg, "fn", None), H.HVar):
					continue
				if arg.fn.name not in _CB_NAMES:
					continue
				if idx >= len(sig_inst.param_types):
					continue
				param_ty = sig_inst.param_types[idx]
				param_def = ctx.type_table.get(param_ty)
				if param_def.kind is not TypeKind.INTERFACE:
					continue
				if param_def.name not in _CALLBACK_IFACE_NAMES:
					continue
				# The arg was already typed without expected_type. Re-type
				# with the resolved Callback type so the inner lambda gets
				# concrete param types from the interface's type args.
				prev_ty = arg_types[idx]
				if prev_ty is not None and prev_ty != ctx.unknown_ty:
					# Already successfully typed — skip.
					continue
				arg_types[idx] = _type_user_arg(type_expr, arg, param_ty)
			_b2_wrapped_params: dict[int, TypeId] = {}  # param_idx -> new Callback type
			if decl.fn_id is not None and any(isinstance(a, H.HLambda) for a in expr.args):
				req_expr = _require_for_fn(decl.fn_id)
				if req_expr is not None:
					sig_local = ctx.signatures_by_id.get(decl.fn_id) if ctx.signatures_by_id is not None else None
					param_types_for_subject = list(getattr(sig_local, "param_type_ids", []) or []) if sig_local is not None else list(sig_inst.param_types)
					def _fn_trait_expected(trait_name: str) -> tuple[int, bool] | None:
						# Returns (arity, is_throw) for Fn{N} / FnThrow{N}.
						# Table-driven via the central _CALLBACK_ROWS — adding
						# a new arity is a one-line change at the top of this
						# file plus an IntrinsicKind enum row.
						for r in _CALLBACK_ROWS:
							if trait_name == r["fn_trait"]:
								return (r["arity"], False)
							if trait_name == r["fn_throw_trait"]:
								return (r["arity"], True)
						return None
					def _param_index_for_subject(subj: object) -> int | None:
						subj_name = _subject_name(subj)
						subj_id = subj if isinstance(subj, TypeParamId) else None
						for idx, tid in enumerate(param_types_for_subject):
							td_local = ctx.type_table.get(tid)
							if td_local.kind is not TypeKind.TYPEVAR:
								continue
							tp_id = td_local.type_param_id
							if subj_id is not None and tp_id == subj_id:
								return idx
							if subj_name is not None:
								if ctx.type_param_names and tp_id in ctx.type_param_names and ctx.type_param_names[tp_id] == subj_name:
									return idx
								for tp in list(getattr(sig_local, "type_params", []) or []):
									if tp.id == tp_id and tp.name == subj_name:
										return idx
						return None
					for atom in _extract_conjunctive_facts(req_expr):
						if not isinstance(atom, parser_ast.TraitIs):
							continue
						trait_name = getattr(atom.trait, "name", None)
						expect = _fn_trait_expected(trait_name) if trait_name is not None else None
						if expect is None:
							continue
						param_idx = _param_index_for_subject(atom.subject)
						if param_idx is None or param_idx >= len(expr.args):
							continue
						arg = expr.args[param_idx]
						if not isinstance(arg, H.HLambda):
							continue
						trait_args = list(getattr(atom.trait, "args", []) or [])
						arity, can_throw = expect
						# Fn{N}<P1, ..., PN, R> — N param types followed by
						# the return type.  Generic over arity.
						if len(trait_args) < arity + 1:
							continue
						param_tys: list[TypeId] = [
							resolve_opaque_type(trait_args[i], ctx.type_table, module_id=decl.fn_id.module or current_module_name)
							for i in range(arity)
						]
						ret_ty = resolve_opaque_type(trait_args[arity], ctx.type_table, module_id=decl.fn_id.module or current_module_name)
						arg_expected_type = ctx.type_table.ensure_function(param_tys, ret_ty, can_throw=can_throw)
						# For Fn-trait-bounded params with any captures,
						# keep allow_capture_invoke=True. Borrowed captures validated
						# by borrow checker; copy/move auto-wrapped in callback_N below.
						_has_any_caps_tp5 = bool(getattr(arg, "explicit_captures", None))
						if not _has_any_caps_tp5:
							arg.allow_capture_invoke = False
						arg.expected_fn_inferred = True
						arg.expected_type_from_require = arg_expected_type
						arg_types[param_idx] = _type_user_arg(type_expr, arg, arg_expected_type)
						# B2/B4: auto-wrap capturing lambdas in callback_N()
						# so F is instantiated as Callback (not fn ptr).
						# Includes borrowed captures — the borrow checker validates
						# escape levels; MIR callback env handles ref fields.
						if _has_any_caps_tp5:
							_cb_call = _implicit_callback_wrap(
								ctx,
								arg=arg,
								callback_arity=arity,
								is_throw=can_throw,
							)
							expr.args[param_idx] = _cb_call
							arg_types[param_idx] = type_expr(_cb_call, used_as_value=False)
							_b2_wrapped_params[param_idx] = arg_types[param_idx]
			for idx, arg in enumerate(expr.args):
				if isinstance(arg, H.HCall) and isinstance(arg.fn, H.HVar) and _is_std_core_module(arg.fn.module_id, module_ids_by_name, visibility_provenance) and arg.fn.name in _CALLBACK_INTRINSIC_NAMES:
					continue
				if idx >= len(sig_inst.param_types):
					continue
				param_ty = sig_inst.param_types[idx]
				inst = ctx.type_table.get_interface_instance(param_ty)
				base_id = inst.base_id if inst is not None else param_ty
				schema = ctx.type_table.interface_bases.get(base_id)
				if schema is None:
					continue
				if schema.name not in _CALLBACK_IFACE_NAMES:
					continue
				arg_ty = arg_types[idx] if idx < len(arg_types) else None
				if not isinstance(arg, H.HLambda):
					if arg_ty is None:
						continue
					arg_def = ctx.type_table.get(arg_ty)
					if arg_def.kind is not TypeKind.FUNCTION or not arg_def.param_types:
						continue
				if isinstance(arg, H.HLambda):
					arity = len(arg.params)
				else:
					arity = len(arg_def.param_types) - 1
				is_throw = _is_callback_throw_iface(schema.name)
				cb_call = _implicit_callback_wrap(
					ctx,
					arg=arg,
					callback_arity=arity,
					is_throw=is_throw,
				)
				expr.args[idx] = cb_call
				arg_types[idx] = type_expr(cb_call, expected_type=param_ty, used_as_value=False)
		# B2: reconcile sig_inst param types with auto-wrapped callback args.
		# After TP5 wrapping, some arg_types may be Callback while sig_inst
		# still has the function pointer type. Update sig_inst to match.
		_sig_param_types = list(sig_inst.param_types)
		for _bi in range(min(len(_sig_param_types), len(arg_types))):
			if arg_types[_bi] is None:
				continue
			_arg_d = ctx.type_table.get(arg_types[_bi])
			_par_d = ctx.type_table.get(_sig_param_types[_bi])
			if _arg_d.kind is TypeKind.INTERFACE and _par_d.kind is TypeKind.FUNCTION:
				_sig_param_types[_bi] = arg_types[_bi]
		if tuple(_sig_param_types) != sig_inst.param_types:
			sig_inst = CallableSignature(param_types=tuple(_sig_param_types), result_type=sig_inst.result_type)
		# W0 declared-reference mask: syntactic &/&mut in the TEMPLATE
		# signature (typevar formals stay False — generic-by-value exemption;
		# alias-resolved REF counts as declared per D6).
		_declared_ref_mask = None
		_declared_slots = None
		_tmpl_param_names = None
		if decl.fn_id is not None and signatures_by_id is not None:
			_tmpl_sig = signatures_by_id.get(decl.fn_id)
			if _tmpl_sig is not None and getattr(_tmpl_sig, "param_type_ids", None):
				_tmpl_ids = list(_tmpl_sig.param_type_ids)
				if len(_tmpl_ids) == len(expr.args):
					_names = list(getattr(_tmpl_sig, "param_names", None) or [])
					if len(_names) == len(expr.args):
						_tmpl_param_names = _names
					_declared_ref_mask = build_declared_ref_mask(
						list(getattr(_tmpl_sig, "param_types", None) or []) or None,
						_tmpl_ids,
						ctx.type_table,
						generic_param_names=sig_generic_param_names(_tmpl_sig),
						param_names=_tmpl_param_names,
					)
					_declared_slots = _declared_ref_slots(_tmpl_sig, ctx.type_table)
		updated_types, had_autoborrow_error = _apply_autoborrow_args(
			expr.args,
			arg_types,
			list(sig_inst.param_types),
			span=getattr(expr, "loc", Span()),
			declared_ref_mask=_declared_ref_mask,
			declared_ref_slots=_declared_slots,
			param_names=_tmpl_param_names,
			synth_cache=expr.__dict__.setdefault("_ab_synth_cache", {}),
		)
		arg_types = list(updated_types)
		if had_autoborrow_error:
			return record_expr(expr, ctx.unknown_ty)
		if decl.fn_id is None:
			diagnostics.append(_tc_diag(message=f"internal: missing fn_id for function '{expr.fn.name}'", severity="error", span=getattr(expr, "loc", Span())))
			return record_expr(expr, ctx.unknown_ty)
		intent.arg_expected_types = _expected_arg_types_for_call(list(sig_inst.param_types), len(expr.args))
		_propagate_arg_expected_types(intent, arg_types)
		call_can_throw = True
		if signatures_by_id is not None:
			fn_sig = signatures_by_id.get(decl.fn_id)
			if fn_sig is not None and fn_sig.declared_can_throw is not None:
				call_can_throw = bool(fn_sig.declared_can_throw)
		intrinsic_kind = _intrinsic_kind_for_decl(decl, fn_sig if signatures_by_id is not None else None)
		if intrinsic_kind is not None:
			record_call_info(expr, param_types=list(sig_inst.param_types), return_type=sig_inst.result_type, can_throw=call_can_throw, target=CallTarget.intrinsic(intrinsic_kind))
			return record_expr(expr, sig_inst.result_type)
		record_call_info(expr, param_types=list(sig_inst.param_types), return_type=sig_inst.result_type, can_throw=call_can_throw, target=CallTarget.direct(decl.fn_id))
		# B2: update inst_subst args for wrapped callback params.
		# After TP5 wraps a capturing lambda in callback_N(), the type param
		# F should be Callback<A,R> not the function pointer type.
		if _b2_wrapped_params and inst_subst is not None and decl.fn_id is not None:
			_sig_for_tp = ctx.signatures_by_id.get(decl.fn_id) if ctx.signatures_by_id is not None else None
			if _sig_for_tp is not None:
				_ptids = list(getattr(_sig_for_tp, "param_type_ids", []) or [])
				_tps = list(getattr(_sig_for_tp, "type_params", []) or [])
				_new_args = list(inst_subst.args or [])
				_changed = False
				for _pi, _new_ty in _b2_wrapped_params.items():
					if _pi >= len(_ptids):
						continue
					_td = ctx.type_table.get(_ptids[_pi])
					if _td.kind is not TypeKind.TYPEVAR:
						continue
					_tp_id = _td.type_param_id
					for _ti, _tp in enumerate(_tps):
						if _tp.id == _tp_id and _ti < len(_new_args):
							_new_args[_ti] = _new_ty
							_changed = True
							break
				if _changed:
					inst_subst = Subst(owner=inst_subst.owner, args=_new_args)
		if ctx.record_instantiation is not None and inst_subst is not None and decl.fn_id is not None:
			inst_args = tuple(inst_subst.args or [])
			if inst_args and not any(ctx.type_table.has_typevar(t) for t in inst_args):
				csid = getattr(expr, "callsite_id", None)
				ctx.record_instantiation(callsite_id=csid, target_fn_id=decl.fn_id, impl_args=tuple(), fn_args=inst_args)
		return record_expr(expr, sig_inst.result_type)

	return record_expr(expr, ctx.unknown_ty)
