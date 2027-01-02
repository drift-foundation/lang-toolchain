# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The body of a lambda that is used as a function value obeys the return, store and block rules.

A lambda without captures that is given a function type (`val f: Fn(Int) nothrow -> .. = |n: Int| nothrow => {..};`)
becomes a function of its own: the type checker takes it out of the enclosing body and leaves a function value there.
The origin analysis (`lang/driftc/stage1/ref_origins.py`) checks its body like the body of a named function, and what a
call of it does to references comes from its summary, not from its parameter types.

The valid programs are compiled, linked and run.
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

_RETURN_REF = "reference return must be derived from a reference parameter (MVP escape rule)"
_RETURN_AGGREGATE = "borrowed aggregate return must derive from a reference parameter (MVP escape rule)"
_RETURN_HOLDS = "returned value holds a reference to '{name}', which does not outlive the function (MVP escape rule)"
_STORE_LOCAL = "cannot store a reference to '{name}' in '{target}': '{name}' does not live as long as '{target}'"
_STORE_PARAM = "cannot store a reference to '{name}' through parameter '{target}': '{name}' does not outlive the call"
_RETAINED = "cannot pass a reference to '{name}' to retaining parameter '{target}': '{name}' does not outlive the call"
_BLOCK = "the value of this block holds a reference to '{name}', which does not outlive the block (MVP escape rule)"
_CALL_RETURNS_LOCAL = "call result holds a reference to a local of the called function, which does not outlive the call (MVP escape rule)"

_PRELUDE = """\
module main;
import std.core as core;
import std.runtime as rt;

pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }

fn opt(o: Optional<&Handle>) nothrow -> Int { match o { Some(p) => { return p.tag; }, None => { return 1; } } }
fn same(h: &Handle) nothrow -> &Handle { return h; }
fn apply(f: Fn(&Handle) nothrow -> Optional<&Handle>, h: &Handle) nothrow -> Optional<&Handle> { return f(h); }
"""


def _stdlib() -> Path:
	return stdlib_root() or (ROOT / "stdlib")


def _driftc(*args: str) -> subprocess.CompletedProcess:
	return subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(_stdlib()), *args], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120))


def _errors(cp: subprocess.CompletedProcess) -> list[tuple[int, int, str]]:
	assert cp.stdout.strip(), f"no JSON output; stderr:\n{cp.stderr[-1500:]}"
	diags = [d for d in json.loads(cp.stdout).get("diagnostics", []) if d.get("severity") == "error"]
	assert all(d.get("phase") == "typecheck" for d in diags), diags
	return [(d["line"], d["column"], d["message"]) for d in diags]


def _position_of(source: str, marker: str) -> tuple[int, int]:
	"""1-based (line, column) of the only occurrence of `marker` in `source`."""
	assert source.count(marker) == 1, f"marker {marker!r} must occur exactly once"
	offset = source.index(marker)
	return source.count("\n", 0, offset) + 1, offset - (source.rfind("\n", 0, offset) + 1) + 1


_WRAP = "fn wrap(h: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(h); }"

# (program, message, text the reported position starts at). Each gets this one error and no other.
_REJECTED: dict[str, tuple[str, str, str]] = {
	"optional_returned": ("""
fn make() nothrow -> Optional<&Handle> {
	val f: Fn(Int) nothrow -> Optional<&Handle> = |n: Int| nothrow => { val h = Handle(tag = n); return Optional::Some(&h); };
	return f(42);
}
pub fn main() nothrow -> Int { return opt(make()); }
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"reference_returned": ("""
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> &Handle = |n: Int| nothrow => { val h = Handle(tag = n); return &h; };
	val r = f(42);
	return r.tag;
}
""", _RETURN_REF, "return &h"),
	"struct_returned": ("""
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> View = |n: Int| nothrow => { val h = Handle(tag = n); return View(h = &h); };
	val v = f(42);
	return v.h.tag;
}
""", _RETURN_AGGREGATE, "return View(h = &h)"),
	"value_parameter_in_an_expression_body": ("""
pub fn main() nothrow -> Int {
	val f: Fn(Handle) nothrow -> Optional<&Handle> = |h: Handle| nothrow => Optional::Some(&h);
	return opt(f(Handle(tag = 42)));
}
""", _RETURN_HOLDS.format(name="h"), "(&h)"),
	"stored_through_a_parameter": ("""
pub fn main() nothrow -> Int {
	val f: Fn(&mut Optional<&Handle>) nothrow -> Int = |out: &mut Optional<&Handle>| nothrow => { val h = Handle(tag = 42); *out = Optional::Some(&h); return 0; };
	var o: Optional<&Handle> = Optional::None();
	val _ = f(o);
	return opt(o);
}
""", _STORE_PARAM.format(name="h", target="out"), "*out = Optional::Some(&h)"),
	"stored_in_an_outer_local": ("""
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Int = |n: Int| nothrow => { val o = Handle(tag = 1); var r = &o; if n > 0 { val h = Handle(tag = n); r = &h; } return r.tag; };
	return f(42);
}
""", _STORE_LOCAL.format(name="h", target="r"), "r = &h"),
	"value_of_a_match_arm": ("""
pub fn main() nothrow -> Int {
	val f: Fn(Optional<Int>) nothrow -> Int = |o: Optional<Int>| nothrow => {
		val r: Optional<&Handle> = match o { Some(n) => { val h = Handle(tag = n); Optional::Some(&h) }, None => { Optional::None() } };
		return opt(r);
	};
	return f(Optional::Some(42));
}
""", _BLOCK.format(name="h"), "(&h)"),
	"never_called": ("""
pub fn main() nothrow -> Int {
	val _f: Fn(Int) nothrow -> Optional<&Handle> = |n: Int| nothrow => { val h = Handle(tag = n); return Optional::Some(&h); };
	return 42;
}
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"without_an_annotation": ("""
pub fn main() nothrow -> Int {
	val f = |n: Int| nothrow => { val h = Handle(tag = n); return same(h); };
	val r = f(42);
	return r.tag;
}
""", _RETURN_REF, "return same(h)"),
	"field_of_a_struct": ("""
pub struct Table { pub f: Fn(Int) nothrow -> Optional<&Handle> }
pub fn main() nothrow -> Int {
	val t = Table(f = |n: Int| nothrow => { val h = Handle(tag = n); return Optional::Some(&h); });
	val f = t.f;
	return opt(f(42));
}
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"returned_by_a_function": ("""
fn maker() nothrow -> Fn(Int) nothrow -> Optional<&Handle> {
	return |n: Int| nothrow => { val h = Handle(tag = n); return Optional::Some(&h); };
}
pub fn main() nothrow -> Int { val f = maker(); return opt(f(42)); }
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"inside_another_stored_lambda": ("""
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Int = |n: Int| nothrow => {
		val g: Fn(Int) nothrow -> Optional<&Handle> = |m: Int| nothrow => { val h = Handle(tag = m); return Optional::Some(&h); };
		return opt(g(n));
	};
	return f(42);
}
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"callback_inside_a_stored_lambda": ("""
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Int = |n: Int| nothrow => {
		val g = core.callback1(|m: Int| nothrow => { val h = Handle(tag = m); return Optional::Some(&h); });
		return opt(g.call(n));
	};
	return f(42);
}
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"in_a_generic_function": ("""
fn gen<T>(x: T, n: Int) nothrow -> Int {
	val f: Fn(Int) nothrow -> Optional<&Handle> = |n: Int| nothrow => { val h = Handle(tag = n); return Optional::Some(&h); };
	return opt(f(n));
}
pub fn main() nothrow -> Int { return gen<type Int>(1, 42); }
""", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)"),
	"parameter_of_type_variable_type": ("""
fn gen<T>(x: T) nothrow -> Int {
	val f: Fn(T) nothrow -> Optional<&T> = |v| nothrow => { return Optional::Some(&v); };
	match f(move x) { Some(_p) => { return 42; }, None => { return 1; } }
}
pub fn main() nothrow -> Int { return gen<type Int>(1); }
""", _RETURN_HOLDS.format(name="v"), "return Optional::Some(&v)"),
	# The body is right; the call hands it a local that does not live long enough.
	"argument_stored_by_the_body": ("""
pub fn main() nothrow -> Int {
	val put: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Int = |out: &mut Optional<&Handle>, h: &Handle| nothrow => { *out = Optional::Some(h); return 0; };
	var o: Optional<&Handle> = Optional::None();
	if true { val h = Handle(tag = 42); val _ = put(o, &h); }
	return opt(o);
}
""", _STORE_LOCAL.format(name="h", target="o"), "(o, &h)"),
	"argument_kept_by_the_body": ("""
pub fn main() nothrow -> Int {
	val keep: Fn(Optional<&Handle>) nothrow -> Int = |v: Optional<&Handle>| nothrow => { val reg = rt.global_registry(); val _ = reg.set<type Optional<&Handle>>(v); return 42; };
	val h = Handle(tag = 42);
	return keep(Optional::Some(&h));
}
""", _RETAINED.format(name="h", target="v"), "(Optional::Some(&h))"),
	"argument_handed_back_by_the_body": ("""
fn make() nothrow -> Optional<&Handle> {
	val some: Fn(&Handle) nothrow -> Optional<&Handle> = |h: &Handle| nothrow => Optional::Some(h);
	val h = Handle(tag = 42);
	return apply(some, h);
}
pub fn main() nothrow -> Int { return opt(make()); }
""", _RETURN_HOLDS.format(name="h"), "return apply(some, h)"),
	# Whether the result holds a reference to `h` depends on the type argument: the call that names it is reported.
	"type_argument_that_holds_a_reference": ("""
fn runner<R>() nothrow -> Fn(Fn(&Handle) nothrow -> R) nothrow -> R {
	return |f| nothrow => { val h = Handle(tag = 42); return f(h); };
}
fn some(h: &Handle) nothrow -> Optional<&Handle> { return Optional::Some(h); }
pub fn main() nothrow -> Int {
	val r = runner<type Optional<&Handle>>();
	return opt(r(some));
}
""", _CALL_RETURNS_LOCAL, "(some)"),
	# A named function used as a value in the body: the call that gets it applies what that function does.
	"named_function_given_to_a_helper": (_WRAP + """
pub fn main() nothrow -> Int {
	val make: Fn(Int) nothrow -> Optional<&Handle> = |n: Int| nothrow => {
		val cb: Fn(&Handle) nothrow -> Optional<&Handle> = wrap;
		val h = Handle(tag = n);
		return apply(cb, h);
	};
	return opt(make(42));
}
""", _RETURN_HOLDS.format(name="h"), "return apply(cb, h)"),
	"named_function_given_to_a_helper_in_a_named_function": (_WRAP + """
fn make(n: Int) nothrow -> Optional<&Handle> {
	val cb: Fn(&Handle) nothrow -> Optional<&Handle> = wrap;
	val h = Handle(tag = n);
	return apply(cb, h);
}
pub fn main() nothrow -> Int { return opt(make(42)); }
""", _RETURN_HOLDS.format(name="h"), "return apply(cb, h)"),
	"named_function_as_an_argument": (_WRAP + """
pub fn main() nothrow -> Int {
	val make: Fn(Int) nothrow -> Optional<&Handle> = |n: Int| nothrow => { val h = Handle(tag = n); return apply(wrap, h); };
	return opt(make(42));
}
""", _RETURN_HOLDS.format(name="h"), "return apply(wrap, h)"),
	"generic_function_as_an_argument": ("""
fn gwrap<T>(h: &T) nothrow -> Optional<&T> { return Optional::Some(h); }
pub fn main() nothrow -> Int {
	val make: Fn(Int) nothrow -> Optional<&Handle> = |n: Int| nothrow => { val h = Handle(tag = n); return apply(gwrap<type Handle>, h); };
	return opt(make(42));
}
""", _RETURN_HOLDS.format(name="h"), "return apply(gwrap<type Handle>, h)"),
	"named_function_in_a_stored_lambda_in_a_stored_lambda": (_WRAP + """
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Int = |n: Int| nothrow => {
		val g: Fn(Int) nothrow -> Optional<&Handle> = |m: Int| nothrow => { val h = Handle(tag = m); return apply(wrap, h); };
		return opt(g(n));
	};
	return f(42);
}
""", _RETURN_HOLDS.format(name="h"), "return apply(wrap, h)"),
	"named_function_in_a_callback_in_a_stored_lambda": (_WRAP + """
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Int = |n: Int| nothrow => {
		val g = core.callback1(|m: Int| nothrow => { val h = Handle(tag = m); return apply(wrap, h); });
		return opt(g.call(n));
	};
	return f(42);
}
""", _RETURN_HOLDS.format(name="h"), "return apply(wrap, h)"),
	# The body of a source function is checked too when its name looks like the one the compiler gives to the lambda.
	"named_function_called_like_the_lambda": ("""
fn __lambda_fn_main_3(n: Int) nothrow -> &Handle { val h = Handle(tag = n); return &h; }
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Int = |n: Int| nothrow => n;
	return f(42);
}
""", _RETURN_REF, "return &h"),
}


# Compiled in full as well: one program per rule, and one per way a generic function takes part.
_ALSO_BUILT = ("argument_stored_by_the_body", "in_a_generic_function", "named_function_given_to_a_helper", "named_function_given_to_a_helper_in_a_named_function", "optional_returned", "reference_returned", "stored_through_a_parameter", "type_argument_that_holds_a_reference", "value_of_a_match_arm")


# The second overload of `f` and the function `f_1` each have a lambda at the same place: two functions, two bodies.
_OVERLOAD = "fn f(_b: Bool) nothrow -> Int { return 0; }\nfn f(n: Int) nothrow -> Int { %s }\n"
_LOOKALIKE = "fn f_1(n: Int) nothrow -> Int { %s }\n"
_GOOD_BODY = "val g: Fn(Int) nothrow -> Int = |k: Int| nothrow => k; return g(n);"
_BAD_BODY = "val g: Fn(Int) nothrow -> Optional<&Handle> = |k: Int| nothrow => { val h = Handle(tag = k); return Optional::Some(&h); }; return opt(g(n));"
for _bad in ("overload", "lookalike"):
	_parts = [_OVERLOAD % (_BAD_BODY if _bad == "overload" else _GOOD_BODY), _LOOKALIKE % (_BAD_BODY if _bad == "lookalike" else _GOOD_BODY)]
	for _order, _text in (("overload_first", _parts[0] + _parts[1]), ("lookalike_first", _parts[1] + _parts[0])):
		_REJECTED[f"escape_in_the_{_bad}_{_order}"] = (_text + "pub fn main() nothrow -> Int { return f(1) + f_1(41); }\n", _RETURN_HOLDS.format(name="h"), "return Optional::Some(&h)")


@pytest.mark.parametrize("name, mode", [(name, "check_only") for name in sorted(_REJECTED)] + [(name, "full_build") for name in _ALSO_BUILT])
def test_escape_from_the_body_of_a_stored_function_is_rejected(tmp_path: Path, name: str, mode: str) -> None:
	body, message, marker = _REJECTED[name]
	source = _PRELUDE + body
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	cp = _driftc(str(src), "--json", *(["--test-build-only"] if mode == "check_only" else ["--dev", "--entry", "main::main", "-o", str(out_bin)]))
	assert cp.returncode != 0 and not out_bin.exists(), "program was accepted"
	assert _errors(cp) == [(*_position_of(source, marker), message)]


# Every one of these is compiled, linked and run, and must exit 42.
_ACCEPTED: dict[str, str] = {
	"owned_value_returned": """
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Optional<Array<Int> > = |n: Int| nothrow => { val h = [n, 1, 2]; return Optional::Some(move h); };
	match f(42) { Some(a) => { return a[0]; }, None => { return 1; } }
}
""",
	"derived_from_a_reference_parameter": """
pub fn main() nothrow -> Int {
	val field: Fn(&View) nothrow -> &Handle = |v: &View| nothrow => { return v.h; };
	val some: Fn(&Handle) nothrow -> Optional<&Handle> = |h: &Handle| nothrow => Optional::Some(h);
	val h = Handle(tag = 21);
	val v = View(h = &h);
	return field(&v).tag + opt(apply(some, h));
}
""",
	"stored_from_parameter_to_parameter": """
pub fn main() nothrow -> Int {
	val put: Fn(&mut Optional<&Handle>, &Handle) nothrow -> Int = |out: &mut Optional<&Handle>, h: &Handle| nothrow => { *out = Optional::Some(h); return 0; };
	val h = Handle(tag = 42);
	var o: Optional<&Handle> = Optional::None();
	val _ = put(o, &h);
	return opt(o);
}
""",
	"reference_to_a_local_used_inside": """
pub fn main() nothrow -> Int {
	val f: Fn(Optional<Int>) nothrow -> Int = |o: Optional<Int>| nothrow => {
		val z = Handle(tag = 1);
		val r: Optional<&Handle> = match o { Some(_n) => { Optional::Some(&z) }, None => { Optional::None() } };
		val h = Handle(tag = 41);
		return opt(r) + same(h).tag;
	};
	return f(Optional::Some(0));
}
""",
	# The result comes from the first argument only. Judged by the parameter types it could hold the second one too.
	"result_of_one_of_two_arguments": """
pub fn main() nothrow -> Int {
	val first: Fn(&Handle, &Handle) nothrow -> &Handle = |a: &Handle, _b: &Handle| nothrow => a;
	val h = Handle(tag = 42);
	var r = &h;
	if true { val g = Handle(tag = 1); r = first(&h, &g); }
	return r.tag;
}
""",
	"inside_another_stored_lambda": """
pub fn main() nothrow -> Int {
	val f: Fn(&Handle) nothrow -> Optional<&Handle> = |h: &Handle| nothrow => {
		val g: Fn(&Handle) nothrow -> Optional<&Handle> = |x: &Handle| nothrow => Optional::Some(x);
		return apply(g, h);
	};
	val h = Handle(tag = 42);
	return opt(f(&h));
}
""",
	"named_function_given_to_a_helper": _WRAP + """
pub fn main() nothrow -> Int {
	val f: Fn(&Handle) nothrow -> Optional<&Handle> = |h: &Handle| nothrow => {
		val cb: Fn(&Handle) nothrow -> Optional<&Handle> = wrap;
		val own = Handle(tag = 2);
		if opt(apply(cb, own)) == 2 { return apply(cb, h); }
		return apply(wrap, h);
	};
	val h = Handle(tag = 42);
	return opt(f(&h));
}
""",
	"stored_lambda_returned_by_a_stored_lambda": """
pub fn main() nothrow -> Int {
	val f: Fn() nothrow -> Fn(&Handle) nothrow -> &Handle = | | nothrow => { return |x: &Handle| nothrow => x; };
	val g = f();
	val h = Handle(tag = 42);
	return g(&h).tag;
}
""",
	"in_a_generic_function": """
fn gen<T>(x: T, h: &Handle) nothrow -> Optional<&Handle> {
	val f: Fn(&Handle) nothrow -> Optional<&Handle> = |v: &Handle| nothrow => Optional::Some(v);
	val _x = move x;
	return f(h);
}
pub fn main() nothrow -> Int { val h = Handle(tag = 42); return opt(gen<type Int>(1, h)); }
""",
	"generic_callee_named_by_its_type_argument": """
fn through<T>(n: Int) nothrow -> Int {
	val g: Fn(Int) nothrow -> Int = |m: Int| nothrow => m;
	return g(n);
}
pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Int = |n: Int| nothrow => through<type Int>(n);
	return f(42);
}
""",
	"functions_with_names_like_those_of_lambdas": """
fn __lambda_fn_main_3(n: Int) nothrow -> Int { return n; }
fn f(_b: Bool) nothrow -> Int { return 0; }
fn f(n: Int) nothrow -> Int { val g: Fn(Int) nothrow -> Int = |k: Int| nothrow => k; return g(n); }
fn f_1(n: Int) nothrow -> Int { val g: Fn(Int) nothrow -> Int = |k: Int| nothrow => k + 10; return g(n); }
pub fn main() nothrow -> Int {
	val h: Fn(Int) nothrow -> Int = |k: Int| nothrow => k + 20;
	return h(0) + __lambda_fn_main_3(11) + f(1) + f_1(0);
}
""",
}


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_valid_body_of_a_stored_function_compiles_and_runs(tmp_path: Path, name: str) -> None:
	src = tmp_path / "main.drift"
	src.write_text(_PRELUDE + _ACCEPTED[name], encoding="utf-8")
	out_bin = tmp_path / "bin"
	cp = _driftc("--dev", str(src), "--entry", "main::main", "-o", str(out_bin))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


# ── Packages ─────────────────────────────────────────────────────────────────

_LIB = """\
module acme.lib;
import std.runtime as rt;
export { Handle, putter, keeper, firster };
pub struct Handle { pub tag: Int }
pub fn putter<T>(_x: T) nothrow -> Fn(&mut Optional<&Handle>, &Handle) nothrow -> Int {
	return |out: &mut Optional<&Handle>, h: &Handle| nothrow => { *out = Optional::Some(h); return 0; };
}
pub fn keeper<T>(_x: T) nothrow -> Fn(Optional<&Handle>) nothrow -> Int {
	return |v: Optional<&Handle>| nothrow => { val reg = rt.global_registry(); val _ = reg.set<type Optional<&Handle>>(v); return 42; };
}
pub fn firster<T>(_x: T) nothrow -> Fn(&Handle, &Handle) nothrow -> &Handle {
	return |a: &Handle, _b: &Handle| nothrow => a;
}
"""

_CONSUMER = """\
module main;
import acme.lib as lib;
fn opt(o: Optional<&lib.Handle>) nothrow -> Int { match o { Some(p) => { return p.tag; }, None => { return 1; } } }
"""

_CONSUMER_REJECTED: dict[str, tuple[str, str, str]] = {
	# The parameter types do not say that the body keeps its argument: only the summary of the lambda does.
	"argument_kept_by_the_body": ("""
pub fn main() nothrow -> Int {
	val keep = lib.keeper<type Int>(1);
	val h = lib.Handle(tag = 42);
	return keep(Optional::Some(&h));
}
""", _RETAINED.format(name="h", target="?"), "(Optional::Some(&h))"),
	"argument_stored_by_the_body": ("""
pub fn main() nothrow -> Int {
	val put = lib.putter<type Int>(1);
	var o: Optional<&lib.Handle> = Optional::None();
	if true { val h = lib.Handle(tag = 42); val _ = put(o, &h); }
	return opt(o);
}
""", _STORE_LOCAL.format(name="h", target="o"), "(o, &h)"),
}

_CONSUMER_VALID = """
pub fn main() nothrow -> Int {
	val first = lib.firster<type Int>(1);
	val h = lib.Handle(tag = 42);
	var r = &h;
	if true { val g = lib.Handle(tag = 1); r = first(&h, &g); }
	return r.tag;
}
"""


def _build_lib(tmp_path: Path, text: str) -> tuple[subprocess.CompletedProcess, Path]:
	src = tmp_path / "src" / "acme" / "lib" / "lib.drift"
	src.parent.mkdir(parents=True)
	src.write_text(text, encoding="utf-8")
	pkgs = tmp_path / "pkgs"
	pkgs.mkdir()
	return _driftc("-M", str(tmp_path / "src"), str(src), "--package-id", "acme.lib", "--package-version", "0.0.0", "--package-target", "test-target", "--source-content-id", "sha256:" + "0" * 64, "--emit-package", str(pkgs / "lib.dmp"), "--json"), pkgs


def _edit_package(pkg_path: Path, module_id: str, *, summaries=None, payload_version: int | None = None) -> None:
	"""Write the package again with the `origin_summaries` list of a module changed by `summaries`, or with another
	`payload_version` (the container hashes are redone)."""
	from lang.driftc.packages.dmir_pkg_v0 import canonical_json_bytes, load_dmir_pkg_v0, sha256_hex, write_dmir_pkg_v0

	pkg = load_dmir_pkg_v0(pkg_path)
	manifest = json.loads(json.dumps(pkg.manifest))
	entry = next(m for m in manifest["modules"] if m["module_id"] == module_id)
	old_sha = entry["payload_blob"].split(":", 1)[1]
	payload = json.loads(pkg.blobs_by_sha256[old_sha].decode("utf-8"))
	before = canonical_json_bytes(payload)
	if summaries is not None:
		payload["origin_summaries"] = summaries(payload["origin_summaries"])
	if payload_version is not None:
		payload["payload_version"] = manifest["payload_version"] = payload_version
	assert canonical_json_bytes(payload) != before, "nothing to change"
	new_bytes = canonical_json_bytes(payload)
	new_sha = sha256_hex(new_bytes)
	blobs = dict(pkg.blobs_by_sha256)
	blob_types = {t.sha256: t.type for t in pkg.toc}
	blob_names = {t.sha256: t.name for t in pkg.toc}
	blob_types[new_sha], blob_names[new_sha] = blob_types.pop(old_sha), blob_names.pop(old_sha)
	del blobs[old_sha]
	blobs[new_sha] = new_bytes
	entry["payload_blob"] = f"sha256:{new_sha}"
	manifest["blobs"][f"sha256:{new_sha}"] = {**manifest["blobs"].pop(f"sha256:{old_sha}"), "length": len(new_bytes)}
	write_dmir_pkg_v0(pkg_path, manifest_obj=manifest, blobs=blobs, blob_types=blob_types, blob_names=blob_names)


def test_package_says_what_a_returned_lambda_does(tmp_path: Path) -> None:
	"""The body of a generic function of a package is not type-checked where the package is used, so the package says
	what the lambda it returns does to references."""
	built, pkgs = _build_lib(tmp_path, _LIB)
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	pkg_args = ["--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", "acme.lib@0.0.0"]
	src = tmp_path / "main.drift"
	for name, (body, message, marker) in sorted(_CONSUMER_REJECTED.items()):
		source = _CONSUMER + body
		src.write_text(source, encoding="utf-8")
		for mode in (["--test-build-only"], ["--dev", "--entry", "main::main", "-o", str(tmp_path / name)]):
			cp = _driftc(str(src), *pkg_args, *mode, "--json")
			assert cp.returncode != 0, f"{name}, {mode[0]}: program was accepted"
			assert _errors(cp) == [(*_position_of(source, marker), message)], f"{name}, {mode[0]}"
	src.write_text(_CONSUMER + _CONSUMER_VALID, encoding="utf-8")
	out_bin = tmp_path / "bin"
	cp = _driftc("--dev", str(src), *pkg_args, "--entry", "main::main", "-o", str(out_bin))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42

	# A package that names the lambda and has no entry for it: the call is an error, not judged by the parameter types.
	_edit_package(pkgs / "lib.dmp", "acme.lib", summaries=lambda entries: [e for e in entries if "__lambda_fn_" not in e["fn_id"]["name"]])
	cp = _driftc(str(src), *pkg_args, "--test-build-only", "--json")
	assert cp.returncode != 0, "a call of a lambda the package says nothing about was accepted"
	messages = [m for _line, _column, m in _errors(cp)]
	assert any("carries no origin summary for it; rebuild the package with this compiler" in m for m in messages), messages


@pytest.mark.parametrize("header", ["pub fn use_it() nothrow -> Int", "pub fn use_it<T>(_x: &T) nothrow -> Int"], ids=["plain", "generic"])
def test_package_with_an_escape_in_a_stored_lambda_is_not_built(tmp_path: Path, header: str) -> None:
	text = f"""\
module acme.lib;
export {{ use_it }};
{header} {{
	val f: Fn(Int) nothrow -> Optional<&Int> = |n: Int| nothrow => {{ val h = n; return Optional::Some(&h); }};
	match f(42) {{ Some(p) => {{ return *p; }}, None => {{ return 1; }} }}
}}
"""
	built, pkgs = _build_lib(tmp_path, text)
	assert built.returncode != 0 and not (pkgs / "lib.dmp").exists(), "the package was built"
	assert _errors(built) == [(*_position_of(text, "return Optional::Some(&h)"), _RETURN_HOLDS.format(name="h"))]


def test_generic_package_function_with_an_internal_stored_lambda(tmp_path: Path) -> None:
	"""No summary names a lambda that a generic function only calls itself, so a package cannot show whether its body
	was checked. Packages of the format before the check (version 3) are refused; a rebuilt one works."""
	built, pkgs = _build_lib(tmp_path, """\
module acme.lib;
export { use_it };
pub fn use_it<T>(_x: &T) nothrow -> Int {
	val f: Fn(Int) nothrow -> Optional<Int> = |n: Int| nothrow => { val h = n; return Optional::Some(h); };
	match f(42) { Some(v) => { return v; }, None => { return 1; } }
}
""")
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	src = tmp_path / "main.drift"
	src.write_text("module main;\nimport acme.lib as lib;\npub fn main() nothrow -> Int { val n = 1; return lib.use_it<type Int>(n); }\n", encoding="utf-8")
	out_bin = tmp_path / "bin"
	pkg_args = ["--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", "acme.lib@0.0.0"]
	modes = (["--test-build-only"], ["--dev", "--entry", "main::main", "-o", str(out_bin)])
	for mode in modes:
		cp = _driftc(str(src), *pkg_args, *mode, "--json")
		assert cp.returncode == 0, f"{mode[0]}:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42
	out_bin.unlink()

	_edit_package(pkgs / "lib.dmp", "acme.lib", payload_version=3)
	for mode in modes:
		cp = _driftc(str(src), *pkg_args, *mode, "--json")
		assert cp.returncode != 0 and not out_bin.exists(), f"{mode[0]}: the old package was read"
		diags = json.loads(cp.stdout)["diagnostics"]
		assert [d["phase"] for d in diags] == ["package"], diags
		assert "payload_version 3" in diags[0]["message"] and "rebuild the package with this compiler" in diags[0]["message"], diags


def test_type_variable_in_the_type_of_a_stored_function_compiles_and_runs(tmp_path: Path) -> None:
	"""The function type of the lambda names the type variable of the generic function it is written in, and the
	instance puts a type in its place. (Through a package: an instance of a generic function of the same compilation
	is refused because it takes over the lambda as typed for the generic function.)"""
	built, pkgs = _build_lib(tmp_path, """\
module acme.lib;
export { Handle, pick };
pub struct Handle { pub tag: Int }
pub fn pick<T>(a: &T) nothrow -> &T { val f: Fn(&T) nothrow -> &T = |v| nothrow => v; return f(a); }
""")
	assert built.returncode == 0, f"package build failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}"
	src = tmp_path / "main.drift"
	src.write_text("""\
module main;
import acme.lib as lib;
pub fn main() nothrow -> Int { val h = lib.Handle(tag = 40); val n = 2; return lib.pick<type lib.Handle>(h).tag + *lib.pick<type Int>(n); }
""", encoding="utf-8")
	out_bin = tmp_path / "bin"
	cp = _driftc("--dev", str(src), "--package-root", str(pkgs), "--allow-unsigned-from", str(pkgs), "--dep", "acme.lib@0.0.0", "--entry", "main::main", "-o", str(out_bin))
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[-1500:]}\n{cp.stderr[-1500:]}"
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42
