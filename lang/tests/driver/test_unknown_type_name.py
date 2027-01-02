# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An unqualified type name is a type of its module, a type parameter or a name of the type prelude; any other is an error.

`fn mk(h: &Nope)` compiled when nothing declares `Nope`, and `Optional<Nope>` ended in an internal error of the code
generator. A variant arm or a field of a generic struct took a type of that name from another module, although an import
binds a module, not its types (spec 7.1), so the name must be written `a.P`. `Int32` and `Uint32` in those two places
were read as undeclared types, and valid programs with them were rejected.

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
from lang.driftc.core.generic_type_expr import GenericTypeExpr
from lang.driftc.core.types_core import TypeKind, TypeTable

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


def _assert_runs_42(tmp_path: Path, std: list[str], files: dict[str, str]) -> None:
	out_bin = tmp_path / "bin"
	rc, diags = _driftc(*_write(tmp_path / "app", files), *std, "--entry", "main::main", "-o", str(out_bin))
	assert rc == 0, diags
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1000:])


# ── Rejected ───────────────────────────────────────────────────────
_HEAD = "module main;\nimport std.core as core;\nimport std.mem as mem;\n"
_MAIN = "pub fn main() nothrow -> Int { return 42; }\n"

# Each undeclared name is reported once, where it stands. Every line is a position of its own.
_EVERY_POSITION = _HEAD + """\
struct S { x: Int }
struct G<T> { t: T }
trait Tr { fn tr(self: &Self) nothrow -> Int }
trait TrOf<T> { fn of(self: &Self) nothrow -> Int }
interface Base<T> { fn base(self: &Self) nothrow -> Int }
fn id<T>(x: Int) nothrow -> Int { return x; }
fn yes<T>() nothrow -> Bool { return true; }
fn p_value(i: Nope) nothrow -> Int { return 1; }
fn p_optional(i: Optional<Nope>) nothrow -> Int { return 1; }
fn p_ref(i: &Nope) nothrow -> Int { return 1; }
fn p_generic(i: &Nope<Int>) nothrow -> Int { return 1; }
fn p_argument(i: &G<Nope>) nothrow -> Int { return 1; }
fn p_array(i: &mut Array<Nope>) nothrow -> Int { return 1; }
fn p_fn(i: Fn(Nope) nothrow -> Int) nothrow -> Int { return 1; }
fn p_qualified(i: &core.Arc<Nope>) nothrow -> Int { return 1; }
fn p_raw(i: RawPtr<Nope>) nothrow -> Int { return 1; }
fn p_trait(i: &Nope_Tr) nothrow -> Int { return 1; }
fn p_ptr(i: Nope_Ptr<Int>) nothrow -> Int { return 1; }
fn p_self(i: &Nope_Self) nothrow -> Int { return 1; }
fn other_param<U>(i: &Nope_T) nothrow -> Int { return 1; }
fn result() nothrow -> &Nope { while true { } }
fn throwing() throws Nope -> Int { return 1; }
fn needs<T>(x: T) nothrow -> Int require T is core.Shape<Nope> { return 1; }
trait TrMethod { fn m(self: &Self, x: &Nope) nothrow -> Int }
interface IParam { fn m(self: &Self, x: &Nope) nothrow -> Int }
interface IReturn { fn m(self: &Self) nothrow -> Optional<Nope> }
interface IParent : Base<Nope> { fn m(self: &Self) nothrow -> Int }
implement S { fn m(self: &S, x: &Nope) nothrow -> Int { return 1; } }
implement Tr for Nope { fn tr(self: &Self) nothrow -> Int { return 1; } }
implement G<Nope> { fn m(self: &G<Nope>, x: Optional<Nope>) nothrow -> Int { return 1; } }
implement TrOf<Nope_Tr> for S { fn of(self: &S) nothrow -> Int { return 1; } }
struct Field { x: Nope }
struct FieldOfGeneric<T> { t: T, x: Optional<Nope> }
variant Arm { A(x: Nope), B }
variant ArmOfGeneric<T> { A(x: Nope, t: T), B }
pub error Err { x: Nope }
type Alias = Nope;
type GenericAlias<T> = Array<Nope>;
const C: Nope = 1;
fn b_let() nothrow -> Int { val c: Optional<Nope> = Optional::None(); return 1; }
fn b_const() nothrow -> Int { const D: Nope = 1; return 1; }
fn b_cast() nothrow -> Int { val c = cast<Nope>(1); return 1; }
fn b_call() nothrow -> Int { return id<type Nope>(1); }
fn b_function_value() nothrow -> Int { val f: Fn(Int) nothrow -> Int = id<type Nope>; return f(1); }
fn b_assert() nothrow -> Int { assert(yes<type Nope>()); return 1; }
fn b_lambda() nothrow -> Int { val f = |x: &Nope| nothrow => { return 1; }; return 1; }
fn b_trait_argument() nothrow -> Int { val x = Optional<Nope_Tr>::None(); return 1; }
fn b_pattern(v: &Arm) nothrow -> Int { match v { Nope::B => { return 1; }, default => { return 2; } } }
""" + _MAIN


def test_undeclared_name_is_reported_at_every_position(tmp_path: Path, std: list[str]) -> None:
	# `Nope_X` stands for the real name `X`: a trait is no type, `Ptr` is `std.mem.Ptr`, `Self` and a type parameter
	# belong to the declaration around them.
	source = _EVERY_POSITION.replace("core.Shape", "Tr")
	expected, lines = [], []
	for number, line in enumerate(source.splitlines(), 1):
		for m in re.finditer(r"\bNope(?:_(\w+))?", line):
			expected.append((number, m.start() + 1, f"unknown type '{m.group(1) or 'Nope'}'"))
		lines.append(line.replace("Nope_", ""))
	assert len(expected) == 43
	errors = _errors(tmp_path, std, {"main.drift": "\n".join(lines) + "\n"})
	assert sorted((e.get("line"), e.get("column"), e["message"]) for e in errors) == expected
	assert [e.get("notes") for e in errors if e["message"] == "unknown type 'Tr'"] == [["'Tr' is a trait, not a type"]] * 3


# The base of a qualified call may also be a trait (spec 5.6.1), so the call reports it, not the check of type names.
def test_undeclared_base_of_a_qualified_call_is_reported_by_the_call(tmp_path: Path, std: list[str]) -> None:
	source = "module main;\nfn b_constructor() nothrow -> Int { val f = Nope::A(1); return 1; }\n" + _MAIN
	errors = _errors(tmp_path, std, {"main.drift": source})
	assert [(e.get("line"), e.get("column"), e["message"], e.get("code")) for e in errors] == [(2, source.splitlines()[1].index("Nope") + 1, "unknown type or trait 'Nope' in 'Nope::A'", "E-QMEM-UNKNOWN-BASE")]


# The code generator was the first to notice: "unsupported param type id".
def test_reported_program(tmp_path: Path, std: list[str]) -> None:
	source = "module main;\nfn mk(i: Optional<Nope>) nothrow -> Int { return 1; }\n" + _MAIN
	assert [(e.get("line"), e["message"]) for e in _errors(tmp_path, std, {"main.drift": source})] == [(2, "unknown type 'Nope'")]


# Spec 5.4.1 writes `implement Tr for Box<T>` without `implement<T>`: that `T` is a type parameter of the block. It is none
# in a block without a trait or deeper in the target type, and a name that means something else is reported. The first
# two crashed the code generator, the third was an internal error.
def test_implement_header_without_a_parameter_list(tmp_path: Path, std: list[str]) -> None:
	source = """\
module main;
import a as m;
struct Box<T> { v: T }
struct Wrap<T> { v: T }
struct Cup<T> { v: T }
trait Tr { fn tr(self: &Self) nothrow -> Int }
implement Tr for Box<T> { pub fn tr(self: &Box<T>) nothrow -> Int { val z: Optional<T> = Optional::None(); return 1; } }
implement Box<@Nope> { pub fn q(self: &Box<@Nope>, i: Optional<@Nope>) nothrow -> Int { return 1; } }
implement Box<@P> { pub fn r(self: &Box<@P>, i: &@P) nothrow -> Int { return i.x; } }
implement Tr for Wrap<@P> { pub fn tr(self: &Wrap<@P>) nothrow -> Int { return 1; } }
implement Tr for Cup<Array<@T>> { pub fn tr(self: &Cup<Array<@T>>) nothrow -> Int { return 1; } }
"""
	expected = [(number, name) for number, line in enumerate(source.splitlines(), 1) for name in re.findall(r"@(\w+)", line)]
	errors = _errors(tmp_path, std, {"a.drift": _A, "main.drift": source.replace("@", "") + _MAIN})
	assert sorted((e.get("line"), e["message"]) for e in errors) == [(number, f"unknown type '{name}'") for number, name in expected]
	notes = {e.get("line"): e.get("notes") for e in errors}
	assert notes[8] == ["to make 'Nope' a type parameter, write 'implement<Nope>'"]
	assert notes[9] == notes[10] == ["an import binds a module, not its types; write 'm.P'"]


# `use trait` brings the trait into scope by its bare name (spec 5.6.1); the call ended in "internal: missing CallInfo".
def test_used_trait_qualifies_a_call_by_its_bare_name(tmp_path: Path, std: list[str]) -> None:
	source = """\
module main;
import lib as l;
use trait l.Outer;
struct S { x: Int }
implement l.Outer for S { pub fn outer(self: &S) nothrow -> Int { return self.x; } }
pub fn main() nothrow -> Int { val s = S(x = 42); val o: Int = Outer::outer(s); return o; }
"""
	_assert_runs_42(tmp_path, std, {"lib.drift": _LIB, "main.drift": source})


_A = """\
module a;
export { P, Box, E, V, Mark, mk };
pub struct P { pub x: Int }
pub struct Box<T> { pub v: T }
pub error E { n: Int }
pub variant V { One(x: Int), Two }
pub interface Mark { fn mark(self: &Self) nothrow -> Int }
pub fn mk(x: Int) nothrow -> P { return P(x = x); }
"""
_B = _A.replace("module a;", "module b;")

# `{}` is the qualifier: without it every line names a type that only the imported module has.
_IMPORTED = """\
module main;
import std.core as core;
import a as m;
variant One {{ P(p: {0}P), Many(ps: Array<{0}P>) }}
variant Gen<T> {{ B(b: {0}Box<T>, p: {0}P), Nil }}
struct Pair<T> {{ p: {0}P, b: {0}Box<T>, t: T }}
type Alias = {0}P;
interface Base<T> {{ fn base(self: &Self) nothrow -> T }}
interface Derived : Base<{0}P> {{ fn more(self: &Self) nothrow -> Int }}
struct S {{ x: Int }}
fn throwing(x: Int) throws {0}E -> Int {{ throw m.E(n = x); }}
fn read(p: &{0}P) nothrow -> Int {{ return p.x; }}
fn same<T>(x: Int) nothrow -> Int {{ return x; }}
fn yes<T>() nothrow -> Bool {{ return true; }}
fn made(v: &{0}V) nothrow -> Int {{ match v {{ One(x) => {{ return *x; }}, default => {{ return 0; }} }} }}
"""
_IMPORTED_USE = """\
implement Derived for S {
	pub fn base(self: &S) nothrow -> m.P { return m.mk(self.x); }
	pub fn more(self: &S) nothrow -> Int { return self.x; }
}
fn caught() nothrow -> Int { try { return throwing(3); } catch m:E(e) { return e.n; } catch { return 100; } }
pub fn main() nothrow -> Int {
	assert(yes<type m.P>());
	val f: Fn(Int) nothrow -> Int = same<type m.P>;
	var sum = f(1);
	match One::P(m.mk(2)) { P(p) => { sum += p.x; }, Many(ps) => { return 1; } }
	sum += caught();
	match Gen<Int>::B(m.Box<type Int>(v = 4), m.mk(5)) { B(b, p) => { sum += b.v + p.x; }, Nil => { return 2; } }
	val pair = Pair<type Int>(p = m.mk(6), b = m.Box<type Int>(v = 7), t = 1);
	sum += pair.p.x + pair.b.v + pair.t;
	val s = S(x = 4);
	val d: Derived = s;
	sum += d.base().x;
	val alias: Alias = m.mk(4);
	sum += read(alias) + made(m.V::One(5));
	return sum;
}
"""


def test_type_of_an_imported_module_needs_its_qualifier(tmp_path: Path, std: list[str]) -> None:
	source = _IMPORTED.format("")
	expected = [
		(number, name)
		for number, line in enumerate(_IMPORTED.format("@").splitlines(), 1) for name in re.findall(r"@(\w+)", line)
	]
	errors = _errors(tmp_path, std, {"a.drift": _A, "main.drift": source + _MAIN})
	assert sorted((e.get("line"), e["message"]) for e in errors) == sorted((number, f"unknown type '{name}'") for number, name in expected)
	for e in errors:
		name = e["message"].split("'")[1]
		# `std.core` has a `Box` as well.
		modules = ["core", "m"] if name == "Box" else ["m"]
		assert e.get("notes") == [f"an import binds a module, not its types; write '{module}.{name}'" for module in modules], e


# `b` has the same names, so none of them is the only one in the program.
@pytest.mark.parametrize("others", [{}, {"b.drift": _B}], ids=["one_module", "two_modules"])
def test_qualified_type_in_the_same_places_runs(tmp_path: Path, std: list[str], others: dict[str, str]) -> None:
	source = _IMPORTED.format("m.") + _IMPORTED_USE
	if others:
		source = source.replace("import a as m;\n", "import a as m; import b as other;\n")
	_assert_runs_42(tmp_path, std, {"a.drift": _A, **others, "main.drift": source})


# ── Accepted ───────────────────────────────────────────────────────

# Own types and aliases win over types of the same name in imported modules, wherever they are declared; type
# parameters, `Self`, a trait before `::` and the prelude need no declaration in the module.
_IN_SCOPE = """\
module main;
import std.core as core;
import a as m;
use trait lib.Outer;
import lib as lib;
variant Arm { One(p: P, a: Arc), Two(e: E) }
struct Gen<T> { p: P, a: Optional<Arc>, t: T, c: Option2<T> }
struct Box<T> { v: T }
interface Named { fn name(self: &Self, other: &Later) nothrow -> Int }
trait Own { fn own(self: &Self) nothrow -> Int }
implement Named for Later { pub fn name(self: &Later, other: &Later) nothrow -> Int { return self.n + other.n; } }
implement Own for Later {
	pub fn own(self: &Later) nothrow -> Int { return self.n; }
}
implement Later { pub fn twice<U>(self: &Later, u: &U) nothrow -> Int { val r: &U = u; return self.n * 2; } }
implement lib.Outer for Later { pub fn outer(self: &Later) nothrow -> Int { return self.n; } }
implement Box<P> { pub fn number(self: &Box<P>) nothrow -> Int { return self.v; } }
fn deep(xs: &Array<Optional<P>>, r: RawPtr<Byte>, f: Fn(P) nothrow -> Arc) nothrow -> Int { return xs.len + f(1); }
fn inc(p: P) nothrow -> Arc { return p + 1; }
pub fn main() nothrow -> Int {
	var sum = 0;
	match Arm::One(1, 2) { One(p, a) => { sum += p + a; }, Two(e) => { return 1; } }
	match Arm::Two(E(code = 3)) { One(p, a) => { return 1; }, Two(e) => { sum += e.code; } }
	val g = Gen<type Int>(p = 4, a = Optional::Some(5), t = 13, c = Option2::Has(7));
	sum += g.p + g.t;
	match g.a { Some(a) => { sum += a; }, None => { return 1; } }
	match g.c { Has(c) => { sum += c; }, Hasnt => { return 1; } }
	val l = Later(n = 1);
	val own: Int = Own::own(l);
	val outer: Int = lib.Outer::outer(l);
	sum += own + outer + l.twice("u");
	val b = Box<type P>(v = 2);
	sum += b.number();
	val n: Named = Later(n = 0);
	sum += n.name(l);
	return sum;
}
type P = Int;
type Arc = Int;
struct Later { n: Int }
variant Option2<T> { Has(v: T), Hasnt }
pub error E { code: Int }
"""
_LIB = "module lib;\nexport { Outer };\npub trait Outer { fn outer(self: &Self) nothrow -> Int }\n"


def test_names_that_are_in_scope(tmp_path: Path, std: list[str]) -> None:
	_assert_runs_42(tmp_path, std, {"a.drift": _A, "lib.drift": _LIB, "main.drift": _IN_SCOPE})


# These were read as undeclared types of the module: "have Int32, expected Int32".
def test_fixed_width_types_for_ffi_in_a_variant_and_a_generic_struct(tmp_path: Path, std: list[str]) -> None:
	_assert_runs_42(tmp_path, std, {"main.drift": """\
module main;
import std.core as core;
variant V { I(x: Int32), U(y: Uint32), L(z: Uint64) }
struct G<T> { i: Int32, u: Uint32, xs: Array<Int32>, t: T }
interface Conv { fn conv(self: &Self, x: Int32) nothrow -> Uint32 }
struct S { k: Int }
implement Conv for S { pub fn conv(self: &S, x: Int32) nothrow -> Uint32 { return cast<Uint32>(cast<Int>(x) + self.k); } }
fn get(v: &V) nothrow -> Int { match v { I(x) => { return cast<Int>(*x); }, U(y) => { return cast<Int>(*y); }, L(z) => { return cast<Int>(*z); } } }
pub fn main() nothrow -> Int {
	val s = S(k = 1);
	val c: Conv = s;
	val g = G<type Int>(i = cast<Int32>(4), u = cast<Uint32>(5), xs = [cast<Int32>(6)], t = 7);
	val sum = get(V::I(cast<Int32>(1))) + get(V::U(cast<Uint32>(2))) + get(V::L(3u64));
	return sum + cast<Int>(g.i) + cast<Int>(g.u) + cast<Int>(g.xs[0]) + g.t + cast<Int>(c.conv(cast<Int32>(13)));
}
"""})


# The consumer reads the types of the package from its schemas. Its own `P` and `Tag` are not those.
def test_package_types_keep_the_scope_of_their_module(tmp_path: Path, std: list[str]) -> None:
	lib = """\
module klib;
export { P, Tag, V, G, open };
pub struct P { pub x: Int }
pub type Tag = Int;
pub variant V { One(p: P, t: Tag), Opt(o: Optional<P>, i: Int32) }
pub struct G<T> { pub p: P, pub v: V, pub t: T }
pub fn open<T>(g: &G<T>) nothrow -> Int { match &g.v { One(p, t) => { return p.x + *t; }, Opt(o, i) => { return cast<Int>(*i); } } }
"""
	pkg = tmp_path / "pkgs" / "klib.dmp"
	pkg.parent.mkdir()
	rc, diags = _driftc(*_write(tmp_path / "lib", {"klib.drift": lib}), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev")
	assert rc == 0, diags
	_assert_runs_42(tmp_path, [*std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent)], {"main.drift": """\
module main;
import klib as k;
struct P { y: String }
struct Tag { z: String }
variant V { One(p: P, t: Tag) }
pub fn main() nothrow -> Int {
	val mine = V::One(P(y = "a"), Tag(z = "b"));
	val a = k.G<type Int>(p = k.P(x = 1), v = k.V::One(k.P(x = 10), 11), t = 1);
	val b = k.G<type P>(p = k.P(x = 1), v = k.V::Opt(Optional::Some(k.P(x = 1)), cast<Int32>(18)), t = P(y = "c"));
	return k.open(a) + k.open(b) + a.p.x + b.p.x + a.t;
}
"""})


def test_schema_evaluation_does_not_look_in_other_modules() -> None:
	table = TypeTable()
	table.declare_struct("a", "P", ["x"], [])
	table.define_type_alias(module_id="a", name="Q", type_params=[], target=GenericTypeExpr.named("Int"))
	for name in ("P", "Q"):
		got = table.get(table._eval_generic_type_expr(GenericTypeExpr.named(name), [], module_id="main"))
		assert (got.kind, got.module_id) == (TypeKind.FORWARD_NOMINAL, "main")
	assert table._eval_generic_type_expr(GenericTypeExpr.named("Optional", [GenericTypeExpr.named("Int32")]), [], module_id="main") == table.ensure_variant_instantiated(table.ensure_optional_base(), [table.ensure_int32()])
