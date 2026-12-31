# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A caught error has one owner slot, in a scope of the arm's own, and the slot is emptied once on every path.

The first group lowers real programs through the driver pipeline and looks at the MIR before drop flags are planned and
after cleanup is authored.  `_check_emptied_once` follows every path of the authored MIR, with the drop flags evaluated.

The second group builds MIR by hand for the two passes that read `MirFunc.owner_slots`: `drop_flags` and
`cleanup_authoring`.
"""
from __future__ import annotations

import ast
import copy
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import lang.driftc.driftc as driftc
from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.types_core import TypeTable
from lang.driftc.parser import parse_drift_workspace_to_hir, stdlib_root
from lang.driftc.stage2 import cleanup_authoring, drop_flags, hir_to_mir
from lang.driftc.stage2 import mir_nodes as M
from lang.driftc.stage2.drop_policy_compute import compute_drop_policy
from lang.driftc.stage2.ledger_cache import build_and_attach_ledger

_PRE = """\
module main;
import std.core as core;
pub error A { n: Int, tag: String }
pub error B { n: Int }
pub struct D { pub name: String }
fn fa(n: Int) -> Int { if n >= 0 { throw A(n = n, tag = "t"); } return n; }
fn fb(n: Int) -> Int { if n >= 0 { throw B(n = n); } return n; }
fn note(n: Int) nothrow -> Void { return; }
fn take(e: Error) nothrow -> Void { return; }
fn made(n: Int) nothrow -> Error { try { throw B(n = n); } catch e { return move e; } }
"""

_BINDERS = {"typed": ("A(e)", "e"), "named": ("e", "e"), "dunder": ("__e", "__e"), "underscore": ("_", None), "none": ("", None)}
_NAMED = [column for column, (_arm, name) in _BINDERS.items() if name is not None]

# name -> body; ARM is what follows `catch`, NAME the binder.  `k` and `n` are the parameters.
_ANY_BINDER = {
	"plain": "try { note(fa(n)); } catch ARM { note(1); }",
	"plain_expr": "note(try fa(n) catch ARM { 1 });",
	"returns": "try { note(fa(n)); } catch ARM { note(1); return; }",
	"leaves_loop": "var i = 0; while i < n { i = i + 1; try { note(fa(n)); } catch ARM { if k { break; } if i == 2 { continue; } note(1); } }",
	"inner_throw": "try { note(fa(n)); } catch ARM { try { throw B(n = 1); } catch g { note(2); } note(3); }",
	"inner_call": "try { note(fa(n)); } catch ARM { try { note(fb(n)); } catch g { note(2); } note(3); }",
	"inner_call_expr": "note(try fa(n) catch ARM { try fb(n) catch g { 2 } });",
	"outer_throw": "try { try { note(fa(n)); } catch ARM { throw B(n = 1); } } catch g { note(2); }",
	"outer_call": "try { try { note(fa(n)); } catch ARM { note(fb(n)); } } catch g { note(2); }",
	"outer_call_expr": "try { note(try fa(n) catch ARM { fb(n) }); } catch g { note(2); }",
	"rethrows": "try { note(fa(n)); } catch ARM { note(1); rethrow; }",
	"rethrow_inside": "try { note(fa(n)); } catch ARM { try { if k { rethrow; } } catch g { note(2); } note(3); }",
	"rethrow_inside_last": "try { note(fa(n)); } catch ARM { try { if k { rethrow; } } catch g { } }",
	"rethrow_inside_loop": "var i = 0; while i < n { i = i + 1; try { note(fa(n)); } catch ARM { try { if k { rethrow; } } catch g { note(2); } if i == 2 { continue; } note(3); } }",
}
_NAMED_BINDER = {
	"move_some": "try { note(fa(n)); } catch ARM { if k { take(move NAME); } note(3); }",
	"move_some_last": "try { note(fa(n)); } catch ARM { if k { take(move NAME); } }",
	"throw_some": "try { note(fa(n)); } catch ARM { if k { throw move NAME; } note(3); }",
	"discard_call": "try { note(fa(n)); } catch ARM { if k { core.drop_value(move NAME); } note(3); }",
	"discard_call_last": "try { note(fa(n)); } catch ARM { if k { core.drop_value(move NAME); } }",
	"discard_statement": "try { note(fa(n)); } catch ARM { if k { (move NAME); } note(3); }",
	"discard_expr": "note(try fa(n) catch ARM { if k { core.drop_value(move NAME); } note(3); 1 });",
	"discard_always": "try { note(fa(n)); } catch ARM { core.drop_value(move NAME); note(3); }",
	"discard_always_statement": "try { note(fa(n)); } catch ARM { (move NAME); note(3); }",
	"discard_always_expr": "note(try fa(n) catch ARM { core.drop_value(move NAME); 1 });",
	"discard_always_expr_statement": "note(try fa(n) catch ARM { (move NAME); 1 });",
	"result_expr": "take(try made(fa(n)) catch ARM { move NAME });",
	"discard_loop": "var i = 0; while i < n { i = i + 1; try { note(fa(n)); } catch ARM { if k { (move NAME); } if i == 2 { continue; } note(3); } }",
}
# Moved, rethrown or discarded on one of two paths: the slot needs a drop flag.
_ON_ONE_PATH = ["rethrow_inside", "rethrow_inside_last", "rethrow_inside_loop"]
_ON_ONE_PATH_NAMED = ["move_some", "move_some_last", "discard_call", "discard_call_last", "discard_statement", "discard_expr", "discard_loop"]
_DISCARDS = [row for row in _NAMED_BINDER if row.startswith("discard_")]

_SHADOWING = """\
fn shadow_param(e: D, k: Bool) nothrow -> Int { try { note(fa(7)); } catch e { try { if k { rethrow; } } catch { note(1); } note(2); } return e.name.byte_length(); }
fn shadow_local(k: Bool) nothrow -> Int { val e = D(name = "o"); try { note(fa(7)); } catch e { if k { take(move e); } note(2); } return e.name.byte_length(); }
"""


def _pairs() -> list[tuple[str, str]]:
	return [(row, column) for row in _ANY_BINDER for column in _BINDERS] + [(row, column) for row in _NAMED_BINDER for column in _NAMED]


def _source() -> str:
	out = _PRE + _SHADOWING
	for row, column in _pairs():
		arm, name = _BINDERS[column]
		body = (_ANY_BINDER | _NAMED_BINDER)[row].replace("ARM", arm).replace("NAME", name or "")
		out += f"fn {row}_{column}(n: Int, k: Bool) -> Void {{ {body} return; }}\n"
	return out + "pub fn main() nothrow -> Int { return 0; }\n"


@dataclass
class _Snapshot:
	"""One function at one point of the pipeline."""

	blocks: dict[str, M.BasicBlock]
	entry: str
	local_types: dict[str, int]
	owner_slots: set[str]
	flags: dict[str, str]

	@classmethod
	def of(cls, func: M.MirFunc) -> "_Snapshot":
		return cls(copy.deepcopy(func.blocks), func.entry, dict(func.local_types), set(func.owner_slots), dict(getattr(func, "_drop_flag_for_local", None) or {}))

	def instructions(self) -> list[M.MInstr]:
		return [ins for blk in self.blocks.values() for ins in blk.instructions]


@dataclass
class _Compiled:
	type_table: TypeTable
	lowered: dict[str, _Snapshot] = field(default_factory=dict)
	authored: dict[str, _Snapshot] = field(default_factory=dict)
	site3: dict[str, list[str]] = field(default_factory=dict)
	errors: list[str] = field(default_factory=list)


def _compile(source: str, work: Path, monkeypatch: pytest.MonkeyPatch, *, plan_flags: bool = True) -> _Compiled:
	"""Compile `source` in process and keep what the functions of module `main` look like around cleanup authoring."""
	src = work / "main.drift"
	src.write_text(source)
	modules, type_table, exc_catalog, module_exports, deps, diags = parse_drift_workspace_to_hir(paths=[src], stdlib_root=stdlib_root())
	assert not [d.message for d in diags if d.severity == "error"]
	out = _Compiled(type_table)
	real_flags, real_author, real_plan = drop_flags.insert_drop_flags, cleanup_authoring.author_cleanup, driftc.build_destructible_plan

	def insert_drop_flags(func, **kwargs):
		if func.fn_id.module != "main":
			return real_flags(func, **kwargs)
		out.lowered[func.fn_id.name] = _Snapshot.of(func)
		return real_flags(func, **kwargs) if plan_flags else (func, False)

	def author_cleanup(func, **kwargs):
		count = real_author(func, **kwargs)
		if func.fn_id.module == "main":
			out.authored[func.fn_id.name] = _Snapshot.of(func)
		return count

	def build_destructible_plan(func, **kwargs):
		built = real_plan(func, **kwargs)
		if func.fn_id.module == "main":
			out.site3[func.fn_id.name] = [drop.local for decision in built[0]._decisions if decision.site == "site3" for drop in decision.payload.drops]
		return built

	monkeypatch.setattr(drop_flags, "insert_drop_flags", insert_drop_flags)
	monkeypatch.setattr(cleanup_authoring, "author_cleanup", author_cleanup)
	monkeypatch.setattr(driftc, "build_destructible_plan", build_destructible_plan)
	hirs: dict = {}
	sigs: dict = {}
	for mod in modules.values():
		hirs.update(mod.func_hirs)
		sigs.update(mod.signatures_by_id)
	_mir, checked = driftc.compile_stubbed_funcs(
		func_hirs=hirs, signatures=sigs, exc_env=exc_catalog, module_exports=module_exports, module_deps=deps,
		return_checked=True, type_table=type_table, prelude_enabled=True, entry_module="main", entry_name="main",
	)
	out.errors = [d.message for d in checked.diagnostics if d.severity == "error"]
	return out


@pytest.fixture(scope="module")
def compiled(tmp_path_factory: pytest.TempPathFactory) -> _Compiled:
	with pytest.MonkeyPatch.context() as monkeypatch:
		out = _compile(_source(), tmp_path_factory.mktemp("catch_arm_owner_slots"), monkeypatch)
	assert out.errors == []
	return out


def _carriers(snap: _Snapshot) -> dict[str, str]:
	"""Owner slot -> the `__try_err*` slot that its error is moved out of, right before the store."""
	found: dict[str, str] = {}
	for blk in snap.blocks.values():
		for first, second in zip(blk.instructions, blk.instructions[1:]):
			if isinstance(second, M.StoreLocal) and second.local in snap.owner_slots:
				assert isinstance(first, M.MoveOut) and first.dest == second.value and first.local.startswith("__try_err"), (first, second)
				assert second.local not in found, "one store into an owner slot"
				found[second.local] = first.local
	assert set(found) == snap.owner_slots
	return found


def _hooks(blk: M.BasicBlock) -> list[list[str]]:
	return [[local for local, _ty in ins.candidates] for ins in blk.instructions if isinstance(ins, M.CleanupHook)]


def _outer_slot(snap: _Snapshot, column: str) -> str:
	"""The slot of the arm under test; an inner or outer arm next to it binds `g`."""
	slots = {slot for slot in snap.owner_slots if slot != "g" and not slot.startswith("g.")}
	assert len(slots) == 1, slots
	(slot,) = slots
	assert slot == (_BINDERS[column][1] or slot)
	assert column != "none" or slot.startswith("__try_err_caught")
	return slot


def _check_emptied_once(snap: _Snapshot) -> set[str]:
	"""Follow every path of authored MIR.  The state is the set of owner slots that hold a value and the value of each drop flag;
	any other condition goes both ways.  A slot is never emptied twice, never overwritten while it holds a value, and holds
	none at a `Return`.  Returns the slots that were stored on some path."""
	flag_locals = set(snap.flags.values())
	stored: set[str] = set()
	seen: set[tuple] = set()
	work: list[tuple[str, frozenset[str], tuple[tuple[str, bool], ...]]] = [(snap.entry, frozenset(), ())]
	while work:
		state = work.pop()
		if state in seen:
			continue
		seen.add(state)
		name, holding, flag_items = state
		live, flags, consts = set(holding), dict(flag_items), {}
		blk = snap.blocks[name]
		for ins in blk.instructions:
			assert not isinstance(ins, M.CleanupHook)
			if isinstance(ins, M.ConstBool):
				consts[ins.dest] = ins.value
			elif isinstance(ins, M.StoreLocal) and ins.local in flag_locals:
				flags[ins.local] = consts[ins.value]
			elif isinstance(ins, M.LoadLocal) and ins.local in flag_locals:
				consts[ins.dest] = flags[ins.local]
			elif isinstance(ins, M.StoreLocal) and ins.local in snap.owner_slots:
				assert ins.local not in live, f"{ins.local} is overwritten in {name} while it holds an error"
				live.add(ins.local)
				stored.add(ins.local)
			elif isinstance(ins, M.MoveOut) and ins.local in snap.owner_slots:
				assert ins.local in live, f"{ins.local} is emptied twice, second time in {name}"
				live.remove(ins.local)
		term = blk.terminator
		if isinstance(term, M.Return):
			assert not live, f"{sorted(live)} left at the return of {name}"
			continue
		targets = [] if isinstance(term, M.Unreachable) else [term.target] if isinstance(term, M.Goto) else [term.then_target, term.else_target]
		if isinstance(term, M.IfTerminator) and term.cond in consts:
			targets = [term.then_target if consts[term.cond] else term.else_target]
		work += [(target, frozenset(live), tuple(sorted(flags.items()))) for target in targets]
	return stored


def _authored_drops(snap: _Snapshot, slot: str) -> tuple[list[str], list[str]]:
	"""Blocks with a drop of `slot` that cleanup authoring put there, and with one that the program wrote."""
	cleanup: list[str] = []
	written: list[str] = []
	for name, blk in snap.blocks.items():
		taken = {ins.dest for ins in blk.instructions if isinstance(ins, M.MoveOut) and ins.local == slot}
		for ins in blk.instructions:
			if isinstance(ins, M.DropValue) and ins.value in taken:
				(cleanup if ins.value.startswith("__cleanup_t") else written).append(name)
	return cleanup, written


# --- real programs -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("row, column", _pairs())
def test_every_path_empties_every_owner_slot_once(compiled: _Compiled, row: str, column: str) -> None:
	snap = compiled.authored[f"{row}_{column}"]
	assert _check_emptied_once(snap) == snap.owner_slots
	assert _outer_slot(snap, column)
	assert all(compiled.type_table.get(snap.local_types[slot]).name == "Error" for slot in snap.owner_slots)


@pytest.mark.parametrize("column", _BINDERS)
@pytest.mark.parametrize("row, after", [("plain", "try_cont"), ("plain_expr", "tryexpr_join")])
def test_arm_end_hook_lists_the_owner_slot_alone(compiled: _Compiled, row: str, after: str, column: str) -> None:
	snap = compiled.lowered[f"{row}_{column}"]
	slot = _outer_slot(snap, column)
	_carriers(snap)
	ends = [blk for blk in snap.blocks.values() if [slot] in _hooks(blk)]
	assert len(ends) == 1
	assert isinstance(ends[0].terminator, M.Goto) and ends[0].terminator.target.startswith(after)
	assert isinstance(ends[0].instructions[-1], M.CleanupHook), "nothing runs after the end of the arm's scope"


@pytest.mark.parametrize("column", _BINDERS)
@pytest.mark.parametrize("row", ["inner_throw", "inner_call", "inner_call_expr", "rethrow_inside"])
def test_throw_caught_inside_the_arm_does_not_list_the_arms_slot(compiled: _Compiled, row: str, column: str) -> None:
	snap = compiled.lowered[f"{row}_{column}"]
	slot = _outer_slot(snap, column)
	carriers = _carriers(snap)
	(inner,) = snap.owner_slots - {slot}
	zeros = {ins.dest for ins in snap.instructions() if isinstance(ins, M.ZeroValue)}
	edges = [blk for blk in snap.blocks.values() if any(isinstance(ins, M.StoreLocal) and ins.local == carriers[inner] and ins.value not in zeros for ins in blk.instructions)]
	assert edges
	for blk in edges:
		assert not any(slot in hook for hook in _hooks(blk)), blk.name


@pytest.mark.parametrize("column", _BINDERS)
@pytest.mark.parametrize("row", ["outer_throw", "outer_call", "outer_call_expr"])
def test_throw_that_leaves_the_arm_lists_the_arms_slot(compiled: _Compiled, row: str, column: str) -> None:
	snap = compiled.lowered[f"{row}_{column}"]
	slot = _outer_slot(snap, column)
	carriers = _carriers(snap)
	(outer,) = snap.owner_slots - {slot}
	edges = [
		blk for blk in snap.blocks.values()
		if any(isinstance(ins, M.StoreLocal) and ins.local == carriers[outer] for ins in blk.instructions) and any(slot in hook for hook in _hooks(blk))
	]
	assert len(edges) == 1
	stored = next(i for i, ins in enumerate(edges[0].instructions) if isinstance(ins, M.StoreLocal) and ins.local == carriers[outer])
	hook = next(i for i, ins in enumerate(edges[0].instructions) if isinstance(ins, M.CleanupHook))
	assert stored < hook, "the new error is stored before the arm's error is released"


@pytest.mark.parametrize("row, column", [(row, column) for row in _ON_ONE_PATH for column in _BINDERS] + [(row, column) for row in _ON_ONE_PATH_NAMED for column in _NAMED])
def test_slot_emptied_on_one_path_has_a_flag_and_one_drop_for_the_other(compiled: _Compiled, row: str, column: str) -> None:
	name = f"{row}_{column}"
	slot = _outer_slot(compiled.lowered[name], column)
	snap = compiled.authored[name]
	assert slot in snap.flags
	cleanup, written = _authored_drops(snap, slot)
	assert len(written) == (1 if row in _DISCARDS else 0)
	exits = 2 if row.endswith("_loop") else 1
	assert len(cleanup) == exits, cleanup
	if row.endswith("_last"):
		# Nothing between the join and the hook: the drop is on the edge that keeps the error.
		assert not any("_cleanup_drop_" in block for block in cleanup), cleanup
		return
	for block in cleanup:
		(before,) = [blk for blk in snap.blocks.values() if isinstance(blk.terminator, M.IfTerminator) and block in (blk.terminator.then_target, blk.terminator.else_target)]
		tests = [ins for ins in before.instructions if isinstance(ins, M.LoadLocal) and ins.dest == before.terminator.cond]
		assert [ins.local for ins in tests] == [snap.flags[slot]] and before.terminator.then_target == block


@pytest.mark.parametrize("column", _NAMED)
@pytest.mark.parametrize("row", ["discard_always", "discard_always_statement", "discard_always_expr", "discard_always_expr_statement"])
def test_unconditional_discard_has_no_second_drop(compiled: _Compiled, row: str, column: str) -> None:
	name = f"{row}_{column}"
	assert [len(blocks) for blocks in _authored_drops(compiled.authored[name], _outer_slot(compiled.lowered[name], column))] == [0, 1]


@pytest.mark.parametrize("column", _NAMED)
def test_binder_that_is_the_arms_result_is_moved_and_not_dropped(compiled: _Compiled, column: str) -> None:
	"""`catch e { move e }`: the slot is emptied into the result of the `try`, before the arm's scope ends, and dropped nowhere."""
	name = f"result_expr_{column}"
	lowered, slot = compiled.lowered[name], _outer_slot(compiled.lowered[name], column)
	(blk,) = [blk for blk in lowered.blocks.values() if [slot] in _hooks(blk)]
	(moved,) = [ins for ins in lowered.instructions() if isinstance(ins, M.MoveOut) and ins.local == slot]
	stored = [ins for ins in blk.instructions if isinstance(ins, M.StoreLocal) and ins.value == moved.dest]
	assert len(stored) == 1 and stored[0].local.startswith("__try_expr_tmp")
	at = [next(i for i, ins in enumerate(blk.instructions) if ins is part) for part in (moved, stored[0])]
	assert at[0] < at[1] < len(blk.instructions) - 1 and isinstance(blk.instructions[-1], M.CleanupHook)
	assert _authored_drops(compiled.authored[name], slot) == ([], [])


@pytest.mark.parametrize("column", _BINDERS)
@pytest.mark.parametrize("row", ["plain", "plain_expr", "inner_throw", "outer_call"])
def test_slot_that_nothing_moves_has_no_flag(compiled: _Compiled, row: str, column: str) -> None:
	name = f"{row}_{column}"
	assert _outer_slot(compiled.lowered[name], column) not in compiled.authored[name].flags


@pytest.mark.parametrize("fn_name", ["shadow_param", "shadow_local"])
def test_binder_and_the_owner_it_shadows_end_in_their_own_scopes(compiled: _Compiled, fn_name: str) -> None:
	snap = compiled.lowered[fn_name]
	(binder,) = {slot for slot in snap.owner_slots if slot.startswith("e.")}
	assert "e" not in snap.owner_slots
	hooks = [hook for blk in snap.blocks.values() for hook in _hooks(blk)]
	assert [hook for hook in hooks if binder in hook] == [[binder]]
	assert len([hook for hook in hooks if "e" in hook]) == 1
	assert not [ins for ins in snap.instructions() if isinstance(ins, M.StoreLocal) and ins.local == "e" and snap.local_types["e"] == snap.local_types[binder]]
	_check_emptied_once(compiled.authored[fn_name])


def test_return_sweep_has_nothing_to_drop(compiled: _Compiled) -> None:
	assert {name: drops for name, drops in compiled.site3.items() if drops} == {}
	assert set(compiled.site3) == set(compiled.authored)


def test_cleanup_hooks_come_from_the_scopes() -> None:
	"""A caught error has no hook of its own any more: hooks are built from the scope stack.  The one other place ends a
	`match` arm's scrutinee."""
	tree = ast.parse(Path(hir_to_mir.__file__).read_text(encoding="utf-8"))
	builders = {
		fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
		for node in ast.walk(fn) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "CleanupHook"
	}
	assert builders == {"_emit_scope_cleanup_hook", "_lower_match"}


def test_owner_slot_without_an_authority_is_an_internal_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	"""If no flag is planned for a slot that needs one, the compile stops with an `internal:` diagnostic and not a leak."""
	source = f"{_PRE}fn f(n: Int, k: Bool) nothrow -> Void {{ try {{ note(fa(n)); }} catch __e {{ if k {{ take(move __e); }} note(3); }} return; }}\npub fn main() nothrow -> Int {{ return 0; }}\n"
	out = _compile(source, tmp_path, monkeypatch, plan_flags=False)
	assert len(out.errors) == 1, out.errors
	assert out.errors[0].startswith("internal: cleanup authoring contract failure (owner slot '__e' is live on some paths only")
	assert "(fn=f, block=if_join" in out.errors[0]


# --- hand-built MIR ----------------------------------------------------------------------------------------------------


def _emptied_on_one_path(local: str, *, owner: bool, discard: bool = False, hook: bool = True) -> tuple[M.MirFunc, TypeTable]:
	"""`local = <error>; if b { MoveOut(local) } [statement; hook] return`.  `discard`: a `DropValue` follows the `MoveOut`."""
	type_table = TypeTable()
	bool_ty, error_ty = type_table.ensure_bool(), type_table.ensure_error()
	func = M.MirFunc(name="test::f", fn_id=FunctionId(module="test", name="f", ordinal=0), params=["b"], locals=["b", local, "sink"], local_types={"b": bool_ty, local: error_ty, "sink": error_ty})
	entry, then_blk, join_blk = (M.BasicBlock(name=name) for name in ("entry", "then_blk", "join_blk"))
	entry.instructions = [M.StoreLocal(local=local, value="t_error")]
	entry.terminator = M.IfTerminator(cond="b", then_target="then_blk", else_target="join_blk")
	then_blk.instructions = [M.MoveOut(dest="t_moved", local=local, ty=error_ty), M.DropValue(value="t_moved", ty=error_ty) if discard else M.StoreLocal(local="sink", value="t_moved")]
	then_blk.terminator = M.Goto(target="join_blk")
	join_blk.instructions = [M.ConstInt(dest="t_statement", value=1)] + ([M.CleanupHook(scope_id=3, candidates=[(local, error_ty)])] if hook else [])
	join_blk.terminator = M.Return(value=None)
	func.blocks = {blk.name: blk for blk in (entry, then_blk, join_blk)}
	if owner:
		func.owner_slots.add(local)
	build_and_attach_ledger(func, drop_policy=lambda _t: None, reason="test")
	return func, type_table


def _plan_flags(func: M.MirFunc, type_table: TypeTable) -> dict[str, str]:
	drop_flags.insert_drop_flags(func, type_table=type_table, drop_policy=lambda ty: compute_drop_policy(type_table, ty))
	build_and_attach_ledger(func, drop_policy=lambda _t: None, reason="test")
	return dict(getattr(func, "_drop_flag_for_local", None) or {})


@pytest.mark.parametrize("local", ["__try_err_caught1", "__e", "e"])
def test_authoring_refuses_an_owner_slot_without_a_flag(local: str) -> None:
	func, type_table = _emptied_on_one_path(local, owner=True)
	with pytest.raises(AssertionError, match=rf"owner slot '{local}' .*no drop flag .*fn=test::f, block=join_blk, hook scope_id=3"):
		cleanup_authoring.author_cleanup(func, type_table=type_table)


def test_authoring_still_skips_a_local_that_is_no_owner_slot() -> None:
	func, type_table = _emptied_on_one_path("__try_err_caught1", owner=False)
	assert cleanup_authoring.author_cleanup(func, type_table=type_table) == 0


@pytest.mark.parametrize("discard", [False, True], ids=["moved", "discarded"])
@pytest.mark.parametrize("local", ["__try_err_caught1", "__e", "e"])
def test_owner_slot_is_flagged_whatever_its_name_and_its_move(local: str, discard: bool) -> None:
	func, type_table = _emptied_on_one_path(local, owner=True, discard=discard)
	assert set(_plan_flags(func, type_table)) == {local}
	assert cleanup_authoring.author_cleanup(func, type_table=type_table) == 1
	assert _check_emptied_once(_Snapshot.of(func)) == {local}


def test_role_and_not_name_admits_a_slot_to_the_full_criteria() -> None:
	"""Live at the return on one path and in no hook: enough for an owner slot, not for another `__` temporary."""
	for owner in (True, False):
		func, type_table = _emptied_on_one_path("__try_err_caught1", owner=owner, hook=False)
		assert set(_plan_flags(func, type_table)) == ({"__try_err_caught1"} if owner else set())
