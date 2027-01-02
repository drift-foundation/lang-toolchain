# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An interface reaches each ancestor with one set of type arguments.

With `M : I<Int>` and `L : I<String>`, `J : M, L` was accepted. The compiler kept
only the first path to `I`, so a `J` converted to `L` passed a String to the
method that takes an Int. Such a declaration is rejected, in one place. A
diamond whose paths reach the same instantiation stays valid: these programs are
compiled, linked and run.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.types_core import TypeTable

if TYPE_CHECKING:
	from lang.tests.driver.conftest import StdlibPackage

ROOT = Path(__file__).resolve().parents[3]

_I = "pub interface I<T> { fn i(self: &Self, x: T) nothrow -> Int }\n"
_MAIN = "pub fn main() nothrow -> Int { return 0; }\n"


def _driftc(*args: str) -> tuple[int, list[dict]]:
	out = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", *args, "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	return out.returncode, json.loads(out.stdout).get("diagnostics", [])


def _write(root: Path, files: dict[str, str]) -> list[str]:
	for name, text in files.items():
		path = root / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
	return ["-M", str(root), *(str(root / name) for name in files)]


def _build(tmp_path: Path, files: dict[str, str], *extra: str) -> tuple[int, list[dict], Path]:
	"""Full build, against the stdlib sources unless `extra` selects something else."""
	out_bin = tmp_path / "bin"
	rc, diags = _driftc(*_write(tmp_path / "app", files), *(extra or ("--stdlib-root", str(ROOT / "stdlib"))), "--entry", "main::main", "-o", str(out_bin))
	return rc, diags, out_bin


def _assert_runs_42(built: tuple[int, list[dict], Path]) -> None:
	rc, diags, out_bin = built
	assert rc == 0, diags
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1000:])


def _assert_rejected(built: tuple[int, list[dict], Path], *expected: tuple[str, int, str]) -> None:
	rc, diags, out_bin = built
	assert rc != 0
	assert [(Path(d["file"]).name, d["line"], d["message"]) for d in diags] == list(expected)
	assert not out_bin.exists()


def _conflict(child: str, base: str, paths: str) -> str:
	return f"interface '{child}' inherits '{base}' with different type arguments: {paths}"


def test_value_of_another_type_does_not_reach_the_method(tmp_path: Path) -> None:
	"""The program of the report: `abc` was passed to the method that takes an Int. The conversion adds no error of its own."""
	_assert_rejected(_build(tmp_path, {"main.drift": "module main;\n" + _I + """pub interface M : I<Int> { fn m(self: &Self) nothrow -> Int }
pub interface L : I<String> { fn l(self: &Self) nothrow -> Int }
pub interface J : M, L { }
pub struct W { pub t: Int }
implement J for W {
	pub fn i(self: &W, x: Int) nothrow -> Int { return x; }
	pub fn m(self: &W) nothrow -> Int { return 1; }
	pub fn l(self: &W) nothrow -> Int { return 2; }
}
pub fn main() nothrow -> Int {
	val w = W(t = 1);
	val j: J = w;
	val m: L = move j;
	return m.i("abc");
}
"""}), ("main.drift", 5, _conflict("main::J", "main::I", "I<Int> through M, I<String> through L")))


# `J` is on the last line of each. The interfaces above it are in reverse order, so each stands before its parents.
_REJECTED = {
	"parent_and_own": ("interface M : I<Int> { }\ninterface J : M, I<String> { }", "main::I", "I<Int> through M, I<String> directly"),
	"own_and_parent": ("interface M : I<Int> { }\ninterface J : I<String>, M { }", "main::I", "I<String> directly, I<Int> through M"),
	"three_parents": ("interface N : I<Bool> { }\ninterface L : I<String> { }\ninterface M : I<Int> { }\ninterface J : M, L, N { }", "main::I", "I<Int> through M, I<String> through L, I<Bool> through N"),
	"deep": ("interface M : M1 { }\ninterface M1 : M2 { }\ninterface M2 : I<Int> { }\ninterface L : L1 { }\ninterface L1 : I<String> { }\ninterface J : M, L { }", "main::I", "I<Int> through M, I<String> through L"),
	"passed_on": ("interface M<T> : I<T> { }\ninterface L<T> : I<T> { }\ninterface J : M<Int>, L<String> { }", "main::I", "I<Int> through M<Int>, I<String> through L<String>"),
	"parameter_and_type": ("interface M<T> : I<T> { }\ninterface L<T> : I<T> { }\ninterface J<T> : M<T>, L<Int> { }", "main::I", "I<T> through M<T>, I<Int> through L<Int>"),
	"two_parameters": ("interface M<T> : I<T> { }\ninterface L<T> : I<T> { }\ninterface J<A, B> : M<A>, L<B> { }", "main::I", "I<A> through M<A>, I<B> through L<B>"),
	"inside_an_argument": ("interface M<T> : I<Array<T>> { }\ninterface L : I<Array<Int>> { }\ninterface J<T> : M<T>, L { }", "main::I", "I<Array<T>> through M<T>, I<Array<Int>> through L"),
	"swapped": ("interface P<A, B> { }\ninterface M<A, B> : P<A, B> { }\ninterface L<A, B> : P<B, A> { }\ninterface J<A, B> : M<A, B>, L<A, B> { }", "main::P", "P<A, B> through M<A, B>, P<B, A> through L<A, B>"),
	# `I` differs because `K` does: one error.
	"middle_ancestor": ("interface K<T> : I<T> { }\ninterface M : K<Int> { }\ninterface L : K<String> { }\ninterface J : M, L { }", "main::K", "K<Int> through M, K<String> through L"),
}


@pytest.mark.parametrize("name", list(_REJECTED))
def test_different_type_arguments_are_rejected(tmp_path: Path, name: str) -> None:
	decls, base, paths = _REJECTED[name]
	source = "module main;\n" + decls
	_assert_rejected(_build(tmp_path, {"main.drift": f"{source}\n{_I}{_MAIN}"}), ("main.drift", source.count("\n") + 1, _conflict("main::J", base, paths)))


def test_reported_where_the_paths_meet(tmp_path: Path) -> None:
	"""`K` inherits the conflict of `J`, and has one of its own on `H`. `N` adds a third instantiation to a wrong parent."""
	_assert_rejected(_build(tmp_path, {"main.drift": """module main;
interface H<T> { }
interface M : I<Int>, H<Int> { }
interface L : I<String> { }
interface J : M, L { }
interface K : J, H<String> { }
interface N : J, I<Bool> { }
""" + _I + _MAIN}), ("main.drift", 5, _conflict("main::J", "main::I", "I<Int> through M, I<String> through L")), ("main.drift", 6, _conflict("main::K", "main::H", "H<Int> through J, H<String> directly")))


def test_direct_parents_are_still_rejected(tmp_path: Path) -> None:
	_assert_rejected(_build(tmp_path, {"main.drift": "module main;\n" + _I + "interface J : I<Int>, I<String> { }\n" + _MAIN}), ("main.drift", 3, "interface 'J' has duplicate parent entries"))


# The two `S` are different types with one name.
_MODULES = {
	"z.drift": "module z;\nexport { I };\n" + _I,
	"a.drift": "module a;\nimport z as q;\nexport { M, MS, S };\npub struct S { pub n: Int }\npub interface M : q.I<Int> { }\npub interface MS : q.I<S> { }\n",
	"y.drift": "module y;\nimport z as p;\nexport { L, LS, S };\npub struct S { pub n: Int }\npub interface L<T> : p.I<T> { }\npub interface LS : p.I<S> { }\n",
}


def test_across_modules(tmp_path: Path) -> None:
	_assert_rejected(
		_build(tmp_path, {**_MODULES, "main.drift": "module main;\nimport a as a;\nimport y as r;\ninterface J : a.M, r.L<String> { }\ninterface K : a.MS, r.LS { }\n" + _MAIN}),
		("main.drift", 4, _conflict("main::J", "z::I", "z.I<Int> through a.M, z.I<String> through y.L<String>")),
		("main.drift", 5, _conflict("main::K", "z::I", "z.I<a.S> through a.MS, z.I<y.S> through y.LS")),
	)


# Every path reaches the same instantiation. The methods are called on `J` and after each conversion to `I`, which has one segment.
_VALID_BODY = """
pub struct W { pub t: Int }
pub struct X { pub t: Int }
pub struct Y { pub t: Int }
pub struct Z { pub t: Int }
pub struct V { pub t: Int }
pub interface J : q.M<Int>, r.N<Int>, s.I<Int> { }
pub interface K<T> : q.M<T>, r.N<T> { fn k(self: &Self, x: T) nothrow -> Int }
pub interface A : q.M<Num>, r.N<Int> { }
pub interface B : q.M<Array<String>>, r.Strings { }
pub interface C<T> : q.M<Maybe<T> >, r.N<Optional<T> > { }
pub interface E<T> : q.M<Op<T> >, r.N<Fn(&T) nothrow -> Box<T> > { }
implement J for W { pub fn i(self: &W, x: Int) nothrow -> Int { return x + self.t; } }
implement K<String> for X { pub fn i(self: &X, x: String) nothrow -> Int { return x.byte_length(); } pub fn k(self: &X, x: String) nothrow -> Int { return x.byte_length() * 10; } }
implement A for Y { pub fn i(self: &Y, x: Int) nothrow -> Int { return x * 2; } }
implement C<Int> for V { pub fn i(self: &V, x: Optional<Int>) nothrow -> Int { return match x { Some(n) => { n }, None => { self.t } }; } }
implement B for Z { pub fn i(self: &Z, x: Array<String>) nothrow -> Int { return x.len; } }
pub fn main() nothrow -> Int {
	val w = W(t = 1);
	val j: J = w;
	if j.i(4) != 5 { return 1; }
	val ji: s.I<Int> = move j;
	if ji.i(7) != 8 { return 2; }
	val x = X(t = 1);
	val k: K<String> = x;
	if k.i("abc") + k.k("ab") != 23 { return 3; }
	val ki: s.I<String> = move k;
	if ki.i("abcd") != 4 { return 4; }
	val y = Y(t = 1);
	val a: A = y;
	if a.i(4) != 8 { return 5; }
	val ai: s.I<Int> = move a;
	if ai.i(5) != 10 { return 6; }
	val z = Z(t = 1);
	val b: B = z;
	if b.i(["a", "b"]) != 2 { return 7; }
	val bi: s.I<Array<String>> = move b;
	if bi.i(["a", "b", "c"]) != 3 { return 8; }
	val v = V(t = 9);
	val c: C<Int> = v;
	if c.i(Optional<Int>::Some(6)) != 6 { return 9; }
	val ci: s.I<Optional<Int>> = move c;
	if ci.i(Optional<Int>::None()) != 9 { return 10; }
	return 42;
}
"""
_VALID_PARENTS = {
	"m": "pub interface M<T> : {z}I<T> {{ }}\n",
	"n": "pub interface N<T> : {z}I<T> {{ }}\npub interface Strings : {z}I<Array<String>> {{ }}\n",
}
_ALIAS = "type Num = Int;\ntype Maybe<T> = Optional<T>;\ntype Op<T> = Fn(&T) nothrow -> Box<T>;\npub struct Box<T> { pub v: T }\n"


def test_same_instantiation_is_one_ancestor(tmp_path: Path) -> None:
	"""The type arguments are compared as types: `Num` is `Int`, `Maybe<T>` is `Optional<T>`."""
	body = _VALID_BODY.replace("q.", "").replace("r.N", "N").replace("r.S", "S").replace("s.I", "I")
	_assert_runs_42(_build(tmp_path, {"main.drift": "module main;\n" + _ALIAS + body + "".join(text.format(z="") for text in _VALID_PARENTS.values()) + _I}))


def _valid_modules(prefix: str) -> dict[str, str]:
	return {
		"m.drift": f"module {prefix}m;\nimport {prefix}z as z;\nexport {{ M, one }};\npub fn one() nothrow -> Int {{ return 1; }}\n" + _VALID_PARENTS["m"].format(z="z."),
		"n.drift": f"module {prefix}n;\nimport {prefix}z as z;\nexport {{ N, Strings }};\n" + _VALID_PARENTS["n"].format(z="z."),
		"z.drift": f"module {prefix}z;\nexport {{ I }};\n" + _I,
	}


def _valid_main(prefix: str) -> str:
	return f"module main;\nimport {prefix}m as q;\nimport {prefix}n as r;\nimport {prefix}z as s;\n" + _ALIAS + _VALID_BODY


def test_same_instantiation_across_modules(tmp_path: Path) -> None:
	_assert_runs_42(_build(tmp_path, {**_valid_modules(""), "main.drift": _valid_main("")}))


def test_parents_from_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	empty = tmp_path / "empty"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()

	def _package(name: str, files: dict[str, str]) -> tuple[int, list[dict], Path]:
		pkg = pkgs / f"{name}.dmp"
		rc, diags = _driftc(*_write(tmp_path / name, files), *std, "--emit-package", str(pkg), "--package-id", name, "--package-version", "0.1.0", "--package-target", "drift-dev")
		return rc, diags, pkg

	# The package has a valid diamond of its own, with a type parameter.
	klib = {f"klib/{path}": text for path, text in _valid_modules("klib.").items()}
	klib["klib/d.drift"] = "module klib.d;\nimport klib.m as m;\nimport klib.n as n;\nexport { D };\npub interface D<T> : m.M<T>, n.N<T> { }\n"
	rc, diags, _ = _package("klib", klib)
	assert rc == 0, diags
	from_klib = [*std, "--package-root", str(pkgs), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkgs)]
	_assert_runs_42(_build(tmp_path / "valid", {"main.drift": _valid_main("klib.")}, *from_klib))
	_assert_rejected(
		_build(tmp_path / "wrong", {"main.drift": "module main;\nimport klib.d as d;\nimport klib.n as r;\ninterface J<T> : d.D<Int>, r.N<T> { }\n" + _MAIN}, *from_klib),
		("main.drift", 4, _conflict("main::J", "klib.n::N", "klib.n.N<Int> through klib.d.D<Int>, klib.n.N<T> directly")),
	)
	# A package with such an interface is not written.
	_assert_rejected(
		_package("bad", {"bad/b.drift": "module bad.b;\nexport { J, one };\npub fn one() nothrow -> Int { return 1; }\npub interface M : I<Int> { }\npub interface L : I<String> { }\npub interface J : M, L { }\n" + _I}),
		("b.drift", 6, _conflict("bad.b::J", "bad.b::I", "I<Int> through M, I<String> through L")),
	)


def test_view_map_does_not_keep_the_first_of_two_instantiations() -> None:
	table = TypeTable()
	i = table.declare_interface("m", "I", type_params=["T"])
	table.define_interface_schema_methods(i, [])
	parents = []
	for name, arg in (("M", "Int"), ("L", "String"), ("N", "Int")):
		parents.append(table.declare_interface("m", name, type_params=[]))
		table.define_interface_schema_methods(parents[-1], [], parents=[GenericTypeExpr(name="I", module_id="m", args=[GenericTypeExpr(name=arg)])], parent_base_ids=[i])
	m, l, n = parents
	wrong = table.declare_interface("m", "Wrong", type_params=[])
	table.define_interface_schema_methods(wrong, [], parents=[GenericTypeExpr(name="M", module_id="m"), GenericTypeExpr(name="L", module_id="m")], parent_base_ids=[m, l])
	with pytest.raises(ValueError, match="different type arguments"):
		table.interface_instance_view_map(wrong)
	valid = table.declare_interface("m", "Valid", type_params=[])
	table.define_interface_schema_methods(valid, [], parents=[GenericTypeExpr(name="M", module_id="m"), GenericTypeExpr(name="N", module_id="m")], parent_base_ids=[m, n])
	assert table.interface_instance_view_map(valid) == {valid: valid, m: m, n: n, i: table.ensure_interface_instantiated(i, [table.ensure_int()])}
