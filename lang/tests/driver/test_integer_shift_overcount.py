# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A shift count at or above the left operand's bit width.

Spec 3.1.1: `x << n` and `x >> n` with a count greater than or equal to the
bit width of `x`'s type yield 0 and never abort; a count written as an integer
literal at or above that width is a compile-time error.

The shiftable types are the two the checker accepts for bitwise operators:
`Uint` (the target's pointer width) and `Uint64`.  Both operands of a shift
have the same type, so the count is compared in the type it already has.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import host_word_bits, sanitizer_timeout
from lang.driftc import stage1 as H
from lang.driftc.checker import FnSignature
from lang.driftc.core.types_core import TypeTable
from lang.driftc.driftc import compile_to_llvm_ir_for_tests
from lang.driftc.driftc import main as driftc_main

_ROOT = Path(__file__).resolve().parents[3]
_CODE = "E-SHIFT-COUNT-RANGE"
_TYPES = [("Uint", "u", host_word_bits()), ("Uint64", "u64", 64)]
# The default driver lane links with -O2; DRIFT_DEBUG=1 links without it.
_LANES = ["o2", "debug"]


def _run_program(tmp_path: Path, source: str, lane: str) -> dict[str, int]:
	"""Compile, link and run `source`; return its `name=value` output lines."""
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	env = dict(os.environ)
	env.pop("DRIFT_DEBUG", None)
	if lane == "debug":
		env["DRIFT_DEBUG"] = "1"
		# conftest.py's sentinel audit must skip a build that is in the debug
		# lane on purpose.
		(tmp_path / ".drift-lane-audit-skip").write_text("", encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(_ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(_ROOT), capture_output=True, text=True, timeout=sanitizer_timeout(240), env=env,
	)
	assert cp.returncode == 0, f"compile failed:\n{cp.stdout[:1500]}\n{cp.stderr[:1500]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 0, f"binary exited rc={run.returncode}: {run.stderr[:500]}"
	return {name: int(value) for name, value in (line.split("=") for line in run.stdout.split())}


def _driftc_json(tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str, *extra: str) -> tuple[int, list[dict]]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	rc = driftc_main(["--dev", "--stdlib-root", str(_ROOT / "stdlib"), str(src), "--entry", "main::main", "--json", *extra])
	out = capsys.readouterr().out
	payload = json.loads(out) if out.strip() else {}
	return rc, [d for d in payload.get("diagnostics", []) if d.get("severity") == "error"]


def _function_ir(ir: str, name: str) -> str:
	"""The body of the one IR definition whose symbol contains `name`."""
	bodies = re.findall(rf"^define [^\n]*{re.escape(name)}[^\n]*\{{\n(.*?)^\}}", ir, re.M | re.S)
	assert len(bodies) == 1, f"{name}: {len(bodies)} definitions"
	return bodies[0]


def _assert_assembles(ir_path: Path) -> None:
	"""The whole module is valid LLVM IR.  Compile only: the runtime is built
	for the host, so a module for another width must not be linked."""
	cp = subprocess.run(["clang", "-x", "ir", "-c", str(ir_path), "-o", os.devnull], capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert cp.returncode == 0, cp.stderr[:1500]


# Every count is a multiple of `argv.len` (1 at run time), so neither the
# compiler nor clang can see its value.
_PRELUDE = """
module main;
import std.console as console;
import std.format as fmt;

const WIDE: Uint64 = 70u64;

struct Box { pub v: Uint64, pub w: Uint }

fn show(name: String, value: Uint64) nothrow -> Void {
	console.println(name + "=" + fmt.format_uint(cast<Uint>(value)));
}
fn shift_through_ref(r: &mut Uint64, n: Uint64) nothrow -> Void { *r <<= n; }
// The names a compiler temporary of the check would have without its dot.
fn named_like_temps(shifted1: Uint, shift_over2: Uint) nothrow -> Uint { return shifted1 << shift_over2; }
fn named_like_later_temps(shifted2: Uint, shift_over3: Uint) nothrow -> Uint { return shifted2 << shift_over3; }
"""


def _main(body: list[str]) -> str:
	return _PRELUDE + "pub fn main(argv: Array<String>) nothrow -> Int {\n" + "\n".join(body) + "\n\treturn 0;\n}\n"


def _over_wide_program() -> tuple[str, dict[str, int]]:
	"""Every row prints a shift whose count is at or above the width."""
	body: list[str] = []
	expected: dict[str, int] = {}

	def row(name: str, stmts: str, value: str) -> None:
		body.append(f"\t{stmts}\n\tshow(\"{name}\", cast<Uint64>({value}));")
		expected[name] = 0

	for ty, suffix, width in _TYPES:
		body.append(f"\tval one_{suffix} = cast<{ty}>(argv.len);")
		for n in (width, width + 1, 70, 2 * width, 200):
			tag = f"{ty}_{n}"
			body.append(f"\tval n_{tag} = one_{suffix} * {n}{suffix};")
			row(f"{tag}_shl", f"val a_{tag} = one_{suffix} << n_{tag};", f"a_{tag}")
			row(f"{tag}_shr", f"val b_{tag} = (~(one_{suffix} - one_{suffix})) >> n_{tag};", f"b_{tag}")
			row(f"{tag}_shl_eq", f"var c_{tag} = one_{suffix}; c_{tag} <<= n_{tag};", f"c_{tag}")
			row(f"{tag}_shr_eq", f"var d_{tag} = ~(one_{suffix} - one_{suffix}); d_{tag} >>= n_{tag};", f"d_{tag}")
		# The largest count, so no truncation of the count can hide it.
		row(f"{ty}_max_shl", f"val m_{ty} = one_{suffix} << ~(one_{suffix} - one_{suffix});", f"m_{ty}")
		# A count the compiler can see but which is not written as a literal.
		row(f"{ty}_known_shl", f"val k_{ty}: {ty} = 70{suffix}; val kr_{ty} = one_{suffix} << k_{ty};", f"kr_{ty}")
		row(f"{ty}_cast_shr", f"val cr_{ty} = one_{suffix} >> cast<{ty}>(70);", f"cr_{ty}")
	row("const_shl", "val cs = one_u64 << WIDE;", "cs")
	# The places an augmented assignment can write.
	body.append("\tval far = one_u64 * 70u64;\n\tval far_u = one_u * 70u;")
	row("field_eq", "var box = Box(v = one_u64, w = one_u); box.v <<= far;", "box.v")
	row("field_uint_eq", "box.w >>= far_u;", "box.w")
	row("elem_eq", "var xs = [one_u64, one_u64]; xs[1] <<= far;", "xs[1]")
	row("ref_eq", "var through = one_u64; shift_through_ref(through, far);", "through")
	row("lambda", "val lam = (| x: Uint64 | => { return x << far; })(one_u64);", "lam")
	row("names", "val nm = named_like_temps(one_u, far_u);", "nm")
	row("later_names", "val lnm = named_like_later_temps(one_u, far_u);", "lnm")
	return _main(body), expected


def _in_range_program(untyped: bool) -> tuple[str, dict[str, int]]:
	body: list[str] = []
	expected: dict[str, int] = {}
	for ty, suffix, width in _TYPES:
		body.append(f"\tval one_{suffix} = cast<{ty}>(argv.len);\n\tval ones_{suffix} = ~(one_{suffix} - one_{suffix});")
		for n in (0, 1, 31, width - 1):
			body.append(f"\tval n_{ty}_{n} = one_{suffix} * {n}{suffix};")
			for form, count in [("untyped", f"{n}")] if untyped else [("var", f"n_{ty}_{n}"), ("lit", f"{n}{suffix}")]:
				tag = f"{ty}_{n}_{form}"
				body.append(f"\tshow(\"{tag}_shl\", cast<Uint64>(one_{suffix} << {count}));")
				body.append(f"\tshow(\"{tag}_shr\", cast<Uint64>(ones_{suffix} >> {count}));")
				body.append(f"\tvar e_{tag} = one_{suffix}; e_{tag} <<= {count}; show(\"{tag}_shl_eq\", cast<Uint64>(e_{tag}));")
				body.append(f"\tvar f_{tag} = ones_{suffix}; f_{tag} >>= {count}; show(\"{tag}_shr_eq\", cast<Uint64>(f_{tag}));")
				expected[f"{tag}_shl"] = expected[f"{tag}_shl_eq"] = 1 << n
				expected[f"{tag}_shr"] = expected[f"{tag}_shr_eq"] = (2 ** width - 1) >> n
	if untyped:
		return _main(body), expected
	body.append("\tshow(\"names\", cast<Uint64>(named_like_temps(one_u * 3u, one_u * 2u)));")
	body.append("\tshow(\"later_names\", cast<Uint64>(named_like_later_temps(one_u * 3u, one_u * 2u)));")
	expected["names"] = expected["later_names"] = 12
	return _main(body), expected


@pytest.mark.parametrize("lane", _LANES)
def test_over_wide_variable_count_yields_zero(tmp_path: Path, lane: str) -> None:
	"""`<<`, `>>`, `<<=` and `>>=` on both types, with a count at the width,
	just above it, far above it, and the largest one."""
	source, expected = _over_wide_program()
	got = _run_program(tmp_path, source, lane)
	assert {name: value for name, value in got.items() if value != 0} == {}
	assert got == expected


@pytest.mark.parametrize("lane", _LANES)
def test_in_range_count_shifts(tmp_path: Path, lane: str) -> None:
	"""Counts 0, 1, 31 and width - 1, as variables and as typed literals."""
	source, expected = _in_range_program(untyped=False)
	assert _run_program(tmp_path, source, lane) == expected


def test_in_range_untyped_literal_count_shifts(tmp_path: Path) -> None:
	"""An untyped literal count takes the left operand's type."""
	source, expected = _in_range_program(untyped=True)
	assert _run_program(tmp_path, source, "o2") == expected


_PAYLOAD_PRELUDE = """
variant Payload { Wide(w: Uint64), Nat(n: Uint), Empty }

// A shared match binds the payload by reference; the shift reads through it.
fn payload_shl(p: &Payload) nothrow -> Uint64 {
	return match p { Payload::Wide(w) => { w << 3 }, Payload::Nat(n) => { cast<Uint64>(n << 5u) }, Payload::Empty => { 0u64 } };
}
fn payload_shr(p: &Payload) nothrow -> Uint64 {
	return match p { Payload::Wide(w) => { w >> 1u64 }, Payload::Nat(n) => { cast<Uint64>(n >> 2) }, Payload::Empty => { 0u64 } };
}
fn payload_by(p: &Payload, by: Uint64) nothrow -> Uint64 {
	return match p { Payload::Wide(w) => { w << by }, Payload::Nat(n) => { cast<Uint64>(n >> cast<Uint>(by)) }, Payload::Empty => { 0u64 } };
}
fn payload_eq(p: &mut Payload) nothrow -> Void {
	match p { Payload::Wide(w) => { *w <<= 4; }, Payload::Nat(n) => { *n >>= 1; }, Payload::Empty => { } }
}
"""


def test_shift_of_a_matched_payload(tmp_path: Path) -> None:
	"""An untyped literal count also takes the payload's type when a match on a
	reference binds the payload by reference."""
	source = _PRELUDE + _PAYLOAD_PRELUDE + """
pub fn main(argv: Array<String>) nothrow -> Int {
	val one = cast<Uint64>(argv.len);
	var wide = Payload::Wide(one * 6u64);
	var nat = Payload::Nat(cast<Uint>(one) * 6u);
	show("wide_shl", payload_shl(wide));
	show("nat_shl", payload_shl(nat));
	show("wide_shr", payload_shr(wide));
	show("nat_shr", payload_shr(nat));
	show("wide_by_2", payload_by(wide, one * 2u64));
	show("nat_by_2", payload_by(nat, one * 2u64));
	show("wide_over", payload_by(wide, one * 70u64));
	show("nat_over", payload_by(nat, one * 70u64));
	payload_eq(wide);
	payload_eq(nat);
	show("wide_eq", payload_by(wide, one - one));
	show("nat_eq", payload_by(nat, one - one));
	return 0;
}
"""
	assert _run_program(tmp_path, source, "o2") == {
		"wide_shl": 48, "nat_shl": 192, "wide_shr": 3, "nat_shr": 1, "wide_by_2": 24, "nat_by_2": 1,
		"wide_over": 0, "nat_over": 0, "wide_eq": 96, "nat_eq": 3,
	}


# ── The literal rule ────────────────────────────────────────────────


def _literal_program(ty: str, suffix: str, counts: list[str]) -> str:
	"""Five shifts per count, one per line, starting on line 3."""
	fns = [f"""fn shl_{i}(x: {ty}) nothrow -> {ty} {{ return x << {count}; }}
fn shr_{i}(x: {ty}) nothrow -> {ty} {{ return x >> {count}; }}
fn shl_eq_{i}(x: {ty}) nothrow -> {ty} {{ var y = x; y <<= {count}; return y; }}
fn shr_eq_{i}(x: {ty}) nothrow -> {ty} {{ var y = x; y >>= {count}; return y; }}
fn on_literal_{i}() nothrow -> {ty} {{ return 1{suffix} << {count}; }}""" for i, count in enumerate(counts)]
	return "\nmodule main;\n" + "\n".join(fns) + "\npub fn main() nothrow -> Int { return 0; }\n"


@pytest.mark.parametrize("typed", [True, False], ids=["typed", "untyped"])
@pytest.mark.parametrize("ty,suffix,width", _TYPES, ids=[t[0] for t in _TYPES])
def test_literal_count_at_or_above_width_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str], ty: str, suffix: str, width: int, typed: bool) -> None:
	counts = [width, width + 6, 200]
	rc, errs = _driftc_json(tmp_path, capsys, _literal_program(ty, suffix, [f"{n}{suffix}" if typed else f"{n}" for n in counts]), "--test-build-only")
	assert rc != 0
	# One diagnostic per shift, and nothing else.
	assert [(d["code"], d["line"]) for d in errs] == [(_CODE, line) for line in range(3, 3 + 5 * len(counts))], errs
	for i, d in enumerate(errs):
		assert f"shift count {counts[i // 5]} " in d["message"] and f"'{ty}' is {width} bits" in d["message"], d


@pytest.mark.parametrize("typed", [True, False], ids=["typed", "untyped"])
@pytest.mark.parametrize("ty,suffix,width", _TYPES, ids=[t[0] for t in _TYPES])
def test_literal_count_below_width_accepted(tmp_path: Path, capsys: pytest.CaptureFixture[str], ty: str, suffix: str, width: int, typed: bool) -> None:
	rc, errs = _driftc_json(tmp_path, capsys, _literal_program(ty, suffix, [f"{n}{suffix}" if typed else f"{n}" for n in (0, width - 1)]), "--test-build-only")
	assert rc == 0 and errs == [], errs


def test_literal_count_on_a_matched_payload(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The literal rule applies to a payload bound by reference.  Any other
	reference still does not shift."""
	rc, errs = _driftc_json(tmp_path, capsys, """
module main;
variant V { Bits(x: Uint64), Nat(y: Uint), Empty }
fn untyped(v: &V) nothrow -> Uint64 {
	return match v {
		V::Bits(x) => { x << 64 },
		V::Nat(y) => { cast<Uint64>(y >> 200) },
		V::Empty => { 0u64 }
	};
}
fn typed(v: &V) nothrow -> Uint64 {
	return match v {
		V::Bits(x) => { x << 64u64 },
		V::Nat(y) => { cast<Uint64>(y >> 200u) },
		V::Empty => { 0u64 }
	};
}
fn through_mut(v: &mut V) nothrow -> Void { match v { V::Bits(x) => { *x <<= 64; }, V::Nat(y) => { *y >>= 200; }, V::Empty => { } } }
pub fn main() nothrow -> Int { return 0; }
""", "--test-build-only")
	assert rc != 0
	assert [(d["code"], d["line"]) for d in errs] == [(_CODE, line) for line in (6, 7, 13, 14, 18, 18)], errs

	rc, errs = _driftc_json(tmp_path, capsys, """
module main;
fn by_param(r: &Uint64) nothrow -> Uint64 { return r << 3; }
fn by_local(x: Uint64) nothrow -> Uint64 { val r = &x; return r >> 3; }
pub fn main() nothrow -> Int { return 0; }
""", "--test-build-only")
	assert rc != 0
	assert [d["line"] for d in errs] == [3, 4] and _CODE not in [d["code"] for d in errs], errs


def test_count_that_is_not_a_literal_accepted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""A variable, a named constant and a cast are not literals, whatever they hold."""
	rc, errs = _driftc_json(tmp_path, capsys, """
module main;
const WIDE: Uint = 70u;
fn by_param(x: Uint, n: Uint) nothrow -> Uint { return x << n; }
fn by_local(x: Uint) nothrow -> Uint { val n: Uint = 70; return x >> n; }
fn by_const(x: Uint) nothrow -> Uint { return x << WIDE; }
fn by_cast(x: Uint) nothrow -> Uint { var y = x; y <<= cast<Uint>(70); return y; }
pub fn main() nothrow -> Int { return 0; }
""", "--test-build-only")
	assert rc == 0 and errs == [], errs


def test_operand_types_unchanged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""Only `Uint` and `Uint64` shift, by a count of the same type: the
	compare against the width never has to widen or narrow the count."""
	fns = [
		"fn a(x: Uint64, n: Uint) nothrow -> Uint64 { return x << n; }",
		"fn b(x: Uint) nothrow -> Uint { return x << 3u64; }",
		"fn c(x: Uint) nothrow -> Uint { return x << -1; }",
		"fn d(x: Int) nothrow -> Int { return x << 3; }",
		"fn e(x: Uint32) nothrow -> Uint32 { return x << 3; }",
		"fn f(x: Byte) nothrow -> Byte { return x << 3; }",
		"fn g(x: Uint, n: Int) nothrow -> Uint { return x << n; }",
		"fn h(x: Uint64, n: Uint) nothrow -> Uint64 { var y = x; y <<= n; return y; }",
		"fn i(x: Uint) nothrow -> Uint { var y = x; y >>= 3u64; return y; }",
		"fn j(x: Int) nothrow -> Int { var y = x; y <<= 3; return y; }",
		"fn k(x: Byte) nothrow -> Byte { var y = x; y >>= 3; return y; }",
	]
	rc, errs = _driftc_json(tmp_path, capsys, "module main;\n" + "\n".join(fns) + "\npub fn main() nothrow -> Int { return 0; }\n", "--test-build-only")
	assert rc != 0
	assert sorted({d["line"] for d in errs}) == list(range(2, 2 + len(fns))), errs
	assert _CODE not in [d["code"] for d in errs], errs


def test_literal_rule_uses_the_target_width(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""On a 32-bit target `Uint` is 32 bits wide and `Uint64` still 64."""
	rc, errs = _driftc_json(tmp_path, capsys, """
module main;
fn bad(x: Uint) nothrow -> Uint { return x << 32u; }
fn good(x: Uint) nothrow -> Uint { return x << 31u; }
fn good64(x: Uint64) nothrow -> Uint64 { return x << 32u64; }
fn bad64(x: Uint64) nothrow -> Uint64 { return x << 64u64; }
pub fn main() nothrow -> Int { return 0; }
""", "--test-build-only", "--target-word-bits", "32")
	assert rc != 0
	assert [(d["code"], d["line"]) for d in errs] == [(_CODE, 3), (_CODE, 6)], errs


# ── The emitted check ───────────────────────────────────────────────


_IR_SOURCE = """
module main;
const NINE: Uint = 9u;
pub fn var_uint(x: Uint, n: Uint) nothrow -> Uint { return x << n; }
pub fn var_u64(x: Uint64, n: Uint64) nothrow -> Uint64 { return x >> n; }
pub fn const_typed(x: Uint) nothrow -> Uint { return x << 24u; }
pub fn const_untyped(x: Uint) nothrow -> Uint { return x >> 24; }
pub fn const_top(x: Uint64) nothrow -> Uint64 { return x >> 63u64; }
pub fn const_cast(x: Uint) nothrow -> Uint { return x >> cast<Uint>(24); }
pub fn const_named(x: Uint) nothrow -> Uint { return x << NINE; }
pub fn const_eq(x: Uint64) nothrow -> Uint64 { var y = x; y <<= 3u64; y >>= 2; return y; }
pub fn wide_named(x: Uint) nothrow -> Uint { val n: Uint = 70; return x << n; }
pub fn forty_named(x: Uint) nothrow -> Uint { val n: Uint = 40; return x << n; }
pub fn main() nothrow -> Int { return 0; }
"""


@pytest.mark.parametrize("word_bits", [None, 64, 32])
def test_ir_checks_only_counts_not_known_to_be_in_range(tmp_path: Path, capsys: pytest.CaptureFixture[str], word_bits: int | None) -> None:
	"""The emitted compare uses the width of the type on the target: a source
	build for a 32-bit target checks a `Uint` count against 32."""
	ir_path = tmp_path / "out.ll"
	target = [] if word_bits is None else ["--target-word-bits", str(word_bits)]
	rc, errs = _driftc_json(tmp_path, capsys, _IR_SOURCE, "--emit-ir", str(ir_path), *target)
	assert rc == 0, errs
	_assert_assembles(ir_path)
	ir = ir_path.read_text(encoding="utf-8")
	uint_width = word_bits or host_word_bits()
	bare = {"const_typed": uint_width, "const_untyped": uint_width, "const_top": 64, "const_cast": uint_width, "const_named": uint_width, "const_eq": 64}
	checked = {"var_uint": uint_width, "var_u64": 64, "wide_named": uint_width}
	(bare if uint_width == 64 else checked)["forty_named"] = uint_width
	for name, width in bare.items():
		body = _function_ir(ir, name)
		assert len(re.findall(rf" = (?:shl|lshr) i{width} ", body)) == (2 if name == "const_eq" else 1), body
		assert "icmp" not in body and "select" not in body, body
	for name, width in checked.items():
		body = _function_ir(ir, name)
		assert len(re.findall(rf" = (?:shl|lshr) i{width} ", body)) == 1, body
		assert re.findall(r" = icmp uge (\S+) \S+, (\d+)", body) == [(f"i{width}", str(width))], body
		assert len(re.findall(rf" = select i1 \S+, i{width} 0, i{width} ", body)) == 1, body


def test_32_bit_module_with_argv_and_uint64_atomics_assembles(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The `main(argv)` entry wrapper returns a 32-bit `Int` as it is, and an
	`AtomicUint64` holds 64 bits whatever the pointer width."""
	ir_path = tmp_path / "out.ll"
	rc, errs = _driftc_json(tmp_path, capsys, """
module main;
import lang.atomic as atomic;
pub fn main(argv: Array<String>) nothrow -> Int {
	val n = cast<Uint64>(argv.len);
	val a = atomic.atomic_uint64(n << 40);
	val seq = atomic.MemoryOrder::SeqCst();
	a.store(a.load(seq) >> n, seq);
	val old = a.fetch_add(n, seq) | a.fetch_sub(n, seq) | a.exchange(n, seq) | a.compare_exchange_observed(n, 0u64, seq, seq);
	return a.compare_exchange(old, n, seq, seq) ? 1 : 0;
}
""", "--emit-ir", str(ir_path), "--target-word-bits", "32")
	assert rc == 0, errs
	_assert_assembles(ir_path)
	ir = ir_path.read_text(encoding="utf-8")
	assert "declare i64 @drift_atomic_load_uint64(ptr, i32)" in ir
	assert "declare i64 @drift_atomic_compare_exchange_observed_uint64(ptr, i64, i64, i32, i32)" in ir


def test_program_for_another_width_is_not_linked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	other = 32 if host_word_bits() == 64 else 64
	out_bin = tmp_path / "bin"
	rc, errs = _driftc_json(tmp_path, capsys, "module main;\npub fn main() nothrow -> Int { return 0; }\n", "-o", str(out_bin), "--target-word-bits", str(other))
	assert rc == 1
	assert [d["code"] for d in errs] == ["E_LINK_TARGET_WIDTH"], errs
	assert not out_bin.exists()


# ── One width for checking and lowering ─────────────────────────────


def _lower_shift(count: int | None, **target: object) -> tuple[str, list[str]]:
	"""Call the pipeline helper directly on `x << count`, or `x << n` for None.
	Returns the IR and the error codes."""
	right = H.HVar(name="n") if count is None else H.HLiteralUint(value=count)
	func_hirs = {
		"shift": H.HBlock(statements=[H.HReturn(value=H.HBinary(op=H.BinaryOp.SHL, left=H.HVar(name="x"), right=right))]),
		"drift_main": H.HBlock(statements=[H.HReturn(value=H.HLiteralInt(value=0))]),
	}
	signatures = {
		"shift": FnSignature(name="shift", param_names=["x", "n"], param_types=["Uint", "Uint"], return_type="Uint", declared_can_throw=False),
		"drift_main": FnSignature(name="drift_main", return_type="Int", declared_can_throw=False),
	}
	ir, checked = compile_to_llvm_ir_for_tests(func_hirs=func_hirs, signatures=signatures, entry="drift_main", **target)
	return ir, [d.code for d in checked.diagnostics if d.severity == "error"]


@pytest.mark.parametrize("width", [32, 64])
@pytest.mark.parametrize("given_by", ["word_bits", "type_table", "both"])
def test_direct_call_checks_and_lowers_at_one_width(given_by: str, width: int) -> None:
	def target() -> dict[str, object]:
		args: dict[str, object] = {}
		if given_by != "type_table":
			args["word_bits"] = width
		if given_by != "word_bits":
			args["type_table"] = TypeTable(word_bits=width)
		return args

	assert _lower_shift(width, **target()) == ("", [_CODE])
	ir, errs = _lower_shift(width - 1, **target())
	assert errs == [] and "icmp" not in _function_ir(ir, "shift")
	ir, errs = _lower_shift(None, **target())
	assert errs == []
	assert re.search(rf" = icmp uge i{width} \S+, {width}\b", _function_ir(ir, "shift")), ir


def test_direct_call_with_contradicting_widths_rejected() -> None:
	with pytest.raises(ValueError, match="word_bits=32 contradicts the type table, which is for a 64-bit target"):
		_lower_shift(None, word_bits=32, type_table=TypeTable(word_bits=64))
