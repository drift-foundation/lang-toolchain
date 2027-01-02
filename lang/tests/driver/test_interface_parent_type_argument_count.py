# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The parent of an interface is given as many type arguments as it has type parameters.

`interface J : I` for an `I<T>`, and `interface J : I<Int>` for an `I` without type
parameters, were accepted at the declaration: the parent was looked up by name only.
A wrong count is reported at the parent now, whether the parent is in the same module,
in another one or in the standard library. The accepted programs, compiled and run,
differ from the rejected ones in the type arguments only.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]


def _build(tmp_path: Path, files: dict[str, str]) -> tuple[int, list[dict], Path]:
	root = tmp_path / "app"
	root.mkdir()
	for name, text in files.items():
		(root / name).write_text(text, encoding="utf-8")
	out_bin = tmp_path / "bin"
	cmd = [sys.executable, "-m", "lang.driftc.driftc", "--dev", "-M", str(root), *(str(root / name) for name in files), "--stdlib-root", str(ROOT / "stdlib"), "--entry", "main::main", "-o", str(out_bin), "--json"]
	out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	return out.returncode, json.loads(out.stdout).get("diagnostics", []), out_bin


_INTERFACES = """pub interface I0 { fn i(self: &Self) nothrow -> Int }
pub interface I1<T> { fn i(self: &Self, x: T) nothrow -> T }
pub interface I2<T, U> { fn i(self: &Self, x: T) nothrow -> U }
"""


def _files(where: str, decl: str, rest: str) -> dict[str, str]:
	"""`decl` and `rest` name the parents as `q.I0`..; `where` is their module: `main` itself, or one before or after it in name order."""
	if where == "main":
		return {"main.drift": f"module main;\n\n{decl}\n{rest}{_INTERFACES}".replace("q.", "")}
	return {
		"main.drift": f"module main;\nimport {where} as q;\n{decl}\n{rest}",
		f"{where}.drift": f"module {where};\nexport {{ I0, I1, I2 }};\n{_INTERFACES}",
	}


_MAIN = "pub fn main() nothrow -> Int { return 0; }\n"


@pytest.mark.parametrize("where", ["main", "a", "z"])
@pytest.mark.parametrize(
	"child,parent,expected,got",
	[
		("J", "q.I1", 1, 0),
		("J", "q.I2<Int>", 2, 1),
		("J<T>", "q.I1", 1, 0),
		("J", "q.I0<Int>", 0, 1),
		("J", "q.I1<Int, Int>", 1, 2),
		("J<T>", "q.I2<T, T, T>", 2, 3),
	],
)
def test_wrong_count_is_rejected_at_the_parent(tmp_path: Path, child: str, parent: str, expected: int, got: int, where: str) -> None:
	decl = f"pub interface {child} : {parent} {{ }}"
	rc, diags, _ = _build(tmp_path, _files(where, decl, _MAIN))
	assert rc != 0
	message = f"parent '{where}::{parent[2:4]}' of interface 'main::J' expects {expected} type argument(s), got {got}"
	assert [(Path(d["file"]).name, d["line"], d["column"], d["message"]) for d in diags] == [("main.drift", 3, len(f"pub interface {child} : ") + 1, message)], diags


def test_each_wrong_parent_is_reported(tmp_path: Path) -> None:
	"""The second parent is right; the one from the standard library is not."""
	rc, diags, _ = _build(tmp_path, {"main.drift": f"""module main;
import std.core as c;
pub interface J : A, B<Int>, c.Callback1<Int> {{ }}
pub interface A<T> {{ fn a(self: &Self) nothrow -> Int }}
pub interface B<T> {{ fn b(self: &Self) nothrow -> Int }}
{_MAIN}"""})
	assert rc != 0
	assert [(d["line"], d["column"], d["message"]) for d in diags] == [
		(3, 19, "parent 'main::A' of interface 'main::J' expects 1 type argument(s), got 0"),
		(3, 30, "parent 'std.core::Callback1' of interface 'main::J' expects 2 type argument(s), got 1"),
	], diags


@pytest.mark.parametrize("where", ["main", "a", "z"])
def test_right_counts_run(tmp_path: Path, where: str) -> None:
	rest = """
pub interface K : q.I1<Int> { fn k(self: &Self) nothrow -> Int }
pub interface L<T> : q.I2<T, Int> { fn l(self: &Self) nothrow -> Int }
pub struct W { pub t: Int }
pub struct X { pub t: Int }
pub struct Y { pub t: Int }
implement J for W { pub fn i(self: &W) nothrow -> Int { return 10; } pub fn j(self: &W) nothrow -> Int { return self.t; } }
implement K for X { pub fn i(self: &X, x: Int) nothrow -> Int { return x + 1; } pub fn k(self: &X) nothrow -> Int { return self.t; } }
implement L<String> for Y { pub fn i(self: &Y, x: String) nothrow -> Int { return x.byte_length(); } pub fn l(self: &Y) nothrow -> Int { return self.t; } }
pub fn main() nothrow -> Int {
	val w = W(t = 1);
	val j: J = w;
	if j.i() + j.j() != 11 { return 1; }
	val uj: q.I0 = move j;
	if uj.i() != 10 { return 2; }
	val x = X(t = 2);
	val k: K = x;
	if k.i(5) + k.k() != 8 { return 3; }
	val uk: q.I1<Int> = move k;
	if uk.i(7) != 8 { return 4; }
	val y = Y(t = 3);
	val l: L<String> = y;
	if l.i("ab") + l.l() != 5 { return 5; }
	val ul: q.I2<String, Int> = move l;
	if ul.i("abcd") != 4 { return 6; }
	return 42;
}
"""
	rc, diags, out_bin = _build(tmp_path, _files(where, "pub interface J : q.I0 { fn j(self: &Self) nothrow -> Int }", rest))
	assert rc == 0, diags
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 42, (run.returncode, run.stderr[-1000:])
