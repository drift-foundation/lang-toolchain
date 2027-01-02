# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The parent of an interface is the name of an interface, not of a type alias.

`type A = I; interface J : A` was rejected as "unknown nominal type main:A (INTERFACE)"
at `J`. The error is now at the parent, says that `A` is a type alias, and names the
interface to write instead. An alias stays usable where any type is: as the type of a
value and in the type arguments of a parent (compiled and run below).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]
_STDLIB = ("--stdlib-root", str(ROOT / "stdlib"))


def _driftc(root: Path, files: dict[str, str], *args: str) -> tuple[int, list[dict]]:
	for name, text in files.items():
		path = root / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
	cmd = [sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(root), *(str(root / name) for name in files), *args, "--json"]
	out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	return out.returncode, json.loads(out.stdout).get("diagnostics", [])


def _build(tmp_path: Path, files: dict[str, str], *args: str) -> tuple[int, list[dict], Path]:
	out_bin = tmp_path / "bin"
	rc, diags = _driftc(tmp_path / "app", files, *(args or _STDLIB), "--entry", "main::main", "-o", str(out_bin))
	return rc, diags, out_bin


def _places(diags: list[dict]) -> list[tuple]:
	return [(Path(d["file"]).name, d["line"], d["column"], d["message"]) for d in diags]


def _use(alias: str, interface: str) -> str:
	return f"'{alias}' is a type alias; name the interface '{interface}' as the parent"


def _not_an_interface(alias: str) -> str:
	return f"'{alias}' is a type alias; the parent of an interface must be the name of an interface"


_MAIN = "pub fn main() nothrow -> Int { return 0; }\n"
_INTERFACES = """pub interface I { fn i(self: &Self) nothrow -> Int }
pub interface G<T> { fn g(self: &Self, x: T) nothrow -> T }
"""
_ALIASES = """pub type A = I;
pub type GInt = G<Int>;
pub type GA<T> = G<T>;
pub type AA = A;
pub type AAA = AA;
pub type S = P;
pub type N = Int;
pub type Id<T> = T;
pub struct P { pub x: Int }
pub interface T { fn t(self: &Self) nothrow -> Int }
"""


@pytest.mark.parametrize("where", ["main", "a", "z"])
def test_alias_is_rejected_at_the_parent(tmp_path: Path, where: str) -> None:
	"""`I` and its aliases are in `main` itself, or exported by a module before or after it in name order."""
	cases = [
		("J1 : ", "A", "I"),
		("J2 : ", "GInt", "G"),
		("J3 : ", "GA<Int>", "G"),
		("J4<T> : ", "GA<T>", "G"),
		("J5 : ", "AA", "I"),
		("J6 : ", "AAA", "I"),
		("J7 : q.G<Int>, ", "A", "I"),
		# The count of the type arguments is not looked at: the alias itself is wrong.
		("J8 : ", "GA", "G"),
		# No interface behind the alias; the `T` of `Id` is its parameter, not the interface `T`.
		("J9 : ", "S", None),
		("J10 : ", "N", None),
		("J11 : ", "Id<I>" if where == "main" else "Id<Int>", None),
	]
	prefix = "" if where == "main" else "q."
	heads = [f"pub interface {head}".replace("q.", prefix) for head, _, _ in cases]
	decls = "".join(f"{head}{prefix}{alias} {{ }}\n" for head, (_, alias, _) in zip(heads, cases))
	if where == "main":
		files = {"main.drift": f"module main;\n\n{decls}{_INTERFACES}{_ALIASES}{_MAIN}"}
	else:
		files = {
			"main.drift": f"module main;\nimport {where} as q;\n{decls}{_MAIN}",
			f"{where}.drift": f"module {where};\nexport {{ I, G, T, P, A, GInt, GA, AA, AAA, S, N, Id }};\n{_INTERFACES}{_ALIASES}",
		}
	rc, diags, _ = _build(tmp_path, files)
	assert rc != 0
	expected = []
	for line, (head, (_, alias, interface)) in enumerate(zip(heads, cases), start=3):
		name = alias.split("<")[0]
		expected.append(("main.drift", line, len(head) + 1, _use(name, f"{where}::{interface}") if interface else _not_an_interface(name)))
	assert _places(diags) == expected


def test_alias_in_one_module_of_an_interface_in_another(tmp_path: Path) -> None:
	"""The message has the module that declares the interface: through a local private alias, an alias of an alias of a third module, and a re-export."""
	rc, diags, _ = _build(tmp_path, {
		"main.drift": f"""module main;
import b as q;
import c as r;
type Mine = q.A;
pub interface J : Mine {{ }}
pub interface K : q.A {{ }}
pub interface L : r.A {{ }}
pub interface M : r.I {{ }}
{_MAIN}""",
		"b.drift": "module b;\nimport z as z;\nexport { A };\npub type A = z.I;\n",
		"c.drift": "module c;\nimport b as b;\nimport z as z;\nexport { b.*, z.* };\n",
		"z.drift": "module z;\nexport { I };\npub interface I { fn i(self: &Self) nothrow -> Int }\n",
	})
	assert rc != 0
	# `M` names the re-exported interface itself: no error.
	assert _places(diags) == [
		("main.drift", 5, 19, _use("Mine", "z::I")),
		("main.drift", 6, 19, _use("A", "z::I")),
		("main.drift", 7, 19, _use("A", "z::I")),
	]


def test_alias_cycle_as_a_parent(tmp_path: Path) -> None:
	rc, diags, _ = _build(tmp_path, {"main.drift": f"module main;\npub type A = B;\npub type B = A;\npub interface J : A {{ }}\n{_MAIN}"})
	assert rc != 0
	assert _places(diags) == [("main.drift", 4, 19, _not_an_interface("A"))]


def test_alias_from_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	empty = tmp_path / "empty"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	rc, diags = _driftc(tmp_path / "klib", {
		"klib/a.drift": "module klib.a;\nimport klib.z as z;\nexport { A, GA, one };\npub type A = z.I;\npub type GA<T> = z.G<T>;\npub fn one() nothrow -> Int { return 1; }\n",
		"klib/z.drift": f"module klib.z;\nexport {{ I, G }};\n{_INTERFACES}",
	}, *std, "--emit-package", str(pkgs / "klib.dmp"), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, diags
	rc, diags, _ = _build(tmp_path, {"main.drift": f"module main;\nimport klib.a as q;\npub interface J : q.A {{ }}\npub interface K : q.GA<Int> {{ }}\n{_MAIN}"}, *std, "--package-root", str(pkgs), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkgs))
	assert rc != 0
	assert _places(diags) == [
		("main.drift", 3, 19, _use("A", "klib.z::I")),
		("main.drift", 4, 19, _use("GA", "klib.z::G")),
	]


@pytest.mark.parametrize("where", ["main", "a", "z"])
def test_named_interface_runs_and_aliases_stay_usable(tmp_path: Path, where: str) -> None:
	"""The parents are the interfaces the errors name; `N`, an alias, is a type argument of one, and values have aliases as types."""
	body = """
pub interface J : q.I { fn j(self: &Self) nothrow -> Int }
pub interface K : q.G<q.N> { fn k(self: &Self) nothrow -> Int }
pub struct W { pub t: Int }
pub struct X { pub t: Int }
implement J for W { pub fn i(self: &W) nothrow -> Int { return 30; } pub fn j(self: &W) nothrow -> Int { return self.t; } }
implement K for X { pub fn g(self: &X, x: Int) nothrow -> Int { return x + 1; } pub fn k(self: &X) nothrow -> Int { return self.t; } }
pub fn main() nothrow -> Int {
	val w = W(t = 2);
	val j: J = w;
	if j.i() + j.j() != 32 { return 1; }
	val a: q.AA = move j;
	if a.i() != 30 { return 2; }
	val x = X(t = 3);
	val k: K = x;
	if k.g(4) + k.k() != 8 { return 3; }
	val g: q.GInt = move k;
	return g.g(41);
}
"""
	if where == "main":
		files = {"main.drift": f"module main;\n{body}{_INTERFACES}{_ALIASES}".replace("q.", "")}
	else:
		files = {
			"main.drift": f"module main;\nimport {where} as q;\n{body}",
			f"{where}.drift": f"module {where};\nexport {{ I, G, AA, GInt, N }};\n{_INTERFACES}{_ALIASES}",
		}
	rc, diags, out_bin = _build(tmp_path, files)
	assert rc == 0, diags
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1000:])
