# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
from __future__ import annotations

from dataclasses import dataclass

from lang.driftc.stage1.capture_discovery import EnclosingCaptures, capture_holds_reference, discover_captures, enclosing_captures, match_consumes_capture, resolve_projected_capture_type, roots_captured_whole
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.node_ids import default_should_descend, iter_hir_walk


@dataclass
class LambdaValidationResult:
	diagnostics: list


def callee_param(call: object, *, arg_index: int | None = None, kw_name: str | None = None, signatures_by_id, call_resolutions) -> tuple[object, int] | None:
	"""The function a call resolves to and the index of the param this
	argument lands in; None if either is not known. The callee is found
	via call_resolutions, mirroring
	`non_retaining_analysis._resolve_sig_for_call`."""
	from lang.driftc.method_registry import CallableDecl
	from lang.driftc.method_resolver import MethodResolution

	if signatures_by_id is None or call_resolutions is None:
		return None
	res = call_resolutions.get(getattr(call, "node_id", -1))
	decl = res.decl if isinstance(res, MethodResolution) else res
	if not isinstance(decl, CallableDecl) or decl.fn_id is None:
		return None
	sig = signatures_by_id.get(decl.fn_id)
	if sig is None:
		return None
	if kw_name is not None:
		if not sig.param_names or kw_name not in sig.param_names:
			return None
		return decl.fn_id, sig.param_names.index(kw_name)
	if arg_index is None:
		return None
	return decl.fn_id, arg_index + 1 if getattr(sig, "is_method", False) else arg_index


def param_level_local(fn_id: object, idx: int, *, signatures_by_id, semantic_world=None) -> bool:
	"""True iff the param is PROVEN LOCAL/IMMEDIATE by the non-retaining
	analysis.

	Production writes the analysis results to the SemanticWorld
	OVERLAY only (`analyze_non_retaining_params` does not mutate
	FnSignature objects when a world is present), so the overlay is
	the authority when available — same split as
	`borrow_checker_pass._effective_escape_level`."""
	from lang.driftc.borrow_checker import EscapeLevel

	try:
		if semantic_world is not None:
			lvl = semantic_world.effective_param_escape_level(fn_id, idx)
		else:
			lvl = signatures_by_id[fn_id].effective_param_escape_level(idx)
	except Exception:
		return False
	return lvl in (EscapeLevel.IMMEDIATE, EscapeLevel.LOCAL)


def param_proved_local(call: object, *, arg_index: int | None = None, kw_name: str | None = None, signatures_by_id, call_resolutions, semantic_world=None) -> bool:
	"""True iff the callee param this argument lands in is PROVEN
	LOCAL/IMMEDIATE. Any resolution failure means unproven —
	conservative reject."""
	param = callee_param(call, arg_index=arg_index, kw_name=kw_name, signatures_by_id=signatures_by_id, call_resolutions=call_resolutions)
	return param is not None and param_level_local(*param, signatures_by_id=signatures_by_id, semantic_world=semantic_world)


def validate_lambdas_non_retaining(
	node: H.HNode,
	*,
	signatures_by_id=None,
	call_resolutions=None,
	binding_types=None,
	type_table=None,
	semantic_world=None,
	copy_type_params: frozenset = frozenset(),
	enclosing: EnclosingCaptures | None = None,
) -> LambdaValidationResult:
	"""
	Walk the HIR to discover and validate lambda captures (item 1 only).

	Item 1 (capture validation): run discover_captures on every lambda in the
	tree to detect overlap, inference conflicts, and capture-kind errors.

	Item 2 (escape-level enforcement) has been removed (Phase 3c) and is now
	owned by the borrow checker, which emits E_ESCAPE_THREAD / E_ESCAPE_STATIC
	/ E_ESCAPE_STORE at call-argument sites via _check_lambda_escape_level.

	Note: function-pointer coercion checks for REF/REF_MUT captures remain in
	type_checker.py and are not affected by this change.

	`signatures_by_id`/`call_resolutions` feed the boxed-capture escape scan's
	call-ARGUMENT exemption (DriftQuery regression, 2026-07-08): a wrap passed
	as an argument counts as LOCAL — not escaping — iff the callee's target
	parameter is PROVEN non-retaining (param_escape_level LOCAL/IMMEDIATE) by
	`analyze_non_retaining_params()`, which runs before this pass in
	driftc.py's post_check_analysis phase. Callers without that metadata get
	the conservative behavior (every argument position escapes).

	`binding_types`/`type_table`, when both given (post-typecheck callers
	only — `driftc.py`'s post_check_analysis phase has real types here),
	let a MOVE-kind capture of a Copy-AND-bitcopy projected field (e.g.
	`p.count: Int`) downgrade to a plain COPY read instead of being
	rejected — see `capture_discovery.py::discover_captures`'s
	`is_copy_projected_field`. Without both, this call is the earliest
	lambda-capture pass in the pipeline and has no type information of its
	own, so it keeps the conservative blanket rejection.

	Narrowed to bitcopy types only (0.33.70 review finding): a
	Copy-but-non-bitcopy field (`String`, or a Copy struct/variant
	containing one) produced a confirmed heap-use-after-free for the
	struct/variant case when captured this way — see
	`borrow_checker_pass.py::_is_copy_projected_field`'s docstring for the
	full explanation. Bitcopy types have no refcount to double-own, so
	they sidestep the issue entirely. Note `is_bitcopy` is transitive for
	structs (a Copy struct of entirely-bitcopy fields is itself bitcopy)
	and never true for variants — this accepts a bitcopy Copy STRUCT field
	too, not only scalars.

	`enclosing` is given when `node` is the body of a lambda: what that lambda
	captured and keeps, and the block constants declared outside it
	(`capture_discovery.EnclosingCaptures`). `copy_type_params`
	are the type parameters that the function requires to be Copy.
	"""
	diags: list = []
	is_copy_projected_field = None
	if binding_types is not None and type_table is not None:
		def is_copy_projected_field(key):
			# Full Copy surface since String Scope A (mirror of
			# borrow_checker_pass._is_copy_projected_field — see its
			# docstring for why the 0.33.70 `is_bitcopy` narrowing could
			# be lifted).
			ty = resolve_projected_capture_type(key, binding_types, type_table)
			return ty is not None and bool(type_table.copy_status(ty))

	if binding_types is not None and type_table is not None:
		match_consumes = match_consumes_capture(binding_types, type_table)
		captured_whole = roots_captured_whole(binding_types, type_table)
	else:
		match_consumes = None
		# Before type checking the caught errors are the binders of the `catch` arms.
		catch_binders = {n.binder_id for n in iter_hir_walk(node) if isinstance(n, (H.HCatchArm, H.HTryExprArm)) and n.binder_id is not None}
		captured_whole = catch_binders.__contains__

	def _unsafe_boxed_capture(lam: H.HLambda) -> tuple[str, str] | None:
		"""If `lam` is a boxed callback whose env would hold a raw pointer
		into the enclosing frame, return (code, message); else None.

		Two hazard classes (both make the closure's env carry a pointer whose
		referent's liveness nothing ties to the closure):
		- a MOVE/COPY/SHARE capture whose captured VALUE is a reference or
		  holds one anywhere inside it (`capture_holds_reference`: `&T`,
		  `Optional<&T>`, a variant arm, a nested struct field, an array
		  element, what an `Arc` owns). This covers an implicit read of such a
		  binding and an explicit `captures(copy x)` — `&T` is Copy so the plain
		  Copy check passes it. An interface value or a type variable, whose type
		  cannot tell, is not a hazard by this test: rejecting it would reject
		  every callback that captures another callback;
		- a REF/REF_MUT-KIND capture (e.g. an implicit borrow from a `&self`
		  method call like `x.clone()` on a captured local, which classifies
		  the capture REF ahead of the boxed MOVE default) — the env stores
		  the address of the enclosing frame's slot.
		"""
		if binding_types is None or type_table is None:
			return None
		if not getattr(lam, "capture_as_move", False):
			return None
		from lang.driftc.core.types_core import TypeKind as _TK
		from lang.driftc.stage1 import closures as _C
		caps = lam.captures or discover_captures(lam, is_copy_projected_field=is_copy_projected_field, match_consumes=match_consumes, captured_whole=captured_whole).captures
		# EXPLICIT `captures(&x)` / `captures(ref_mut x)` clauses already have
		# owners with better diagnostics: the wrap resolver rejects them on
		# plain boxed wraps ("closures with borrowed captures are non-escaping
		# in v0"), and escape-annotated call sites (conc.spawn & friends) get
		# the borrow checker's precise loan-based E_ESCAPE_THREAD/STATIC — the
		# codegen e2e fixtures pin those exact messages. This validator's
		# borrowed-capture arm exists for the IMPLICIT borrow (a `&self`
		# method call on a captured local classifying the capture REF), which
		# those owners never see in nested/stored positions — so skip the arm
		# entirely when the lambda declares explicit ref captures.
		has_explicit_ref_clause = any(
			getattr(c, "kind", None) in ("ref", "ref_mut")
			for c in (getattr(lam, "explicit_captures", None) or [])
		)
		for cap in caps or []:
			if cap.kind in (_C.HCaptureKind.REF, _C.HCaptureKind.REF_MUT):
				if has_explicit_ref_clause:
					continue
				return (
					"E_CALLBACK_BORROWED_CAPTURE",
					"boxed callback implicitly borrows a captured binding and escapes its "
					"defining scope; closures with borrowed captures are non-escaping in v0. "
					"Take ownership instead: `captures(move <name>)` (or `captures(copy "
					"<name>)` for a Copy value), or keep the callback local (only call it, "
					"do not store/return/pass it)",
				)
			if cap.key.proj:
				ty = resolve_projected_capture_type(cap.key, binding_types, type_table)
			else:
				ty = binding_types.get(int(cap.key.root_local))
			if ty is not None and capture_holds_reference(cap.kind, ty, type_table):
				captured = "a reference value" if type_table.get(ty).kind is _TK.REF else "a value that holds a reference"
				return (
					"E_ESCAPE_REF_CAPTURE",
					f"boxed callback captures {captured} and escapes its defining "
					"scope; the closure would carry the raw pointer past the frame that "
					"supplied it. Capture the owned value instead, pass the reference as a "
					"call argument, or keep the callback local (only call it, do not "
					"store/return/pass it)",
				)
		return None

	def _check_boxed_capture_escapes(root: H.HNode) -> None:
		"""Reject boxed callbacks with frame-pointer-carrying captures unless
		they provably stay local.

		A wrap (`core.callbackN(lambda)`) is LOCAL iff its value is only ever
		used as a method-call receiver — invoked in place
		(`callback0(...).call(...)`) or bound with `val cb = callback0(...)`
		where every use of `cb` is a receiver position (`cb.call(...)`) — OR
		passed as a call argument to a parameter PROVEN non-retaining
		(param_escape_level LOCAL/IMMEDIATE, computed by
		`analyze_non_retaining_params()` before this pass; resolved here via
		`signatures_by_id` + `call_resolutions`). That exemption is what keeps
		the pervasive higher-order resource pattern compiling
		(`with_handle(h, core.callback1(...))` where the helper only ever
		`.call()`s its callback param — the DriftQuery 2026-07-08 regression).
		Every other position — return value, constructor argument, argument
		at an UNPROVEN param, assignment into a place, array literal element,
		`move` into anything — lets the box (and its raw pointer) outlive or
		leave the frame, which is exactly the use-after-scope this gate
		exists to stop.
		"""
		wrapper_nodes: list[tuple[H.HCall, H.HLambda]] = []
		receiver_wrap_ids: set[int] = set()
		local_arg_wrap_ids: set[int] = set()
		let_bound: dict[int, tuple[H.HCall, H.HLambda]] = {}
		binding_uses: dict[int, list[str]] = {}

		def _wrap_lambda(call: object) -> H.HLambda | None:
			if not isinstance(call, H.HCall):
				return None
			fn_name = getattr(call.fn, "name", None) or ""
			if not ("callback" in fn_name):
				return None
			inner = None
			if call.args and isinstance(call.args[0], H.HLambda):
				inner = call.args[0]
			elif call.kwargs and isinstance(call.kwargs[0].value, H.HLambda):
				inner = call.kwargs[0].value
			return inner

		def _param_proved_local(call: object, *, arg_index: int | None = None, kw_name: str | None = None) -> bool:
			return param_proved_local(call, arg_index=arg_index, kw_name=kw_name, signatures_by_id=signatures_by_id, call_resolutions=call_resolutions, semantic_world=semantic_world)

		def _scan_call_arg(call: object, arg: object, *, arg_index: int | None = None, kw_name: str | None = None) -> None:
			"""Classify one argument of a non-wrapper call, then descend."""
			inner = _wrap_lambda(arg)
			if inner is not None and _param_proved_local(call, arg_index=arg_index, kw_name=kw_name):
				local_arg_wrap_ids.add(id(arg))
				_scan(arg)
				return
			# Plain binding read, or `move cb` (HMove canonicalizes its
			# operand to an HPlaceExpr place) — resolve to the binding id.
			target = arg
			if isinstance(target, H.HMove):
				target = target.subject
			if isinstance(target, H.HPlaceExpr) and not target.projections:
				target = target.base
			if (
				isinstance(target, H.HVar)
				and getattr(target, "binding_id", None) is not None
				and _param_proved_local(call, arg_index=arg_index, kw_name=kw_name)
			):
				binding_uses.setdefault(int(target.binding_id), []).append("local_arg")
				return
			_scan(arg)

		def _scan(node: object, receiver_of_methodcall: bool = False) -> None:
			if isinstance(node, H.HLambda):
				# A nested lambda CAPTURING one of our wrap-bindings whisks
				# the box out through its env: record each capture root as an
				# escaping use. Then descend into the body — the user-fn
				# validation pass is the earliest (and in `--test-build-only`
				# mode the ONLY) point where nested wraps are visible, so the
				# scan must see wraps at every nesting depth.
				caps = node.captures or discover_captures(node, is_copy_projected_field=is_copy_projected_field, match_consumes=match_consumes, captured_whole=captured_whole).captures
				for cap in caps or []:
					binding_uses.setdefault(int(cap.key.root_local), []).append("other")
				if node.body_expr is not None:
					_scan(node.body_expr)
				if node.body_block is not None:
					for stmt in node.body_block.statements:
						_scan(stmt)
				return
			if isinstance(node, H.HCall):
				lam = _wrap_lambda(node)
				if lam is not None:
					wrapper_nodes.append((node, lam))
					if receiver_of_methodcall:
						receiver_wrap_ids.add(id(node))
				else:
					# Non-wrapper call: arguments landing in PROVEN
					# non-retaining params are local uses, not escapes.
					_scan(node.fn)
					for i, a in enumerate(node.args):
						_scan_call_arg(node, a, arg_index=i)
					for kw in node.kwargs:
						_scan_call_arg(node, kw.value, kw_name=kw.name)
					return
			if isinstance(node, H.HVar) and getattr(node, "binding_id", None) is not None:
				binding_uses.setdefault(int(node.binding_id), []).append(
					"receiver" if receiver_of_methodcall else "other"
				)
			if isinstance(node, H.HLet):
				val = getattr(node, "value", None)
				lam = _wrap_lambda(val)
				bid = getattr(node, "binding_id", None)
				if lam is not None and bid is not None:
					let_bound[int(bid)] = (val, lam)
				_scan(val)
				return
			if isinstance(node, H.HMethodCall):
				_scan(node.receiver, receiver_of_methodcall=True)
				for i, a in enumerate(node.args):
					_scan_call_arg(node, a, arg_index=i)
				for kw in node.kwargs:
					_scan_call_arg(node, kw.value, kw_name=kw.name)
				return
			for _fname in getattr(node, "__dataclass_fields__", {}) or {}:
				_val = getattr(node, _fname, None)
				# Whatever holds an expression or a statement, also what is no `HNode`: an arm of a `try` expression, a keyword argument.
				for _item in _val if isinstance(_val, list) else [_val]:
					if default_should_descend(_item):
						_scan(_item)

		_scan(root)
		let_wrap_ids = {id(call) for call, _ in let_bound.values()}
		for call, lam in wrapper_nodes:
			hazard = _unsafe_boxed_capture(lam)
			if hazard is None:
				continue
			if id(call) in receiver_wrap_ids:
				continue  # invoked in place — never leaves the expression
			if id(call) in local_arg_wrap_ids:
				continue  # argument at a PROVEN non-retaining param
			if id(call) in let_wrap_ids:
				bid = next(b for b, (c, _) in let_bound.items() if id(c) == id(call))
				uses = binding_uses.get(bid, [])
				if uses and all(u in ("receiver", "local_arg") for u in uses):
					continue  # bound locally; only called or passed to proven-local params
				if not uses:
					continue  # bound and never used — cannot escape
			code, message = hazard
			from lang.driftc.core.diagnostics import Diagnostic
			span = getattr(lam, "span", None)
			for cap in lam.captures or []:
				cspan = getattr(cap, "span", None)
				if cspan is not None and getattr(cspan, "line", None) is not None:
					span = cspan
					break
			diags.append(
				Diagnostic(severity="error", code=code, message=message, phase="typecheck", span=span)
			)

	# When `node` is the body of a lambda, also the constants declared outside it: a lambda at any depth can capture one.
	const_ids = frozenset(int(n.binding_id) for n in iter_hir_walk(node) if isinstance(n, H.HLocalConst) and n.binding_id is not None) | (enclosing.const_ids if enclosing is not None else frozenset())

	def _walk(n: object, around: EnclosingCaptures | None) -> None:
		"""Discover the captures of every lambda below a node, whatever holds it (an f-string hole, a keyword argument)."""
		if isinstance(n, H.HLambda):
			res = discover_captures(n, is_copy_projected_field=is_copy_projected_field, match_consumes=match_consumes, captured_whole=captured_whole, enclosing=around)
			diags.extend(res.diagnostics)
			inside = enclosing_captures(n, binding_types, type_table, copy_type_params=copy_type_params, const_ids=const_ids) if binding_types is not None and type_table is not None else None
			_walk(n.body_expr, inside)
			_walk(n.body_block, inside)
			return
		for field_name in getattr(n, "__dataclass_fields__", {}) or {}:
			val = getattr(n, field_name, None)
			for child in val if isinstance(val, list) else [val]:
				if isinstance(child, (H.HNode, H.HKwArg, H.HTryExprArm)):
					_walk(child, around)

	if enclosing is None and binding_types is not None and type_table is not None:
		enclosing = enclosing_captures(None, binding_types, type_table, copy_type_params=copy_type_params)
	_walk(node, enclosing)
	_check_boxed_capture_escapes(node)
	return LambdaValidationResult(diagnostics=diags)
