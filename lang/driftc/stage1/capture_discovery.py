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
	# A callback inside reads the value, but does not take it, because a lambda around it keeps it (`EnclosingCaptures`).  A lambda
	# for which that is not so takes it by value, also when it borrows it `&` elsewhere.
	taken: bool = False
	# A lambda inside writes the value.  With `taken` that is a write here: the callback that holds both lambdas borrows the value
	# `&mut`, as it does for a write of its own.
	written_inside: bool = False
	# The position that the capture gets.  A plain read of a variable gives none: errors about the lambda as a whole, such as an
	# escaping reference, are then reported at the lambda.
	span: Span = Span()
	# The position of the first use, whatever it is, for the errors of discovery itself.
	first_use: Span = Span()

	def add(self, other: "_CaptureUsage") -> None:
		"""Count the uses of `other` as uses of this place too.  The positions stay those of the first use that has one."""
		self.read = self.read or other.read
		self.borrow_shared = self.borrow_shared or other.borrow_shared
		self.borrow_mut = self.borrow_mut or other.borrow_mut
		self.move = self.move or other.move
		self.write = self.write or other.write
		self.mutated = self.mutated or other.mutated
		self.matched = self.matched or other.matched
		self.taken = self.taken or other.taken
		self.written_inside = self.written_inside or other.written_inside
		if self.span == Span():
			self.span = other.span
		if self.first_use == Span():
			self.first_use = other.first_use


def _use_span(expr: H.HExpr) -> Span:
	"""The position of a used place.  A field access has none of its own: it is reported where its root is."""
	node: object = expr
	while node is not None:
		span = getattr(node, "loc", None)
		if span is not None and span != Span():
			return span
		node = node.base if isinstance(node, H.HPlaceExpr) else getattr(node, "subject", None)
	return Span()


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


@dataclass(frozen=True)
class EnclosingCaptures:
	"""What the lambdas around a lambda have captured and keep, for the implicit captures of the lambda inside.

	A callback can be called again, so what it captured stays in its environment: a lambda in its body that only reads such a
	value borrows or copies it.  The same holds for what a lambda around it holds by reference."""
	kept_roots: frozenset[int]
	# Whether the value of a root is Copy; None if its type cannot tell.
	is_copy: "Callable[[C.HCaptureKey], bool | None]"
	# The block constants declared around the lambda inside.  None is a kept root, at any depth.
	const_ids: frozenset[int] = frozenset()


def enclosing_captures(around: H.HLambda | None, binding_types, type_table, *, captures: "list[C.HCapture] | None" = None, copy_type_params: frozenset = frozenset(), const_ids: frozenset = frozenset()) -> EnclosingCaptures:
	"""The `enclosing` argument of `discover_captures` for the lambdas directly in the body of `around` (None: a named function).

	`captures` replaces `around.captures` where the binding ids of the body differ.  A captured block constant (`const_ids`) is no
	value that could be taken: each use makes its own."""
	def is_copy(key: C.HCaptureKey) -> bool | None:
		ty = binding_types.get(int(key.root_local))
		if ty is None:
			return None
		status = type_table.copy_status(ty)
		return True if status is None and ty in copy_type_params else status

	kept: set[int] = set()
	if around is not None:
		boxed = bool(getattr(around, "capture_as_move", False))
		for cap in (around.captures if captures is None else captures) or []:
			# An immediately invoked lambda runs once, so it may give away what it took.
			owned = boxed and cap.kind in (C.HCaptureKind.MOVE, C.HCaptureKind.SHARE)
			# Each call has a copy of its own, but the body may use it after it made the lambda inside.
			copied = cap.kind is C.HCaptureKind.COPY and is_copy(cap.key) is True
			borrowed = around.explicit_captures is None and cap.kind in (C.HCaptureKind.REF, C.HCaptureKind.REF_MUT)
			if not cap.key.proj and (owned or copied or borrowed):
				kept.add(int(cap.key.root_local))
	return EnclosingCaptures(kept_roots=frozenset(kept) - const_ids, is_copy=is_copy, const_ids=const_ids)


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
	kept_copy: "Callable[[C.HCaptureKey], bool | None] | None" = None,
) -> C.HCaptureKind | None:
	"""The capture mode of a lambda without a `captures(...)` list for one used place (spec §22.2.1).

	A boxed lambda (`capture_as_move`) takes what it reads by value.  Not a caught error: a read borrows it, as the spec says
	of every read, so that it does not leave the arm, which owns it and may `rethrow` it, without a `move`.  Nor a value that a
	lambda around this one keeps (`kept_copy` is given, and says whether the value is Copy): taking it would leave nothing for
	the next call of that lambda.  A Copy value is copied and any other is borrowed."""
	if captured_whole is not None and captured_whole(key.root_local):
		capture_as_move = False
	written = use.borrow_mut or use.write or (use.taken and use.written_inside)
	if use.move or (use.taken and kept_copy is None and not written) or (use.matched and match_consumes is not None and match_consumes(key)):
		return C.HCaptureKind.MOVE
	if written:
		return C.HCaptureKind.REF_MUT
	if use.borrow_shared:
		return C.HCaptureKind.REF_MUT if use.mutated else C.HCaptureKind.REF
	if use.read or use.mutated:
		if capture_as_move and kept_copy is not None and not key.proj:
			is_copy = kept_copy(key)
			if is_copy is not None:
				return C.HCaptureKind.REF_MUT if use.mutated else C.HCaptureKind.COPY if is_copy else C.HCaptureKind.REF
		return C.HCaptureKind.MOVE if capture_as_move else C.HCaptureKind.REF_MUT if use.mutated else C.HCaptureKind.REF
	return None


def _collect_uses(
	lambda_expr: H.HLambda,
	*,
	match_consumes: "Callable[[C.HCaptureKey], bool] | None",
	captured_whole: "Callable[[H.BindingId], bool] | None",
	enclosing: EnclosingCaptures | None = None,
	kept_around: "Callable[[H.BindingId], bool]",
) -> _LambdaUses:
	"""Walk a lambda body, and the lambdas nested in it, for the places it uses from outside.  Changes no node.

	`kept_around` says which of these a lambda around this one keeps (`EnclosingCaptures`)."""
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
		first_use: Span,
		root_name: str | None = None,
		*,
		span: Span = Span(),
		read: bool = False,
		borrow_shared: bool = False,
		borrow_mut: bool = False,
		move: bool = False,
		write: bool = False,
		mutated: bool = False,
		matched: bool = False,
		taken: bool = False,
		written_inside: bool = False,
	) -> None:
		if root is None or root in lambda_local_ids:
			return
		if fields and captured_whole is not None and captured_whole(root):
			fields = []
		if int(root) not in used_root_spans:
			used_root_spans[int(root)] = first_use
		if root_name is not None and root_name != "":
			used_root_names.setdefault(int(root), set()).add(root_name)
		key = C.HCaptureKey(root_local=root, proj=tuple(C.HCaptureProj(field=f) for f in fields))
		usage.setdefault(key, _CaptureUsage()).add(_CaptureUsage(read=read, borrow_shared=borrow_shared, borrow_mut=borrow_mut, move=move, write=write, mutated=mutated, matched=matched, taken=taken, written_inside=written_inside, span=span, first_use=first_use))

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
		_add_usage(whole.base.binding_id, fields, _use_span(place), root_name=whole.base.name, span=getattr(place, "loc", Span()), read=not mutates, mutated=mutates)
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
						span=_use_span(place),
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
				_use_span(place),
				root_name=root_name,
				span=getattr(place, "loc", Span()),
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

	def _kept(root: H.BindingId) -> bool:
		"""Whether `lambda_expr` or a lambda around it keeps `root`: a callback keeps all that it captures, and that is all it
		uses but its own locals.  This holds without types as well, so every discovery gives an outer callback the same captures."""
		if root in lambda_local_ids:
			return False
		return bool(getattr(lambda_expr, "capture_as_move", False)) or kept_around(root)

	def _walk_nested_lambda(lam: H.HLambda) -> None:
		"""Making a nested lambda uses what that lambda captures: a borrow is a read or a mutation here, a move is a move.

		The nested lambda reports the errors of its own captures.  One of them is a move out of a field, so that is only a
		read here."""
		if lam.explicit_captures is not None:
			for cap in lam.explicit_captures:
				_add_usage(cap.binding_id, [], cap.span, root_name=cap.name, span=cap.span, read=cap.kind not in ("move", "ref_mut"), mutated=cap.kind == "ref_mut", move=cap.kind == "move")
			return
		nested = _collect_uses(lam, match_consumes=match_consumes, captured_whole=captured_whole, enclosing=enclosing, kept_around=_kept)
		for key, use in _merge_overlapping_uses(nested.usage).items():
			kind = wanted = _implicit_capture_kind(key, use, capture_as_move=bool(getattr(lam, "capture_as_move", False)), match_consumes=match_consumes, captured_whole=captured_whole)
			if kind is None:
				continue
			if _kept(key.root_local):
				kind = _implicit_capture_kind(key, use, capture_as_move=bool(getattr(lam, "capture_as_move", False)), match_consumes=match_consumes, captured_whole=captured_whole, kept_copy=enclosing.is_copy if enclosing is not None else lambda _key: False)
			moves = kind is C.HCaptureKind.MOVE and not key.proj
			mutates = kind is C.HCaptureKind.REF_MUT
			for root_name in sorted(nested.root_names.get(int(key.root_local), ())) or [None]:
				_add_usage(key.root_local, [p.field for p in key.proj], use.first_use, root_name=root_name, span=use.span, read=not moves and not mutates, move=moves, mutated=mutates, matched=use.matched, taken=(use.taken or wanted is C.HCaptureKind.MOVE) and not moves and not key.proj, written_inside=mutates and (use.write or use.borrow_mut or use.written_inside))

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
				_add_usage(scrutinee.binding_id, [], _use_span(e.scrutinee), root_name=scrutinee.name, span=getattr(e.scrutinee, "loc", Span()), read=True, matched=True)
		if isinstance(e, H.HField) and e.computed:
			_walk_expr(e.subject)
			return
		if isinstance(e, H.HVar):
			_add_usage(e.binding_id, [], _use_span(e), root_name=e.name, read=True, mutated=e.reborrowed_mut)
			return
		elif isinstance(e, (H.HPlaceExpr, H.HField)):
			flattened = _flatten_field_chain(e)
			if flattened is not None:
				root, fields, root_name = flattened
				_add_usage(root, fields, _use_span(e), root_name=root_name, span=getattr(e, "loc", Span()), read=True, mutated=isinstance(e, H.HField) and e.reborrowed_mut)
			elif isinstance(e, H.HPlaceExpr):
				root = getattr(e.base, "binding_id", None)
				if root is not None and root not in lambda_local_ids:
					diags.append(
						_cap_diag(
							message="lambda captures support field projections only in v0",
							severity="error",
							span=_use_span(e),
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


def _merge_overlapping_uses(usage: dict[C.HCaptureKey, _CaptureUsage]) -> dict[C.HCaptureKey, _CaptureUsage]:
	"""One entry per captured place: the uses of a part (`g.items`) count as uses of the widest place used around it (`g`).

	The lambda takes that place once, in the mode that all these uses need together.  With a capture for each of them,
	`bump(p); return p.n;` would hold `&p.n` while it borrows `p` mutably, and `val q = d.n; eat(move d)` would borrow a part
	of what it moves in.  The merge comes before the mode is chosen, for a nested lambda too: a boxed one takes `s` by move for
	`s` alone, but by `&mut` for `s.n = 2; val q = s;`."""
	merged: dict[C.HCaptureKey, _CaptureUsage] = {}
	for key, use in usage.items():
		widest = next(k for k in (C.HCaptureKey(root_local=key.root_local, proj=key.proj[:n]) for n in range(len(key.proj) + 1)) if k in usage)
		merged.setdefault(widest, _CaptureUsage()).add(use)
	return merged


def discover_captures(
	lambda_expr: H.HLambda,
	*,
	is_copy_projected_field: "Callable[[C.HCaptureKey], bool] | None" = None,
	match_consumes: "Callable[[C.HCaptureKey], bool] | None" = None,
	captured_whole: "Callable[[H.BindingId], bool] | None" = None,
	enclosing: EnclosingCaptures | None = None,
) -> CaptureDiscoveryResult:
	"""
	Discover captures for a lambda (v0: locals/params + field projections only).

	`match_consumes`, when given, says whether a by-value `match` on a captured root consumes it; an implicit capture
	is then by move (spec §22.2.1), as it is for `move x`.  It needs the root's type, so every caller that has types
	passes `match_consumes_capture(..)`: the first discovery of a lambda decides its captures.

	`captured_whole`, when given, says whether a use of a part of a root (`e.n`) captures the root.  Every caller that has
	types passes `roots_captured_whole(..)`.

	`enclosing`, when given, says which outer bindings the lambdas around this one keep; an implicit capture does not take those
	(`_implicit_capture_kind`).  The final captures of a nested lambda come from `validate_lambdas_non_retaining`, which passes it.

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
	- A place and its parts are one capture, of the widest place that is used (`_merge_overlapping_uses`).
	- Captures are deduped and sorted deterministically.
	"""
	kept_roots = enclosing.kept_roots if enclosing is not None else frozenset()
	uses = _collect_uses(lambda_expr, match_consumes=match_consumes, captured_whole=captured_whole, enclosing=enclosing, kept_around=lambda root: int(root) in kept_roots)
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
			root_usage.setdefault(int(root), _CaptureUsage()).add(use)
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
	for key, use in _merge_overlapping_uses(usage).items():
		# Whether a borrow in the body is over when the place is changed or moved is for the borrow check of the body.
		kept = int(key.root_local) in kept_roots
		kind = _implicit_capture_kind(key, use, capture_as_move=capture_as_move, match_consumes=match_consumes, captured_whole=captured_whole, kept_copy=enclosing.is_copy if kept else None)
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
					span=use.first_use,
				)
			)
			continue
		captures.append(C.HCapture(kind=kind, key=key, span=use.span))

	sorted_caps = C.sort_captures(captures)
	lambda_expr.captures = sorted_caps
	return CaptureDiscoveryResult(captures=sorted_caps, diagnostics=diags)
