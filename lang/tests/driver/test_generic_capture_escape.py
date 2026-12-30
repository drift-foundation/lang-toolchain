# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A boxed callback in a generic function must not carry a reference out of its frame.

`keep<T>(x: T)` returns a callback that captures `x`. Whether the capture is a
reference is known only in an instance, so the check that rejects it in plain
code (`E_ESCAPE_REF_CAPTURE`) runs again on the body of every instance. The
error is at the capture, the same place as in plain code; notes lead from there
to the source call that asked for the instance.

Instances exist only in a full build. A run of the compiler with neither `-o`
nor `--emit-package` stops before any instance is made and reports no error
that depends on a type argument, so every negative here is a full build.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

_PRELUDE = """\
module main;
import std.core as core;
pub struct Handle { pub tag: Int }
pub variant MaybeRef<T> { Yes(value: T), No }
fn keep<T>(x: T) nothrow -> core.Callback0<Int> {
	return core.callback0(| | captures(move x) nothrow => { return 42; });
}
fn run(cb: core.Callback0<Int>) nothrow -> Int { return cb.call(); }
fn grun<F>(cb: F) nothrow -> Int require F is core.Fn0<Int> { return cb.call(); }
"""

_MAIN = """
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
"""

_DIRECT = "captures a reference value"
_HOLDS = "captures a value that holds a reference"


def _driftc(args: list[str]) -> tuple[int, list[dict]]:
	out = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *args, "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	return out.returncode, json.loads(out.stdout).get("diagnostics", [])


def _build(tmp_path: Path, source: str, *extra: str) -> tuple[int, list[dict], Path]:
	"""Full build of `source` against the stdlib sources (or, with `extra`, whatever that selects)."""
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	std = [] if "--stdlib-root" in extra else ["--stdlib-root", str(stdlib_root() or (ROOT / "stdlib"))]
	rc, diags = _driftc(["--dev", *std, *extra, str(src), "--entry", "main::main", "-o", str(out_bin)])
	return rc, diags, out_bin


def _assert_runs_42(built: tuple[int, list[dict], Path]) -> None:
	rc, diags, out_bin = built
	assert rc == 0, diags
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


def _position_of(source: str, marker: str) -> tuple[int, int]:
	"""1-based (line, column) of the only occurrence of `marker` in `source`."""
	assert source.count(marker) == 1, f"marker {marker!r} must occur exactly once"
	offset = source.index(marker)
	return source.count("\n", 0, offset) + 1, offset - (source.rfind("\n", 0, offset) + 1) + 1


def _note_position(source: str, marker: str) -> tuple[int, int]:
	"""Where the compiler places a call: after the callee's name. A marker `fn name` is that declaration."""
	line, column = _position_of(source, marker)
	return line, column + (0 if marker.startswith("fn ") else re.search(r"[<(]", marker).start())


def _assert_rejected(built: tuple[int, list[dict], Path], source: str, *, message: str = _DIRECT, at: str = "move x)", instantiated_at: list[str]) -> None:
	"""One error at `at`, then one note per entry of `instantiated_at`, in that order."""
	rc, diags, out_bin = built
	assert rc != 0
	assert not out_bin.exists()
	assert [d["severity"] for d in diags] == ["error"] + ["note"] * len(instantiated_at), diags
	error, notes = diags[0], diags[1:]
	assert (error["code"], error["phase"]) == ("E_ESCAPE_REF_CAPTURE", "typecheck"), error
	assert message in error["message"], error
	assert (error["line"], error["column"]) == _position_of(source, at), error
	assert [(n["line"], n["column"]) for n in notes] == [_note_position(source, m) for m in instantiated_at], notes
	assert all("is instantiated" in n["message"] for n in notes), notes


# The origin analysis (return and store rules) runs before the per-instance capture check. Where a program returns the
# escaping callback, its return rule reports first and the capture check is not reached.
_RETURN_RULE = "returned value holds a reference to"


def _assert_rejected_by_return_rule(built: tuple[int, list[dict], Path]) -> None:
	rc, diags, out_bin = built
	assert rc != 0
	assert not out_bin.exists()
	errors = [d for d in diags if d["severity"] == "error"]
	assert errors and _RETURN_RULE in errors[0]["message"], diags


# name: (functions after the prelude, error text, text at the error, texts at the notes)
_REJECTED: dict[str, tuple[str, str, str, list[str]]] = {
	"reference": ("""
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val r = &h; return keep<type &Handle>(r); }
""", _DIRECT, "move x)", ["keep<type &Handle>(r)"]),
	"type_argument_inferred": ("""
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val r = &h; return keep(r); }
""", _DIRECT, "move x)", ["keep(r)"]),
	"variant_holding_a_reference": ("""
fn make() nothrow -> core.Callback0<Int> {
	val h = Handle(tag = 42);
	val m: MaybeRef<&Handle> = MaybeRef::Yes(&h);
	return keep<type MaybeRef<&Handle>>(move m);
}
""", _HOLDS, "move x)", ["keep<type MaybeRef"]),
	# The owned instance is fine; only the other one is named.
	"owned_and_reference_instances": ("""
fn make() nothrow -> core.Callback0<Int> { val safe = keep<type Int>(1); val h = Handle(tag = 42); return keep<type &Handle>(&h); }
""", _DIRECT, "move x)", ["keep<type &Handle>"]),
	# Two bad instances of one template: one error, both calls named (in the order of the calling functions' names).
	"two_reference_instances": ("""
fn other() nothrow -> core.Callback0<Int> { val n = 1; return keep<type &Int>(&n); }
fn make() nothrow -> core.Callback0<Int> { val o = other(); val h = Handle(tag = 42); return keep<type &Handle>(&h); }
""", _DIRECT, "move x)", ["keep<type &Handle>", "keep<type &Int>"]),
	"through_a_generic_caller": ("""
fn outer<U>(u: U) nothrow -> core.Callback0<Int> { return keep<type U>(u); }
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); return outer<type &Handle>(&h); }
""", _DIRECT, "move x)", ["keep<type U>", "outer<type &Handle>"]),
	# A function reference has no location of its own: the note is at the function that holds it.
	"function_reference": ("""
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val f: Fn(&Handle) nothrow -> core.Callback0<Int> = keep<type &Handle>; return f(&h); }
""", _DIRECT, "move x)", ["fn make()"]),
	"implicit_capture": ("""
fn imp<T>(y: T) nothrow -> core.Callback0<Int> require T is core.Copy { return core.callback0(| | nothrow => { val z = y; return 42; }); }
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); return imp<type &Handle>(&h); }
""", _DIRECT, "| | nothrow", ["imp<type &Handle>"]),
	"bound_then_moved_out": ("""
fn mk<T>(y: T) nothrow -> core.Callback0<Int> { var cb: core.Callback0<Int> = core.callback0(| | captures(move y) nothrow => { return 42; }); return move cb; }
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); return mk<type &Handle>(&h); }
""", _DIRECT, "move y)", ["mk<type &Handle>"]),
	# Instances first asked for by a lambda body are made late, after the main check.
	"called_in_a_boxed_callback": ("""
fn make() nothrow -> core.Callback0<Int> {
	val f = core.callback0(| | nothrow => { val h = Handle(tag = 42); return keep<type &Handle>(&h); });
	return f.call();
}
""", _DIRECT, "move x)", ["keep<type &Handle>"]),
	"called_in_a_stored_function": ("""
fn make() nothrow -> core.Callback0<Int> {
	val f: Fn(Int) nothrow -> core.Callback0<Int> = |n: Int| nothrow => { val h = Handle(tag = n); return keep<type &Handle>(&h); };
	return f(42);
}
""", _DIRECT, "move x)", ["keep<type &Handle>"]),
}

# These return the escaping callback from `make`, so the return rule reports them (see `_RETURN_RULE`).
_REJECTED_BY_RETURN_RULE = frozenset(name for name in _REJECTED if name != "called_in_a_stored_function")


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_instance_with_an_escaping_reference_capture_is_rejected(tmp_path: Path, name: str) -> None:
	body, message, at, notes = _REJECTED[name]
	source = _PRELUDE + body + _MAIN
	if name in _REJECTED_BY_RETURN_RULE:
		_assert_rejected_by_return_rule(_build(tmp_path, source))
		return
	_assert_rejected(_build(tmp_path, source), source, message=message, at=at, instantiated_at=notes)


# Every one of these is compiled, linked and run, and must exit 42.
_ACCEPTED: dict[str, str] = {
	"owned_value_escapes": """
fn make() nothrow -> core.Callback0<Int> { return keep<type Handle>(Handle(tag = 42)); }
""" + _MAIN,
	# Whether an interface value holds a reference cannot be told from its type, so it is not rejected.
	"captured_callback_escapes": """
fn make() nothrow -> core.Callback0<Int> { return keep<type core.Callback0<Int>>(core.callback0(| | nothrow => { return 1; })); }
""" + _MAIN,
	"reference_in_a_callback_called_in_place": """
fn local<T>(x: T) nothrow -> Int { val cb = core.callback0(| | captures(move x) nothrow => { return 42; }); return cb.call(); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return local<type &Handle>(&h); }
""",
	"reference_in_a_non_retaining_argument": """
fn local<T>(x: T) nothrow -> Int require T is core.Copy {
	return run(core.callback0(| | captures(copy x) nothrow => { return 21; })) + grun(core.callback0(| | captures(copy x) nothrow => { return 21; }));
}
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return local<type &Handle>(&h); }
""",
	"reference_in_a_non_retaining_method_argument": """
pub struct Box<T> { pub v: T }
implement<T> Box<T> {
	pub fn go(self: &Box<T>, x: T) nothrow -> Int { return self.app(core.callback0(| | captures(move x) nothrow => { return 42; })); }
	fn app(self: &Box<T>, cb: core.Callback0<Int>) nothrow -> Int { return cb.call(); }
}
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val b = Box<type &Handle>(v = &h); return b.go(&h); }
""",
	"reference_stays_local_in_a_late_instance": """
fn local<T>(x: T) nothrow -> Int { return grun(core.callback0(| | captures(move x) nothrow => { return 42; })); }
pub fn main() nothrow -> Int {
	val f = core.callback0(| | nothrow => { val h = Handle(tag = 42); return local<type &Handle>(&h); });
	return f.call();
}
""",
}


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_sound_generic_captures_compile_and_run(tmp_path: Path, name: str) -> None:
	_assert_runs_42(_build(tmp_path, _PRELUDE + _ACCEPTED[name]))


# ── Across a package boundary ──────────────────────────────────────

_LIB = """\
module klib;
import std.core as core;
export { keep, local };
fn run(cb: core.Callback0<Int>) nothrow -> Int { return cb.call(); }
pub fn keep<T>(x: T) nothrow -> core.Callback0<Int> { return core.callback0(| | captures(move x) nothrow => { return 42; }); }
pub fn local<T>(y: T) nothrow -> Int { return run(core.callback0(| | captures(move y) nothrow => { return 42; })); }
"""

_APP = """\
module main;
import std.core as core;
import klib as klib;
pub struct Handle { pub tag: Int }
"""


def _stdlib_pkg_args(stdlib_package: "StdlibPackage", tmp_path: Path) -> list[str]:
	empty = tmp_path / "_empty_stdlib"
	empty.mkdir(exist_ok=True)
	return [
		"--stdlib-root", str(empty), "--target-word-bits", "64",
		"--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}",
		"--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path),
	]


def _emit_package(tmp_path: Path, stdlib_package: "StdlibPackage", source: str) -> tuple[int, list[dict], Path]:
	lib = tmp_path / "lib" / "klib.drift"
	lib.parent.mkdir()
	lib.write_text(source, encoding="utf-8")
	pkg = tmp_path / "pkgs" / "klib.dmp"
	pkg.parent.mkdir()
	rc, diags = _driftc(["--dev", "-M", str(lib.parent), str(lib), *_stdlib_pkg_args(stdlib_package, tmp_path), "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev"])
	return rc, diags, pkg


def _build_consumer(tmp_path: Path, stdlib_package: "StdlibPackage", body: str, *, lib: str = _LIB) -> tuple[int, list[dict], Path]:
	rc, diags, pkg = _emit_package(tmp_path, stdlib_package, lib)
	assert rc == 0, diags
	return _build(tmp_path, _APP + body, *_stdlib_pkg_args(stdlib_package, tmp_path), "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent))


def test_template_from_a_package_is_checked_in_the_consumer(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	"""The error is in the package's source; the note is at the consumer's call."""
	body = "fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); return klib.keep<type &Handle>(&h); }" + _MAIN
	_assert_rejected_by_return_rule(_build_consumer(tmp_path, stdlib_package, body))


def test_non_retaining_template_from_a_package_runs(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	_assert_runs_42(_build_consumer(tmp_path, stdlib_package, "pub fn main() nothrow -> Int { val h = Handle(tag = 42); return klib.local<type &Handle>(&h); }\n"))


def test_instance_inside_an_emitted_package_is_rejected(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	source = _LIB + "fn bad() nothrow -> core.Callback0<Int> { val n = 1; return keep<type &Int>(&n); }\n"
	_assert_rejected_by_return_rule(_emit_package(tmp_path, stdlib_package, source))


# The template hands its callback to a GENERIC helper of the package. Helpers like that have no body in the consumer
# until they are instantiated, so whether they keep the callback is proven on their instances.
_GENERIC_HELPERS = """\
module klib;
import std.core as core;
export { entry, prun, Holder, Tool };
pub struct Holder<F> { pub f: F }
struct Runner<T> { t: T }
implement<T> Runner<T> {
	fn go<F>(self: &Runner<T>, cb: F) nothrow -> Int require F is core.Fn0<Int> { return cb.call(); }
}
fn grun<F>(cb: F) nothrow -> Int require F is core.Fn0<Int> { return cb.call(); }
fn gforward<F>(var cb: F) nothrow -> Int require F is core.Fn0<Int> { return grun<type F>(move cb); }
fn gback<F>(var cb: F) nothrow -> F { return move cb; }
fn gback_forward<F>(var cb: F) nothrow -> F { return gback<type F>(move cb); }
fn ghold<F>(var cb: F) nothrow -> Holder<F> { return Holder<type F>(f = move cb); }
pub fn prun<F>(cb: F) nothrow -> Int require F is core.Fn0<Int> { return cb.call(); }
pub struct Tool { pub n: Int }
implement Tool {
	pub fn go<F>(self: &Tool, cb: F) nothrow -> Int require F is core.Fn0<Int> { return cb.call(); }
}
fn gpush<F>(out: &mut Array<F>, var cb: F) nothrow -> Void { out.push(move cb); return; }
"""


# The consumer's own template hands its callback to a generic helper of the package.
_CONSUMER_TEMPLATE = """\
fn entry<T>(y: T) nothrow -> Int {{ {body} }}
pub fn main() nothrow -> Int {{ val h = Handle(tag = 42); return entry<type &Handle>(&h); }}
"""


def _helper_lib(returns: str, body: str) -> str:
	return _GENERIC_HELPERS + f"pub fn entry<T>(y: T) nothrow -> {returns} {{\n\t{body}\n}}\n"


_CB = "core.callback0(| | captures(move y) nothrow => { return 42; })"
_CALL_ENTRY = "pub fn main() nothrow -> Int { val h = Handle(tag = 42); return klib.entry<type &Handle>(&h); }\n"
_CALL_ENTRY_LATE = "pub fn main() nothrow -> Int { val f = core.callback0(| | nothrow => { val h = Handle(tag = 42); return klib.entry<type &Handle>(&h); }); return f.call(); }\n"


@pytest.mark.parametrize(("body", "app"), [
	(f"return grun({_CB});", _CALL_ENTRY),
	(f"var cb = {_CB}; return grun(move cb);", _CALL_ENTRY),
	(f"return gforward({_CB});", _CALL_ENTRY),
	(f"val r = Runner<type Int>(t = 1); return r.go({_CB});", _CALL_ENTRY),
	(f"return grun({_CB});", _CALL_ENTRY_LATE),
	("return 0;", _CONSUMER_TEMPLATE.format(body=f"return klib.prun({_CB});")),
	("return 0;", _CONSUMER_TEMPLATE.format(body=f"val t = klib.Tool(n = 1); return t.go({_CB});")),
], ids=["inline", "let_bound", "forwarded", "method", "late_instance", "called_across_the_package", "method_across_the_package"])
def test_package_template_with_a_non_retaining_generic_helper_runs(stdlib_package: "StdlibPackage", tmp_path: Path, body: str, app: str) -> None:
	_assert_runs_42(_build_consumer(tmp_path, stdlib_package, app, lib=_helper_lib("Int", body)))


@pytest.mark.parametrize(("returns", "body", "app"), [
	("core.Callback0<Int>", f"return gback({_CB});", "return cb.call();"),
	("core.Callback0<Int>", f"var c = {_CB}; return gback(move c);", "return cb.call();"),
	("core.Callback0<Int>", f"return gback_forward({_CB});", "return cb.call();"),
	("Holder<core.Callback0<Int> >", f"return ghold({_CB});", "return cb.f.call();"),
	("Array<core.Callback0<Int> >", f"var out: Array<core.Callback0<Int> > = []; gpush(out, {_CB}); return move out;", "return 42;"),
], ids=["returned", "let_bound_returned", "forwarded_returned", "held_in_a_struct", "pushed_to_an_array"])
def test_package_template_with_a_retaining_generic_helper_is_rejected(stdlib_package: "StdlibPackage", tmp_path: Path, returns: str, body: str, app: str) -> None:
	app = "pub fn main() nothrow -> Int { val h = Handle(tag = 42); val cb = klib.entry<type &Handle>(&h); " + app + " }\n"
	lib = _helper_lib(returns, body)
	rc, diags, out_bin = _build_consumer(tmp_path, stdlib_package, app, lib=lib)
	assert rc != 0
	assert not out_bin.exists()
	assert [(d["severity"], d["code"]) for d in diags if d["severity"] == "error"] == [("error", "E_ESCAPE_REF_CAPTURE")], diags
	assert (diags[0]["line"], diags[0]["column"]) == _position_of(lib, "move y)"), diags
