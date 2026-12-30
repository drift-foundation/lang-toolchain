# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The value of an `unsafe { ...; value }` block and of a `catch` arm is part of the block (spec §8.5, §15.6).

It can name the block's locals, it is computed while they are alive, and it owns what it yields.  The block's locals used
to be dropped before the value was computed: `unsafe { val g = mk("t"); g.text.byte_length() }` read a freed string, and a
throwing call in the value got a destroyed argument.  `unsafe { val a = mk("a"); a }` was `unknown name 'a'`, a name that
shadowed an outer one had the outer one's type, and `xs.push(unsafe { s })` freed `s` twice.

Every value must be destroyed exactly once, and a value that would refer to a dropped local must be rejected.
"""
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
import std.console as console;
import std.ffi as ffi;
import std.mem as mem;
pub struct Tag { pub text: String }
implement core.Copy for Tag {}
pub struct H { pub tag: Tag, pub s: String }
pub struct Res { pub n: Int, pub s: String }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { console.println(f"destroy {self.s}"); } }
pub struct Token { pub n: Int }
implement core.Copy for Token {}
implement core.Destructible for Token { pub fn destroy(self: Token) nothrow -> Void { console.println("token"); } }
pub error Failed { note: String }
fn str(s: String) nothrow -> String { return s + "-heap"; }
fn mk(s: String) nothrow -> Tag { return Tag(text = str(s)); }
fn mkh(s: String) nothrow -> H { return H(tag = mk(s), s = str(s)); }
fn res(s: String) nothrow -> Res { return Res(n = 1, s = str(s)); }
fn len(s: &String) nothrow -> Int { return s.byte_length(); }
fn same(h: &H) nothrow -> &H { return h; }
fn boom(b: Bool) -> Tag { if b { throw Failed(note = "x"); } return mk("made"); }
fn boomi(b: Bool) -> Int { if b { throw Failed(note = "x"); } return 3; }
fn booms(b: Bool) -> String { if b { throw Failed(note = "x"); } return str("made"); }
fn boomh(b: Bool) -> H { if b { throw Failed(note = "x"); } return mkh("made"); }
fn boomr(b: Bool) -> Res { if b { throw Failed(note = "x"); } return res("made"); }
fn boomt(b: Bool) -> Token { if b { throw Failed(note = "x"); } return Token(n = 3); }
fn boomref(h: &H, b: Bool) -> &H { if b { throw Failed(note = "x"); } return h; }
// A temporary that owns C memory: what it hands out is invalid once it is destroyed.
pub struct View { pub ptr: mem.Ptr<Byte>, pub size: Int }
pub struct Pin { pub bytes: ffi.OwnedCBytes }
implement core.Destructible for Pin { pub fn destroy(self: Pin) nothrow -> Void { console.println("unpin"); } }
implement Pin {
	pub fn ptr(self: &Pin) nothrow -> mem.Ptr<Byte> { val b = self.bytes.get(); return b.data(); }
	pub fn view(self: &Pin) nothrow -> View { val b = self.bytes.get(); return View(ptr = b.data(), size = b.size()); }
	pub fn maybe(self: &Pin) nothrow -> Optional<mem.Ptr<Byte>> { return Optional::Some(self.ptr()); }
	pub fn handle(self: &Pin) nothrow -> Int { return 7; }
}
fn pin(s: String) nothrow -> Pin { return Pin(bytes = ffi.to_owned_cbytes(s)); }
fn at(p: mem.Ptr<Byte>) nothrow -> Int { return unsafe { cast<Int>(mem.ptr_read<type Byte>(p)) }; }
fn keep(p: mem.Ptr<Byte>) nothrow -> Void { console.println("keep"); }
fn boomptr(p: mem.Ptr<Byte>, b: Bool) -> mem.Ptr<Byte> { if b { throw Failed(note = "x"); } return p; }
fn boomview(v: View, b: Bool) -> View { if b { throw Failed(note = "x"); } return v; }
// A temporary that refers to a local.
pub struct Guard { pub t: &Tag, pub n: Int }
implement core.Destructible for Guard { pub fn destroy(self: Guard) nothrow -> Void { console.println(f"unguard {self.t.text}"); } }
fn guard(t: &Tag) nothrow -> Guard { return Guard(t = t, n = 4); }
fn through<T>(t: T) nothrow -> T { return unsafe { val a = move t; move a }; }
"""

# case -> (body of a function that returns 0, what it prints).
_CASES: dict[str, tuple[str, str]] = {
	# The value reads a local.
	"unsafe_reads_local": ('return unsafe { val a = mk("a"); a.text.byte_length() - 6 };', ""),
	"unsafe_condition": ('if unsafe { val a = str("a"); a.byte_length() == 6 } { return 0; } return 1;', ""),
	"unsafe_ternary": ('val g = unsafe { val a = mk("a"); val b = mk("b"); a.text == b.text ? a : b }; return g.text.byte_length() - 6;', ""),
	"catch_reads_local": ('return try boomi(true) catch { val a = mkh("a"); a.s.byte_length() - 6 };', ""),
	# The value is a local, or a part of one: a Copy struct, a String, a moved destructor type, a shareable struct.
	"unsafe_copy": ('val g = unsafe { val a = mk("a"); a }; return g.text.byte_length() - 6;', ""),
	"unsafe_string": ('val g = unsafe { val a = str("a"); a }; return g.byte_length() - 6;', ""),
	"unsafe_move": ('val g = unsafe { val a = res("a"); move a }; return g.n - 1;', "destroy a-heap\n"),
	"unsafe_shared": ('val g = unsafe { val a = mkh("a"); a }; return g.s.byte_length() - 6;', ""),
	"unsafe_field": ('val g = unsafe { val a = mkh("a"); a.tag }; return g.text.byte_length() - 6;', ""),
	"unsafe_element": ('val g = unsafe { var xs: Array<Tag> = []; xs.push(mk("a")); xs[0] }; return g.text.byte_length() - 6;', ""),
	"unsafe_into_variant": ('val g = unsafe { val a = mkh("a"); Optional::Some(move a) }; return match g { Some(x) => { x.s.byte_length() - 6 }, None => { 9 } };', ""),
	"unsafe_into_callback": ('val g = unsafe { val a = mk("a"); core.callback0(| | captures(copy a) nothrow => { return a.text.byte_length() - 6; }) }; return g.call();', ""),
	"unsafe_reassigned": ('val g = unsafe { var a = mk("a"); a = mk("bb"); a }; return g.text.byte_length() - 7;', ""),
	"unsafe_nested": ('val g = unsafe { val a = unsafe { val b = mk("b"); b }; a }; return g.text.byte_length() - 6;', ""),
	"unsafe_generic": ('return through<type Res>(res("a")).n + through<type String>(str("a")).byte_length() - 7;', "destroy a-heap\n"),
	"unsafe_in_lambda": ('return (| | nothrow => { val g = unsafe { val a = mk("a"); a }; return g.text.byte_length() - 6; })();', ""),
	"catch_copy": ('val g = try boom(true) catch { val a = mk("a"); a }; return g.text.byte_length() - 6;', ""),
	"catch_string": ('val g = try booms(true) catch { val a = str("a"); a }; return g.byte_length() - 6;', ""),
	"catch_move": ('val g = try boomr(true) catch { val a = res("a"); move a }; return g.n - 1;', "destroy a-heap\n"),
	"catch_not_reached": ('val g = try boomr(false) catch { val a = res("a"); move a }; return g.n - 1;', "destroy made-heap\n"),
	"catch_shared": ('val g = try boomh(true) catch { val a = mkh("a"); a }; return g.s.byte_length() - 6;', ""),
	"catch_binder": ('val g = try boom(true) catch e { val a = mk("a"); a }; return g.text.byte_length() - 6;', ""),
	"catch_unsafe": ('val g = try boom(true) catch { val a = mk("a"); unsafe { val b = a; b } }; return g.text.byte_length() - 6;', ""),
	# The value reads a local of the surrounding scope, which keeps its own.
	"unsafe_outer_copy": ('val o = mk("o"); val g = unsafe { val k = 1; o }; return g.text.byte_length() - o.text.byte_length();', ""),
	"unsafe_outer_shared": ('val o = mkh("o"); val g = unsafe { o }; return g.s.byte_length() - o.s.byte_length();', ""),
	"unsafe_outer_destructor": ('val o = Token(n = 3); val g = unsafe { o }; return g.n - o.n;', "token\ntoken\n"),
	"unsafe_outer_pushed": ('val s = str("a"); var xs: Array<String> = []; xs.push(unsafe { s }); return xs[0].byte_length() - s.byte_length();', ""),
	"catch_outer_shared": ('val o = mkh("o"); val g = try boomh(true) catch { o }; return g.s.byte_length() - o.s.byte_length();', ""),
	"catch_outer_destructor": ('val o = Token(n = 3); val g = try boomt(true) catch { o }; return g.n - o.n;', "token\ntoken\n"),
	# A local hides an outer one of another type, or of the same type.
	"unsafe_shadow_type": ('val a = 1; val g: String = unsafe { val a = str("a"); a }; return g.byte_length() - 7 + a;', ""),
	"unsafe_shadow_value": ('val a = str("outer"); val g = unsafe { val a = str("a"); a }; return g.byte_length() - 6;', ""),
	"catch_shadow_type": ('val a = 1; val g = try boom(true) catch { val a = mk("a"); a }; return g.text.byte_length() - 7 + a;', ""),
	"catch_shadow_in_lambda": ('val a = mk("outer"); return (| | nothrow => { val g = try boom(true) catch { val a = mk("a"); a }; return g.text.byte_length() - 6; })();', ""),
	# Locals end with the block, after the value, in reverse order; also when the value or a statement leaves the block.
	"unsafe_drop_order": ('val g = unsafe { val a = res("a"); val b = res("b"); a.n + b.n }; console.println("after"); return g - 2;', "destroy b-heap\ndestroy a-heap\nafter\n"),
	"catch_drop_order": ('val g = try boomi(true) catch { val a = res("a"); a.n }; console.println("after"); return g - 1;', "destroy a-heap\nafter\n"),
	"unsafe_value_throws": ('return try (unsafe { val a = res("a"); boomi(a.n == 1) }) catch { 0 };', "destroy a-heap\n"),
	"catch_value_throws": ('val g = try (try boom(true) catch { val a = res("a"); boom(a.n == 1) }) catch { val b = mk("b"); b }; return g.text.byte_length() - 6;', "destroy a-heap\n"),
	"unsafe_return_inside": ('val g = unsafe { val a = res("a"); if a.n == 1 { return 0; } a.n }; return g;', "destroy a-heap\n"),
	"unsafe_value_unreached": ('val g = unsafe { val a = mk("a"); return 0; a.text.byte_length() }; return g;', ""),
	"unsafe_continue_inside": ('var i = 0; var t = 0; while i < 3 { val g = unsafe { val a = mk("a"); if i == 1 { i = i + 1; continue; } a }; t = t + g.text.byte_length(); i = i + 1; } return t - 12;', ""),
	# The value is not used, or there is none.
	"unsafe_discarded_local": ('unsafe { val a = mkh("a"); a }; return 0;', ""),
	"unsafe_discarded_outer": ('val o = mkh("o"); unsafe { o }; return o.s.byte_length() - 6;', ""),
	"unsafe_discarded_call": ('unsafe { val k = 1; res("a") }; return 0;', "destroy a-heap\n"),
	"unsafe_void_call": ('unsafe { val a = str("a"); console.println(a) }; return 0;', "a-heap\n"),
	"unsafe_void_intrinsic": ('unsafe { val a = res("a"); core.drop_value(move a) }; return 0;', "destroy a-heap\n"),
	# A reference as the value: to something outside the block, or to a temporary, which lives on in the outer scope.
	"unsafe_ref_outer": ('val o = mkh("o"); val g = unsafe { val r = &o; &r.tag.text }; return g.byte_length() - 6;', ""),
	"unsafe_ref_outer_element": ('var xs: Array<String> = []; xs.push(str("a")); val g = unsafe { val i = 0; xs.get(i) }; return match g { Some(x) => { x.byte_length() - 6 }, None => { 9 } };', ""),
	"unsafe_ref_of_call": ('val g = unsafe { same(mkh("a")) }; return g.s.byte_length() - 6;', ""),
	"catch_ref_outer": ('val o = mkh("o"); val g = try boomref(o, true) catch { val r = &o; r }; return g.s.byte_length() - 6;', ""),
	# A temporary of the value lives on in the outer scope, as without the block: a raw pointer or a handle may depend on it.
	"unsafe_ptr": ('val p = unsafe { pin("a").ptr() }; console.println("after"); return at(p) - 97;', "after\nunpin\n"),
	"unsafe_ptr_after_statement": ('val p = unsafe { val s = str("a"); pin(s).ptr() }; console.println("after"); return at(p) - 97;', "after\nunpin\n"),
	"unsafe_ptr_in_struct": ('val v = unsafe { pin("a").view() }; console.println("after"); return at(v.ptr) - 98 + v.size;', "after\nunpin\n"),
	"unsafe_ptr_in_optional": ('val o = unsafe { pin("a").maybe() }; console.println("after"); return match o { Some(p) => { at(p) - 97 }, None => { 9 } };', "after\nunpin\n"),
	"unsafe_ptr_nested": ('val p = unsafe { val k = 1; unsafe { pin("a").ptr() } }; console.println("after"); return at(p) - 97;', "after\nunpin\n"),
	"unsafe_handle": ('val h = unsafe { pin("a").handle() }; console.println("after"); return h - 7;', "after\nunpin\n"),
	"unsafe_ptr_kept_by_callee": ('unsafe { keep(pin("a").ptr()) }; console.println("after"); return 0;', "keep\nafter\nunpin\n"),
	"catch_ptr_not_reached": ('val o = pin("o"); val p = try boomptr(o.ptr(), false) catch { pin("a").ptr() }; console.println("after"); return at(p) - 111;', "after\nunpin\n"),
	# But one that refers to a local of the block is dropped before the local is.
	"unsafe_temporary_refers_to_local": ('val n = unsafe { val a = mk("a"); guard(a).n }; console.println("after"); return n - 4;', "unguard a-heap\nafter\n"),
	"catch_temporary_refers_to_local": ('val n = try boomi(true) catch { val a = mk("a"); guard(a).n }; console.println("after"); return n - 4;', "unguard a-heap\nafter\n"),
	"unsafe_discarded_temporary_refers_to_local": ('unsafe { val a = mk("a"); guard(a).n }; console.println("after"); return 0;', "unguard a-heap\nafter\n"),
	# A plain value read through a reference to a local.
	"unsafe_scalar_through_ref": ('val n = unsafe { val a = res("a"); (match 1 { default => { &a } }).n }; return n - 1;', "destroy a-heap\n"),
}

# The same for a `catch` arm: case -> body.  Such a temporary exists on one path only, and the compiler does not destroy a
# temporary of that kind at all yet (a leak, as in a ternary branch).  So the cases only say that it is not destroyed early.
_ARM_TEMPORARIES: dict[str, str] = {
	"catch_ptr": 'val o = pin("o"); val p = try boomptr(o.ptr(), true) catch { pin("a").ptr() }; console.println("after"); return at(p) - 97;',
	"catch_ptr_in_struct": 'val o = pin("o"); val v = try boomview(o.view(), true) catch { val s = str("a"); pin(s).view() }; console.println("after"); return at(v.ptr) - 103 + v.size;',
	"catch_handle": 'val h = try boomi(true) catch { pin("a").handle() }; console.println("after"); return h - 7;',
}

_OUTLIVES = "a reference to"
_UNKNOWN = "[E-UNKNOWN-NAME]"
# case -> (body, parts of the one reported error).
_REJECTED: dict[str, tuple[str, tuple[str, ...]]] = {
	"unsafe_ref_local": ('val g = unsafe { val a = mkh("a"); &a }; return g.s.byte_length();', ("the value of this block holds a reference to 'a', which does not outlive the block", _OUTLIVES)),
	"unsafe_ref_field": ('val g = unsafe { val a = mkh("a"); &a.tag.text }; return g.byte_length();', ("the value of this block holds a reference to 'a', which does not outlive the block", _OUTLIVES)),
	"unsafe_ref_binding": ('val g = unsafe { val a = mkh("a"); val r = &a; r }; return g.s.byte_length();', ("the value of this block holds a reference to 'a', which does not outlive the block", _OUTLIVES)),
	"unsafe_ref_nested_block": ('val o = mkh("o"); val g = unsafe { var r = &o; if o.s.byte_length() == 6 { val z = mkh("z"); r = &z; } r }; return g.s.byte_length();', ("cannot store a reference to 'z' in 'r': 'z' does not live as long as 'r'", _OUTLIVES)),
	"unsafe_ref_in_variant": ('val g = unsafe { val a = mkh("a"); Optional::Some(&a) }; return match g { Some(x) => { x.s.byte_length() }, None => { 9 } };', ("the value of this block holds a reference to 'a', which does not outlive the block", _OUTLIVES)),
	"unsafe_ref_element": ('val g = unsafe { var xs: Array<String> = []; xs.push(str("a")); xs.get(0) }; return match g { Some(x) => { x.byte_length() }, None => { 9 } };', ("the value of this block holds a reference to 'xs', which does not outlive the block", _OUTLIVES)),
	"unsafe_ref_temporary": ('val g = unsafe { &mkh("a") }; return g.s.byte_length();', ("the value of this block holds a reference to a temporary, which does not outlive the block", _OUTLIVES)),
	"catch_ref_local": ('val o = mkh("o"); val g = try boomref(o, true) catch { val a = mkh("a"); &a }; return g.s.byte_length();', ("the value of this block holds a reference to 'a', which does not outlive the block", _OUTLIVES)),
	"unsafe_local_after_block": ('val g = unsafe { val a = 1; a }; return g + a;', ("unknown name 'a'", _UNKNOWN)),
	"catch_local_after_block": ('val g = try boomi(true) catch { val a = 1; a }; return g + a;', ("unknown name 'a'", _UNKNOWN)),
	"unsafe_unknown_name": ('return unsafe { val a = 1; b };', ("unknown name 'b'", _UNKNOWN)),
	"catch_unknown_name": ('return try boomi(true) catch { val a = 1; b };', ("unknown name 'b'", _UNKNOWN)),
	"unsafe_bare_move": ('val g = unsafe { val a = res("a"); a }; return g.n;', ("cannot copy 'a'", "use move a")),
	"catch_wrong_type": ('val g = try boom(true) catch { val a = 1; a }; return 0;', ("must produce the same type", "[E-TRY-ARM-TYPE]")),
}


ALL_CASES = [*_CASES, *_ARM_TEMPORARIES]


def cases_source() -> str:
	"""One program; `argv.len - 1` picks the case, by its place in `ALL_CASES`."""
	bodies = {**{case: body for case, (body, _out) in _CASES.items()}, **_ARM_TEMPORARIES}
	functions = [f"fn case_{case}() nothrow -> Int {{ {bodies[case]} }}" for case in ALL_CASES]
	arms = [f"{index} => {{ return case_{case}(); }}," for index, case in enumerate(ALL_CASES)]
	return "\n".join([_PRE, *functions, "pub fn main(argv: Array<String>) nothrow -> Int { match argv.len - 1 {", *arms, "default => { return 99; } } }"]) + "\n"


def compile_program(source: str, work: Path) -> subprocess.CompletedProcess[str]:
	(work / "main.drift").write_text(source, encoding="utf-8")
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), "--allow-unsafe", str(work / "main.drift"), "--entry", "main::main", "-o", str(work / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


@pytest.fixture(scope="session")
def cases_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""The program with every case, compiled once per test session: parallel workers share the binary."""
	base = tmp_path_factory.getbasetemp()
	work = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "block_value_ownership"
	work.mkdir(exist_ok=True)
	with open(work / "lock", "w", encoding="utf-8") as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		if not (work / "compiled").exists():
			res = compile_program(cases_source(), work)
			assert res.returncode == 0, f"compile failed: {res.stderr[:3000]}"
			(work / "compiled").write_text("", encoding="utf-8")
	return work / "bin"


@pytest.mark.parametrize("case", list(_CASES))
def test_block_value_owns_its_result(cases_bin: Path, case: str) -> None:
	run = subprocess.run([str(cases_bin), *["x"] * ALL_CASES.index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert (run.returncode, run.stdout) == (0, _CASES[case][1]), run.stderr


@pytest.mark.parametrize("case", list(_ARM_TEMPORARIES))
def test_temporary_of_catch_arm_is_not_destroyed_early(cases_bin: Path, case: str) -> None:
	run = subprocess.run([str(cases_bin), *["x"] * ALL_CASES.index(case)], capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert run.returncode == 0 and run.stdout.startswith("after\n"), (run.returncode, run.stdout, run.stderr)


def test_wrong_block_values_are_rejected(tmp_path: Path) -> None:
	"""One program with all rejected cases would stop at the first phase that reports, so there is one per phase."""
	by_phase: dict[bool, list[str]] = {}
	for case, (_body, parts) in _REJECTED.items():
		by_phase.setdefault(_OUTLIVES in parts, []).append(case)
	for cases in by_phase.values():
		functions = [f"fn case_{case}() nothrow -> Int {{ {_REJECTED[case][0]} }}" for case in cases]
		res = compile_program("\n".join([_PRE + functions[0], *functions[1:], "pub fn main() nothrow -> Int { return 0; }"]) + "\n", tmp_path)
		assert res.returncode != 0
		first_line = _PRE.count("\n") + 1
		for line, case in enumerate(cases, start=first_line):
			reported = [err for err in res.stderr.splitlines() if f"main.drift:{line}:" in err and " error: " in err]
			assert reported and all(all(part in err for part in _REJECTED[case][1]) for err in reported), f"{case}: {reported}\n{res.stderr[:3000]}"
		stray = [err for err in res.stderr.splitlines() if " error: " in err and not any(f"main.drift:{line}:" in err for line in range(first_line, first_line + len(cases)))]
		assert not stray, stray
