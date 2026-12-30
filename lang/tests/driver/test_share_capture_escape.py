# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An escaping callback must not take a value that holds a reference with `captures(share x)`.

`share x` puts a second owner of `x` into the environment of the callback. If a
value of that type holds a reference, the environment holds one too, and a
callback that is stored, returned or handed to a thread reads it after the
referent is gone: rc 134 / 139 from safe code. `move` and `copy` captures of the
same value are rejected with `E_ESCAPE_REF_CAPTURE`; so are `share` captures.

A `share` capture is judged by what the type stores (`TypeTable.stores_ref`):
`Arc<Router<&Request>>`, where a router holds only callbacks that *take* a
`&Request`, may be shared into an escaping callback.

Every negative is a full build, because an error in a generic instance does not
exist without one. Every accepted program is compiled, linked and run.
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

_HOLDS_REF = "boxed callback captures a value that holds a reference and escapes its defining scope"

_TYPES = """\
import std.core as core;
import std.concurrent as conc;
import std.core.shareable as shareable;
import std.containers as containers;

pub struct Pair { pub a: core.Arc<Int>, pub r: Optional<&Array<Int>> }
implement shareable.Share for Pair { pub fn share(self: &Pair) nothrow -> Pair { return Pair(a = self.a.clone(), r = self.r); } }
pub struct Owned { pub a: core.Arc<Int>, pub r: Optional<Int> }
implement shareable.Share for Owned { pub fn share(self: &Owned) nothrow -> Owned { return Owned(a = self.a.clone(), r = self.r); } }
"""

_PRELUDE = "module main;\n" + _TYPES + """\
pub struct Slot { pub v: Optional<core.Callback0<Int>> }
pub struct Request { pub path: String }
pub struct Router<A> { pub h: Array<core.Callback1<A, Int>> }

fn head(o: Optional<&Array<Int>>) nothrow -> Int { match o { Some(a) => { return a[0]; }, None => { return 2; } } }
fn num(o: Optional<Int>) nothrow -> Int { match o { Some(n) => { return n; }, None => { return 2; } } }
fn run(cb: core.Callback0<Int>) nothrow -> Int { return cb.call(); }
fn clobber(n: Int) nothrow -> Int { val x = [n, n + 1, n + 2, n + 3]; return x[1]; }
"""

_MAIN = """
pub fn main() nothrow -> Int { val cb = make(); val _c = clobber(7); return cb.call(); }
"""

_MAIN_JOIN = """
pub fn main() nothrow -> Int { var t = make(); val _c = clobber(7); match t.join() { Ok(n) => { return n; }, Err(_) => { return 9; } } }
"""


def _driftc(args: list[str]) -> tuple[int, list[dict]]:
	out = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", *args, "--json"], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert out.stdout.strip(), f"no JSON output; stderr:\n{out.stderr[-1500:]}"
	return out.returncode, json.loads(out.stdout).get("diagnostics", [])


def _build(tmp_path: Path, source: str, *extra: str) -> tuple[int, list[dict], Path]:
	"""Full build of `source` against the stdlib sources (or, with `extra`, whatever that selects)."""
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	out_bin = tmp_path / "bin"
	std = [] if "--stdlib-root" in extra else ["--stdlib-root", str(stdlib_root() or (ROOT / "stdlib"))]
	rc, diags = _driftc(["--dev", *std, *extra, str(src), "--entry", "main::main", "-o", str(out_bin)])
	return rc, diags, out_bin


def _assert_runs_42(built: tuple[int, list[dict], Path]) -> None:
	rc, diags, out_bin = built
	assert rc == 0, diags
	assert subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30)).returncode == 42


def _position_of(source: str, marker: str) -> tuple[int, int]:
	"""1-based (line, column) of the only occurrence of `marker` in `source`."""
	assert source.count(marker) == 1, f"marker {marker!r} must occur exactly once"
	offset = source.index(marker)
	return source.count("\n", 0, offset) + 1, offset - (source.rfind("\n", 0, offset) + 1) + 1


def _assert_rejected(built: tuple[int, list[dict], Path], source: str, *, at: str, notes: int = 0) -> None:
	"""Exactly one error, at the capture; then the notes of the generic instance."""
	rc, diags, out_bin = built
	assert rc != 0
	assert not out_bin.exists()
	assert [d["severity"] for d in diags] == ["error"] + ["note"] * notes, diags
	assert (diags[0]["code"], diags[0]["phase"]) == ("E_ESCAPE_REF_CAPTURE", "typecheck"), diags
	assert _HOLDS_REF in diags[0]["message"], diags
	assert (diags[0]["line"], diags[0]["column"]) == _position_of(source, at), diags


_LOCALS = "val b = [42, 1, 2]; val x = Pair(a = core.arc(1), r = Optional::Some(&b));"

# name: (functions after the prelude, text at the error, number of notes)
_REJECTED: dict[str, tuple[str, str, int]] = {
	"returned": ("fn make() nothrow -> core.Callback0<Int> { " + _LOCALS + " return core.callback0(| | captures(share x) nothrow => { return head(x.r); }); }" + _MAIN, "share x)", 0),
	"bound_then_returned": ("fn make() nothrow -> core.Callback0<Int> { " + _LOCALS + " val cb = core.callback0(| | captures(share x) nothrow => { return head(x.r); }); return move cb; }" + _MAIN, "share x)", 0),
	"returned_implicit_wrap": ("fn make() nothrow -> core.Callback0<Int> { " + _LOCALS + " return | | captures(share x) nothrow => { return head(x.r); }; }" + _MAIN, "share x)", 0),
	"stored": ("""
pub fn main() nothrow -> Int {
	val a = core.arc(conc.mutex(Slot(v = Optional<core.Callback0<Int>>::None())));
	val c = a.clone();
	{
		val b = [42, 1, 2];
		val x = Pair(a = core.arc(1), r = Optional::Some(&b));
		var g = c.get().lock();
		val sl = g.get_mut();
		sl.v = Optional::Some(core.callback0(| | captures(share x) nothrow => { return head(x.r); }));
	}
	val _c = clobber(7);
	var g2 = a.get().lock();
	match &g2.get_mut().v { Some(s) => { return s.call(); }, None => { return 3; } }
}
""", "share x)", 0),
	"spawned": ("fn make() nothrow -> conc.VirtualThread<Int> { " + _LOCALS + " return conc.spawn(| | captures(share x) nothrow => { val _ = conc.sleep(conc.Duration(millis = 50)); return head(x.r); }); }" + _MAIN_JOIN, "share x)", 0),
	# No user `Share` type: the reference is in the value the `Arc` owns.
	"arc_spawned": ("""
fn make() nothrow -> conc.VirtualThread<Int> {
	val b = [42, 1, 2];
	val x = core.arc<type Optional<&Array<Int>>>(Optional::Some(&b));
	return conc.spawn<type Int>(core.callback0(| | captures(share x) nothrow => { val _ = conc.sleep(conc.Duration(millis = 50)); return head(*x.get()); }));
}
""" + _MAIN_JOIN, "share x)", 0),
	# The reference is below private fields of library types: `Arc` -> `Mutex` -> `Deque` -> element.
	"arc_of_a_deque_spawned": ("""
fn make() nothrow -> conc.VirtualThread<Int> {
	val b = [42, 1, 2];
	var m = containers.deque<type &Array<Int>>();
	m.push_back(&b);
	val x = core.arc(conc.mutex(move m));
	return conc.spawn(| | captures(share x) nothrow => { val _ = conc.sleep(conc.Duration(millis = 50)); var g = x.get().lock(); match g.get_mut().pop_front() { Some(a) => { return a[0]; }, None => { return 3; } } });
}
""" + _MAIN_JOIN, "share x)", 0),
	"in_a_nested_lambda": ("""
fn make() nothrow -> core.Callback0<Int> {
	val f = core.callback0(| | nothrow => { val b = [42, 1, 2]; val x = Pair(a = core.arc(1), r = Optional::Some(&b)); val cb: core.Callback0<Int> = core.callback0(| | captures(share x) nothrow => { return head(x.r); }); return move cb; });
	return f.call();
}
""" + _MAIN, "share x)", 0),
	# In a template `share` takes an `Arc<T>` (or another generic `Share` type): what it owns is known in the instance.
	"generic_instance": ("""
fn keep<T>(v: T) nothrow -> core.Callback0<Int> { val x = core.arc(move v); return core.callback0(| | captures(share x) nothrow => { val y = &x; return 42; }); }
fn make() nothrow -> Int { """ + _LOCALS + " val f = keep(move x); return f.call(); }\npub fn main() nothrow -> Int { return make(); }\n", "share x)", 1),
}


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_escaping_share_capture_of_a_value_holding_a_reference_is_rejected(tmp_path: Path, name: str) -> None:
	body, at, notes = _REJECTED[name]
	source = _PRELUDE + body
	_assert_rejected(_build(tmp_path, source), source, at=at, notes=notes)


@pytest.mark.parametrize("mode", ["move", "copy"])
def test_move_and_copy_captures_keep_their_result(tmp_path: Path, mode: str) -> None:
	"""The same reference taken by `move` / `copy` was and is rejected, also where only a type argument shows it."""
	source = _PRELUDE + "pub struct Tagged<T> { pub n: Int }\nfn make(b: &Array<Int>) nothrow -> core.Callback0<Int> { val x = Tagged<type &Array<Int>>(n = b[0]); return core.callback0(| | captures(" + mode + " x) nothrow => { return x.n; }); }\npub fn main() nothrow -> Int { val b = [42]; val cb = make(b); return cb.call(); }\n"
	_assert_rejected(_build(tmp_path, source), source, at=mode + " x)")


_ROUTER = """
	var hs: Array<core.Callback1<&Request, Int>> = [];
	hs.push(core.callback1(|r: &Request| nothrow => { return r.path.byte_length() + 40; }));
	val app = core.arc(Router<type &Request>(h = move hs));
"""
_ROUTE = "captures(share app) nothrow => { val rq = Request(path = \"ab\"); val hr = &app.get().h; val h = &hr[0]; return h.call(&rq); }"

# Every one of these is compiled, linked and run, and must exit 42.
_ACCEPTED: dict[str, str] = {
	"owned_returned": """
fn make() nothrow -> core.Callback0<Int> { val x = Owned(a = core.arc(1), r = Optional::Some(42)); return core.callback0(| | captures(share x) nothrow => { return num(x.r); }); }
""" + _MAIN,
	"owned_stored": """
pub fn main() nothrow -> Int {
	val a = core.arc(conc.mutex(Slot(v = Optional<core.Callback0<Int>>::None())));
	val c = a.clone();
	{
		val x = Owned(a = core.arc(1), r = Optional::Some(42));
		var g = c.get().lock();
		val sl = g.get_mut();
		sl.v = Optional::Some(core.callback0(| | captures(share x) nothrow => { return num(x.r); }));
	}
	val _c = clobber(7);
	var g2 = a.get().lock();
	match &g2.get_mut().v { Some(s) => { return s.call(); }, None => { return 3; } }
}
""",
	"owned_spawned": """
fn make() nothrow -> conc.VirtualThread<Int> { val x = Owned(a = core.arc(1), r = Optional::Some(42)); return conc.spawn(| | captures(share x) nothrow => { return num(x.r); }); }
""" + _MAIN_JOIN,
	"owned_generic_instance": """
fn keep<T>(v: T) nothrow -> core.Callback0<Int> { val x = core.arc(move v); return core.callback0(| | captures(share x) nothrow => { val y = &x; return 42; }); }
fn make() nothrow -> core.Callback0<Int> { return keep(Owned(a = core.arc(1), r = Optional::Some(1))); }
""" + _MAIN,
	# The callback does not outlive the referent.
	"local_callback": "pub fn main() nothrow -> Int { " + _LOCALS + " val cb = core.callback0(| | captures(share x) nothrow => { return head(x.r); }); return cb.call(); }\n",
	"called_in_place": "pub fn main() nothrow -> Int { " + _LOCALS + " return core.callback0(| | captures(share x) nothrow => { return head(x.r); }).call(); }\n",
	"immediate_lambda": "pub fn main() nothrow -> Int { " + _LOCALS + " return (| | captures(share x) nothrow => { return head(x.r); })(); }\n",
	"non_keeping_parameter": "pub fn main() nothrow -> Int { " + _LOCALS + " return run(core.callback0(| | captures(share x) nothrow => { return head(x.r); })); }\n",
	# A router stores callbacks that take a `&Request`; it stores no reference.
	"router_returned": "fn make() nothrow -> core.Callback0<Int> {" + _ROUTER + "	return core.callback0(| | " + _ROUTE + ");\n}" + _MAIN,
	"router_spawned": "fn make() nothrow -> conc.VirtualThread<Int> {" + _ROUTER + "	return conc.spawn(| | " + _ROUTE + ");\n}" + _MAIN_JOIN,
	"function_value_taking_a_reference_returned": """
fn first(a: &Array<Int>) nothrow -> Int { return a[0]; }
fn make() nothrow -> core.Callback0<Int> {
	val f: Fn(&Array<Int>) nothrow -> Int = first;
	val x = core.arc(f);
	return core.callback0(| | captures(share x) nothrow => { val b = [42]; val g = *x.get(); return g(&b); });
}
""" + _MAIN,
	# The binding is a reference to an `Arc`; what the callback gets is an owner of its own.
	"arc_behind_a_borrowed_outer_capture": """
fn make() nothrow -> core.Callback0<Int> {
	val x = core.arc(42);
	return (| | captures(&x) nothrow => { val y = x.clone(); val cb: core.Callback0<Int> = core.callback0(| | captures(share y) nothrow => { return *y.get(); }); return move cb; })();
}
""" + _MAIN,
}


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_sound_share_captures_compile_and_run(tmp_path: Path, name: str) -> None:
	_assert_runs_42(_build(tmp_path, _PRELUDE + _ACCEPTED[name]))


# ── Across a package boundary ──────────────────────────────────────

_LIB = """\
module klib;
import std.core as core;
export { keep };
pub fn keep<T>(v: T) nothrow -> core.Callback0<Int> { val x = core.arc(move v); return core.callback0(| | captures(share x) nothrow => { val y = &x; return 42; }); }
"""

_APP = "module main;\nimport klib as klib;\n" + _TYPES


def _build_consumer(tmp_path: Path, stdlib_package: "StdlibPackage", body: str) -> tuple[int, list[dict], Path]:
	empty = tmp_path / "_empty_stdlib"
	empty.mkdir()
	std = [
		"--stdlib-root", str(empty), "--target-word-bits", "64",
		"--package-root", str(stdlib_package.pkg_root), "--dep", f"std@{stdlib_package.version}",
		"--trust-store", str(stdlib_package.trust_path), "--dev-core-trust-store", str(stdlib_package.trust_path),
	]
	lib = tmp_path / "lib" / "klib.drift"
	lib.parent.mkdir()
	lib.write_text(_LIB, encoding="utf-8")
	pkg = tmp_path / "pkgs" / "klib.dmp"
	pkg.parent.mkdir()
	rc, diags = _driftc(["--dev", "-M", str(lib.parent), str(lib), *std, "--emit-package", str(pkg), "--package-id", "klib", "--package-version", "0.1.0", "--package-target", "drift-dev"])
	assert rc == 0, diags
	return _build(tmp_path, _APP + body, *std, "--package-root", str(pkg.parent), "--dep", "klib@0.1.0", "--allow-unsigned-from", str(pkg.parent))


def test_template_from_a_package_is_checked_in_the_consumer(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	"""The error is in the package's source; the note is at the consumer's call."""
	built = _build_consumer(tmp_path, stdlib_package, "pub fn main() nothrow -> Int { " + _LOCALS + " val cb = klib.keep(move x); return cb.call(); }\n")
	_assert_rejected(built, _LIB, at="share x)", notes=1)
	assert [Path(d["file"]).name for d in built[1]] == ["klib.drift", "main.drift"], built[1]


def test_owned_instance_of_a_package_template_runs(stdlib_package: "StdlibPackage", tmp_path: Path) -> None:
	_assert_runs_42(_build_consumer(tmp_path, stdlib_package, "pub fn main() nothrow -> Int { val cb = klib.keep(Owned(a = core.arc(1), r = Optional::Some(1))); return cb.call(); }\n"))
