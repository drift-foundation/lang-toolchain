# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Types in a trait method signature are named through the import aliases of the trait's module.

`trait Mk { fn mk(self: Self) nothrow -> core.Callback0<Int> }` and an
implementation with the same text were reported as different types: the alias
`core` was resolved in the implementation but not in the trait, so the trait
declared a type `main.Callback0` that does not exist. The same held for
parameters, for type arguments, for a call through a type parameter bounded by
the trait, and for a trait from another module or package.

The aliases below differ from the last segment of the module name, and differ
between the trait's module and the module that implements it, so a signature
read with the wrong module's aliases cannot pass by accident. Every accepted
program is compiled, linked and run.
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


_HEAD = "module main;\nimport std.core as c;\npub struct W { pub t: Int }\n"

# Trait and implementation in one module.
_ONE_MODULE = {
	"return": """
use trait Mk;
trait Mk { fn mk(self: Self) nothrow -> c.Callback0<Int> }
implement Mk for W { fn mk(self: W) nothrow -> c.Callback0<Int> { return c.callback0(| | nothrow => { return 42; }); } }
pub fn main() nothrow -> Int { val w = W(t = 1); val cb = Mk::mk(move w); return cb.call(); }
""",
	"parameter": """
use trait Use;
trait Use { fn use_it(self: &Self, cb: c.Callback0<Int>) nothrow -> Int }
implement Use for W { fn use_it(self: &W, cb: c.Callback0<Int>) nothrow -> Int { return cb.call() + self.t; } }
pub fn main() nothrow -> Int { val w = W(t = 1); return w.use_it(c.callback0(| | nothrow => { return 41; })); }
""",
	"nested_type_arguments": """
use trait Many;
trait Many {
	fn all(self: &Self) nothrow -> Array<c.Callback0<Int>>;
	fn first(self: &Self, cbs: &Array<c.Callback0<Int>>) nothrow -> Optional<c.Arc<Int>>
}
implement Many for W {
	fn all(self: &W) nothrow -> Array<c.Callback0<Int>> { var a: Array<c.Callback0<Int>> = []; a.push(c.callback0(| | nothrow => { return 42; })); return move a; }
	fn first(self: &W, cbs: &Array<c.Callback0<Int>>) nothrow -> Optional<c.Arc<Int>> { return Optional::Some(c.arc(cbs.len + 41)); }
}
pub fn main() nothrow -> Int {
	val w = W(t = 1);
	val cbs = w.all();
	match w.first(cbs) { Some(a) => { return *a.get(); }, None => { return 1; } }
}
""",
	"generic_trait": """
use trait Wrap;
trait Wrap<T> { fn wrap(self: &Self, v: T) nothrow -> c.Result<T, c.Arc<T>> }
implement Wrap<Int> for W { fn wrap(self: &W, v: Int) nothrow -> c.Result<Int, c.Arc<Int>> { return c.Result::Ok(v + self.t); } }
pub fn main() nothrow -> Int { val w = W(t = 2); match w.wrap(40) { Ok(n) => { return n; }, Err(_) => { return 1; } } }
""",
	"call_through_a_bound": """
use trait Mk;
trait Mk { fn mk(self: &Self, cb: c.Callback0<Int>) nothrow -> c.Callback0<Int> }
implement Mk for W { fn mk(self: &W, cb: c.Callback0<Int>) nothrow -> c.Callback0<Int> { return move cb; } }
fn dot<T>(w: &T) nothrow -> Int require T is Mk { val cb = w.mk(c.callback0(| | nothrow => { return 40; })); return cb.call(); }
fn ufcs<T>(w: &T) nothrow -> Int require T is Mk { val cb = Mk::mk(w, c.callback0(| | nothrow => { return 2; })); return cb.call(); }
pub fn main() nothrow -> Int { val w = W(t = 1); return dot<type W>(w) + ufcs<type W>(w); }
""",
	# An own type with the name of the aliased one is not what the trait means.
	"own_type_with_the_same_name": """
use trait Mk;
pub struct Callback0<T> { pub v: T }
trait Mk { fn mk(self: &Self, own: Callback0<Int>) nothrow -> c.Callback0<Int> }
implement Mk for W { fn mk(self: &W, own: Callback0<Int>) nothrow -> c.Callback0<Int> { val n = own.v; return c.callback0(| | captures(copy n) nothrow => { return n; }); } }
pub fn main() nothrow -> Int { val w = W(t = 1); val cb = w.mk(Callback0(v = 42)); return cb.call(); }
""",
}


@pytest.mark.parametrize("name", list(_ONE_MODULE))
def test_aliased_types_in_a_trait_method_compile_and_run(tmp_path: Path, name: str) -> None:
	_assert_runs_42(_build(tmp_path, {"main.drift": _HEAD + _ONE_MODULE[name]}))


# The trait's module calls std.core `c` and the module of `Point` `g`. The implementing module uses `g` for std.core, and
# its own `Point` is another type.
_GEO = """\
module klib.geo;
export { Point };
pub struct Point { pub x: Int, pub y: Int }
"""

_TRAITS = """\
module klib.traits;
import std.core as c;
import klib.geo as g;
use trait Shape;
export { Shape, total };
pub trait Shape {
	fn at(self: &Self, p: g.Point) nothrow -> g.Point;
	fn corners(self: &Self) nothrow -> Array<g.Point>;
	fn area(self: &Self, scale: c.Callback1<Int, Int>) nothrow -> c.Callback0<Int>
}
pub fn total<T>(s: &T) nothrow -> Int require T is Shape {
	val p = s.at(g.Point(x = 1, y = 2));
	val ps = s.corners();
	val cb = s.area(c.callback1(|n: Int| nothrow => { return n * 2; }));
	return p.x + p.y + ps[0].x + cb.call();
}
"""

_APP = """\
module main;
import std.core as g;
import klib.geo as geometry;
import klib.traits as t;
use trait t.Shape;
pub struct Point { pub z: Int }
pub struct Sq { pub side: Int }
implement t.Shape for Sq {
	pub fn at(self: &Sq, p: geometry.Point) nothrow -> geometry.Point { return geometry.Point(x = p.x + self.side, y = p.y); }
	pub fn corners(self: &Sq) nothrow -> Array<geometry.Point> { return [geometry.Point(x = self.side, y = 0)]; }
	pub fn area(self: &Sq, scale: g.Callback1<Int, Int>) nothrow -> g.Callback0<Int> { val n = scale.call(self.side * self.side); return g.callback0(| | captures(copy n) nothrow => { return n; }); }
}
pub fn main() nothrow -> Int {
	val s = Sq(side = 3);
	val cb = s.area(g.callback1(|n: Int| nothrow => { return n + 1; }));
	val p = s.at(geometry.Point(x = 0, y = 2));
	if cb.call() != 10 or p.x + p.y != 5 { return 1; }
	return t.total<type Sq>(s) + 15;
}
"""


def test_trait_from_another_module(tmp_path: Path) -> None:
	_assert_runs_42(_build(tmp_path, {"klib/geo.drift": _GEO, "klib/traits.drift": _TRAITS, "main.drift": _APP}))


# An unqualified type argument of an imported generic is a type of the trait's module, not of the generic's module.
# `S` is declared in all three modules, with different fields.
_BOX = """\
module klib.box;
export { Box, S };
pub struct Box<T> { pub v: T }
pub struct S { pub theirs: Int }
"""

_LOCAL_ARGUMENT_HEAD = """\
module main;
import klib.box as l;
use trait Echo;
pub struct S { pub mine: Int }
pub struct W { pub t: Int }
trait Echo { fn echo(self: &Self, x: l.Box<S>, y: Array<l.Box<S>>) nothrow -> l.Box<S> }
"""

_LOCAL_ARGUMENT = _LOCAL_ARGUMENT_HEAD + """\
implement Echo for W { fn echo(self: &W, x: l.Box<S>, y: Array<l.Box<S>>) nothrow -> l.Box<S> { return move x; } }
pub fn main() nothrow -> Int { val w = W(t = 1); val b = w.echo(l.Box<type S>(v = S(mine = 42)), []); return b.v.mine; }
"""

_ECHO_LIB = """\
module klib.echo;
import klib.box as b;
export { S, Echo };
pub struct S { pub inner: Int }
pub trait Echo { fn echo(self: &Self, x: b.Box<S>) nothrow -> b.Box<S> }
"""

_ECHO_APP = """\
module main;
import klib.box as l;
import klib.echo as e;
use trait e.Echo;
pub struct S { pub mine: Int }
pub struct W { pub t: Int }
implement e.Echo for W { pub fn echo(self: &W, x: l.Box<e.S>) nothrow -> l.Box<e.S> { return move x; } }
pub fn main() nothrow -> Int { val w = W(t = 1); val b = w.echo(l.Box<type e.S>(v = e.S(inner = 42))); return b.v.inner; }
"""


def test_local_argument_of_an_imported_generic(tmp_path: Path) -> None:
	_assert_runs_42(_build(tmp_path, {"klib/box.drift": _BOX, "main.drift": _LOCAL_ARGUMENT}))


def test_local_argument_of_an_imported_generic_in_a_trait_from_another_module(tmp_path: Path) -> None:
	_assert_runs_42(_build(tmp_path, {"klib/box.drift": _BOX, "klib/echo.drift": _ECHO_LIB, "main.drift": _ECHO_APP}))


@pytest.mark.parametrize("x, y, ret, code, message", [
	("l.Box<l.S>", "Array<l.Box<S>>", "l.Box<S>", "E_TRAIT_METHOD_PARAM_MISMATCH", "parameter 2 expects klib.box.Box<S> but got klib.box.Box<klib.box.S>"),
	("l.Box<S>", "Array<l.Box<l.S>>", "l.Box<S>", "E_TRAIT_METHOD_PARAM_MISMATCH", "parameter 3 expects Array<klib.box.Box<S>> but got Array<klib.box.Box<klib.box.S>>"),
	("l.Box<S>", "Array<l.Box<S>>", "l.Box<l.S>", "E_TRAIT_METHOD_RETURN_MISMATCH", "return type expects klib.box.Box<S> but got klib.box.Box<klib.box.S>"),
], ids=["parameter", "nested_parameter", "return"])
def test_same_named_argument_from_the_generics_module_is_rejected(tmp_path: Path, x: str, y: str, ret: str, code: str, message: str) -> None:
	value = "l.Box<type S>(v = S(mine = 1))" if ret == "l.Box<S>" else "l.Box<type l.S>(v = l.S(theirs = 1))"
	impl = f"implement Echo for W {{ fn echo(self: &W, x: {x}, y: {y}) nothrow -> {ret} {{ return {value}; }} }}\n"
	rc, diags, _ = _build(tmp_path, {"klib/box.drift": _BOX, "main.drift": _LOCAL_ARGUMENT_HEAD + impl + "pub fn main() nothrow -> Int { return 0; }\n"})
	errors = [d for d in diags if d.get("severity") == "error"]
	assert rc != 0 and [e.get("code") for e in errors] == [code], diags
	assert message in errors[0]["message"], errors


@pytest.mark.parametrize("lib, app", [
	({"klib/geo.drift": _GEO, "klib/traits.drift": _TRAITS}, _APP),
	({"klib/box.drift": _BOX, "klib/echo.drift": _ECHO_LIB}, _ECHO_APP),
], ids=["shapes", "local_argument_of_an_imported_generic"])
def test_trait_from_a_package(stdlib_package: "StdlibPackage", tmp_path: Path, lib: dict[str, str], app: str) -> None:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkg = tmp_path / "pkgs" / "klib.dmp"
	pkg.parent.mkdir()
	rc, diags = _driftc(*_write(tmp_path / "lib", lib), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, diags
	_assert_runs_42(_build(tmp_path, {"main.drift": app}, *std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent)))


# ── Still rejected ─────────────────────────────────────────────────
_REJECTED = {
	"return": (
		"trait Mk { fn mk(self: &Self) nothrow -> c.Arc<Int> }\nimplement Mk for W { fn mk(self: &W) nothrow -> c.Arc<Bool> { return c.arc(true); } }\n",
		"E_TRAIT_METHOD_RETURN_MISMATCH", "return type expects std.core.arc.Arc<Int> but got std.core.arc.Arc<Bool>",
	),
	"parameter": (
		"trait Mk { fn mk(self: &Self, v: Array<c.Arc<Int>>) nothrow -> Int }\nimplement Mk for W { fn mk(self: &W, v: Array<c.Arc<Bool>>) nothrow -> Int { return 1; } }\n",
		"E_TRAIT_METHOD_PARAM_MISMATCH", "parameter 2 expects Array<std.core.arc.Arc<Int>> but got Array<std.core.arc.Arc<Bool>>",
	),
	"own_type_with_the_same_name": (
		"pub struct Arc<T> { pub v: T }\ntrait Mk { fn mk(self: &Self) nothrow -> c.Arc<Int> }\nimplement Mk for W { fn mk(self: &W) nothrow -> Arc<Int> { return Arc(v = 1); } }\n",
		"E_TRAIT_METHOD_RETURN_MISMATCH", "return type expects std.core.arc.Arc<Int> but got",
	),
	# Reported at the trait also when nothing implements it, as in a function signature.
	"type_the_module_does_not_export": ("trait Mk { fn mk(self: &Self) nothrow -> c.Nope }\n", None, "module 'std.core' does not export type 'Nope'"),
	"unknown_alias": ("trait Mk { fn mk(self: &Self, v: Array<nope.Arc<Int>>) nothrow -> Int }\n", None, "unknown module alias 'nope' in type reference 'nope.Arc'"),
}


@pytest.mark.parametrize("name", list(_REJECTED))
def test_wrong_types_in_a_trait_method_stay_rejected(tmp_path: Path, name: str) -> None:
	body, code, message = _REJECTED[name]
	rc, diags, _ = _build(tmp_path, {"main.drift": _HEAD + body + "pub fn main() nothrow -> Int { return 0; }\n"})
	errors = [d for d in diags if d.get("severity") == "error"]
	assert rc != 0 and len(errors) == 1, diags
	assert message in errors[0]["message"], errors
	if code is not None:
		assert errors[0].get("code") == code, errors
	assert errors[0].get("line") == (_HEAD + body)[:(_HEAD + body).index("trait Mk")].count("\n") + (2 if code else 1), errors
