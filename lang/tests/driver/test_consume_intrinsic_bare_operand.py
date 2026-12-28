# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An intrinsic that takes a value by value takes a named non-Copy owner only as `move a` (spec §1.3, §4.1).

`core.drop_value(a)`, `mem.replace(g, a)`, `mem.write`, `mem.ptr_write`, `mem.maybe_write` and `mem.dealloc` used to accept
the bare name and move it silently.  In a boxed lambda the name of a `move` capture has no local of its own, so the same
call stopped the compiler: `RuntimeError: SSA: load before store for local 'a'`.  An explicit `move` of a `share` capture
stopped it the same way.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
import std.core.shareable as shareable;
import std.console as console;
import std.mem as mem;
pub struct Res { pub n: Int, pub s: String }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { console.println(f"destroy {self.s}"); } }
fn res(s: String) nothrow -> Res { return Res(n = 0, s = s + "-heap"); }
fn take(r: Res) nothrow -> Int { return r.n; }
// Shared, and each owner is destroyed: `share` appends a quote.
pub struct Sh { pub n: Int, pub s: String }
implement shareable.Share for Sh { pub fn share(self: &Sh) nothrow -> Sh { return Sh(n = self.n, s = self.s + "'"); } }
implement core.Destructible for Sh { pub fn destroy(self: Sh) nothrow -> Void { console.println(f"destroy {self.s}"); } }
fn sh(s: String) nothrow -> Sh { return Sh(n = 0, s = s + "-heap"); }
fn take_sh(s: Sh) nothrow -> Int { return s.n; }
pub error Failed { n: Int }
"""

# Case -> (body, the type the diagnostic names).  Every body hands the bare name `a` over exactly once.
_REJECTED = {
	"drop_local": ('val a = res("a"); core.drop_value(a); return 0;', "Res"),
	"replace_local": ('val a = res("a"); var g = res("g"); val old = mem.replace(g, a); return old.n;', "Res"),
	"write": ('val a = res("a"); unsafe { var b = mem.alloc_uninit<type Res>(1); mem.write(b, 0, a); core.drop_value(mem.read(b, 0)); mem.dealloc(move b); } return 0;', "Res"),
	"ptr_write": ('val a = res("a"); unsafe { var b = mem.alloc_uninit<type Res>(1); mem.ptr_write(mem.ptr_from_ref_mut(mem.ptr_at_mut(b, 0)), a); core.drop_value(mem.read(b, 0)); mem.dealloc(move b); } return 0;', "Res"),
	"maybe_write": ('val a = res("a"); unsafe { var m = mem.maybe_uninit<type Res>(); mem.maybe_write(m, a); core.drop_value(mem.maybe_assume_init_read(m)); } return 0;', "Res"),
	"dealloc": ("unsafe { var a = mem.alloc_uninit<type Int>(1); mem.dealloc(a); } return 0;", "std.mem.RawBuffer<Int>"),
	"param": ("return 0; } fn param(a: Res) nothrow -> Void { core.drop_value(a);", "Res"),
	"arc_is_not_shared_implicitly": ("val a = core.arc(1); core.drop_value(a); return 0;", "std.core.arc.Arc<Int>"),
	"boxed_drop": ('val a = res("a"); val cb = core.callback0(| | captures(move a) nothrow => { core.drop_value(a); return 0; }); return cb.call();', "Res"),
	"boxed_replace": ('val a = res("a"); val cb = core.callback0(| | captures(move a) nothrow => { var g = res("g"); val old = mem.replace(g, a); return old.n; }); return cb.call();', "Res"),
	"boxed_share": ('val a = sh("a"); val cb = core.callback0(| | captures(share a) nothrow => { core.drop_value(a); return 0; }); return cb.call();', "Sh"),
	"immediate_move": ('val a = res("a"); return (| | captures(move a) nothrow => { core.drop_value(a); return 0; })();', "Res"),
	"immediate_implicit": ('val a = res("a"); return (| | => { core.drop_value(a); return 0; })();', "Res"),
	"match_arm": ('match Optional::Some(res("a")) { Some(a) => { core.drop_value(a); }, None => { } } return 0;', "Res"),
	"unsafe_value": ('val a = res("a"); return unsafe { core.drop_value(a); 0 };', "Res"),
	"field_of_result": ('val a = res("a"); var g = res("g"); return mem.replace(g, a).n;', "Res"),
	"index_of_array": ('val a = res("a"); var g = res("g"); val xs = [0]; return xs[mem.replace(g, a).n];', "Res"),
	"argument_of_call": ('val a = res("a"); var g = res("g"); return take(mem.replace(g, a));', "Res"),
	"thrown_field": ('val a = res("a"); var g = res("g"); try { throw Failed(n = mem.replace(g, a).n); } catch { } return 0;', "Res"),
	"value_of_block": ('val a = res("a"); core.drop_value(unsafe { a }); return 0;', "Res"),
}

# Case -> (body, stdout).  Every value is destroyed exactly once.
_CASES = {
	"drop_local": ('val a = res("a"); core.drop_value(move a); console.println("after"); return 0;', "destroy a-heap\nafter\n"),
	"replace_local": ('val a = res("a"); var g = res("g"); val old = mem.replace(g, move a); console.println(old.s); return old.n;', "g-heap\ndestroy g-heap\ndestroy a-heap\n"),
	"drop_temporary": ('core.drop_value(res("a")); console.println("after"); return 0;', "destroy a-heap\nafter\n"),
	"boxed_drop": ('val a = res("a"); val cb = core.callback0(| | captures(move a) nothrow => { core.drop_value(move a); console.println("after"); return 0; }); return cb.call();', "destroy a-heap\nafter\n"),
	"boxed_replace": ('val a = res("a"); val cb = core.callback0(| | captures(move a) nothrow => { var g = res("g"); val old = mem.replace(g, move a); return old.n; }); return cb.call();', "destroy g-heap\ndestroy a-heap\n"),
	"immediate_move": ('val a = res("a"); return (| | captures(move a) nothrow => { core.drop_value(move a); console.println("after"); return 0; })();', "destroy a-heap\nafter\n"),
	"immediate_share": ('val a = sh("a"); return (| | captures(share a) nothrow => { core.drop_value(move a); console.println("after"); return 0; })();', "destroy a-heap'\nafter\ndestroy a-heap\n"),
	"share_drop": ('val a = sh("a"); val cb = core.callback0(| | captures(share a) nothrow => { core.drop_value(move a); console.println("after"); return 0; }); return cb.call();', "destroy a-heap'\nafter\ndestroy a-heap\n"),
	"share_replace": ('val a = sh("a"); val cb = core.callback0(| | captures(share a) nothrow => { var g = sh("g"); val old = mem.replace(g, move a); return old.n; }); return cb.call();', "destroy g-heap\ndestroy a-heap'\ndestroy a-heap\n"),
	"share_argument": ('val a = sh("a"); val cb = core.callback0(| | captures(share a) nothrow => { val r = take_sh(move a); console.println("after"); return r; }); return cb.call();', "destroy a-heap'\nafter\ndestroy a-heap\n"),
	"share_returned": ('val a = sh("a"); val cb = core.callback0(| | captures(share a) nothrow => { return move a; }); val r = cb.call(); console.println(r.s); return r.n;', "a-heap'\ndestroy a-heap'\ndestroy a-heap\n"),
	"share_moved_into_nested": ('val a = sh("a"); val cb = core.callback0(| | captures(share a) nothrow => { val inner = core.callback0(| | captures(move a) nothrow => { core.drop_value(move a); return 0; }); return inner.call(); }); return cb.call();', "destroy a-heap'\ndestroy a-heap\n"),
	"share_moved_on_one_path": ('var r = 0; var i = 0; while i < 2 { val a = sh(f"{i}"); val b = i == 1; val cb = core.callback0(| | captures(share a, copy b) nothrow => { if b { core.drop_value(move a); console.println("dropped"); } return 0; }); r = r + cb.call(); i = i + 1; } return r;', "destroy 0-heap'\ndestroy 0-heap\ndestroy 1-heap'\ndropped\ndestroy 1-heap\n"),
	"share_never_called": ('val a = sh("a"); val cb = core.callback0(| | captures(share a) nothrow => { core.drop_value(move a); return 0; }); return 0;', "destroy a-heap'\ndestroy a-heap\n"),
	"share_arc": ('val a = core.arc(res("a")); val cb = core.callback0(| | captures(share a) nothrow => { core.drop_value(move a); return 0; }); val r = cb.call(); console.println(a.get().s); return r;', "a-heap\ndestroy a-heap\n"),
	"copy_string_stays_usable": ('val a = "a" + "-heap"; val cb = core.callback0(| | captures(move a) nothrow => { core.drop_value(a); var g = "g" + "-heap"; val old = mem.replace(g, a); console.println(a + g + old); return 0; }); return cb.call();', "a-heapa-heapg-heap\n"),
}


def cases_source() -> str:
	functions = [f"fn case_{case}() nothrow -> Int {{ {body} }}" for case, (body, _out) in _CASES.items()]
	calls = [f'console.println("== {case}"); if case_{case}() != 0 {{ console.println("FAILED"); }}' for case in _CASES]
	return "\n".join([_PRE, *functions, "pub fn main() nothrow -> Int {", *calls, "return 0; }"]) + "\n"


def expected_stdout() -> str:
	return "".join(f"== {case}\n{out}" for case, (_body, out) in _CASES.items())


def compile_program(source: str, work: Path) -> subprocess.CompletedProcess[str]:
	(work / "main.drift").write_text(source, encoding="utf-8")
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), "--allow-unsafe", str(work / "main.drift"), "--entry", "main::main", "-o", str(work / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)


def _errors(res: subprocess.CompletedProcess[str]) -> list[tuple[int, str]]:
	"""(line, message) of every error, without the stable code at the end."""
	return [(int(m[1]), m[2]) for m in re.finditer(r"main\.drift:(\d+):\d+: error: (.*?)(?: \[[^\]]*\])?$", res.stderr, re.M)]


def test_bare_non_copy_operand_is_rejected(tmp_path: Path) -> None:
	first_line = _PRE.count("\n") + 1
	source = _PRE + "".join(f"fn case_{case}() nothrow -> Int {{ {body} }}\n" for case, (body, _type) in _REJECTED.items()) + "pub fn main() nothrow -> Int { return 0; }\n"
	res = compile_program(source, tmp_path)
	assert res.returncode == 1, res.stderr[-3000:]
	want = [(first_line + index, f"cannot copy 'a': type '{ty}' is not Copy (use move a)") for index, (_body, ty) in enumerate(_REJECTED.values())]
	assert sorted(_errors(res)) == want, res.stderr[-3000:]


@pytest.mark.parametrize(("argument", "accepted"), [("3", True), ('res("a")', False)])
def test_generic_body_is_checked_for_each_instance(tmp_path: Path, argument: str, accepted: bool) -> None:
	res = compile_program(_PRE + f"fn end<T>(a: T) nothrow -> Void {{ core.drop_value(a); return; }}\npub fn main() nothrow -> Int {{ end({argument}); return 0; }}\n", tmp_path)
	want = [] if accepted else [(_PRE.count("\n") + 1, "cannot copy 'a': type 'Res' is not Copy (use move a)")]
	assert (res.returncode, _errors(res)) == (0 if accepted else 1, want), res.stderr[-3000:]


def test_moved_operand_is_destroyed_once(tmp_path: Path) -> None:
	res = compile_program(cases_source(), tmp_path)
	assert res.returncode == 0, res.stderr[-3000:]
	run = subprocess.run([str(tmp_path / "bin")], capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert (run.returncode, run.stdout) == (0, expected_stdout()), run.stderr
