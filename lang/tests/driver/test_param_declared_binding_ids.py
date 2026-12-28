# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A parameter's binding id is its DECLARED id, and no other binding gets it (LANGUAGE_BUG regressions).

MIR lowering gives a parameter's raw name to the parameter's binding id and to no other binding.  That only separates
two bindings if the type checker gave them two ids.  It did not in two cases, both with an owned parameter that its
function never reads (there is then no read that carries the parameter's id):

* When packages are consumed, lowering uses the driver's first type check of each function.  That check was not given
  the declaration map, and looked for the parameter's id among the reads of its name in the body.  With a nested
  `val e` that shadows an unread parameter `e`, the only such read is of the local, so the local's id became the
  parameter's: one identity, one slot, and the parameter was never destroyed.
* With the map, the checker's counter for fresh ids did not know the declared ids.  A body without bindings of its own
  starts counting at 1, so a catch binder could be given the id of the unread parameter.

* Stage 1 read the declaration map after it had lowered the body.  A `val e` directly in the body is declared in the
  parameters' own scope, so the map named that local as the parameter `e`.
* A function body that comes out of a package has no declaration map.  The checker then finds a parameter's id in the
  reads of its name; it found one in an `assert`, which its counter for fresh ids had not looked into, and gave the
  same id to a catch binder.

* In such a body a capture list can be the only place that names a parameter (`captures(copy e)` with a lambda that
  does not read `e`).  The checker did not look there, gave the parameter a fresh id, and the lambda's environment
  was built from a local that nothing had written.

* Normalization gives ids to the temporaries it makes (`__tmp_borrow1` for `*(&(3 + 4))`).  It looked for the ids in
  use in fewer places than there are, and knew nothing of the parameters: the temporary got the id of a parameter
  that is named only in a capture list, and the body went into the package like that.
* A capture list inside a catch arm (`catch e { (| | captures(move e) ...)() }`) names the arm's binder.  Stage 1
  lowers the arm before the checker brings the binder into scope and recorded an outer `e`, a parameter; the checker
  kept that id, and the lambda captured the parameter while the caught error sat in its own slot.
* With the binder resolved, `catch e { (| | captures(&e) ...)() }` reaches the lambda's own code.  The driver typed
  the environment field and the lambda's local for an explicit reference capture as the captured binding itself, an
  owner: the lambda released the error through the borrowed address (and did not compile at all for a `String`).

Also here: a borrow-check error, the shared-capture error, the hints of a `share` expression, the arity error of a
function value and the auto-borrow error name a `match` arm binder by its source spelling, and a source binding that
only looks like a compiler-made name as written.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc import stage1 as H
from lang.driftc.core.function_id import FunctionId
from lang.driftc.driftc import compile_stubbed_funcs, main as driftc_main
from lang.driftc.parser import parse_drift_workspace_to_hir, stdlib_root
from lang.driftc.stage1.node_ids import iter_hir_walk
from lang.driftc.stage2 import HIRToMIR
from lang.driftc.stage2 import mir_nodes as M
from lang.driftc.type_checker import TypeChecker

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "lang" / "tests" / "codegen" / "e2e" / "param_unread_owner_keeps_its_slot" / "main.drift"
MODULE_ID = "acme.lib"

LIB = f"""
module {MODULE_ID};

export {{ add }};

pub fn add(a: Int, b: Int) nothrow -> Int {{
	return a + b;
}}
""".lstrip()

CONSUMER = """
module main;

import std.core as core;
import std.console as console;
import acme.lib as lib;

pub struct D { pub name: String }
implement core.Destructible for D {
	pub fn destroy(var self: D) nothrow -> Void { console.println(f"  drop {self.name}"); return; }
}

fn mk(s: String) nothrow -> D { return D(name = s); }

fn nested_val(e: D, k: Bool) nothrow -> Int {
	var s = 0;
	if k { val e = 5; s = s + e; }
	console.println("  after if");
	return s;
}

pub fn main() nothrow -> Int {
	val r1 = nested_val(mk("outer_" + "t"), true);
	console.println(f"result {r1}");
	val r2 = nested_val(mk("outer_" + "f"), false);
	console.println(f"result {r2}");
	return lib.add(40, 2) - 42;
}
""".lstrip()


def _write(path: Path, text: str) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	return path


def _lib_argv(tmp_path: Path) -> list[str]:
	src_root = tmp_path / "src"
	lib_file = _write(src_root.joinpath(*MODULE_ID.split(".")) / "lib.drift", LIB)
	(tmp_path / "pkgs").mkdir(exist_ok=True)
	return [
		"-M", str(src_root), str(lib_file),
		"--package-id", MODULE_ID, "--package-version", "0.0.0", "--package-target", "test-target",
		"--source-content-id", "sha256:" + ("0" * 64),
		"--emit-package", str(tmp_path / "pkgs" / "lib.dmp"),
	]


def _consumer_argv(tmp_path: Path) -> list[str]:
	main_file = _write(tmp_path / "app" / "main.drift", CONSUMER)
	pkgs = tmp_path / "pkgs"
	return ["-M", str(tmp_path / "app"), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", f"{MODULE_ID}@0.0.0", str(main_file)]


class _Lowered:
	"""What `lower_function_body` left behind for one function, taken before any later MIR pass rewrites it."""

	def __init__(self, lower: HIRToMIR) -> None:
		self.params = list(lower.b.func.params)
		self.binding_locals = dict(lower._binding_locals)
		self.type_names = {name: lower._type_table.get(ty).name for name, ty in lower._local_types.items()}
		self.stored = {i.local for b in lower.b.func.blocks.values() for i in b.instructions if isinstance(i, M.StoreLocal)}
		self.loaded = {i.local for b in lower.b.func.blocks.values() for i in b.instructions if isinstance(i, M.LoadLocal)}
		self.moved = {i.local for b in lower.b.func.blocks.values() for i in b.instructions if isinstance(i, M.MoveOut)}


def _spy(monkeypatch: pytest.MonkeyPatch, module: str = "main"):
	"""Record every type check of a function of `module` (name, declaration map, typed function) and the lowering of
	each of its functions, by name."""
	checks: list[tuple[str, dict | None, object]] = []
	lowered: dict[str, _Lowered] = {}
	orig_check = TypeChecker.check_function
	orig_lower = HIRToMIR.lower_function_body

	def spy_check(self, fn_id, body, *args, **kwargs):
		result = orig_check(self, fn_id, body, *args, **kwargs)
		if getattr(fn_id, "module", None) == module:
			checks.append((fn_id.name, getattr(body, "param_binding_ids", None), result.typed_fn))
		return result

	def spy_lower(self, *args, **kwargs):
		result = orig_lower(self, *args, **kwargs)
		fn_id = self.b.func.fn_id
		if isinstance(fn_id, FunctionId) and fn_id.module == module:
			lowered[fn_id.name] = _Lowered(self)
		return result

	monkeypatch.setattr(TypeChecker, "check_function", spy_check)
	monkeypatch.setattr(HIRToMIR, "lower_function_body", spy_lower)
	return checks, lowered


def test_consumer_build_runs_with_an_unread_owned_parameter_shadowed_by_a_nested_val(tmp_path: Path) -> None:
	"""Full compile and run on the path that consumes a package: both branches, the outer value destroyed once each."""
	env = {**os.environ, "PYTHONPATH": str(ROOT)}
	emit = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *_lib_argv(tmp_path)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert emit.returncode == 0, emit.stderr[-3000:]
	out_bin = tmp_path / "bin"
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *_consumer_argv(tmp_path), "-o", str(out_bin)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"
	assert run.stdout.splitlines() == ["  after if", "  drop outer_t", "result 5", "  after if", "  drop outer_f", "result 0"]


def test_consumer_build_gives_the_parameter_its_declared_id_and_its_own_slot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	assert driftc_main(_lib_argv(tmp_path)) == 0
	capsys.readouterr()
	checks, lowered = _spy(monkeypatch)
	rc = driftc_main([*_consumer_argv(tmp_path), "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc == 0, out
	mine = [(decl, typed) for name, decl, typed in checks if name == "nested_val"]
	# The premise of this test: on this path the function is checked once, and lowering uses that result.
	assert len(mine) == 1, [name for name, _decl, _typed in checks]
	decl, typed = mine[0]
	assert decl is not None and set(decl) == {"e", "k"}
	assert typed.param_bindings == [decl["e"], decl["k"]]
	lets = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HLet) and o.name == "e"]
	assert len(lets) == 1 and lets[0].binding_id is not None
	assert lets[0].binding_id != decl["e"], "the nested `val e` has the parameter's binding id"
	assert typed.binding_names[decl["e"]] == "e" and typed.binding_names[lets[0].binding_id] == "e"
	assert typed.binding_types[decl["e"]] != typed.binding_types[lets[0].binding_id]
	lower = lowered["nested_val"]
	assert lower.params == ["e", "k"]
	inner = lower.binding_locals[lets[0].binding_id]
	assert lower.binding_locals.get(decl["e"], "e") == "e" and inner != "e"
	assert lower.type_names["e"] == "D" and lower.type_names[inner] == "Int"
	assert inner in lower.stored and "e" not in lower.stored, lower.stored


def test_fresh_ids_never_take_the_declared_id_of_an_unread_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
	"""The fixture's first two functions have an unread owned parameter `e` and six catch binders `e`, in a body with
	no binding of its own.  Every arm's id differs from the parameter's, and no caught error is stored in its slot."""
	stdlib = stdlib_root()
	if stdlib is None:
		pytest.skip("stdlib not available")
	modules, type_table, exc_catalog, module_exports, deps, diags = parse_drift_workspace_to_hir(paths=[FIXTURE], stdlib_root=stdlib)
	assert not any(d.severity == "error" for d in diags), [d.message for d in diags if d.severity == "error"]
	hirs: dict = {}
	sigs: dict = {}
	for _mid, mod in modules.items():
		hirs.update(mod.func_hirs)
		sigs.update(mod.signatures_by_id)
	checks, lowered = _spy(monkeypatch)
	_mir_funcs, checked = compile_stubbed_funcs(
		func_hirs=hirs, signatures=sigs, exc_env=exc_catalog, module_exports=module_exports, module_deps=deps,
		return_checked=True, type_table=type_table, prelude_enabled=True, entry_module="main", entry_name="main",
	)
	assert [d.message for d in checked.diagnostics if d.severity == "error"] == []
	for fn_name, arm_count in (("unread_owner_catch_all", 6), ("unread_owner_typed", 6), ("second_param_unread", 3)):
		(typed,) = [t for name, _decl, t in checks if name == fn_name]
		(decl,) = [d for name, d, _t in checks if name == fn_name]
		assert typed.param_bindings == [decl[p] for p in decl], (fn_name, typed.param_bindings, decl)
		arms = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HTryExprArm) and o.binder == "e"]
		assert len(arms) == arm_count
		arm_ids = [arm.binder_id for arm in arms]
		assert all(i is not None for i in arm_ids) and len(set(arm_ids)) == arm_count, arm_ids
		assert not set(arm_ids) & set(typed.param_bindings), (fn_name, arm_ids, typed.param_bindings)
		lower = lowered[fn_name]
		assert lower.type_names["e"] == "D"
		assert "e" not in lower.stored, (fn_name, lower.stored)
		binder_slots = {lower.binding_locals[i] for i in arm_ids}
		assert len(binder_slots) == arm_count and "e" not in binder_slots
		assert {lower.type_names[slot] for slot in binder_slots} == {"Error"}


BORROW_SRC = """
module main;

pub struct D { pub name: String }

fn in_match(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { val a = move x; move x }, None => { 0 } };
}

fn source_name() nothrow -> Int {
	val __match_binder_1_e = D(name = "v");
	val a = move __match_binder_1_e;
	val b = move __match_binder_1_e;
	return 0;
}

pub fn main() nothrow -> Int { return in_match(Optional<Int>::Some(1)) + source_name(); }
""".lstrip()


def test_borrow_errors_spell_bindings_as_the_source_does(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	main_file = _write(tmp_path / "main.drift", BORROW_SRC)
	rc = driftc_main(["-M", str(tmp_path), str(main_file), "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc != 0, out
	messages = [d["message"] for d in json.loads(out)["diagnostics"] if d["severity"] == "error"]
	# The `match` arm binder is shown by its source name; the made-up name is not in any message.
	assert "use after move of 'x'" in messages, messages
	assert not [m for m in messages if "__match_binder_." in m], messages
	# A source binding that only looks like the old made-up form is shown as written.
	assert "use after move of '__match_binder_1_e'" in messages, messages


DIRECT_SRC = """
module main;

import std.core as core;
import std.console as console;

pub struct D { pub name: String }
implement core.Destructible for D {
	pub fn destroy(var self: D) nothrow -> Void { console.println(f"  drop {self.name}"); return; }
}

fn mk(s: String) nothrow -> D { return D(name = s); }

fn direct_val(e: D) nothrow -> Int {
	val e = 5;
	console.println("  after val");
	return e;
}

fn direct_droppable(e: D) nothrow -> Int {
	val e = mk("inner_" + "e");
	console.println("  after val");
	return 7;
}

pub fn main() nothrow -> Int {
	val r1 = direct_val(mk("outer_" + "a"));
	console.println(f"result {r1}");
	val r2 = direct_droppable(mk("outer_" + "b"));
	console.println(f"result {r2}");
	return 0;
}
""".lstrip()


def test_a_val_directly_in_the_body_leaves_the_parameter_its_value_and_one_destruction(tmp_path: Path) -> None:
	"""Full compile and run.  The incoming value lives to the end of the function and is destroyed once, after the
	local that shadows it."""
	main_file = _write(tmp_path / "main.drift", DIRECT_SRC)
	out_bin = tmp_path / "bin"
	env = {**os.environ, "PYTHONPATH": str(ROOT)}
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "-M", str(tmp_path), str(main_file), "-o", str(out_bin)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"
	assert run.stdout.splitlines() == ["  after val", "  drop outer_a", "result 5", "  after val", "  drop inner_e", "  drop outer_b", "result 7"]


def test_a_val_directly_in_the_body_has_its_own_id_type_and_slot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	main_file = _write(tmp_path / "main.drift", DIRECT_SRC)
	checks, lowered = _spy(monkeypatch)
	rc = driftc_main(["-M", str(tmp_path), str(main_file), "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc == 0, out
	for fn_name, inner_type in (("direct_val", "Int"), ("direct_droppable", "D")):
		mine = [(decl, typed) for name, decl, typed in checks if name == fn_name]
		assert mine, [name for name, _decl, _typed in checks]
		# Every check of the function (the driver makes more than one) agrees.
		for decl, typed in mine:
			assert decl is not None and list(decl) == ["e"]
			assert typed.param_bindings == [decl["e"]]
			lets = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HLet) and o.name == "e"]
			assert len(lets) == 1 and lets[0].binding_id is not None
			assert lets[0].binding_id != decl["e"], "the stage-1 map names the body's `val e` as the parameter"
			assert typed.binding_names[decl["e"]] == "e" and typed.binding_names[lets[0].binding_id] == "e"
		decl, typed = mine[-1]
		let_id = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HLet) and o.name == "e"][0].binding_id
		lower = lowered[fn_name]
		assert lower.params == ["e"]
		inner = lower.binding_locals[let_id]
		assert lower.binding_locals.get(decl["e"], "e") == "e" and inner != "e"
		assert lower.type_names["e"] == "D" and lower.type_names[inner] == inner_type
		assert inner in lower.stored and "e" not in lower.stored, (fn_name, lower.stored)


PKG_FN_MODULE = "acme.pkgfn"

# `f` is the first function of its module and declares nothing: its parameter has the module's lowest binding id.
PKG_FN_LIB = f"""
module {PKG_FN_MODULE};

export {{ f, g }};

pub fn f(e: Bool) nothrow -> Int {{
	assert(e);
	return try fa(7) catch e {{ 1 }};
}}

pub fn g(e: Bool, n: Int) nothrow -> Int {{
	assert(e);
	return (try fa(n) catch e {{ 10 }}) + (try fa(n + 9) catch e {{ 20 }});
}}

pub error Boom {{ code: Int }}

fn fa(i: Int) -> Int {{
	if i > 5 {{ throw Boom(code = i); }}
	return i;
}}
""".lstrip()

PKG_FN_CONSUMER = f"""
module main;

import {PKG_FN_MODULE} as lib;

pub fn main() nothrow -> Int {{
	return lib.f(true) + lib.g(true, 2) - 23;
}}
""".lstrip()


def _pkg_fn_argv(tmp_path: Path) -> tuple[list[str], list[str]]:
	src_root = tmp_path / "src"
	lib_file = _write(src_root.joinpath(*PKG_FN_MODULE.split(".")) / "lib.drift", PKG_FN_LIB)
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir(exist_ok=True)
	emit = [
		"-M", str(src_root), str(lib_file),
		"--package-id", PKG_FN_MODULE, "--package-version", "0.0.0", "--package-target", "test-target",
		"--source-content-id", "sha256:" + ("0" * 64),
		"--emit-package", str(pkgs / "lib.dmp"),
	]
	main_file = _write(tmp_path / "app" / "main.drift", PKG_FN_CONSUMER)
	consume = ["-M", str(tmp_path / "app"), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", f"{PKG_FN_MODULE}@0.0.0", str(main_file)]
	return emit, consume


def test_package_function_runs_with_an_asserted_parameter_and_a_catch_binder_of_its_name(tmp_path: Path) -> None:
	"""Full compile and run of a consumer whose package function reads its parameter only in an `assert` and has a
	catch binder of the same name."""
	emit_argv, consume_argv = _pkg_fn_argv(tmp_path)
	env = {**os.environ, "PYTHONPATH": str(ROOT)}
	emit = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *emit_argv], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert emit.returncode == 0, emit.stderr[-3000:]
	out_bin = tmp_path / "bin"
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *consume_argv, "-o", str(out_bin)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"


def test_package_function_parameter_id_is_not_given_to_a_catch_binder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	emit_argv, consume_argv = _pkg_fn_argv(tmp_path)
	assert driftc_main(emit_argv) == 0
	capsys.readouterr()
	checks, lowered = _spy(monkeypatch, PKG_FN_MODULE)
	rc = driftc_main([*consume_argv, "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc == 0, out
	for fn_name, param_count, arm_count in (("f", 1, 1), ("g", 2, 2)):
		mine = [(decl, typed) for name, decl, typed in checks if name == fn_name]
		assert mine, [name for name, _decl, _typed in checks]
		for decl, typed in mine:
			# The premise of this test: a body decoded from a package carries no declaration map.
			assert not decl, decl
			assert len(typed.param_bindings) == param_count and len(set(typed.param_bindings)) == param_count
			arms = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HTryExprArm) and o.binder == "e"]
			arm_ids = [arm.binder_id for arm in arms]
			assert len(arm_ids) == arm_count and all(i is not None for i in arm_ids) and len(set(arm_ids)) == arm_count, arm_ids
			assert not set(arm_ids) & set(typed.param_bindings), (fn_name, arm_ids, typed.param_bindings)
			# The parameter's id is the one its read in the `assert` carries.
			asserted = [o.binding_id for a in iter_hir_walk(typed.body) if isinstance(a, H.HAssert) for o in iter_hir_walk(a) if isinstance(o, H.HVar) and o.name == "e"]
			assert asserted == [typed.param_bindings[0]], (fn_name, asserted, typed.param_bindings)
		_decl, typed = mine[-1]
		arm_ids = [o.binder_id for o in iter_hir_walk(typed.body) if isinstance(o, H.HTryExprArm) and o.binder == "e"]
		lower = lowered[fn_name]
		assert lower.params[0] == "e" and lower.type_names["e"] == "Bool"
		assert "e" not in lower.stored, (fn_name, lower.stored)
		binder_slots = {lower.binding_locals[i] for i in arm_ids}
		assert len(binder_slots) == arm_count and "e" not in binder_slots
		assert {lower.type_names[slot] for slot in binder_slots} == {"Error"}


CAPTURE_LIB = f"""
module {MODULE_ID};

export {{ in_match, source_name }};

pub fn in_match(o: Optional<Int>) nothrow -> Int {{
	return match o {{ Some(var x) => {{ (| | captures(&x) => {{ x += 1; return 0; }})() }}, None => {{ 0 }} }};
}}

pub fn source_name() nothrow -> Int {{
	var __match_binder_1_e = 1;
	return (| | captures(&__match_binder_1_e) => {{ __match_binder_1_e += 1; return 0; }})();
}}
""".lstrip()


def test_shared_capture_error_spells_bindings_as_the_source_does(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The error comes before type checking when a package is emitted, and suggests a capture clause to write."""
	src_root = tmp_path / "src"
	lib_file = _write(src_root.joinpath(*MODULE_ID.split(".")) / "lib.drift", CAPTURE_LIB)
	rc = driftc_main([
		"-M", str(src_root), str(lib_file),
		"--package-id", MODULE_ID, "--package-version", "0.0.0", "--package-target", "test-target",
		"--source-content-id", "sha256:" + ("0" * 64),
		"--emit-package", str(tmp_path / "lib.dmp"), "--json",
	])
	out = capsys.readouterr().out
	assert rc != 0, out
	diags = json.loads(out)["diagnostics"]
	messages = [d["message"] for d in diags if d["severity"] == "error"]
	assert "capture 'x' is shared; capture &mut x to mutate" in messages, messages
	# A source binding that only looks like the old made-up form is shown as written.
	assert "capture '__match_binder_1_e' is shared; capture &mut __match_binder_1_e to mutate" in messages, messages
	# Neither a message nor a note carries the made-up name.
	texts = [d["message"] for d in diags] + [str(n) for d in diags for n in (d.get("notes") or [])]
	assert not [t for t in texts if "__match_binder_." in t], texts


PKG_CAP_MODULE = "acme.pkgcap"

# `f` is the first function of its module.  Its capture list is the only place that names the parameter: the lambda
# does not read what it captured.
PKG_CAP_LIB = f"""
module {PKG_CAP_MODULE};

export {{ f, h }};

pub fn f(e: Int) nothrow -> Int {{
	assert((| | captures(copy e) nothrow => {{ return true; }})());
	return try fa(7) catch e {{ 1 }};
}}

pub fn h(e: Int, n: Int) nothrow -> Int {{
	val r = (| | captures(copy n, copy e) nothrow => {{ return n + 1; }})();
	return (try fa(7) catch e {{ 1 }}) + r;
}}

pub error Boom {{ code: Int }}

fn fa(i: Int) -> Int {{
	if i > 5 {{ throw Boom(code = i); }}
	return i;
}}
""".lstrip()

PKG_CAP_CONSUMER = f"""
module main;

import {PKG_CAP_MODULE} as lib;

pub fn main() nothrow -> Int {{
	return lib.f(42) + lib.h(5, 41) - 44;
}}
""".lstrip()


def _pkg_cap_argv(tmp_path: Path) -> tuple[list[str], list[str]]:
	src_root = tmp_path / "src"
	lib_file = _write(src_root.joinpath(*PKG_CAP_MODULE.split(".")) / "lib.drift", PKG_CAP_LIB)
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir(exist_ok=True)
	emit = [
		"-M", str(src_root), str(lib_file),
		"--package-id", PKG_CAP_MODULE, "--package-version", "0.0.0", "--package-target", "test-target",
		"--source-content-id", "sha256:" + ("0" * 64),
		"--emit-package", str(pkgs / "lib.dmp"),
	]
	main_file = _write(tmp_path / "app" / "main.drift", PKG_CAP_CONSUMER)
	consume = ["-M", str(tmp_path / "app"), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", f"{PKG_CAP_MODULE}@0.0.0", str(main_file)]
	return emit, consume


def test_package_function_runs_with_a_parameter_named_only_in_a_capture_list(tmp_path: Path) -> None:
	"""Full compile and run of a consumer whose package function names its parameter only in `captures(copy e)` and
	has a catch binder of the same name."""
	emit_argv, consume_argv = _pkg_cap_argv(tmp_path)
	env = {**os.environ, "PYTHONPATH": str(ROOT)}
	emit = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *emit_argv], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert emit.returncode == 0, emit.stderr[-3000:]
	out_bin = tmp_path / "bin"
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *consume_argv, "-o", str(out_bin)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"


def test_package_function_capture_list_names_the_parameter_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	emit_argv, consume_argv = _pkg_cap_argv(tmp_path)
	assert driftc_main(emit_argv) == 0
	capsys.readouterr()
	checks, lowered = _spy(monkeypatch, PKG_CAP_MODULE)
	rc = driftc_main([*consume_argv, "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc == 0, out
	for fn_name, param_names in (("f", ["e"]), ("h", ["e", "n"])):
		mine = [(decl, typed) for name, decl, typed in checks if name == fn_name]
		assert mine, [name for name, _decl, _typed in checks]
		for decl, typed in mine:
			# The premise of this test: a body decoded from a package carries no declaration map.
			assert not decl, decl
			assert [typed.binding_names[i] for i in typed.param_bindings] == param_names
			by_name = dict(zip(param_names, typed.param_bindings))
			# No `HVar` reads `e`; its capture entry carries the parameter's id.
			assert not [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HVar) and o.name == "e"]
			captured = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HExplicitCapture)]
			assert sorted(c.name for c in captured) == param_names
			for cap in captured:
				assert cap.binding_id == by_name[cap.name], (fn_name, cap.name, cap.binding_id, by_name)
			arm_ids = [o.binder_id for o in iter_hir_walk(typed.body) if isinstance(o, H.HTryExprArm) and o.binder == "e"]
			assert len(arm_ids) == 1 and arm_ids[0] is not None
			assert arm_ids[0] not in typed.param_bindings, (fn_name, arm_ids, typed.param_bindings)
		_decl, typed = mine[-1]
		(arm_id,) = [o.binder_id for o in iter_hir_walk(typed.body) if isinstance(o, H.HTryExprArm) and o.binder == "e"]
		lower = lowered[fn_name]
		assert lower.params == param_names and lower.type_names["e"] == "Int"
		# The lambda's environment is built from the parameter's own slot, not from a stand-in for an unnamed id.
		assert "e" in lower.loaded, (fn_name, sorted(lower.loaded))
		assert not [name for name in (*lower.type_names, *lower.loaded) if name.startswith("__b")], (fn_name, sorted(lower.type_names), sorted(lower.loaded))
		assert "e" not in lower.stored, (fn_name, lower.stored)
		binder_slot = lower.binding_locals[arm_id]
		assert binder_slot != "e" and lower.type_names[binder_slot] == "Error"


# One function for each checker error that can name a `match` arm binder, and two with a source name that only
# looks like a compiler-made one.
CHECKER_NAMES_SRC = """

pub struct D { pub name: String }

fn double(x: Int) -> Int { return x * 2; }

fn share_copy(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { share x }, None => { 0 } };
}

fn share_move(o: Optional<D>) nothrow -> Int {
	return match o { Some(x) => { val y = share x; 1 }, None => { 0 } };
}

fn arity(maybe: Optional<Fn(Int) -> Int>) nothrow -> Int {
	return match maybe { Some(f) => { try f() catch { -1 } }, None => { -2 } };
}

fn call_nonfn(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { x() }, None => { 0 } };
}

fn field(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { x.foo }, None => { 0 } };
}

fn assign(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { x = 5; x }, None => { 0 } };
}

fn method(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { x.bar() }, None => { 0 } };
}

fn mutborrow(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { val r = &mut x; 1 }, None => { 0 } };
}

fn kwargs(maybe: Optional<Fn(Int) -> Int>) nothrow -> Int {
	return match maybe { Some(f) => { try f(a = 1) catch { -1 } }, None => { -2 } };
}

fn typeargs(maybe: Optional<Fn(Int) -> Int>) nothrow -> Int {
	return match maybe { Some(f) => { try f<Int>(1) catch { -1 } }, None => { -2 } };
}

fn augassign(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { x += 5; x }, None => { 0 } };
}

fn source_share() nothrow -> Int {
	val __match_binder_1_e = 1;
	return share __match_binder_1_e;
}

fn source_arity(__match_binder_1_f: Fn(Int) -> Int) nothrow -> Int {
	return try __match_binder_1_f() catch { -1 };
}

fn bump(r: &mut Int) nothrow -> Int { *r = *r + 1; return *r; }

fn autoborrow(o: Optional<Int>) nothrow -> Int {
	return match o { Some(x) => { bump(x) }, None => { 0 } };
}

pub fn main() nothrow -> Int { return 0; }
""".lstrip()


def test_checker_errors_spell_bindings_as_the_source_does(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	main_file = _write(tmp_path / "main.drift", "module main;\n" + CHECKER_NAMES_SRC)
	rc = driftc_main(["-M", str(tmp_path), str(main_file), "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc != 0, out
	diags = json.loads(out)["diagnostics"]
	messages = [d["message"] for d in diags if d["severity"] == "error"]
	# The hints of a `share` expression are text to write.
	assert [m for m in messages if m.startswith("E-SHARE-EXPR-NOT-SHARE: type 'Int'") and "use `copy x`." in m], messages
	assert [m for m in messages if m.startswith("E-SHARE-EXPR-NOT-SHARE: type 'D'") and "use `move x`." in m], messages
	assert "no matching overload for function 'f' with args []" in messages, messages
	assert "cannot auto-borrow 'x' as &mut: 'x' is an immutable binding; declare it with `var`" in messages, messages
	# A source binding that only looks like the old made-up form is shown as written.
	assert [m for m in messages if m.startswith("E-SHARE-EXPR-NOT-SHARE: type 'Int'") and "use `copy __match_binder_1_e`." in m], messages
	assert "no matching overload for function '__match_binder_1_f' with args []" in messages, messages
	# Most functions of the source report something, and neither a message nor a note carries the made-up name.
	assert len({d["line"] for d in diags}) >= 12, sorted({d["line"] for d in diags})
	texts = [d["message"] for d in diags] + [str(n) for d in diags for n in (d.get("notes") or [])]
	assert not [t for t in texts if "__match_binder_." in t], texts


def _record_check_inputs(monkeypatch: pytest.MonkeyPatch, module: str) -> dict[str, list[dict]]:
	"""For every type check of a function of `module`: the ids its body carries BEFORE the check (the checker can
	renumber a declaration), by function name."""
	inputs: dict[str, list[dict]] = {}
	orig_check = TypeChecker.check_function

	def spy_check(self, fn_id, body, *args, **kwargs):
		if getattr(fn_id, "module", None) == module:
			inputs.setdefault(fn_id.name, []).append({
				"lets": {o.name: o.binding_id for o in iter_hir_walk(body) if isinstance(o, H.HLet)},
				"captures": {o.name: o.binding_id for o in iter_hir_walk(body) if isinstance(o, H.HExplicitCapture)},
			})
		return orig_check(self, fn_id, body, *args, **kwargs)

	monkeypatch.setattr(TypeChecker, "check_function", spy_check)
	return inputs


PKG_TMP_MODULE = "acme.pkgtmp"

# As `PKG_CAP_LIB`'s `f`, with an argument that normalization gives a temporary: the body has no other local.
PKG_TMP_LIB = f"""
module {PKG_TMP_MODULE};

export {{ f }};

pub fn f(e: Int) nothrow -> Int {{
	assert((| | captures(copy e) nothrow => {{ return true; }})());
	return try fa(*(&(3 + 4))) catch e {{ 1 }};
}}

pub error Boom {{ code: Int }}

fn fa(i: Int) -> Int {{
	if i > 5 {{ throw Boom(code = i); }}
	return i;
}}
""".lstrip()

PKG_TMP_CONSUMER = f"""
module main;

import {PKG_TMP_MODULE} as lib;

pub fn main() nothrow -> Int {{
	return lib.f(42) - 1;
}}
""".lstrip()


def _pkg_tmp_argv(tmp_path: Path) -> tuple[list[str], list[str]]:
	src_root = tmp_path / "src"
	lib_file = _write(src_root.joinpath(*PKG_TMP_MODULE.split(".")) / "lib.drift", PKG_TMP_LIB)
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir(exist_ok=True)
	emit = [
		"-M", str(src_root), str(lib_file),
		"--package-id", PKG_TMP_MODULE, "--package-version", "0.0.0", "--package-target", "test-target",
		"--source-content-id", "sha256:" + ("0" * 64),
		"--emit-package", str(pkgs / "lib.dmp"),
	]
	main_file = _write(tmp_path / "app" / "main.drift", PKG_TMP_CONSUMER)
	consume = ["-M", str(tmp_path / "app"), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", f"{PKG_TMP_MODULE}@0.0.0", str(main_file)]
	return emit, consume


def test_package_function_runs_with_a_normalization_temporary_next_to_a_captured_parameter(tmp_path: Path) -> None:
	"""Full compile and run of a consumer of the package."""
	emit_argv, consume_argv = _pkg_tmp_argv(tmp_path)
	env = {**os.environ, "PYTHONPATH": str(ROOT)}
	emit = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *emit_argv], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert emit.returncode == 0, emit.stderr[-3000:]
	out_bin = tmp_path / "bin"
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *consume_argv, "-o", str(out_bin)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"


def test_package_body_gives_a_normalization_temporary_an_id_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	emit_argv, consume_argv = _pkg_tmp_argv(tmp_path)
	assert driftc_main(emit_argv) == 0
	capsys.readouterr()
	checks, lowered = _spy(monkeypatch, PKG_TMP_MODULE)
	inputs = _record_check_inputs(monkeypatch, PKG_TMP_MODULE)
	rc = driftc_main([*consume_argv, "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc == 0, out
	# The body as it came out of the package, before any check: the temporary's id is not the captured one.
	assert inputs.get("f"), sorted(inputs)
	for before in inputs["f"]:
		temps = {name: bid for name, bid in before["lets"].items() if name.startswith("__tmp_borrow")}
		assert len(temps) == 1 and all(bid is not None for bid in temps.values()), before
		assert before["captures"].get("e") is not None, before
		assert before["captures"]["e"] not in temps.values(), before
	mine = [(decl, typed) for name, decl, typed in checks if name == "f"]
	assert mine
	for decl, typed in mine:
		assert not decl, decl
		assert [typed.binding_names[i] for i in typed.param_bindings] == ["e"]
		(cap,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HExplicitCapture)]
		assert cap.binding_id == typed.param_bindings[0], (cap.binding_id, typed.param_bindings)
		(temp,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HLet) and o.name.startswith("__tmp_borrow")]
		(arm,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HTryExprArm) and o.binder == "e"]
		assert len({typed.param_bindings[0], temp.binding_id, arm.binder_id}) == 3, (typed.param_bindings, temp.binding_id, arm.binder_id)
	_decl, typed = mine[-1]
	(temp,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HLet) and o.name.startswith("__tmp_borrow")]
	lower = lowered["f"]
	assert lower.params == ["e"] and lower.type_names["e"] == "Int"
	# The environment is loaded from the parameter's slot; the temporary has a slot of its own.
	assert "e" in lower.loaded and "e" not in lower.stored, (sorted(lower.loaded), sorted(lower.stored))
	assert lower.binding_locals[temp.binding_id] != "e"
	assert not [name for name in (*lower.type_names, *lower.loaded) if name.startswith("__b")], (sorted(lower.type_names), sorted(lower.loaded))


CAPTURE_IN_CATCH_HEADER = """
module main;

pub error Boom { code: Int }

fn fa(i: Int) -> Int {
	if i > 5 { throw Boom(code = i); }
	return i;
}
""".lstrip()

# The lambda stands inside the arm in the first two functions, and before the `try` in the third.
CAPTURE_IN_CATCH_SRC = CAPTURE_IN_CATCH_HEADER + """
fn in_stmt_catch(e: Int) nothrow -> Int {
	var r = 0;
	try { r = fa(7); }
	catch e { r = (| | captures(move e) nothrow => { return 5; })(); }
	return r + e;
}

fn in_expr_catch(e: Int) nothrow -> Int {
	return (try fa(7) catch e { (| | captures(move e) nothrow => { return 6; })() }) + e;
}

fn before_catch(e: Int) nothrow -> Int {
	val a = (| | captures(copy e) nothrow => { return e; })();
	return a + (try fa(7) catch e { 1 });
}

pub fn main() nothrow -> Int { return in_stmt_catch(100) + in_expr_catch(200) + before_catch(30) - 342; }
"""

# The caught `Error` is what `e` names in the arm: it cannot be copied, and it is not the `Int` to return.
CAPTURE_IN_CATCH_REJECTED_SRC = CAPTURE_IN_CATCH_HEADER + """
fn stmt_form(e: Int) nothrow -> Int {
	var r = 0;
	try { r = fa(7); }
	catch e { r = (| | captures(copy e) nothrow => { return e; })(); }
	return r;
}

fn expr_form(e: Int) nothrow -> Int {
	return try fa(7) catch e { (| | captures(copy e) nothrow => { return e; })() };
}

pub fn main() nothrow -> Int { return stmt_form(42) + expr_form(42); }
"""


def test_capture_in_a_catch_arm_runs_and_leaves_the_shadowed_parameter_alone(tmp_path: Path) -> None:
	"""Full compile and run: the parameter is still readable after an arm whose lambda moved `e` (the binder), and a
	lambda before the `try` captures the parameter."""
	main_file = _write(tmp_path / "main.drift", CAPTURE_IN_CATCH_SRC)
	out_bin = tmp_path / "bin"
	env = {**os.environ, "PYTHONPATH": str(ROOT)}
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "-M", str(tmp_path), str(main_file), "-o", str(out_bin)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"


def test_capture_in_a_catch_arm_names_the_binder_not_a_shadowed_parameter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	main_file = _write(tmp_path / "main.drift", CAPTURE_IN_CATCH_SRC)
	checks, lowered = _spy(monkeypatch)
	rc = driftc_main(["-M", str(tmp_path), str(main_file), "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc == 0, out
	for fn_name, arm_type, inside in (("in_stmt_catch", H.HCatchArm, True), ("in_expr_catch", H.HTryExprArm, True), ("before_catch", H.HTryExprArm, False)):
		mine = [(decl, typed) for name, decl, typed in checks if name == fn_name]
		assert mine, [name for name, _decl, _typed in checks]
		# The last check is the one lowering uses.  The driver checks a function more than once here, and the checks
		# share HIR nodes: an earlier check's arm does not keep the ids that a later check writes into the lambda.
		for decl, typed in mine[-1:]:
			(param_id,) = typed.param_bindings
			assert decl == {"e": param_id}
			(arm,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, arm_type) and o.binder == "e"]
			assert arm.binder_id is not None and arm.binder_id != param_id
			(cap,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HExplicitCapture)]
			# Inside the arm `e` is the binder; before the `try` it is the parameter.
			assert cap.binding_id == (arm.binder_id if inside else param_id), (fn_name, cap.binding_id, arm.binder_id, param_id)
			if not inside:
				(lam,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HLambda)]
				reads = [o.binding_id for o in iter_hir_walk(lam) if isinstance(o, H.HVar) and o.name == "e"]
				assert reads == [param_id], (fn_name, reads)
		_decl, typed = mine[-1]
		(arm,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, arm_type) and o.binder == "e"]
		lower = lowered[fn_name]
		assert lower.params == ["e"] and lower.type_names["e"] == "Int"
		binder_slot = lower.binding_locals[arm.binder_id]
		assert binder_slot != "e" and lower.type_names[binder_slot] == "Error"
		# The parameter is never moved out, and never written.
		assert "e" not in lower.moved and "e" not in lower.stored, (fn_name, sorted(lower.moved), sorted(lower.stored))


def test_capture_in_a_catch_arm_cannot_use_the_binder_as_the_shadowed_int(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	main_file = _write(tmp_path / "main.drift", CAPTURE_IN_CATCH_REJECTED_SRC)
	rc = driftc_main(["-M", str(tmp_path), str(main_file), "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	out = capsys.readouterr().out
	assert rc != 0, out
	diags = [d for d in json.loads(out)["diagnostics"] if d["severity"] == "error"]
	not_copy = sorted(d["line"] for d in diags if d["message"] == "cannot copy 'e': type 'Error' is not Copy (use move e)")
	# One for the statement form (line 13) and one for the expression form (line 18).
	assert not_copy == [13, 18], [(d["line"], d["message"]) for d in diags]


# A lambda that BORROWS what it captures: the catch binder in both forms (under a parameter of its name), an `Error`
# held in an ordinary local, and a heap `String`.  The lambda holds an address; the owner stays where it was.
REF_CAPTURE_SRC = CAPTURE_IN_CATCH_HEADER + """
fn mk(n: Int) nothrow -> String {
	var s = "abcdefghijklmnopqrstuvwxyz-abcdefghijklmnopqrstuvwxyz";
	var i = 0;
	while i < n { s = s + "x"; i = i + 1; }
	return s;
}

fn stmt_ref(e: Int) nothrow -> Int {
	var r = 0;
	try { r = fa(7); }
	catch e { r = (| | captures(&e) nothrow => { return 5; })(); r = r + (| | captures(&e) nothrow => { return 10; })(); }
	return r + e;
}

fn expr_ref(e: Int) nothrow -> Int {
	return (try fa(7) catch e { (| | captures(&e) nothrow => { return 6; })() }) + e;
}

fn local_ref(p: Int) nothrow -> Int {
	var r = 0;
	try { r = fa(7); }
	catch e { val x = move e; r = (| | captures(&x) nothrow => { return 7; })(); }
	return r + p;
}

fn string_ref(n: Int) nothrow -> Int {
	val s = mk(n);
	val a = (| | captures(&s) nothrow => { return 8; })();
	val b = (| | captures(&s) nothrow => { return 9; })();
	return a + b;
}

pub fn main() nothrow -> Int { return stmt_ref(100) + expr_ref(200) + local_ref(300) + string_ref(3) - 645; }
"""


def test_reference_capture_of_a_catch_binder_runs_in_both_forms(tmp_path: Path) -> None:
	"""Full compile and run.  Each lambda returns its constant, the arm's error is released by the arm (the second
	borrow in `stmt_ref` follows the first lambda's return), and the shadowed parameter is read after the arm."""
	main_file = _write(tmp_path / "main.drift", REF_CAPTURE_SRC)
	out_bin = tmp_path / "bin"
	env = {**os.environ, "PYTHONPATH": str(ROOT)}
	cp = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "-M", str(tmp_path), str(main_file), "-o", str(out_bin)], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert cp.returncode == 0, f"stdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"


def _ir_functions(ir_text: str) -> list[str]:
	"""The `define ... { ... }` blocks of an LLVM module, as text."""
	out: list[str] = []
	cur: list[str] | None = None
	for line in ir_text.splitlines():
		if line.startswith("define "):
			cur = [line]
		elif cur is not None:
			cur.append(line)
			if line == "}":
				out.append("\n".join(cur))
				cur = None
	return out


def test_reference_capture_borrows_and_the_enclosing_function_keeps_ownership(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	main_file = _write(tmp_path / "main.drift", REF_CAPTURE_SRC)
	checks, lowered = _spy(monkeypatch)
	prologues: dict[str, tuple[list[str], list[str], list[str]]] = {}
	orig_prologue = HIRToMIR._emit_lambda_capture_prologue

	def spy_prologue(self):
		first = self._lambda_capture_slots is not None and not getattr(self, "_lambda_capture_prologue_done", False)
		result = orig_prologue(self)
		if first:
			table = self._type_table
			names = [self._canonical_local(int(key.root_local), self._binding_names.get(int(key.root_local), "?")) for key in self._lambda_capture_slots]

			def spell(ty) -> str:
				td = table.get(ty)
				return f"&{table.get(td.param_types[0]).name}" if td.kind.name == "REF" else td.name
			prologues[self.b.func.name] = ([spell(ty) for ty in self._lambda_env_field_types], [spell(self._local_types[n]) for n in names], [n for scope in self._scope_stack for n in scope])
		return result

	monkeypatch.setattr(HIRToMIR, "_emit_lambda_capture_prologue", spy_prologue)
	ir_path = tmp_path / "out.ll"
	rc = driftc_main(["-M", str(tmp_path), str(main_file), "--emit-ir", str(ir_path), "--json"])
	out = capsys.readouterr().out
	assert rc == 0, out
	# The capture in a catch arm names the arm's binder, not the parameter `e`.
	for fn_name, arm_type in (("stmt_ref", H.HCatchArm), ("expr_ref", H.HTryExprArm)):
		_decl, typed = [(decl, typed) for name, decl, typed in checks if name == fn_name][-1]
		(param_id,) = typed.param_bindings
		(arm,) = [o for o in iter_hir_walk(typed.body) if isinstance(o, arm_type) and o.binder == "e"]
		caps = [o for o in iter_hir_walk(typed.body) if isinstance(o, H.HExplicitCapture)]
		assert caps and all(cap.binding_id == arm.binder_id != param_id for cap in caps), (fn_name, [cap.binding_id for cap in caps], arm.binder_id, param_id)
		lower = lowered[fn_name]
		assert lower.type_names["e"] == "Int" and lower.type_names[lower.binding_locals[arm.binder_id]] == "Error"
		assert "e" not in lower.stored and "e" not in lower.moved
	# In every lambda the environment field and the body local are references, typed so when the prologue runs, and
	# the prologue registers nothing for destruction.
	expected = {"__lambda_stmt_ref_0_0": "&Error", "__lambda_stmt_ref_0_1": "&Error", "__lambda_expr_ref_0_0": "&Error", "__lambda_local_ref_0_0": "&Error", "__lambda_string_ref_0_0": "&String", "__lambda_string_ref_0_1": "&String"}
	assert {name: seen for name, seen in prologues.items() if name in expected} == {name: ([ty], [ty], []) for name, ty in expected.items()}
	# The emitted code: no lambda retains, releases or drops anything; the function around it releases the error.
	functions = _ir_functions(ir_path.read_text())
	for name in expected:
		(body,) = [f for f in functions if f.startswith("define ") and f"@{name}(" in f.splitlines()[0]]
		assert not [line for line in body.splitlines() if "release" in line or "retain" in line or "drop" in line], body
		(caller,) = [f for f in functions if f"call i64 @{name}(" in f]
		assert ("drift_error_release" if expected[name] == "&Error" else "drift_string_release") in caller, caller[:3000]
