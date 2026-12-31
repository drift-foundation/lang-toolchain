# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`throw move e` transfers a named error; a bare `throw e` duplicates a Copy or ConstShare error and is rejected otherwise
(spec 1.3, 4.3, 14.3.2).

LANGUAGE_BUG: `throw e` moved a non-Copy error without `move`, and `throw move e` did not parse.

* The accepted shapes are three e2e programs, compiled in full, run, and compared by their whole output (AGENTS.md, Checker /
  Lowering Contract rule 3).  `throw_move_named_error`: locals, parameters, catch binders, `match` binders, the generated
  `throw_self`, Copy errors, bindings called `error`.  `throw_move_captured_error`: captured errors, and closures in a
  `catch` or `match` arm that capture a binding which hides another one of the same name, and callbacks that catch or use a
  captured error inside a map literal.  `throw_const_share_error`: bare throws of an error that is ConstShare and not Copy;
  the source stays usable and every payload is destroyed once.
* The same closures in a package, where captures are checked before types are known.
* The operands in the HIR that the checker hands to lowering.
* The rejected shapes, each with its diagnostic and nothing else.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.node_ids import iter_hir_walk
from lang.driftc.type_checker import TypeChecker

ROOT = Path(__file__).resolve().parents[3]


def _build(tmp_path: Path, src: Path, entry: str, *flags: str) -> Path:
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), *flags, str(src), "--entry", entry, "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[-3000:]}"
	return out_bin


def _run(binary: Path) -> subprocess.CompletedProcess[str]:
	# glibc fills freed memory with the byte, so that a value read after its release does not look right by chance.
	return subprocess.run([str(binary)], env={**os.environ, "MALLOC_PERTURB_": "165"}, capture_output=True, text=True, timeout=sanitizer_timeout(30))


@pytest.mark.parametrize("case_name", ["throw_move_named_error", "throw_move_captured_error", "throw_const_share_error"])
def test_named_error_is_thrown(case_name: str, tmp_path: Path) -> None:
	case = ROOT / "lang" / "tests" / "codegen" / "e2e" / case_name
	expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
	run = _run(_build(tmp_path, case / "main.drift", "main::main"))
	assert run.returncode == expected["exit_code"], f"exit {run.returncode}\nstdout:\n{run.stdout}\nstderr:\n{run.stderr[:1500]}"
	assert run.stdout.splitlines() == expected["stdout"].splitlines()


# ---------------------------------------------------------------- packages

_LIB = """\
module errs;
import std.core as core;

export { TagErr, Shared, share_generic, share_captured, relay, relay_hiding, relay_generic, ends_arm, or_throw_it };

pub error TagErr { code: Int, note: String }

fn fail(n: Int) -> Int { if n >= 0 { throw TagErr(code = n, note = "note" + "-heap"); } return n; }
fn again(e: Error) -> Int { throw move e; }
fn number(e: Error) nothrow -> Int { return try again(move e) catch TagErr(x) { x.code + x.note.byte_length() } catch { 77 }; }

pub struct Cfg { pub n: core.ConstArc<Int> }
implement core.Diagnostic for Cfg { pub fn to_json_text(self: &Cfg) nothrow -> String { return core.diagnostic_json_int(*self.n.get()); } }
pub error Shared { cfg: Cfg, note: String }
fn shared(n: Int) nothrow -> Shared { return Shared(cfg = Cfg(n = core.const_arc<type Int>(n)), note = "c" + "-heap"); }
pub fn share_generic<T>(v: T, n: Int) nothrow -> Int { val e = shared(n); try { throw e; } catch Shared(x) { val note = x.note; return *e.cfg.n.get() + e.note.byte_length() + note.byte_length(); } catch { return 0; } }
pub fn share_captured(n: Int) -> Int { val e = shared(n); return (| | captures(move e) -> Int => { throw e; })(); }

pub fn relay(n: Int) -> Int { try { return fail(n); } catch e { return (| | captures(move e) -> Int => { throw move e; })(); } }
pub fn relay_hiding(n: Int) -> Int {
	val e = "outer" + "-heap";
	try { return fail(n); } catch e { val x = (| | captures(move e) -> Int => { throw move e; })(); }
	return e.byte_length();
}
pub fn relay_generic<T>(v: T, n: Int) -> T { try { val x = fail(n); } catch TagErr(e) { val x = (| | captures(move e) -> Int => { throw move e; })(); } return move v; }
pub fn ends_arm(n: Int) nothrow -> Int {
	val o = Optional<Int>::Some(n);
	try { val x = fail(n); } catch e {
		return match o { Some(v) => { val w = v; (| | captures(move e, copy w) nothrow -> Int => { return w + number(move e); })() }, None => { 0 } };
	}
	return 0;
}
pub fn or_throw_it(n: Int) -> Int { val r = core.Result<Int, TagErr>::Err(TagErr(code = n, note = "r" + "-heap")); return (move r).or_throw(); }
"""

_CONSUMER = """\
module app;
import std.console as console;
import errs as errs;

fn hold(e: errs.TagErr) -> Int { throw move e; }
fn held(n: Int) -> Int { return hold(errs.TagErr(code = n, note = "h" + "-heap")); }
fn generic(n: Int) -> Int { return errs.relay_generic<type Int>(1, n); }

fn show(name: String, f: Fn(Int) -> Int, n: Int) nothrow -> Void {
	try { val x = f(n); console.println(f"{name} returned {x}"); }
	catch errs:TagErr(e) { console.println(f"{name} {e.code} {e.note}"); }
	catch errs:Shared(e) { console.println(f"{name} shared {e.note}"); }
	catch { console.println(f"{name} unexpected"); }
}

pub fn main() nothrow -> Int {
	show("relay", errs.relay, 1);
	show("relay_hiding", errs.relay_hiding, 2);
	show("generic", generic, 3);
	show("or_throw", errs.or_throw_it, 4);
	show("held", held, 5);
	val r = errs.ends_arm(6);
	console.println(f"ends_arm {r}");
	val s = errs.share_generic<type Int>(1, 7);
	console.println(f"share_generic {s}");
	show("share_captured", errs.share_captured, 8);
	return 0;
}
"""


def test_named_error_is_thrown_across_a_package(tmp_path: Path) -> None:
	from lang.tests.driver.pkg_test_helpers import publish_v1_pkg

	lib_dir = tmp_path / "lib_src"
	lib_dir.mkdir()
	(lib_dir / "errs.drift").write_text(_LIB, encoding="utf-8")
	publish_v1_pkg(
		lib_dir=lib_dir, src_files=[lib_dir / "errs.drift"], package_id="errs", package_version="0.1.0", namespace_glob="errs.*",
		dest_pkg_root=tmp_path / "libs", dest_trust_path=tmp_path / "trust.json", target="test-target", stdlib_root_override=ROOT / "stdlib",
	)
	app = tmp_path / "app.drift"
	app.write_text(_CONSUMER, encoding="utf-8")
	run = _run(_build(tmp_path, app, "app::main", "--target-word-bits", "64", "--package-root", str(tmp_path / "libs"), "--dep", "errs@0.1.0", "--trust-store", str(tmp_path / "trust.json")))
	assert run.returncode == 0, f"exit {run.returncode}\n{run.stdout}\n{run.stderr[:1500]}"
	assert run.stdout.splitlines() == ["relay 1 note-heap", "relay_hiding 2 note-heap", "generic 3 note-heap", "or_throw 4 r-heap", "held 5 h-heap", "ends_arm 21", "share_generic 19", "share_captured shared c-heap"]


# ---------------------------------------------------------------- rejected shapes

# `TagErr` is neither Copy nor ConstShare because of the array.  An error with only scalars and strings derives ConstShare, so
# its bare name is accepted (`throw_const_share_error`).
_PRE = """\
module main;
import std.core as core;
pub struct Parts { pub xs: Array<Int> }
implement core.Diagnostic for Parts { pub fn to_json_text(self: &Parts) nothrow -> String { return core.diagnostic_json_int(self.xs.len); } }
pub error TagErr { code: Int, note: String, parts: Parts }
pub error CopyErr { code: Int }
implement core.Copy for CopyErr {}
pub error Empty {}
pub struct Holder { pub cached: TagErr, pub copied: CopyErr }
pub struct Plain { pub s: String }
fn tag() nothrow -> TagErr { return TagErr(code = 7, note = "n" + "-heap", parts = Parts(xs = [1])); }
fn fail() -> Int { throw TagErr(code = 7, note = "n" + "-heap", parts = Parts(xs = [1])); }
"""


def _reject(tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str) -> list[dict]:
	src = tmp_path / "main.drift"
	src.write_text(_PRE + source + "\npub fn main() nothrow -> Int { return 0; }\n", encoding="utf-8")
	rc = driftc_main(["--dev", "--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	out = capsys.readouterr().out
	errs = [d for d in json.loads(out)["diagnostics"] if d["severity"] == "error"]
	assert rc != 0 and errs, "expected a compile error"
	return errs


_NOT_COPY = "cannot copy '{0}': type '{1}' is not Copy (use move {0})"
_PAYLOAD = "throw payload must be an exception value"
_PROJECTED = "throw of a projected place is not supported in v1"

_BARE_NOT_COPY = {
	"local": ("fn f() -> Int { val e = tag(); throw e; }", "e", "TagErr"),
	"param": ("fn f(e: TagErr) -> Int { throw e; }", "e", "TagErr"),
	"param_error": ("fn f(e: Error) -> Int { throw e; }", "e", "Error"),
	"catch_all": ("fn f() -> Int { try { return fail(); } catch e { throw e; } }", "e", "Error"),
	"catch_typed": ("fn f() -> Int { try { return fail(); } catch TagErr(e) { throw e; } }", "e", "Error"),
	"catch_copy_event": ("fn f() -> Int { try { throw CopyErr(code = 1); } catch CopyErr(e) { throw e; } }", "e", "Error"),
	"match_binder": ("fn f(r: core.Result<Int, TagErr>) -> Int { match r { Ok(v) => { return v; }, Err(e) => { throw e; } } }", "e", "TagErr"),
	"capture": ("fn f() -> Int { val e = tag(); return (| | captures(move e) -> Int => { throw e; })(); }", "e", "TagErr"),
	"local_named_error": ("fn f() -> Int { val error = tag(); throw error; }", "error", "TagErr"),
	"param_named_error": ("fn f(error: TagErr) -> Int { throw error; }", "error", "TagErr"),
	"catch_named_error": ("fn f() -> Int { try { return fail(); } catch error { throw error; } }", "error", "Error"),
	"typed_catch_named_error": ("fn f() -> Int { try { return fail(); } catch TagErr(error) { throw error; } }", "error", "Error"),
}


@pytest.mark.parametrize("case", list(_BARE_NOT_COPY))
def test_bare_name_that_is_not_copy_needs_move(case: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	source, name, ty = _BARE_NOT_COPY[case]
	errs = _reject(tmp_path, capsys, source)
	assert [d["message"] for d in errs] == [_NOT_COPY.format(name, ty)]
	line = (_PRE + source).splitlines()[errs[0]["line"] - 1]
	assert line[errs[0]["column"] - 1:].startswith(f"{name};"), (errs[0], line)


def test_checker_keeps_the_operand_of_a_copy_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	"""The checked HIR, which lowering reads, has the move of `throw move e` although the type is Copy, and none for `throw e`."""
	checked: dict[str, H.HBlock] = {}
	check_function = TypeChecker.check_function

	def spy(self, fn_id, *args, **kwargs):
		res = check_function(self, fn_id, *args, **kwargs)
		checked[fn_id.name] = res.typed_fn.body
		return res

	monkeypatch.setattr(TypeChecker, "check_function", spy)
	src = tmp_path / "main.drift"
	src.write_text(_PRE + (
		"fn moved() -> Int { val e = CopyErr(code = 1); throw move e; }\n"
		"fn moved_param(e: CopyErr) -> Int { throw move e; }\n"
		"fn bare() -> Int { val e = CopyErr(code = 1); throw e; }\n"
		"fn bare_param(e: CopyErr) -> Int { throw e; }\n"
		"pub fn main() nothrow -> Int { return 0; }\n"
	), encoding="utf-8")
	rc = driftc_main(["--dev", "--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	assert rc == 0, capsys.readouterr().out
	for name in ("moved", "moved_param", "bare", "bare_param"):
		nodes = list(iter_hir_walk(checked[name]))
		[throw] = [n for n in nodes if isinstance(n, H.HThrow)]
		moves = [n for n in nodes if isinstance(n, H.HMove)]
		operand = throw.value
		if name.startswith("moved"):
			assert isinstance(operand, H.HMove) and moves == [operand], (name, operand)
			operand = operand.subject
		else:
			assert moves == [], (name, moves)
		if isinstance(operand, H.HPlaceExpr):
			assert operand.projections == []
			operand = operand.base
		assert isinstance(operand, H.HVar) and operand.name == "e", (name, operand)


# An arm of an expression-form match gives a value; the move of the error does not change that.
_EXPRESSION_ARM = {
	"before_a_value": ("{ throw move e; 0 }", "E-MATCHEXPR-CONTROLFLOW", "an inline `throw` statement is not allowed inside an expression-form `match` arm"),
	"without_a_value": ("{ throw move e; }", "E_EXPR_BLOCK_MISSING_VALUE", ""),
}


@pytest.mark.parametrize("case", list(_EXPRESSION_ARM))
def test_throw_in_an_expression_match_arm_is_rejected(case: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	arm, code, message = _EXPRESSION_ARM[case]
	errs = _reject(tmp_path, capsys, f"fn f(r: core.Result<Int, TagErr>) -> Int {{ val x = match r {{ Ok(v) => {{ v }}, Err(e) => {arm} }}; return x; }}")
	assert [d["code"] for d in errs] == [code], errs
	assert message in errs[0]["message"], errs


# Spec 22.2.2: no local of a closure reuses the name of an explicit capture, wherever in the body it is declared.  A closure
# in the body answers for its own captures only (the `nested_` functions of `throw_move_captured_error` are the accepted side).
_REUSES_CAPTURE_NAME = {
	"catch_in_map_value": "val m: containers.HashMap<Int, Int> = { 1: try fail() catch saved { if true { throw move saved; } 0 } }; return m.len();",
	"catch_in_map_key": "val m: containers.HashMap<Int, Int> = { (try fail() catch saved { if true { throw move saved; } 0 }): 1 }; return m.len();",
	"catch_expression": "return try fail() catch saved { if true { throw move saved; } 0 };",
	"local_in_catch_expression": "return try fail() catch { val saved = 7; saved + 0 };",
	"local_in_catch_in_map_value": "val m: containers.HashMap<Int, Int> = { 1: try fail() catch { val saved = 7; saved + 0 } }; return m.len();",
	"catch_in_nested_closure": "return (| | captures(move saved) -> Int => { return try fail() catch saved { 1 }; })();",
}


@pytest.mark.parametrize("case", list(_REUSES_CAPTURE_NAME))
def test_local_that_reuses_a_capture_name_is_rejected(case: str, tmp_path: Path) -> None:
	src = tmp_path / "main.drift"
	src.write_text(_PRE.replace("import std.core as core;\n", "import std.core as core;\nimport std.containers as containers;\n") + (
		"fn relay(saved: Error) -> Int {\n"
		"	val cb = core.callback_throw0(| | captures(move saved) -> Int => { " + _REUSES_CAPTURE_NAME[case] + " });\n"
		"	return cb.call();\n"
		"}\n"
		"pub fn main() nothrow -> Int { try { throw Empty(); } catch e { return try relay(move e) catch { 0 }; } }\n"
	), encoding="utf-8")
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), "--json", str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode != 0 and not out_bin.exists(), "expected a compile error"
	errs = [d for d in json.loads(cp.stdout)["diagnostics"] if d["severity"] == "error"]
	assert [(d["code"], d["message"]) for d in errs] == [("E_CAPTURE_NAME_COLLIDES_WITH_LOCAL", "capture name 'saved' collides with a local binding")], errs


_USED_AFTER_MOVE = {
	"not_copy": "fn f() nothrow -> Int { val e = tag(); try { throw move e; } catch { return e.code; } }",
	"copy": "fn f() nothrow -> Int { val e = CopyErr(code = 1); try { throw move e; } catch { return e.code; } }",
	"catch_binder": "fn f() nothrow -> Int { try { return fail(); } catch TagErr(e) { try { throw move e; } catch { return e.code; } } catch { return 0; } }",
}


@pytest.mark.parametrize("case", list(_USED_AFTER_MOVE))
def test_moved_error_is_unusable_in_the_handler(case: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	errs = _reject(tmp_path, capsys, _USED_AFTER_MOVE[case])
	assert [d["phase"] for d in errs] == ["borrowcheck"] * len(errs), errs
	assert all(d["message"] == "use after move of 'e'" for d in errs), errs


_REJECTED = {
	"not_an_error": ("fn f() -> Int { val x = 5; throw x; }", _PAYLOAD),
	"not_an_error_not_copy": ("fn f(x: Plain) -> Int { throw x; }", _PAYLOAD),
	"not_an_error_moved": ("fn f(x: Plain) -> Int { throw move x; }", _PAYLOAD),
	"borrow": ("fn f(r: &TagErr) -> Int { throw r; }", _PAYLOAD),
	"borrow_moved": ("fn f(r: &TagErr) -> Int { throw move r; }", "cannot move from a reference type"),
	"borrow_of_copy": ("fn f(r: &CopyErr) -> Int { throw r; }", _PAYLOAD),
	"borrowed_match_binder": ("fn f(r: &core.Result<Int, TagErr>) -> Int { match r { Ok(v) => { return 1; }, Err(e) => { throw e; } } }", _PAYLOAD),
	"borrowed_capture": ("fn f() -> Int { val e = CopyErr(code = 1); return (| | captures(&e) -> Int => { throw e; })(); }", _PAYLOAD),
	"projection": ("fn f(h: Holder) -> Int { throw h.cached; }", _PROJECTED),
	"projection_of_copy": ("fn f(h: Holder) -> Int { throw h.copied; }", _PROJECTED),
	"unknown_name": ("fn f() -> Int { throw nothing; }", "unknown name 'nothing'"),
	"unknown_name_moved": ("fn f() -> Int { throw move nothing; }", "move operand must be an addressable place"),
	"missing_field": ("fn f() -> Int { throw TagErr(code = 1); }", "missing exception field(s)"),
	"rethrow_outside_catch": ("fn f() -> Int { rethrow; }", "rethrow is only valid inside a catch block"),
}


@pytest.mark.parametrize("case", list(_REJECTED))
def test_operand_that_is_not_an_owned_named_error(case: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	source, message = _REJECTED[case]
	errs = _reject(tmp_path, capsys, source)
	assert len(errs) == 1 and message in errs[0]["message"], errs
	assert not any("use move" in d["message"] for d in errs), errs


_SYNTAX = {
	"moved_projection": "fn f(h: Holder) -> Int { throw move h.cached; }",
	"moved_constructor": "fn f() -> Int { throw move Empty(); }",
	"constructor_without_parentheses_moved_twice": "fn f(e: TagErr) -> Int { throw move move e; }",
	"copy_operator": "fn f(e: CopyErr) -> Int { throw copy e; }",
	"call_result": "fn f(h: &Holder) -> Int { throw (tag()); }",
	"index": "fn f(xs: Array<CopyErr>) -> Int { throw xs[0]; }",
	"borrow": "fn f(e: CopyErr) -> Int { throw &e; }",
	"dereference": "fn f(e: &CopyErr) -> Int { throw *e; }",
}


@pytest.mark.parametrize("case", list(_SYNTAX))
def test_general_expression_is_not_an_operand(case: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	errs = _reject(tmp_path, capsys, _SYNTAX[case])
	assert [d["phase"] for d in errs] == ["parser"], errs
