# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The `require` clause of a struct of a package is enforced in the program that uses the package.

A module payload carries the clause of every struct the module declares (`struct_requires`).  The consumer enforces it as
for a struct of its own source: same message, same code, at the use in the consumer.  Before, the clause was not in the
package and a consumer accepted `W<Array<Int>>` for `struct W<T> require T is Frozen`.

Every case is compiled twice, with the declarations in a package and with the same declarations in the program itself, and
the two must agree.  Only structs can have such a clause; the grammar has none for a variant or an interface.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.packages.dmir_pkg_v0 import canonical_json_bytes, load_dmir_pkg_v0, sha256_hex, write_dmir_pkg_v0
from lang.driftc.packages.provisional_dmir_v0 import requirements_problem

ROOT = Path(__file__).resolve().parents[3]

_IMPORTS = "import std.core as core; import std.core.shareable as shareable;"

# `Tag` and `Hidden` are not exported: a clause may name a private trait, and a private struct has a clause too.
# In `Named`, `NotNamed`, `want_named` and `want_not_named` the type parameter has the short name of the trait.
_DECLS = """\
pub struct Fz<T> require T is shareable.Frozen { pub v: Int }
pub struct Cp<T> require T is core.Copy { pub item: T }
pub struct Both<K, V> require K is core.Copy, V is shareable.Frozen { pub v: Int }
pub struct NotCp<T> require not (T is core.Copy) { pub v: Int }
trait Tag { fn tag(self: &Self) -> Int }
implement Tag for Int { pub fn tag(self: &Int) -> Int { return 1; } }
pub struct Tagged<T> require T is Tag { pub v: Int }
pub trait Into<U> { fn conv(self: &Self) -> U }
implement Into<Bool> for Int { pub fn conv(self: &Int) -> Bool { return true; } }
pub struct Conv<A, B> require A is Into<B> { pub v: Int }
pub struct SelfFz<T> require Self is shareable.Frozen { pub item: T }
pub variant Holder<T> { One(w: Fz<T>), Zero }
pub struct Unused<T> require T is shareable.Frozen { pub v: Int }
struct Hidden<T> require T is shareable.Frozen { v: Int }
pub type Callback = Fn(Int) nothrow -> Int;
pub fn use_private(n: Int) nothrow -> Int { val h = Hidden<type String>(v = n); return h.v; }
pub fn make_fz<T>(n: Int) nothrow -> Fz<T> require T is shareable.Frozen { return Fz<type T>(v = n); }
pub fn want_tag<T>(a: T) nothrow -> Int require T is Tag { return 1; }
pub struct Named<Frozen> require Frozen is shareable.Frozen { pub v: Int }
pub struct NotNamed<Frozen> require not (Frozen is shareable.Frozen) { pub v: Int }
pub fn want_named<Frozen>(a: &Frozen) nothrow -> Int require Frozen is shareable.Frozen { return 1; }
pub fn want_not_named<Frozen>(a: &Frozen) nothrow -> Int require not (Frozen is shareable.Frozen) { return 1; }
pub fn unstated<T>(n: Int) nothrow -> Int { val w = Fz<type T>(v = n); return w.v; }
"""

_NAMES = "Fz, Cp, Both, NotCp, Tagged, Into, Conv, SelfFz, Holder, Unused, use_private, make_fz, want_tag, Named, NotNamed, want_named, want_not_named, unstated"


# How a clause and an impl spell the argument of a trait, or the type an impl is for: id -> (in the impl, in the clause).
_SPELLINGS = {
	"array": ("Array<Int>", "Array<Int>"),
	"nested_array": ("Optional<Array<Int> >", "Optional<Array<Int> >"),
	"fn": ("Fn(Int) nothrow -> Int", "Fn(Int) nothrow -> Int"),
	"int32": ("Int32", "Int32"),
	"alias": ("Ints", "Ints"),
	"alias_in_impl": ("Pack<Int>", "Array<Bx<Int> >"),
	"alias_in_clause": ("Array<Bx<String> >", "Pack<String>"),
	"nothrow_fn_alias": ("Fn(Int) nothrow -> Int", "Handler"),
	"throwing_fn_alias": ("Fn(Int) -> Int", "Thrower"),
	"fn_in_alias": ("Array<Bx<Fn(Int) nothrow -> Int> >", "Pack<Handler>"),
}


def _identity_lib() -> tuple[str, str]:
	"""Exported names and declarations: for every spelling a type `S_x` with `Accepts<..>`, and a struct that requires that
	trait (`P_x`) and one that forbids it (`N_x`); the same for `Marked`, a trait implemented for the types themselves."""
	names = ["Accepts", "Bx", "Ints", "Pack", "Bxs", "Handler", "Thrower", "Self", "PSelf", "NSelf", "Marked", "PMarked", "NMarked", "Into", "Two", "PTwo", "NTwo", "G", "PG", "NG"]
	decls = """\
pub trait Accepts<U> { fn accepts(self: &Self) -> Int }
pub struct Bx<T> { pub v: T }
pub type Ints = Array<Int>;
pub type Pack<X> = Array<Bx<X> >;
pub type Bxs = Bx<String>;
pub type Handler = Fn(Int) nothrow -> Int;
pub type Thrower = Fn(Int) -> Int;
pub trait Self<U> { fn conv(self: &Self) -> U }
implement Self<Bool> for Int { pub fn conv(self: &Int) -> Bool { return true; } }
pub struct PSelf<T> require T is Self<Bool> { pub v: Int }
pub struct NSelf<T> require not (T is Self<Bool>) { pub v: Int }
pub trait Marked { fn marked(self: &Self) -> Int }
implement Marked for Array<Int> { pub fn marked(self: &Array<Int>) -> Int { return 1; } }
implement Marked for Int32 { pub fn marked(self: &Int32) -> Int { return 1; } }
implement Marked for Fn(Int) nothrow -> Int { pub fn marked(self: &Fn(Int) nothrow -> Int) -> Int { return 1; } }
implement Marked for Bx<Array<Int> > { pub fn marked(self: &Bx<Array<Int> >) -> Int { return 1; } }
implement Marked for Bxs { pub fn marked(self: &Bxs) -> Int { return 1; } }
pub struct PMarked<T> require T is Marked { pub v: Int }
pub struct NMarked<T> require not (T is Marked) { pub v: Int }
pub trait Into<U> { fn conv(self: &Self) -> U }
pub struct Two { pub v: Int }
implement Into<Bool> for Two { pub fn conv(self: &Two) -> Bool { return true; } }
implement Into<Int> for Two { pub fn conv(self: &Two) -> Int { return 1; } }
pub struct PTwo<T> require T is Into<Bool>, T is Into<Int> { pub v: Int }
pub struct NTwo<T> require not (T is Into<Int>) { pub v: Int }
pub struct G<T> { pub v: Int }
implement<T> Accepts<Array<T> > for G<T> { pub fn accepts(self: &G<T>) -> Int { return 1; } }
pub struct PG<T, E> require T is Accepts<Array<E> > { pub v: Int }
pub struct NG<T, E> require not (T is Accepts<Array<E> >) { pub v: Int }
"""
	for name, (in_impl, in_clause) in _SPELLINGS.items():
		names += [f"S_{name}", f"P_{name}", f"N_{name}"]
		decls += f"""\
pub struct S_{name} {{ pub v: Int }}
implement Accepts<{in_impl} > for S_{name} {{ pub fn accepts(self: &S_{name}) -> Int {{ return 1; }} }}
pub struct P_{name}<T> require T is Accepts<{in_clause} > {{ pub v: Int }}
pub struct N_{name}<T> require not (T is Accepts<{in_clause} >) {{ pub v: Int }}
"""
	return ", ".join(names), decls


# (the struct that requires, the struct that forbids, the type arguments: they satisfy the first and not the second)
_IDENTITY_USES = [(f"P_{n}", f"N_{n}", f"lib.S_{n}") for n in _SPELLINGS] + [
	("PSelf", "NSelf", "Int"), ("PTwo", "NTwo", "lib.Two"), ("PG", "NG", "lib.G<Int>, Int"),
	*(("PMarked", "NMarked", ty) for ty in ("Array<Int>", "Int32", "Fn(Int) nothrow -> Int", "lib.Bx<Array<Int> >", "lib.Bx<String>")),
]


def _stdlib() -> Path:
	return ROOT / "stdlib"


def _driver(*argv: str) -> subprocess.CompletedProcess:
	return subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *argv], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300))


def _build_package(base: Path, package_id: str, source: str, dest: Path, *extra: str) -> None:
	lib_src = (base / "src").joinpath(*package_id.split(".")) / "lib.drift"
	lib_src.parent.mkdir(parents=True)
	lib_src.write_text(source, encoding="utf-8")
	built = _driver("--stdlib-root", str(_stdlib()), "-M", str(base / "src"), str(lib_src), "--package-id", package_id, "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, *extra, "--emit-package", str(dest))
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-3000:]}\n{built.stderr[-3000:]}"


@pytest.fixture(scope="module")
def lib_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
	base = tmp_path_factory.mktemp("struct_requires")
	pkgs = base / "pkgs"
	pkgs.mkdir()
	_build_package(base, "acme.lib", f"module acme.lib;\n{_IMPORTS}\nexport {{ {_NAMES} }};\n{_DECLS}", pkgs / "lib.dmp")
	return pkgs


def _pkg_args(pkgs: Path, *deps: str) -> list[str]:
	out = ["--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs)]
	for dep in deps:
		out += ["--dep", f"{dep}@0.0.0"]
	return out


def _errors(cp: subprocess.CompletedProcess) -> list[tuple]:
	assert "Traceback" not in cp.stderr, cp.stderr[-3000:]
	diags = json.loads(cp.stdout)["diagnostics"]
	return [(Path(d["file"]).name, d["line"], d["phase"], d["severity"], d["code"], d["message"], tuple(d.get("notes") or ())) for d in diags]


def _both_ways(tmp_path: Path, lib_root: Path, main_body: str) -> tuple[list[str], list[str]]:
	"""The driver arguments for `main_body` against the package, and for the same text with the declarations in the
	program.  `lib.` stands for the package alias; both programs have `main_body` on the same lines."""
	outs: list[list[str]] = []
	for sub, imports, body, tail, args in (
		("pkg", _IMPORTS + " import acme.lib as lib;", main_body, "", _pkg_args(lib_root, "acme.lib")),
		("local", _IMPORTS, main_body.replace("lib.", ""), _DECLS, []),
	):
		src = tmp_path / sub / "main.drift"
		src.parent.mkdir(parents=True)
		src.write_text(f"module main;\n{imports}\n{body}\n{tail}", encoding="utf-8")
		outs.append(["--stdlib-root", str(_stdlib()), str(src), *args])
	return outs[0], outs[1]


def _compare(errs: list[tuple]) -> list[tuple]:
	"""The errors with the owner of the declarations written as in the single program (`__local__::main`)."""
	def same(text: str) -> str:
		return text.replace("acme.lib::acme.lib.", "acme.lib.").replace("acme.lib.", "__local__::main.")
	return [(*e[:5], same(e[5]), tuple(same(n) for n in e[6])) for e in errs]


@pytest.mark.parametrize("body, trait, struct", [
	pytest.param("pub fn main() nothrow -> Int { val w = lib.Fz<type Array<Int>>(v = 42); return w.v; }", "std.core.shareable.Frozen", "Fz", id="frozen"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.Cp<type Array<Int>>(item = [1]); return 42; }", "std.core.copy.Copy", "Cp", id="copy"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.Cp(item = [1]); return 42; }", "std.core.copy.Copy", "Cp", id="copy_inferred"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.Both<type Int, Array<Int>>(v = 42); return w.v; }", "std.core.shareable.Frozen", "Both", id="second_of_two"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.Both<type Array<Int>, Int>(v = 42); return w.v; }", "std.core.copy.Copy", "Both", id="first_of_two"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.NotCp<type Int>(v = 42); return w.v; }", "std.core.copy.Copy", "NotCp", id="negated"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.Tagged<type String>(v = 42); return w.v; }", "main.Tag", "Tagged", id="private_trait"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.Conv<type Int, String>(v = 42); return w.v; }", "main.Into", "Conv", id="trait_argument"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.SelfFz<type Array<Int>>(item = [1]); return 42; }", "std.core.shareable.Frozen", "SelfFz", id="self_subject"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.Named<type Array<Int>>(v = 42); return w.v; }", "std.core.shareable.Frozen", "Named", id="parameter_named_as_the_trait"),
	pytest.param("pub fn main() nothrow -> Int { val w = lib.NotNamed<type Int>(v = 42); return w.v; }", "std.core.shareable.Frozen", "NotNamed", id="parameter_named_as_the_trait_negated"),
	pytest.param("fn take(w: lib.Fz<Array<Int>>) nothrow -> Int { return w.v; } pub fn main() nothrow -> Int { return 42; }", "std.core.shareable.Frozen", "Fz", id="parameter"),
	pytest.param("pub fn main() nothrow -> Int { val h = lib.Holder<type Array<Int>>::One(lib.Fz<type Array<Int>>(v = 42)); match h { One(w) => { return w.v; }, Zero => { return 0; } } }", "std.core.shareable.Frozen", "Fz", id="in_a_variant"),
])
def test_consumer_is_rejected_as_the_single_program_is(tmp_path: Path, lib_root: Path, body: str, trait: str, struct: str) -> None:
	"""Same message, code, notes and source line as for the same struct declared in the program."""
	pkg, local = _both_ways(tmp_path, lib_root, body)
	pkg_cp, local_cp = _driver("--test-build-only", "--json", *pkg), _driver("--test-build-only", "--json", *local)
	pkg_errs, local_errs = _compare(_errors(pkg_cp)), _compare(_errors(local_cp))
	assert local_cp.returncode != 0 and local_errs, local_cp.stdout[-2000:]
	assert pkg_cp.returncode != 0 and pkg_errs == local_errs, f"package: {pkg_errs}\nsingle program: {local_errs}"
	file, line, phase, severity, code, message, _notes = pkg_errs[0]
	assert (phase, severity, code) == ("typecheck", "error", "E_REQUIREMENT_NOT_SATISFIED")
	assert (file, line) == ("main.drift", 3)
	assert trait in message and f"(required by struct '{struct}')" in message, message


_VALID = """\
fn held(h: lib.Holder<Int>) nothrow -> Int { match h { One(w) => { return w.v; }, Zero => { return 0; } } }
pub fn main() nothrow -> Int {
	val a = lib.Fz<type String>(v = 1);
	val b = lib.Cp(item = 2);
	val c = lib.Both<type Int, String>(v = 3);
	val d = lib.NotCp<type Array<Int>>(v = 4);
	val e = lib.Tagged<type Int>(v = 5);
	val f = lib.Conv<type Int, Bool>(v = 6);
	val h = lib.Holder<type Int>::One(lib.Fz<type Int>(v = 7));
	val i = lib.make_fz<type Bool>(8);
	val j = lib.Named<type Int>(v = 10);
	val k = lib.NotNamed<type Array<Int>>(v = 20);
	val n = 0;
	val xs = [1];
	if j.v + k.v + lib.want_named(n) + lib.want_not_named(xs) != 32 { return 1; }
	return a.v + b.item + c.v + d.v + e.v + f.v + held(move h) + i.v + lib.use_private(5) + lib.want_tag(9);
}
"""


def test_valid_uses_compile_and_run(tmp_path: Path, lib_root: Path) -> None:
	for args, name in zip(_both_ways(tmp_path, lib_root, _VALID), ("pkg", "local")):
		out = tmp_path / f"{name}_bin"
		cp = _driver("--dev", "--entry", "main::main", "-o", str(out), *args)
		assert cp.returncode == 0, f"{name}:\n{cp.stdout[-3000:]}\n{cp.stderr[-3000:]}"
		assert subprocess.run([str(out)], timeout=sanitizer_timeout(30)).returncode == 42, name


def test_a_type_is_the_same_type_in_a_package_and_in_source(tmp_path: Path) -> None:
	"""`Array`, `Fn` and `Int32` belong to no module, and an alias stands for its target: an impl and a clause that name
	the same type agree, whichever of them comes from a package, from another module or from the program. When they did
	not, the clause was unmet and its negation was met. The positive uses compile and run."""
	names, decls = _identity_lib()
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	lib = f"module acme.lib;\n{_IMPORTS}\nexport {{ {names} }};\n{decls}"
	_build_package(tmp_path, "acme.lib", lib, pkgs / "lib.dmp")
	# In the consumer: an impl of a package trait, for the clause of a package struct.
	own = "struct Own { v: Int } implement lib.Accepts<lib.Ints> for Own { pub fn accepts(self: &Own) -> Int { return 1; } }"
	uses = [*_IDENTITY_USES, ("P_array", "N_array", "Own"), ("P_alias", "N_alias", "Own")]
	good = "\n".join(f"\tn = n + lib.{p}<type {ty} >(v = 1).v;" for p, _n, ty in uses)
	valid = f"{own}\npub fn main() nothrow -> Int {{\n\tvar n = 0;\n{good}\n\treturn n;\n}}\n"
	invalid = own + "\n" + "\n".join(f"fn f{i}() nothrow -> Int {{ return lib.{n}<type {ty} >(v = 1).v; }}" for i, (_p, n, ty) in enumerate(uses)) + "\npub fn main() nothrow -> Int { return 0; }\n"
	for name, imports, tail, args in (
		("package", _IMPORTS + " import acme.lib as lib;", "", _pkg_args(pkgs, "acme.lib")),
		("modules", _IMPORTS + " import acme.lib as lib;", "", [str(tmp_path / "src" / "acme" / "lib" / "lib.drift"), "-M", str(tmp_path / "src"), "-M", str(tmp_path / "modules")]),
		("program", _IMPORTS, decls, []),
	):
		src = tmp_path / name / "main.drift"
		src.parent.mkdir()

		def write(body: str) -> list[str]:
			src.write_text(f"module main;\n{imports}\n{body.replace('lib.', '') if tail else body}{tail}", encoding="utf-8")
			return ["--stdlib-root", str(_stdlib()), str(src), *args]

		errs = json.loads(_driver("--test-build-only", "--json", *write(invalid)).stdout)["diagnostics"]
		assert [(e["line"], e["code"]) for e in errs] == [(4 + i, "E_REQUIREMENT_NOT_SATISFIED") for i in range(len(uses))], f"{name}: {errs}"
		out = tmp_path / f"{name}_bin"
		cp = _driver("--dev", "--entry", "main::main", "-o", str(out), *write(valid))
		assert cp.returncode == 0, f"{name}:\n{cp.stderr[-3000:]}"
		assert subprocess.run([str(out)], timeout=sanitizer_timeout(30)).returncode == len(uses), name


def test_function_alias_keeps_its_throw_mode_in_the_clause(tmp_path: Path) -> None:
	"""`Fn(Int) nothrow -> Int` and `Fn(Int) -> Int` are two types, also behind the aliases of a package."""
	names, decls = _identity_lib()
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	_build_package(tmp_path, "acme.lib", f"module acme.lib;\n{_IMPORTS}\nexport {{ {names} }};\n{decls}", pkgs / "lib.dmp")
	uses = "val a = lib.P_nothrow_fn_alias<type lib.S_throwing_fn_alias>(v = 1);\n\tval b = lib.P_throwing_fn_alias<type lib.S_nothrow_fn_alias>(v = 1);"
	for name, imports, body, tail, args in (("package", _IMPORTS + " import acme.lib as lib;", uses, "", _pkg_args(pkgs, "acme.lib")), ("program", _IMPORTS, uses.replace("lib.", ""), decls, [])):
		src = tmp_path / f"{name}.drift"
		src.write_text(f"module main;\n{imports}\npub fn main() nothrow -> Int {{\n\t{body}\n\treturn 0;\n}}\n{tail}", encoding="utf-8")
		errs = _errors(_driver("--test-build-only", "--json", "--stdlib-root", str(_stdlib()), str(src), *args))
		assert [(e[1], e[4]) for e in errs] == [(4, "E_REQUIREMENT_NOT_SATISFIED"), (5, "E_REQUIREMENT_NOT_SATISFIED")], f"{name}: {errs}"


def test_consumer_cannot_meet_a_clause_with_an_orphan_impl(tmp_path: Path) -> None:
	"""Spec 5.4: the package of an impl declares the trait or the head of the receiver. `Array`, `Fn` and `Int32` are
	declared by no package, and an alias for a type of another package does not make that type the consumer's own."""
	names, decls = _identity_lib()
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	_build_package(tmp_path, "acme.lib", f"module acme.lib;\n{_IMPORTS}\nexport {{ {names}, Id }};\n{decls}pub type Id<X> = X;\n", pkgs / "lib.dmp")
	src = tmp_path / "main.drift"
	args = ["--stdlib-root", str(_stdlib()), str(src), *_pkg_args(pkgs, "acme.lib")]

	def program(decl: str, target: str, trait: str = "lib.Marked", use: str | None = None) -> None:
		impl = f"implement {trait} for {target} {{ pub fn marked(self: &{use or target}) -> Int {{ return 1; }} }}"
		main = f"val w = lib.PMarked<type {use or target} >(v = 42); return w.v;" if trait == "lib.Marked" else "return 42;"
		src.write_text(f"module main;\nimport acme.lib as lib;\n{decl}\n{impl}\npub fn main() nothrow -> Int {{ {main} }}\n", encoding="utf-8")

	for decl, target, head in (
		("", "Array<Bool>", "'Array'"), ("", "Fn(Bool) nothrow -> Int", "'fn'"), ("", "Uint32", "'Uint32'"), ("", "lib.Two", "'acme.lib::acme.lib.Two'"),
		("type Other = lib.Two;", "Other", "'acme.lib::acme.lib.Two'"), ("type Bools = Array<Bool>;", "Bools", "'Array'"), ("type A = B; type B = lib.G<Bool>;", "A", "'acme.lib::acme.lib.G'"),
		("", "lib.Id<Bool>", "'Bool'"),
	):
		program(decl, target)
		errs = _errors(_driver("--test-build-only", "--json", *args))
		assert [(e[0], e[1], e[4]) for e in errs] == [("main.drift", 4, "E-IMPL-ORPHAN")] and f"type {head} are outside the current package" in errs[0][5], f"{decl} {target}: {errs}"

	own = "struct Own { v: Int } type Mine = Own; type Bools = Array<Bool>; pub trait Local { fn marked(self: &Self) -> Int }"
	for target, trait, use in (("Own", "lib.Marked", None), ("Mine", "lib.Marked", "Own"), ("Array<Bool>", "Local", None), ("Bools", "Local", None), ("lib.Two", "Local", None)):
		program(own, target, trait, use)
		out = tmp_path / "app_bin"
		cp = _driver("--dev", "--entry", "main::main", "-o", str(out), *args)
		assert cp.returncode == 0, f"{target} {trait}:\n{cp.stderr[-3000:]}"
		assert subprocess.run([str(out)], timeout=sanitizer_timeout(30)).returncode == 42

	# `lib.Id<Own>` is the type `Own`, so the impl is no orphan. (The receiver check does not read this alias of another module yet.)
	program(own, "lib.Id<Own>", use="Own")
	assert "E-IMPL-ORPHAN" not in [e[4] for e in _errors(_driver("--test-build-only", "--json", *args))]


def test_function_clause_may_name_a_private_trait(tmp_path: Path, lib_root: Path) -> None:
	"""`want_tag<T>` requires `T is Tag`, which `acme.lib` does not export. The consumer decides the clause (the call with
	an `Int` is in the program that runs above) and still cannot import the trait."""
	src = tmp_path / "main.drift"
	args = ["--test-build-only", "--json", "--stdlib-root", str(_stdlib()), str(src), *_pkg_args(lib_root, "acme.lib")]
	src.write_text("module main;\nimport acme.lib as lib;\npub fn main() nothrow -> Int { return lib.want_tag(\"a\"); }\n", encoding="utf-8")
	assert json.loads(_driver(*args).stdout)["diagnostics"][0]["message"] == "requirement not satisfied: String is acme.lib.Tag (required by function 'want_tag')"
	src.write_text("module main;\nimport acme.lib as lib;\nuse trait lib.Tag;\npub fn main() nothrow -> Int { return 0; }\n", encoding="utf-8")
	assert "module 'acme.lib' does not export trait 'Tag'" in json.loads(_driver(*args).stdout)["diagnostics"][0]["message"]


@pytest.mark.parametrize("decl, call", [("want_named", "val xs = [1]; return lib.want_named(xs);"), ("want_not_named", "val n = 1; return lib.want_not_named(n);")])
def test_function_clause_whose_parameter_is_named_as_the_trait(tmp_path: Path, lib_root: Path, decl: str, call: str) -> None:
	"""The clauses of functions are written by the same code as those of structs."""
	for args, name in zip(_both_ways(tmp_path, lib_root, f"pub fn main() nothrow -> Int {{ {call} }}"), ("pkg", "local")):
		cp = _driver("--test-build-only", "--json", *args)
		msgs = [d["message"] for d in json.loads(cp.stdout)["diagnostics"]]
		assert cp.returncode != 0 and len(msgs) == 1 and "std.core.shareable.Frozen" in msgs[0] and f"(required by function '{decl}')" in msgs[0], f"{name}: {msgs}"


def test_generic_function_that_does_not_repeat_the_clause(tmp_path: Path, lib_root: Path) -> None:
	"""`unstated<T>` builds `Fz<T>` without requiring `T is Frozen` itself: the instance is rejected when it is compiled."""
	for args, name in zip(_both_ways(tmp_path, lib_root, "pub fn main() nothrow -> Int { return lib.unstated<type Array<Int>>(42); }"), ("pkg", "local")):
		out = tmp_path / f"{name}_bin"
		cp = _driver("--dev", "--entry", "main::main", "-o", str(out), *args)
		assert cp.returncode != 0 and not out.exists(), f"{name}: accepted"
		assert "Array<Int> is std.core.shareable.Frozen (required by struct 'Fz') [E_REQUIREMENT_NOT_SATISFIED]" in cp.stderr and "Traceback" not in cp.stderr, f"{name}:\n{cp.stderr[-2000:]}"


def test_requirement_holds_through_a_second_package(tmp_path: Path, lib_root: Path) -> None:
	"""A package built against `acme.lib` is checked when it is built, and its consumer is checked for both packages'
	structs."""
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	(pkgs / "lib.dmp").write_bytes((lib_root / "lib.dmp").read_bytes())
	mid = """module acme.mid;
import acme.lib as lib; import std.core as core;
export { Outer, Plain };
pub struct Plain { pub name: String }
pub struct Outer<T> require T is core.Copy { pub inner: lib.Fz<T> }
"""
	_build_package(tmp_path, "acme.mid", mid, pkgs / "mid.dmp", *_pkg_args(lib_root, "acme.lib"))
	src = tmp_path / "main.drift"
	args = ["--stdlib-root", str(_stdlib()), str(src), *_pkg_args(pkgs, "acme.lib", "acme.mid")]
	head = "module main;\nimport acme.lib as lib; import acme.mid as mid;\n"
	src.write_text(head + "pub fn main() nothrow -> Int { val o = mid.Outer<type mid.Plain>(inner = lib.Fz<type mid.Plain>(v = 42)); return o.inner.v; }\n", encoding="utf-8")
	assert [(e[1], e[4], e[5]) for e in _errors(_driver("--test-build-only", "--json", *args))] == [(3, "E_REQUIREMENT_NOT_SATISFIED", "requirement not satisfied: acme.mid::acme.mid.Plain is std.core.copy.Copy (required by struct 'Outer')")]
	src.write_text(head + "pub fn main() nothrow -> Int { val o = mid.Outer<type Int>(inner = lib.Fz<type Int>(v = 42)); return o.inner.v; }\n", encoding="utf-8")
	out = tmp_path / "app_bin"
	cp = _driver("--dev", "--entry", "main::main", "-o", str(out), *args)
	assert cp.returncode == 0, cp.stderr[-3000:]
	assert subprocess.run([str(out)], timeout=sanitizer_timeout(30)).returncode == 42

	bad = tmp_path / "bad" / "src" / "acme" / "bad" / "lib.drift"
	bad.parent.mkdir(parents=True)
	bad.write_text("module acme.bad;\nimport acme.lib as lib;\nexport { f };\npub fn f() nothrow -> Int { val w = lib.Fz<type Array<Int>>(v = 1); return w.v; }\n", encoding="utf-8")
	cp = _driver("--stdlib-root", str(_stdlib()), "-M", str(tmp_path / "bad" / "src"), str(bad), "--package-id", "acme.bad", "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, *_pkg_args(lib_root, "acme.lib"), "--emit-package", str(tmp_path / "bad.dmp"))
	assert cp.returncode != 0 and "lib.drift:4:" in cp.stderr and "(required by struct 'Fz')" in cp.stderr, cp.stderr[-3000:]


# ── The stdlib as a package ─────────────────────────────────────────────────

def test_struct_requirements_of_the_stdlib_package(stdlib_package, tmp_path: Path) -> None:
	"""`ConstArc<T>` requires `T is Frozen` and `TokenStream<K>` requires `K is TokenKind`; named as the type of a
	parameter, only the clause of the struct can reject them. The answer is the same with the stdlib as source."""
	empty = tmp_path / "empty_stdlib"
	empty.mkdir()
	src = tmp_path / "main.drift"
	as_source = ["--stdlib-root", str(_stdlib()), str(src)]
	as_package = ["--stdlib-root", str(empty), str(src), "--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}", "--trust-store", str(stdlib_package.trust_path), "--dev", "--dev-core-trust-store", str(stdlib_package.trust_path)]
	for imports, ty, struct in (("import std.core as core;", "core.ConstArc<Array<Int>>", "ConstArc"), ("import std.parse as parse;", "parse.TokenStream<Int>", "TokenStream")):
		src.write_text(f"module main;\n{imports}\nfn take(a: &Int, w: {ty}) nothrow -> Int {{ return 1; }}\npub fn main() nothrow -> Int {{ return 42; }}\n", encoding="utf-8")
		pkg_errs, src_errs = (_errors(_driver("--test-build-only", "--json", *args)) for args in (as_package, as_source))
		assert src_errs and pkg_errs == src_errs, f"package: {pkg_errs}\nsource: {src_errs}"
		assert pkg_errs[0][1] == 3 and f"(required by struct '{struct}')" in pkg_errs[0][5]

	src.write_text("module main;\nimport std.core as core;\nfn take(w: core.ConstArc<Int>) nothrow -> Int { return *w.get(); }\npub fn main() nothrow -> Int { return take(core.const_arc(42)); }\n", encoding="utf-8")
	out = tmp_path / "app_bin"
	cp = _driver("--entry", "main::main", "-o", str(out), "--target-word-bits", "64", *as_package)
	assert cp.returncode == 0, cp.stderr[-3000:]
	assert subprocess.run([str(out)], timeout=sanitizer_timeout(30)).returncode == 42


# ── The payload ─────────────────────────────────────────────────────────────

def _edit_package(src: Path, dest: Path, module_id: str, edit) -> None:
	"""Write the package again with the payload of one module and the manifest changed by `edit`."""
	pkg = load_dmir_pkg_v0(src)
	manifest = json.loads(json.dumps(pkg.manifest))
	entry = next(m for m in manifest["modules"] if m["module_id"] == module_id)
	old_sha = entry["payload_blob"].split(":", 1)[1]
	payload = json.loads(pkg.blobs_by_sha256[old_sha].decode("utf-8"))
	edit(manifest, payload)
	new_bytes = canonical_json_bytes(payload)
	new_sha = sha256_hex(new_bytes)
	blobs = dict(pkg.blobs_by_sha256)
	blob_types, blob_names = {t.sha256: t.type for t in pkg.toc}, {t.sha256: t.name for t in pkg.toc}
	blob_types[new_sha], blob_names[new_sha] = blob_types.pop(old_sha), blob_names.pop(old_sha)
	del blobs[old_sha]
	blobs[new_sha] = new_bytes
	entry["payload_blob"] = f"sha256:{new_sha}"
	manifest["blobs"][f"sha256:{new_sha}"] = {**manifest["blobs"].pop(f"sha256:{old_sha}"), "length": len(new_bytes)}
	write_dmir_pkg_v0(dest, manifest_obj=manifest, blobs=blobs, blob_types=blob_types, blob_names=blob_names)


def _as_version_3(manifest: dict, payload: dict) -> None:
	manifest["payload_version"] = payload["payload_version"] = 3
	del payload["struct_requires"], payload["private_traits"]

	def without_throw_mode(target: dict) -> None:
		del target["fn_throws"]
		for arg in target["args"]:
			without_throw_mode(arg)

	aliases = payload["type_table"]["type_aliases"]
	assert any(a["name"] == "Callback" and a["target"]["fn_throws"] is False for a in aliases)
	for alias in aliases:
		without_throw_mode(alias["target"])


def _without_list(_manifest: dict, payload: dict) -> None:
	del payload["struct_requires"]


def _unreadable_entry(_manifest: dict, payload: dict) -> None:
	payload["struct_requires"][0]["require"] = {"kind": "xor"}


def _private_traits(change):
	"""An edit of the package that replaces the entry of the private trait `Tag` by `change(entry)`."""
	def edit(_manifest: dict, payload: dict) -> None:
		[entry] = payload["private_traits"]
		payload["private_traits"] = change(entry)
	return edit


_BAD_PRIVATE_TRAIT = "has a `private_traits` entry this compiler cannot read; rebuild the package with this compiler"


@pytest.mark.parametrize("edit, problem", [
	pytest.param(_as_version_3, "payload_version 3); this compiler reads only payload_kind 'provisional-dmir', payload_version 5: rebuild the package with this compiler", id="version_3"),
	pytest.param(_without_list, "has no `struct_requires` list; rebuild the package with this compiler", id="no_list"),
	pytest.param(_unreadable_entry, "has a `struct_requires` entry this compiler cannot read; rebuild the package with this compiler", id="unreadable_entry"),
	pytest.param(_private_traits(lambda e: [None]), _BAD_PRIVATE_TRAIT, id="private_trait_null"),
	pytest.param(_private_traits(lambda e: [{}]), _BAD_PRIVATE_TRAIT, id="private_trait_empty"),
	pytest.param(_private_traits(lambda e: [{**e, "require": {"kind": "xor"}}]), _BAD_PRIVATE_TRAIT, id="private_trait_unknown_require"),
])
def test_package_without_readable_struct_requirements_is_refused(tmp_path: Path, lib_root: Path, edit, problem: str) -> None:
	"""A package built before the list existed says version 3. There is no fallback that accepts every type argument."""
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	_edit_package(lib_root / "lib.dmp", pkgs / "lib.dmp", "acme.lib", edit)
	src = tmp_path / "main.drift"
	src.write_text("module main;\nimport acme.lib as lib;\npub fn main() nothrow -> Int { return lib.use_private(42); }\n", encoding="utf-8")
	args = ["--test-build-only", "--stdlib-root", str(_stdlib()), str(src), *_pkg_args(pkgs, "acme.lib")]
	cp = _driver("--json", *args)
	diags = json.loads(cp.stdout)["diagnostics"]
	assert cp.returncode == 1 and len(diags) == 1 and diags[0]["phase"] == "package", cp.stdout[-2000:]
	assert "package 'acme.lib', module 'acme.lib' (" in diags[0]["message"] and problem in diags[0]["message"], diags[0]["message"]
	cp = _driver(*args)
	assert cp.returncode == 1 and problem in cp.stderr and "Traceback" not in cp.stderr, cp.stderr[-2000:]


def test_payload_lists_every_struct_clause(lib_root: Path) -> None:
	pkg = load_dmir_pkg_v0(lib_root / "lib.dmp")
	entry = next(m for m in pkg.manifest["modules"] if m["module_id"] == "acme.lib")
	payload = json.loads(pkg.blobs_by_sha256[entry["payload_blob"].split(":", 1)[1]])
	listed = payload["struct_requires"]
	assert [e["name"] for e in listed] == ["Both", "Conv", "Cp", "Fz", "Hidden", "Named", "NotCp", "NotNamed", "SelfFz", "Tagged", "Unused"]
	assert [e["name"] for e in payload["private_traits"]] == ["Tag"]
	def problem(**changed: object) -> str | None:
		return requirements_problem({**payload, **changed}, package_id="acme.lib", module_id="acme.lib")

	assert problem() is None and problem(struct_requires=[], private_traits=[]) is None
	for bad in (None, {}, [None], [{"name": "A"}], [{"name": "", "require": listed[0]["require"]}], [listed[0], listed[0]]):
		assert problem(struct_requires=bad) is not None, bad
	assert problem(private_traits=None) == "has no `private_traits` list"
	[tag] = payload["private_traits"]
	[method] = tag["methods"]
	assert problem(private_traits=[{**tag, "require": listed[0]["require"]}]) is None
	assert problem(private_traits=[{**tag, "methods": [{**method, "return_type": None, "declared_terminal_throws": True}]}]) is None
	for bad_trait in (
		None, {}, {**tag, "name": "Other"}, {**tag, "trait_id": None}, {**tag, "trait_id": {**tag["trait_id"], "module": "acme.other"}},
		{**tag, "trait_id": {**tag["trait_id"], "package_id": "acme.other"}}, {**tag, "type_params": None}, {**tag, "type_params": [1]},
		{**tag, "require": {"kind": "xor"}}, {**tag, "require": {}}, {k: v for k, v in tag.items() if k != "require"}, {**tag, "methods": None}, {**tag, "methods": [None]},
		*({**tag, "methods": [{**method, **m}]} for m in ({"name": ""}, {"type_params": None}, {"params": None}, {"params": [None]}, {"params": [{"name": "self", "type": {}}]}, {"return_type": None}, {"return_type": {}}, {"require": {"kind": "xor"}}, {"declared_nothrow": None})),
	):
		assert problem(private_traits=[bad_trait]) == "has a `private_traits` entry this compiler cannot read", bad_trait
	assert problem(private_traits=[tag, tag]) is not None
