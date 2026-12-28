# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`names_interface` follows type aliases the way type resolution does."""
from __future__ import annotations

import pytest

from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.types_core import TypeTable
from lang.driftc.parser.ast import TypeExpr
from lang.driftc.traits.world import names_interface


def _t(name: str, *args: TypeExpr, module: str | None = None) -> TypeExpr:
	return TypeExpr(name=name, args=list(args), module_id=module)


@pytest.fixture
def table() -> TypeTable:
	"""Interfaces `main.Speaker` and `lib.Remote`; `lib.Speaker` is not one."""
	t = TypeTable()
	t.declare_interface("main", "Speaker", [])
	t.declare_interface("lib", "Remote", [])
	for module, name, params, target in [
		("main", "Alias", [], _t("Speaker")),
		("main", "Identity", ["X"], _t("X")),
		("main", "First", ["A", "B"], _t("A")),
		("main", "Swap", ["A", "B"], _t("First", _t("B"), _t("A"))),
		("main", "Listed", ["X"], _t("Array", _t("X"))),
		("main", "Loop", [], _t("Back")),
		("main", "Back", [], _t("Loop")),
		("main", "Grow", ["X"], _t("Grow", _t("Identity", _t("X")))),
		("lib", "Same", ["X"], _t("Hidden", _t("X"))),
		("lib", "Hidden", ["X"], _t("X")),
		("lib", "Unqualified", [], _t("Speaker")),
		# A type loaded from a package carries this node type.
		("lib", "Packaged", [], GenericTypeExpr(name="Hidden", args=[GenericTypeExpr(name="Remote", module_id="lib")])),
	]:
		t.define_type_alias(module_id=module, name=name, type_params=params, target=target)
	return t


@pytest.mark.parametrize(
	("typ", "expected"),
	[
		(_t("Speaker"), True),
		(_t("Show"), False),
		(_t("Alias"), True),
		(_t("Identity", _t("Speaker")), True),
		(_t("Identity", _t("Identity", _t("Alias"))), True),
		(_t("First", _t("Speaker"), _t("Int")), True),
		(_t("First", _t("Int"), _t("Speaker")), False),
		(_t("Swap", _t("Int"), _t("Speaker")), True),
		(_t("Swap", _t("Speaker"), _t("Int")), False),
		# The interface is only an argument of the aliased type.
		(_t("Listed", _t("Speaker")), False),
		# An argument is read where it is written, a body where it is declared.
		(_t("Same", _t("Speaker"), module="lib"), True),
		(_t("Same", _t("Remote"), module="lib"), False),
		(_t("Same", _t("Remote", module="lib"), module="lib"), True),
		(_t("Unqualified", module="lib"), False),
		(_t("Packaged", module="lib"), True),
		# Ill-formed aliases are reported elsewhere; here they end the walk.
		(_t("Identity"), False),
		(_t("Loop"), False),
		(_t("Grow", _t("Speaker")), False),
	],
	ids=lambda v: None if isinstance(v, bool) else f"{v.module_id or 'main'}.{v.name}({','.join(a.name for a in v.args)})",
)
def test_names_interface(table: TypeTable, typ: TypeExpr, expected: bool) -> None:
	assert names_interface(typ, table, default_module="main") is expected
