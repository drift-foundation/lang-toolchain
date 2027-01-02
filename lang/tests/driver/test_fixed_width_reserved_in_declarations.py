# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`Int8`, `Int16`, `Int64`, `Uint8`, `Uint16`, `F32` and `F64` are reserved outside `lang.abi.*` (spec 3.1), wherever a type is written.

Only local declarations, casts, interface methods and the call of a variant constructor were checked. `fn f(x: &Int8)`,
a field of that type or an alias compiled, and `fn f(x: Int8)` ended in an internal error of the code generator when a
program was built.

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
CODE = "E_FIXED_WIDTH_RESERVED"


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


@pytest.fixture
def std(stdlib_package: "StdlibPackage", tmp_path: Path) -> list[str]:
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	return ["--stdlib-root", str(empty), "--target-word-bits", "64", "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path)]


def _build(tmp_path: Path, std: list[str], files: dict[str, str]) -> tuple[int, list[dict]]:
	return _driftc(*_write(tmp_path / "app", files), *std, "--entry", "main::main", "-o", str(tmp_path / "bin"))


def _assert_runs_42(tmp_path: Path, std: list[str], files: dict[str, str]) -> None:
	rc, diags = _build(tmp_path, std, files)
	assert rc == 0, diags
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1000:])


def _places(source: str) -> list[tuple[int, int, str]]:
	return [(number, m.start() + 1, m.group()) for number, line in enumerate(source.splitlines(), 1) for m in re.finditer(r"\b(?:Int8|Int16|Int64|Uint8|Uint16|F32|F64)\b", line)]


def _reserved(diags: list[dict]) -> list[tuple[int, int, str]]:
	return sorted((d.get("line"), d.get("column"), d["message"].split("'")[1]) for d in diags if d.get("code") == CODE)


_HEAD = "module main;\nimport std.core as core;\n"
_MAIN = "pub fn main() nothrow -> Int { return 42; }\n"


# ── Rejected ───────────────────────────────────────────────────────

# One program each, and nothing uses the declaration.
@pytest.mark.parametrize("declaration", [
	"fn f(x: Int8) nothrow -> Int { return 1; }",
	"fn f(x: &Int8) nothrow -> Int { return 1; }",
	"variant V { A(x: Int8), B }",
	"struct S { x: Int8 }",
	"type A = Int8;",
], ids=["value_parameter", "reference_parameter", "variant_field", "struct_field", "alias"])
def test_unused_declaration(tmp_path: Path, std: list[str], declaration: str) -> None:
	source = _HEAD + declaration + "\n" + _MAIN
	rc, diags = _build(tmp_path, std, {"main.drift": source})
	assert rc != 0
	assert [d["message"] for d in diags] == ["fixed-width type 'Int8' is reserved in v1; use Int/Uint/Float or Byte"]
	assert _reserved(diags) == _places(source)


@pytest.mark.parametrize("name", ["Int8", "Int16", "Int64", "Uint8", "Uint16", "F32", "F64"])
def test_every_reserved_name(tmp_path: Path, std: list[str], name: str) -> None:
	source = _HEAD + f"fn f(x: &{name}) nothrow -> Int {{ return 1; }}\nstruct S {{ x: Optional<{name}> }}\n" + _MAIN
	rc, diags = _build(tmp_path, std, {"main.drift": source})
	assert rc != 0
	assert _reserved(diags) == _places(source) and len(diags) == 2, diags


# Every line is a position of its own.
_EVERY_POSITION = _HEAD + """\
struct S { x: Int }
struct G<T> { t: T }
trait Tr { fn tr(self: &Self) nothrow -> Int }
trait TrOf<T> { fn of(self: &Self) nothrow -> Int }
interface Base<T> { fn base(self: &Self) nothrow -> Int }
fn id<T>(x: Int) nothrow -> Int { return x; }
fn yes<T>() nothrow -> Bool { return true; }
fn p_value(i: Int8) nothrow -> Int { return 1; }
fn p_optional(i: Optional<Int8>) nothrow -> Int { return 1; }
fn p_ref(i: &mut Int8) nothrow -> Int { return 1; }
fn p_argument(i: &G<Int8>) nothrow -> Int { return 1; }
fn p_array(i: &Array<Int8>) nothrow -> Int { return 1; }
fn p_fn(i: Fn(Int8) nothrow -> Uint8) nothrow -> Int { return 1; }
fn p_qualified(i: &core.Arc<Int8>) nothrow -> Int { return 1; }
fn p_raw(i: RawPtr<Int8>) nothrow -> Int { return 1; }
fn p_generic<T>(t: &T, i: &F64) nothrow -> Int { return 1; }
fn result() nothrow -> &Int8 { while true { } }
fn needs<T>(x: T) nothrow -> Int require T is TrOf<Int8> { return 1; }
trait TrMethod { fn m(self: &Self, x: &Int8) nothrow -> F32 }
interface IParam { fn m(self: &Self, x: &Int8) nothrow -> Int }
interface IReturn { fn m(self: &Self) nothrow -> Optional<Int64> }
interface IParent : Base<Int8> { fn m(self: &Self) nothrow -> Int }
implement S { fn m(self: &S, x: &Int8) nothrow -> Int { return 1; } }
implement Tr for G<Int8> { fn tr(self: &G<Int8>) nothrow -> Int { return 1; } }
implement G<Int16> { fn m(self: &G<Int16>, x: Optional<Int8>) nothrow -> Int { return 1; } }
implement TrOf<Int8> for S { fn of(self: &S) nothrow -> Int { return 1; } }
struct Field { x: Int8 }
struct FieldOfGeneric<T> { t: T, x: Optional<Uint16> }
variant Arm { A(x: Int8), B }
variant ArmOfGeneric<T> { A(x: Int8, t: T), B }
type Alias = Int8;
type GenericAlias<T> = Array<Int8>;
fn b_let() nothrow -> Int { val c: Optional<Int8> = Optional::None(); return 1; }
fn b_const() nothrow -> Int { const D: Int8 = 1; return 1; }
fn b_cast() nothrow -> Int { val c = cast<Uint8>(1); return 1; }
fn b_call() nothrow -> Int { return id<type Int8>(1); }
fn b_function_value() nothrow -> Int { val f: Fn(Int) nothrow -> Int = id<type Int8>; return f(1); }
fn b_assert() nothrow -> Int { assert(yes<type Int8>()); return 1; }
fn b_lambda() nothrow -> Int { val f = |x: &Int8| nothrow => { return 1; }; return 1; }
fn b_constructor() nothrow -> Int { val x = Optional<Int8>::None(); return 1; }
fn b_for_in() nothrow -> Int { for Int8 x in [1, 2] { } return 1; }
fn b_for_count() nothrow -> Int { for (Int8 i = 0; i < 3; i = i + 1) { } return 1; }
fn b_arm() nothrow -> Int { val a = Arm::A(1); val b = Arm::B(); return 1; }
"""
# An error that an earlier phase reports stands next to these.
_WITH_A_SECOND_ERROR = """\
pub error Err { x: Int8 }
const C: Int8 = 1;
extern "C" fn c_function(x: Int8) nothrow -> Int;
fn throwing() throws Int8 -> Int { return 1; }
"""


@pytest.mark.parametrize("more", ["", _WITH_A_SECOND_ERROR], ids=["type_check", "earlier_error"])
def test_reported_once_at_every_position(tmp_path: Path, std: list[str], more: str) -> None:
	source = _EVERY_POSITION + more + _MAIN
	rc, diags = _build(tmp_path, std, {"main.drift": source})
	assert rc != 0
	assert _reserved(diags) == _places(source)
	assert len(_places(source)) == (44 if more else 40)


# The package was written: no function of it has to be compiled for a field or a generic signature.
def test_package_producer_rejects(tmp_path: Path, std: list[str]) -> None:
	source = "module klib;\nexport { P, f };\npub struct P { pub x: Int8 }\npub fn f<T>(t: &T, x: &Int8) nothrow -> Int { return 1; }\n"
	pkg = tmp_path / "klib.dmp"
	rc, diags = _driftc(*_write(tmp_path / "lib", {"klib.drift": source}), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc != 0 and not pkg.exists()
	assert _reserved(diags) == _places(source)


# The report names the file that holds the type, for each module.
def test_imported_module(tmp_path: Path, std: list[str]) -> None:
	lib = "module lib;\nexport { P };\npub struct P { pub x: Int8 }\n"
	main = "module main;\nimport lib as l;\nfn f(p: &l.P, y: &Int16) nothrow -> Int { return 1; }\n" + _MAIN
	rc, diags = _build(tmp_path, std, {"lib.drift": lib, "main.drift": main})
	assert rc != 0
	assert sorted((Path(d["file"]).name, d["line"], d["code"]) for d in diags) == [("lib.drift", 3, CODE), ("main.drift", 3, CODE)]


# A type parameter or a declaration of the module does not free a reserved name.
def test_declared_name_stays_reserved(tmp_path: Path, std: list[str]) -> None:
	source = "module main;\nfn f<F32>(x: &F32) nothrow -> Int { return 1; }\nstruct Int8 { n: Int }\nfn g(x: &Int8) nothrow -> Int { return x.n; }\n" + _MAIN
	rc, diags = _build(tmp_path, std, {"main.drift": source})
	assert rc != 0
	assert [(line, name) for line, _column, name in _reserved(diags)] == [(2, "F32"), (4, "Int8")]


# `Float32` is not among the reserved names of spec 3.1, so it is a name like any other.
def test_undeclared_float32(tmp_path: Path, std: list[str]) -> None:
	source = "module main;\nfn f(x: &Float32) nothrow -> Int { val y: Optional<Float64> = Optional::None(); return 1; }\n" + _MAIN
	rc, diags = _build(tmp_path, std, {"main.drift": source})
	assert rc != 0
	assert [d["message"] for d in diags] == ["unknown type 'Float32'", "unknown type 'Float64'"]


# ── Accepted ───────────────────────────────────────────────────────

def test_declared_float32_runs(tmp_path: Path, std: list[str]) -> None:
	_assert_runs_42(tmp_path, std, {"main.drift": """\
module main;
struct Float32 { bits: Int }
fn read(x: &Float32) nothrow -> Int { val y: &Float32 = x; return y.bits; }
pub fn main() nothrow -> Int { val f: Float32 = Float32(bits = 42); return read(f); }
"""})


def test_available_fixed_width_types_run_in_the_same_declarations(tmp_path: Path, std: list[str]) -> None:
	_assert_runs_42(tmp_path, std, {"main.drift": """\
module main;
struct S { a: Int32, b: Uint32, c: Uint64, d: Byte }
variant V { A(x: Int32), B }
type Word = Uint64;
fn sum(s: &S, v: &V, w: Word) nothrow -> Int {
	val arm: Int = match v { A(x) => { cast<Int>(*x) }, B => { 0 } };
	return cast<Int>(s.a) + cast<Int>(s.b) + cast<Int>(s.c) + cast<Int>(s.d) + arm + cast<Int>(w);
}
pub fn main() nothrow -> Int {
	val s = S(a = cast<Int32>(1), b = cast<Uint32>(2), c = 3u64, d = cast<Byte>(4));
	return sum(s, V::A(cast<Int32>(12)), 20u64);
}
"""})


# Spec 3.1 allows the names in `lang.abi.*`.
def test_abi_module_runs(tmp_path: Path, std: list[str]) -> None:
	_assert_runs_42(tmp_path, std, {"lang/abi/net.drift": """\
module lang.abi.net;
export { answer };
struct Header { kind: RawPtr<Uint8>, size: Optional<Int64> }
variant Part { Small(x: Optional<Int16>), None_ }
type Octet = Uint8;
fn peek(h: &Header, o: &Octet) nothrow -> Int { return 1; }
pub fn answer() nothrow -> Int { return 42; }
""", "main.drift": "module main;\nimport lang.abi.net as net;\npub fn main() nothrow -> Int { return net.answer(); }\n"})
