# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Integer division is nothrow, with deterministic traps and checked alternatives."""
import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

_ROOT = Path(__file__).resolve().parents[3]
_OPS = ("/", "%", "/=", "%=")
_MIN = str(-sys.maxsize - 1)


def _compile(tmp_path: Path, source: str, *, check_only: bool = False) -> Path | subprocess.CompletedProcess:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out = tmp_path / "bin"
	args = [sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", "stdlib", str(src)]
	args += ["--test-build-only", "--json"] if check_only else ["--entry", "main::main", "-o", str(out)]
	cp = subprocess.run(args, cwd=_ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(120))
	if check_only:
		return cp
	assert cp.returncode == 0, cp.stderr
	return out


def _run(binary: Path, *args: str) -> subprocess.CompletedProcess:
	return subprocess.run([str(binary), *args], cwd=binary.parent, capture_output=True, text=True, timeout=sanitizer_timeout(30))


_TRAPS = [(a, b, op) for a, b in (("10", "0"), ("10u", "0u"), ("10u64", "0u64"), (_MIN, "-1")) for op in _OPS]


@pytest.fixture(scope="module")
def trap_program(tmp_path_factory):
	# Compile once, run each failure in a fresh process. The divisor depends
	# on argc so even optimized builds must handle a runtime value.
	lines = ["module main;", "pub fn main(argv: Array<String>) nothrow -> Int {", "val zero = argv.len - 2;"]
	sites = {}
	for i, (a, b, op) in enumerate(_TRAPS):
		divisor = {"0": "zero", "0u": "cast<Uint>(zero)", "0u64": "cast<Uint64>(zero)", "-1": "zero - 1"}[b]
		lines += [f'if argv[1] == "{i}" {{', f"var x = {a};", f"val y = {divisor};"]
		sites[(a, b, op)] = (str(i), len(lines) + 1)
		lines.append(f"x {op} y;" if op.endswith("=") else f"x = x {op} y;")
		lines += ["return cast<Int>(x);", "}"]
	lines += ["return 0;", "}"]
	return _compile(tmp_path_factory.mktemp("traps"), "\n".join(lines)), sites


@pytest.mark.parametrize("a,b,op", _TRAPS)
def test_integer_trap(trap_program, a, b, op):
	binary, sites = trap_program
	arg, line = sites[(a, b, op)]
	run = _run(binary, arg)
	assert run.returncode == -signal.SIGABRT, run
	assert f"main.drift:{line}\n" in run.stderr
	assert op[0] in run.stderr.splitlines()[0]
	assert ("zero" if b != "-1" else "overflow") in run.stderr


def test_fstring_division_location(tmp_path):
	run = _run(_compile(tmp_path, """module main;
pub fn main() nothrow -> Int {
	val divisor = 0;
	val message = f"value
	{10 / divisor}";
	return 0;
}
"""))
	assert run.returncode == -signal.SIGABRT, run
	assert "main.drift:5\n" in run.stderr


@pytest.mark.parametrize("suffix", ["", "u", "u64"])
def test_literal_zero(tmp_path, suffix):
	lines = ["module main;", "pub fn main() nothrow -> Int {", f"var x = 10{suffix};"]
	for op in _OPS:
		lines.append(("" if op.endswith("=") else "x = ") + f"x {op} 0{suffix};")
	lines += ["x /= 0;", "x %= 0;", 'val s = f"{10 / 0}";', "return 0;", "}"]
	cp = _compile(tmp_path, "\n".join(lines), check_only=True)
	errors = [d for d in json.loads(cp.stdout)["diagnostics"] if d["severity"] == "error"]
	assert cp.returncode != 0
	assert sorted(d["line"] for d in errors) == list(range(4, 11)), errors
	assert all(d["code"] == "E-INT-DIV-ZERO" and "zero" in d["message"] for d in errors), errors


def test_valid_division(tmp_path):
	run = _run(_compile(tmp_path, """module main;
pub fn main() nothrow -> Int {
	val d = -3;
	if 10 / d != -3 or -10 % 3 != -1 { return 1; }
	if 10 / -1 != -10 or 10 % -1 != 0 { return 2; }
	var x = 10u;
	x /= 1;
	x %= 3;
	if x != 1u { return 3; }
	var xs = [20u64];
	xs[0] /= 3;
	xs[0] %= 4;
	if xs[0] != 2u64 { return 4; }
	if 18446744073709551615u64 / 2u64 != 9223372036854775807u64 { return 5; }
	if 1.0 / 0.0 < 1.0 { return 6; }
	var i = 81;
	while i > 1 { i /= -d; }
	if i != 1 { return 7; }
	return 0;
}
"""))
	assert run.returncode == 0, run


def test_checked_div_rem_nothrow(tmp_path):
	lines = ["module main;", "import std.num as num;", "pub fn main() nothrow -> Int {"]
	for suffix in ("", "u", "u64"):
		for fn, expected in (("checked_div", 3), ("checked_rem", 1)):
			lines.append(f"match num.{fn}(10{suffix}, 3{suffix}) {{ Some(v) => {{ if v != {expected}{suffix} {{ return 1; }} }}, None => {{ return 2; }} }}")
			lines.append(f"match num.{fn}(10{suffix}, 0{suffix}) {{ Some(_) => {{ return 3; }}, None => {{ }} }}")
			if not suffix:
				lines.append(f"match num.{fn}({_MIN}, -1) {{ Some(_) => {{ return 4; }}, None => {{ }} }}")
	lines += ["return 0;", "}"]
	run = _run(_compile(tmp_path, "\n".join(lines)))
	assert run.returncode == 0, run


def test_compound_division_requires_matching_integer_operands(tmp_path):
	cp = _compile(tmp_path, """module main;
pub fn main() nothrow -> Int {
	var x = 10u;
	val i = 2;
	x /= i;
	x %= 2u64;
	return 0;
}
""", check_only=True)
	errors = [d for d in json.loads(cp.stdout)["diagnostics"] if d["severity"] == "error"]
	assert cp.returncode != 0
	assert sorted(d["line"] for d in errors) == [5, 6], errors
	assert all("matching operand types" in d["message"] for d in errors), errors
