# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`drop_flags` + `cleanup_authoring` for a compiler-internal temporary that is stored on one path only.

Nothing moves such a temporary; it is path-dependent because the other path never makes it.  The scope's `CleanupHook`
lists it as a candidate, and that alone gives it a drop flag.
"""

from __future__ import annotations

import pytest

from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.types_core import TypeTable
from lang.driftc.stage2 import mir_nodes as M
from lang.driftc.stage2.cleanup_authoring import author_cleanup
from lang.driftc.stage2.drop_flags import insert_drop_flags
from lang.driftc.stage2.drop_policy_compute import compute_drop_policy
from lang.driftc.stage2.ledger_cache import build_and_attach_ledger

_STATEMENT = "t_statement"


def _branch_only(local: str, *, hook: bool = True, both: bool = False, array: bool = False) -> tuple[M.MirFunc, TypeTable]:
	"""`k ? f(make()) : 0`, then a statement, then the end of the scope."""
	type_table = TypeTable()
	bool_ty = type_table.ensure_bool()
	ty = type_table.declare_struct(module_id="test", name="Res", field_names=["inner"])
	type_table.define_struct_fields(ty, field_types=[type_table.ensure_int()])
	type_table.destructor_fns = {ty: FunctionId(module="test", name="Res::destroy", ordinal=0)}
	type_table._copy_query = lambda t: False if t == ty else None  # type: ignore[attr-defined]
	if array:
		ty = type_table.new_array(type_table.ensure_string())
	func = M.MirFunc(name="test::f", fn_id=FunctionId(module="test", name="f", ordinal=0), params=["k"], locals=["k", local], local_types={"k": bool_ty, local: ty})
	entry, then_blk, else_blk, join = (M.BasicBlock(name=n) for n in ("entry", "then_blk", "else_blk", "join"))
	entry.terminator = M.IfTerminator(cond="k", then_target="then_blk", else_target="else_blk")
	then_blk.instructions.append(M.StoreLocal(local=local, value="t_made"))
	if both:
		else_blk.instructions.append(M.StoreLocal(local=local, value="t_made_too"))
	then_blk.terminator = else_blk.terminator = M.Goto(target="join")
	join.instructions.append(M.ConstInt(dest=_STATEMENT, value=1))
	if hook:
		join.instructions.append(M.CleanupHook(scope_id=0, candidates=[(local, ty)]))
	join.terminator = M.Return(value=None)
	func.blocks = {b.name: b for b in (entry, then_blk, else_blk, join)}
	func.entry = "entry"
	return func, type_table


def _author(func: M.MirFunc, type_table: TypeTable) -> None:
	policy = lambda ty: compute_drop_policy(type_table, ty)
	build_and_attach_ledger(func, drop_policy=policy, reason="test")
	insert_drop_flags(func, type_table=type_table, drop_policy=policy)
	build_and_attach_ledger(func, drop_policy=policy, reason="test")
	author_cleanup(func, type_table=type_table)


def _run(func: M.MirFunc, k: bool) -> list[str]:
	"""Execute the control flow; the statement and the drops, in order."""
	env: dict[str, object] = {"k": k}
	log, block = [], func.blocks[func.entry]
	while True:
		for ins in block.instructions:
			if isinstance(ins, M.ConstBool):
				env[ins.dest] = ins.value
			elif isinstance(ins, M.StoreLocal):
				env[ins.local] = env.get(ins.value, ins.value)
			elif isinstance(ins, (M.LoadLocal, M.MoveOut)):
				env[ins.dest] = env.get(ins.local, "never made")
			elif isinstance(ins, M.ConstInt):
				log.append("statement")
			elif isinstance(ins, M.DropValue):
				log.append(f"drop {env[ins.value]}")
			else:
				raise AssertionError(f"not modelled: {ins}")
		term = block.terminator
		if isinstance(term, M.Return):
			return log
		block = func.blocks[term.target if isinstance(term, M.Goto) else term.then_target if env[term.cond] else term.else_target]


@pytest.mark.parametrize("local", ["__borrow_tmp.t1", "__field_src_.t1", "__idx_tmp.t1"])
def test_flagged_and_dropped_after_the_statement_on_its_own_path_only(local: str) -> None:
	func, type_table = _branch_only(local)
	_author(func, type_table)
	assert func._drop_flag_managed_locals == {local}
	assert _run(func, True) == ["statement", "drop t_made"]
	assert _run(func, False) == ["statement"]


def test_made_on_both_paths_needs_no_flag() -> None:
	func, type_table = _branch_only("__borrow_tmp.t1", both=True)
	_author(func, type_table)
	assert not getattr(func, "_drop_flag_managed_locals", None)
	assert (_run(func, True), _run(func, False)) == (["statement", "drop t_made"], ["statement", "drop t_made_too"])


def test_no_flag_without_a_hook_that_owns_the_local() -> None:
	func, type_table = _branch_only("__match_field_move_.t1", hook=False)
	_author(func, type_table)
	assert not getattr(func, "_drop_flag_managed_locals", None)
	assert (_run(func, True), _run(func, False)) == (["statement"], ["statement"])


def test_type_whose_zeroed_storage_is_safe_to_drop_needs_no_flag() -> None:
	func, type_table = _branch_only("__borrow_tmp.t1", array=True)
	_author(func, type_table)
	assert not getattr(func, "_drop_flag_managed_locals", None)
	assert _run(func, True) == ["statement", "drop t_made"]
