# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Whether a type is Copy does not depend on whether its impls come from source or from a package (spec §4.3).

A consumer reads the impls of a package from its metadata.  Their type variables took the display name of the shared type
table, not the name the impl gives them: `implement<T> Copy for &T` was keyed as `Ref<T0>` as soon as a second package had
brought the variable in, and `implement<U> Copy for Pair<U>` as `Pair<T>`, after `struct Pair<T>`.  Neither matched
anything, so `Optional<&T>` was not Copy and a by-value `match` on such a field was an error (std.json has six of them).
With two parameters swapped, the `require` was asked about the wrong one, and a type without the bound was accepted.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

if TYPE_CHECKING:
	from lang.tests.driver.conftest import StdlibPackage

ROOT = Path(__file__).resolve().parents[3]

_LIB = """module klib;
import std.core as core;
export { Cursor, Pair, Marked, Mark, over, need_copy, need_mark };
pub struct Cursor<T> { pub node: Optional<&T> }
implement<T> Cursor<T> {
	pub fn has(self: &Cursor<T>) nothrow -> Int { return match self.node { Some(_) => { 1 }, None => { 0 } }; }
	pub fn node_or(self: &Cursor<T>, other: &T) nothrow -> Optional<&T> { return match self.node { Some(n) => { Optional<&T>::Some(n) }, None => { Optional<&T>::Some(other) } }; }
	pub fn again(self: &Cursor<T>) nothrow -> Optional<&T> { val r = &self.node; return copy r; }
}
pub fn over<T>(r: &T) nothrow -> Cursor<T> { return Cursor<type T>(node = Optional<&T>::Some(r)); }
pub struct Pair<T> { pub a: T, pub b: T }
implement<U> core.Copy for Pair<U> require U is core.Copy {}
pub trait Mark {}
pub struct Marked<A, B> { pub a: A, pub b: B }
implement<B, A> Mark for Marked<B, A> require B is core.Copy {}
pub fn need_copy<T>(x: &T) nothrow -> Int require T is core.Copy { val a = *x; val b = a; return 1; }
pub fn need_mark<T>(x: &T) nothrow -> Int require T is Mark { return 1; }
"""

_PRE = """module main;
import std.core as core;
import std.mem as mem;
import klib as k;
pub struct Res { pub n: Int }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { } }
"""


def _driftc(*args: str) -> tuple[int, list[dict]]:
	out = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", *args, "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	return out.returncode, json.loads(out.stdout).get("diagnostics", [])


def _package_args(tmp_path: Path, std: "StdlibPackage") -> list[str]:
	"""Builds `klib` as a package on the packaged stdlib; the options that make a consumer of both."""
	lib, pkg, empty = tmp_path / "lib" / "klib.drift", tmp_path / "pkgs" / "klib.dmp", tmp_path / "empty_stdlib"
	for p in (lib.parent, pkg.parent, empty):
		p.mkdir()
	lib.write_text(_LIB, encoding="utf-8")
	std_args = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(std.pkg_root), "--dep", f"std@{std.version}", "--trust-store", str(std.trust_path), "--dev-core-trust-store", str(std.trust_path)]
	rc, diags = _driftc("-M", str(lib.parent), str(lib), *std_args, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, diags
	return [*std_args, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent)]


def _source_args(tmp_path: Path) -> list[str]:
	lib = tmp_path / "src" / "klib.drift"
	lib.parent.mkdir()
	lib.write_text(_LIB, encoding="utf-8")
	return ["--stdlib-root", str(ROOT / "stdlib"), "-M", str(lib.parent), str(lib)]


def _build(tmp_path: Path, name: str, functions: str, args: list[str]) -> tuple[int, list[dict], Path]:
	src = tmp_path / name / "main.drift"
	src.parent.mkdir()
	src.write_text(_PRE + functions, encoding="utf-8")
	rc, diags = _driftc("-M", str(src.parent), *args, str(src), "--entry", "main::main", "-o", str(src.parent / "bin"))
	return rc, diags, src.parent / "bin"


_RUNS = """fn pick(c: &k.Cursor<Res>, other: &Res) nothrow -> Int { return match c.node_or(other) { Some(x) => { x.n }, None => { 0 } }; }
pub fn main() nothrow -> Int {
	val r = Res(n = 40); val other = Res(n = 100);
	val c = k.over<type Res>(r);
	val none = k.Cursor<type Res>(node = Optional<&Res>::None());
	val again = match c.again() { Some(x) => { x.n }, None => { 0 } };
	val p = k.Pair<type String>(a = "a" + "b", b = "c"); val q = p;
	val sum = c.has() + none.has() + pick(c, other) + pick(none, other) + again + p.a.byte_length() + q.b.byte_length();
	return sum - 142;
}
"""


@pytest.mark.parametrize("packaged", [True, False], ids=["package", "source"])
def test_package_template_matches_an_optional_reference_through_self(stdlib_package: "StdlibPackage", tmp_path: Path, packaged: bool) -> None:
	args = _package_args(tmp_path, stdlib_package) if packaged else _source_args(tmp_path)
	rc, diags, out_bin = _build(tmp_path, "app", _RUNS, args)
	assert rc == 0, diags
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, errors="replace", timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1500:])


_READ_TWICE = "val a = x; val b = x; return 0;"
# (type, is it Copy); one function reads a value of the type twice, another asks for the bound.
_TYPES = [
	("&Res", True),
	("Optional<&Res>", True),
	("Optional<Optional<&Res>>", True),
	("k.Pair<&Res>", True),
	("Optional<k.Pair<&Res>>", True),
	("k.Pair<Optional<&Res>>", True),
	("k.Pair<String>", True),
	("&mut Res", False),
	("Optional<&mut Res>", False),
	("k.Pair<&mut Res>", False),
	("k.Pair<Res>", False),
	("Array<&Res>", False),
]


def _errors(diags: list[dict]) -> tuple[list[tuple[int, str]], list[str]]:
	"""(index of the function, message) of the errors in a body, and the messages about a bound, which have no position.
	Without the package names, which are what differs between the builds."""
	first = _PRE.count("\n") + 1
	errors = {(d["line"], d["message"].replace("__local__::", "").replace("klib::", "").replace("std::", "")) for d in diags if d["severity"] == "error"}
	return sorted((line - first, message) for line, message in errors if line is not None), sorted(message for line, message in errors if line is None)


def test_copy_answers_are_the_same_in_source_and_package_builds(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	reads = [f"fn r{i}(x: {ty}) nothrow -> Int {{ val a = x; val b = x; return 0; }}" for i, (ty, _) in enumerate(_TYPES)]
	bounds = [f"fn b{i}(x: &{ty}) nothrow -> Int {{ return k.need_copy<type {ty}>(x); }}" for i, (ty, _) in enumerate(_TYPES)]
	# The impl calls the first parameter of `Marked<A, B>` `B`, and only that one has to be Copy.
	marks = ["fn m0(x: &k.Marked<Int, Res>) nothrow -> Int { return k.need_mark(x); }", "fn m1(x: &k.Marked<Res, Int>) nothrow -> Int { return k.need_mark(x); }"]
	functions = "\n".join([*reads, *bounds, *marks, "pub fn main() nothrow -> Int { return 0; }", ""])

	from_source = _errors(_build(tmp_path, "from_source", functions, _source_args(tmp_path))[1])
	from_package = _errors(_build(tmp_path, "from_package", functions, _package_args(tmp_path, stdlib_package))[1])
	in_bodies, on_bounds = from_source
	assert [line for line, _ in in_bodies] == [i for i, (_, copy) in enumerate(_TYPES) if not copy], in_bodies
	not_copy = [m for m in on_bounds if " is std.core.copy.Copy " in m]
	assert len(not_copy) == len(in_bodies), on_bounds
	assert [m for m in on_bounds if m not in not_copy] == ["requirement not satisfied: klib.Marked<main.Res, Int> is klib.Mark (required by function 'need_mark')"]
	assert from_package == from_source
