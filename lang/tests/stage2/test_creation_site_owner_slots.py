# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Slot identity pins: which MIR local a binding gets.

One value needs one owner slot, and that starts with one slot per binding.  These pins cover the naming rules of
`HIRToMIR._canonical_local` and of the names the compiler invents:

* a catch arm's binder slot is named from the binding id the checker recorded on the arm (`binder_id`, both `try`
  forms), never from a search of the arm's body;
* a parameter's raw name belongs to that parameter's binding id only, whatever order the bindings are asked in;
* an invented name (`match` arm binder, shadowing suffix, immediate env, hidden env parameter) has a `.` in it, so no
  source binding can have the same spelling.

The first group drives `HIRToMIR` directly with chosen binding ids.  The second lowers real programs through the driver
pipeline and reads the final MIR.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from lang.driftc import stage1 as H
from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.internal_names import (
	hidden_env_param_name,
	immediate_env_local_name,
	is_match_binder_name,
	match_binder_name,
	match_binder_source_name,
	shadowing_local_name,
)
from lang.driftc.core.types_core import TypeTable
from lang.driftc.driftc import compile_stubbed_funcs
from lang.driftc.parser import parse_drift_workspace_to_hir, stdlib_root
from lang.driftc.stage2 import HIRToMIR, make_builder
from lang.driftc.stage2 import mir_nodes as M

# The grammar's identifier (`NAME` in lang/driftc/parser/grammar.lark).
_SOURCE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _is_source_name(name: str) -> bool:
	return _SOURCE_NAME.match(name) is not None


# --- direct pins: chosen binding ids -----------------------------------------------------------------------------


def _lowering(*, params: dict, binding_names: dict[int, str], binding_types: dict, param_binding_ids: list[int] | None, type_table: TypeTable, typed_mode: str = "none") -> HIRToMIR:
	builder = make_builder(FunctionId(module="main", name="f", ordinal=0))
	builder.func.params = list(params)
	return HIRToMIR(builder, type_table=type_table, param_types=params, binding_names=binding_names, binding_types=binding_types, typed_mode=typed_mode, param_binding_ids=param_binding_ids)


@pytest.mark.parametrize("order", [(1, 2, 3), (3, 2, 1), (2, 3, 1), (2, 1, 3)])
def test_parameter_name_belongs_to_the_parameters_binding_only(order: tuple[int, ...]) -> None:
	"""Binding 1 is the parameter `e`; 2 is a catch binder `e` (Error); 3 is a `val e` (Int).  The constructor asks for
	the slot of every typed binding before any statement is lowered, in the order of the mapping it is given.  The
	answer must not depend on that order: the parameter keeps its raw name and its type."""
	tt = TypeTable()
	d_ty = tt.declare_struct(module_id="main", name="D", field_names=["name"])
	names = {1: "e", 2: "e", 3: "e"}
	types = {1: d_ty, 2: tt.ensure_error(), 3: tt.ensure_int()}
	lower = _lowering(params={"e": d_ty}, binding_names={b: names[b] for b in order}, binding_types={b: types[b] for b in order}, param_binding_ids=[1], type_table=tt)
	assert lower._canonical_local(1, "e") == "e"
	assert lower._canonical_local(2, "e") == shadowing_local_name("e", 2)
	assert lower._canonical_local(3, "e") == shadowing_local_name("e", 3)
	assert lower._local_types["e"] == d_ty
	assert lower._local_types[shadowing_local_name("e", 2)] == tt.ensure_error()
	assert lower._local_types[shadowing_local_name("e", 3)] == tt.ensure_int()


def test_shadowing_name_cannot_meet_a_source_name() -> None:
	"""`e` (1), a local that the program calls `e__b3` (2), and a shadowing `e` whose id is 3.  The shadowing local's
	slot used to be called `e__b3` as well."""
	tt = TypeTable()
	d_ty = tt.declare_struct(module_id="main", name="D", field_names=["name"])
	names = {1: "e", 2: "e__b3", 3: "e"}
	types = {1: d_ty, 2: tt.ensure_string(), 3: d_ty}
	lower = _lowering(params={}, binding_names=names, binding_types=types, param_binding_ids=[], type_table=tt)
	slots = [lower._canonical_local(b, names[b]) for b in (1, 2, 3)]
	assert slots[:2] == ["e", "e__b3"]
	assert len(set(slots)) == 3
	assert not _is_source_name(slots[2])
	assert lower._local_types["e__b3"] == tt.ensure_string()


def test_only_the_invented_match_binder_name_keeps_its_name_without_an_id_check() -> None:
	"""A real `match` arm binder has a function-unique invented name and keeps it for any binding id.  A parameter and
	a catch binder that the program calls `__match_binder_e` or `__match_binder_1_e` are ordinary bindings: the binder
	must not get the parameter's slot."""
	tt = TypeTable()
	d_ty = tt.declare_struct(module_id="main", name="D", field_names=["name"])
	for source_name in ("__match_binder_e", "__match_binder_1_e"):
		lower = _lowering(params={source_name: d_ty}, binding_names={1: source_name, 2: source_name}, binding_types={1: d_ty, 2: tt.ensure_error()}, param_binding_ids=[1], type_table=tt)
		assert not is_match_binder_name(source_name)
		assert lower._canonical_local(1, source_name) == source_name
		binder_slot = lower._canonical_local(2, source_name)
		assert binder_slot != source_name and not _is_source_name(binder_slot)
		assert lower._local_types[source_name] == d_ty
	invented = match_binder_name(1, "e")
	lower = _lowering(params={"e": d_ty}, binding_names={1: "e"}, binding_types={1: d_ty}, param_binding_ids=[1], type_table=tt)
	assert lower._canonical_local(7, invented) == invented
	assert lower._canonical_local(8, invented) == invented
	assert lower._canonical_local(None, invented) == invented


def test_invented_names_are_not_source_names() -> None:
	for name in (match_binder_name(1, "e"), shadowing_local_name("e", 8), immediate_env_local_name(0), hidden_env_param_name(0)):
		assert not _is_source_name(name), name
	assert is_match_binder_name(match_binder_name(12, "resp"))
	assert match_binder_source_name(match_binder_name(12, "resp")) == "resp"
	assert match_binder_source_name(match_binder_name(3, "__match_binder_1_e")) == "__match_binder_1_e"
	# The spellings a program can write are not invented names.
	for source_name in ("__match_binder_e", "__match_binder_1_e", "__imm_env_0", "__env_0", "e__b8"):
		assert _is_source_name(source_name)
		assert not is_match_binder_name(source_name)
		assert match_binder_source_name(source_name) is None


def test_stage2_has_no_binder_body_scan() -> None:
	"""The arm's `binder_id` is the only source of a catch binder's identity."""
	assert not hasattr(HIRToMIR, "_find_binder_binding_id")
	tt = TypeTable()
	arm_without_id = H.HCatchArm(event_fqn=None, binder="e", block=H.HBlock(statements=[H.HExprStmt(expr=H.HVar(name="e", binding_id=5))]))
	arm_with_id = H.HCatchArm(event_fqn=None, binder="e", block=H.HBlock(statements=[]), binder_id=9)
	expr_arm_with_id = H.HTryExprArm(event_fqn=None, binder="e", block=H.HBlock(statements=[]), result=H.HLiteralInt(value=0), binder_id=11)
	unchecked = _lowering(params={}, binding_names={}, binding_types={}, param_binding_ids=None, type_table=tt, typed_mode="none")
	# No id on the arm: no id, even though the arm's body reads `e` with binding id 5.
	assert unchecked._catch_binder_id(arm_without_id) is None
	assert unchecked._catch_binder_id(arm_with_id) == 9
	assert unchecked._catch_binder_id(expr_arm_with_id) == 11
	checked = _lowering(params={}, binding_names={}, binding_types={}, param_binding_ids=[], type_table=tt, typed_mode="strict")
	with pytest.raises(AssertionError, match="has no binding id"):
		checked._catch_binder_id(arm_without_id)


def test_statement_form_binder_is_stored_in_the_slot_of_the_arms_id() -> None:
	"""`try { throw Evt() } catch e { }` in a function with a parameter `e`, the arm carrying binder id 9: the caught
	error is stored in the binder's own slot, and nothing is stored in the parameter's."""
	tt = TypeTable()
	tt.exception_schemas = {"m:Evt": ("m:Evt", ["msg"])}
	d_ty = tt.declare_struct(module_id="main", name="D", field_names=["name"])
	lower = _lowering(params={"e": d_ty}, binding_names={1: "e", 9: "e"}, binding_types={1: d_ty, 9: tt.ensure_error()}, param_binding_ids=[1], type_table=tt)
	hir = H.HBlock(statements=[H.HTry(
		body=H.HBlock(statements=[H.HThrow(value=H.HExceptionInit(event_fqn="m:Evt", pos_args=[], kw_args=[H.HKwArg(name="msg", value=H.HLiteralString("boom"))]))]),
		catches=[H.HCatchArm(event_fqn=None, binder="e", block=H.HBlock(statements=[]), binder_id=9)],
	)])
	lower.lower_block(hir)
	func = lower.b.func
	stored = {i.local for b in func.blocks.values() for i in b.instructions if isinstance(i, M.StoreLocal)}
	assert shadowing_local_name("e", 9) in stored
	assert "e" not in stored
	assert lower._local_types["e"] == d_ty


# --- real lowering -------------------------------------------------------------------------------------------------

SOURCE = """\
module main;
import std.core as core;

pub error A { n: Int, tag: String }
pub error B { n: Int }
pub struct D { pub name: String }

fn fa(n: Int) -> Int { if n >= 0 { throw A(n = n, tag = "t"); } return n; }

fn param_typed(e: D) nothrow -> Int { var s = 0; try { s = s + fa(7); } catch A(e) { s = s + e.n; } catch { s = 99; } return s + e.name.byte_length(); }
fn param_typed_unused(e: D) nothrow -> Int { var s = 0; try { s = s + fa(7); } catch A(e) { s = s + 1; } catch { s = 99; } return s + e.name.byte_length(); }
fn param_catch_all(e: D) nothrow -> Int { var s = 0; try { s = s + fa(7); } catch e { s = s + 1; } return s + e.name.byte_length(); }
fn param_expr_form(e: D) nothrow -> Int { val s = try fa(7) catch A(e) { e.n } catch { 0 }; return s + e.name.byte_length(); }
fn param_expr_form_unused(e: D) nothrow -> Int { val s = try fa(7) catch A(e) { 1 } catch { 0 }; return s + e.name.byte_length(); }
fn param_val(e: D, k: Bool) nothrow -> Int { var s = 0; if k { val e = 5; s = s + e; } return s + e.name.byte_length(); }
fn param_like_match_binder(__match_binder_e: D) nothrow -> Int { var s = 0; try { s = s + fa(7); } catch A(__match_binder_e) { s = s + __match_binder_e.n; } catch { s = 99; } return s + __match_binder_e.name.byte_length(); }
fn local_like_match_binder() nothrow -> Int { val __match_binder_e = D(name = "o"); var s = 0; try { s = s + fa(7); } catch A(__match_binder_e) { s = s + __match_binder_e.n; } catch { s = 99; } return s + __match_binder_e.name.byte_length(); }
fn local_owner() nothrow -> Int { val e = D(name = "o"); var s = 0; try { s = s + fa(7); } catch A(e) { s = s + 1; } catch { s = 99; } return s + e.name.byte_length(); }
fn sibling_throw(n: Int) -> Int { var s = 0; try { s = s + fa(n); } catch A(e) { s = s + e.n; } catch { s = 90; } try { s = s + fa(n + 1); } catch A(e) { throw B(n = e.n); } return s; }
fn binder_like_env() nothrow -> Int { var s = 0; try { s = s + fa(7); } catch A(__imm_env_0) { val z = D(name = "z"); s = s + (| | captures(move z) => { return z.name.byte_length(); })(); s = s + __imm_env_0.n; } catch { s = 99; } return s; }
fn local_like_env() nothrow -> Int { val __imm_env_0 = D(name = "o"); val z = D(name = "z"); val r = (| | captures(move z) => { return z.name.byte_length(); })(); return r + __imm_env_0.name.byte_length(); }
fn lambda_param_like_env() nothrow -> Int { val z = D(name = "z"); return (|__env_0: D| captures(move z) => { return z.name.byte_length() + __env_0.name.byte_length(); })(D(name = "p")); }
fn real_match(o: Optional<Int>, p: Optional<Int>) nothrow -> Int { val a = match o { Some(x) => { x }, None => { 0 } }; val b = match p { Some(x) => { x }, None => { 0 } }; return a + b; }

pub variant Kind { Plain, MissingKey(key: String), BadType(key: String, expected: String) }
implement core.Diagnostic for Kind {
	pub fn to_json_text(self: &Kind) nothrow -> String { return match self { Kind::Plain => { "p" }, Kind::MissingKey(key) => { "m" }, Kind::BadType(key, expected) => { "b" } }; }
}

pub fn main() nothrow -> Int { return 0; }
"""


@pytest.fixture(scope="module")
def lowered(tmp_path_factory: pytest.TempPathFactory):
	stdlib = stdlib_root()
	if stdlib is None:
		pytest.skip("stdlib not available")
	src = tmp_path_factory.mktemp("owner_slots") / "main.drift"
	src.write_text(SOURCE)
	modules, type_table, exc_catalog, module_exports, deps, diags = parse_drift_workspace_to_hir(paths=[src], stdlib_root=stdlib)
	assert not any(d.severity == "error" for d in diags), [d.message for d in diags if d.severity == "error"]
	hirs: dict = {}
	sigs: dict = {}
	for _mid, mod in modules.items():
		hirs.update(mod.func_hirs)
		sigs.update(mod.signatures_by_id)
	mir_funcs, checked = compile_stubbed_funcs(
		func_hirs=hirs, signatures=sigs, exc_env=exc_catalog, module_exports=module_exports, module_deps=deps,
		return_checked=True, type_table=type_table, prelude_enabled=True, entry_module="main", entry_name="main",
	)
	errors = [d.message for d in checked.diagnostics if d.severity == "error"]
	assert errors == [], errors
	return {fn_id.name: func for fn_id, func in mir_funcs.items() if isinstance(fn_id, FunctionId) and fn_id.module == "main"}, type_table


def _instrs(func: M.MirFunc) -> list:
	return [i for b in func.blocks.values() for i in b.instructions]


def _type_name(func: M.MirFunc, type_table: TypeTable, local: str) -> str:
	return type_table.get(func.local_types[local]).name


def _caught_error_slots(func: M.MirFunc) -> set[str]:
	"""Locals that a caught error is stored in: the value read out of a `__try_err*` carrier."""
	taken = {i.dest for i in _instrs(func) if isinstance(i, (M.MoveOut, M.LoadLocal)) and i.local.startswith("__try_err")}
	return {i.local for i in _instrs(func) if isinstance(i, M.StoreLocal) and i.value in taken and not i.local.startswith("__try_err")}


@pytest.mark.parametrize("fn_name, param", [
	("param_typed", "e"), ("param_typed_unused", "e"), ("param_catch_all", "e"), ("param_expr_form", "e"), ("param_expr_form_unused", "e"),
	("param_like_match_binder", "__match_binder_e"),
])
def test_catch_binder_over_an_owned_parameter_has_its_own_slot(lowered, fn_name: str, param: str) -> None:
	funcs, type_table = lowered
	func = funcs[fn_name]
	assert func.params == [param]
	slots = _caught_error_slots(func)
	assert len(slots) == 1, slots
	(binder,) = slots
	assert binder != param and not _is_source_name(binder), binder
	assert binder in func.locals
	assert _type_name(func, type_table, binder) == "Error"
	# The parameter keeps its slot and its type: no caught error is stored there.
	assert _type_name(func, type_table, param) == "D"


@pytest.mark.parametrize("fn_name, owner", [("local_owner", "e"), ("local_like_match_binder", "__match_binder_e")])
def test_catch_binder_over_an_owned_local_has_its_own_slot(lowered, fn_name: str, owner: str) -> None:
	funcs, type_table = lowered
	func = funcs[fn_name]
	slots = _caught_error_slots(func)
	assert len(slots) == 1, slots
	(binder,) = slots
	assert binder != owner and not _is_source_name(binder), binder
	assert _type_name(func, type_table, binder) == "Error"
	assert owner in func.locals and _type_name(func, type_table, owner) == "D"


def test_nested_val_over_an_owned_parameter_has_its_own_slot(lowered) -> None:
	funcs, type_table = lowered
	func = funcs["param_val"]
	assert func.params == ["e", "k"]
	assert _type_name(func, type_table, "e") == "D"
	shadows = [name for name in func.locals if name.startswith("e.")]
	assert len(shadows) == 1, func.locals
	assert _type_name(func, type_table, shadows[0]) == "Int"


def test_sibling_binders_have_one_slot_each_even_if_one_is_only_thrown(lowered) -> None:
	"""The second `catch A(e)` uses `e` only inside `throw B(n = e.n)`.  Its error must be stored in the slot its read
	uses, which is not the first arm's."""
	funcs, type_table = lowered
	func = funcs["sibling_throw"]
	slots = _caught_error_slots(func)
	assert len(slots) == 2, slots
	assert "e" in slots
	(second,) = slots - {"e"}
	assert not _is_source_name(second)
	# The second arm reads its own slot: the typed field read of `e.n` borrows it.
	borrowed = {i.local for i in _instrs(func) if isinstance(i, (M.AddrOfLocal, M.LoadLocal))}
	assert second in borrowed


def test_binder_named_like_the_env_carrier_is_a_slot_of_its_own(lowered) -> None:
	funcs, type_table = lowered
	func = funcs["binder_like_env"]
	assert _caught_error_slots(func) == {"__imm_env_0"}
	assert _type_name(func, type_table, "__imm_env_0") == "Error"
	carriers = [name for name in func.locals if name.startswith("__imm_env_") and name != "__imm_env_0"]
	assert len(carriers) == 1 and not _is_source_name(carriers[0]), func.locals
	# The env is stored in the carrier and passed by address; the binder's slot is neither.
	env_addr = {i.local for i in _instrs(func) if isinstance(i, M.AddrOfLocal) and i.local.startswith("__imm_env_")}
	assert env_addr == {carriers[0]}
	assert func.local_types.get(carriers[0]) != func.local_types["__imm_env_0"]


def test_local_named_like_the_env_carrier_is_a_slot_of_its_own(lowered) -> None:
	funcs, type_table = lowered
	func = funcs["local_like_env"]
	assert _type_name(func, type_table, "__imm_env_0") == "D"
	carriers = [name for name in func.locals if name.startswith("__imm_env_") and name != "__imm_env_0"]
	assert len(carriers) == 1 and not _is_source_name(carriers[0]), func.locals
	assert func.local_types.get(carriers[0]) != func.local_types["__imm_env_0"]


def test_lambda_parameter_named_like_the_hidden_env_parameter(lowered) -> None:
	funcs, type_table = lowered
	hidden = [func for name, func in funcs.items() if name.startswith("__lambda_lambda_param_like_env")]
	assert len(hidden) == 1, sorted(funcs)
	params = hidden[0].params
	assert len(params) == 2 and params[1] == "__env_0", params
	assert params[0] != "__env_0" and not _is_source_name(params[0])
	assert _type_name(hidden[0], type_table, "__env_0") == "D"
	assert hidden[0].local_types.get(params[0]) != hidden[0].local_types["__env_0"]


def test_real_match_binders_keep_one_slot_each(lowered) -> None:
	funcs, type_table = lowered
	func = funcs["real_match"]
	binders = [name for name in func.locals if is_match_binder_name(name)]
	assert len(binders) == 2 and len(set(binders)) == 2, func.locals
	assert [match_binder_source_name(name) for name in binders] == ["x", "x"]
	stored = {i.local for i in _instrs(func) if isinstance(i, M.StoreLocal)}
	assert set(binders) <= stored
	# No second slot was made for either of them by the binding-id path.
	assert not [name for name in func.locals if name.startswith("x.") or name == "x"], func.locals


def test_synthesized_const_share_match_binders_keep_one_slot_each(lowered) -> None:
	"""`Kind` gets a synthesized `ConstShare::const_share`, whose `match` has two arms with a payload called `key`.  The
	synthesizer names its binders with `match_binder_name` too, so each keeps its one slot by the shortcut: no second
	slot is made for it by the binding-id path, in the synthesized function or in the written one."""
	funcs, type_table = lowered
	for fn_name in ("Kind::ConstShare::const_share", "Kind::std.core.Diagnostic::to_json_text"):
		func = funcs[fn_name]
		binders = [name for name in func.locals if is_match_binder_name(name)]
		assert sorted(match_binder_source_name(name) for name in binders) == ["expected", "key", "key"], func.locals
		assert len(set(binders)) == 3
		stored = {i.local for i in _instrs(func) if isinstance(i, M.StoreLocal)}
		assert set(binders) <= stored
		assert not [name for name in func.locals if name in ("key", "expected") or name.startswith(("key.", "expected."))], func.locals
