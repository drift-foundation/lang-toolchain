# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`TypeTable.stores_ref`: does a value of this type store a reference?

The structural test of `Unborrowed` (spec 5.14.1). It differs from
`contains_ref` in the type arguments of structs and variants: an argument counts
only if the type stores it. Every case that differs asserts both answers, so
that neither test can drift into the other.
"""
from __future__ import annotations

import pytest

from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.types_core import (
	ContainsRef,
	StructFieldSchema,
	TypeParamId,
	TypeTable,
	VariantArmSchema,
	VariantFieldSchema,
)

_M = "m"
_MEM = "std.mem"
_ARC = "std.core.arc"
_T = GenericTypeExpr.param(0)


def _table() -> TypeTable:
	table = TypeTable()
	table.package_id = "pkg"
	for module in (_M, _MEM, _ARC):
		table.module_packages[module] = "pkg"
	return table


def _builtin(name: str, *args: GenericTypeExpr) -> GenericTypeExpr:
	return GenericTypeExpr(name=name, args=list(args))


def _in(module: str, name: str, *args: GenericTypeExpr) -> GenericTypeExpr:
	return GenericTypeExpr(name=name, args=list(args), module_id=module)


def _struct(table: TypeTable, name: str, fields: list[tuple[str, int]]) -> int:
	sid = table.declare_struct(_M, name, [f for f, _ in fields])
	table.define_struct_fields(sid, [t for _, t in fields])
	return sid


def _generic_struct(table: TypeTable, name: str, fields: list[tuple[str, GenericTypeExpr]], *, module: str = _M) -> int:
	base = table.declare_struct(module, name, [f for f, _ in fields], ["T"])
	table.define_struct_schema_fields(base, [StructFieldSchema(name=f, type_expr=e) for f, e in fields])
	return base


def _generic_variant(table: TypeTable, name: str, arms: list[tuple[str, list[tuple[str, GenericTypeExpr]]]]) -> int:
	return table.declare_variant(_M, name, ["T"], [VariantArmSchema(name=arm, fields=[VariantFieldSchema(name=f, type_expr=e) for f, e in fields]) for arm, fields in arms])


def _raw_buffer(table: TypeTable) -> int:
	return _generic_struct(table, "RawBuffer", [("ptr", _builtin("RawPtr", _builtin("Byte"))), ("cap", _builtin("Int"))], module=_MEM)


def _arc(table: TypeTable) -> int:
	return _generic_struct(table, "Arc", [("buf", _in(_MEM, "RawBuffer", _T))], module=_ARC)


def _callback1(table: TypeTable) -> int:
	return table.declare_interface(_M, "Callback1", ["A"])


@pytest.fixture
def table() -> TypeTable:
	return _table()


def test_same_answer_as_contains_ref_where_every_argument_is_stored(table: TypeTable) -> None:
	int_ty = table.ensure_int()
	ref_int = table.ensure_ref(int_ty)
	fn_ty = table.ensure_function([ref_int], ref_int, can_throw=False)
	optional = _generic_variant(table, "Optional", [("None", []), ("Some", [("value", _T)])])
	boxed = _generic_struct(table, "Boxed", [("v", _T)])
	view = _struct(table, "View", [("h", ref_int)])
	nest = _struct(table, "Nest", [("v", view)])
	raw = _struct(table, "Raw", [("p", table.new_ptr(ref_int)), ("f", fn_ty)])
	opt_ref = table.ensure_variant_instantiated(optional, [ref_int])
	yes = [ref_int, table.ensure_ref_mut(int_ty), view, nest, opt_ref, table.ensure_struct_instantiated(boxed, [opt_ref]), table.new_array(opt_ref), table.ensure_fnresult(ref_int, table.ensure_error())]
	no = [int_ty, table.ensure_string(), fn_ty, table.new_ptr(ref_int), raw, table.ensure_variant_instantiated(optional, [int_ty]), table.ensure_struct_instantiated(boxed, [fn_ty]), table.new_array(int_ty)]
	for ty in yes:
		assert table.stores_ref(ty) is table.contains_ref(ty) is ContainsRef.YES
	for ty in no:
		assert table.stores_ref(ty) is table.contains_ref(ty) is ContainsRef.NO


def test_type_argument_that_nothing_stores_does_not_count(table: TypeTable) -> None:
	ref_int = table.ensure_ref(table.ensure_int())
	label = _generic_struct(table, "Label", [("n", _builtin("Uint"))])
	behind_ptr = _generic_struct(table, "BehindPtr", [("p", _builtin("RawPtr", _T))])
	phantom = _generic_variant(table, "Phantom", [("Only", [("n", _builtin("Int"))])])
	for ty in (table.ensure_struct_instantiated(label, [ref_int]), table.ensure_struct_instantiated(behind_ptr, [ref_int]), table.ensure_variant_instantiated(phantom, [ref_int])):
		assert table.stores_ref(ty) is ContainsRef.NO
		assert table.stores_ref(table.new_array(ty)) is ContainsRef.NO
		assert table.contains_ref(ty) is ContainsRef.YES


def test_callbacks_that_take_a_reference_do_not_count(table: TypeTable) -> None:
	"""`Arc<Router<&Request>>` with only callbacks inside. An interface answers UNKNOWN: its type does not show its value."""
	ref_int = table.ensure_ref(table.ensure_int())
	callback = _callback1(table)
	assert table.stores_ref(table.ensure_interface_instantiated(callback, [ref_int])) is ContainsRef.UNKNOWN
	router = _generic_struct(table, "Router", [("h", _builtin("Array", _in(_M, "Callback1", _T)))])
	_raw_buffer(table)
	shared = table.ensure_struct_instantiated(_arc(table), [table.ensure_struct_instantiated(router, [ref_int])])
	assert table.stores_ref(shared) is ContainsRef.UNKNOWN
	assert table.contains_ref(shared) is ContainsRef.YES


def test_raw_buffer_and_maybe_uninit_store_their_argument(table: TypeTable) -> None:
	int_ty = table.ensure_int()
	ref_int = table.ensure_ref(int_ty)
	buf = _raw_buffer(table)
	uninit = _generic_struct(table, "MaybeUninit", [], module=_MEM)
	arc = _arc(table)
	for base in (buf, uninit, arc):
		assert table.stores_ref(table.ensure_struct_instantiated(base, [int_ty])) is ContainsRef.NO
		assert table.stores_ref(table.ensure_struct_instantiated(base, [ref_int])) is ContainsRef.YES
	assert table.stores_ref(table.ensure_struct_instantiated(buf, [table.ensure_struct_instantiated(uninit, [ref_int])])) is ContainsRef.YES
	# The names mean nothing in another module.
	other = _generic_struct(table, "RawBuffer", [("n", _builtin("Int"))])
	assert table.stores_ref(table.ensure_struct_instantiated(other, [ref_int])) is ContainsRef.NO


def test_arc_of_an_interface_answers_like_the_interface(table: TypeTable) -> None:
	"""Its layout is three raw pointers, which would answer NO."""
	_raw_buffer(table)
	view = table.ensure_struct_instantiated(_arc(table), [table.declare_interface(_M, "Speaker")])
	assert table.is_arc_fat_layout_instance(view)
	assert table.stores_ref(view) is ContainsRef.UNKNOWN


def test_type_variable_is_unknown_only_where_it_is_stored(table: TypeTable) -> None:
	tv = table.ensure_typevar(TypeParamId(owner=FunctionId(module=_M, name="generic_fn", ordinal=0), index=0), name="T")
	boxed = _generic_struct(table, "Boxed", [("v", _T)])
	label = _generic_struct(table, "Label", [("n", _builtin("Int"))])
	assert table.stores_ref(table.ensure_struct_template(boxed, [tv])) is ContainsRef.UNKNOWN
	assert table.stores_ref(table.ensure_struct_template(label, [tv])) is ContainsRef.NO


@pytest.mark.parametrize("contains_first", [True, False])
def test_the_two_tests_do_not_share_answers(table: TypeTable, contains_first: bool) -> None:
	ref_int = table.ensure_ref(table.ensure_int())
	label = table.ensure_struct_instantiated(_generic_struct(table, "Label", [("n", _builtin("Int"))]), [ref_int])
	outer = _struct(table, "Outer", [("l", label)])
	for _ in range(2):
		if contains_first:
			assert table.contains_ref(outer) is ContainsRef.YES
		assert table.stores_ref(outer) is ContainsRef.NO
		assert table.contains_ref(outer) is ContainsRef.YES


def test_answer_is_dropped_when_a_struct_gets_its_fields(table: TypeTable) -> None:
	sid = table.declare_struct(_M, "Linked", [])
	table.define_struct_fields(sid, [])
	arr = table.new_array(sid)
	assert table.stores_ref(arr) is ContainsRef.NO
	assert table.declare_struct(_M, "Linked", ["r"]) == sid
	table.define_struct_fields(sid, [table.ensure_ref(table.ensure_int())])
	assert table.stores_ref(arr) is ContainsRef.YES
