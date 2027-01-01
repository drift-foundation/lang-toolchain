# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An interface can extend an interface of another module or package, wherever the parent is declared.

`pub interface J : q.I` lost the alias of its parent, which was then looked up in
the module of `J`. With the alias resolved, a parent was still unknown when it
stood after its child: later in the same module, in a module that comes later in
name order, or in such a module of a package that is imported. Each accepted
program here is compiled, linked and run, with the parent before (`a`) and after
(`z`) its child, and calls the inherited method both through the child and
through the parent it is converted to.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]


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


_W = "pub struct W { pub t: Int }\n"
_I = "pub interface I { fn i(self: &Self) nothrow -> Int }\n"
_GENERIC_I = "pub interface I<T> { fn i(self: &Self, x: T) nothrow -> T }\n"
_J = "pub interface J : q.I { fn j(self: &Self) nothrow -> Int }\n"

# The body of `main`, with the parent module imported as `q`.
_PLAIN = _J + _W + """
implement J for W { pub fn i(self: &W) nothrow -> Int { return 20; } pub fn j(self: &W) nothrow -> Int { return self.t; } }
pub fn main() nothrow -> Int {
	val w = W(t = 2);
	val b: J = w;
	val n = b.i() + b.j();
	val u: q.I = move b;
	return n + u.i();
}
"""

# The parent takes the second type argument, so arguments passed on in the wrong order cannot pass.
_GENERIC = """
pub struct P { pub s: String }
pub interface J : q.I<Int> { fn j(self: &Self) nothrow -> Int }
pub interface K<A, B> : q.I<B> { fn k(self: &Self, a: A) nothrow -> Int }
pub interface L<A> : q.I<Array<A>> { fn l(self: &Self) nothrow -> Int }
pub interface M : q.I<P> { }
""" + _W + """
pub struct X { pub t: Int }
pub struct Y { pub t: Int }
pub struct Z { pub t: Int }
implement J for W { pub fn i(self: &W, x: Int) nothrow -> Int { return x + 1; } pub fn j(self: &W) nothrow -> Int { return self.t; } }
implement K<Int, String> for X { pub fn i(self: &X, x: String) nothrow -> String { return x + "!"; } pub fn k(self: &X, a: Int) nothrow -> Int { return a; } }
implement L<Int> for Y { pub fn i(self: &Y, x: Array<Int>) nothrow -> Array<Int> { return move x; } pub fn l(self: &Y) nothrow -> Int { return self.t; } }
implement M for Z { pub fn i(self: &Z, x: P) nothrow -> P { return move x; } }
pub fn main() nothrow -> Int {
	val w = W(t = 1);
	val j: J = w;
	if j.i(4) + j.j() != 6 { return 1; }
	val uj: q.I<Int> = move j;
	if uj.i(7) != 8 { return 2; }
	val x = X(t = 1);
	val k: K<Int, String> = x;
	if k.i("ab").byte_length() + k.k(5) != 8 { return 3; }
	val uk: q.I<String> = move k;
	if uk.i("abc").byte_length() != 4 { return 4; }
	val y = Y(t = 3);
	val l: L<Int> = y;
	if l.i([1, 2]).len + l.l() != 5 { return 5; }
	val ul: q.I<Array<Int>> = move l;
	if ul.i([1, 2, 3])[2] != 3 { return 6; }
	val z = Z(t = 1);
	val m: M = z;
	if m.i(P(s = "abcd")).s.byte_length() != 4 { return 7; }
	return 42;
}
"""


@pytest.mark.parametrize("parent", ["a", "z"])
@pytest.mark.parametrize("name", ["plain", "generic"])
def test_parent_from_another_module(tmp_path: Path, name: str, parent: str) -> None:
	interface, body = {"plain": (_I, _PLAIN), "generic": (_GENERIC_I, _GENERIC)}[name]
	_assert_runs_42(_build(tmp_path, {
		"main.drift": f"module main;\nimport {parent} as q;\n{body}",
		f"{parent}.drift": f"module {parent};\nexport {{ I }};\n{interface}",
	}))


def test_parent_from_the_standard_library(tmp_path: Path) -> None:
	_assert_runs_42(_build(tmp_path, {"main.drift": """module main;
import std.core as c;
pub interface J : c.Callback1<Int, Int> { fn j(self: &Self) nothrow -> Int }
pub struct W { pub t: Int }
implement J for W { pub fn call(self: &W, x: Int) nothrow -> Int { return x; } pub fn j(self: &W) nothrow -> Int { return self.t; } }
pub fn main() nothrow -> Int { val w = W(t = 2); val b: J = w; val n = b.j(); val u: c.Callback1<Int, Int> = move b; return u.call(40) + n; }
"""}))


def test_parent_later_in_the_same_module(tmp_path: Path) -> None:
	_assert_runs_42(_build(tmp_path, {"main.drift": "module main;\n" + _PLAIN.replace("q.I", "I") + _I}))


# `m` extends `z`, `y` extends `z`, `main` extends both; `c` re-exports `z`. The interface in the module of
# `Low` with the name of its parent is not the parent.
_LAYERS = {
	"z.drift": "module z;\nexport { I };\n" + _I,
	"m.drift": "module m;\nimport z as p;\nexport { Mid };\npub interface Mid : p.I { fn m(self: &Self) nothrow -> Int }\n",
	"y.drift": "module y;\nimport c as p;\nexport { Low };\npub interface I { fn other(self: &Self) nothrow -> Int }\npub interface Low : p.I { fn low(self: &Self) nothrow -> Int }\n",
	"c.drift": "module c;\nimport z as z;\nexport { z.* };\n",
}
_LAYERS_MAIN = """module main;
import {m} as q;
import {y} as r;
import {z} as s;
pub interface J : q.Mid, r.Low {{ fn j(self: &Self) nothrow -> Int }}
pub struct W {{ pub t: Int }}
implement J for W {{
	pub fn i(self: &W) nothrow -> Int {{ return self.t; }}
	pub fn m(self: &W) nothrow -> Int {{ return 2; }}
	pub fn low(self: &W) nothrow -> Int {{ return 3; }}
	pub fn j(self: &W) nothrow -> Int {{ return 4; }}
}}
pub fn main() nothrow -> Int {{
	val w = W(t = 1);
	val b: J = w;
	if b.i() * 1000 + b.m() * 100 + b.low() * 10 + b.j() != 1234 {{ return 1; }}
	val c1: J = W(t = 5);
	val mid: q.Mid = move c1;
	if mid.m() != 2 {{ return 2; }}
	val low: r.Low = move b;
	if low.i() * 10 + low.low() != 13 {{ return 3; }}
	val top: s.I = move low;
	return top.i() + 41;
}}
"""


def test_parents_across_several_modules(tmp_path: Path) -> None:
	_assert_runs_42(_build(tmp_path, {**_LAYERS, "main.drift": _LAYERS_MAIN.format(m="m", y="y", z="z")}))


def test_parent_from_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	"""The package has children that sort before their parents; a second package and the program extend them."""
	empty = tmp_path / "empty"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkgs = tmp_path / "pkgs"

	def _package(name: str, files: dict[str, str], *deps: str) -> None:
		pkg = pkgs / f"{name}.dmp"
		pkg.parent.mkdir(exist_ok=True)
		rc, diags = _driftc(*_write(tmp_path / name, files), *std, *deps, "--emit-package", str(pkg), "--package-id", name, "--package-version", "0.1.0", "--package-target", "drift-dev")
		assert rc == 0, diags

	klib = {f"klib/{path}": text.replace("module ", "module klib.").replace("import ", "import klib.").replace("{ z.*", "{ klib.z.*") for path, text in _LAYERS.items()}
	klib["klib/g.drift"] = "module klib.g;\nexport { I, one };\npub fn one() nothrow -> Int { return 1; }\n" + _GENERIC_I
	_package("klib", klib)
	from_klib = ["--package-root", str(pkgs), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkgs)]
	_package("alib", {"alib/mid.drift": "module alib.mid;\nimport klib.m as k;\nexport { Mid, one };\npub fn one() nothrow -> Int { return 1; }\npub interface Mid : k.Mid { }\n"}, *from_klib)
	from_both = [*from_klib, "--dep", "alib@0.1.0"]
	_assert_runs_42(_build(tmp_path / "layers", {"main.drift": _LAYERS_MAIN.format(m="alib.mid", y="klib.y", z="klib.z")}, *std, *from_both))
	_assert_runs_42(_build(tmp_path / "generic", {"main.drift": "module main;\nimport klib.g as q;\n" + _GENERIC}, *std, *from_klib))


_MAIN = "pub fn main() nothrow -> Int { return 0; }\n"


@pytest.mark.parametrize("parent", ["a", "z"])
@pytest.mark.parametrize(
	"decl,at,message",
	[
		("pub interface J : q.Hidden { }", (3, 19), "does not export type 'Hidden'"),
		("pub interface J : q.Tr { }", (3, 19), "does not export type 'Tr'"),
		("pub interface J : r.I { }", (3, 19), "unknown module alias 'r'"),
		("pub interface J : q.I<q.Nope> { }", (3, 23), "does not export type 'Nope'"),
		("pub interface J : q.S { }", (3, 5), "(INTERFACE)"),
		("pub interface J : I { }", (3, 5), "unknown nominal type main:I (INTERFACE)"),
		("pub interface J : q.I { fn i(self: &Self) nothrow -> Int }", (3, 5), "interface 'main::J' inherits duplicate method 'i'"),
	],
)
def test_wrong_parent_is_rejected(tmp_path: Path, decl: str, at: tuple[int, int], message: str, parent: str) -> None:
	rc, diags, _ = _build(tmp_path, {
		"main.drift": f"module main;\nimport {parent} as q;\n{decl}\n{_MAIN}",
		f"{parent}.drift": f"module {parent};\nexport {{ I, S, Tr }};\n{_I}pub interface Hidden {{ fn h(self: &Self) nothrow -> Int }}\npub struct S {{ pub x: Int }}\npub trait Tr {{ fn t(self: &Self) nothrow -> Int }}\n",
	})
	assert rc != 0
	assert [(Path(d["file"]).name, d["line"], d["column"]) for d in diags] == [("main.drift", *at)], diags
	assert message in diags[0]["message"]


def test_duplicate_method_of_a_later_ancestor_is_rejected(tmp_path: Path) -> None:
	"""`J` and its grandparent `I` have the method; the schema of neither parent is complete when `J` is read first."""
	rc, diags, _ = _build(tmp_path, {"main.drift": "module main;\npub interface J : K { fn i(self: &Self) nothrow -> Int }\npub interface K : I { fn k(self: &Self) nothrow -> Int }\n" + _I + _MAIN})
	assert rc != 0
	assert [(d["line"], d["message"]) for d in diags] == [(2, "interface 'main::J' inherits duplicate method 'i' from 'main::J' and 'main::I'")]


def test_inheritance_cycle_is_rejected(tmp_path: Path) -> None:
	rc, diags, _ = _build(tmp_path, {"main.drift": "module main;\npub interface J : K { fn j(self: &Self) nothrow -> Int }\npub interface K : J { fn k(self: &Self) nothrow -> Int }\n" + _MAIN})
	assert rc != 0
	assert [(d["line"], d["message"]) for d in diags] == [(2, "interface inheritance cycle detected"), (3, "interface inheritance cycle detected")]
