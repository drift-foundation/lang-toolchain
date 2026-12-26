# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`TypeTable.contains_ref`: does a value of this type hold a reference anywhere inside it?

Three answers. YES: a `&T` / `&mut T` is reachable through struct fields,
variant arm fields, type arguments or array elements. NO: none is. UNKNOWN: no
reference is visible, but the type has a part no type test can see through (a
type variable, an interface value, a type that is not defined yet).
"""
from __future__ import annotations

import pytest

from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.types_core import (
	ContainsRef,
	StructFieldSchema,
	TypeKind,
	TypeParamId,
	TypeTable,
	VariantArmSchema,
	VariantFieldSchema,
)

_M = "m"


def _table() -> TypeTable:
	table = TypeTable()
	table.package_id = "pkg"
	table.module_packages[_M] = "pkg"
	return table


def _named(name: str, *args: GenericTypeExpr) -> GenericTypeExpr:
	return GenericTypeExpr(name=name, args=list(args), module_id=_M)


def _builtin(name: str, *args: GenericTypeExpr) -> GenericTypeExpr:
	return GenericTypeExpr(name=name, args=list(args))


def _struct(table: TypeTable, name: str, fields: list[tuple[str, int]]) -> int:
	"""A non-generic struct with already-resolved field types."""
	sid = table.declare_struct(_M, name, [f for f, _ in fields])
	table.define_struct_fields(sid, [t for _, t in fields])
	return sid


def _generic_struct(table: TypeTable, name: str, type_params: list[str], fields: list[tuple[str, GenericTypeExpr]]) -> int:
	base = table.declare_struct(_M, name, [f for f, _ in fields], type_params)
	table.define_struct_schema_fields(base, [StructFieldSchema(name=f, type_expr=e) for f, e in fields])
	return base


def _variant(table: TypeTable, name: str, type_params: list[str], arms: list[tuple[str, list[tuple[str, GenericTypeExpr]]]]) -> int:
	return table.declare_variant(
		_M,
		name,
		type_params,
		[VariantArmSchema(name=arm, fields=[VariantFieldSchema(name=f, type_expr=e) for f, e in fields]) for arm, fields in arms],
	)


def _optional(table: TypeTable, inner: int) -> int:
	base = table.get_variant_base(module_id=_M, name="Optional")
	if base is None:
		base = _variant(table, "Optional", ["T"], [("None", []), ("Some", [("value", GenericTypeExpr.param(0))])])
	if table.has_typevar(inner):
		return table.ensure_variant_template(base, [inner])
	return table.ensure_variant_instantiated(base, [inner])


def _typevar(table: TypeTable, index: int = 0) -> int:
	owner = FunctionId(module=_M, name="generic_fn", ordinal=0)
	return table.ensure_typevar(TypeParamId(owner=owner, index=index), name="T")


def test_types_without_references() -> None:
	table = _table()
	int_ty = table.ensure_int()
	for ty in (int_ty, table.ensure_bool(), table.ensure_string(), table.ensure_void(), table.ensure_error(), table.new_array(int_ty)):
		assert table.contains_ref(ty) is ContainsRef.NO
	owned = _struct(table, "Owned", [("n", int_ty), ("s", table.ensure_string())])
	assert table.contains_ref(owned) is ContainsRef.NO
	assert table.contains_ref(_optional(table, owned)) is ContainsRef.NO


def test_reference_itself() -> None:
	table = _table()
	int_ty = table.ensure_int()
	assert table.contains_ref(table.ensure_ref(int_ty)) is ContainsRef.YES
	assert table.contains_ref(table.ensure_ref_mut(int_ty)) is ContainsRef.YES


def test_raw_pointer_and_function_types_do_not_count() -> None:
	"""A raw pointer is not a borrow, and a function type holds no value of its
	parameter or result types."""
	table = _table()
	ref_int = table.ensure_ref(table.ensure_int())
	assert table.contains_ref(table.new_ptr(ref_int)) is ContainsRef.NO
	assert table.contains_ref(table.new_ptr(table.ensure_int())) is ContainsRef.NO
	fn_ty = table.ensure_function([ref_int], ref_int, can_throw=False)
	assert table.get(fn_ty).kind is TypeKind.FUNCTION
	assert table.contains_ref(fn_ty) is ContainsRef.NO
	holder = _struct(table, "PtrHolder", [("p", table.new_ptr(ref_int)), ("f", fn_ty)])
	assert table.contains_ref(holder) is ContainsRef.NO


def test_struct_fields_direct_and_nested() -> None:
	table = _table()
	int_ty = table.ensure_int()
	handle = _struct(table, "Handle", [("tag", int_ty)])
	view = _struct(table, "View", [("h", table.ensure_ref(handle))])
	nest = _struct(table, "Nest", [("n", int_ty), ("v", view)])
	deep = _struct(table, "Deep", [("inner", nest)])
	assert table.contains_ref(handle) is ContainsRef.NO
	assert table.contains_ref(view) is ContainsRef.YES
	assert table.contains_ref(nest) is ContainsRef.YES
	assert table.contains_ref(deep) is ContainsRef.YES


def test_struct_without_an_instance_uses_its_declared_field_types() -> None:
	table = _table()
	view = _struct(table, "View", [("h", table.ensure_ref(table.ensure_int()))])
	owned = _struct(table, "Owned", [("n", table.ensure_int())])
	del table.struct_instances[view]
	del table.struct_instances[owned]
	assert table.contains_ref(view) is ContainsRef.YES
	assert table.contains_ref(owned) is ContainsRef.NO


def test_variant_arm_fields() -> None:
	table = _table()
	int_ty = table.ensure_int()
	ref_int = table.ensure_ref(int_ty)
	two = _variant(table, "Two", [], [("Both", [("h", _builtin("&", _builtin("Int"))), ("n", _builtin("Int"))]), ("Neither", [])])
	plain = _variant(table, "Plain", [], [("A", [("n", _builtin("Int"))]), ("B", [])])
	# A non-generic variant has no arms to look at until its instance is built.
	assert table.contains_ref(two) is ContainsRef.UNKNOWN
	table.finalize_variants()
	assert table.contains_ref(two) is ContainsRef.YES
	assert table.contains_ref(plain) is ContainsRef.NO
	assert table.contains_ref(_optional(table, ref_int)) is ContainsRef.YES
	assert table.contains_ref(_optional(table, int_ty)) is ContainsRef.NO
	view = _struct(table, "View", [("h", ref_int)])
	assert table.contains_ref(_optional(table, view)) is ContainsRef.YES
	assert table.contains_ref(_optional(table, _optional(table, ref_int))) is ContainsRef.YES


def test_array_elements() -> None:
	table = _table()
	ref_int = table.ensure_ref(table.ensure_int())
	assert table.contains_ref(table.new_array(ref_int)) is ContainsRef.YES
	assert table.contains_ref(table.new_array(table.new_array(ref_int))) is ContainsRef.YES
	assert table.contains_ref(table.new_array(_optional(table, ref_int))) is ContainsRef.YES


def test_type_argument_counts_even_when_no_field_shows_it() -> None:
	"""`Arc<Optional<&T>>` keeps its payload behind a raw pointer: the fields
	show no reference, the type argument does."""
	table = _table()
	int_ty = table.ensure_int()
	ref_int = table.ensure_ref(int_ty)
	shared = _generic_struct(table, "Shared", ["T"], [("buf", _builtin("RawPtr", GenericTypeExpr.param(0))), ("n", _builtin("Int"))])
	tagged = _generic_struct(table, "Tagged", ["T"], [("n", _builtin("Int"))])
	phantom = _variant(table, "Phantom", ["T"], [("Only", [("n", _builtin("Int"))])])
	for base in (shared, tagged):
		assert table.contains_ref(table.ensure_struct_instantiated(base, [int_ty])) is ContainsRef.NO
		assert table.contains_ref(table.ensure_struct_instantiated(base, [ref_int])) is ContainsRef.YES
		assert table.contains_ref(table.ensure_struct_instantiated(base, [_optional(table, ref_int)])) is ContainsRef.YES
	assert table.contains_ref(table.ensure_variant_instantiated(phantom, [int_ty])) is ContainsRef.NO
	assert table.contains_ref(table.ensure_variant_instantiated(phantom, [ref_int])) is ContainsRef.YES


def test_fnresult_parts() -> None:
	table = _table()
	int_ty = table.ensure_int()
	err = table.ensure_error()
	assert table.contains_ref(table.ensure_fnresult(int_ty, err)) is ContainsRef.NO
	assert table.contains_ref(table.ensure_fnresult(table.ensure_ref(int_ty), err)) is ContainsRef.YES


def test_recursive_types_terminate() -> None:
	table = _table()
	tree = _variant(table, "Tree", [], [("Leaf", [("n", _builtin("Int"))]), ("Node", [("kids", _builtin("Array", _named("Tree")))])])
	ref_tree = _variant(table, "RefTree", [], [("Leaf", [("r", _builtin("&", _builtin("Int")))]), ("Node", [("kids", _builtin("Array", _named("RefTree")))])])
	table.finalize_variants()
	assert table.contains_ref(tree) is ContainsRef.NO
	assert table.contains_ref(ref_tree) is ContainsRef.YES
	assert table.contains_ref(table.new_array(tree)) is ContainsRef.NO
	assert table.contains_ref(table.new_array(ref_tree)) is ContainsRef.YES


@pytest.mark.parametrize("first", ["a", "b"])
def test_mutual_recursion_gives_the_same_answer_whichever_type_is_asked_first(first: str) -> None:
	"""A walk that stops at a type already being visited must not record a
	provisional answer for the types in between: `B` holds an `A`, and `A`
	holds a reference, whichever of the two is asked first."""
	table = _table()
	a = table.declare_struct(_M, "A", ["bs", "r"])
	b = table.declare_struct(_M, "B", ["as_"])
	table.define_struct_fields(a, [table.new_array(b), table.ensure_ref(table.ensure_int())])
	table.define_struct_fields(b, [table.new_array(a)])
	order = [a, b] if first == "a" else [b, a]
	for ty in order + order:
		assert table.contains_ref(ty) is ContainsRef.YES
	c = table.declare_struct(_M, "C", ["ds"])
	d = table.declare_struct(_M, "D", ["cs"])
	table.define_struct_fields(c, [table.new_array(d)])
	table.define_struct_fields(d, [table.new_array(c)])
	order = [c, d] if first == "a" else [d, c]
	for ty in order + order:
		assert table.contains_ref(ty) is ContainsRef.NO


def test_type_variable_is_unknown() -> None:
	table = _table()
	tv = _typevar(table)
	assert table.contains_ref(tv) is ContainsRef.UNKNOWN
	assert table.contains_ref(table.new_array(tv)) is ContainsRef.UNKNOWN
	assert table.contains_ref(_optional(table, tv)) is ContainsRef.UNKNOWN
	boxed = _generic_struct(table, "Boxed", ["T"], [("v", GenericTypeExpr.param(0))])
	assert table.contains_ref(table.ensure_struct_template(boxed, [tv])) is ContainsRef.UNKNOWN
	# A reference to a type variable is still a reference.
	assert table.contains_ref(table.ensure_ref(tv)) is ContainsRef.YES


def test_interface_is_unknown() -> None:
	"""An interface value may hide a reference in the erased value behind it."""
	table = _table()
	int_ty = table.ensure_int()
	speaker = table.declare_interface(_M, "Speaker")
	assert table.get(speaker).kind is TypeKind.INTERFACE
	assert table.contains_ref(speaker) is ContainsRef.UNKNOWN
	holder = _struct(table, "Holder", [("s", speaker), ("n", int_ty)])
	assert table.contains_ref(holder) is ContainsRef.UNKNOWN
	assert table.contains_ref(table.new_array(holder)) is ContainsRef.UNKNOWN


def test_a_visible_reference_wins_over_an_unknown_part() -> None:
	table = _table()
	speaker = table.declare_interface(_M, "Speaker")
	ref_int = table.ensure_ref(table.ensure_int())
	both = _struct(table, "Both", [("s", speaker), ("t", _typevar(table)), ("r", ref_int)])
	assert table.contains_ref(both) is ContainsRef.YES
	assert table.contains_ref(_optional(table, both)) is ContainsRef.YES


def test_forward_nominal_follows_its_target_once_declared() -> None:
	table = _table()
	later = table.ensure_named("Later", module_id=_M)
	assert table.get(later).kind is TypeKind.FORWARD_NOMINAL
	arr = table.new_array(later)
	assert table.contains_ref(later) is ContainsRef.UNKNOWN
	assert table.contains_ref(arr) is ContainsRef.UNKNOWN
	sid = table.declare_struct(_M, "Later", ["r"])
	assert sid == later
	# Declared, fields not defined yet: still not an answer to keep.
	assert table.contains_ref(arr) is ContainsRef.UNKNOWN
	table.define_struct_fields(sid, [table.ensure_ref(table.ensure_int())])
	assert table.contains_ref(later) is ContainsRef.YES
	assert table.contains_ref(arr) is ContainsRef.YES


def test_forward_nominal_with_a_separate_target() -> None:
	"""A forward nominal that stayed a separate TypeId answers for the type of
	the same name."""
	table = _table()
	view = _struct(table, "View", [("h", table.ensure_ref(table.ensure_int()))])
	owned = _struct(table, "Owned", [("n", table.ensure_int())])
	fwd_view = table._add(TypeKind.FORWARD_NOMINAL, "View", [], module_id=_M, register_named=False)
	fwd_owned = table._add(TypeKind.FORWARD_NOMINAL, "Owned", [], module_id=_M, register_named=False)
	fwd_missing = table._add(TypeKind.FORWARD_NOMINAL, "Missing", [], module_id=_M, register_named=False)
	assert table.contains_ref(fwd_view) is ContainsRef.YES
	assert table.contains_ref(fwd_owned) is ContainsRef.NO
	assert table.contains_ref(fwd_missing) is ContainsRef.UNKNOWN
	assert view != fwd_view and owned != fwd_owned


def test_answers_are_cached() -> None:
	table = _table()
	int_ty = table.ensure_int()
	ref_int = table.ensure_ref(int_ty)
	view = _struct(table, "View", [("h", ref_int)])
	nest = _struct(table, "Nest", [("v", view)])
	owned = _struct(table, "Owned", [("n", int_ty), ("xs", table.new_array(int_ty))])
	tv = _typevar(table)
	assert table.contains_ref(nest) is ContainsRef.YES
	assert table.contains_ref(owned) is ContainsRef.NO
	assert table.contains_ref(tv) is ContainsRef.UNKNOWN
	cache = table._contains_ref_cache
	assert cache[nest] is ContainsRef.YES
	assert cache[owned] is ContainsRef.NO
	assert cache[tv] is ContainsRef.UNKNOWN
	# Everything reachable from a type that holds no reference holds none either.
	assert cache[table.new_array(int_ty)] is ContainsRef.NO
	# A cached answer is returned without walking the type again.
	cache[owned] = ContainsRef.YES
	assert table.contains_ref(owned) is ContainsRef.YES
	assert table.contains_ref(table.new_array(owned)) is ContainsRef.YES


def test_cache_is_dropped_when_a_struct_gets_its_fields() -> None:
	"""A struct declared with no fields and filled in later (package linking)
	must not keep the answer it had while it was empty."""
	table = _table()
	sid = table.declare_struct(_M, "Linked", [])
	table.define_struct_fields(sid, [])
	arr = table.new_array(sid)
	assert table.contains_ref(sid) is ContainsRef.NO
	assert table.contains_ref(arr) is ContainsRef.NO
	sid2 = table.declare_struct(_M, "Linked", ["r"])
	assert sid2 == sid
	table.define_struct_fields(sid, [table.ensure_ref(table.ensure_int())])
	assert table.contains_ref(sid) is ContainsRef.YES
	assert table.contains_ref(arr) is ContainsRef.YES


def test_answer_cannot_be_used_as_a_truth_value() -> None:
	"""`if table.contains_ref(ty):` would silently fold UNKNOWN into one of the
	other answers; the caller has to say which answer it tests for."""
	for answer in ContainsRef:
		with pytest.raises(TypeError):
			bool(answer)
