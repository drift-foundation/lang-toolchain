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

from lang.driftc.core.span import Span
from lang.driftc.core.types_core import TypeKind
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


def discover_captures(
	lambda_expr: H.HLambda,
	*,
	is_copy_projected_field: "Callable[[C.HCaptureKey], bool] | None" = None,
	match_consumes: "Callable[[C.HCaptureKey], bool] | None" = None,
) -> CaptureDiscoveryResult:
	"""
	Discover captures for a lambda (v0: locals/params + field projections only).

	`match_consumes`, when given, says whether a by-value `match` on a captured root consumes it; an implicit capture
	is then by move (spec §22.2.1), as it is for `move x`.  It needs the root's type, so every caller that has types
	passes `match_consumes_capture(..)`: the first discovery of a lambda decides its captures.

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
	- Captures are deduped and sorted deterministically.
	"""
	usage: dict[C.HCaptureKey, _CaptureUsage] = {}
	diags: list[Diagnostic] = []
	used_roots: Set[int] = set()
	used_root_spans: dict[int, Span] = {}
	used_root_names: dict[int, set[str]] = {}

	lambda_local_ids: Set[H.BindingId] = set()
	lambda_local_names: Set[str] = set()
	for p in lambda_expr.params:
		if p.binding_id is not None:
			lambda_local_ids.add(p.binding_id)
		lambda_local_names.add(p.name)

	def _record_local_from_stmt(stmt: H.HStmt) -> None:
		if isinstance(stmt, H.HLocalConst) and stmt.binding_id is not None:
			lambda_local_ids.add(stmt.binding_id)
			lambda_local_names.add(stmt.name)
		if isinstance(stmt, H.HLet) and stmt.binding_id is not None:
			lambda_local_ids.add(stmt.binding_id)
			lambda_local_names.add(stmt.name)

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
	) -> None:
		if root is None or root in lambda_local_ids:
			return
		used_roots.add(int(root))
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

	def _walk_projected_place(place: H.HExpr, *, usage_kind: str) -> bool:
		"""Record the use of a place that goes on past its field chain through a dereference (`*p`, `(*p).n`), or a write to
		one that goes on with an index (`xs[0] = 1`): it captures what the field chain names.  True when recorded."""
		whole = place_expr_from_lvalue_expr(place)
		if whole is None or usage_kind == "move":
			return False
		fields: list[str] = []
		for proj in whole.projections:
			if not isinstance(proj, H.HPlaceField):
				break
			fields.append(proj.name)
		mutates = usage_kind in ("write", "borrow_mut", "mutated")
		if not isinstance(whole.projections[len(fields)], H.HPlaceDeref) and not (usage_kind == "write" and not isinstance(place, H.HPlaceExpr)):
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

	def _walk_expr(e: H.HExpr) -> None:
		# Skip nested lambdas; captures are per-lambda.
		if isinstance(e, H.HLambda):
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
			if isinstance(e, H.HPlaceExpr):
				for proj in e.projections:
					if isinstance(proj, H.HPlaceIndex):
						_walk_expr(proj.index)
			return
		if hasattr(H, "HUnsafeExpr") and isinstance(e, getattr(H, "HUnsafeExpr")):
			for st in e.body.statements:
				_walk_stmt(st)
			_walk_expr(e.result)
			return
		# Traverse children
		for child in _iter_expr_children(e):
			_walk_expr(child)

	def _iter_expr_children(e: H.HExpr) -> list[H.HExpr]:
		children: list[H.HExpr] = []
		for field_name in getattr(e, "__dataclass_fields__", {}) or {}:
			val = getattr(e, field_name, None)
			if isinstance(val, H.HExpr):
				children.append(val)
			elif isinstance(val, list):
				for item in val:
					if isinstance(item, H.HExpr):
						children.append(item)
		return children

	def _walk_stmt(s: H.HStmt) -> None:
		_record_local_from_stmt(s)
		if isinstance(s, H.HBlock):
			for st in s.statements:
				_walk_stmt(st)
		elif hasattr(H, "HUnsafeBlock") and isinstance(s, getattr(H, "HUnsafeBlock")):
			for st in s.block.statements:
				_walk_stmt(st)
		elif isinstance(s, H.HExprStmt):
			_walk_expr(s.expr)
		elif isinstance(s, H.HLocalConst):
			pass  # literal value, no captures
		elif isinstance(s, H.HLet):
			_walk_expr(s.value)
		elif isinstance(s, H.HAssign):
			_walk_place_expr(s.target, usage_kind="write")
			_walk_expr(s.value)
		elif isinstance(s, H.HAugAssign):
			_walk_place_expr(s.target, usage_kind="write")
			_walk_expr(s.value)
		elif isinstance(s, H.HIf):
			_walk_expr(s.cond)
			for st in s.then_block.statements:
				_walk_stmt(st)
			if s.else_block:
				for st in s.else_block.statements:
					_walk_stmt(st)
		elif isinstance(s, H.HReturn):
			if s.value is not None:
				_walk_expr(s.value)
		elif isinstance(s, H.HLoop):
			for st in s.body.statements:
				_walk_stmt(st)
		elif isinstance(s, H.HTry):
			for st in s.body.statements:
				_walk_stmt(st)
			for arm in s.catches:
				# Catch-arm binders are local to the arm, not outer
				# captures.  Pre-fix, an explicit-capture lambda
				# enclosing `try { ... } catch ExcType(e) { ... e ... }`
				# fired "value used in closure body is not listed in
				# captures(...)" the moment the arm body referenced
				# `e` — capture discovery walked the arm body without
				# first seeding the binder name as lambda-local, so
				# the type-checker-allocated binding_id for `e`
				# resolved to an outer root.  Name-based seeding here
				# matches the suppression check below
				# (`name in lambda_local_names`).  Bug Q2, 0.31.39.
				added_binder = False
				if arm.binder is not None and arm.binder not in lambda_local_names:
					lambda_local_names.add(arm.binder)
					added_binder = True
				for st in arm.block.statements:
					_walk_stmt(st)
				# Keep the binder in `lambda_local_names` even after
				# the arm exits.  The end-of-walk suppression check
				# at the bottom of `discover_captures` runs against
				# the final set, and `used_root_names` accumulated
				# during the arm walk needs the name to be present
				# at that final check to suppress correctly.  The
				# only practical risk would be a lambda that
				# contains *both* an outer capture named `e` and a
				# catch binder named `e`; Drift has no syntactic way
				# for the post-catch lambda body to reference the
				# shadowed outer `e` (no qualified-outer escape), so
				# in practice the persistent registration is sound.
				_ = added_binder  # noqa: F841 — explicit no-op for the comment above
		elif isinstance(s, H.HThrow):
			_walk_expr(s.value)
		elif isinstance(s, H.HMatchExpr):
			_walk_expr(s)
		elif isinstance(s, H.HTryExpr):
			_walk_expr(s)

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

	# Seed locals from body statements (params already collected).
	if lambda_expr.body_block is not None:
		for stmt in lambda_expr.body_block.statements:
			_record_local_from_stmt(stmt)
			_walk_stmt(stmt)
	if lambda_expr.body_expr is not None:
		_walk_expr(lambda_expr.body_expr)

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
		for name in lambda_local_names:
			if name in seen_names:
				diags.append(
					_cap_diag(
						message="capture name collides with lambda param/local",
						severity="error",
						span=getattr(lambda_expr, "span", Span()),
					)
				)
		for root_id in used_roots:
			if root_id in explicit_roots:
				continue
			root_names = used_root_names.get(root_id)
			if root_names is not None and any(name in lambda_local_names for name in root_names):
				continue
			span = used_root_spans.get(root_id, Span())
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
				name = explicit_names.get(root_id, "value")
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
		if use.move or (use.matched and match_consumes is not None and match_consumes(key)):
			kind = C.HCaptureKind.MOVE
		elif use.borrow_mut or use.write:
			kind = C.HCaptureKind.REF_MUT
		elif use.borrow_shared:
			kind = C.HCaptureKind.REF_MUT if use.mutated else C.HCaptureKind.REF
		elif use.read or use.mutated:
			kind = C.HCaptureKind.MOVE if capture_as_move else C.HCaptureKind.REF_MUT if use.mutated else C.HCaptureKind.REF
		else:
			continue
		# A MOVE-kind capture of a PROJECTED place (a struct field, not a
		# whole local) is not supported: MIR lowering's projected-capture
		# branch (hir_to_mir.py `cap.key.proj`) only knows how to COPY-READ
		# the projection into the env, not move-and-zero-back the source
		# field. Silently accepting one lets the source struct's own drop
		# later re-drop the same (already captured) field -> UAF. This must
		# be checked against the FINAL decided `kind`, not just `use.move` —
		# `capture_as_move` (escaping/boxed-callback lambdas default plain
		# reads to MOVE, see the `elif use.read` branch above) can produce a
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
