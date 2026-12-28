# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Check lambda bodies at definition, even when there is no instantiation or output."""
import json
from pathlib import Path

import pytest

from lang.driftc.driftc import main as driftc_main

ROOT = Path(__file__).resolve().parents[3]
_PRE = """module main;
import std.core as core;
struct D { pub n: Int }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { } }
pub fn main() nothrow -> Int { return 0; }
"""
_BAD = """val d = D(n = 1);
val other = move d;
return other.n + d.n;"""
_BOXED = f"""val cb = core.callback0(| | nothrow => {{
{_BAD}
}});
return cb.call();"""


def _check(tmp_path, capsys, source, mode):
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	args = {
		"check": ["--test-build-only"],
		"ir": ["--emit-ir", str(tmp_path / "main.ll")],
		"package": ["--emit-package", str(tmp_path / "main.dmp"), "--package-id", "main", "--package-version", "0.1.0", "--package-target", "drift-dev"],
	}
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), str(src), "--json", *args[mode]])
	out = capsys.readouterr().out
	errors = [d for d in json.loads(out)["diagnostics"] if d["severity"] == "error"] if out.strip() else []
	return rc, errors


@pytest.mark.parametrize("mode,params,body", [
	pytest.param("ir", "<T>(t: T)", _BAD, id="named-control"),
	pytest.param("ir", "<T>(t: T)", _BOXED, id="generic-ir"),
	pytest.param("package", "<T>(t: T)", _BOXED, id="generic-package"),
	pytest.param("check", "<T>(t: T)", _BOXED, id="generic-check"),
	pytest.param("check", "()", _BOXED, id="boxed-check"),
	pytest.param("check", "()", f"return (| | nothrow => {{\n{_BAD}\n}})();", id="immediate-check"),
	pytest.param("check", "<T>(t: T)", f"val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => {{ return (| | nothrow => {{\n{_BAD}\n}})(); }}; return f(1);", id="nested-pointer"),
	pytest.param("check", "()", f"val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => {{\n{_BAD}\n}}; return f(1);", id="pointer-check"),
])
def test_definition_error(tmp_path, capsys, mode, params, body):
	source = _PRE + f"pub fn unused{params} nothrow -> Int {{\n{body}\n}}\n"
	rc, errors = _check(tmp_path, capsys, source, mode)
	assert rc != 0
	assert [(d["phase"], d["code"], d["message"], Path(d["file"]).name, d["line"]) for d in errors] == [
		("borrowcheck", "E_USE_AFTER_MOVE", "use after move of 'd'", "main.drift", source.splitlines().index("return other.n + d.n;") + 1)
	], errors
	assert not (tmp_path / "main.dmp").exists()


def test_valid_generic_and_check_only(tmp_path, capsys):
	source = _PRE + """pub fn unused<T>(t: T) nothrow -> Int {
	val cb = core.callback0(| | captures(move t) nothrow => {
		val u = move t;
		var x = 0;
		val r = &mut x;
		*r = 6;
		val q = &mut x;
		return *q;
	});
	return cb.call();
}
"""
	rc, errors = _check(tmp_path, capsys, source, "check")
	assert rc == 0, errors


def test_generic_capture_and_borrow_conflict(tmp_path, capsys):
	source = _PRE + """pub fn unused<T>(t: T) nothrow -> Int {
	val cb = core.callback0(| | captures(move t) nothrow => {
		val first = move t;
		val second = move t;
		return 0;
	});
	return cb.call();
}
fn conflict() nothrow -> Int {
	return (| | nothrow => {
		var xs: Array<Int> = [41, 2];
		val r = &xs[0];
		xs = [7];
		return *r;
	})();
}
"""
	rc, errors = _check(tmp_path, capsys, source, "check")
	assert rc != 0
	assert sorted((d["line"], d["message"]) for d in errors) == [(9, "use after move of 't'"), (18, "cannot write to 'xs' while it is borrowed")]


def test_borrow_of_temporary_in_lambda(tmp_path, capsys):
	source = _PRE + """fn valid() nothrow -> Int {
	return (| | nothrow => { val r = &D(n = 1); return r.n; })();
}
"""
	rc, errors = _check(tmp_path, capsys, source, "check")
	assert rc == 0, errors


def test_rebound_loan_in_generic_lambda(tmp_path, capsys):
	source = _PRE + """fn unused<T>(t: T) nothrow -> Int {
	return (| | nothrow => {
		var xs: Array<Int> = [41];
		var ys: Array<Int> = [7];
		var r = &xs[0];
		r = &ys[0];
		xs = [9];
		ys = [8];
		return *r;
	})();
}
"""
	rc, errors = _check(tmp_path, capsys, source, "check")
	assert rc != 0
	assert [(d["phase"], d["message"]) for d in errors] == [("borrowcheck", "cannot write to 'ys' while it is borrowed")], errors
