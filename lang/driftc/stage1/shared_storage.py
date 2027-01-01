# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Shared and type-erased storage holds no reference (spec 5.14.1, 5.10.1, 6.9).

An `Arc` can outlive any one scope, and its owners see each other's writes. A
reference in it could be read through one owner after the scope that another
owner took it from has ended. So the value in an `Arc` must be `Unborrowed`:
it stores no reference, as `TypeTable.stores_ref` answers. The type of an
`Arc` shows what it holds, except where a type is erased on the way in. That
gives three rules:

- `Arc<T>` and `ConstArc<T>` may not be formed over a `T` that stores a
  reference. Whatever type contains such an `Arc` (`Sender<T>`,
  `VirtualThread<T>`, a user struct) is judged by looking through it.
- `std.runtime`'s `type_box<T>` and the `set<T>` of its two registries hide `T`
  behind bytes that live on: `T` may not store a reference.
- An interface value made from a value that stores a reference does not escape,
  as a closure with borrowed captures does not: it may be used where it is made
  and handed to a parameter that does not keep it. That includes the view that
  `&mut Concrete` becomes where a `&mut Interface` is wanted: `mem.replace` can
  move it out through the parameter.

The rules are checked on concrete types, at three places: the functions as
written, the declarations (nothing may use one) and the instances of generic
functions. A type variable answers "unknown" and is judged in the instance.
All of them report `E_SHARED_HOLDS_REFERENCE`.

The checks run after the capture checks and the origin analysis
(`ref_origins`), on a program both accept: those name an escaping callback or a
reference to a dead local more precisely.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Collection, Iterator, Mapping

from lang.driftc.core.diagnostics import Diagnostic
from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.span import Span
from lang.driftc.core.types_core import ContainsRef, TypeId, TypeKind, TypeParamId, TypeTable
from lang.driftc.method_registry import CallableDecl
from lang.driftc.method_resolver import MethodResolution
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.closures import HCaptureKind
from lang.driftc.stage1.lambda_validate import callee_param, param_level_local
from lang.driftc.stage1.node_ids import iter_hir_walk
from lang.driftc.stage1.ref_origins import _first_span

E_SHARED_HOLDS_REFERENCE = "E_SHARED_HOLDS_REFERENCE"

# The two owners of shared storage. Every other shared type is built on one of them.
_ARC_TYPES = {("std.core.arc", "Arc"), ("std.core.const_arc", "ConstArc")}
# Generic functions that keep a value of their type argument where its type does not show, and what they do with it.
_ERASING_FNS = {
	("std.runtime", "type_box"): ("type_box", "hides the type of its value"),
	("std.runtime", "GlobalRegistry::set"): ("GlobalRegistry.set", "keeps its value for as long as the program runs"),
	("std.runtime", "ThreadRegistry::set"): ("ThreadRegistry.set", "keeps its value for as long as the thread runs"),
}


@dataclass(frozen=True)
class _Violation:
	# The types that are wrong. More than one only for a library type that keeps its value in several.
	arcs: tuple[TypeId, ...]
	message: str


@dataclass(frozen=True)
class ProgramView:
	"""What is known about the functions that a call can reach."""
	typed_fns: Mapping[FunctionId, object]
	# With the escape levels of callable parameters, unless `semantic_world` has them.
	signatures: Mapping[FunctionId, object]
	# The call resolutions of a function where they are not the recorded ones.
	call_resolutions: Mapping[FunctionId, Mapping[int, object]] = field(default_factory=dict)
	semantic_world: object | None = None
	# The typed body of a function that is not in `typed_fns`: a generic function of a package. None for one without a body.
	package_body: Callable[[FunctionId], object | None] | None = None

	def typed_fn(self, fn_id: FunctionId) -> object | None:
		typed_fn = self.typed_fns.get(fn_id)
		return self.package_body(fn_id) if typed_fn is None and self.package_body is not None else typed_fn


class SharedStorageChecker:
	"""The rules above over one type table."""

	def __init__(self, type_table: TypeTable) -> None:
		self.table = type_table
		# Types from which no `Arc` over a reference can be reached.
		self._clean: set[TypeId] = set()

	# ── Types ──────────────────────────────────────────────────────

	def _stores_ref(self, ty: TypeId) -> bool:
		return self.table.stores_ref(ty) is ContainsRef.YES

	def _resolved(self, ty: TypeId) -> TypeId:
		td = self.table.get(ty)
		if td.kind is TypeKind.FORWARD_NOMINAL:
			target = self.table._forward_nominal_target(td)
			return ty if target is None else target
		return ty

	def _type_args(self, ty: TypeId) -> list[TypeId]:
		"""The type arguments of a nominal type; the parts of any other type."""
		kind = self.table.get(ty).kind
		inst = None
		if kind is TypeKind.STRUCT:
			inst = self.table.struct_instances.get(ty)
		elif kind is TypeKind.VARIANT:
			inst = self.table.variant_instances.get(ty)
		elif kind is TypeKind.INTERFACE:
			inst = self.table.interface_instances.get(ty)
		else:
			return list(self.table.get(ty).param_types)
		return list(inst.type_args) if inst is not None else []

	def type_name(self, ty: TypeId) -> str:
		"""The type as the source writes it, without module names."""
		td = self.table.get(ty)
		args = [self.type_name(arg) for arg in self._type_args(ty)]
		if td.kind is TypeKind.REF:
			return ("&mut " if td.ref_mut else "&") + args[0]
		if td.kind is TypeKind.FUNCTION and args:
			return f"Fn({', '.join(args[:-1])}) {'' if td.can_throw() else 'nothrow '}-> {args[-1]}"
		return f"{td.name}<{', '.join(args)}>" if args else td.name

	def _fields(self, ty: TypeId) -> list[tuple[str, TypeId]]:
		"""What a struct or a variant stores, each with the words a message uses for the place."""
		td = self.table.get(ty)
		if td.kind is TypeKind.STRUCT:
			inst = self.table.struct_instances.get(ty)
			names, types = (inst.field_names, inst.field_types) if inst is not None else (td.field_names or [], td.param_types)
			return [(f"field '{name}'", fty) for name, fty in zip(names, types)]
		if td.kind is TypeKind.VARIANT:
			variant = self.table.variant_instances.get(ty)
			return [(f"field '{name}' of '{arm.name}'", fty) for arm in (variant.arms if variant is not None else []) for name, fty in zip(arm.field_names, arm.field_types)]
		return []

	def _is_bad_arc(self, ty: TypeId) -> bool:
		td = self.table.get(ty)
		if td.kind is not TypeKind.STRUCT or (td.module_id, td.name) not in _ARC_TYPES:
			return False
		args = self._type_args(ty)
		return len(args) == 1 and self._stores_ref(args[0])

	def _reaches_bad_arc(self, ty: TypeId) -> bool:
		"""Is an `Arc` over a reference part of this type, whether a value of it stores that `Arc` or only names it?"""
		seen: set[TypeId] = set()
		stack = [ty]
		while stack:
			tid = self._resolved(stack.pop())
			if tid in seen or tid in self._clean:
				continue
			seen.add(tid)
			if self._is_bad_arc(tid):
				return True
			stack.extend(self._type_args(tid))
			stack.extend(fty for _place, fty in self._fields(tid))
		self._clean |= seen
		return False

	def _stored(self, ty: TypeId) -> list[tuple[str, TypeId]]:
		"""What a value of `ty` stores, as `TypeTable.stores_ref` sees it; a part without a name of its own has no words."""
		td = self.table.get(ty)
		if td.kind in (TypeKind.REF, TypeKind.INTERFACE, TypeKind.RAW_PTR, TypeKind.FUNCTION):
			return []
		if td.kind is TypeKind.VARIANT:
			return self._fields(ty)
		if td.kind is not TypeKind.STRUCT:
			return [("", part) for part in td.param_types]
		inst = self.table.struct_instances.get(ty)
		hidden = inst.type_args if inst is not None and self.table._hides_type_arg(ty, inst.base_id) else []
		return self._fields(ty) + [("", arg) for arg in hidden]

	def _is_library_type(self, ty: TypeId) -> bool:
		return (self.table.get(ty).module_id or "").startswith(("std.", "lang."))

	def _args_stored_in(self, args: list[TypeId], ty: TypeId) -> list[TypeId]:
		"""Those of `args` that store a reference and are kept in a value of `ty`: they are why `ty` stores one."""
		seen: set[TypeId] = set()
		stack = [ty]
		while stack:
			tid = self._resolved(stack.pop())
			if tid not in seen and self._stores_ref(tid):
				seen.add(tid)
				stack.extend(part for _place, part in self._stored(tid))
		return [arg for arg in args if self._resolved(arg) in seen]

	def _ref_path(self, ty: TypeId, seen: set[TypeId]) -> list[str] | None:
		"""The steps from `ty`, which stores a reference, to that reference."""
		ty = self._resolved(ty)
		td = self.table.get(ty)
		name = self.type_name(ty)
		if td.kind is TypeKind.REF:
			return [name]
		if ty in seen or not self._stores_ref(ty):
			return None
		seen.add(ty)
		steps = self._stored(ty)
		if self._is_library_type(ty):
			# The private fields of a library type mean nothing to the reader; its type argument does.
			steps = [("", arg) for arg in self._args_stored_in(self._type_args(ty), ty)] + steps
		for place, part in steps:
			rest = self._ref_path(part, seen)
			if rest is not None:
				return [name, *([place] if place else []), *rest]
		return None

	def ref_path(self, ty: TypeId) -> str:
		return " -> ".join(self._ref_path(ty, set()) or [self.type_name(ty)])

	def _owned_advice(self, ty: TypeId) -> str:
		path = self._ref_path(ty, set())
		owned = path[-1].removeprefix("&mut ").removeprefix("&") if path else "T"
		return f"Keep the owned value there ({owned}, or Arc<{owned}>), or an index or a key"

	def _bad_arcs(self, ty: TypeId) -> Iterator[list[tuple[TypeId, bool]]]:
		"""Every distinct `Arc` over a reference that is part of `ty`, each as the way to it: the types from `ty` to the
		`Arc`, and for each whether the next one is a field of it (and not a type argument).

		An `Arc` inside another one that is reported is not looked for: the outer one is wrong because of it."""
		seen: set[TypeId] = set()
		stack: list[list[tuple[TypeId, bool]]] = [[(ty, False)]]
		while stack:
			way = stack.pop()
			tid = self._resolved(way[-1][0])
			if tid in seen:
				continue
			seen.add(tid)
			way[-1] = (tid, False)
			if self._is_bad_arc(tid):
				yield way
				continue
			parts = [(arg, False) for arg in self._type_args(tid)] + [(fty, True) for _place, fty in self._fields(tid)]
			for part, is_field in reversed(parts):
				stack.append([*way[:-1], (tid, is_field), (part, False)])

	def violations(self, ty: TypeId) -> list[_Violation]:
		"""What is wrong with a type: one entry for each distinct `Arc` over a reference in it.

		The message names the `Arc`, or the library type whose private field it is (`Sender<&T>`, also inside an
		`Optional` or a user struct). If a type argument of a user type brings the reference in, it names that type too."""
		if not self._reaches_bad_arc(ty):
			return []
		out: dict[object, _Violation] = {}
		for way in self._bad_arcs(ty):
			arc = way[-1][0]
			held = self._type_args(arc)[0]
			key: object = arc
			outer: TypeId | None = None
			library: TypeId | None = None
			for carrier, by_field in way[:-1]:
				kept = self._args_stored_in(self._type_args(carrier), held) if by_field else []
				if kept and self._is_library_type(carrier):
					library, held = carrier, kept[0]
					key = (library, held)
					break
				if kept and outer is None:
					outer = carrier
			inside = f" in '{self.type_name(outer)}'" if outer is not None else ""
			if library is not None:
				what = f"'{self.type_name(library)}'{inside} keeps its value in shared storage ({self.table.get(arc).name}), and that value holds a reference"
			else:
				what = f"'{self.type_name(arc)}'{inside} cannot hold a reference"
			known = out[key].arcs if key in out else ()
			out[key] = _Violation((*known, arc), f"{what}: {self.ref_path(held)}. Shared storage can outlive the scope the reference points into. {self._owned_advice(held)}")
		return list(out.values())

	# ── Declarations ───────────────────────────────────────────────

	def check_declarations(self) -> list[Diagnostic]:
		"""Every struct field, variant field and interface method signature that the program declares.

		A function body may never mention the type, so this is where an unused declaration is caught. In a generic
		declaration the parameters stay type variables: only a reference that the declaration writes itself counts.
		A struct or a variant of a package has no source location here and was checked when the package was built.

		This makes types that the program does not use, so it works on a copy of the table: a package lists the types
		of its table."""
		return SharedStorageChecker(self.table.scratch_copy())._check_declarations()

	def _check_declarations(self) -> list[Diagnostic]:
		table = self.table
		diags: list[Diagnostic] = []

		def _report(ty: TypeId, where: str, loc: object) -> None:
			for found in self.violations(ty):
				diags.append(_error(f"{where}: {found.message}", Span.from_loc(loc) if loc is not None else Span()))

		for base_id, schema in list(table.struct_bases.items()):
			if schema.decl_loc is None:
				continue
			ty = table.ensure_struct_template(base_id, [table.ensure_typevar(p) for p in table.struct_type_param_ids[base_id]]) if schema.type_params else base_id
			for place, fty in self._fields(ty):
				_report(fty, f"{place} of '{schema.name}'", schema.decl_loc)
		for base_id, schema in list(table.variant_schemas.items()):
			if schema.decl_loc is None:
				continue
			ty = table.ensure_variant_template(base_id, [table.ensure_typevar(p) for p in table.variant_type_param_ids[base_id]]) if schema.type_params else base_id
			for place, fty in self._fields(ty):
				_report(fty, f"{place} of variant '{schema.name}'", schema.decl_loc)
		for schema in list(table.interface_bases.values()):
			for method in schema.methods:
				# The same stand-ins for the type parameters as in `TypeChecker.validate_interface_schemas`.
				owner = FunctionId(module="lang.__internal", name=f"__interface_{schema.module_id}::{schema.name}::{method.name}", ordinal=0)
				type_args = [table.ensure_typevar(TypeParamId(owner=owner, index=i)) for i in range(len(schema.type_params) + len(method.type_params))]
				parts = [(f"parameter '{p.name}'", p.type_expr) for p in method.params if p.name != "self"]
				if method.return_type is not None:
					parts.append(("result", method.return_type))
				for part, expr in parts:
					_report(table._eval_generic_type_expr(expr, type_args, module_id=schema.module_id), f"{part} of interface method '{schema.name}.{method.name}'", schema.decl_loc)
		return diags

	# ── Function bodies ────────────────────────────────────────────

	def check_function(self, typed_fn: object, signature: object | None) -> list[Diagnostic]:
		"""The types in the signature and the body of a function, and the type arguments of its calls."""
		diags: list[Diagnostic] = []
		reported: set[object] = set()
		# Where an expression without a location of its own (a function reference) is: the statement around it.
		nearest = Span.from_loc(getattr(signature, "loc", None))

		def _span(*nodes: object) -> Span:
			span = _first_span(*nodes)
			return span if span.line is not None else nearest

		def _types(types: list[TypeId], *places: object) -> None:
			for ty in types:
				for found in self.violations(ty):
					if not reported.issuperset(found.arcs):
						diags.append(_error(found.message, _span(*places)))
					reported.update(found.arcs)

		sig_types = [typed_fn.binding_types[bid] for bid in typed_fn.param_bindings if bid in typed_fn.binding_types]
		if signature is not None and signature.return_type_id is not None:
			sig_types.append(signature.return_type_id)
		_types(sig_types)
		for node in iter_hir_walk(typed_fn.body):
			if isinstance(node, H.HStmt) and getattr(node, "loc", None) is not None and node.loc.line is not None:
				nearest = node.loc
			if isinstance(node, H.HLet) and node.binding_id in typed_fn.binding_types:
				_types([typed_fn.binding_types[node.binding_id]], node.value, node)
			if not isinstance(node, H.HExpr):
				continue
			inst = typed_fn.instantiations_by_callsite_id.get(getattr(node, "callsite_id", None)) or typed_fn.instantiations_by_node_id.get(node.node_id)
			if inst is not None:
				key = (inst.target_key.module_path, inst.target_key.name)
				erasing = _ERASING_FNS.get(key)
				if erasing is not None and self._stores_ref(inst.type_args[-1]) and (key, inst.type_args) not in reported:
					reported.add((key, inst.type_args))
					held = inst.type_args[-1]
					diags.append(_error(f"'{erasing[0]}' {erasing[1]}, which cannot hold a reference: {self.ref_path(held)}. {self._owned_advice(held)}", _span(node)))
			own = typed_fn.expr_types.get(node.node_id)
			_types(([own] if own is not None else []) + (list(inst.type_args) if inst is not None else []), node)
		return diags

	# ── Interface values ───────────────────────────────────────────

	def _borrowing_conversions(self, typed_fn: object) -> dict[int, tuple[TypeId, TypeId]]:
		"""The expressions that become an interface value and store a reference, each with the interface and the type it
		is made from.

		`&mut Concrete` given for a `&mut Interface` parameter makes one too, without a word in the source: a view of the
		caller's storage, which the parameter points at. The view is a borrow whatever `Concrete` stores. Behind a `&`
		parameter it cannot be moved out."""
		out: dict[int, tuple[TypeId, TypeId]] = {}
		for node_id, iface in typed_fn.iface_coercions.items():
			src = typed_fn.expr_types.get(node_id)
			if src is not None and self._stores_ref(src):
				out[node_id] = (iface, src)
		for node_id, target in typed_fn.borrowed_iface_coercions.items():
			ref = self.table.get(target)
			if ref.ref_mut:
				out[node_id] = (ref.param_types[0], typed_fn.expr_types.get(node_id, target))
		return out

	def check_interface_values(self, typed_fns: Mapping[FunctionId, object], program: Callable[[], ProgramView]) -> dict[FunctionId, list[Diagnostic]]:
		"""Interface values made from a value that stores a reference may not leave the function.

		`program` is asked only if a function makes such a value."""
		out: dict[FunctionId, list[Diagnostic]] = {}
		flows: _InterfaceFlows | None = None
		for fn_id, typed_fn in typed_fns.items():
			conversions = self._borrowing_conversions(typed_fn)
			if not conversions:
				continue
			if flows is None:
				flows = _InterfaceFlows(self.table, program())
			for node in flows.escaping(fn_id, conversions.keys()):
				iface, src = conversions[node.node_id]
				out.setdefault(fn_id, []).append(_error(
					f"interface value '{self.type_name(iface)}' made from '{self.type_name(src)}' leaves the scope it is made in, and the value holds a reference: {self.ref_path(src)}. "
					"It may be used where it is made or passed to a parameter that does not keep it, but not returned or stored. Let the value own its data instead",
					_first_span(node),
				))
		return out


def _error(message: str, span: Span) -> Diagnostic:
	return Diagnostic(message=message, code=E_SHARED_HOLDS_REFERENCE, severity="error", phase="typecheck", span=span)


# Where the value of an expression goes: nowhere (it is used and dropped, or borrowed), out of the function's sight,
# into a local variable (its binding id), or into a parameter of a function that is called.
_STAYS = object()
_ESCAPES = object()


@dataclass(frozen=True)
class _Param:
	fn_id: FunctionId
	index: int


class _InterfaceFlows:
	"""Where interface values go, through the functions of a program.

	A value escapes if some way from it leads out of sight. A parameter of an interface type `I` or `&mut I` is followed
	into the body of its function like a local there, so both are judged by the same rules. Every other parameter must
	be known not to keep its argument."""

	def __init__(self, type_table: TypeTable, program: ProgramView) -> None:
		self.table = type_table
		self.program = program
		self._flows: dict[FunctionId, _InterfaceFlow] = {}

	def _flow(self, fn_id: FunctionId) -> "_InterfaceFlow":
		if fn_id not in self._flows:
			typed_fn = self.program.typed_fn(fn_id)
			self._flows[fn_id] = _InterfaceFlow(typed_fn, self.table, self.program.signatures, self.program.call_resolutions.get(fn_id, typed_fn.call_resolutions))
		return self._flows[fn_id]

	def escaping(self, fn_id: FunctionId, conversions: Collection[int]) -> Iterator[H.HExpr]:
		seen_nodes: set[int] = set()
		for node, sink in self._flow(fn_id).values:
			if node.node_id in conversions and node.node_id not in seen_nodes and self._escapes(fn_id, sink):
				seen_nodes.add(node.node_id)
				yield node

	def _escapes(self, fn_id: FunctionId, sink: object) -> bool:
		seen: set[tuple[FunctionId, object]] = set()
		stack = [(fn_id, sink)]
		while stack:
			fn_id, cur = stack.pop()
			if cur is _ESCAPES:
				return True
			if cur is _STAYS or (fn_id, cur) in seen:
				continue
			seen.add((fn_id, cur))
			if not isinstance(cur, _Param):
				stack.extend((fn_id, use) for use in self._flow(fn_id).uses.get(cur, ()))
			elif not param_level_local(cur.fn_id, cur.index, signatures_by_id=self.program.signatures, semantic_world=self.program.semantic_world):
				binding = self._followed(cur)
				if binding is None:
					return True
				stack.append((cur.fn_id, binding))
		return False

	def _followed(self, param: _Param) -> int | None:
		"""The binding of a parameter that is an interface value, or `&mut` to one, in a function with a body."""
		sig = self.program.signatures.get(param.fn_id)
		if sig is None or not sig.param_type_ids or param.index >= len(sig.param_type_ids):
			return None
		td = self.table.get(sig.param_type_ids[param.index])
		if td.kind is TypeKind.REF and td.ref_mut:
			td = self.table.get(td.param_types[0])
		if td.kind is not TypeKind.INTERFACE:
			return None
		# Asked last: the body of a package function may have to be type-checked first.
		typed_fn = self.program.typed_fn(param.fn_id)
		if typed_fn is None or param.index >= len(typed_fn.param_bindings):
			return None
		return int(typed_fn.param_bindings[param.index])


class _InterfaceFlow:
	"""The body of one function: where each value goes (`values`), and where each variable is used (`uses`).

	Flow-insensitive: a local that receives a value has it for the whole function. Everything not known to be a use in
	place counts as an escape."""

	def __init__(self, typed_fn: object, type_table: TypeTable, signatures: Mapping[FunctionId, object], call_resolutions: Mapping[int, object]) -> None:
		self.fn = typed_fn
		self.table = type_table
		self.signatures = signatures
		self.call_resolutions = call_resolutions
		self.values: list[tuple[H.HExpr, object]] = []
		self.uses: dict[int, list[object]] = {}
		self._made_here = typed_fn.iface_coercions.keys() | typed_fn.borrowed_iface_coercions.keys()
		self._stmt(typed_fn.body)

	def _arg_sink(self, call: H.HExpr, *, arg_index: int | None = None, kw_name: str | None = None) -> object:
		param = callee_param(call, arg_index=arg_index, kw_name=kw_name, signatures_by_id=self.signatures, call_resolutions=self.call_resolutions)
		return _Param(*param) if param is not None else _ESCAPES

	def _receiver_sink(self, call: H.HMethodCall) -> object:
		"""A method of an interface borrows its receiver. A method that takes the interface value itself is a parameter like any other."""
		res = self.call_resolutions.get(call.node_id)
		decl = res.decl if isinstance(res, MethodResolution) else res
		sig = self.signatures.get(decl.fn_id) if isinstance(decl, CallableDecl) and decl.fn_id is not None else None
		if sig is None or not sig.is_method or not sig.param_type_ids or self.table.get(sig.param_type_ids[0]).kind is TypeKind.REF:
			return _STAYS
		return _ESCAPES

	def _read(self, var: H.HVar, sink: object) -> None:
		bid = var.binding_id if var.binding_id is not None else self.fn.binding_for_var.get(var.node_id)
		if bid is not None:
			self.uses.setdefault(int(bid), []).append(sink)

	def _expr(self, expr: H.HExpr | None, sink: object) -> None:
		if expr is None:
			return
		if expr.node_id in self._made_here:
			self.values.append((expr, sink))
		if isinstance(expr, H.HVar):
			self._read(expr, sink)
		elif isinstance(expr, H.HPlaceExpr):
			# `*p` is the whole value that `p` refers to. Any other part of a value is not the value.
			self._read(expr.base, sink if all(isinstance(proj, H.HPlaceDeref) for proj in expr.projections) else _STAYS)
			for proj in expr.projections:
				if isinstance(proj, H.HPlaceIndex):
					self._expr(proj.index, _STAYS)
		elif isinstance(expr, (H.HMove, H.HCopy)):
			self._expr(expr.subject, sink)
		elif isinstance(expr, H.HBorrow):
			# Nothing can take an interface value out through a shared reference. Through `&mut` it can be replaced.
			self._expr(expr.subject, sink if expr.is_mut else _STAYS)
		elif isinstance(expr, H.HTernary):
			self._expr(expr.cond, _STAYS)
			self._expr(expr.then_expr, sink)
			self._expr(expr.else_expr, sink)
		elif isinstance(expr, H.HMatchExpr):
			self._expr(expr.scrutinee, _STAYS)
			for arm in expr.arms:
				self._stmt(arm.block)
				self._expr(arm.result, sink)
		elif isinstance(expr, H.HTryExpr):
			self._expr(expr.attempt, sink)
			for arm in expr.arms:
				self._stmt(arm.block)
				self._expr(arm.result, sink)
		elif isinstance(expr, H.HUnsafeExpr):
			self._stmt(expr.body)
			self._expr(expr.result, sink)
		elif isinstance(expr, H.HLambda):
			for cap in expr.captures:
				# A borrowed capture leaves the variable where it is; what the body does with it is seen below.
				if cap.kind not in (HCaptureKind.REF, HCaptureKind.REF_MUT):
					self.uses.setdefault(int(cap.key.root_local), []).append(_ESCAPES)
			self._expr(expr.body_expr, _ESCAPES)
			if expr.body_block is not None:
				self._stmt(expr.body_block)
		elif isinstance(expr, (H.HCall, H.HMethodCall, H.HInvoke)):
			if isinstance(expr, H.HMethodCall):
				self._expr(expr.receiver, self._receiver_sink(expr))
			else:
				self._expr(expr.fn if isinstance(expr, H.HCall) else expr.callee, _STAYS)
			for idx, arg in enumerate(expr.args):
				self._expr(arg, self._arg_sink(expr, arg_index=idx))
			for kw in expr.kwargs:
				self._expr(kw.value, self._arg_sink(expr, kw_name=kw.name))
		elif isinstance(expr, (H.HField, H.HIndex)):
			self._expr(expr.subject, _STAYS)
			if isinstance(expr, H.HIndex):
				self._expr(expr.index, _STAYS)
		else:
			# Literals of arrays and maps, exceptions, and whatever form is added later.
			self._children(expr)

	def _children(self, node: object) -> None:
		for name in getattr(node, "__dataclass_fields__", {}) or {}:
			val = getattr(node, name, None)
			for item in val if isinstance(val, (list, tuple)) else [val]:
				if isinstance(item, H.HExpr):
					self._expr(item, _ESCAPES)
				elif isinstance(item, H.HStmt):
					self._stmt(item)
				elif item is not None and type(item).__module__ == H.__name__ and hasattr(item, "__dataclass_fields__"):
					self._children(item)

	def _stmt(self, stmt: H.HStmt) -> None:
		if isinstance(stmt, H.HExprStmt):
			self._expr(stmt.expr, _STAYS)
		elif isinstance(stmt, H.HLet):
			self._expr(stmt.value, int(stmt.binding_id) if stmt.binding_id is not None else _ESCAPES)
		elif isinstance(stmt, H.HAssign):
			target = stmt.target
			whole = isinstance(target, H.HPlaceExpr) and not target.projections and target.base.binding_id is not None
			self._expr(stmt.value, int(target.base.binding_id) if whole else _ESCAPES)
			if not whole:
				self._expr(target, _STAYS)
		elif isinstance(stmt, H.HIf):
			self._expr(stmt.cond, _STAYS)
			self._stmt(stmt.then_block)
			if stmt.else_block is not None:
				self._stmt(stmt.else_block)
		elif isinstance(stmt, H.HExpr):
			self._expr(stmt, _STAYS)
		else:
			# Blocks, loops and `try` hold statements; `return` and `throw` hand their value out.
			self._children(stmt)


# ── Entry points ───────────────────────────────────────────────────


def check_shared_storage(typed_fns: Mapping[FunctionId, object], signatures: Mapping[FunctionId, object], *, type_table: TypeTable, semantic_world: object | None = None, package_body: Callable[[FunctionId], object | None] | None = None) -> list[Diagnostic]:
	"""All rules over functions as written."""
	checker = SharedStorageChecker(type_table)
	diags: list[Diagnostic] = []
	for fn_id, typed_fn in typed_fns.items():
		diags.extend(checker.check_function(typed_fn, signatures.get(fn_id)))
	for found in checker.check_interface_values(typed_fns, lambda: ProgramView(typed_fns, signatures, semantic_world=semantic_world, package_body=package_body)).values():
		diags.extend(found)
	return diags


__all__ = ["E_SHARED_HOLDS_REFERENCE", "ProgramView", "SharedStorageChecker", "check_shared_storage"]
