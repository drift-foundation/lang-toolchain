# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""What the calling module imports decides neither whether a `pub` method may
be called nor whether a type meets a trait bound.

A `pub` method is accessible outside its module (spec 7.0.1), and a bound is a
fact about the type.  Both used to be answered from the caller's imports when a
module was compiled from source, but not when it came from a package, so the
source tree and a deployed toolchain disagreed about the same program.  Every
accepted program here is compiled and run in both builds.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]


def _write_sources(root: Path, files: dict[str, str]) -> list[Path]:
	paths = []
	for rel, text in files.items():
		path = root / rel
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text)
		paths.append(path)
	return paths


@pytest.fixture(params=["source", "package"])
def run_program(request: pytest.FixtureRequest, tmp_path: Path):
	"""Compile the files and run the program, with the stdlib as source or as a package; returns the exit status."""
	if request.param == "source":
		stdlib_args = ["--stdlib-root", str(stdlib_root())]
	else:
		pkg = request.getfixturevalue("stdlib_package")
		empty = tmp_path / "empty_stdlib"
		empty.mkdir()
		stdlib_args = ["--stdlib-root", str(empty), "--package-root", str(pkg.pkg_root), "--dep", f"std@{pkg.version}", "--trust-store", str(pkg.trust_path), "--dev-core-trust-store", str(pkg.trust_path)]

	def run(files: dict[str, str]) -> int:
		src = tmp_path / "src"
		paths = _write_sources(src, files)
		out = tmp_path / "prog"
		argv = [sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(src), *map(str, paths), *stdlib_args, "--target-word-bits", "64", "--entry", "main::main", "-o", str(out)]
		res = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300))
		assert res.returncode == 0, res.stderr
		return subprocess.run([str(out)], capture_output=True, text=True, timeout=sanitizer_timeout(10)).returncode

	return run


def _errors(tmp_path: Path, capsys: pytest.CaptureFixture[str], files: dict[str, str]) -> list[dict]:
	paths = _write_sources(tmp_path / "src", files)
	rc = driftc_main(["-M", str(tmp_path / "src"), *map(str, paths), "--stdlib-root", str(stdlib_root()), "--entry", "main::main", "--emit-ir", str(tmp_path / "out.ll"), "--json"])
	assert rc != 0
	return json.loads(capsys.readouterr().out)["diagnostics"]


JSON_HOLDER = """\
module app.a;
import std.json as json;
export { H, make };
pub struct H { pub n: json.JsonNode }
pub fn make() nothrow -> H { return H(n = json.JsonNode::Null()); }
"""


def test_pub_method_of_a_type_from_a_module_the_caller_does_not_import(run_program) -> None:
	assert run_program({
		"app/a.drift": JSON_HOLDER,
		"main.drift": """\
module main;
import app.a as a;
pub fn main() nothrow -> Int {
	val h = a.make();
	val c = h.n.clone_deep();
	val h2 = a.H(n = move c);
	if h2.n.is_null() { return 7; }
	return 1;
}
""",
	}) == 7


def test_pub_method_of_a_builtin_type_from_a_module_the_caller_does_not_import(run_program) -> None:
	# `byte_at` is implemented for String in std.text, which is part of the program through std.json.
	assert run_program({"main.drift": """\
module main;
import std.json as json;
pub fn main() nothrow -> Int {
	val s = "drift";
	return match s.byte_at(0) { Ok(b) => { 7 }, default => { 1 } };
}
"""}) == 7


TRAITS = """\
module app.traits;
export { Show };
pub trait Show { fn show(self: &Self) nothrow -> Int }
"""

TYPES = """\
module app.types;
import app.traits as traits;
export { Named, Widget };
pub interface Named { fn tag(self: &Self) nothrow -> Int; }
pub struct Widget { pub n: Int }
implement Named for Widget { pub fn tag(self: &Widget) nothrow -> Int { return self.n; } }
implement traits.Show for Widget { pub fn show(self: &Widget) nothrow -> Int { return self.n + 1; } }
"""


def test_interface_and_trait_methods_implemented_in_the_module_of_the_type(run_program) -> None:
	# The trait is in scope; its impl comes with the type, whose module is not imported.
	assert run_program({
		"app/traits.drift": TRAITS,
		"app/types.drift": TYPES,
		"app/api.drift": "module app.api;\nimport app.types as types;\nexport { make };\npub fn make() nothrow -> types.Widget { return types.Widget(n = 3); }\n",
		"main.drift": """\
module main;
import app.api as api;
import app.traits as traits;
use trait traits.Show;
pub fn main() nothrow -> Int {
	val w = api.make();
	return w.tag() + w.show();
}
""",
	}) == 7


NEED_LIB = """\
module lib;
import std.core as core;
export { Item, need };
pub struct Item { pub n: Int }
implement core.Copy for Item {}
pub fn need<T>(x: &T) nothrow -> Int require T is core.Copy { return 7; }
"""


@pytest.mark.parametrize("call", ["lib.need<type Int>(n)", "lib.need(n)"])
def test_bound_on_a_trait_from_a_module_the_caller_does_not_import(run_program, call: str) -> None:
	assert run_program({
		"lib.drift": NEED_LIB,
		"main.drift": f"module main;\nimport lib;\npub fn main() nothrow -> Int {{ val n = 1; return {call}; }}\n",
	}) == 7


def test_bound_met_by_an_impl_in_a_module_the_caller_does_not_import(run_program) -> None:
	assert run_program({
		"lib.drift": NEED_LIB,
		"api.drift": "module api;\nimport lib;\nexport { make };\npub fn make() nothrow -> lib.Item { return lib.Item(n = 1); }\n",
		"check.drift": "module check;\nimport std.core as core;\nexport { need2 };\npub fn need2<T>(x: &T) nothrow -> Int require T is core.Copy { return 7; }\n",
		"main.drift": "module main;\nimport api;\nimport check;\npub fn main() nothrow -> Int { val i = api.make(); return check.need2(i); }\n",
	}) == 7


def test_bound_met_by_an_impl_that_only_the_declaring_module_imports(run_program) -> None:
	assert run_program({
		"traits.drift": "module traits;\nexport { Show };\npub trait Show { fn show(self: &Self) nothrow -> Int }\n",
		"types.drift": "module types;\nexport { Item };\npub struct Item { pub n: Int }\n",
		"impls.drift": "module impls;\nimport traits;\nimport types;\nimplement traits.Show for types.Item { pub fn show(self: &types.Item) nothrow -> Int { return self.n; } }\n",
		"check.drift": "module check;\nimport traits;\nimport impls;\nexport { need };\npub fn need<T>(x: &T) nothrow -> Int require T is traits.Show { return 7; }\n",
		"main.drift": "module main;\nimport check;\nimport types;\npub fn main() nothrow -> Int { val i = types.Item(n = 1); return check.need(i); }\n",
	}) == 7


def test_unmet_bound_is_one_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	diags = _errors(tmp_path, capsys, {
		"lib.drift": NEED_LIB,
		"main.drift": "module main;\nimport lib;\nstruct N { a: Int }\npub fn main() nothrow -> Int {\n\tval n = N(a = 1);\n\treturn lib.need<type N>(n);\n}\n",
	})
	assert [d["code"] for d in diags] == ["E_REQUIREMENT_NOT_SATISFIED"], diags


PRIVATE_METHOD_LIB = """\
module lib;
export { Box, H, make };
pub struct Box { pub n: Int }
pub struct H { pub n: Int, pub o: Int }
implement Box { fn hidden(self: &Box) nothrow -> Int { return self.n; } }
pub fn make() nothrow -> Box { return Box(n = 1); }
"""


@pytest.mark.parametrize("import_core", [False, True])
def test_private_method_stays_private(tmp_path: Path, capsys: pytest.CaptureFixture[str], import_core: bool) -> None:
	extra = "import std.core as core;\n" if import_core else ""
	diags = _errors(tmp_path, capsys, {
		"lib.drift": PRIVATE_METHOD_LIB,
		"main.drift": f"module main;\nimport lib;\n{extra}pub fn main() nothrow -> Int {{ val b = lib.make(); return b.hidden(); }}\n",
	})
	assert len(diags) == 1, diags
	assert "method 'hidden' exists but is not visible here" in diags[0]["message"]


PRIVATE_TYPE_LIB = """\
module lib;
export { Factory, Named, Show, Conv, Shown };
pub interface Named { fn tag(self: &Self) nothrow -> Int; }
pub trait Show { fn show(self: &Self) nothrow -> Int }
pub trait Conv<T> { fn conv(self: &Self) nothrow -> T }
%s struct Hidden { pub n: Int }
implement Hidden { pub fn read(self: &Hidden) nothrow -> Int { return self.n; } }
implement Named for Hidden { pub fn tag(self: &Hidden) nothrow -> Int { return self.n; } }
implement Show for Hidden { pub fn show(self: &Hidden) nothrow -> Int { return self.n; } }
implement Conv<Int> for Hidden { pub fn conv(self: &Hidden) nothrow -> Int { return self.n; } }
pub struct Shown { pub n: Int }
implement Show for Shown { pub fn show(self: &Shown) nothrow -> Int { return self.n; } }
pub struct Factory { pub n: Int }
implement Factory {
	pub fn shown(self: &Factory) nothrow -> Shown { return Shown(n = self.n); }
	pub fn produce(self: &Factory) nothrow -> Hidden { return Hidden(n = self.n); }
	pub fn read(self: &Factory) nothrow -> Int { val h = self.produce(); return h.read() + h.tag(); }
}
"""

PRIVATE_TYPE_API = """\
module api;
import lib;
export { make };
pub fn make() nothrow -> lib.Factory { return lib.Factory(n = 3); }
"""


@pytest.mark.parametrize("marker", ["", "pub"], ids=["not pub", "not exported"])
@pytest.mark.parametrize("call, import_lib", [
	("x.read()", False), ("x.read()", True), ("x.tag()", False), ("x.tag()", True), ("x.show()", True),
	("lib.Show::show(&x)", True), ("lib.Conv<Int>::conv(&x)", True),
])
def test_pub_method_of_a_private_type_is_not_visible(tmp_path: Path, capsys: pytest.CaptureFixture[str], call: str, marker: str, import_lib: bool) -> None:
	# The caller never names the private type: it gets the value from a `pub` method.
	imports = "import lib;\nuse trait lib.Show;\n" if import_lib else ""
	diags = _errors(tmp_path, capsys, {
		"lib.drift": PRIVATE_TYPE_LIB % marker,
		"api.drift": PRIVATE_TYPE_API,
		"main.drift": f"module main;\nimport api;\n{imports}pub fn main() nothrow -> Int {{ val f = api.make(); val x = f.produce(); return {call}; }}\n",
	})
	assert len(diags) == 1, diags
	assert "exists but is not visible here" in diags[0]["message"]
	assert "type 'Hidden' is private to module 'lib'" in diags[0]["notes"]


def test_private_type_of_a_package_is_not_visible_either(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	lib = _write_sources(tmp_path / "lib", {"lib.drift": PRIVATE_TYPE_LIB % "", "api.drift": PRIVATE_TYPE_API})
	assert driftc_main(["--stdlib-root", str(stdlib_root()), "--target-word-bits", "64", "-M", str(tmp_path / "lib"), *map(str, lib), "--emit-package", str(tmp_path / "lib.dmp"), "--package-id", "lib", "--package-version", "0.1.0", "--package-target", "test-target"]) == 0
	capsys.readouterr()
	def compile_main(result: str) -> tuple[int, list[dict]]:
		[main] = _write_sources(tmp_path / "src", {"main.drift": f"module main;\nimport api;\npub fn main() nothrow -> Int {{ val f = api.make(); val x = f.produce(); return {result}; }}\n"})
		rc = driftc_main(["--stdlib-root", str(stdlib_root()), "--target-word-bits", "64", "-M", str(tmp_path / "src"), str(main), "--package-root", str(tmp_path), "--dep", "lib@0.1.0", "--allow-unsigned-from", str(tmp_path), "--entry", "main::main", "--emit-ir", str(tmp_path / "out.ll"), "--json"])
		return rc, json.loads(capsys.readouterr().out)["diagnostics"]

	assert compile_main("f.read()") == (0, [])
	rc, diags = compile_main("x.read()")
	assert rc != 0 and len(diags) == 1, diags
	assert "method 'read' exists but is not visible here" in diags[0]["message"]
	assert "type 'Hidden' is private to module 'lib'" in diags[0]["notes"]


def test_private_type_is_usable_in_its_module_and_through_a_generic_of_another(run_program) -> None:
	assert run_program({
		"lib.drift": PRIVATE_TYPE_LIB % "",
		"api.drift": PRIVATE_TYPE_API,
		"gen.drift": "module gen;\nimport lib;\nuse trait lib.Show;\nexport { show_it };\npub fn show_it<T>(x: &T) nothrow -> Int require T is lib.Show { return x.show(); }\n",
		"main.drift": """\
module main;
import api;
import gen;
import lib;
struct Mine { n: Int }
implement lib.Show for Mine { pub fn show(self: &Mine) nothrow -> Int { return self.n; } }
pub fn main() nothrow -> Int { val f = api.make(); val m = Mine(n = 1); return f.read() + gen.show_it(m); }
""",
	}) == 7


def test_qualified_trait_call_on_an_exported_type_needs_no_use_trait(run_program) -> None:
	# The caller names neither the type nor a `use trait`; the generic is instantiated with a type private to the caller.
	assert run_program({
		"lib.drift": PRIVATE_TYPE_LIB % "",
		"api.drift": PRIVATE_TYPE_API,
		"gen.drift": "module gen;\nimport lib;\nexport { show_it };\npub fn show_it<T>(x: &T) nothrow -> Int require T is lib.Show { return lib.Show::show(x); }\n",
		"main.drift": """\
module main;
import api;
import gen;
import lib;
struct Mine { n: Int }
implement lib.Show for Mine { pub fn show(self: &Mine) nothrow -> Int { return self.n; } }
pub fn main() nothrow -> Int { val f = api.make(); val x = f.shown(); val m = Mine(n = 4); return lib.Show::show(&x) + gen.show_it(m); }
""",
	}) == 7


# What uses the result of the rejected call must not report it again.
CASCADE_BODIES = {
	"keyword constructor": "val x = b.hidden(); val h = lib.H(n = x, o = 1); return h.n;",
	"positional constructor": "val h = lib.H(b.hidden(), 1); return h.n;",
	"inferred Optional": "val o = Optional::Some(b.hidden()); return match o { Some(v) => { v }, default => { 0 } };",
	"matched value": "return match b.hidden() { Some(v) => { v }, default => { 0 } };",
	"function argument": "return take(b.hidden());",
	"generic function argument": "return same(b.hidden());",
	"method argument": "return b.plus(b.hidden());",
	"operator then method": "val x = b.hidden(); return (x + 1).foo().bar();",
	"array element": "val a = [b.hidden()]; return a[0];",
	"array index": "val a = [1]; return a[b.hidden()];",
	"array index through a variable": "val i = b.hidden(); val a = [1]; return a[i];",
	"borrowed array element": "val a = [1]; val r = &a[b.hidden()]; return *r;",
	"assigned array element": "var a = [1]; a[b.hidden()] = 2; return 0;",
	"augmented assignment target": "var x = b.hidden(); x += 1; return 0;",
	"augmented assignment to an element": "var x = b.hidden(); x[0] += 1; return 0;",
	"augmented assignment value": "var n = 1; n += b.hidden(); return n;",
	"array method index": "var a = [1]; a.insert(b.hidden(), 1); return 0;",
	"array method element": "var a = [1]; a.push(b.hidden()); return 0;",
	"explicit type argument": "return same<type Int>(b.hidden());",
	"parameter of a generic type": "return first(b.hidden());",
	"bound on the argument": "return need(b.hidden());",
	"bound on a method argument": "return b.need(b.hidden());",
	"interface method argument": "return s.take(b.hidden());",
	"interface method reference argument": "return s.take_ref(b.hidden());",
	"callback argument": "return cb.call(b.hidden());",
	"function value argument": "val f = take; return f(b.hidden());",
	"function parameter argument": "return g(b.hidden());",
	"lambda argument": "val f = |n: Int| => { return n + 1; }; return f(b.hidden());",
	"receiver of a qualified trait call": "return Two::two(b.hidden(), 1);",
	"argument of a qualified trait call": "return Two::two(b, b.hidden());",
	"borrowed argument": "val x = b.hidden(); return take_ref(&x);",
	"stored borrow": "val x = b.hidden(); val r = &x; return take_ref(r);",
	"borrowed field": "val x = b.hidden(); val r = &x.n; return *r;",
	"dereferenced value": "return *b.hidden();",
	"assert condition": 'assert(b.hidden(), "x"); return 0;',
	"f-string hole": 'val s = f"{b.hidden()}"; return 0;',
	"iterated value": "for v in b.hidden() { } return 0;",
}


CASCADE_MAIN = """\
module main;
import lib;
import std.core as core;
struct NoCopy { a: Array<Int> }
pub interface Sink {
	fn take(self: &Self, n: Int) nothrow -> Int;
	fn take2(self: &Self, n: Int, m: Int) nothrow -> Int;
	fn take_ref(self: &Self, n: &Int) nothrow -> Int;
}
pub trait Two { fn two(self: &Self, n: Int) nothrow -> Int }
implement Two for lib.Box { pub fn two(self: &lib.Box, n: Int) nothrow -> Int { return n; } }
fn take(n: Int) nothrow -> Int { return n; }
fn take_ref(n: &Int) nothrow -> Int { return 0; }
fn add(n: Int, m: Int) nothrow -> Int { return n + m; }
fn take2(n: Int, s: String) nothrow -> Int { return n; }
fn same<T>(n: T) nothrow -> T { return n; }
fn first<T>(n: Array<T>) nothrow -> Int { return 0; }
fn unused<T>(n: Int) nothrow -> Int { return n; }
fn need<T>(n: T) nothrow -> Int require T is core.Copy { return 0; }
fn need2<T, U>(n: T, u: U) nothrow -> Int require T is core.Copy, U is core.Copy { return 0; }
implement lib.Box {
	fn plus(self: &lib.Box, n: Int) nothrow -> Int { return n; }
	fn need<T>(self: &lib.Box, n: T) nothrow -> Int require T is core.Copy { return 0; }
}
fn use_it(b: &lib.Box, s: &Sink, g: Fn(Int) nothrow -> Int, cb: &core.Callback1<Int, Int>) nothrow -> Int { %s }
pub fn main() nothrow -> Int { return 0; }
"""


@pytest.mark.parametrize("body", CASCADE_BODIES.values(), ids=CASCADE_BODIES.keys())
def test_rejected_method_call_is_reported_once(tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str) -> None:
	diags = _errors(tmp_path, capsys, {"lib.drift": PRIVATE_METHOD_LIB, "main.drift": CASCADE_MAIN % body})
	assert ["method 'hidden' exists but is not visible here" in d["message"] for d in diags] == [True], diags


@pytest.mark.parametrize("ctor, message", [
	("lib.H(n = true, o = 1)", "field 'n' type mismatch"),
	("lib.H(n = 1, z = 1)", "unknown field 'z'"),
	("lib.H(n = 1)", "missing field(s)"),
])
def test_rejected_keyword_constructor_is_reported_once(tmp_path: Path, capsys: pytest.CaptureFixture[str], ctor: str, message: str) -> None:
	diags = _errors(tmp_path, capsys, {
		"lib.drift": PRIVATE_METHOD_LIB,
		"main.drift": f"module main;\nimport lib;\npub fn main() nothrow -> Int {{ val h = {ctor}; return h.n; }}\n",
	})
	assert len(diags) == 1 and message in diags[0]["message"], diags


# Errors that a call would have whatever the type of the rejected argument.
@pytest.mark.parametrize("body, message", [
	("return nosuch(b.hidden());", "function 'nosuch'"),
	("return b.nosuch(b.hidden());", "no matching method 'nosuch'"),
	("return take<type Int>(b.hidden());", "type arguments require a generic signature for function 'take'"),
	("return same<type Int, Int>(b.hidden());", "type argument count mismatch for 'same'"),
	("return b.plus<type Int>(b.hidden());", "type arguments require a generic signature for method 'plus'"),
	("return take(b.hidden(), 1);", "no matching overload for function 'take'"),
	("return b.plus(b.hidden(), 1);", "no matching method 'plus'"),
	("return take2(b.hidden(), 1);", "no matching overload for function 'take2'"),
	("return unused(b.hidden());", "cannot infer type arguments for 'unused': T"),
	("return need2(b.hidden(), NoCopy(a = [1]));", "NoCopy is std.core.copy.Copy"),
	("return s.take2(b.hidden(), true);", "Sink.take2 argument 2 type mismatch"),
	("val f = add; return f(b.hidden(), true);", "function value argument type mismatch (have Bool, expected Int)"),
	("val a = 5; return a[b.hidden()];", "indexing requires an Array value"),
	("val x = b.hidden(); return x[b.nosuch()];", "no matching method 'nosuch'"),
	("val x = b.hidden(); val r = &x[b.nosuch()]; return 0;", "no matching method 'nosuch'"),
	("val x = b.hidden(); val r = &x.n[0][b.nosuch()]; return 0;", "no matching method 'nosuch'"),
	("val x = b.hidden(); val r = &x[true]; return 0;", "array index must be an Int"),
	("var x = b.hidden(); x[b.nosuch()] = 1; return 0;", "no matching method 'nosuch'"),
	("var x = b.hidden(); x[b.nosuch()] += 1; return 0;", "no matching method 'nosuch'"),
	("var x = b.hidden(); x += b.nosuch(); return 0;", "no matching method 'nosuch'"),
	('var t = "a"; t += b.hidden(); return 0;', "augmented assignment '+=' is not supported for type 'String' in v1"),
])
def test_independent_error_around_a_rejected_call_is_kept(tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str, message: str) -> None:
	diags = _errors(tmp_path, capsys, {"lib.drift": PRIVATE_METHOD_LIB, "main.drift": CASCADE_MAIN % body})
	assert len(diags) == 2, diags
	assert any(message in d["message"] for d in diags) and any("method 'hidden' exists" in d["message"] for d in diags), diags


@pytest.mark.parametrize("body, message", [
	("val a = [1]; return a[true];", "array index must be an Int"),
	("var a = [1]; a.insert(true, 1); return 0;", "array index must be an Int"),
	("return s.take(true);", "Sink.take argument 1 type mismatch"),
	("return s.take(true).foo();", "Sink.take argument 1 type mismatch"),
	("val f = take; return f(true);", "function value argument type mismatch (have Bool, expected Int)"),
	("val x = 1; return *x;", "deref requires a reference value"),
	("var n = 1; n += true; return n;", "augmented assignment requires matching operand types"),
	('assert(1, "x"); return 0;', "assert condition must be Bool (have 'Int')"),
])
def test_genuine_mismatch_is_one_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str, message: str) -> None:
	diags = _errors(tmp_path, capsys, {"lib.drift": PRIVATE_METHOD_LIB, "main.drift": CASCADE_MAIN % body})
	assert [d["message"] for d in diags] == [message], diags
