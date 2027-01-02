# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An implementation of a generic interface is checked against the interface.

`implement I<Int> for W` names an instance of `I`; the schema was looked up by
the instance instead of by its base, was not found, and every check was
skipped: a missing method, a wrong signature or an unknown method compiled, and
a call through the interface read a value of one type as another. A header with
a wrong number of type arguments was dropped without a diagnostic.

The valid programs are compiled, linked and run: the type arguments of the
header, the types of the methods and the arguments passed on to a parent must
compare equal however they are written."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]


def _driftc(*args: str) -> tuple[int, list[dict]]:
	out = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", *args, "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300))
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	return out.returncode, json.loads(out.stdout).get("diagnostics", [])


def _build(tmp_path: Path, files: dict[str, str], *extra: str, std: bool = False) -> tuple[int, list[dict], Path]:
	"""Full build. Without `std` the standard library is empty, which is much faster."""
	empty = tmp_path / "empty_std"
	empty.mkdir(parents=True, exist_ok=True)
	paths = []
	for name, text in files.items():
		path = tmp_path / "app" / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
		paths.append(str(path))
	out_bin = tmp_path / "bin"
	rc, diags = _driftc("-M", str(tmp_path / "app"), *paths, "--stdlib-root", str(ROOT / "stdlib" if std else empty), *extra, "--entry", "main::main", "-o", str(out_bin))
	return rc, diags, out_bin


def _assert_runs_42(built: tuple[int, list[dict], Path]) -> None:
	rc, diags, out_bin = built
	assert rc == 0, diags
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1000:])


def _assert_rejected(built: tuple[int, list[dict], Path], expected: list[tuple[str, int, str]], *, file: str = "main.drift") -> None:
	"""`expected`: code, line and a part of the message of every diagnostic, in order."""
	rc, diags, out_bin = built
	assert rc == 1 and not out_bin.exists(), diags
	assert [(d["code"], d["line"], Path(d["file"]).name) for d in diags] == [(code, line, file) for code, line, _ in expected], diags
	for d, (_, _, text) in zip(diags, expected):
		assert text in d["message"], diags


_I = "pub interface I<T> { fn i(self: &Self, x: T) nothrow -> T }\n"
_W = "pub struct W { pub t: Int }\n"
_MAIN = "pub fn main() nothrow -> Int { return 0; }\n"
# A generic parent that takes the second type argument, so arguments of the child cannot stand in for it.
_K = "pub interface K<A, B> : I<B> { fn k(self: &Self, a: A) nothrow -> Int }\n"

MISSING, UNKNOWN, COUNT = "E_INTERFACE_METHOD_MISSING", "E_INTERFACE_METHOD_UNKNOWN", "E_INTERFACE_METHOD_PARAM_COUNT"
PARAM, RET = "E_INTERFACE_METHOD_PARAM_MISMATCH", "E_INTERFACE_METHOD_RETURN_MISMATCH"
_OK_K = "	pub fn k(self: &W, a: Int) nothrow -> Int { return a; }"
_OK_I = "	pub fn i(self: &W, x: String) nothrow -> String { return x; }"

# The header is on line 5, the methods from line 6 on.
_INVALID = {
	"missing": ("I<Int>", [], [(MISSING, 5, "'i'")]),
	"wrong_parameter": ("I<Int>", ["	pub fn i(self: &W, x: String) nothrow -> Int { return 1; }"], [(PARAM, 6, "'x' expects Int but got String")]),
	"wrong_return": ("I<Int>", ["	pub fn i(self: &W, x: Int) nothrow -> String { return \"a\"; }"], [(RET, 6, "expects Int but got String")]),
	"wrong_parameter_count": ("I<Int>", ["	pub fn i(self: &W) nothrow -> Int { return 1; }"], [(COUNT, 6, "'i'")]),
	"unknown_method": ("I<Int>", ["	pub fn i(self: &W, x: Int) nothrow -> Int { return x; }", "	pub fn z(self: &W) nothrow -> Int { return 1; }"], [(UNKNOWN, 7, "'z'")]),
	"generic_argument": ("I<Array<Int>>", ["	pub fn i(self: &W, x: Array<String>) nothrow -> Array<Int> { return []; }"], [(PARAM, 6, "'x'")]),
	"parent_method_missing": ("K<Int, String>", [_OK_K], [(MISSING, 5, "'i'")]),
	"own_method_missing": ("K<Int, String>", [_OK_I], [(MISSING, 5, "'k'")]),
	"parent_method_with_other_argument": ("K<Int, String>", [_OK_K, "	pub fn i(self: &W, x: Int) nothrow -> Int { return x; }"], [(PARAM, 7, "'x' expects String but got Int"), (RET, 7, "expects String but got Int")]),
	"own_method_with_other_argument": ("K<Int, String>", ["	pub fn k(self: &W, a: String) nothrow -> Int { return 1; }", _OK_I], [(PARAM, 6, "'a' expects Int but got String")]),
	"parent_unknown_method": ("K<Int, String>", [_OK_K, _OK_I, "	pub fn z(self: &W) nothrow -> Int { return 1; }"], [(UNKNOWN, 8, "'z'")]),
	"no_type_arguments": ("I", ["	pub fn i(self: &W, x: Int) nothrow -> Int { return x; }"], [("E_INTERFACE_IMPL_MISSING_TYPE_ARGS", 5, "'I'")]),
	"too_many_type_arguments": ("I<Int, Int>", ["	pub fn i(self: &W, x: Int) nothrow -> Int { return x; }"], [("E_INTERFACE_IMPL_TYPE_ARG_COUNT", 5, "has 2 type argument(s), but the interface has 1")]),
	"too_few_type_arguments": ("K<Int>", [_OK_K, _OK_I], [("E_INTERFACE_IMPL_TYPE_ARG_COUNT", 5, "has 1 type argument(s), but the interface has 2")]),
}


@pytest.mark.parametrize("name", list(_INVALID))
def test_wrong_implementation_is_rejected(tmp_path: Path, name: str) -> None:
	header, methods, expected = _INVALID[name]
	_assert_rejected(_build(tmp_path, {"main.drift": "\n".join(["module main;", _I + _K + _W + f"implement {header} for W {{", *methods, "}", _MAIN])}), expected)


def test_type_arguments_for_an_interface_without_parameters_are_rejected(tmp_path: Path) -> None:
	_assert_rejected(_build(tmp_path, {"main.drift": "module main;\npub interface N { fn n(self: &Self) nothrow -> Int }\n" + _W + "implement N<Int> for W { pub fn n(self: &W) nothrow -> Int { return 1; } }\n" + _MAIN}), [("E_INTERFACE_IMPL_TYPE_ARG_COUNT", 4, "has 1 type argument(s), but the interface has 0")])


def test_call_through_the_interface_does_not_reinterpret_a_value(tmp_path: Path) -> None:
	"""This compiled, and the String passed to `k.i` was read as an Int."""
	_assert_rejected(_build(tmp_path, {"main.drift": """module main;
pub interface I<T> { fn i(self: &Self, x: T) nothrow -> T }
pub interface K<A, B> : I<B> { }
pub struct W { pub t: Int }
implement K<Int, String> for W { pub fn i(self: &W, x: Int) nothrow -> Int { return x; } }
pub fn main() nothrow -> Int { val w = W(t = 1); val k: K<Int, String> = w; val s = k.i("abc"); return s.byte_length(); }
"""}, std=True), [(PARAM, 5, "expects String but got Int"), (RET, 5, "expects String but got Int")])


def test_one_wrong_instance_of_several(tmp_path: Path) -> None:
	"""Each header is checked with its own type arguments."""
	_assert_rejected(_build(tmp_path, {"main.drift": "module main;\n" + _I + _W + """implement I<Int> for W { pub fn i(self: &W, x: Int) nothrow -> Int { return x; } }
implement I<Bool> for W { pub fn i(self: &W, x: Int) nothrow -> Bool { return true; } }
""" + _MAIN}), [(PARAM, 5, "expects Bool but got Int")])


_Q = "export { I, K, P };\npub struct P { pub n: Int }\n" + _I + _K
_USER = """module main;
import {q} as q;
pub struct P {{ pub n: Int }}
pub struct W {{ pub t: Int }}
implement q.K<Int, q.P> for W {{
	pub fn k(self: &W, a: Int) nothrow -> Int {{ return a; }}
	pub fn i(self: &W, x: {p}) nothrow -> {p} {{ return move x; }}
}}
pub fn main() nothrow -> Int {{ val b: q.K<Int, q.P> = W(t = 1); val n = b.k(2); val u: q.I<q.P> = move b; val p = u.i(q.P(n = 40)); return p.n + n; }}
"""
# `main` has a type with the name of the type argument.
_OTHER_P = [(PARAM, 7, "'x' expects"), (RET, 7, "return type expects")]


def test_interface_of_another_module(tmp_path: Path) -> None:
	lib = {"z.drift": "module z;\n" + _Q}
	_assert_runs_42(_build(tmp_path / "ok", {**lib, "main.drift": _USER.format(q="z", p="q.P")}))
	_assert_rejected(_build(tmp_path / "bad", {**lib, "main.drift": _USER.format(q="z", p="P")}), _OTHER_P)


def test_wrong_implementation_outside_of_the_root_module(tmp_path: Path) -> None:
	_assert_rejected(_build(tmp_path, {
		"z.drift": "module z;\n" + _Q,
		"b.drift": "module b;\nimport z as q;\nexport { W };\n" + _W + "implement q.I<Int> for W { }\n",
		"main.drift": "module main;\nimport b;\n" + _MAIN,
	}), [(MISSING, 5, "'i'")], file="b.drift")


def test_interface_of_a_package(tmp_path: Path) -> None:
	"""The program is checked against an interface it knows from package metadata only."""
	src, empty, pkg = tmp_path / "klib" / "z.drift", tmp_path / "empty_std", tmp_path / "pkgs" / "klib.dmp"
	for d in (src.parent, empty, pkg.parent):
		d.mkdir()
	src.write_text("module klib.z;\n" + _Q.replace("{ I,", "{ one, I,") + "pub fn one() nothrow -> Int { return 1; }\n", encoding="utf-8")
	rc, diags = _driftc("-M", str(tmp_path), str(src), "--stdlib-root", str(empty), "--target-word-bits", "64", "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, diags
	use = ["--target-word-bits", "64", "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent)]
	_assert_runs_42(_build(tmp_path / "ok", {"main.drift": _USER.format(q="klib.z", p="q.P")}, *use))
	_assert_rejected(_build(tmp_path / "bad", {"main.drift": _USER.format(q="klib.z", p="P")}, *use), _OTHER_P)


def test_generic_parents_run(tmp_path: Path) -> None:
	"""A diamond that passes its type arguments on in another order."""
	_assert_runs_42(_build(tmp_path, {"main.drift": """module main;
pub interface T<A> { fn t(self: &Self, x: A) nothrow -> A; }
pub interface L<A, B> : T<B> { fn l(self: &Self, x: A) nothrow -> A; }
pub interface R<B> : T<B> { fn r(self: &Self, x: Array<B>) nothrow -> Int; }
pub interface D<B, A> : L<A, B>, R<B> { fn d(self: &Self, a: A, b: B) nothrow -> A; }
pub struct W { pub t: Int }
implement D<String, Int> for W {
	pub fn t(self: &W, x: String) nothrow -> String { return x; }
	pub fn l(self: &W, x: Int) nothrow -> Int { return x; }
	pub fn r(self: &W, x: Array<String>) nothrow -> Int { return x.len; }
	pub fn d(self: &W, a: Int, b: String) nothrow -> Int { return a + b.byte_length(); }
}
pub fn main() nothrow -> Int {
	val k: D<String, Int> = W(t = 1);
	return k.d(4, "abc") + k.l(32) + k.t("x").byte_length() + k.r(["a", "b"]);
}
"""}, std=True))


_SHAPES = """module main;
import std.core as c;
pub interface I<T> { fn i(self: &Self, x: T) nothrow -> T; }
pub interface R<T> { fn r(self: &Self, x: &T) nothrow -> Int; }
pub interface O<T> { fn o(self: &Self, x: Optional<T>, ys: Array<T>) nothrow -> Optional<T>; }
pub interface F<A, B> { fn f(self: &Self, g: Fn(A) nothrow -> B, x: A) nothrow -> B; }
pub interface E<T> { fn e(self: &Self, x: T) -> c.Result<T, c.Arc<T>>; }
pub interface V<T> { fn v(self: &Self, x: T) nothrow -> Void; }
pub interface Cb<T> { fn cb(self: &Self, f: c.Callback1<T, T>, x: T) nothrow -> T; }
pub interface Nest<T> { fn n(self: &Self, x: &I<T>, y: T) nothrow -> T; }
pub interface Lead<T> { fn lead(self: &Self, x: T) nothrow -> P; }
pub type Num = Int;
pub type Pair<A> = G<A>;
implement I<Int> for W { pub fn i(self: &W, x: Int) nothrow -> Int { return x; } }
implement I<P> for W2 { pub fn i(self: &W2, x: P) nothrow -> P { return move x; } }
implement I<W> for W { pub fn i(self: &W, x: W) nothrow -> W { return move x; } }
implement I<Pair<Num>> for W { pub fn i(self: &W, x: G<Int>) nothrow -> Pair<Int> { return move x; } }
implement I<I<Int>> for W { pub fn i(self: &W, x: I<Int>) nothrow -> I<Int> { return move x; } }
implement I<&String> for W { pub fn i(self: &W, x: &String) nothrow -> &String { return x; } }
implement I<Fn(Int) nothrow -> Int> for W { pub fn i(self: &W, x: Fn(Int) nothrow -> Int) nothrow -> Fn(Int) nothrow -> Int { return x; } }
implement I<Array<Array<String>>> for W { pub fn i(self: &W, x: Array<Array<String>>) nothrow -> Array<Array<String>> { return move x; } }
implement I<Optional<Arr>> for W { pub fn i(self: &W, x: Optional<Arr>) nothrow -> Optional<Array<Int>> { return move x; } }
implement I<c.Arc<P>> for W { pub fn i(self: &W, x: c.Arc<P>) nothrow -> c.Arc<P> { return move x; } }
implement I<c.Callback1<Int, Int>> for W { pub fn i(self: &W, x: c.Callback1<Int, Int>) nothrow -> c.Callback1<Int, Int> { return move x; } }
implement I<Vr<Int>> for W { pub fn i(self: &W, x: Vr<Int>) nothrow -> Vr<Int> { return move x; } }
pub type Arr = Array<Int>;
implement R<String> for W { pub fn r(self: &W, x: &String) nothrow -> Int { return 1; } }
implement O<Int> for W { pub fn o(self: &W, x: Optional<Int>, ys: Array<Int>) nothrow -> Optional<Int> { return move x; } }
implement O<P> for W { pub fn o(self: &W, x: Optional<P>, ys: Array<P>) nothrow -> Optional<P> { return move x; } }
implement F<Int, Bool> for W { pub fn f(self: &W, g: Fn(Int) nothrow -> Bool, x: Int) nothrow -> Bool { return g(x); } }
implement E<Int> for W { pub fn e(self: &W, x: Int) -> c.Result<Int, c.Arc<Int>> { return c.Result::Ok(x); } }
implement V<Int> for W { pub fn v(self: &W, x: Int) nothrow -> Void { return; } }
implement Cb<Int> for W { pub fn cb(self: &W, f: c.Callback1<Int, Int>, x: Int) nothrow -> Int { return f.call(x); } }
implement Nest<Int> for W { pub fn n(self: &W, x: &I<Int>, y: Int) nothrow -> Int { return x.i(y); } }
implement Lead<Num> for W { pub fn lead(self: &W, x: Int) nothrow -> P { return P(s = "a"); } }
implement c.Callback1<Int, Int> for W3 { pub fn call(self: &W3, a: Int) nothrow -> Int { return a + self.t; } }
pub struct W { pub t: Int }
pub struct W2 { pub t: Int }
pub struct W3 { pub t: Int }
pub struct P { pub s: String }
pub struct G<A> { pub v: A }
pub variant Vr<A> { One(v: A), Two }
pub fn main() nothrow -> Int {
	val g = G<type Int>(v = 2);
	val i1: I<Int> = W(t = 1);
	val ii: I<I<Int>> = W(t = 1);
	val back = ii.i(move i1);
	val cb: c.Callback1<Int, Int> = W3(t = 2);
	val x: I<Pair<Num>> = W(t = 1);
	val y = x.i(move g);
	return back.i(38) + y.v + cb.call(0);
}
"""


def test_equal_types_written_differently_are_accepted(tmp_path: Path) -> None:
	"""Aliases, types declared later, and nested, reference, function, interface and library types as arguments."""
	_assert_runs_42(_build(tmp_path, {"main.drift": _SHAPES}, std=True))


_FIXED_WIDTH = """module main;
pub interface I{params} {{
	fn i(self: &Self, x: {t}, n: Int32, u: Uint32) nothrow -> {t};
	fn s(self: &Self, n: Int32) nothrow -> Int32;
	fn u(self: &Self, xs: &Array<Uint32>) nothrow -> Uint32;
}}
pub struct W {{ pub t: Int }}
implement I{args} for W {{
	pub fn i(self: &W, x: Int, n: Int32, u: Uint32) nothrow -> Int {{ return x + cast<Int>(n) + cast<Int>(u); }}
	pub fn s(self: &W, n: Int32) nothrow -> Int32 {{ return n; }}
	pub fn u(self: &W, xs: &Array<Uint32>) nothrow -> Uint32 {{ return xs[1]; }}
}}
pub fn main() nothrow -> Int {{
	val n = cast<Int32>(-3);
	val xs = [cast<Uint32>(1), cast<Uint32>(4000000000)];
	val w = W(t = 1);
	if w.i(5, n, cast<Uint32>(4)) != 6 or w.s(n) != n or w.u(xs) != xs[1] {{ return 1; }}
	val k: I{args} = w;
	if k.s(n) != n {{ return 2; }}
	if k.u(xs) != xs[1] {{ return 3; }}
	return k.i(41, n, cast<Uint32>(4));
}}
"""


@pytest.mark.parametrize("params,args,t", [pytest.param("<T>", "<Int>", "T", id="generic"), pytest.param("", "", "Int", id="plain")])
def test_int32_and_uint32_in_a_method_of_an_interface(tmp_path: Path, params: str, args: str, t: str) -> None:
	"""Called on the value and through the interface. The interface read both as unknown types, which equal no type of an implementation or a call."""
	_assert_runs_42(_build(tmp_path, {"main.drift": _FIXED_WIDTH.format(params=params, args=args, t=t)}))


def test_int32_and_uint32_in_a_generic_struct_and_a_variant(tmp_path: Path) -> None:
	"""The declarations of these are read by the same evaluation as the methods of an interface."""
	_assert_runs_42(_build(tmp_path, {"main.drift": """module main;
pub struct G<T> { pub v: T, pub n: Int32, pub u: Uint32 }
pub variant V<T> { A(v: T, n: Int32), B(u: Uint32) }
fn f(v: V<Int>) nothrow -> Int { return match v { A(x, n) => { x + cast<Int>(n) }, B(u) => { cast<Int>(u) } }; }
pub fn main() nothrow -> Int {
	val g = G<type Int>(v = 1, n = cast<Int32>(-2), u = cast<Uint32>(3));
	val a: V<Int> = V::A(10, cast<Int32>(-5));
	val b: V<Int> = V::B(cast<Uint32>(35));
	return g.v + cast<Int>(g.n) + cast<Int>(g.u) + f(move a) + f(move b);
}
"""}))


def test_int32_is_not_uint32(tmp_path: Path) -> None:
	_assert_rejected(_build(tmp_path, {"main.drift": "module main;\npub interface N<T> { fn n(self: &Self, x: Int32, y: T) nothrow -> Uint32 }\n" + _W + "implement N<Int> for W { pub fn n(self: &W, x: Uint32, y: Int) nothrow -> Int32 { return cast<Int32>(x); } }\n" + _MAIN}), [(PARAM, 4, "expects Int32 but got Uint32"), (RET, 4, "expects Uint32 but got Int32")])
