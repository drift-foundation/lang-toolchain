# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Types in an interface method signature are named through the import aliases of the interface's module.

`pub interface Mk { fn mk(self: &Self) nothrow -> c.Callback0<Int> }` read the
return type as an unqualified `Callback0`: the alias was not resolved and then
dropped. With a type of that name in the interface's module, or with two
imported modules that both have one, the method had the wrong type. A name that
the module does not export was reported without a position, or not at all.

The aliases below differ from the last segment of the module name, and differ
between the interface's module and the module that implements it, so a signature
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

# Each module declares a type with the name of the aliased one: `Callback0`, `Arc`.
_SAME_NAME = {
	"return": """
pub struct Callback0<T> { pub v: T }
pub interface Mk { fn mk(self: &Self) nothrow -> c.Callback0<Int> }
implement Mk for W { pub fn mk(self: &W) nothrow -> c.Callback0<Int> { return c.callback0(| | nothrow => { return 42; }); } }
pub fn main() nothrow -> Int { val w = W(t = 1); val m: Mk = w; val cb = m.mk(); return cb.call(); }
""",
	# Both types in one signature: the own one is still the unqualified name.
	"parameter": """
pub struct Callback0<T> { pub v: T }
pub interface Use { fn use_it(self: &Self, cb: c.Callback0<Int>, own: Callback0<Int>) nothrow -> Int }
implement Use for W { pub fn use_it(self: &W, cb: c.Callback0<Int>, own: Callback0<Int>) nothrow -> Int { return cb.call() + own.v + self.t; } }
pub fn main() nothrow -> Int { val w = W(t = 1); val u: Use = w; return u.use_it(c.callback0(| | nothrow => { return 40; }), Callback0(v = 1)); }
""",
	"nested_type_arguments": """
pub struct Arc<T> { pub v: T }
pub interface Many {
	fn all(self: &Self) nothrow -> Array<c.Arc<Int>>;
	fn first(self: &Self, xs: &Array<c.Arc<Int>>) nothrow -> Optional<c.Arc<Int>>
}
implement Many for W {
	pub fn all(self: &W) nothrow -> Array<c.Arc<Int>> { var a: Array<c.Arc<Int>> = []; a.push(c.arc(41)); return move a; }
	pub fn first(self: &W, xs: &Array<c.Arc<Int>>) nothrow -> Optional<c.Arc<Int>> { return Optional::Some(c.arc(*xs[0].get() + self.t)); }
}
pub fn main() nothrow -> Int {
	val w = W(t = 1);
	val m: Many = w;
	val xs = m.all();
	match m.first(xs) { Some(a) => { return *a.get(); }, None => { return 1; } }
}
""",
	"generic_interface": """
pub struct Arc<T> { pub v: T }
pub interface Wrap<T> { fn wrap(self: &Self, v: T) nothrow -> c.Arc<T> }
implement Wrap<Int> for W { pub fn wrap(self: &W, v: Int) nothrow -> c.Arc<Int> { return c.arc(v + self.t); } }
pub fn main() nothrow -> Int { val w = W(t = 1); val m: Wrap<Int> = w; val a = m.wrap(41); return *a.get(); }
""",
	"function_type": """
pub struct Arc<T> { pub v: T }
fn read(a: c.Arc<Int>) nothrow -> Int { return *a.get(); }
pub interface Run { fn run(self: &Self, f: Fn(c.Arc<Int>) nothrow -> Int) nothrow -> Int }
implement Run for W { pub fn run(self: &W, f: Fn(c.Arc<Int>) nothrow -> Int) nothrow -> Int { return f(c.arc(41)) + self.t; } }
pub fn main() nothrow -> Int { val w = W(t = 1); val r: Run = w; return r.run(read); }
""",
	# Unqualified names: the prelude, an alias and types of the interface's module, a type parameter.
	"unqualified_names": """
type Ints = Array<Int>;
pub struct Arc<T> { pub v: T }
pub variant Pick { Yes(n: Int), No }
pub interface Use<T> { fn use_it(self: &Self, xs: &Ints, a: &Arc<T>, p: Optional<Pick>, s: &String) nothrow -> Optional<Arc<c.Arc<T>>> }
implement Use<Int> for W {
	pub fn use_it(self: &W, xs: &Ints, a: &Arc<Int>, p: Optional<Pick>, s: &String) nothrow -> Optional<Arc<c.Arc<Int>>> {
		val n = match p { Some(k) => { match k { Yes(m) => { m }, No => { 0 } } }, None => { 0 } };
		return Optional::Some(Arc(v = c.arc(xs.len + a.v + n + self.t)));
	}
}
pub fn main() nothrow -> Int {
	val w = W(t = 1);
	val u: Use<Int> = w;
	val xs: Ints = [1, 2];
	match u.use_it(xs, Arc<type Int>(v = 30), Optional::Some(Pick::Yes(9)), "s") { Some(b) => { return *b.v.get(); }, None => { return 1; } }
}
""",
	"inherited_method": """
pub struct Arc<T> { pub v: T }
pub interface Base { fn base(self: &Self) nothrow -> c.Arc<Int> }
pub interface Derived : Base { fn more(self: &Self, a: c.Arc<Int>) nothrow -> Int }
implement Derived for W {
	pub fn base(self: &W) nothrow -> c.Arc<Int> { return c.arc(41); }
	pub fn more(self: &W, a: c.Arc<Int>) nothrow -> Int { return *a.get() + self.t; }
}
pub fn main() nothrow -> Int { val w = W(t = 1); val d: Derived = w; return d.more(d.base()); }
""",
}


@pytest.mark.parametrize("name", list(_SAME_NAME))
def test_own_type_with_the_name_of_an_aliased_one(tmp_path: Path, name: str) -> None:
	_assert_runs_42(_build(tmp_path, {"main.drift": _HEAD + _SAME_NAME[name]}))


# Two imported modules have a `P` and the interface's module has none: the alias says which one is meant.
_LEFT = "module klib.left;\nexport { P };\npub struct P { pub x: Int }\n"
_RIGHT = {
	"two_structs": "module klib.right;\nexport { P };\npub struct P { pub y: Int }\n",
	"struct_and_variant": "module klib.right;\nexport { P };\npub variant P { Num(y: Int), Nothing }\n",
}
_TWO_MODULES_APP = """\
module main;
import klib.left as a;
import klib.right as z;
pub struct W { pub t: Int }
pub interface Swap { fn there(self: &Self, p: a.P) nothrow -> z.P; fn back(self: &Self, p: z.P) nothrow -> a.P }
implement Swap for W {
	pub fn there(self: &W, p: a.P) nothrow -> z.P { return MAKE; }
	pub fn back(self: &W, p: z.P) nothrow -> a.P { return a.P(x = READ); }
}
pub fn main() nothrow -> Int { val w = W(t = 1); val s: Swap = w; return s.back(s.there(a.P(x = 41))).x + 1; }
"""
_TWO_MODULES = {
	"two_structs": ("z.P(y = p.x)", "p.y"),
	"struct_and_variant": ("z.P::Num(p.x)", "match p { Num(y) => { y }, Nothing => { 0 } }"),
}


@pytest.mark.parametrize("name", list(_RIGHT))
def test_two_imported_modules_have_a_type_of_that_name(tmp_path: Path, name: str) -> None:
	make, read = _TWO_MODULES[name]
	app = _TWO_MODULES_APP.replace("MAKE", make).replace("READ", read)
	_assert_runs_42(_build(tmp_path, {"klib/left.drift": _LEFT, "klib/right.drift": _RIGHT[name], "main.drift": app}))


# The interface's module calls the module of `Point` `g` and has an own `Point` and `S`. The implementing module uses `g`
# for std.core, and its own `Point` is a third type. In `g.Box<S>` the unqualified `S` is the one of the interface's module.
_GEO = """\
module klib.geo;
export { Point, Box, S };
pub struct Point { pub x: Int, pub y: Int }
pub struct Box<T> { pub v: T }
pub struct S { pub theirs: Int }
"""

_SHAPES = """\
module klib.shapes;
import std.core as c;
import klib.geo as g;
export { Point, S, Shape, total };
pub struct Point { pub w: Int }
pub struct S { pub inner: Int }
pub struct Callback0<T> { pub v: T }
pub interface Shape {
	fn at(self: &Self, p: g.Point, own: Point) nothrow -> g.Point;
	fn corners(self: &Self) nothrow -> Array<g.Point>;
	fn area(self: &Self, scale: c.Callback1<Int, Int>) nothrow -> c.Callback0<Int>;
	fn boxed(self: &Self, b: g.Box<S>) nothrow -> g.Box<S>
}
pub fn total(s: &Shape) nothrow -> Int {
	val p = s.at(g.Point(x = 1, y = 2), Point(w = 1));
	val ps = s.corners();
	val cb = s.area(c.callback1(|n: Int| nothrow => { return n * 2; }));
	val b = s.boxed(g.Box<type S>(v = S(inner = 5)));
	return p.x + p.y + ps[0].x + cb.call() + b.v.inner;
}
"""

_APP = """\
module main;
import std.core as g;
import klib.geo as geometry;
import klib.shapes as s;
pub struct Point { pub z: Int }
pub struct S { pub mine: Int }
pub struct Sq { pub side: Int }
implement s.Shape for Sq {
	pub fn at(self: &Sq, p: geometry.Point, own: s.Point) nothrow -> geometry.Point { return geometry.Point(x = p.x + self.side, y = p.y + own.w); }
	pub fn corners(self: &Sq) nothrow -> Array<geometry.Point> { return [geometry.Point(x = self.side, y = 0)]; }
	pub fn area(self: &Sq, scale: g.Callback1<Int, Int>) nothrow -> g.Callback0<Int> { val n = scale.call(self.side * self.side); return g.callback0(| | captures(copy n) nothrow => { return n; }); }
	pub fn boxed(self: &Sq, b: geometry.Box<s.S>) nothrow -> geometry.Box<s.S> { return move b; }
}
pub fn main() nothrow -> Int {
	val sq = Sq(side = 3);
	val shape: s.Shape = sq;
	val cb = shape.area(g.callback1(|n: Int| nothrow => { return n + 1; }));
	val p = shape.at(geometry.Point(x = 0, y = 2), s.Point(w = 4));
	val b = shape.boxed(geometry.Box<type s.S>(v = s.S(inner = 7)));
	if cb.call() != 10 or p.x + p.y != 9 or b.v.inner != 7 { return 1; }
	return s.total(shape) + 9;
}
"""


def test_interface_from_another_module(tmp_path: Path) -> None:
	_assert_runs_42(_build(tmp_path, {"klib/geo.drift": _GEO, "klib/shapes.drift": _SHAPES, "main.drift": _APP}))


def test_interface_from_a_package(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	std = ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]
	pkg = tmp_path / "pkgs" / "klib.dmp"
	pkg.parent.mkdir()
	rc, diags = _driftc(*_write(tmp_path / "lib", {"klib/geo.drift": _GEO, "klib/shapes.drift": _SHAPES}), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, diags
	_assert_runs_42(_build(tmp_path, {"main.drift": _APP}, *std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent)))


# ── Rejected ───────────────────────────────────────────────────────
_OWN_ARC = "pub struct Arc<T> { pub v: T }\n"
_MISMATCH = {
	"own_type_returned_for_the_aliased_one": (
		_OWN_ARC + "pub interface Mk { fn mk(self: &Self) nothrow -> c.Arc<Int> }\nimplement Mk for W { pub fn mk(self: &W) nothrow -> Arc<Int> { return Arc(v = 1); } }\n",
		"E_INTERFACE_METHOD_RETURN_MISMATCH", "return type expects std.core.arc.Arc<Int> but got Arc<Int>",
	),
	"aliased_type_returned_for_the_own_one": (
		_OWN_ARC + "pub interface Mk { fn mk(self: &Self) nothrow -> Arc<Int> }\nimplement Mk for W { pub fn mk(self: &W) nothrow -> c.Arc<Int> { return c.arc(1); } }\n",
		"E_INTERFACE_METHOD_RETURN_MISMATCH", "return type expects Arc<Int> but got std.core.arc.Arc<Int>",
	),
	"own_type_taken_for_the_aliased_one": (
		_OWN_ARC + "pub interface Mk { fn mk(self: &Self, v: Array<c.Arc<Int>>) nothrow -> Int }\nimplement Mk for W { pub fn mk(self: &W, v: Array<Arc<Int>>) nothrow -> Int { return 1; } }\n",
		"E_INTERFACE_METHOD_PARAM_MISMATCH", "parameter 'v' expects Array<std.core.arc.Arc<Int>> but got Array<Arc<Int>>",
	),
}


@pytest.mark.parametrize("name", list(_MISMATCH))
def test_implementation_with_the_other_type_is_rejected(tmp_path: Path, name: str) -> None:
	body, code, message = _MISMATCH[name]
	rc, diags, _ = _build(tmp_path, {"main.drift": _HEAD + body + "pub fn main() nothrow -> Int { return 0; }\n"})
	errors = [d for d in diags if d.get("severity") == "error"]
	assert rc != 0 and [e.get("code") for e in errors] == [code], diags
	assert message in errors[0]["message"], errors


# An import binds a module, not its types (spec 7.1): an unqualified name is the prelude's or a type of the interface's
# module, never the one of an imported module, whether one or two of them have it. `right` declares a variant, so the
# struct of `left` is not the only type of that name but was the first one found.
@pytest.mark.parametrize("imports", ["import klib.left as a;\n", "import klib.left as a;\nimport klib.right as z;\n"], ids=["one_module", "two_modules"])
@pytest.mark.parametrize("params, ret, value, code, message", [
	("", "{}", "a.P(x = 1)", "E_INTERFACE_METHOD_RETURN_MISMATCH", "return type expects P but got klib.left.P"),
	(", v: &Array<{}>", "Int", "1", "E_INTERFACE_METHOD_PARAM_MISMATCH", "parameter 'v' expects Ref<Array<P>> but got Ref<Array<klib.left.P>>"),
], ids=["return", "nested_parameter"])
def test_unqualified_name_is_not_a_type_of_an_imported_module(tmp_path: Path, imports: str, params: str, ret: str, value: str, code: str, message: str) -> None:
	files = {"klib/left.drift": _LEFT, "klib/right.drift": _RIGHT["struct_and_variant"]}
	files["main.drift"] = "module main;\n" + imports + "pub struct W { pub t: Int }\n" + (
		f"pub interface Mk {{ fn mk(self: &Self{params.format('P')}) nothrow -> {ret.format('P')} }}\n"
		f"implement Mk for W {{ pub fn mk(self: &W{params.format('a.P')}) nothrow -> {ret.format('a.P')} {{ return {value}; }} }}\n"
		"pub fn main() nothrow -> Int { return 0; }\n"
	)
	rc, diags, _ = _build(tmp_path, files)
	errors = [d for d in diags if d.get("severity") == "error"]
	assert rc != 0 and [e.get("code") for e in errors] == [code], diags
	assert message in errors[0]["message"], errors


# Reported at the type in the interface, also when nothing implements it, as in a function signature.
@pytest.mark.parametrize("signature, at, message", [
	("fn mk(self: &Self) nothrow -> c.Nope", "c.Nope", "module 'std.core' does not export type 'Nope'"),
	("fn mk(self: &Self, v: c.Nope) nothrow -> Int", "c.Nope", "module 'std.core' does not export type 'Nope'"),
	("fn mk(self: &Self, v: Array<nope.Arc<Int>>) nothrow -> Int", "nope.Arc", "unknown module alias 'nope' in type reference 'nope.Arc'"),
], ids=["return", "parameter", "unknown_alias"])
def test_unknown_type_is_reported_where_a_function_reports_it(tmp_path: Path, signature: str, at: str, message: str) -> None:
	found = []
	for kind, line in (("interface", "\t" + signature), ("function", "\t" + signature.replace("self: &Self", "own: &W") + " { return 0; }")):
		text = _HEAD + ("pub interface Mk {\n" + line + "\n}\n" if kind == "interface" else "\n" + line + "\n") + "pub fn main() nothrow -> Int { return 0; }\n"
		root = tmp_path / kind
		root.mkdir()
		rc, diags, _ = _build(root, {"main.drift": text})
		errors = [d for d in diags if d.get("severity") == "error"]
		assert rc != 0 and len(errors) == 1, (kind, diags)
		assert message in errors[0]["message"], (kind, errors)
		assert errors[0].get("line") == 5, (kind, errors)
		# The position is relative to the spelled type: `own: &W` is not as long as `self: &Self`.
		found.append((errors[0].get("code"), errors[0]["message"], errors[0].get("column") - line.index(at)))
	assert found[0] == found[1], found
