# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Spec §8.4 requires the same type in both ternary arms, even with an annotated result."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]
CASE = ROOT / "lang/tests/codegen/e2e/ternary_explicit_deref"


def _compile(source: Path, binary: Path) -> subprocess.CompletedProcess[str]:
	return subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(source), "--entry", "main::main", "--json", "-o", str(binary)], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300))


@pytest.mark.parametrize(("statements", "types"), [
	('g: Tag = yes ? r : mk("u"); return g.text.byte_length() - 6', ("&Tag", "Tag")),
	('g = yes ? mk("u") : r; return 0', ("Tag", "&Tag")),
	('g = true ? 1 : &n; return 0', ("Int", "&Int")),
	('g = yes ? 1 : false; return 0', ("Int", "Bool")),
])
def test_mismatched_arms_rejected_before_lowering(tmp_path: Path, statements: str, types: tuple[str, str]) -> None:
	source = tmp_path / "main.drift"
	source.write_text("""module main;
import std.core as core;
pub struct Tag { pub text: String }
implement core.Copy for Tag {}
fn mk(s: String) nothrow -> Tag { return Tag(text = s + "-heap"); }
pub fn main() nothrow -> Int {
	val t = mk("t");
	val r = &t;
	val n = t.text.byte_length();
	val yes = n == 6;
	val """ + statements + """;
}
""")
	binary = tmp_path / "bin"
	cp = _compile(source, binary)
	assert cp.returncode != 0 and not binary.exists(), cp.stdout
	assert "Traceback" not in cp.stderr, cp.stderr
	errors = [d for d in json.loads(cp.stdout)["diagnostics"] if d["severity"] == "error"]
	assert [(d["phase"], d["code"]) for d in errors] == [("typecheck", "E_TERNARY_ARM_TYPE_MISMATCH")], errors
	assert f"'{types[0]}' and '{types[1]}'" in errors[0]["message"]


def test_explicit_deref_and_matching_references_compile_and_run(tmp_path: Path) -> None:
	binary = tmp_path / "bin"
	cp = _compile(CASE / "main.drift", binary)
	assert cp.returncode == 0, (cp.stdout, cp.stderr)
	run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout, run.stderr) == (0, "", "")
