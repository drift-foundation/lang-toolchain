# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
LANGUAGE_BUG carrier: a variable named `move`, `copy` or `share` crashed the
compiler with a Python traceback when it was used (`share.byte_length()`:
`ValueError: Unexpected postfix child: leading_suffix`; `share.len`:
`NotImplementedError: No HIR lowering for expr type Placeholder`).

The names are rejected at their declaration (spec §9.1).  The same words stay
usable as module-path segments, member names, and function and method names.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

_ROOT = Path(__file__).resolve().parents[3]
KEYWORDS = ["move", "copy", "share"]


def _driftc(args: list[str]) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(_ROOT / "stdlib"), *args],
		cwd=str(_ROOT), capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


def _compile_and_run(tmp_path: Path, sources: dict[str, str]) -> int:
	paths = []
	for name, source in sources.items():
		path = tmp_path / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(source, encoding="utf-8")
		paths.append(str(path))
	out_bin = tmp_path / "bin"
	cp = _driftc(["-M", str(tmp_path), *paths, "--entry", "main::main", "-o", str(out_bin)])
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[:1500]}\n{cp.stderr[:1500]}"
	return subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode


@pytest.mark.parametrize(
	"ty,use", [("String", "@.byte_length()"), ("Array<Int>", "@.len"), ("Array<Int>", "@[0]"), ("Int", "@")]
)
@pytest.mark.parametrize("kw", KEYWORDS)
def test_parameter_reports_one_diagnostic(tmp_path: Path, kw: str, ty: str, use: str) -> None:
	src = tmp_path / "main.drift"
	src.write_text(
		f"module main;\nfn f({kw}: {ty}) nothrow -> Int {{ return {use.replace('@', kw)}; }}\n"
		"pub fn main() nothrow -> Int { return 0; }\n"
	)
	cp = _driftc(["--json", str(src)])
	assert "Traceback" not in cp.stderr, cp.stderr[-800:]
	assert cp.returncode == 1
	diags = json.loads(cp.stdout)["diagnostics"]
	assert [(d["code"], d["message"], d["line"], d["column"]) for d in diags] == [
		("E_KEYWORD_AS_VARIABLE_NAME", f"`{kw}` is a keyword and cannot name a variable; choose another name", 2, 6)
	]


def test_names_that_are_not_variables_compile_and_run(tmp_path: Path) -> None:
	# Per keyword: a module-path segment, a free function called through its
	# module, an inherent method, and a trait method called with `.` and `::`.
	sources: dict[str, str] = {}
	imports, items, body = [], [], []
	for i, kw in enumerate(KEYWORDS):
		sources[f"lib/{kw}/util.drift"] = (
			f"module lib.{kw}.util;\nexport {{ {kw}, T{i} }};\n"
			f"pub trait T{i} {{ fn {kw}(self: &Self) nothrow -> Int; }}\n"
			f"pub fn {kw}(n: Int) nothrow -> Int {{ return n + 1; }}\n"
		)
		imports.append(f"import lib.{kw}.util as u{i};\nuse trait u{i}.T{i};")
		items.append(f"implement A {{ pub fn {kw}(self: &A) nothrow -> Int {{ return self.n; }} }}")
		items.append(f"implement u{i}.T{i} for B {{ fn {kw}(self: &B) nothrow -> Int {{ return self.n * 2; }} }}")
		body.append(f"\tif u{i}.{kw}(6) != 7 {{ return {i}1; }}")
		body.append(f"\tif a.{kw}() != 3 {{ return {i}2; }}")
		body.append(f"\tif b.{kw}() != 20 {{ return {i}3; }}")
		body.append(f"\tif u{i}.T{i}::{kw}(&b) != 20 {{ return {i}4; }}")
	sources["main.drift"] = "\n".join([
		"module main;", *imports, "struct A { n: Int }", "struct B { n: Int }", *items,
		"pub fn main() nothrow -> Int {", "\tval a = A(n = 3);", "\tval b = B(n = 10);", *body, "\treturn 99;", "}", "",
	])
	assert _compile_and_run(tmp_path, sources) == 99


def test_std_core_copy_share_method_and_captures_compile_and_run(tmp_path: Path) -> None:
	assert _compile_and_run(tmp_path, {"main.drift": """module main;
import std.core as core;
import std.core.copy as cp;
import std.json as json;
use trait core.Share;

struct Owned { pub n: Int }

pub fn main() nothrow -> Int {
	val a = core.arc(5);
	val b = a.share();
	val c = share b;
	val n = 7;
	val o = Owned(n = 11);
	var f = core.callback0(|| captures(share c, copy n, move o) nothrow => *c.get() + n + o.n);
	val h = json.share(json.JsonNode::Null());
	return f.call() + *a.get() + *core.Share::share(&a).get();
}
"""}) == 33
