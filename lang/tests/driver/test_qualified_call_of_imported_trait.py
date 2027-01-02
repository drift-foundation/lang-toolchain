# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`Trait::method(value, ..)` with a trait of another module.

The language specification (5.6.1, 22.2.4) allows two spellings: the bare name of a trait that the module names in a
`use trait` directive, and the module-qualified name, which needs no directive. The bare one stopped with
`internal: missing CallInfo for callsite_id`. A base that names nothing in scope is an error that says so.

The valid programs are compiled, linked and run: with the trait in another source module, and in a package.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

_ERR = """\
module acme.err;

export { Plain, Gen, Text, Mark };

pub trait Plain { fn plain(self: Self) nothrow -> Int; fn peek(self: &Self) nothrow -> Int; }
pub trait Gen<A> { fn gen(self: &Self, a: A) nothrow -> A; }
pub trait Text { fn text(self: &Self) nothrow -> String; }
pub struct Mark { pub n: Int }
implement Plain for Mark { pub fn plain(self: Mark) nothrow -> Int { return self.n; } pub fn peek(self: &Mark) nothrow -> Int { return self.n; } }
"""

# Generic functions that name a trait of `acme.err` by its bare name. Their callers need no directive.
_MID = """\
module acme.mid;
import acme.err as err;
import std.meta as meta;
use trait err.Plain;
use trait err.Gen;

export { taken, peeked, generic, macro_info };

pub fn taken<T>(x: T) nothrow -> Int require T is err.Plain { return Plain::plain(move x); }
pub fn peeked<T>(x: &T) nothrow -> Int require T is err.Plain { return Plain::peek(x); }
pub fn generic<T>(x: &T) nothrow -> Int require T is err.Gen<Int> { return Gen<Int>::gen(x, 1); }
// The target of `mid.info!(a, b)`.
pub fn macro_info(a: Int, b: Int, src: meta.Caller) nothrow -> Int { val _ = move src; return a + b; }
"""

_CODE = """\
pub struct Code { pub n: Int }
implement err.Plain for Code { pub fn plain(self: Code) nothrow -> Int { return self.n; } pub fn peek(self: &Code) nothrow -> Int { return self.n; } }
implement err.Gen<Int> for Code { pub fn gen(self: &Code, a: Int) nothrow -> Int { return self.n + a; } }
"""

_PRELUDE = "module main;\nimport acme.err as err;\nimport acme.mid as mid;\n"

# The exit code names the group of calls that went wrong.
_VALID = _PRELUDE + "use trait err.Plain;\nuse trait err.Gen;\n" + _CODE + """\
fn finding<T>(x: T) nothrow -> Int require T is err.Plain { return Plain::plain(move x); }
fn borrowed<T>(x: T) nothrow -> Int require T is err.Plain { return Plain::peek(&x); }
fn qualified<T>(x: T) nothrow -> Int require T is err.Plain { return err.Plain::plain(move x); }
fn in_lambda<T>(x: T) nothrow -> Int require T is err.Plain { return (| | nothrow => { return Plain::peek(&x); })(); }
fn in_statements<T>(x: T) nothrow -> Int require T is err.Plain {
	assert(Plain::peek(&x) == 1, "peek");
	val m = {"a": Plain::peek(&x), "b": err.Plain::peek(&x)};
	if Plain::peek(&x) != 1 { return 1000; }
	return match Optional::Some(Plain::peek(&x)) { Some(v) => { v - 1 + m.len() }, None => { 1000 } };
}
fn add(a: Int, b: Int) nothrow -> Int { return a + b; }
pub fn main() nothrow -> Int {
	val c = Code(n = 1);
	val sum = finding<type Code>(Code(n = 1)) + borrowed<type Code>(Code(n = 1)) + qualified<type Code>(Code(n = 1)) + in_lambda<type Code>(Code(n = 1));
	if sum != 4 { return 1; }
	if in_statements<type Code>(Code(n = 1)) != 2 { return 2; }
	if add(Plain::plain(Code(n = 1)), Plain::peek(&c)) != 2 { return 3; }
	if Plain::plain(err.Mark(n = 5)) != 5 { return 4; }
	if Gen<Int>::gen(&c, 1) != 2 { return 5; }
	if mid.taken<type Code>(Code(n = 3)) + mid.peeked<type Code>(c) + mid.generic<type Code>(c) != 6 { return 6; }
	return 42;
}
"""

# No directive: the module-qualified name is enough, for every kind of position.
_VALID_WITHOUT_DIRECTIVE = _PRELUDE + _CODE + """\
fn peeked<T>(x: T) nothrow -> Int require T is err.Plain {
	assert(err.Plain::peek(&x) == 40, "peek");
	return err.Plain::peek(&x);
}
pub fn main() nothrow -> Int { return peeked<type Code>(Code(n = 40)) + mid.taken<type Code>(Code(n = 1)) + acme.err.Plain::plain(Code(n = 1)); }
"""

# The trait of the module itself is the nearer one; the imported one is written with its module.
_VALID_OWN_TRAIT = _PRELUDE + "use trait err.Plain;\n" + _CODE + """\
pub trait Plain { fn plain(self: Self) nothrow -> Int; }
implement Plain for Code { pub fn plain(self: Code) nothrow -> Int { return self.n + 1; } }
pub fn main() nothrow -> Int { return Plain::plain(Code(n = 20)) + err.Plain::plain(Code(n = 21)); }
"""

# Arguments of a macro call: a macro target of another module, and `log.info!`. A caller of a macro imports `std.meta`.
_VALID_IN_MACRO_CALLS = _PRELUDE + "import std.log as log;\nimport std.meta as meta;\nuse trait err.Plain;\nuse trait err.Text;\n" + _CODE + """\
implement err.Text for Code { pub fn text(self: &Code) nothrow -> String { return "event"; } }
fn logged<T>(l: &log.Logger, x: &T) nothrow -> Void require T is err.Text { log.info!(l, Text::text(x)); log.info!(l, err.Text::text(x)); }
fn summed<T>(x: &T) nothrow -> Int require T is err.Plain { return mid.info!(Plain::peek(x), mid.info!(err.Plain::peek(x), (| | nothrow => { return Plain::peek(x); })())); }
pub fn main() nothrow -> Int {
	val c = Code(n = 14);
	val l = log.create_logger("test", log.config_builder().build());
	logged<type Code>(l, c);
	return summed<type Code>(c);
}
"""


def _main(call: str) -> str:
	return f"pub fn main() nothrow -> Int {{ return {call}; }}\n"


def _generic(body: str) -> str:
	return f"fn go<T>(x: T) nothrow -> Int require T is err.Plain {{ {body} }}\n" + _main("go<type Code>(Code(n = 40))")


_NOT_IN_SCOPE = "trait 'Plain' is not in scope in 'Plain::plain'"

# (directives, body, message, code, text the span starts at)
_REJECTED: dict[str, tuple[str, str, str, str, str]] = {
	"bare_name_without_directive": ("", _generic("return Plain::plain(move x);"), _NOT_IN_SCOPE, "E-QMEM-TRAIT-NOT-IN-SCOPE", "Plain::plain(move"),
	"bare_name_without_directive_on_a_value": ("", _main("Plain::plain(Code(n = 40))"), _NOT_IN_SCOPE, "E-QMEM-TRAIT-NOT-IN-SCOPE", "Plain::plain(Code"),
	"bare_name_whose_result_is_used": ("", _generic("val r = Plain::plain(move x); return r + 1;"), _NOT_IN_SCOPE, "E-QMEM-TRAIT-NOT-IN-SCOPE", "Plain::plain(move"),
	"unknown_name": ("use trait err.Plain;\n", _generic("return Nope::plain(move x);"), "unknown type or trait 'Nope' in 'Nope::plain'", "E-QMEM-UNKNOWN-BASE", "Nope::"),
	"unknown_name_without_arguments": ("", _main("Nope::plain()"), "unknown type or trait 'Nope' in 'Nope::plain'", "E-QMEM-UNKNOWN-BASE", "Nope::"),
	"type_parameter": ("use trait err.Plain;\n", _generic("return T::plain(move x);"), "type parameter 'T' cannot qualify a call: write `value.plain(...)` or `Trait::plain(value, ...)`", "E-QMEM-TYPE-PARAM", "T::"),
	"builtin_type": ("", _main("Int::plain(3)"), "E-QMEM-NO-MEMBER: member 'plain' not found on type 'Int'", "E-QMEM-NO-MEMBER", "Int::"),
}


def _driftc(*args: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(stdlib_root() or ROOT / "stdlib"), *args], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(240))


def _write(root: Path, sources: dict[str, str]) -> list[str]:
	paths = []
	for module, text in sources.items():
		path = root / Path(*module.split(".")) / "lib.drift"
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
		paths.append(str(path))
	return ["-M", str(root), *paths]


def _errors(root: Path, sources: dict[str, str]) -> list[dict]:
	cp = _driftc("--test-build-only", *_write(root, sources), "--json")
	assert cp.stdout.strip(), f"no JSON output; stderr:\n{cp.stderr[-1500:]}"
	return [d for d in json.loads(cp.stdout).get("diagnostics", []) if d.get("severity") == "error"]


def _assert_runs(tmp_path: Path, args: list[str]) -> None:
	out_bin = tmp_path / "bin"
	cp = _driftc("--dev", *args, "--entry", "main::main", "-o", str(out_bin))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


def _dep_args(pkgs: Path, *packages: str) -> list[str]:
	return ["--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), *(a for p in packages for a in ("--dep", f"{p}@0.0.0"))]


@pytest.fixture(scope="module")
def packages(tmp_path_factory: pytest.TempPathFactory) -> list[str]:
	"""`acme.err`, and `acme.mid` built against it. Returns the arguments to use both."""
	tmp_path = tmp_path_factory.mktemp("pkgs")
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	for package, source, deps in (("acme.err", _ERR, []), ("acme.mid", _MID, _dep_args(pkgs, "acme.err"))):
		built = _driftc(*_write(tmp_path / package, {package: source}), *deps, "--package-id", package, "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(pkgs / f"{package}.dmp"))
		assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	return _dep_args(pkgs, "acme.err", "acme.mid")


@pytest.mark.parametrize("source", [_VALID, _VALID_WITHOUT_DIRECTIVE, _VALID_OWN_TRAIT, _VALID_IN_MACRO_CALLS], ids=["directive", "no_directive", "own_trait", "macro_calls"])
def test_trait_of_another_source_module_compiles_and_runs(tmp_path: Path, source: str) -> None:
	_assert_runs(tmp_path, _write(tmp_path / "src", {"main": source, "acme.err": _ERR, "acme.mid": _MID}))


@pytest.mark.parametrize("source", [_VALID, _VALID_WITHOUT_DIRECTIVE, _VALID_IN_MACRO_CALLS], ids=["directive", "no_directive", "macro_calls"])
def test_trait_of_a_package_compiles_and_runs(tmp_path: Path, packages: list[str], source: str) -> None:
	_assert_runs(tmp_path, [*_write(tmp_path / "src", {"main": source}), *packages])


def _position_of(source: str, marker: str) -> tuple[int, int]:
	offset = source.index(marker)
	return source.count("\n", 0, offset) + 1, offset - (source.rfind("\n", 0, offset) + 1) + 1


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_base_that_names_nothing_in_scope_is_one_error(tmp_path: Path, name: str) -> None:
	directives, body, message, code, marker = _REJECTED[name]
	source = "module main;\nimport acme.err as err;\n" + directives + _CODE + body
	errors = _errors(tmp_path / "src", {"main": source, "acme.err": _ERR})
	assert [(d["message"], d["code"], (d["line"], d["column"])) for d in errors] == [(message, code, _position_of(source, marker))]
	if code == "E-QMEM-TRAIT-NOT-IN-SCOPE":
		assert errors[0]["notes"] == ["module 'acme.err' declares a trait 'Plain'; an exported trait is named with `use trait acme.err.Plain;` or as `acme.err.Plain::plain(...)`"]


@pytest.mark.parametrize("call", ["c.plus({})", "c.plus({} + 1)", "same({})", "mid.info!(1, {})"], ids=["method", "part_of_a_method_argument", "generic_function", "macro"])
def test_unknown_base_in_an_argument_is_reported_once(tmp_path: Path, call: str) -> None:
	"""The argument of such a call is typed more than once."""
	source = _PRELUDE + "import std.meta as meta;\n" + _CODE + "implement Code { pub fn plus(self: &Code, a: Int) nothrow -> Int { return self.n + a; } }\nfn same<T>(a: T) nothrow -> T { return move a; }\npub fn main() nothrow -> Int { val c = Code(n = 1); return " + call.format("Nope::peek(&c)") + "; }\n"
	errors = _errors(tmp_path / "src", {"main": source, "acme.err": _ERR, "acme.mid": _MID})
	assert [(d["message"], d["code"], (d["line"], d["column"])) for d in errors] == [("unknown type or trait 'Nope' in 'Nope::peek'", "E-QMEM-UNKNOWN-BASE", _position_of(source, "Nope::"))]


def test_bare_name_of_a_package_trait_without_directive_is_one_error(tmp_path: Path, packages: list[str]) -> None:
	source = _PRELUDE + _CODE + _generic("return Plain::plain(move x);")
	cp = _driftc("--test-build-only", *_write(tmp_path / "src", {"main": source}), *packages, "--json")
	errors = [d for d in json.loads(cp.stdout)["diagnostics"] if d["severity"] == "error"]
	assert [(d["message"], d["code"]) for d in errors] == [(_NOT_IN_SCOPE, "E-QMEM-TRAIT-NOT-IN-SCOPE")]


def test_unknown_constructor_of_a_variant_keeps_its_own_error(tmp_path: Path) -> None:
	source = "module main;\n" + "pub fn main() nothrow -> Int { val o = Optional::nope(1); return 0; }\n"
	assert [d["code"] for d in _errors(tmp_path / "src", {"main": source})] == ["E-QMEM-NO-CTOR"]


def test_method_the_imported_trait_does_not_have_is_an_error(tmp_path: Path) -> None:
	source = "module main;\nimport acme.err as err;\nuse trait err.Plain;\n" + _CODE + _generic("return Plain::nope(move x);")
	assert [d["message"] for d in _errors(tmp_path / "src", {"main": source, "acme.err": _ERR})] == ["no matching method 'nope' for receiver T"]


def test_two_imported_traits_of_one_name_need_the_qualified_name(tmp_path: Path) -> None:
	second = "module acme.two;\nexport { Plain };\npub trait Plain { fn plain(self: Self) nothrow -> Int; }\n"
	head = "module main;\nimport acme.err as err;\nimport acme.two as two;\nuse trait err.Plain;\nuse trait two.Plain;\n" + _CODE
	source = head + _generic("return Plain::plain(move x);")
	errors = _errors(tmp_path / "src", {"main": source, "acme.err": _ERR, "acme.two": second})
	assert [(d["message"], d["code"], (d["line"], d["column"])) for d in errors] == [("ambiguous trait name 'Plain' in 'Plain::plain': `use trait` names 'acme.err.Plain' and 'acme.two.Plain'", "E-QMEM-AMBIGUOUS-TRAIT", _position_of(source, "Plain::plain(move"))]
	qualified = head + _generic("return err.Plain::plain(move x);")
	assert _errors(tmp_path / "src", {"main": qualified, "acme.err": _ERR, "acme.two": second}) == []


def test_directive_the_compiler_adds_for_a_pub_error_does_not_make_a_name_ambiguous(tmp_path: Path) -> None:
	"""A module with a `pub error` gets `use trait std.core.Diagnostic` from the compiler. The program named another trait."""
	own = "module acme.own;\nexport { Diagnostic };\npub trait Diagnostic { fn level(self: &Self) nothrow -> Int; }\n"
	source = """\
module main;
import acme.own as own;
use trait own.Diagnostic;
pub error Failed { n: Int }
pub struct Code { pub n: Int }
implement own.Diagnostic for Code { pub fn level(self: &Code) nothrow -> Int { return self.n; } }
pub fn main() nothrow -> Int { val c = Code(n = 40); return Diagnostic::level(&c); }
"""
	assert _errors(tmp_path / "src", {"main": source, "acme.own": own}) == []
