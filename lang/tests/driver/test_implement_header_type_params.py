# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`implement Debug for Box<T>` declares the type parameter `T` (spec 5.4.1), as `implement<T> Debug for Box<T>` does.

The header was accepted, but `T` stood for an undeclared type of the module: the implementation applied to no `Box`, a
method that needed the layout of `T` ended in an internal error of the code generator, called or not, and the example of
the specification was rejected.

Every accepted program is compiled, linked and run.
"""
from __future__ import annotations

import json
import re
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
	root.mkdir(parents=True, exist_ok=True)
	for name, text in files.items():
		(root / name).write_text(text, encoding="utf-8")
	return ["-M", str(root), *(str(root / name) for name in files)]


@pytest.fixture
def std(stdlib_package: "StdlibPackage", tmp_path: Path) -> list[str]:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	return ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]


def _errors(tmp_path: Path, std: list[str], files: dict[str, str]) -> list[dict]:
	rc, diags = _driftc(*_write(tmp_path / "app", files), *std, "--entry", "main::main", "-o", str(tmp_path / "bin"))
	errors = [d for d in diags if d.get("severity") == "error"]
	assert rc != 0 and errors, diags
	return errors


def _assert_runs(tmp_path: Path, std: list[str], files: dict[str, str], code: int = 42) -> None:
	out_bin = tmp_path / "bin"
	rc, diags = _driftc(*_write(tmp_path / "app", files), *std, "--entry", "main::main", "-o", str(out_bin))
	assert rc == 0, diags
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == code, (run.returncode, run.stderr[-1000:])


# ── Accepted ───────────────────────────────────────────────────────
_BOX = """\
module main;
use trait main.Q;
struct Box<T> { v: T }
trait Q { fn q(self: &Self) nothrow -> Int }
"""
_CALL = "pub fn main() nothrow -> Int { val b = Box<type Int>(v = 1); val s = Box<type String>(v = \"x\"); return b.q() + s.q(); }\n"


def test_reported_program(tmp_path: Path, std: list[str]) -> None:
	_assert_runs(tmp_path, std, {"main.drift": _BOX + "implement Q for Box<T> { pub fn q(self: &Box<T>) nothrow -> Int { return 21; } }\n" + _CALL.replace("s.q()", "Q::q(s)")})


_NEEDS_THE_LAYOUT = {
	"by_value": ("trait Q { fn q(self: Self) nothrow -> Int }", "self: Box<T>", "return 21;"),
	"borrowed_field": ("trait Q { fn q(self: &Self) nothrow -> Int }", "self: &Box<T>", "val p = &self.v; return 21;"),
	"optional_target": ("trait Q { fn q(self: &Self) nothrow -> Int }", "self: &Box<T>", "val o: Optional<Box<T>> = Optional::None(); match o { Some(b) => { return 1; }, None => { return 21; } }"),
	"optional_parameter": ("trait Q { fn q(self: &Self) nothrow -> Int }", "self: &Box<T>", "val o: Optional<T> = Optional::None(); match o { Some(b) => { return 1; }, None => { return 21; } }"),
}


@pytest.mark.parametrize("shape", list(_NEEDS_THE_LAYOUT))
def test_method_that_needs_the_layout_of_the_parameter(tmp_path: Path, std: list[str], shape: str) -> None:
	trait, receiver, body = _NEEDS_THE_LAYOUT[shape]
	call = _CALL.replace("b.q() + s.q()", "(move b).q() + (move s).q()") if shape == "by_value" else _CALL
	_assert_runs(tmp_path, std, {"main.drift": f"module main;\nuse trait main.Q;\nstruct Box<T> {{ v: T }}\n{trait}\nimplement Q for Box<T> {{ pub fn q({receiver}) nothrow -> Int {{ {body} }} }}\n{call}"})


# Without a call, and without the package of the standard library, the code generator met the method itself: "unsupported
# param type id".
@pytest.mark.parametrize("shape", list(_NEEDS_THE_LAYOUT))
def test_method_that_nothing_calls(tmp_path: Path, shape: str) -> None:
	trait, receiver, body = _NEEDS_THE_LAYOUT[shape]
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	_assert_runs(tmp_path, ["--stdlib-root", str(empty), "--target-word-bits", "64"], {"main.drift": f"module main;\nstruct Box<T> {{ v: T }}\n{trait}\nimplement Q for Box<T> {{ pub fn q({receiver}) nothrow -> Int {{ {body} }} }}\npub fn main() nothrow -> Int {{ return 42; }}\n"})


# The block for `Box<T>` is the one of the specification, with the type of the receiver written out (spec 3.7).
_SPEC_EXAMPLE = """\
module main;
use trait main.Debug;
trait Debug { fn fmt(self: Self) -> String }
implement Debug for Int { fn fmt(self: Int) -> String { return "int"; } }
struct Box<T> { value: T }

implement Debug for Box<T>
    require T is Debug
{
    fn fmt(self: Box<T>) -> String {
        return self.value.fmt();
    }
}
"""


def test_example_of_the_specification(tmp_path: Path, std: list[str]) -> None:
	_assert_runs(tmp_path, std, {"main.drift": _SPEC_EXAMPLE + """\
pub fn main() nothrow -> Int {
	val b = Box<type Box<Int>>(value = Box<type Int>(value = 1));
	try {
		val s = (move b).fmt();
		if s == "int" { return 42; }
	} catch { return 2; }
	return 1;
}
"""})


def test_implementation_is_ignored_where_its_requirement_does_not_hold(tmp_path: Path, std: list[str]) -> None:
	errors = _errors(tmp_path, std, {"main.drift": _SPEC_EXAMPLE + "pub fn main() -> Int { val b = Box<type Bool>(value = true); val s = (move b).fmt(); return 1; }\n"})
	assert [(e.get("code"), e.get("line"), e["message"]) for e in errors] == [("E_REQUIREMENT_NOT_SATISFIED", 14, "requirement not satisfied: Bool is __local__::main.Debug (required by method 'fmt')")]


# Every form of the header, and every place inside the block where the parameter can be used.
_LIB = """\
module lib;
export { Cell };
pub struct Cell<T> { pub v: T }
"""
_FORMS = """\
module main;
import lib as l;
use trait main.Num;
use trait main.First;
use trait main.Count;
struct Pair<A, B> { a: A, b: B }
struct Holder<T> { v: T }
variant Either<A, B> { Left(a: A), Right(b: B) }
trait Num { fn num(self: &Self) nothrow -> Int }
trait First<T> { fn first(self: &Self) nothrow -> &T }
trait Count { fn count(self: &Self) nothrow -> Int }
implement Num for Int { pub fn num(self: &Int) nothrow -> Int { return *self; } }
implement Num for Bool { pub fn num(self: &Bool) nothrow -> Int { return 100; } }
fn yes<U>() nothrow -> Bool { return true; }
// Names that differ from those of the struct, in the other order.
implement Num for Pair<B, A> require B is Num and A is Num { pub fn num(self: &Pair<B, A>) nothrow -> Int { val a: &B = &self.a; val b: &A = &self.b; return a.num() * 10 + b.num(); } }
// In the arguments of the trait.
implement First<T> for Holder<T> { pub fn first(self: &Holder<T>) nothrow -> &T { assert(yes<type T>()); return &self.v; } }
// A variant.
implement Count for Either<X, Y> { pub fn count(self: &Either<X, Y>) nothrow -> Int { match self { Left(a) => { return 6; }, Right(b) => { return 5; } } } }
// A type of another module, and builtin ones.
implement Num for l.Cell<T> require T is Num { pub fn num(self: &l.Cell<T>) nothrow -> Int { return self.v.num(); } }
implement Count for Array<T> { pub fn count(self: &Array<T>) nothrow -> Int { return self.len; } }
implement Count for Optional<T> { pub fn count(self: &Optional<T>) nothrow -> Int { match self { Some(v) => { return 1; }, None => { return 0; } } } }
pub fn main() nothrow -> Int {
	assert(Pair<type Int, Bool>(a = 1, b = true).num() == 110);
	val h = Holder<type Int>(v = 7);
	val seven: &Int = h.first();
	assert(*seven == 7);
	assert(Either<Int, String>::Right("r").count() == 5);
	assert(Either<Int, Bool>::Left(6).count() == 6);
	assert(l.Cell<type Int>(v = 8).num() == 8);
	val xs = ["a", "b", "c"];
	assert(xs.count() == 3);
	val some: Optional<String> = Optional::Some("x");
	assert(some.count() == 1);
	return 42;
}
"""


@pytest.mark.parametrize("listed", [False, True], ids=["unlisted", "listed"])
def test_every_form_of_the_header(tmp_path: Path, std: list[str], listed: bool) -> None:
	"""`listed`: the same program with the parameter lists written out means the same."""
	source = _FORMS
	if listed:
		for header, params in (("Num for Pair<B", "B, A"), ("First<T> for", "T"), ("Count for Either", "X, Y"), ("Num for l.", "T"), ("Count for Array", "T"), ("Count for Optional", "T")):
			assert source.count(f"implement {header}") == 1, header
			source = source.replace(f"implement {header}", f"implement<{params}> {header}")
	_assert_runs(tmp_path, std, {"lib.drift": _LIB, "main.drift": source})


def test_implementation_from_a_package(tmp_path: Path, std: list[str]) -> None:
	lib = """\
module klib;
export { Num, Box };
use trait klib.Num;
pub trait Num { fn num(self: &Self) nothrow -> Int }
pub struct Box<T> { pub v: T }
implement Num for Int { pub fn num(self: &Int) nothrow -> Int { return *self; } }
implement Num for Box<T> require T is Num { pub fn num(self: &Box<T>) nothrow -> Int { val p = &self.v; return p.num() + 1; } }
"""
	pkg = tmp_path / "pkgs" / "klib.dmp"
	pkg.parent.mkdir()
	rc, diags = _driftc(*_write(tmp_path / "lib", {"klib.drift": lib}), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, diags
	_assert_runs(tmp_path, [*std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent)], {"main.drift": """\
module main;
import klib as k;
use trait k.Num;
struct Own { n: Int }
implement k.Num for Own { pub fn num(self: &Own) nothrow -> Int { return self.n; } }
fn total<T>(x: &T) nothrow -> Int require T is k.Num { return x.num(); }
pub fn main() nothrow -> Int { val a = k.Box<type Int>(v = 20); val b = k.Box<type Own>(v = Own(n = 20)); return a.num() + total(b); }
"""})


# A name that is declared is that type, wherever in the module it stands: these are implementations for one `Box` each.
def test_declared_name_is_not_a_parameter(tmp_path: Path, std: list[str]) -> None:
	_assert_runs(tmp_path, std, {"main.drift": _BOX + """\
struct Cup<A> { v: A }
implement Q for Box<T> { pub fn q(self: &Box<T>) nothrow -> Int { return self.v.n; } }
implement Q for Cup<Alias> { pub fn q(self: &Cup<Alias>) nothrow -> Int { return 20; } }
pub fn main() nothrow -> Int { val t = Box<type T>(v = T(n = 22)); val b = Cup<type Bool>(v = true); return t.q() + b.q(); }
struct T { n: Int }
type Alias = Bool;
"""})


# ── Rejected ───────────────────────────────────────────────────────

# `@` marks each name that is reported. A parameter is a direct argument of the target type of a header without a list;
# the names of a header with a list are those of the list, and the parameter of one block does not reach the next.
def test_names_that_are_no_parameter(tmp_path: Path, std: list[str]) -> None:
	source = """\
module main;
import lib as l;
struct Box<T> { v: T }
struct Two<A, B> { a: A, b: B }
struct S { x: Int }
trait Q { fn q(self: &Self) nothrow -> Int }
trait Of<T> { fn of(self: &Self) nothrow -> Int }
implement Q for Box<T> { pub fn q(self: &Box<T>) nothrow -> Int { val z: Optional<@U> = Optional::None(); return 1; } }
implement Q for Two<Array<@T>, Int> { pub fn q(self: &Self) nothrow -> Int { return 1; } }
implement<A> Q for Two<A, @B> { pub fn q(self: &Two<A, @B>) nothrow -> Int { return 1; } }
implement Of<@T> for S { pub fn of(self: &S) nothrow -> Int { return 1; } }
implement Of<Int> for Box<@Cell> { pub fn of(self: &Box<@Cell>) nothrow -> Int { return 1; } }
implement Of<Int> for Box<@Q> { pub fn of(self: &Self) nothrow -> Int { return 1; } }
implement Q for @T { pub fn q(self: &Self) nothrow -> Int { return 1; } }
implement Q for &@T { pub fn q(self: &Self) nothrow -> Int { return 1; } }
implement Box<@T> { pub fn own(self: &Box<@T>) nothrow -> Int { return 1; } }
pub fn main() nothrow -> Int { return 42; }
"""
	expected = [(number, f"unknown type '{name}'") for number, line in enumerate(source.splitlines(), 1) for name in re.findall(r"@(\w+)", line)]
	errors = _errors(tmp_path, std, {"lib.drift": _LIB, "main.drift": source.replace("@", "")})
	assert sorted((e.get("line"), e["message"]) for e in errors) == expected
	notes = {e.get("line"): e.get("notes") for e in errors}
	assert notes[12] == ["an import binds a module, not its types; write 'l.Cell'"]
	assert notes[13] == ["'Q' is a trait, not a type"]
	assert notes[15] == notes[16] == ["to make 'T' a type parameter, write 'implement<T>'"]


# An interface is implemented for one type at a time. The header was accepted and applied to nothing.
def test_interface_is_not_implemented_for_every_type(tmp_path: Path, std: list[str]) -> None:
	errors = _errors(tmp_path, std, {"main.drift": _BOX.replace("trait Q", "interface Q").replace("use trait main.Q;\n", "") + "implement Q for Box<T> { pub fn q(self: &Box<T>) nothrow -> Int { return 1; } }\npub fn main() nothrow -> Int { return 42; }\n"})
	assert [(e.get("code"), e.get("line")) for e in errors] == [("E_GENERIC_INTERFACE_IMPL", 4)]


# With parameters, the two blocks are for the same types.
def test_overlapping_implementations(tmp_path: Path, std: list[str]) -> None:
	block = "implement Q for Box<{0}> {{ pub fn q(self: &Box<{0}>) nothrow -> Int {{ return 1; }} }}\n"
	errors = _errors(tmp_path, std, {"main.drift": _BOX + block.format("T") + block.format("U") + _CALL})
	assert [(e.get("code"), e.get("line")) for e in errors] == [("E-IMPL-OVERLAP", 6)]


# A call that the parameter does not explain is an error at the call, not in the code generator.
def test_body_is_checked_for_every_type(tmp_path: Path, std: list[str]) -> None:
	errors = _errors(tmp_path, std, {"main.drift": _BOX + "implement Q for Box<T> { pub fn q(self: &Box<T>) nothrow -> Int { return self.v.q(); } }\n" + _CALL})
	assert [(e.get("line"), e["message"]) for e in errors] == [(5, "requirement not satisfied: expected __local__::main.Q")]
