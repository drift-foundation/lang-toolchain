# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""MIR pins: a bare read of a Copy struct or variant with drop work is a copy (spec §4.1).

`Tag { text: String }` declared Copy and `Optional<String>` are Copy, but copying them is not one retain: lowering
classified them like a type that is not Copy and moved a bare name out of its local (`eat(t); eat(t);` passed an emptied
value the second time), or stored the loaded value as if it were owned (`val g = t;` left two owners of one String).

Each function below reads at one position.  The pins count, per type, the instructions of the fully lowered function:

- one `CopyValue` per bare by-value read of a Copy type with drop work, and the name is not moved out of its local;
- no `CopyValue` at all for a bitcopy type (`Point`, `Optional<Int>`): those keep the plain load;
- a move and no copy for a bare name that is not Copy;
- a discarded read (`t;`, `h;`) adds neither a copy nor a drop: the one `DropValue` left is the owner's own;
- the argument of an immediately called lambda is never moved out of its name: a `&mut T` name stays a plain load.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.types_core import TypeKind
from lang.driftc.driftc import compile_stubbed_funcs
from lang.driftc.parser import parse_drift_workspace_to_hir, stdlib_root
from lang.driftc.stage2 import mir_nodes as M

SOURCE = """\
module main;

import std.core as core;
import std.mem as mem;

pub struct Tag { pub text: String }
implement core.Copy for Tag {}
pub struct Point { pub x: Int, pub y: Int }
implement core.Copy for Point {}
pub struct Res { pub n: Int, pub s: String }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { } }
pub struct Plain { pub s: String, pub xs: Array<Int> }

fn mk() nothrow -> Tag { return Tag(text = "a" + "b"); }
fn eat(t: Tag) nothrow -> Int { return t.text.byte_length(); }
fn eat_point(p: Point) nothrow -> Int { return p.x + p.y; }

fn let_tag(t: Tag) nothrow -> Int { val g = t; return g.text.byte_length() + t.text.byte_length(); }
fn argument_tag_twice(t: Tag) nothrow -> Int { return eat(t) + eat(t); }
fn ternary_tag(t: Tag, yes: Bool) nothrow -> Int { val g = yes ? t : mk(); return g.text.byte_length() + t.text.byte_length(); }
fn match_arm_tag(t: Tag, k: Int) nothrow -> Int { val g = match k { 1 => { t }, default => { mk() } }; return g.text.byte_length() + t.text.byte_length(); }
fn replace_tag(t: Tag) nothrow -> Int { var g = mk(); val old = mem.replace(g, t); return old.text.byte_length() + t.text.byte_length(); }
fn statement_tag(t: Tag) nothrow -> Int { t; return t.text.byte_length(); }
fn match_optional_twice(o: Optional<String>) nothrow -> Int {
	val a = match o { Some(v) => { v.byte_length() }, None => { 0 } };
	val b = match o { Some(v) => { v.byte_length() }, None => { 0 } };
	return a + b;
}

fn point_reads(p: Point, yes: Bool) nothrow -> Int { val g = p; val k = yes ? p : Point(x = 1, y = 2); return eat_point(p) + eat_point(p) + g.x + k.y; }
fn match_optional_int_twice(o: Optional<Int>) nothrow -> Int {
	val a = match o { Some(v) => { v }, None => { 0 } };
	val b = match o { Some(v) => { v }, None => { 0 } };
	return a + b;
}

fn replace_non_copy(a: Res) nothrow -> Int { var g = Res(n = 1, s = "g"); val old = mem.replace(g, a); return old.n + g.n; }
fn statement_non_copy(h: Plain) nothrow -> Int { h; return h.xs.len; }

fn immediate_lambda_mut_ref(mm: &mut Tag) nothrow -> Int { val a = (|x: &mut Tag| nothrow => { return x.text.byte_length(); })(mm); mm.text = "zz"; return a; }
fn immediate_lambda_ref(r: &Tag) nothrow -> Int { val a = (|x: &Tag| nothrow => { return x.text.byte_length(); })(r); return a + r.text.byte_length(); }
fn immediate_lambda_tag(t: Tag) nothrow -> Int { val a = (|x: Tag| nothrow => { return x.text.byte_length(); })(t); return a + t.text.byte_length(); }

pub fn main() nothrow -> Int { return 0; }
"""


@pytest.fixture(scope="module")
def lowered(tmp_path_factory: pytest.TempPathFactory):
	stdlib = stdlib_root()
	if stdlib is None:
		pytest.skip("stdlib not available")
	src = tmp_path_factory.mktemp("copy_aggregate_lowering") / "main.drift"
	src.write_text(SOURCE, encoding="utf-8")
	modules, type_table, exc_catalog, module_exports, deps, diags = parse_drift_workspace_to_hir(paths=[src], stdlib_root=stdlib)
	assert not any(d.severity == "error" for d in diags), [d.message for d in diags if d.severity == "error"]
	hirs: dict = {}
	sigs: dict = {}
	for mod in modules.values():
		hirs.update(mod.func_hirs)
		sigs.update(mod.signatures_by_id)
	mir_funcs, _checked = compile_stubbed_funcs(
		func_hirs=hirs, signatures=sigs, exc_env=exc_catalog, module_exports=module_exports, module_deps=deps,
		return_checked=True, type_table=type_table, prelude_enabled=True, entry_module="main", entry_name="main",
	)
	return mir_funcs, type_table


def _type_name(type_table, ty) -> str:
	"""`Tag`, `Optional<String>`: a struct by its name (its `param_types` are its field types), a variant with its arguments."""
	td = type_table.get(ty)
	params = [] if td.kind is TypeKind.STRUCT else list(getattr(td, "param_types", None) or [])
	return td.name + (f"<{', '.join(_type_name(type_table, p) for p in params)}>" if params else "")


def _instructions(lowered, fn_name: str) -> list:
	mir_funcs, _type_table = lowered
	funcs = [f for fid, f in mir_funcs.items() if isinstance(fid, FunctionId) and fid.module == "main" and fid.name == fn_name]
	assert len(funcs) == 1, f"main::{fn_name} not found"
	return [instr for block in funcs[0].blocks.values() for instr in block.instructions]


def _count(lowered, fn_name: str, kind: type, type_name: str) -> int:
	"""Instructions of `kind` in `main::fn_name` whose `ty` is `type_name`."""
	_mir_funcs, type_table = lowered
	return sum(1 for instr in _instructions(lowered, fn_name) if isinstance(instr, kind) and _type_name(type_table, instr.ty) == type_name)


def _moves_out_of(lowered, fn_name: str, local: str) -> int:
	"""How often the body moves `local` out.  In the fully lowered function a `MoveOut` is a load of the local followed
	by a zero value stored back into it; the scope-end cleanup has the same shape and loads into a `__cleanup_*` temp."""
	instrs = _instructions(lowered, fn_name)
	n = 0
	for load, zero, store in zip(instrs, instrs[1:], instrs[2:]):
		if not (isinstance(load, M.LoadLocal) and isinstance(zero, M.ZeroValue) and isinstance(store, M.StoreLocal)):
			continue
		if load.local == local and store.local == local and store.value == zero.dest and not load.dest.startswith("__cleanup"):
			n += 1
	return n


@pytest.mark.parametrize(
	"fn_name, type_name, source, copies",
	[
		("let_tag", "Tag", "t", 1),
		("argument_tag_twice", "Tag", "t", 2),
		("ternary_tag", "Tag", "t", 1),
		("match_arm_tag", "Tag", "t", 1),
		("replace_tag", "Tag", "t", 1),
		("match_optional_twice", "Optional<String>", "o", 2),
	],
)
def test_bare_read_of_copy_type_with_drop_work_is_one_copy_and_no_move(lowered, fn_name: str, type_name: str, source: str, copies: int) -> None:
	assert _count(lowered, fn_name, M.CopyValue, type_name) == copies
	assert _moves_out_of(lowered, fn_name, source) == 0, f"the bare name '{source}' must not be moved out of its local"


@pytest.mark.parametrize("fn_name, type_name", [("point_reads", "Point"), ("match_optional_int_twice", "Optional<Int>")])
def test_bitcopy_types_get_no_copyvalue(lowered, fn_name: str, type_name: str) -> None:
	"""`Point` and `Optional<Int>` are Copy with no drop work: a bare read stays a plain load."""
	assert _count(lowered, fn_name, M.CopyValue, type_name) == 0


def test_bare_non_copy_name_is_moved_not_copied(lowered) -> None:
	assert _moves_out_of(lowered, "replace_non_copy", "a") == 1
	assert _count(lowered, "replace_non_copy", M.CopyValue, "Res") == 0


@pytest.mark.parametrize("fn_name, name", [("immediate_lambda_mut_ref", "mm"), ("immediate_lambda_ref", "r"), ("immediate_lambda_tag", "t")])
def test_immediate_lambda_argument_is_never_moved_out_of_its_name(lowered, fn_name: str, name: str) -> None:
	"""The argument of an immediately called lambda is a plain read of its name, as for an ordinary call with a
	reference parameter: a `&mut T` name is not Copy, and moving it out would leave a null reference behind."""
	assert _moves_out_of(lowered, fn_name, name) == 0, f"the argument name '{name}' must not be moved out of its local"


def test_immediate_lambda_copy_argument_is_one_copy(lowered) -> None:
	assert _count(lowered, "immediate_lambda_tag", M.CopyValue, "Tag") == 1


@pytest.mark.parametrize("fn_name, type_name", [("statement_tag", "Tag"), ("statement_non_copy", "Plain")])
def test_discarded_read_statement_drops_nothing(lowered, fn_name: str, type_name: str) -> None:
	"""`t;` / `h;` read storage their owner still drops: the only `DropValue` is the owner's scope-end drop."""
	assert _count(lowered, fn_name, M.CopyValue, type_name) == 0
	assert _count(lowered, fn_name, M.DropValue, type_name) == 1
