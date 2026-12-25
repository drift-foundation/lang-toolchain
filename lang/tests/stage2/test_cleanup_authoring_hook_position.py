# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`cleanup_authoring`: where the drop of a flag-managed, path-dependent local goes.

A local is destroyed when its block closes, after the block's last statement (spec §4.12).  A drop on the edges into the
hook's block runs before everything in that block, so the edge form is allowed only for a hook that is the first
instruction of its block.  Otherwise the drop stays at the hook, behind the drop flag.

Each function is `if b { move ... } [statement] <hooks>`.  Next to the block shape, the tests execute the authored MIR
for both values of `b` and compare the order of the statement and the drops.
"""

from __future__ import annotations

import pytest

from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.types_core import TypeTable
from lang.driftc.stage2 import mir_nodes as M
from lang.driftc.stage2.cleanup_authoring import author_cleanup
from lang.driftc.stage2.ownership_ledger import build_ledger

_STATEMENT = "t_statement"


def _droppable(type_table: TypeTable) -> int:
	tid = type_table.declare_struct(module_id="test", name="Guard", field_names=["inner"])
	type_table.define_struct_fields(tid, field_types=[type_table.ensure_string()])
	type_table.destructor_fns = {tid: FunctionId(module="test", name="Guard::destroy", ordinal=0)}
	type_table._copy_query = lambda t: False if t == tid else None  # type: ignore[attr-defined]
	return tid


def _set_flag(blk: M.BasicBlock, local: str, value: bool) -> None:
	tmp = f"t_{blk.name}_{local}_{value}"
	blk.instructions += [M.ConstBool(dest=tmp, value=value), M.StoreLocal(local=f"flag_{local}", value=tmp)]


def _conditional_move(*, moved: list[str], hooks: list[list[str]], statement: bool, else_block: bool = True) -> M.MirFunc:
	"""`y` and `z` are initialized at entry; `then_blk` moves `moved`; `join_blk` has the statement and one hook per
	entry of `hooks`, inner scope first.  Every moved local has a drop flag, as `drop_flags` planning leaves it."""
	type_table = TypeTable()
	bool_ty = type_table.ensure_bool()
	guard_ty = _droppable(type_table)
	flags = {local: f"flag_{local}" for local in moved}
	func = M.MirFunc(
		name="test::f", fn_id=FunctionId(module="test", name="f", ordinal=0), params=["b"], locals=["b", "y", "z", "sink", *flags.values()],
		local_types={"b": bool_ty, "y": guard_ty, "z": guard_ty, "sink": guard_ty, **{f: bool_ty for f in flags.values()}},
	)
	entry = M.BasicBlock(name="entry")
	for local in ("y", "z"):
		entry.instructions.append(M.StoreLocal(local=local, value=f"t_init_{local}"))
		if local in flags:
			_set_flag(entry, local, True)
	entry.terminator = M.IfTerminator(cond="b", then_target="then_blk", else_target="else_blk" if else_block else "join_blk")
	then_blk = M.BasicBlock(name="then_blk")
	for local in moved:
		then_blk.instructions.append(M.MoveOut(dest=f"t_move_{local}", local=local, ty=guard_ty))
		_set_flag(then_blk, local, False)
		then_blk.instructions.append(M.StoreLocal(local="sink", value=f"t_move_{local}"))
	then_blk.terminator = M.Goto(target="join_blk")
	join_blk = M.BasicBlock(name="join_blk")
	if statement:
		join_blk.instructions.append(M.ConstInt(dest=_STATEMENT, value=1))
	for scope_id, candidates in enumerate(hooks):
		join_blk.instructions.append(M.CleanupHook(scope_id=scope_id, candidates=[(local, guard_ty) for local in candidates]))
	join_blk.terminator = M.Return(value=None)
	blocks = [entry, then_blk, join_blk]
	if else_block:
		else_blk = M.BasicBlock(name="else_blk")
		else_blk.terminator = M.Goto(target="join_blk")
		blocks.append(else_blk)
	func.blocks = {blk.name: blk for blk in blocks}
	func._drop_flag_managed_locals = set(flags)  # type: ignore[attr-defined]
	func._drop_flag_for_local = flags  # type: ignore[attr-defined]
	func._ownership_ledger = build_ledger(func, drop_policy=lambda _t: None)  # type: ignore[attr-defined]
	author_cleanup(func, type_table=type_table)
	assert not any(isinstance(ins, M.CleanupHook) for blk in func.blocks.values() for ins in blk.instructions)
	return func


def _execute(func: M.MirFunc, *, b: bool) -> list[str]:
	"""Follow the one path that `b` and the flags select; return the statement and the drops in order."""
	bools: dict[str, bool] = {"b": b}
	moved_from: dict[str, str] = {}
	events: list[str] = []
	name = "entry"
	while True:
		blk = func.blocks[name]
		for ins in blk.instructions:
			if isinstance(ins, M.ConstInt) and ins.dest == _STATEMENT:
				events.append("statement")
			elif isinstance(ins, M.ConstBool):
				bools[ins.dest] = ins.value
			elif isinstance(ins, M.StoreLocal) and ins.value in bools:
				bools[ins.local] = bools[ins.value]
			elif isinstance(ins, M.LoadLocal):
				bools[ins.dest] = bools[ins.local]
			elif isinstance(ins, M.MoveOut):
				moved_from[ins.dest] = ins.local
			elif isinstance(ins, M.DropValue):
				events.append(f"drop {moved_from[ins.value]}")
		term = blk.terminator
		if isinstance(term, M.Return):
			return events
		if isinstance(term, M.IfTerminator):
			name = term.then_target if bools[term.cond] else term.else_target
		else:
			assert isinstance(term, M.Goto)
			name = term.target


def _drop_blocks(func: M.MirFunc) -> list[str]:
	return [name for name, blk in func.blocks.items() for ins in blk.instructions if isinstance(ins, M.DropValue)]


def _flag_tests(func: M.MirFunc) -> list[str]:
	"""Flags that some block branches on."""
	out: list[str] = []
	for blk in func.blocks.values():
		if isinstance(blk.terminator, M.IfTerminator):
			out += [ins.local for ins in blk.instructions if isinstance(ins, M.LoadLocal) and ins.dest == blk.terminator.cond]
	return out


@pytest.mark.parametrize("else_block", [True, False], ids=["else", "no_else"])
def test_statement_before_the_hook_keeps_the_drop_at_the_hook(else_block: bool) -> None:
	func = _conditional_move(moved=["z"], hooks=[["z"]], statement=True, else_block=else_block)
	assert _execute(func, b=True) == ["statement"]
	assert _execute(func, b=False) == ["statement", "drop z"]
	assert _drop_blocks(func) == ["join_blk_cleanup_drop_z"], "one drop, behind the flag, and none on an edge"
	assert _flag_tests(func) == ["flag_z"]
	assert not any("_edge_cleanup_to_" in name for name in func.blocks)


@pytest.mark.parametrize("else_block, drop_block", [(True, "else_blk"), (False, "entry_edge_cleanup_to_join_blk")], ids=["else", "no_else"])
def test_hook_first_in_its_block_keeps_the_edge_form(else_block: bool, drop_block: str) -> None:
	func = _conditional_move(moved=["z"], hooks=[["z"]], statement=False, else_block=else_block)
	assert _execute(func, b=True) == []
	assert _execute(func, b=False) == ["drop z"]
	assert _drop_blocks(func) == [drop_block]
	assert _flag_tests(func) == [], "the branch on `b` decides; no flag is read"


def test_two_candidates_after_a_statement_keep_the_candidate_order() -> None:
	func = _conditional_move(moved=["y", "z"], hooks=[["z", "y"]], statement=True)
	assert _execute(func, b=True) == ["statement"]
	assert _execute(func, b=False) == ["statement", "drop z", "drop y"]
	assert _flag_tests(func) == ["flag_z", "flag_y"]


@pytest.mark.parametrize("statement", [True, False], ids=["statement", "hook_first"])
def test_two_hooks_in_one_block_drop_inner_before_outer(statement: bool) -> None:
	"""Two scopes that end together, both locals moved on one path."""
	func = _conditional_move(moved=["y", "z"], hooks=[["z"], ["y"]], statement=statement)
	before = ["statement"] if statement else []
	assert _execute(func, b=True) == before
	assert _execute(func, b=False) == [*before, "drop z", "drop y"]
	if statement:
		assert _drop_blocks(func) == ["join_blk_cleanup_drop_z", "join_blk_cleanup_post_z_cleanup_drop_y"]
	else:
		assert _drop_blocks(func) == ["else_blk", "else_blk"], "both on the edge, the outer one appended after the inner one"


@pytest.mark.parametrize("statement", [True, False], ids=["statement", "hook_first"])
def test_inner_live_local_goes_before_a_conditionally_moved_outer_one(statement: bool) -> None:
	"""The inner hook leaves its unconditional drop in front of the outer hook, which then is not the first instruction any
	more: an edge drop would destroy the outer local first."""
	func = _conditional_move(moved=["y"], hooks=[["z"], ["y"]], statement=statement)
	before = ["statement"] if statement else []
	assert _execute(func, b=True) == [*before, "drop z"]
	assert _execute(func, b=False) == [*before, "drop z", "drop y"]
	assert _flag_tests(func) == ["flag_y"]
