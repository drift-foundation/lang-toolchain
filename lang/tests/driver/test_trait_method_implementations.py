# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A generic function calls a trait method on a type variable (`require T is Put`).

What the call does to references depends on the implementation. The parameter types do not show a store through a
shared receiver (in a `core.Cell`) or an argument that is kept for good, so the origin analysis
(`lang/driftc/stage1/ref_origins.py`) judges the call by the implementations of the trait as well. The program that keeps
`h` in `Keeper` read a dead stack frame when the stdlib was used as a package, and a check reported nothing.

The answer must be the same for a check and a compile, with the stdlib from source and as a package, and for a generic
function that comes from a package built without the implementation. The valid programs are compiled, linked and run.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.core.function_id import FunctionId
from lang.driftc.parser import stdlib_root
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.ref_origins import package_functions_to_check_again
from lang.tests.driver.test_ref_containing_escape import _position_of, _rewrite_module_payload

if TYPE_CHECKING:
	from lang.tests.driver.conftest import StdlibPackage

ROOT = Path(__file__).resolve().parents[3]

_STORE_PARAM = "cannot store a reference to 'h' through parameter 's': 'h' does not outlive the call"
_STORE_LOCAL = "cannot store a reference to 'h' in 'k': 'h' does not live as long as 'k'"
_IN_PACKAGE = " (in a function of package 'acme.lib', with the trait implementations of this program)"

_PRELUDE = """\
module main;
import std.core as core;
import std.runtime as rt;
use trait Put;

struct Handle { pub tag: Int }
trait Put { fn put(self: &Self, h: &Handle) nothrow -> Void; }
struct Keeper { pub c: core.Cell<Optional<&Handle>> }
implement Put for Keeper { pub fn put(self: &Keeper, h: &Handle) nothrow -> Void { self.c.set(Optional::Some(h)); } }
fn keeper() nothrow -> Keeper { return Keeper(c = core.cell<type Optional<&Handle>>(Optional::None<type &Handle>())); }
fn feed<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { Put::put(s, h); }
fn feed_method<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { s.put(h); }
fn forward<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { feed_method<type T>(s, h); }
fn in_lambda<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { (| | nothrow => { s.put(h); return; })(); }
fn clobber(n: Int) nothrow -> Int { val h = Handle(tag = n); val p = &h; return p.tag; }
fn opt(o: Optional<&Handle>) nothrow -> Int { match o { Some(p) => { return p.tag; }, None => { return 1; } } }
"""


def _reads_after_the_frame(call: str) -> str:
	return f"""
fn hold(s: &Keeper) nothrow -> Int {{ val h = Handle(tag = 42); {call}; return 0; }}
pub fn main() nothrow -> Int {{
	val k = keeper();
	val z = hold(k);
	val c = clobber(5);
	return opt(k.c.get());
}}
"""


# (body, message, text the span starts at)
_REJECTED: dict[str, tuple[str, str, str]] = {
	"qualified_call": (_reads_after_the_frame("feed<type Keeper>(s, h)"), _STORE_PARAM, "<type Keeper>(s, h); return 0;"),
	"method_call": (_reads_after_the_frame("feed_method<type Keeper>(s, h)"), _STORE_PARAM, "<type Keeper>(s, h); return 0;"),
	"generic_function_that_calls_another": (_reads_after_the_frame("forward<type Keeper>(s, h)"), _STORE_PARAM, "<type Keeper>(s, h); return 0;"),
	"call_in_a_lambda": (_reads_after_the_frame("in_lambda<type Keeper>(s, h)"), _STORE_PARAM, "<type Keeper>(s, h); return 0;"),
	"stored_in_an_outer_local": ("""
pub fn main() nothrow -> Int {
	val k = keeper();
	if opt(k.c.get()) == 1 { val h = Handle(tag = 42); feed<type Keeper>(k, h); }
	return opt(k.c.get());
}
""", _STORE_LOCAL, "<type Keeper>(k, h); }"),
	"kept_for_good": ("""
trait Set { fn set(self: &Self, h: &Handle) nothrow -> Void; }
struct Forever { pub n: Int }
fn set<T>(s: &T, h: &Handle) nothrow -> Void require T is Set { Set::set(s, h); }
implement Set for Forever { pub fn set(self: &Forever, h: &Handle) nothrow -> Void { val o: Optional<&Handle> = Optional::Some(h); val reg = rt.global_registry(); val _ = reg.set<type Optional<&Handle>>(o); } }
fn hold(f: &Forever) nothrow -> Void { val h = Handle(tag = 42); set<type Forever>(f, h); }
pub fn main() nothrow -> Int { val f = Forever(n = 1); hold(f); return 0; }
""", "cannot pass a reference to 'h' to retaining parameter 'h': 'h' does not outlive the call", "<type Forever>(f, h); }\npub"),
	"implementation_for_a_generic_type": ("""
struct Box<X> { pub x: X, pub c: core.Cell<Optional<&Handle>> }
implement<X> Put for Box<X> { pub fn put(self: &Box<X>, h: &Handle) nothrow -> Void { self.c.set(Optional::Some(h)); } }
fn hold(s: &Box<Int>) nothrow -> Void { val h = Handle(tag = 42); feed<type Box<Int>>(s, h); }
pub fn main() nothrow -> Int { val b = Box<type Int>(x = 1, c = core.cell<type Optional<&Handle>>(Optional::None<type &Handle>())); hold(b); return opt(b.c.get()); }
""", _STORE_PARAM, "<type Box<Int>>(s, h); }\npub"),
	"trait_method_named_call": ("""
use trait Run;
trait Run { fn call(self: &Self, h: &Handle) nothrow -> Void; }
implement Run for Keeper { pub fn call(self: &Keeper, h: &Handle) nothrow -> Void { self.c.set(Optional::Some(h)); } }
fn run<T>(s: &T, h: &Handle) nothrow -> Void require T is Run { s.call(h); }
""" + _reads_after_the_frame("run<type Keeper>(s, h)"), _STORE_PARAM, "<type Keeper>(s, h); return 0;"),
	"local_of_the_generic_function": ("""
fn own<T>(s: &T) nothrow -> Void require T is Put { val h = Handle(tag = 42); s.put(h); }
pub fn main() nothrow -> Int { val k = keeper(); own<type Keeper>(k); return opt(k.c.get()); }
""", _STORE_PARAM, "(h); }\npub"),
	"local_of_a_generic_function_that_another_one_calls": ("""
fn own<T>(s: &T) nothrow -> Void require T is Put { val h = Handle(tag = 42); feed_method<type T>(s, h); }
fn outer<T>(s: &T) nothrow -> Void require T is Put { own<type T>(s); }
pub fn main() nothrow -> Int { val k = keeper(); outer<type Keeper>(k); return opt(k.c.get()); }
""", _STORE_PARAM, "<type T>(s, h); }\nfn outer"),
	"receiver_is_a_local_of_the_generic_function": ("""
fn own<T>(s: T) nothrow -> Void require T is Put { if true { val h = Handle(tag = 42); s.put(h); } }
pub fn main() nothrow -> Int { own<type Keeper>(keeper()); return 0; }
""", "cannot store a reference to 'h' in 's': 'h' does not live as long as 's'", "(h); } }"),
	"stored_in_an_argument_that_is_not_the_receiver": ("""
trait Pass { fn pass(self: &Self, c: &Keeper, h: &Handle) nothrow -> Void; }
struct Passer { pub n: Int }
implement Pass for Passer { pub fn pass(self: &Passer, c: &Keeper, h: &Handle) nothrow -> Void { c.c.set(Optional::Some(h)); } }
fn pass<T>(p: &T, s: &Keeper) nothrow -> Void require T is Pass { val h = Handle(tag = 42); Pass::pass(p, s, h); }
pub fn main() nothrow -> Int { val k = keeper(); pass<type Passer>(Passer(n = 1), k); return opt(k.c.get()); }
""", _STORE_PARAM, "(p, s, h); }"),
	"error_that_does_not_depend_on_the_implementation_is_reported_once": ("""
fn made<T>(s: &T, g: &Handle) nothrow -> Optional<&Handle> require T is Put { val h = Handle(tag = 1); s.put(g); return Optional::Some(&h); }
pub fn main() nothrow -> Int { val g = Handle(tag = 42); val k = keeper(); return opt(made<type Keeper>(k, g)); }
""", "returned value holds a reference to 'h', which does not outlive the function (MVP escape rule)", "return Optional::Some(&h)"),
	# The type variables of one function are not told apart: `Idle` keeps nothing, but the call names `Keeper` as well.
	"other_type_argument_keeps_its_argument": ("""
struct Idle { pub h: &Handle }
implement Put for Idle { pub fn put(self: &Idle, h: &Handle) nothrow -> Void { } }
fn both<T, U>(s: &T, u: &U, h: &Handle, g: &Handle) nothrow -> Void require T is Put, U is Put { s.put(h); u.put(g); }
fn hold(s: &Idle, k: &Keeper, g: &Handle) nothrow -> Void { val h = Handle(tag = 1); both<type Idle, Keeper>(s, k, h, g); }
pub fn main() nothrow -> Int { val g = Handle(tag = 42); val k = keeper(); hold(Idle(h = &g), k, g); return opt(k.c.get()); }
""", _STORE_PARAM, "<type Idle, Keeper>(s, k"),
}

_VALID: dict[str, str] = {
	# `Keeper` has the same trait and keeps the argument; neither `Sum` nor `Idle` does. `never_called` is wrong for
	# `Keeper` only, and no call says so.
	"another_implementation_keeps_its_argument": """
struct Idle { pub h: &Handle }
implement Put for Idle { pub fn put(self: &Idle, h: &Handle) nothrow -> Void { } }
fn never_called<T>(s: &T) nothrow -> Void require T is Put { val h = Handle(tag = 1); s.put(h); }
struct Sum { pub n: core.Cell<Int> }
implement Put for Sum { pub fn put(self: &Sum, h: &Handle) nothrow -> Void { self.n.set(self.n.get() + h.tag); } }
fn own<T>(s: &T) nothrow -> Void require T is Put { val h = Handle(tag = 32); s.put(h); }
fn hold(s: &Sum) nothrow -> Void { val h = Handle(tag = 10); forward<type Sum>(s, h); own<type Sum>(s); own<type Idle>(Idle(h = &h)); feed<type Idle>(Idle(h = &h), h); }
pub fn main() nothrow -> Int { val s = Sum(n = core.cell<type Int>(0)); hold(s); return s.n.get(); }
""",
	"what_is_stored_lives_long_enough": """
fn hold(s: &Keeper, h: &Handle) nothrow -> Void { feed<type Keeper>(s, h); forward<type Keeper>(s, h); in_lambda<type Keeper>(s, h); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val k = keeper(); hold(k, h); return opt(k.c.get()); }
""",
	"what_is_kept_for_good_holds_no_reference": """
struct Forever { pub n: Int }
implement Put for Forever { pub fn put(self: &Forever, h: &Handle) nothrow -> Void { val reg = rt.global_registry(); val _ = reg.set<type Int>(h.tag); } }
pub fn main() nothrow -> Int { val f = Forever(n = 42); val k = keeper(); val h = Handle(tag = 1); feed<type Forever>(f, h); return f.n; }
""",
	"generic_implementation_for_a_type_without_references": """
use trait Swap;
trait Swap<X> { fn swap(self: &Self, x: X) nothrow -> X; }
struct Slot<X> { pub c: core.Cell<X> }
implement<X> Swap<X> for Slot<X> require X is core.Copy { pub fn swap(self: &Slot<X>, x: X) nothrow -> X { val old = self.c.get(); self.c.set(move x); return old; } }
fn through<S, X>(s: &S, x: X) nothrow -> X require S is Swap<X> { return s.swap(move x); }
pub fn main() nothrow -> Int { val s = Slot<type Int>(c = core.cell<type Int>(40)); val a = through<type Slot<Int>, Int>(s, 2); return a + s.c.get(); }
""",
}

# Every implementation keeps nothing, so the calls that are rejected with `Keeper` are valid.
_KEEPS_NOTHING = """\
module main;
import std.core as core;
use trait Put;

struct Handle { pub tag: Int }
trait Put { fn put(self: &Self, h: &Handle) nothrow -> Void; fn call(self: &Self, h: &Handle) nothrow -> Int; }
struct Sum { pub n: core.Cell<Int> }
implement Put for Sum {
	pub fn put(self: &Sum, h: &Handle) nothrow -> Void { self.n.set(self.n.get() + h.tag); }
	pub fn call(self: &Sum, h: &Handle) nothrow -> Int { return h.tag; }
}
struct Skip { pub n: Int }
implement Put for Skip { pub fn put(self: &Skip, h: &Handle) nothrow -> Void { } pub fn call(self: &Skip, h: &Handle) nothrow -> Int { return self.n; } }
fn feed<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { Put::put(s, h); s.put(h); }
fn own<T>(s: &T) nothrow -> Int require T is Put { val h = Handle(tag = 10); feed<type T>(s, h); return s.call(h); }
fn hold(s: &Sum, k: &Skip) nothrow -> Int { val h = Handle(tag = 5); feed<type Sum>(s, h); feed<type Skip>(k, h); return own<type Sum>(s) + own<type Skip>(k); }
pub fn main() nothrow -> Int { val s = Sum(n = core.cell<type Int>(0)); val k = Skip(n = 2); val z = hold(s, k); return s.n.get() + z; }
"""


def _stdlib() -> Path:
	return stdlib_root() or (ROOT / "stdlib")


def _driftc(*args: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *args], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(240))


def _from_source() -> list[str]:
	return ["--stdlib-root", str(_stdlib())]


def _as_package(std: "StdlibPackage", tmp_path: Path) -> list[str]:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir(exist_ok=True)
	return ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(std.pkg_root), "--dep", f"std@{std.version}", "--trust-store", str(std.trust_path), "--dev-core-trust-store", str(std.trust_path)]


def _errors(cp: subprocess.CompletedProcess[str]) -> list[dict]:
	assert cp.stdout.strip(), f"no JSON output; stderr:\n{cp.stderr[-1500:]}"
	return [d for d in json.loads(cp.stdout).get("diagnostics", []) if d.get("severity") == "error"]


def _errors_of_a_check(tmp_path: Path, source: str, args: list[str]) -> list[dict]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	return _errors(_driftc("--dev", "--test-build-only", str(src), *args, "--json"))


def _errors_of_a_compile(tmp_path: Path, source: str, args: list[str]) -> list[dict]:
	src, out_bin = tmp_path / "main.drift", tmp_path / "bin"
	src.write_text(source, encoding="utf-8")
	cp = _driftc("--dev", str(src), *args, "--entry", "main::main", "-o", str(out_bin), "--json")
	assert cp.returncode != 0 and not out_bin.exists(), "program was accepted"
	return _errors(cp)


def _assert_runs(tmp_path: Path, source: str, args: list[str], expected: int = 42) -> None:
	src, out_bin = tmp_path / "main.drift", tmp_path / "bin"
	src.write_text(source, encoding="utf-8")
	cp = _driftc("--dev", str(src), *args, "--entry", "main::main", "-o", str(out_bin))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == expected


# ── One program ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_implementation_that_keeps_its_argument_is_rejected_by_a_check(tmp_path: Path, name: str) -> None:
	body, message, marker = _REJECTED[name]
	errors = _errors_of_a_check(tmp_path, _PRELUDE + body, _from_source())
	assert [(d["message"], (d["line"], d["column"])) for d in errors] == [(message, _position_of(_PRELUDE + body, marker))]


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_implementation_that_keeps_its_argument_is_rejected_with_the_stdlib_as_a_package(tmp_path: Path, stdlib_package: "StdlibPackage", name: str) -> None:
	"""`qualified_call` is the program that read a dead stack frame."""
	body, message, marker = _REJECTED[name]
	errors = _errors_of_a_compile(tmp_path, _PRELUDE + body, _as_package(stdlib_package, tmp_path))
	assert [(d["message"], (d["line"], d["column"])) for d in errors] == [(message, _position_of(_PRELUDE + body, marker))]


def test_implementation_that_keeps_its_argument_is_rejected_by_a_compile_from_source(tmp_path: Path) -> None:
	body, message, marker = _REJECTED["qualified_call"]
	errors = _errors_of_a_compile(tmp_path, _PRELUDE + body, _from_source())
	assert [(d["message"], (d["line"], d["column"])) for d in errors] == [(message, _position_of(_PRELUDE + body, marker))]


@pytest.mark.parametrize("name", sorted(_VALID))
def test_valid_program_compiles_and_runs(tmp_path: Path, name: str) -> None:
	_assert_runs(tmp_path, _PRELUDE + _VALID[name], _from_source())


def test_implementations_that_keep_nothing_compile_and_run(tmp_path: Path, stdlib_package: "StdlibPackage") -> None:
	"""5 + 5 (`hold`) and 10 + 10 (`own`) in the sum, 10 + 2 handed back."""
	_assert_runs(tmp_path, _KEEPS_NOTHING, _from_source())
	_assert_runs(tmp_path, _KEEPS_NOTHING, _as_package(stdlib_package, tmp_path))


def test_trait_named_through_another_module_is_the_same_trait(tmp_path: Path) -> None:
	"""`front` re-exports the trait of `base`; the implementation names it as `front.Put`."""
	src = tmp_path / "src"
	src.mkdir()
	(src / "base.drift").write_text("module base;\nuse trait Put;\nexport { Handle, Put, feed };\npub struct Handle { pub tag: Int }\npub trait Put { fn put(self: &Self, h: &Handle) nothrow -> Void; }\npub fn feed<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { s.put(h); }\n", encoding="utf-8")
	(src / "front.drift").write_text("module front;\nimport base;\nexport { base.* };\n", encoding="utf-8")
	source = """module main;
import std.core as core;
import front;
struct Keeper { pub c: core.Cell<Optional<&front.Handle>> }
implement front.Put for Keeper { pub fn put(self: &Keeper, h: &front.Handle) nothrow -> Void { self.c.set(Optional::Some(h)); } }
fn hold(s: &Keeper) nothrow -> Void { val h = front.Handle(tag = 42); front.feed<type Keeper>(s, h); }
pub fn main() nothrow -> Int { val k = Keeper(c = core.cell<type Optional<&front.Handle>>(Optional::None<type &front.Handle>())); hold(k); return 0; }
"""
	(src / "main.drift").write_text(source, encoding="utf-8")
	errors = _errors(_driftc("-M", str(src), *(str(src / f"{m}.drift") for m in ("main", "base", "front")), *_from_source(), "--test-build-only", "--json"))
	assert [(d["message"], (d["line"], d["column"])) for d in errors] == [(_STORE_PARAM, _position_of(source, "s, h); }\npub"))]


# ── The generic function is in a package ─────────────────────────────────────

_LIBRARY = """\
module acme.lib;
use trait Put;

export { Handle, Put, Count, feed, forward, start };

pub struct Handle { pub tag: Int }
pub trait Put { fn put(self: &Self, h: &Handle) nothrow -> Void; }
pub struct Count { pub n: Int }
implement Put for Count { pub fn put(self: &Count, h: &Handle) nothrow -> Void { } }
pub fn feed<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { s.put(h); }
pub fn forward<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { feed<type T>(s, h); }
pub fn start<T>(x: T) nothrow -> T { return move x; }
"""
_LIBRARY_WITH_A_LOCAL = _LIBRARY.replace("start }", "start, own }") + "pub fn own<T>(s: &T) nothrow -> Void require T is Put { val h = Handle(tag = 1); s.put(h); }\n"

_USER_PRELUDE = """\
module main;
import std.core as core;
import acme.lib as lib;

struct Keeper { pub c: core.Cell<Optional<&lib.Handle>> }
implement lib.Put for Keeper { pub fn put(self: &Keeper, h: &lib.Handle) nothrow -> Void { self.c.set(Optional::Some(h)); } }
fn keeper() nothrow -> Keeper { return Keeper(c = core.cell<type Optional<&lib.Handle>>(Optional::None<type &lib.Handle>())); }
fn clobber(n: Int) nothrow -> Int { val h = lib.Handle(tag = n); val p = &h; return p.tag; }
fn opt(o: Optional<&lib.Handle>) nothrow -> Int { match o { Some(p) => { return p.tag; }, None => { return 1; } } }
"""


def _package_program(call: str, *, long_lived: bool = False) -> str:
	parameter, local, argument = (", h: &lib.Handle", "", ", b") if long_lived else ("", "val h = lib.Handle(tag = 5); ", "")
	return _USER_PRELUDE + f"""
fn hold(s: &Keeper{parameter}) nothrow -> Int {{ {local}{call}; return 0; }}
pub fn main() nothrow -> Int {{ val b = lib.Handle(tag = 42); val k = keeper(); val z = hold(k{argument}); val c = clobber(5); return opt(k.c.get()); }}
"""


def _build_package(tmp_path: Path, pkgs: Path, package: str, source: str, *args: str) -> Path:
	"""Build the one-module package `package` into the directory `pkgs`."""
	src = tmp_path / "src" / Path(*package.split(".")) / "lib.drift"
	src.parent.mkdir(parents=True)
	src.write_text(source, encoding="utf-8")
	pkgs.mkdir(exist_ok=True)
	out = pkgs / f"{package}.dmp"
	built = _driftc("--dev", "-M", str(tmp_path / "src"), str(src), *args, "--package-id", package, "--package-version", "0.0.0", "--package-target", "drift-dev", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(out))
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	return out


def _deps(pkgs: Path, *packages: str) -> list[str]:
	return ["--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), *(a for p in packages for a in ("--dep", f"{p}@0.0.0"))]


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> Path:
	tmp_path = tmp_path_factory.mktemp("trait_lib")
	_build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY, *_from_source())
	return tmp_path / "pkgs"


@pytest.mark.parametrize("function", ["feed", "forward"])
def test_implementation_the_package_did_not_know_is_seen(tmp_path: Path, library: Path, function: str) -> None:
	args = [*_from_source(), *_deps(library, "acme.lib")]
	source = _package_program(f"lib.{function}<type Keeper>(s, h)")
	expected = [(_STORE_PARAM, _position_of(source, "s, h); return 0;"))]
	assert [(d["message"], (d["line"], d["column"])) for d in _errors_of_a_check(tmp_path, source, args)] == expected
	assert [(d["message"], (d["line"], d["column"])) for d in _errors_of_a_compile(tmp_path, source, args)] == expected
	_assert_runs(tmp_path, _package_program(f"lib.{function}<type Keeper>(s, h)", long_lived=True), args)


def test_generic_function_and_stdlib_both_from_packages(tmp_path: Path, stdlib_package: "StdlibPackage") -> None:
	"""What a deployed toolchain does."""
	std = _as_package(stdlib_package, tmp_path)
	_build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY, *std)
	args = [*std, *_deps(tmp_path / "pkgs", "acme.lib")]
	source = _package_program("lib.forward<type Keeper>(s, h)")
	assert [(d["message"], (d["line"], d["column"])) for d in _errors_of_a_compile(tmp_path, source, args)] == [(_STORE_PARAM, _position_of(source, "s, h); return 0;"))]
	_assert_runs(tmp_path, _package_program("lib.forward<type Keeper>(s, h)", long_lived=True), args)


def test_local_of_the_package_function_that_the_implementation_keeps(tmp_path: Path) -> None:
	"""The error is in the package function, and the message says so. A call with a type whose implementation keeps
	nothing is valid, whatever other implementations there are."""
	_build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY_WITH_A_LOCAL, *_from_source())
	args = [*_from_source(), *_deps(tmp_path / "pkgs", "acme.lib")]
	source = _package_program("lib.own<type Keeper>(s)")
	errors = _errors_of_a_check(tmp_path, source, args)
	assert [d["message"] for d in errors] == [_STORE_PARAM + _IN_PACKAGE]
	assert errors[0]["file"].endswith("lib.drift") and errors[0]["line"] == _LIBRARY_WITH_A_LOCAL[:_LIBRARY_WITH_A_LOCAL.index("pub fn own<T>")].count("\n") + 1
	# An implementation that keeps nothing: the same call is valid.
	_assert_runs(tmp_path, source.replace("{ self.c.set(Optional::Some(h)); }", "{ }").replace("return opt(k.c.get());", "return opt(k.c.get()) + 41;"), args)
	_assert_runs(tmp_path, _package_program("lib.own<type lib.Count>(lib.Count(n = 1)); lib.feed<type Keeper>(s, h)", long_lived=True), args)


def test_package_function_whose_body_cannot_be_checked_here_is_an_error(tmp_path: Path) -> None:
	pkg = _build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY, *_from_source())

	def break_body(payload: dict) -> None:
		entry = next(t for t in payload["generic_templates"] if t["fn_id"]["name"] == "start")
		text = json.dumps(entry["ir"])
		assert '"name": "x"' in text
		entry["ir"] = json.loads(text.replace('"name": "x"', '"name": "gone"'))

	_rewrite_module_payload(pkg, "acme.lib", break_body)
	source = _USER_PRELUDE + "pub fn main() nothrow -> Int { return lib.start<type Int>(42); }\n"
	errors = _errors_of_a_check(tmp_path, source, [*_from_source(), *_deps(tmp_path / "pkgs", "acme.lib")])
	message = "the program implements a trait that a package calls, and the body of the called package function 'start' cannot be checked with that implementation; the program is not accepted (MVP escape rule)"
	assert [(d["message"], d["line"]) for d in errors] == [(message, _position_of(source, "lib.start")[0])]


_WRAP_LIBRARY = """\
module acme.wrap;
import std.core.cmp as cmp;
import std.parse as parse;
use trait Put;

export { Put, Wrap };

pub trait Put { fn put(self: &Self, n: &Int) nothrow -> Void; }
pub struct Wrap<T> { pub inner: T, pub n: Int }
implement<T> cmp.Equatable for Wrap<T> require T is Put { pub fn eq(self: &Wrap<T>, other: &Wrap<T>) nothrow -> Bool { val t = &self.inner; t.put(other.n); return self.n == other.n; } }
implement<T> parse.TokenKind for Wrap<T> require T is Put { pub fn describe(self: &Wrap<T>) nothrow -> String { return "wrap"; } }
"""


def test_implementation_in_a_package_that_reaches_one_of_the_program(tmp_path: Path, stdlib_package: "StdlibPackage") -> None:
	"""`TokenStream.expect` of the stdlib calls `Wrap.eq` of `acme.wrap`, which calls `Keeper.put` of the program. None of
	the three knows the next one. The stdlib uses its own `Equatable` implementations as before."""
	std = _as_package(stdlib_package, tmp_path)
	_build_package(tmp_path, tmp_path / "pkgs", "acme.wrap", _WRAP_LIBRARY, *std)
	args = [*std, *_deps(tmp_path / "pkgs", "acme.wrap")]

	def program(parameter: str, local: str, argument: str) -> str:
		return f"""module main;
import std.core as core;
import std.parse as parse;
import std.source as source;
import acme.wrap as wrap;
struct Keeper {{ pub c: core.Cell<Optional<&Int>> }}
implement wrap.Put for Keeper {{ pub fn put(self: &Keeper, n: &Int) nothrow -> Void {{ self.c.set(Optional::Some(n)); }} }}
fn make(n: Int) nothrow -> wrap.Wrap<Keeper> {{ return wrap.Wrap<type Keeper>(inner = Keeper(c = core.cell<type Optional<&Int>>(Optional::None<type &Int>())), n = n); }}
fn hold(s: &mut parse.TokenStream<wrap.Wrap<Keeper>>{parameter}) nothrow -> Bool {{ {local}match s.expect(h, "k") {{ Ok(t) => {{ return true; }}, Err(e) => {{ return false; }} }} }}
pub fn main() nothrow -> Int {{
	val b = make(41);
	val p = source.SourcePos(byte_offset = 0, line = 1, column = 1);
	val at = source.SourceSpan(source_id = "t", start = p, end = p);
	var tokens: Array<parse.Token<wrap.Wrap<Keeper>>> = [];
	tokens.push(parse.Token<type wrap.Wrap<Keeper>>(kind = make(41), span = at));
	var s = parse.token_stream<type wrap.Wrap<Keeper>>(move tokens, at);
	if not hold(s{argument}) {{ return 1; }}
	return b.n + 1;
}}
"""

	source = program("", "val h = make(41); ", "")
	errors = _errors_of_a_check(tmp_path, source, args)
	assert [(d["message"], (d["line"], d["column"])) for d in errors] == [(_STORE_PARAM, _position_of(source, '(h, "k")'))]
	_assert_runs(tmp_path, program(", h: &wrap.Wrap<Keeper>", "", ", b"), args)


@pytest.mark.parametrize("implementer, expected", [("main", ["acme.lib"]), ("acme.lib", ["acme.lib"])])
def test_which_package_functions_are_checked_again_for_a_trait_implementation(implementer: str, expected: list[str]) -> None:
	"""A trait implementation counts only when it is named: nearly every program implements a trait whose method a package
	calls, and nearly none does more than its parameter types say."""
	table = SimpleNamespace(interface_bases={}, module_packages={"acme.lib": "acme.lib", "main": "main"})
	generic = {FunctionId(module="acme.lib", name="feed", ordinal=0): H.HBlock(statements=[H.HExprStmt(expr=H.HMethodCall(receiver=H.HVar(name="s"), method_name="put", args=[]))])}
	put = FunctionId(module=implementer, name="Keeper::put", ordinal=0)
	signatures = {put: SimpleNamespace(method_name="put", impl_trait_name="Put")}
	assert package_functions_to_check_again(generic, {}, signatures, table) == []
	assert [f.module for f in package_functions_to_check_again(generic, {}, signatures, table, {put})] == expected
