# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A ConstShare value is accepted wherever a value must be Copy, and duplicated with `const_share()` (spec §4.3).

A bare `ConstArc` (or a struct that derives ConstShare) in an array or map literal crashed the compiler: the type checker
accepted the read but no `const_share()` call was put in its place.  `[move c]`, `xs[0]`, `copy c`, `w.cfg` and `*r` were
rejected.  `Arc<T>` and types with a destructor stay rejected in all of these places.

The e2e cases are the compile-and-run companions (Checker / Lowering Rule 3).  Every `Res` in them prints when it is
destroyed, so their expected output pins that the source stays usable and that each value is destroyed once, when its last
owner goes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.node_ids import iter_hir_walk
from lang.driftc.type_checker import TypeChecker
from lang.tests.driver import test_const_share_phase5_implicit_duplication_package as pkg

ROOT = Path(__file__).resolve().parents[3]
E2E = ROOT / "lang" / "tests" / "codegen" / "e2e"

_PRE = """module main;
import std.core as core;
pub struct CS { pub data: core.ConstArc<Int>, pub n: Int }
pub struct Res { pub n: Int }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { } }
pub struct Holder { pub res: Res, pub shared: core.Arc<Int> }
pub struct Empty { }
pub struct EmptyBox<T> { pub e: Empty }
fn cs() nothrow -> CS { return CS(data = core.const_arc(5), n = 1); }
"""


def _errors(tmp_path: Path, capsys: pytest.CaptureFixture[str], functions: list[str]) -> list[dict]:
	src = tmp_path / "main.drift"
	src.write_text(_PRE + "\n".join(functions) + "\npub fn main() nothrow -> Int { return 0; }\n", encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	out = capsys.readouterr().out
	errors = [d for d in (json.loads(out) if out.strip() else {}).get("diagnostics", []) if d["severity"] == "error"]
	assert (rc != 0) == bool(errors), (rc, errors)
	return errors


@pytest.mark.parametrize("body", [
	"val c = core.const_arc(5); val xs = [c]; return *c.get();",
	"val v = cs(); val xs = [v, v]; return v.n;",
	"val c = core.const_arc(5); val m = { \"a\": c }; return *c.get();",
], ids=["array_const_arc", "array_struct", "map_value"])
def test_bare_const_share_name_in_a_literal_compiles(tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str) -> None:
	"""The crash: `implicit ConstShare wrap discipline violated`."""
	assert _errors(tmp_path, capsys, [f"fn f() nothrow -> Int {{ {body} }}"]) == []


def test_every_duplicate_is_a_resolved_const_share_call_in_hir(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	"""Checker / Lowering Rule 1: the duplicates are calls in the HIR, not a decision that only the type checker knows."""
	checked: dict[str, object] = {}
	original = TypeChecker.check_function

	def _record(self, fn_id, *args, **kwargs):
		result = original(self, fn_id, *args, **kwargs)
		checked[fn_id.name] = result.typed_fn
		return result

	monkeypatch.setattr(TypeChecker, "check_function", _record)
	# name -> (body, number of duplicates)
	places = {
		"array_literal": ("val c = core.const_arc(5); val xs = [c, c, move c]; return xs.len;", 2),
		"nested_in_argument": ("val c = core.const_arc(5); return count([c, c]);", 2),
		"map_literal": ("val c = core.const_arc(5); val m = { \"a\": c, \"b\": c }; return *c.get();", 2),
		"index_read": ("val xs = [core.const_arc(5)]; val a = xs[0]; val ys = [xs[0]]; return xs.len;", 2),
		"copy_expr": ("val c = core.const_arc(5); val r = &c; val a = copy c; val b = copy r; return *(copy c).get();", 3),
		"field_read": ("val v = cs(); val r = &v; val a = v.data; val b = r.data; return v.n;", 2),
		"deref_read": ("val c = core.const_arc(5); val r = &c; val a = *r; val b: core.ConstArc<Int> = r; return *c.get();", 2),
		"receiver_through_reference": ("val xs = [cs()]; val r = &xs; val v = cs(); val q = &v; return r[0].consume() + q.consume() + v.n;", 2),
		"captured_array": ("val xs = [cs()]; return (| | nothrow => { val a = xs[0]; return a.n + xs[0].consume(); })();", 2),
		"no_duplicate": ("val c = core.const_arc(5); val xs = [move c]; val d = &xs[0]; return *xs[0].get();", 0),
	}
	functions = ["implement CS { pub fn consume(self: CS) nothrow -> Int { return self.n; } }", "fn count(xs: &Array<core.ConstArc<Int>>) nothrow -> Int { return xs.len; }"]
	functions += [f"fn {name}() nothrow -> Int {{ {body} }}" for name, (body, _n) in places.items()]
	assert _errors(tmp_path, capsys, functions) == []
	for name, (_body, expected) in places.items():
		typed = checked[name]
		nodes = list(iter_hir_walk(typed.body))
		duplicates = [n for n in nodes if isinstance(n, H.HMethodCall) and n.method_name == "const_share"]
		assert len(duplicates) == expected, name
		assert all(n.callsite_id in typed.call_info_by_callsite_id for n in duplicates), name
		assert not any(isinstance(n, H.HCopy) for n in nodes), name


def test_duplicates_keep_their_binding_and_their_conversion(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	"""The rewrite runs after the scopes of the body are closed: it must not resolve a name again, lose a conversion keyed by
	the node that it replaces, or miss a read inside an index whose element is projected."""
	checked: dict[str, object] = {}
	original = TypeChecker.check_function

	def _record(self, fn_id, *args, **kwargs):
		result = original(self, fn_id, *args, **kwargs)
		checked[fn_id.name] = result.typed_fn
		return result

	monkeypatch.setattr(TypeChecker, "check_function", _record)
	assert _errors(tmp_path, capsys, [
		"pub interface Named { fn id(self: &Self) nothrow -> Int; }",
		"implement Named for CS { pub fn id(self: &CS) nothrow -> Int { return self.n; } }",
		"fn pos(items: Array<CS>) nothrow -> Int { return items.len - 1; }",
		"fn shadow(c: core.ConstArc<Int>, d: Int, flag: Bool) nothrow -> Int { if flag { val c = core.const_arc(7); val xs = [c]; val y = copy c; val d = cs(); val z = [d]; return *xs[0].get(); } return *c.get(); }",
		"fn nested() nothrow -> Int { val a = cs(); val xs = [cs()]; return xs[pos([a])].n + a.n; }",
		"fn converted() nothrow -> Int { val v = cs(); val i: Named = copy v; val j: Named = v; return i.id() + j.id() + v.n; }",
		"fn discarded() nothrow -> Int { val xs = [cs()]; xs[0]; return xs[0].n; }",
	]) == []

	def _duplicates(name: str) -> list[H.HMethodCall]:
		return [n for n in iter_hir_walk(checked[name].body) if isinstance(n, H.HMethodCall) and n.method_name == "const_share"]

	def _root(expr: H.HExpr) -> H.HVar:
		while not isinstance(expr, H.HVar):
			expr = expr.base if isinstance(expr, H.HPlaceExpr) else expr.subject
		return expr

	shadow = checked["shadow"]
	inner = {n.name: n.binding_id for n in iter_hir_walk(shadow.body) if isinstance(n, H.HLet)}
	assert [(_root(n.receiver).name, _root(n.receiver).binding_id) for n in _duplicates("shadow")] == [("c", inner["c"]), ("c", inner["c"]), ("d", inner["d"])]
	literals = [n for n in iter_hir_walk(checked["nested"].body) if isinstance(n, H.HArrayLiteral)]
	assert sorted(getattr(n.elements[0], "method_name", None) or "" for n in literals) == ["", "const_share"]
	converted = checked["converted"]
	assert sorted(converted.iface_coercions) == sorted(n.node_id for n in _duplicates("converted")) and len(converted.iface_coercions) == 2
	assert len(_duplicates("discarded")) == 1


def test_arc_and_destructible_values_stay_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# (statement, the message that its line must report; None for the array literal, whose error has no location)
	rejected = [
		("val a = core.arc(1); val xs = [a];", "cannot copy 'a': type 'std.core.arc.Arc<Int>' is not Copy (use move a)"),
		("val r = Res(n = 1); val xs = [r];", "cannot copy 'r': type 'Res' is not Copy (use move r)"),
		("val a = core.arc(1); val xs = [move a];", None),
		("val r = Res(n = 1); val xs = [move r];", None),
		("val a = core.arc(1); val m = { \"a\": a };", "cannot copy 'a': type 'std.core.arc.Arc<Int>' is not Copy (use move a)"),
		("val a = core.arc(1); val b = copy a;", "cannot copy value of type 'std.core.arc.Arc<Int>': type is not Copy"),
		("val r = Res(n = 1); val b = copy r;", "cannot copy value of type 'Res': type is not Copy"),
		("val h = Holder(res = Res(n = 1), shared = core.arc(1)); val b = h.shared;", "cannot copy field 'h.shared'"),
		("val h = Holder(res = Res(n = 1), shared = core.arc(1)); val b = h.res;", "cannot copy field 'h.res'"),
		("val a = core.arc(1); val p = &a; val b = *p;", "cannot copy value of type 'std.core.arc.Arc<Int>' (use move <expr>)"),
	]
	errors = _errors(tmp_path, capsys, [f"fn f{i}() nothrow -> Int {{ {code} return 0; }}" for i, (code, _m) in enumerate(rejected)])
	first_line = _PRE.count("\n") + 1
	for i, (code, message) in enumerate(rejected):
		if message is not None:
			assert any(e["line"] == first_line + i and message in e["message"] for e in errors), (code, errors)
	# `[a]`, `[r]`, `[move a]` and `[move r]`: not Copy, and not "zero-sized" either.
	assert sum("array literals require Copy element type" in e["message"] for e in errors) == 4, errors
	assert not any(e["code"] == "E_ARRAY_ZST_UNSUPPORTED" for e in errors), errors


def test_index_read_of_arc_and_destructible_elements_stays_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	errors = _errors(tmp_path, capsys, [
		"fn f(xs: &Array<core.Arc<Int>>) nothrow -> Int { val a = xs[0]; return 0; }",
		"fn g(xs: &Array<Res>) nothrow -> Int { val r = xs[0]; return r.n; }",
		"fn h(xs: &Array<Res>) nothrow -> Int { xs[0]; return 0; }",
	])
	assert [e["message"] for e in errors] == ["cannot copy value of type 'Arc' (use move <expr>)", *["cannot copy value of type 'Res' (use move <expr>)"] * 2]


def test_consuming_a_destructible_receiver_through_a_reference_stays_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	errors = _errors(tmp_path, capsys, [
		"implement Res { pub fn consume(self: Res) nothrow -> Int { return self.n; } }",
		"fn f(xs: &Array<Res>) nothrow -> Int { return xs[0].consume(); }",
		"fn g(h: &Holder) nothrow -> Int { return h.res.consume(); }",
	])
	assert [e["code"] for e in errors] == ["E_CONSUME_THROUGH_BORROWED_PROJECTION"] * 2, errors


def test_copy_capture_of_arc_stays_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	errors = _errors(tmp_path, capsys, ["fn f() nothrow -> Int { val a = core.arc(1); val g = core.callback0(| | captures(copy a) nothrow => { return *a.get(); }); return g.call(); }"])
	assert any("cannot copy 'a': type is not Copy" in e["message"] for e in errors), errors


def test_only_structs_without_storage_are_zero_sized(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The instance of a generic struct keeps its fields outside of its type definition; every such instance counted as
	zero-sized.  The e2e case `constshare_copy_places` has the accepted literal of a generic Copy struct."""
	errors = _errors(tmp_path, capsys, [
		"fn f() nothrow -> Int { val xs = [Empty()]; return 0; }",
		"fn g() nothrow -> Int { val xs = [EmptyBox<type Int>(e = Empty())]; return 0; }",
		"fn h() nothrow -> Int { val xs = [core.const_arc(5)]; return xs.len; }",
	])
	assert [e["code"] for e in errors] == ["E_ARRAY_ZST_UNSUPPORTED"] * 2, errors


def _compile_and_run(tmp_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--allow-unsafe", "--stdlib-root", str(ROOT / "stdlib"), *args, "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	return subprocess.run([str(out_bin)], capture_output=True, text=True, errors="replace", timeout=sanitizer_timeout(30))


@pytest.mark.parametrize("case", ["constshare_copy_places", "constshare_by_value_reads", "literal_element_leaves_early"])
def test_each_owner_drops_once(tmp_path: Path, case: str) -> None:
	expected = json.loads((E2E / case / "expected.json").read_text(encoding="utf-8"))
	run = _compile_and_run(tmp_path, [str(E2E / case / "main.drift")])
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), run.stderr[-1500:]


_PACKAGE_CONSUMER = """module main;
import std.core as core;
import sharedlib as lib;
fn first(xs: &Array<lib.Holder>) nothrow -> lib.Holder { return xs[0]; }
pub fn main() nothrow -> Int {
	val a = lib.make_holder("hi" + "!");
	val xs = [a, a];
	val b = first(xs);
	val c = copy a;
	return xs.len + a.handle.get().byte_length() + b.handle.get().byte_length() + c.handle.get().byte_length() - 11;
}
"""


def test_const_share_struct_of_a_package(tmp_path: Path) -> None:
	"""The consumer proves ConstShare from the impl that the package carries."""
	lib_dir = tmp_path / "lib_src"
	lib_dir.mkdir()
	lib_src = lib_dir / "sharedlib.drift"
	lib_src.write_text(pkg.LIB_SOURCE, encoding="utf-8")
	pkg_root = tmp_path / "pkgs"
	trust = tmp_path / "trust.json"
	pkg._publish_signed_pkg(lib_dir, src_files=[lib_src], package_id="sharedlib", package_version="0.0.0", namespace_glob="sharedlib.*", dest_pkg_root=pkg_root, dest_trust_path=trust)
	src = tmp_path / "main.drift"
	src.write_text(_PACKAGE_CONSUMER, encoding="utf-8")
	run = _compile_and_run(tmp_path, ["--package-root", str(pkg_root), "--trust-store", str(trust), "--dep", "sharedlib@0.0.0", str(src)])
	assert run.returncode == 0, run.stderr[-1500:]
