# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A generic function of a package calls an interface method that the program implements.

The package carries what a call of its generic functions does to references (`origin_summaries`). That was computed
when the package was built, with the implementations of the interface written so far: here `Count`, which keeps
nothing. An implementation written in the program, or in another package, may keep a reference to its argument or hand
it back. The origin analysis (`lang/driftc/stage1/ref_origins.py`) must then judge the calls with that implementation
too; the program below that did not read a dead stack frame.

The valid programs are compiled, linked and run.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc import driftc
from lang.driftc.core.function_id import FunctionId
from lang.driftc.parser import stdlib_root
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1 import ref_origins
from lang.driftc.stage1.ref_origins import package_functions_to_check_again
from lang.tests.driver.test_ref_containing_escape import _position_of, _rewrite_module_payload

ROOT = Path(__file__).resolve().parents[3]

_STORE_PARAM = "cannot store a reference to 'h' through parameter 's': 'h' does not outlive the call"
_STORE_LOCAL = "cannot store a reference to 'h' in 's': 'h' does not live as long as 's'"
_IN_PACKAGE = " (in a function of package 'acme.lib', with the interface implementations of this program)"

_LIBRARY = """\
module acme.lib;

export { Handle, Sink, Count, Picker, First, feed, forward, twice, pick, start };

pub struct Handle { pub tag: Int }
pub interface Sink { fn put(self: &mut Self, h: &Handle) nothrow -> Void; fn note(self: &Self, h: &Handle) nothrow -> Void; fn call(self: &mut Self, h: &Handle) nothrow -> Void; fn tag(self: &Self) nothrow -> Int; }
pub struct Count { pub n: Int }
implement Sink for Count {
	pub fn put(self: &mut Count, h: &Handle) nothrow -> Void { self.n = h.tag; }
	pub fn note(self: &Count, h: &Handle) nothrow -> Void { }
	pub fn call(self: &mut Count, h: &Handle) nothrow -> Void { self.n = h.tag; }
	pub fn tag(self: &Count) nothrow -> Int { return self.n; }
}
pub interface Picker { fn choose(self: &Self, h: &Handle) nothrow -> Optional<&Handle>; }
pub struct First { pub n: Int }
implement Picker for First { pub fn choose(self: &First, h: &Handle) nothrow -> Optional<&Handle> { return Optional::None<type &Handle>(); } }

pub fn feed<T>(s: &mut Sink, h: &Handle, x: T) nothrow -> T { s.put(h); return move x; }
pub fn feed_noted<T>(s: &Sink, h: &Handle, x: T) nothrow -> T { s.note(h); return move x; }
pub fn feed_call<T>(s: &mut Sink, h: &Handle, x: T) nothrow -> T { s.call(h); return move x; }
pub fn forward<T>(s: &mut Sink, h: &Handle, x: T) nothrow -> T { return feed<type T>(s, h, move x); }
pub fn twice<T>(s: &mut Sink, h: &Handle, x: T) nothrow -> T { (| | nothrow => { s.put(h); })(); return forward<type T>(s, h, move x); }
pub fn pick<T>(p: &Picker, h: &Handle, x: T) nothrow -> Optional<&Handle> { return p.choose(h); }
pub fn start<T>(x: T) nothrow -> T { return move x; }
"""
_LIBRARY = _LIBRARY.replace("export { Handle, Sink, Count, Picker, First, feed, ", "export { Handle, Sink, Count, Picker, First, feed, feed_noted, feed_call, ")

# A generic function of a package that hands a local of its own to the interface method.
_LIBRARY_WITH_A_LOCAL = _LIBRARY.replace("start }", "start, own }") + """\
pub fn own<T>(s: &mut Sink, x: T) nothrow -> T { val h = Handle(tag = 7); s.put(h); return move x; }
"""

_KEEPER = """\
	pub fn put(self: &mut Keeper, h: &lib.Handle) nothrow -> Void { self.h = h; }
	pub fn note(self: &Keeper, h: &lib.Handle) nothrow -> Void { self.c.set(Optional::Some(h)); }
	pub fn call(self: &mut Keeper, h: &lib.Handle) nothrow -> Void { self.h = h; }
	pub fn tag(self: &Keeper) nothrow -> Int { match self.c.get() { Some(p) => { return p.tag; }, None => { return self.h.tag; } } }
"""

_PRELUDE = """\
module main;
import acme.lib as lib;
import std.core as core;

struct Keeper { pub h: &lib.Handle, pub c: core.Cell<Optional<&lib.Handle>> }
implement lib.Sink for Keeper {
""" + _KEEPER + """\
}
struct Same { pub n: Int }
implement lib.Picker for Same { pub fn choose(self: &Same, h: &lib.Handle) nothrow -> Optional<&lib.Handle> { return Optional::Some(h); } }
fn keeper(h: &lib.Handle) nothrow -> Keeper { return Keeper(h = h, c = core.cell<type Optional<&lib.Handle>>(Optional::None<type &lib.Handle>())); }
fn clobber(n: Int) nothrow -> Int { val h = lib.Handle(tag = n); val p = &h; return p.tag; }
fn opt(o: Optional<&lib.Handle>) nothrow -> Int { match o { Some(p) => { return p.tag; }, None => { return 1; } } }
"""


def _reads_after_the_frame(call: str) -> str:
	return f"""
fn hold(s: &mut lib.Sink) nothrow -> Int {{ val h = lib.Handle(tag = 42); return {call}; }}
pub fn main() nothrow -> Int {{
	val a = lib.Handle(tag = 9);
	val k = keeper(a);
	var s: lib.Sink = move k;
	val z = hold(s);
	val c = clobber(5);
	return s.tag();
}}
"""


# (body, message, text the span starts at)
_REJECTED: dict[str, tuple[str, str, str]] = {
	"stored": (_reads_after_the_frame("lib.feed<type Int>(s, h, 0)"), _STORE_PARAM, "s, h, 0)"),
	"stored_through_a_shared_receiver": (_reads_after_the_frame("lib.feed_noted<type Int>(s, h, 0)"), _STORE_PARAM, "s, h, 0)"),
	"stored_by_a_method_named_call": (_reads_after_the_frame("lib.feed_call<type Int>(s, h, 0)"), _STORE_PARAM, "s, h, 0)"),
	"stored_by_a_callee_of_the_package_function": (_reads_after_the_frame("lib.forward<type Int>(s, h, 0)"), _STORE_PARAM, "s, h, 0)"),
	"stored_by_a_lambda_of_the_package_function": (_reads_after_the_frame("lib.twice<type Int>(s, h, 0)"), _STORE_PARAM, "s, h, 0)"),
	"stored_in_an_outer_local": ("""
pub fn main() nothrow -> Int {
	val a = lib.Handle(tag = 9);
	val k = keeper(a);
	var s: lib.Sink = move k;
	if a.tag == 9 { val h = lib.Handle(tag = 42); val z = lib.feed<type Int>(s, h, 0); }
	return s.tag();
}
""", _STORE_LOCAL, "0); }"),
	"handed_back": ("""
fn make() nothrow -> Optional<&lib.Handle> {
	val h = lib.Handle(tag = 42);
	val m = Same(n = 1);
	val p: lib.Picker = move m;
	return lib.pick<type Int>(p, h, 0);
}
pub fn main() nothrow -> Int { val r = make(); val c = clobber(5); return opt(r); }
""", "returned value holds a reference to 'h', which does not outlive the function (MVP escape rule)", "return lib.pick"),
}

_VALID: dict[str, str] = {
	"what_is_stored_lives_long_enough": """
fn hold(s: &mut lib.Sink, h: &lib.Handle) nothrow -> Int { return lib.forward<type Int>(s, h, 1); }
pub fn main() nothrow -> Int {
	val a = lib.Handle(tag = 9);
	val h = lib.Handle(tag = 41);
	val k = keeper(a);
	var s: lib.Sink = move k;
	val z = hold(s, h);
	return s.tag() + z;
}
""",
	"what_is_handed_back_lives_long_enough": """
fn make(h: &lib.Handle) nothrow -> Optional<&lib.Handle> {
	val m = Same(n = 1);
	val p: lib.Picker = move m;
	return lib.pick<type Int>(p, h, 0);
}
pub fn main() nothrow -> Int { val h = lib.Handle(tag = 42); return opt(make(h)); }
""",
	"function_that_calls_no_interface_method": """
pub fn main() nothrow -> Int { val h = lib.Handle(tag = 42); return lib.start<type &lib.Handle>(&h).tag; }
""",
}

# The implementation of the program keeps nothing: the calls that are rejected with `Keeper` are valid.
_SUM_PRELUDE = """\
module main;
import acme.lib as lib;

struct Sum { pub n: Int }
implement lib.Sink for Sum {
	pub fn put(self: &mut Sum, h: &lib.Handle) nothrow -> Void { self.n = self.n + h.tag; }
	pub fn note(self: &Sum, h: &lib.Handle) nothrow -> Void { }
	pub fn call(self: &mut Sum, h: &lib.Handle) nothrow -> Void { self.n = self.n + h.tag; }
	pub fn tag(self: &Sum) nothrow -> Int { return self.n; }
}
fn hold(s: &mut lib.Sink) nothrow -> Int {
	val h = lib.Handle(tag = 8);
	return lib.feed<type Int>(s, h, 0) + lib.feed_noted<type Int>(s, h, 0) + lib.feed_call<type Int>(s, h, 0) + lib.forward<type Int>(s, h, 0) + lib.twice<type Int>(s, h, 0) + lib.own<type Int>(s, 0);
}
pub fn main() nothrow -> Int { val k = Sum(n = -5); var s: lib.Sink = move k; val z = hold(s); return s.tag(); }
"""


def _stdlib() -> Path:
	return stdlib_root() or (ROOT / "stdlib")


def _driftc(*args: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), *args], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(240))


def _build_package(tmp_path: Path, pkgs: Path, package: str, source: str, *deps: str) -> Path:
	"""Build the one-module package `package` into the directory `pkgs`, against the packages already there."""
	src = tmp_path / "src" / Path(*package.split(".")) / "lib.drift"
	src.parent.mkdir(parents=True)
	src.write_text(source, encoding="utf-8")
	pkgs.mkdir(exist_ok=True)
	out = pkgs / f"{package}.dmp"
	built = _driftc("-M", str(tmp_path / "src"), str(src), *deps, "--package-id", package, "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(out))
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	return out


def _dep_args(pkgs: Path, *packages: str) -> list[str]:
	return ["--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), *(a for p in packages for a in ("--dep", f"{p}@0.0.0"))]


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> Path:
	tmp_path = tmp_path_factory.mktemp("lib")
	_build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY)
	return tmp_path / "pkgs"


@pytest.fixture(scope="module")
def library_with_a_local(tmp_path_factory: pytest.TempPathFactory) -> Path:
	tmp_path = tmp_path_factory.mktemp("lib_local")
	_build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY_WITH_A_LOCAL)
	return tmp_path / "pkgs"


def _errors_of_a_check(tmp_path: Path, source: str, deps: list[str]) -> list[dict]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	cp = _driftc("--test-build-only", str(src), *deps, "--json")
	assert cp.stdout.strip(), f"no JSON output; stderr:\n{cp.stderr[-1500:]}"
	return [d for d in json.loads(cp.stdout).get("diagnostics", []) if d.get("severity") == "error"]


def _compile(tmp_path: Path, source: str, deps: list[str]) -> tuple[subprocess.CompletedProcess[str], Path]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	return _driftc("--dev", str(src), *deps, "--entry", "main::main", "-o", str(out_bin)), out_bin


def _assert_runs(tmp_path: Path, source: str, deps: list[str], expected: int) -> None:
	cp, out_bin = _compile(tmp_path, source, deps)
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == expected


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_implementation_of_the_program_that_keeps_its_argument_is_rejected_by_a_check(tmp_path: Path, library: Path, name: str) -> None:
	body, message, marker = _REJECTED[name]
	source = _PRELUDE + body
	errors = _errors_of_a_check(tmp_path, source, _dep_args(library, "acme.lib"))
	assert [(d["message"], (d["line"], d["column"])) for d in errors] == [(message, _position_of(source, marker))]


def test_implementation_of_the_program_that_keeps_its_argument_is_rejected_by_a_compile(tmp_path: Path, library: Path) -> None:
	"""The program that read a dead stack frame."""
	body, message, marker = _REJECTED["stored"]
	source = _PRELUDE + body
	cp, out_bin = _compile(tmp_path, source, _dep_args(library, "acme.lib"))
	line, column = _position_of(source, marker)
	assert cp.returncode != 0 and not out_bin.exists(), "program was accepted"
	assert f"main.drift:{line}:{column}: error: {message}" in cp.stderr, cp.stderr[-1500:]


@pytest.mark.parametrize("name", sorted(_VALID))
def test_valid_program_with_such_an_implementation_compiles_and_runs(tmp_path: Path, library: Path, name: str) -> None:
	_assert_runs(tmp_path, _PRELUDE + _VALID[name], _dep_args(library, "acme.lib"), 42)


def test_local_of_the_package_function_that_the_implementation_keeps_is_rejected_in_its_body(tmp_path: Path, library_with_a_local: Path) -> None:
	"""The violation is in the package function. The message names the package and says what is new here."""
	errors = _errors_of_a_check(tmp_path, _PRELUDE + _reads_after_the_frame("lib.own<type Int>(s, 0)"), _dep_args(library_with_a_local, "acme.lib"))
	assert [d["message"] for d in errors] == [_STORE_PARAM + _IN_PACKAGE]
	assert errors[0]["file"].endswith("lib.drift") and errors[0]["line"] == _LIBRARY_WITH_A_LOCAL[:_LIBRARY_WITH_A_LOCAL.index("s.put(h); return move x; }\n", _LIBRARY_WITH_A_LOCAL.index("fn own<T>"))].count("\n") + 1


def test_implementation_of_the_program_that_keeps_nothing_compiles_and_runs(tmp_path: Path, library_with_a_local: Path) -> None:
	_assert_runs(tmp_path, _SUM_PRELUDE, _dep_args(library_with_a_local, "acme.lib"), 42)


_SECOND_LIBRARY = """\
module acme.keep;
import acme.lib as lib;

export { Keeper, keeper, pass_on };

pub struct Keeper { pub h: &lib.Handle }
implement lib.Sink for Keeper {
	pub fn put(self: &mut Keeper, h: &lib.Handle) nothrow -> Void { self.h = h; }
	pub fn note(self: &Keeper, h: &lib.Handle) nothrow -> Void { }
	pub fn call(self: &mut Keeper, h: &lib.Handle) nothrow -> Void { }
	pub fn tag(self: &Keeper) nothrow -> Int { return self.h.tag; }
}
pub fn keeper(h: &lib.Handle) nothrow -> Keeper { return Keeper(h = h); }
pub fn pass_on<T>(s: &mut lib.Sink, h: &lib.Handle, x: T) nothrow -> T { return lib.feed<type T>(s, h, move x); }
"""


def test_implementation_in_another_package_is_seen(tmp_path: Path) -> None:
	"""`acme.keep` implements the interface of `acme.lib`. The program implements nothing: it only brings them together.
	A generic function of `acme.keep` that hands its arguments on tells its callers the same."""
	pkgs = tmp_path / "pkgs"
	_build_package(tmp_path / "a", pkgs, "acme.lib", _LIBRARY)
	_build_package(tmp_path / "b", pkgs, "acme.keep", _SECOND_LIBRARY, *_dep_args(pkgs, "acme.lib"))
	deps = _dep_args(pkgs, "acme.lib", "acme.keep")

	def program(call: str, parameter: str, local: str, argument: str) -> str:
		return f"""module main;
import acme.lib as lib;
import acme.keep as keep;
fn hold(s: &mut lib.Sink{parameter}) nothrow -> Int {{ {local}return {call}<type Int>(s, h, 0); }}
pub fn main() nothrow -> Int {{
	val a = lib.Handle(tag = 9);
	val b = lib.Handle(tag = 42);
	val k = keep.keeper(a);
	var s: lib.Sink = move k;
	val z = hold(s{argument});
	return s.tag();
}}
"""

	for call in ("lib.feed", "keep.pass_on"):
		source = program(call, "", "val h = lib.Handle(tag = 5); ", "")
		errors = _errors_of_a_check(tmp_path, source, deps)
		assert [(d["message"], (d["line"], d["column"])) for d in errors] == [(_STORE_PARAM, _position_of(source, "s, h, 0); }"))], call
	_assert_runs(tmp_path, program("keep.pass_on", ", h: &lib.Handle", "", ", b"), deps, 42)


def test_package_function_whose_body_cannot_be_checked_here_is_an_error(tmp_path: Path) -> None:
	"""The summary of the package is not used when an implementation is new to it. If the body cannot be type-checked
	here either, nothing is known about the call, and the call is an error; a function that is not called is not."""
	pkg = _build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY)

	def break_body(payload: dict) -> None:
		entry = next(t for t in payload["generic_templates"] if t["fn_id"]["name"] == "start")
		text = json.dumps(entry["ir"])
		assert '"name": "x"' in text
		entry["ir"] = json.loads(text.replace('"name": "x"', '"name": "gone"'))

	_rewrite_module_payload(pkg, "acme.lib", break_body)
	deps = _dep_args(tmp_path / "pkgs", "acme.lib")
	source = _PRELUDE + _VALID["function_that_calls_no_interface_method"]
	errors = _errors_of_a_check(tmp_path, source, deps)
	message = "the program implements an interface that a package calls, and the body of the called package function 'start' cannot be checked with that implementation; the program is not accepted (MVP escape rule)"
	assert [(d["message"], d["line"]) for d in errors] == [(message, _position_of(source, "lib.start")[0])]
	assert _errors_of_a_check(tmp_path, _PRELUDE + _VALID["what_is_stored_lives_long_enough"], deps) == []


# ── The interface method is called by a function that is not generic ─────────

# No generic function of this package calls a method: only `helper` does.
_HELPER_LIBRARY = """\
module acme.lib;

export { Handle, Sink, Count, helper, feed };

pub struct Handle { pub tag: Int }
pub interface Sink { fn put(self: &mut Self, h: &Handle) nothrow -> Void; fn tag(self: &Self) nothrow -> Int; }
pub struct Count { pub n: Int }
implement Sink for Count { pub fn put(self: &mut Count, h: &Handle) nothrow -> Void { self.n = h.tag; } pub fn tag(self: &Count) nothrow -> Int { return self.n; } }
pub fn helper(s: &mut Sink, h: &Handle) nothrow -> Void { s.put(h); }
pub fn feed<T>(s: &mut Sink, h: &Handle, x: T) nothrow -> T { helper(s, h); return move x; }
"""

# The package that calls the method has no generic function, and the one with the generic function calls no method.
_HELPER_ONLY_LIBRARY = _HELPER_LIBRARY.replace(", feed }", " }").replace("pub fn feed<T>(s: &mut Sink, h: &Handle, x: T) nothrow -> T { helper(s, h); return move x; }\n", "")
_HELPER_USER = """\
module acme.user;
import acme.lib as lib;

export { feed };

pub fn feed<T>(s: &mut lib.Sink, h: &lib.Handle, x: T) nothrow -> T { lib.helper(s, h); return move x; }
"""


def _helper_program(imports: str, feed: str, *, long_lived: bool) -> str:
	parameter, local, argument = (", h: &lib.Handle", "", ", b") if long_lived else ("", "val h = lib.Handle(tag = 5); ", "")
	return f"""module main;
import acme.lib as lib;
{imports}struct Keeper {{ pub h: &lib.Handle }}
implement lib.Sink for Keeper {{ pub fn put(self: &mut Keeper, h: &lib.Handle) nothrow -> Void {{ self.h = h; }} pub fn tag(self: &Keeper) nothrow -> Int {{ return self.h.tag; }} }}
fn hold(s: &mut lib.Sink{parameter}) nothrow -> Int {{ {local}return {feed}<type Int>(s, h, 0); }}
pub fn main() nothrow -> Int {{
	val a = lib.Handle(tag = 9);
	val b = lib.Handle(tag = 42);
	val k = Keeper(h = &a);
	var s: lib.Sink = move k;
	val z = hold(s{argument});
	return s.tag();
}}
"""


@pytest.mark.parametrize("name", ["same_package", "another_package"])
def test_method_called_by_a_package_function_that_is_not_generic(tmp_path: Path, name: str) -> None:
	"""The generic function reaches the implementation through a helper. The helper is analysed in the program, but the
	summary the package carries for the generic function was computed without the implementation of the program."""
	pkgs = tmp_path / "pkgs"
	if name == "same_package":
		_build_package(tmp_path / "a", pkgs, "acme.lib", _HELPER_LIBRARY)
		deps, imports, feed = _dep_args(pkgs, "acme.lib"), "", "lib.feed"
	else:
		_build_package(tmp_path / "a", pkgs, "acme.lib", _HELPER_ONLY_LIBRARY)
		_build_package(tmp_path / "b", pkgs, "acme.user", _HELPER_USER, *_dep_args(pkgs, "acme.lib"))
		deps, imports, feed = _dep_args(pkgs, "acme.lib", "acme.user"), "import acme.user as user;\n", "user.feed"
	source = _helper_program(imports, feed, long_lived=False)
	errors = _errors_of_a_check(tmp_path, source, deps)
	assert [(d["message"], (d["line"], d["column"])) for d in errors] == [(_STORE_PARAM, _position_of(source, "s, h, 0); }"))]
	cp, out_bin = _compile(tmp_path, source, deps)
	assert cp.returncode != 0 and not out_bin.exists() and _STORE_PARAM in cp.stderr, cp.stderr[-1500:]
	_assert_runs(tmp_path, _helper_program(imports, feed, long_lived=True), deps, 42)


def _body_calling(method: str) -> H.HBlock:
	return H.HBlock(statements=[H.HExprStmt(expr=H.HMethodCall(receiver=H.HVar(name="s"), method_name=method, args=[]))])


@pytest.mark.parametrize("caller, implementer, expected", [
	("std.log", "main", ["acme.lib"]),
	("acme.base", "main", ["acme.lib"]),
	("acme.base", "acme.base", []),
	("acme.base", None, []),
])
def test_which_package_functions_are_checked_again(caller: str, implementer: str | None, expected: list[str]) -> None:
	"""The generic function of `acme.lib` calls no method. It is checked again when a function that is not generic, in
	another package or in a stdlib compiled from source, calls one that an implementation from elsewhere has."""
	table = SimpleNamespace(interface_bases={1: SimpleNamespace(name="Sink")}, module_packages={"std.log": "std", "acme.base": "acme.base", "acme.lib": "acme.lib", "main": "main"})
	generic = {FunctionId(module="acme.lib", name="feed", ordinal=0): H.HBlock(statements=[])}
	other = {FunctionId(module=caller, name="helper", ordinal=0): _body_calling("put")}
	signatures = {FunctionId(module=implementer, name="Keeper::put", ordinal=0): SimpleNamespace(method_name="put", impl_trait_name="Sink")} if implementer else {}
	assert [f.module for f in package_functions_to_check_again(generic, other, signatures, table)] == expected


# ── An interface method named `call` ─────────────────────────────────────────

_CALL_PRELUDE = """\
module main;
struct Handle { pub tag: Int }
interface Sink { fn call(self: &mut Self, h: &Handle) nothrow -> Void; fn tag(self: &Self) nothrow -> Int; }
struct Keeper { pub h: &Handle }
implement Sink for Keeper { pub fn call(self: &mut Keeper, h: &Handle) nothrow -> Void { self.h = h; } pub fn tag(self: &Keeper) nothrow -> Int { return self.h.tag; } }
"""

_CALL_REJECTED: dict[str, tuple[str, str, str]] = {
	"receiver_is_a_reference": ("""
fn hold(s: &mut Sink) nothrow -> Void { val h = Handle(tag = 42); s.call(h); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val k = Keeper(h = &a); var s: Sink = move k; hold(s); return s.tag(); }
""", _STORE_PARAM, "h); }"),
	"receiver_is_a_local": ("""
pub fn main() nothrow -> Int {
	val a = Handle(tag = 9);
	val k = Keeper(h = &a);
	var s: Sink = move k;
	if a.tag == 9 { val h = Handle(tag = 42); s.call(h); }
	return s.tag();
}
""", _STORE_LOCAL, "h); }"),
}


@pytest.mark.parametrize("name", sorted(_CALL_REJECTED))
def test_interface_method_named_call_that_keeps_its_argument_is_rejected(tmp_path: Path, name: str) -> None:
	"""A call of a method named `call` was judged as the call of a callback, whatever interface declares it."""
	body, message, _marker = _CALL_REJECTED[name]
	errors = _errors_of_a_check(tmp_path, _CALL_PRELUDE + body, [])
	assert [d["message"] for d in errors] == [message]


def test_interface_method_named_call_with_a_longer_lived_argument_compiles_and_runs(tmp_path: Path) -> None:
	_assert_runs(tmp_path, _CALL_PRELUDE + """
fn hold(s: &mut Sink, h: &Handle) nothrow -> Void { s.call(h); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val b = Handle(tag = 42); val k = Keeper(h = &a); var s: Sink = move k; hold(s, b); return s.tag(); }
""", [], 42)



def test_interface_method_named_call_whose_implementations_cannot_be_looked_into_is_judged_by_its_types(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	"""No program is known that brings the analysis into this state, so it is forced. The program is valid: its
	implementation keeps nothing."""
	source = _CALL_PRELUDE.replace("{ self.h = h; }", "{ }") + _CALL_REJECTED["receiver_is_a_local"][0]
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	args = ["--stdlib-root", str(_stdlib()), str(src), "--test-build-only"]
	assert driftc.main(args) == 0, capsys.readouterr().err
	targets = ref_origins.RefOriginAnalysis.dispatch_targets
	monkeypatch.setattr(ref_origins.RefOriginAnalysis, "dispatch_targets", lambda self, ty, name: None if name == "call" else targets(self, ty, name))
	capsys.readouterr()
	assert driftc.main(args) != 0
	assert _STORE_LOCAL in capsys.readouterr().err


# ── A trait method that always throws, read from a package ───────────────────

_RAISE_LIBRARY = """\
module acme.err;

export { Raise, raise_it };

pub trait Raise { fn fire(self: Self) throws; }
pub fn raise_it<T>(x: T) -> Int require T is Raise { Raise::fire(move x); }
"""

_RAISE_PROGRAM = """\
module main;
import acme.err as err;
use trait err.Raise;

pub error Bad { pub code: Int }
struct Code { pub n: Int }
implement err.Raise for Code { pub fn fire(self: Code) throws { throw Bad(code = self.n); } }
fn go<T>(x: T) -> Int require T is err.Raise { x.fire(); }
pub fn main() nothrow -> Int {
	var n = 0;
	try { n = go<type Code>(Code(n = 40)); } catch main:Bad(e) { n = n + e.code; } catch { n = 1; }
	try { n = err.raise_it<type Code>(Code(n = 2)); } catch main:Bad(e) { n = n + e.code; } catch { n = 1; }
	return n;
}
"""


def test_always_throwing_trait_method_of_a_package_is_called_on_a_type_variable(tmp_path: Path) -> None:
	"""Such a method declares no return type; reading the trait from the package dropped it, and `go` (like the body of
	`Result.or_throw`, which is checked again when the stdlib is a package) had no method to call."""
	_build_package(tmp_path, tmp_path / "pkgs", "acme.err", _RAISE_LIBRARY)
	_assert_runs(tmp_path, _RAISE_PROGRAM, _dep_args(tmp_path / "pkgs", "acme.err"), 42)
