# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Set

from lang.driftc.core.diagnostics import Diagnostic

# Capture discovery diagnostics are typecheck-phase.
def _cap_diag(*args, **kwargs):
	if "phase" not in kwargs or kwargs.get("phase") is None:
		kwargs["phase"] = "typecheck"
	return Diagnostic(*args, **kwargs)

from lang.driftc.core.internal_names import match_binder_source_name
from lang.driftc.core.span import Span
from lang.driftc.core.types_core import ContainsRef, TypeKind
from lang.driftc.stage1 import closures as C
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.place_expr import place_expr_from_lvalue_expr


@dataclass
class CaptureDiscoveryResult:
	captures: list[C.HCapture]
	diagnostics: list[Diagnostic]


@dataclass
class _CaptureUsage:
	read: bool = False
	borrow_shared: bool = False
	borrow_mut: bool = False
	move: bool = False
	write: bool = False
	# Receiver of a mutating interface or built-in method (`xs.push(..)`), a `&mut T` binding passed on to a `&mut` parameter
	# (`bump(p)`), or a write through a dereference or an index (`*p = 1`): captured `&mut` like a write, but the body may
	# also borrow the value elsewhere.
	mutated: bool = False
	# The whole root is the scrutinee of a by-value `match`, which consumes a value that is not Copy.
	matched: bool = False
	# The body uses the place itself, not only through what a nested lambda captures.
	direct: bool = False
	span: Span = Span()


def resolve_projected_capture_type(key: "C.HCaptureKey", binding_types, type_table):
	"""Resolve a capture key's type by walking its field-projection chain
	from the root binding's type (captures only support field chains — see
	`discover_captures`'s docstring). Lets a typed but Place-model-less
	caller (e.g. `lambda_validate.py`, which only has `binding_types` +
	`type_table`) build an `is_copy_projected_field` resolver without
	needing the borrow checker's `Place`/`PlaceBase` machinery."""
	ty = binding_types.get(int(key.root_local))
	if ty is None:
		return None
	for proj in key.proj:
		info = type_table.struct_field_info(ty, proj.field)
		if info is None:
			return None
		_, field_ty, _is_pub = info
		ty = field_ty
	return ty


def capture_holds_reference(kind: C.HCaptureKind, ty: int, type_table) -> bool:
	"""True if capturing a value of type `ty` by `kind` puts a reference held by the value into the closure environment.

	`move`, `copy` and `share` all store a value of type `ty` (spec §22.2.2, §22.2.4). For `move` and `copy` every type
	argument counts (`TypeTable.contains_ref`); for `share` only what the type stores (`TypeTable.stores_ref`), so an
	`Arc<Router<&Request>>` whose router holds only callbacks can be shared. A borrowed capture is no such value: its
	environment slot is itself the borrow, which the callers check on their own."""
	if kind in (C.HCaptureKind.MOVE, C.HCaptureKind.COPY):
		return type_table.contains_ref(ty) is ContainsRef.YES
	if kind is C.HCaptureKind.SHARE:
		return type_table.stores_ref(ty) is ContainsRef.YES
	return False


def match_consumes_capture(binding_types, type_table) -> "Callable[[C.HCaptureKey], bool]":
	"""The `match_consumes` test of `discover_captures` for a caller that knows the types of the enclosing bindings.

	A by-value `match` consumes its scrutinee unless that is a reference or Copy (spec §10.4, §11.5), which is the
	borrow checker's rule for a named function.  A type that is not known yet consumes nothing."""
	def consumes(key: "C.HCaptureKey") -> bool:
		ty = binding_types.get(int(key.root_local)) if binding_types is not None else None
		if ty is None or key.proj:
			return False
		if type_table.get(ty).kind in (TypeKind.REF, TypeKind.UNKNOWN):
			return False
		return type_table.copy_status(ty) is not True
	return consumes


def roots_captured_whole(binding_types, type_table) -> "Callable[[H.BindingId], bool]":
	"""The `captured_whole` test of `discover_captures` for a caller that knows the types of the enclosing bindings.

	A caught error has no fields in memory: `e.n`, `e.params` and `e.context` are decoded from the error on each read, so
	there is no part of it to capture."""
	def whole(root: "H.BindingId") -> bool:
		ty = binding_types.get(int(root))
		if ty is None:
			return False
		td = type_table.get(ty)
		while td.kind is TypeKind.REF and td.param_types:
			td = type_table.get(td.param_types[0])
		return td.kind is TypeKind.ERROR
	return whole


@dataclass
class _LambdaUses:
	"""What the body of one lambda uses from the bindings around it, before a capture mode is chosen."""
	usage: dict[C.HCaptureKey, _CaptureUsage]
	diagnostics: list[Diagnostic]
	root_spans: dict[int, Span]
	root_names: dict[int, set[str]]
	local_names: set[str]


def _implicit_capture_kind(
	key: C.HCaptureKey,
	use: _CaptureUsage,
	*,
	capture_as_move: bool,
	match_consumes: "Callable[[C.HCaptureKey], bool] | None",
	captured_whole: "Callable[[H.BindingId], bool] | None",
) -> C.HCaptureKind | None:
	"""The capture mode of a lambda without a `captures(...)` list for one used place (spec §22.2.1).

	A boxed lambda (`capture_as_move`) takes what it reads by value.  Not a caught error: a read borrows it, as the spec says
	of every read, so that it does not leave the arm, which owns it and may `rethrow` it, without a `move`."""
	if captured_whole is not None and captured_whole(key.root_local):
		capture_as_move = False
	if use.move or (use.matched and match_consumes is not None and match_consumes(key)):
		return C.HCaptureKind.MOVE
	if use.borrow_mut or use.write:
		return C.HCaptureKind.REF_MUT
	if use.borrow_shared:
		return C.HCaptureKind.REF_MUT if use.mutated else C.HCaptureKind.REF
	if use.read or use.mutated:
		return C.HCaptureKind.MOVE if capture_as_move else C.HCaptureKind.REF_MUT if use.mutated else C.HCaptureKind.REF
	return None


def _collect_uses(
	lambda_expr: H.HLambda,
	*,
	match_consumes: "Callable[[C.HCaptureKey], bool] | None",
	captured_whole: "Callable[[H.BindingId], bool] | None",
) -> _LambdaUses:
	"""Walk a lambda body, and the lambdas nested in it, for the places it uses from outside.  Changes no node."""
	usage: dict[C.HCaptureKey, _CaptureUsage] = {}
	diags: list[Diagnostic] = []
	used_root_spans: dict[int, Span] = {}
	used_root_names: dict[int, set[str]] = {}

	lambda_local_ids: Set[H.BindingId] = set()
	lambda_local_names: Set[str] = set()
	for p in lambda_expr.params:
		if p.binding_id is not None:
			lambda_local_ids.add(p.binding_id)
		lambda_local_names.add(p.name)

	# How many arms of `match` and `try` expressions are around the statement being walked.
	arm_depth = 0

	def _record_local_name(name: str) -> None:
		# The check of the lambda body as a function reports a capture that collides with a name declared in such an arm
		# (E_CAPTURE_NAME_COLLIDES_WITH_LOCAL).
		if arm_depth == 0:
			lambda_local_names.add(name)

	def _record_local_from_stmt(stmt: H.HStmt) -> None:
		if isinstance(stmt, (H.HLocalConst, H.HLet)) and stmt.binding_id is not None:
			lambda_local_ids.add(stmt.binding_id)
			_record_local_name(stmt.name)

	def _add_usage(
		root: H.BindingId | None,
		fields: list[str],
		span: Span,
		root_name: str | None = None,
		*,
		read: bool = False,
		borrow_shared: bool = False,
		borrow_mut: bool = False,
		move: bool = False,
		write: bool = False,
		mutated: bool = False,
		matched: bool = False,
		nested: bool = False,
	) -> None:
		if root is None or root in lambda_local_ids:
			return
		if fields and captured_whole is not None and captured_whole(root):
			fields = []
		if int(root) not in used_root_spans:
			used_root_spans[int(root)] = span
		if root_name is not None and root_name != "":
			used_root_names.setdefault(int(root), set()).add(root_name)
		key = C.HCaptureKey(root_local=root, proj=tuple(C.HCaptureProj(field=f) for f in fields))
		entry = usage.setdefault(key, _CaptureUsage())
		if entry.span == Span():
			entry.span = span
		entry.read = entry.read or read
		entry.borrow_shared = entry.borrow_shared or borrow_shared
		entry.borrow_mut = entry.borrow_mut or borrow_mut
		entry.move = entry.move or move
		entry.write = entry.write or write
		entry.mutated = entry.mutated or mutated
		entry.matched = entry.matched or matched
		entry.direct = entry.direct or not nested

	def _flatten_field_chain(expr: H.HExpr) -> tuple[H.BindingId | None, list[str], str | None] | None:
		# HPlaceExpr (canonical place)
		if isinstance(expr, H.HPlaceExpr):
			root = getattr(expr.base, "binding_id", None)
			root_name = expr.base.name if isinstance(expr.base, H.HVar) else None
			fields: list[str] = []
			for proj in expr.projections:
				if isinstance(proj, H.HPlaceField):
					fields.append(proj.name)
				else:
					return None
			return (root, fields, root_name)
		# HField chain rooted in HVar
		if isinstance(expr, H.HField):
			inner = _flatten_field_chain(expr.subject)
			if inner is None:
				return None
			root, fields, root_name = inner
			return (root, fields + [expr.name], root_name)
		if isinstance(expr, H.HVar):
			return (expr.binding_id, [], expr.name)
		return None

	def _walk_projected_place(place: H.HExpr, *, usage_kind: str, duplicated: bool = False) -> bool:
		"""Record the use of a place that goes on past its field chain through a dereference (`*p`, `(*p).n`) or an index
		(`xs[0] = 1`, `xs[0].n`, `xs[0].ys.push(1)`): it captures what the field chain names.  A canonical place that goes on
		with an index is not recorded here, unless the element is `duplicated`.  True when recorded."""
		whole = place_expr_from_lvalue_expr(place)
		if whole is None or usage_kind == "move":
			return False
		fields: list[str] = []
		for proj in whole.projections:
			if not isinstance(proj, H.HPlaceField):
				break
			fields.append(proj.name)
		mutates = usage_kind in ("write", "borrow_mut", "mutated")
		if not duplicated and not isinstance(whole.projections[len(fields)], H.HPlaceDeref) and isinstance(place, H.HPlaceExpr):
			return False
		_add_usage(whole.base.binding_id, fields, getattr(place, "loc", Span()), root_name=whole.base.name, read=not mutates, mutated=mutates)
		for proj in whole.projections:
			if isinstance(proj, H.HPlaceIndex):
				_walk_expr(proj.index)
		return True

	def _walk_place_expr(place: H.HExpr, *, usage_kind: str) -> None:
		flattened = _flatten_field_chain(place)
		if flattened is None and _walk_projected_place(place, usage_kind=usage_kind):
			return
		if flattened is None:
			root = getattr(getattr(place, "base", None), "binding_id", None)
			if root is not None and root not in lambda_local_ids:
				diags.append(
					_cap_diag(
						message="lambda captures support field projections only in v0",
						severity="error",
						span=getattr(place, "loc", Span()),
					)
				)
			if isinstance(place, H.HPlaceExpr):
				for proj in place.projections:
					if isinstance(proj, H.HPlaceIndex):
						_walk_expr(proj.index)
			else:
				# A part of a temporary (`f(y).n`): the uses are in the expression that makes the temporary.
				_walk_children(place)
			return
		if flattened is not None:
			root, fields, root_name = flattened
			_add_usage(
				root,
				fields,
				getattr(place, "loc", Span()),
				root_name=root_name,
				read=usage_kind == "read",
				borrow_shared=usage_kind == "borrow_shared",
				borrow_mut=usage_kind == "borrow_mut",
				move=usage_kind == "move",
				write=usage_kind == "write",
				mutated=usage_kind == "mutated",
			)
		if isinstance(place, H.HPlaceExpr):
			for proj in place.projections:
				if isinstance(proj, H.HPlaceIndex):
					_walk_expr(proj.index)

	def _walk_nested_lambda(lam: H.HLambda) -> None:
		"""Making a nested lambda uses what that lambda captures: a borrow is a read or a mutation here, a move is a move.

		The nested lambda reports the errors of its own captures.  One of them is a move out of a field, so that is only a
		read here."""
		if lam.explicit_captures is not None:
			for cap in lam.explicit_captures:
				_add_usage(cap.binding_id, [], cap.span, root_name=cap.name, read=cap.kind not in ("move", "ref_mut"), mutated=cap.kind == "ref_mut", move=cap.kind == "move", nested=True)
			return
		nested = _collect_uses(lam, match_consumes=match_consumes, captured_whole=captured_whole)
		for key, use in nested.usage.items():
			kind = _implicit_capture_kind(key, use, capture_as_move=bool(getattr(lam, "capture_as_move", False)), match_consumes=match_consumes, captured_whole=captured_whole)
			if kind is None:
				continue
			moves = kind is C.HCaptureKind.MOVE and not key.proj
			mutates = kind is C.HCaptureKind.REF_MUT
			for root_name in sorted(nested.root_names.get(int(key.root_local), ())) or [None]:
				_add_usage(key.root_local, [p.field for p in key.proj], use.span, root_name=root_name, read=not moves and not mutates, move=moves, mutated=mutates, matched=use.matched, nested=True)

	def _walk_expr(e: H.HExpr) -> None:
		if isinstance(e, H.HLambda):
			_walk_nested_lambda(e)
			return
		if isinstance(e, H.HMethodCall) and e.origin == "implicit_const_share":
			# `xs[0]` of a ConstShare element: by now a call that borrows the element, but still a read of `xs`, as the
			# plain `xs[0]` of a Copy element is.
			read = e.receiver.subject if isinstance(e.receiver, H.HBorrow) else e.receiver
			if _flatten_field_chain(read) is None and _walk_projected_place(read, usage_kind="read", duplicated=True):
				return
		if isinstance(e, H.HMove):
			_walk_place_expr(e.subject, usage_kind="move")
			return
		if isinstance(e, H.HBorrow):
			_walk_place_expr(e.subject, usage_kind="borrow_mut" if e.is_mut else "borrow_shared")
			return
		if isinstance(e, H.HMethodCall) and e.mutates_receiver and isinstance(e.receiver, (H.HVar, H.HField, H.HPlaceExpr)):
			_walk_place_expr(e.receiver, usage_kind="mutated")
			for arg in e.args:
				_walk_expr(arg)
			return
		if isinstance(e, H.HMatchExpr):
			scrutinee = e.scrutinee.base if isinstance(e.scrutinee, H.HPlaceExpr) and not e.scrutinee.projections else e.scrutinee
			if isinstance(scrutinee, H.HVar):
				_add_usage(scrutinee.binding_id, [], getattr(e.scrutinee, "loc", Span()), root_name=scrutinee.name, read=True, matched=True)
		if isinstance(e, H.HField) and e.computed:
			_walk_expr(e.subject)
			return
		if isinstance(e, H.HVar):
			_add_usage(e.binding_id, [], getattr(e, "span", Span()), root_name=e.name, read=True, mutated=e.reborrowed_mut)
			return
		elif isinstance(e, (H.HPlaceExpr, H.HField)):
			flattened = _flatten_field_chain(e)
			if flattened is not None:
				root, fields, root_name = flattened
				_add_usage(root, fields, getattr(e, "loc", getattr(e, "span", Span())), root_name=root_name, read=True, mutated=isinstance(e, H.HField) and e.reborrowed_mut)
			elif isinstance(e, H.HPlaceExpr):
				root = getattr(e.base, "binding_id", None)
				if root is not None and root not in lambda_local_ids:
					diags.append(
						_cap_diag(
							message="lambda captures support field projections only in v0",
							severity="error",
							span=getattr(e, "loc", Span()),
						)
					)
			else:
				_walk_place_expr(e, usage_kind="mutated" if e.reborrowed_mut else "read")
			if isinstance(e, H.HPlaceExpr):
				for proj in e.projections:
					if isinstance(proj, H.HPlaceIndex):
						_walk_expr(proj.index)
			return
		_walk_children(e)

	def _walk_children(node: object) -> None:
		"""Walk everything below a node.

		Only a node with a rule of its own is named in `_walk_expr` and `_walk_stmt`.  Every other child is walked, whatever
		holds it (a match arm, an f-string hole, a keyword argument): a part of the body left out here is a use that is not
		captured."""
		for field_name in getattr(node, "__dataclass_fields__", {}) or {}:
			val = getattr(node, field_name, None)
			for child in val if isinstance(val, list) else [val]:
				if isinstance(child, H.HExpr):
					_walk_expr(child)
				elif isinstance(child, H.HStmt):
					_walk_stmt(child)
				elif isinstance(child, (H.HMatchArm, H.HTryExprArm)):
					_walk_expr_arm(child)
				elif isinstance(child, (H.HNode, H.HKwArg)):
					_walk_children(child)

	def _walk_expr_arm(arm: "H.HMatchArm | H.HTryExprArm") -> None:
		nonlocal arm_depth
		arm_depth += 1
		if isinstance(arm, H.HMatchArm):
			lambda_local_ids.update(arm.binder_ids)
		elif arm.binder_id is not None:
			lambda_local_ids.add(arm.binder_id)
		_walk_children(arm)
		arm_depth -= 1

	def _walk_stmt(s: H.HStmt) -> None:
		_record_local_from_stmt(s)
		if isinstance(s, (H.HAssign, H.HAugAssign)):
			_walk_place_expr(s.target, usage_kind="write")
			_walk_expr(s.value)
		elif isinstance(s, H.HCatchArm):
			if s.binder is not None:
				_record_local_name(s.binder)
			if s.binder_id is not None:
				lambda_local_ids.add(s.binder_id)
			_walk_children(s)
		else:
			_walk_children(s)

	# Seed locals from body statements (params already collected).
	if lambda_expr.body_block is not None:
		for stmt in lambda_expr.body_block.statements:
			_record_local_from_stmt(stmt)
			_walk_stmt(stmt)
	if lambda_expr.body_expr is not None:
		_walk_expr(lambda_expr.body_expr)

	return _LambdaUses(usage=usage, diagnostics=diags, root_spans=used_root_spans, root_names=used_root_names, local_names=lambda_local_names)


def _covered_by_wider_capture(
	key: C.HCaptureKey,
	usage: dict[C.HCaptureKey, _CaptureUsage],
	*,
	capture_as_move: bool,
	match_consumes: "Callable[[C.HCaptureKey], bool] | None",
	captured_whole: "Callable[[H.BindingId], bool] | None",
) -> bool:
	"""True for a part of a place that only nested lambdas use while the lambda takes the wider place by move or `&mut`.

	The nested lambda then captures the part from that place, so the part needs no capture of its own."""
	if usage[key].direct:
		return False
	for n in range(len(key.proj)):
		wider = C.HCaptureKey(root_local=key.root_local, proj=key.proj[:n])
		use = usage.get(wider)
		if use is not None and _implicit_capture_kind(wider, use, capture_as_move=capture_as_move, match_consumes=match_consumes, captured_whole=captured_whole) in (C.HCaptureKind.MOVE, C.HCaptureKind.REF_MUT):
			return True
	return False


def discover_captures(
	lambda_expr: H.HLambda,
	*,
	is_copy_projected_field: "Callable[[C.HCaptureKey], bool] | None" = None,
	match_consumes: "Callable[[C.HCaptureKey], bool] | None" = None,
	captured_whole: "Callable[[H.BindingId], bool] | None" = None,
) -> CaptureDiscoveryResult:
	"""
	Discover captures for a lambda (v0: locals/params + field projections only).

	`match_consumes`, when given, says whether a by-value `match` on a captured root consumes it; an implicit capture
	is then by move (spec §22.2.1), as it is for `move x`.  It needs the root's type, so every caller that has types
	passes `match_consumes_capture(..)`: the first discovery of a lambda decides its captures.

	`captured_whole`, when given, says whether a use of a part of a root (`e.n`) captures the root.  Every caller that has
	types passes `roots_captured_whole(..)`.

	`is_copy_projected_field`, when given, is consulted only for a MOVE-kind
	capture of a PROJECTED place (see below): this stage runs before type
	checking and has no type information of its own, so a typed caller
	(currently `borrow_checker_pass.py`, which has real field types via
	`_type_of_place`) can opt in to downgrading a Copy-typed projected field
	from the unsupported MOVE path to a plain COPY read. Callers with no type
	context (or that want the conservative blanket rejection) pass nothing.

	CONTRACT (narrowed 0.33.70, review finding): the resolver must return
	True only for a field that is BOTH Copy AND bitcopy — this includes a
	Copy struct composed entirely of (recursively) bitcopy fields, not
	just scalars; a Copy variant is never bitcopy regardless of its field
	types. A Copy-but-non-bitcopy field (`String`, or a Copy struct/variant
	containing one) downgraded this way produced a confirmed
	heap-use-after-free for the struct/variant case — see
	`borrow_checker_pass.py::_is_copy_projected_field`'s docstring. A
	resolver that returns True for a non-bitcopy type reopens that bug.

	- Allowed capture roots: locals/params (BindingId)
	- Allowed projections: field chain (no index/deref)
	- What a nested lambda captures is a use here as well (`_collect_uses`).
	- Captures are deduped and sorted deterministically.
	"""
	uses = _collect_uses(lambda_expr, match_consumes=match_consumes, captured_whole=captured_whole)
	usage = uses.usage
	diags = uses.diagnostics

	def _kind_from_explicit(kind: str, span: Span) -> C.HCaptureKind | None:
		if kind == "ref":
			return C.HCaptureKind.REF
		if kind == "ref_mut":
			return C.HCaptureKind.REF_MUT
		if kind == "copy":
			return C.HCaptureKind.COPY
		if kind == "move":
			return C.HCaptureKind.MOVE
		if kind == "share":
			return C.HCaptureKind.SHARE
		# `kind == "auto"` (bareword `captures(x)` with no mode keyword)
		# was removed at the parser level in 0.31.22 — silently lowered
		# to REF and silently miscompiled escaping closures.  If we
		# ever see "auto" here, it's a stale-path/regenerated-spec bug,
		# not user code; surface it as a compiler bug rather than a
		# silent REF lowering.  See `project_bareword_captures_removed.md`.
		diags.append(
			_cap_diag(
				message=(
					f"unsupported explicit capture kind {kind!r} "
					f"(0.31.22+: capture items must spell mode "
					f"copy/move/share/&/&mut; bareword `captures(x)` "
					f"is no longer accepted)"
				),
				severity="error",
				span=span,
			)
		)
		return None

	explicit_caps = getattr(lambda_expr, "explicit_captures", None)

	if explicit_caps is not None:
		root_usage: dict[int, _CaptureUsage] = {}
		for key, use in usage.items():
			root = key.root_local
			if root is None:
				continue
			entry = root_usage.setdefault(int(root), _CaptureUsage())
			entry.read = entry.read or use.read
			entry.borrow_shared = entry.borrow_shared or use.borrow_shared
			entry.borrow_mut = entry.borrow_mut or use.borrow_mut
			entry.move = entry.move or use.move
			entry.write = entry.write or use.write
			entry.mutated = entry.mutated or use.mutated
			if entry.span == Span():
				entry.span = use.span
		seen_names: set[str] = set()
		explicit_roots: set[int] = set()
		explicit_names: dict[int, str] = {}
		explicit_list: list[C.HCapture] = []
		for cap in explicit_caps:
			if cap.name in seen_names:
				diags.append(
					_cap_diag(
						message="duplicate capture in captures(...) list",
						severity="error",
						span=cap.span,
					)
				)
				continue
			seen_names.add(cap.name)
			if cap.binding_id is None:
				diags.append(
					_cap_diag(
						message="explicit captures require a root identifier from the enclosing scope",
						severity="error",
						span=cap.span,
					)
				)
				continue
			kind = _kind_from_explicit(cap.kind, cap.span)
			if kind is None:
				continue
			# Pre-0.31.22 had a `cap.kind == "auto"` body-usage-driven
			# adjustment (downgrade to REF / REF_MUT based on observed
			# usage, error on move).  Removed with the bareword form;
			# every cap.kind now comes from an explicit user keyword
			# and the lowering is direct.
			explicit_roots.add(int(cap.binding_id))
			explicit_names[int(cap.binding_id)] = cap.name
			explicit_list.append(
				C.HCapture(
					kind=kind,
					key=C.HCaptureKey(root_local=cap.binding_id, proj=()),
					span=cap.span,
				)
			)
		for name in uses.local_names:
			if name in seen_names:
				diags.append(
					_cap_diag(
						message="capture name collides with lambda param/local",
						severity="error",
						span=getattr(lambda_expr, "span", Span()),
					)
				)
		for root_id in uses.root_spans:
			if root_id in explicit_roots:
				continue
			root_names = uses.root_names.get(root_id)
			if root_names is not None and any(name in uses.local_names for name in root_names):
				continue
			span = uses.root_spans[root_id]
			diags.append(
				_cap_diag(
					message="value used in closure body is not listed in captures(...)",
					severity="error",
					span=span,
				)
			)
		for cap in explicit_list:
			if cap.kind is not C.HCaptureKind.REF:
				continue
			root_id = int(cap.key.root_local)
			use = root_usage.get(root_id)
			if use is None:
				continue
			if use.write or use.borrow_mut or use.mutated:
				# The source spelling: a `match` arm binder has an invented name.
				name = explicit_names.get(root_id, "value")
				name = match_binder_source_name(name) or name
				span = use.span if use.span != Span() else cap.span
				diags.append(
					_cap_diag(
						message=f"capture '{name}' is shared; capture &mut {name} to mutate",
						severity="error",
						span=span,
					)
				)
		lambda_expr.captures = explicit_list
		return CaptureDiscoveryResult(captures=explicit_list, diagnostics=diags)

	captures: list[C.HCapture] = []
	capture_as_move = bool(getattr(lambda_expr, "capture_as_move", False))
	for key, use in usage.items():
		if _covered_by_wider_capture(key, usage, capture_as_move=capture_as_move, match_consumes=match_consumes, captured_whole=captured_whole):
			continue
		if use.move and (use.borrow_shared or use.borrow_mut or use.write):
			diags.append(
				_cap_diag(
					message="lambda capture mixes move and borrow/write uses",
					severity="error",
					span=use.span,
				)
			)
		if use.borrow_shared and (use.borrow_mut or use.write):
			diags.append(
				_cap_diag(
					message="lambda capture uses both shared and mutable access",
					severity="error",
					span=use.span,
				)
			)
		kind = _implicit_capture_kind(key, use, capture_as_move=capture_as_move, match_consumes=match_consumes, captured_whole=captured_whole)
		if kind is None:
			continue
		# A MOVE-kind capture of a PROJECTED place (a struct field, not a
		# whole local) is not supported: MIR lowering's projected-capture
		# branch (hir_to_mir.py `cap.key.proj`) only knows how to COPY-READ
		# the projection into the env, not move-and-zero-back the source
		# field. Silently accepting one lets the source struct's own drop
		# later re-drop the same (already captured) field -> UAF. This must
		# be checked against the FINAL decided `kind`, not just `use.move` —
		# `capture_as_move` (escaping/boxed-callback lambdas default plain
		# reads to MOVE, see `_implicit_capture_kind`) can produce a
		# MOVE-kind projected capture with no explicit `move` keyword at all
		# (e.g. passing `p.field` by value to a callee inside a
		# `core.callback0(...)`-boxed lambda, with no `captures(...)`
		# clause) — checking only `use.move` here missed that path.
		#
		# A Copy-AND-BITCOPY-typed projected field (e.g. `p.count: Int`) is
		# safe to downgrade to a plain COPY read instead — there is no
		# ownership to zero back, and a bitcopy value has no refcount to
		# double-own. The lambda-body prologue skips materializing a
		# body-visible local for any projected capture regardless of kind
		# (see `_emit_lambda_capture_prologue`'s `if key.proj: continue`).
		# NOTE: a Copy-but-NON-bitcopy field (`String`, or a Copy
		# struct/variant containing one) is NOT safe this way — routing it
		# through `_copy_if_ref_alias` at env construction/loads was tried
		# and produced a CONFIRMED heap-use-after-free for the struct case
		# (0.33.70 review); see `is_copy_projected_field`'s contract above
		# and `borrow_checker_pass.py::_is_copy_projected_field`'s
		# docstring. Only a typed caller (borrow_checker_pass.py, via
		# `_type_of_place`) can make this call, and it MUST also check
		# bitcopy-ness — untyped callers keep the blanket rejection.
		if kind is C.HCaptureKind.MOVE and key.proj and is_copy_projected_field is not None and is_copy_projected_field(key):
			kind = C.HCaptureKind.COPY
		elif kind is C.HCaptureKind.MOVE and key.proj:
			diags.append(
				_cap_diag(
					message="lambda move captures of projections are not supported yet",
					severity="error",
					span=use.span,
				)
			)
			continue
		captures.append(C.HCapture(kind=kind, key=key, span=use.span))

	def _overlaps(a: C.HCaptureKey, b: C.HCaptureKey) -> bool:
		if a.root_local != b.root_local:
			return False
		if len(a.proj) <= len(b.proj):
			return a.proj == b.proj[: len(a.proj)]
		return b.proj == a.proj[: len(b.proj)]

	for i, cap_a in enumerate(captures):
		for cap_b in captures[i + 1 :]:
			if not _overlaps(cap_a.key, cap_b.key):
				continue
			if all(cap.kind is C.HCaptureKind.REF or (cap.kind is C.HCaptureKind.REF_MUT and not (usage[cap.key].borrow_mut or usage[cap.key].write)) for cap in (cap_a, cap_b)):
				continue
			diags.append(
				_cap_diag(
					message="overlapping lambda captures are not supported with mutable or move captures",
					severity="error",
					span=cap_a.span,
				)
			)

	# What is left overlapping is borrowed: the lambda takes one borrow of the widest place, `&mut` when the body mutates any
	# part of it.  With one capture per part, `bump(p); return p.n;` would hold `&p.n` while it borrows `p` mutably.
	merged: list[C.HCapture] = []
	for cap in captures:
		parts = [c for c in captures if _overlaps(cap.key, c.key)]
		if any(len(c.key.proj) < len(cap.key.proj) for c in parts):
			continue
		if cap.kind is C.HCaptureKind.REF and any(c.kind is C.HCaptureKind.REF_MUT for c in parts):
			cap = C.HCapture(kind=C.HCaptureKind.REF_MUT, key=cap.key, span=cap.span)
		merged.append(cap)
	captures = merged

	sorted_caps = C.sort_captures(captures)
	lambda_expr.captures = sorted_caps
	return CaptureDiscoveryResult(captures=sorted_caps, diagnostics=diags)
