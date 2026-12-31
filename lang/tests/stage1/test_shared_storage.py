# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`SharedStorageChecker`: which types put a reference into an `Arc`, and how the message names them.

One case per row of the definition of `Unborrowed` (spec 5.14.1). The programs
are in `lang/tests/driver/test_shared_storage_holds_no_reference.py`.
"""
from __future__ import annotations

import pytest

from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.types_core import StructFieldSchema, TypeParamId, TypeTable, VariantArmSchema, VariantFieldSchema
from lang.driftc.stage1.shared_storage import E_SHARED_HOLDS_REFERENCE, SharedStorageChecker

_M = "m"
_T = GenericTypeExpr.param(0)


def _expr(name: str, *args: GenericTypeExpr, module: str | None = None) -> GenericTypeExpr:
	return GenericTypeExpr(name=name, args=list(args), module_id=module)


class _World:
	"""A type table with the library types the rule is about, reduced to what they store."""

	def __init__(self) -> None:
		self.table = TypeTable()
		self.table.package_id = "pkg"
		for module in (_M, "std.mem", "std.core.arc", "std.core.const_arc", "std.concurrent", "std.sync"):
			self.table.module_packages[module] = "pkg"
		self.int = self.table.ensure_int()
		self.ref = self.table.ensure_ref(self.int)
		self.buf = self.generic("RawBuffer", [("ptr", _expr("RawPtr", _expr("Byte")))], module="std.mem")
		self.uninit = self.generic("MaybeUninit", [("n", _expr("Int"))], module="std.mem")
		self.arc_base = self.generic("Arc", [("buf", _expr("RawBuffer", _T, module="std.mem"))], module="std.core.arc")
		self.const_arc_base = self.generic("ConstArc", [("inner", _expr("Arc", _T, module="std.core.arc"))], module="std.core.const_arc")
		self.mutex = self.generic("Mutex", [("buf", _expr("RawBuffer", _T, module="std.mem"))], module="std.concurrent")
		self.guard = self.generic("MutexGuard", [("m", _expr("&", _expr("Mutex", _T, module="std.concurrent")))], module="std.concurrent")
		self.sender = self.generic("Sender", [("inner", _expr("Arc", _expr("Mutex", _T, module="std.concurrent"), module="std.core.arc"))], module="std.concurrent")
		self.queue = self.generic("MpscQueue", [("handle", _expr("Uint"))], module="std.sync")
		self.callback = self.table.declare_interface(_M, "Callback1", ["A"])
		self.router = self.generic("Router", [("h", _expr("Array", _expr("Callback1", _T, module=_M)))])
		self.option = self.table.declare_variant(_M, "Option", ["T"], [VariantArmSchema(name="Some", fields=[VariantFieldSchema(name="value", type_expr=_T)]), VariantArmSchema(name="None", fields=[])])

	def generic(self, name: str, fields: list[tuple[str, GenericTypeExpr]], *, module: str = _M, loc: object | None = None) -> int:
		base = self.table.declare_struct(module, name, [f for f, _ in fields], ["T"], decl_loc=loc)
		self.table.define_struct_schema_fields(base, [StructFieldSchema(name=f, type_expr=e) for f, e in fields])
		return base

	def struct(self, name: str, fields: list[tuple[str, int]]) -> int:
		sid = self.table.declare_struct(_M, name, [f for f, _ in fields])
		self.table.define_struct_fields(sid, [t for _, t in fields])
		return sid

	def of(self, base: int, arg: int) -> int:
		return self.table.ensure_struct_instantiated(base, [arg])

	def arc(self, arg: int) -> int:
		return self.of(self.arc_base, arg)

	def some(self, arg: int) -> int:
		return self.table.ensure_variant_instantiated(self.option, [arg])

	def message(self, ty: int) -> str | None:
		found = self.messages(ty)
		assert len(found) < 2
		return found[0] if found else None

	def messages(self, ty: int) -> list[str]:
		return [found.message for found in SharedStorageChecker(self.table).violations(ty)]


# What an `Arc` over it reports as the path to the reference.
_HOLDS = {
	"reference": (lambda w: w.ref, "&Int"),
	"mut_reference": (lambda w: w.table.ensure_ref_mut(w.int), "&mut Int"),
	"struct": (lambda w: w.struct("V", [("n", w.int), ("r", w.ref)]), "V -> field 'r' -> &Int"),
	"nested_struct": (lambda w: w.struct("O", [("v", w.struct("V", [("r", w.ref)]))]), "O -> field 'v' -> V -> field 'r' -> &Int"),
	"variant": (lambda w: w.some(w.ref), "Option<&Int> -> field 'value' of 'Some' -> &Int"),
	"array": (lambda w: w.table.new_array(w.ref), "Array<&Int> -> &Int"),
	"mutex": (lambda w: w.of(w.mutex, w.ref), "Mutex<&Int> -> &Int"),
	"raw_buffer": (lambda w: w.of(w.buf, w.ref), "RawBuffer<&Int> -> &Int"),
	"maybe_uninit": (lambda w: w.of(w.uninit, w.ref), "MaybeUninit<&Int> -> &Int"),
	"mutex_guard": (lambda w: w.of(w.guard, w.int), "MutexGuard<Int> -> field 'm' -> &Mutex<Int>"),
	"type_variable_next_to_a_reference": (lambda w: w.table.ensure_struct_template(w.generic("Pr", [("x", _T), ("y", _expr("&", _expr("Int")))]), [_typevar(w)]), "Pr<T> -> field 'y' -> &Int"),
}


def _typevar(w: _World) -> int:
	return w.table.ensure_typevar(TypeParamId(owner=FunctionId(module=_M, name="f", ordinal=0), index=0), name="T")


@pytest.mark.parametrize("name", sorted(_HOLDS))
def test_arc_over_a_value_that_stores_a_reference(name: str) -> None:
	w = _World()
	make, path = _HOLDS[name]
	held = make(w)
	for base, label in ((w.arc_base, "Arc"), (w.const_arc_base, "ConstArc")):
		arc = w.table.ensure_struct_template(base, [held]) if w.table.has_typevar(held) else w.of(base, held)
		assert w.message(arc).startswith(f"'{label}<{path.split(' -> ')[0]}>' cannot hold a reference: {path}. ")


_HOLDS_NONE = {
	"scalar": lambda w: w.int,
	"raw_pointer": lambda w: w.table.new_ptr(w.ref, module_id="std.mem"),
	"interface_type": lambda w: w.table.ensure_interface_instantiated(w.callback, [w.ref]),
	"router_of_callbacks": lambda w: w.of(w.router, w.ref),
	"function_type": lambda w: w.table.ensure_function([w.ref], w.int, can_throw=False),
	"label_only": lambda w: w.of(w.queue, w.ref),
	"type_variable": _typevar,
	"arc_of_owned": lambda w: w.arc(w.int),
}


@pytest.mark.parametrize("name", sorted(_HOLDS_NONE))
def test_arc_over_a_value_that_stores_none(name: str) -> None:
	w = _World()
	held = _HOLDS_NONE[name](w)
	assert w.message(w.table.ensure_struct_template(w.arc_base, [held]) if w.table.has_typevar(held) else w.arc(held)) is None


def test_reference_without_an_arc_is_fine() -> None:
	w = _World()
	for ty in (w.ref, w.table.new_array(w.ref), w.of(w.mutex, w.ref), w.table.ensure_ref(w.arc(w.int))):
		assert w.message(ty) is None


def test_arc_is_found_wherever_the_type_names_it() -> None:
	w = _World()
	bad = w.arc(w.ref)
	for ty in (
		w.table.ensure_ref(bad), w.table.new_array(bad), w.some(bad), w.struct("H", [("a", bad)]), w.of(w.mutex, bad), w.of(w.queue, bad),
		w.table.new_ptr(bad, module_id="std.mem"), w.table.ensure_interface_instantiated(w.callback, [bad]), w.table.ensure_function([bad], w.int, can_throw=False),
	):
		assert w.message(ty).startswith("'Arc<&Int>' cannot hold a reference: &Int. "), w.message(ty)


def test_library_type_is_named_with_the_arc_it_keeps() -> None:
	"""The private field is not shown; what the user wrote is, also from inside another type."""
	w = _World()
	sender = w.of(w.sender, w.some(w.ref))
	want = "'Sender<Option<&Int>>' keeps its value in shared storage (Arc), and that value holds a reference: Option<&Int> -> field 'value' of 'Some' -> &Int. "
	assert w.message(sender).startswith(want)
	assert w.message(w.some(sender)).startswith(want)
	assert w.message(w.struct("H", [("s", sender)])).startswith(want)


def test_every_arc_is_named_with_its_own_reference() -> None:
	"""Not with a reference that the type keeps somewhere else, or only names."""
	w = _World()
	string_ref = w.table.ensure_ref(w.table.ensure_string())

	def _pair(name: str, *fields: GenericTypeExpr) -> int:
		base = w.table.declare_struct(_M, name, [f"f{i}" for i in range(len(fields))], ["A", "B"])
		w.table.define_struct_schema_fields(base, [StructFieldSchema(name=f"f{i}", type_expr=e) for i, e in enumerate(fields)])
		return w.table.ensure_struct_instantiated(base, [w.ref, string_ref])

	def _arc(expr: GenericTypeExpr) -> GenericTypeExpr:
		return _expr("Arc", expr, module="std.core.arc")

	a, b = GenericTypeExpr.param(0), GenericTypeExpr.param(1)

	def _starts(ty: int, *want: str) -> None:
		got = w.messages(ty)
		assert len(got) == len(want) and all(g.startswith(x) for g, x in zip(got, want)), got

	_starts(_pair("One", a, _arc(b)), "'Arc<&String>' in 'One<&Int, &String>' cannot hold a reference: &String. ")
	_starts(_pair("Two", _arc(a), _arc(b)), "'Arc<&Int>' in 'Two<&Int, &String>' cannot hold a reference: &Int. ", "'Arc<&String>' in 'Two<&Int, &String>' cannot hold a reference: &String. ")
	_starts(_pair("Same", _arc(a), _arc(_expr("Array", a))), "'Arc<&Int>' in 'Same<&Int, &String>' cannot hold a reference: &Int. ", "'Arc<Array<&Int>>' in 'Same<&Int, &String>' cannot hold a reference: Array<&Int> -> &Int. ")
	# The type argument is only named in there; the reference is the declaration's own.
	_starts(_pair("Own", b, _arc(_expr("MpscQueue", a, module="std.sync")), _arc(_expr("&", _expr("Byte")))), "'Arc<&Byte>' cannot hold a reference: &Byte. ")
	# Two parts of one type, each with its own.
	both = w.struct("Hold", [("x", w.of(w.sender, w.ref)), ("y", w.arc(string_ref))])
	_starts(both, "'Sender<&Int>' keeps its value in shared storage (Arc), and that value holds a reference: &Int. ", "'Arc<&String>' cannot hold a reference: &String. ")


def test_types_of_the_same_name_are_not_the_same_type() -> None:
	w = _World()
	w.table.module_packages["other"] = "pkg"
	views = []
	for module in (_M, "other"):
		view = w.table.declare_struct(module, "View", ["r"])
		w.table.define_struct_fields(view, [w.ref])
		views.append(w.arc(view))
	assert len(w.messages(w.struct("Hold", [("x", views[0]), ("y", views[1])]))) == 2


def test_library_type_with_two_arcs_is_reported_once() -> None:
	w = _World()
	halves = w.generic("Halves", [("a", _expr("Arc", _T, module="std.core.arc")), ("b", _expr("Arc", _expr("Array", _T), module="std.core.arc"))], module="std.concurrent")
	found = SharedStorageChecker(w.table).violations(w.of(halves, w.ref))
	assert [len(v.arcs) for v in found] == [2]
	assert found[0].message.startswith("'Halves<&Int>' keeps its value in shared storage (Arc), and that value holds a reference: &Int. ")


def test_message_ends_with_what_to_write_instead() -> None:
	w = _World()
	assert w.message(w.arc(w.table.ensure_ref_mut(w.int))).endswith("Keep the owned value there (Int, or Arc<Int>), or an index or a key")


def test_recursive_type_terminates() -> None:
	w = _World()
	node = w.table.declare_struct(_M, "Node", ["next", "v"])
	w.table.define_struct_fields(node, [w.table.new_array(node), w.some(w.arc(node))])
	assert w.message(node) is None
	bad = w.table.declare_struct(_M, "Bad", ["next", "r"])
	w.table.define_struct_fields(bad, [w.table.new_array(bad), w.ref])
	assert w.message(w.arc(bad)).startswith("'Arc<Bad>' cannot hold a reference: Bad -> field 'r' -> &Int. ")


def test_only_declarations_with_a_location_are_checked() -> None:
	"""A declaration loaded from a package has none; it was checked when the package was built."""
	w = _World()
	bad = _expr("Arc", _expr("&", _expr("Int")), module="std.core.arc")
	w.generic("FromPackage", [("a", bad)])
	assert SharedStorageChecker(w.table).check_declarations() == []
	w.generic("Here", [("a", bad), ("t", _expr("Arc", _T, module="std.core.arc"))], loc=object())
	diags = SharedStorageChecker(w.table).check_declarations()
	assert [d.code for d in diags] == [E_SHARED_HOLDS_REFERENCE]
	assert diags[0].message.startswith("field 'a' of 'Here': 'Arc<&Int>' cannot hold a reference: &Int. ")


def test_checking_declarations_adds_no_type_to_the_table() -> None:
	"""A package lists the types of its table: types made only for the check must not get into it."""
	w = _World()
	w.generic("Here", [("a", _expr("Arc", _expr("Option", _T, module=_M), module="std.core.arc"))], loc=object())
	before = dict(w.table._defs)
	assert SharedStorageChecker(w.table).check_declarations() == []
	assert w.table._defs == before
