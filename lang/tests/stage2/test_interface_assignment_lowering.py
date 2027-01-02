# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The lowering of an assignment never mixes an interface value and a concrete one.

The checker records the conversion of the value (`iface_coercions`). If it does
not, the lowering stops: before, the struct was stored as it was and the program
ended in a clang type error.
"""
from __future__ import annotations

import pytest

from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.types_core import TypeTable
from lang.driftc.stage1 import HAssign, HBlock, HPlaceExpr, HVar, assign_node_ids
from lang.driftc.stage2 import HIRToMIR, make_builder
from lang.driftc.stage2 import mir_nodes as M


def _lower(*, record: bool) -> tuple[list[M.MInstr], int, int]:
	table = TypeTable()
	iface = table.declare_interface("main", "Named", [])
	table.define_interface_schema_methods(iface, [])
	row = table.declare_struct("main", "Row", ["n"])
	table.define_struct_fields(row, [table.ensure_int()])
	value = HVar("r", binding_id=2)
	body = HBlock(statements=[HAssign(target=HPlaceExpr(base=HVar("o", binding_id=1), projections=[]), value=value)])
	assign_node_ids(body)
	builder = make_builder(FunctionId(module="main", name="f", ordinal=0))
	lower = HIRToMIR(builder, type_table=table, param_types={"o": iface, "r": row}, binding_types={1: iface, 2: row}, iface_coercions={value.node_id: iface} if record else {})
	lower.lower_block(body)
	return [i for b in builder.func.blocks.values() for i in b.instructions], iface, row


def test_unrecorded_conversion_is_an_internal_error() -> None:
	with pytest.raises(AssertionError, match="internal compiler error: assignment of a value of type 'Row' to a place of type 'Named'"):
		_lower(record=False)


def test_recorded_conversion_makes_the_interface_value() -> None:
	instrs, iface, row = _lower(record=True)
	made = [i for i in instrs if isinstance(i, M.ConstructIfaceValue)]
	assert [(i.iface_ty, i.value_ty) for i in made] == [(iface, row)]
	stores = [i for i in instrs if isinstance(i, M.StoreLocal)]
	assert stores[-1].value == made[0].dest
