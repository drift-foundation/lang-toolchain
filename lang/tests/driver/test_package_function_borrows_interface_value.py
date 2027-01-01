# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An interface value that holds a reference is lent or given to a function of a package (spec 6.9).

Such a value is non-escaping: "it may be used where it is made or passed to a parameter that does not keep it, but not
returned or stored". Whether a parameter keeps it is read from the body of the function. A generic function of a
package has no typed body in the program that uses it, and every parameter of one was taken to keep its argument, so
valid programs were rejected. The body is type-checked for the question now
(`lang/driftc/stage1/shared_storage.py`, `ProgramView.package_body`).

Every valid program is compiled, linked and run; it ends with 42. The programs that hand the value to a package function
that does keep it stay rejected.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from lang.tests.driver.test_package_interface_implementations import _assert_runs, _build_package, _compile, _dep_args, _errors_of_a_check
from lang.tests.driver.test_ref_containing_escape import _position_of

_LIBRARY = """\
module acme.lib;
import std.core as core;
import std.mem as mem;
import std.concurrent as conc;

export { Handle, Sink, Shelf, Box, Idle, idle, shelf, read, read_shared, read_owned, read_moved, read_far, read_in_a_lambda, read_plain, keep, keep_far, keep_plain, keep_in_a_lambda, keep_in_a_plain_lambda, take_out, hand_back, send, own_value };

pub struct Handle { pub tag: Int }
pub interface Sink { fn put(self: &mut Self, h: &Handle) nothrow -> Void; fn tag(self: &Self) nothrow -> Int; }
pub struct Idle { pub n: Int }
implement Sink for Idle { pub fn put(self: &mut Idle, h: &Handle) nothrow -> Void { } pub fn tag(self: &Idle) nothrow -> Int { return self.n; } }
pub fn idle() nothrow -> Sink { val i = Idle(n = 1); val s: Sink = move i; return move s; }
struct Peek { h: &Handle }
implement Sink for Peek { pub fn put(self: &mut Peek, h: &Handle) nothrow -> Void { } pub fn tag(self: &Peek) nothrow -> Int { return self.h.tag; } }

pub struct Shelf { pub s: Sink, pub f: core.Callback0<Int> }
pub fn shelf() nothrow -> Shelf { return Shelf(s = idle(), f = core.callback0(| | => 1)); }

fn private_tag(s: &mut Sink) nothrow -> Int { return s.tag(); }
fn private_keep(b: &mut Shelf, var s: Sink) nothrow -> Void { b.s = move s; }

pub fn read<T>(s: &mut Sink, x: T) nothrow -> Int { return s.tag(); }
pub fn read_shared<T>(s: &Sink, x: T) nothrow -> Int { return s.tag(); }
pub fn read_owned<T>(s: Sink, x: T) nothrow -> Int { return s.tag(); }
pub fn read_moved<T>(var s: Sink, x: T) nothrow -> Int { val t = move s; return t.tag(); }
pub fn read_far<T>(s: &mut Sink, x: T) nothrow -> Int { return private_tag(s) + read<type T>(s, move x) - s.tag(); }
pub fn read_in_a_lambda<T>(s: &mut Sink, x: T) nothrow -> Int { return (| | nothrow => { return s.tag(); })(); }
pub fn read_plain(s: &mut Sink) nothrow -> Int { return read<type Int>(s, 0); }
pub struct Box<T> { pub v: T }
implement<T> Box<T> { pub fn show(self: &Box<T>, s: &mut Sink) nothrow -> Int { return s.tag(); } pub fn store(self: &Box<T>, b: &mut Shelf, var s: Sink) nothrow -> Void { b.s = move s; } }
pub fn own_value<T>(h: &Handle, x: T) nothrow -> Int { val p = Peek(h = h); var s: Sink = move p; return read<type T>(s, move x); }

pub fn keep<T>(b: &mut Shelf, var s: Sink, x: T) nothrow -> Void { b.s = move s; }
pub fn keep_far<T>(b: &mut Shelf, var s: Sink, x: T) nothrow -> Void { val t = move s; private_keep(b, move t); }
pub fn keep_plain(b: &mut Shelf, var s: Sink) nothrow -> Void { keep<type Int>(b, move s, 0); }
pub fn keep_in_a_lambda<T>(b: &mut Shelf, s: Sink, x: T) nothrow -> Void { b.f = core.callback0(| | => { return s.tag(); }); }
pub fn keep_in_a_plain_lambda(b: &mut Shelf, s: Sink) nothrow -> Void { b.f = core.callback0(| | => { return s.tag(); }); }
pub fn take_out<T>(s: &mut Sink, x: T) nothrow -> Sink { return mem.replace(s, idle()); }
pub fn hand_back<T>(var s: Sink, x: T) nothrow -> Sink { return move s; }
pub fn send<T>(tx: &conc.Sender<Sink>, var s: Sink, x: T) nothrow -> Void { val _ = tx.send(move s); }
"""

_PRELUDE = """\
module main;
import acme.lib as lib;

struct Keeper { h: &lib.Handle }
implement lib.Sink for Keeper { pub fn put(self: &mut Keeper, h: &lib.Handle) nothrow -> Void { self.h = h; } pub fn tag(self: &Keeper) nothrow -> Int { return self.h.tag; } }
// As the argument of a generic function: a type with a field `&T` is refused there by another rule.
struct Loose { h: Optional<&lib.Handle> }
implement lib.Sink for Loose { pub fn put(self: &mut Loose, h: &lib.Handle) nothrow -> Void { } pub fn tag(self: &Loose) nothrow -> Int { match self.h { Some(h) => { return h.tag; }, None => { return 1; } } } }
"""

_MADE = "val h = lib.Handle(tag = 42);\n\tval k = Keeper(h = &h);\n\tvar s: lib.Sink = move k;\n\t"


def _in_main(body: str) -> str:
	return "pub fn main() nothrow -> Int {\n\t" + _MADE + body + "\n}\n"


_VALID: dict[str, str] = {
	"lent": _in_main("return lib.read<type Int>(s, 0);"),
	"lent_shared": _in_main("return lib.read_shared<type Int>(s, 0);"),
	"given": _in_main("return lib.read_owned<type Int>(move s, 0);"),
	"given_and_moved_to_a_local": _in_main("return lib.read_moved<type Int>(move s, 0);"),
	"lent_through_private_and_generic_functions": _in_main("return lib.read_far<type Int>(s, 0);"),
	"used_in_a_lambda": _in_main("return lib.read_in_a_lambda<type Int>(s, 0);"),
	"lent_to_a_function_that_is_not_generic": _in_main("return lib.read_plain(s);"),
	"lent_to_a_method_of_a_generic_type": _in_main("val b = lib.Box<type Int>(v = 0); return b.show(s);"),
	"concrete_value_lent": "pub fn main() nothrow -> Int { val h = lib.Handle(tag = 42); var k = Keeper(h = &h); return lib.read<type Int>(&mut k, 0); }\n",
	"made_in_the_package": "pub fn main() nothrow -> Int { val h = lib.Handle(tag = 42); return lib.own_value<type Int>(h, 0); }\n",
}
# The conversion is judged in the instance: only `T` holds the reference.
_RUN = "fn run<T>(var k: T) nothrow -> Int { var s: lib.Sink = move k; return CALL; }\npub fn main() nothrow -> Int { val h = lib.Handle(tag = 42); return run(Loose(h = Optional::Some(&h))); }\n"
_VALID["made_in_a_generic_function"] = _RUN.replace("CALL", "lib.read<type Int>(s, 0)")
_VALID["made_in_a_generic_function_and_lent_through_another"] = "fn hold(s: &mut lib.Sink) nothrow -> Int { return lib.read<type Int>(s, 0); }\n" + _RUN.replace("CALL", "hold(s)")

# Uses of `s` that follow `var b = lib.shelf();` in `main`.
_KEPT: dict[str, str] = {
	"stored": "lib.keep<type Int>(b, move s, 0);",
	"stored_by_a_private_function": "lib.keep_far<type Int>(b, move s, 0);",
	"stored_by_a_function_that_is_not_generic": "lib.keep_plain(b, move s);",
	"stored_by_a_method_of_a_generic_type": "val x = lib.Box<type Int>(v = 0); x.store(b, move s);",
	"captured_by_a_stored_callback": "lib.keep_in_a_lambda<type Int>(b, move s, 0);",
	"captured_by_a_stored_callback_of_a_function_that_is_not_generic": "lib.keep_in_a_plain_lambda(b, move s);",
	"taken_out_through_a_mutable_reference": "b.s = lib.take_out<type Int>(s, 0);",
	"handed_back": "b.s = lib.hand_back<type Int>(move s, 0);",
	"sent_through_a_channel": "var halves = conc.channel<type lib.Sink>(); val tx = halves.take_sender(); lib.send<type Int>(tx, move s, 0);",
}
_ESCAPES = "interface value 'Sink' made from 'Keeper' leaves the scope it is made in, and the value holds a reference: Keeper -> field 'h' -> &Handle. It may be used where it is made or passed to a parameter that does not keep it, but not returned or stored. Let the value own its data instead"


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> Path:
	tmp_path = tmp_path_factory.mktemp("lib")
	_build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY)
	return tmp_path / "pkgs"


@pytest.mark.parametrize("name", sorted(_VALID))
def test_package_function_that_does_not_keep_the_value_takes_it(tmp_path: Path, library: Path, name: str) -> None:
	_assert_runs(tmp_path, _PRELUDE + _VALID[name], _dep_args(library, "acme.lib"), 42)


@pytest.mark.parametrize("name", sorted(_KEPT))
def test_package_function_that_keeps_the_value_is_rejected(tmp_path: Path, library: Path, name: str) -> None:
	"""`h` outlives everything here, so the rule about scopes (`ref_origins.py`) has nothing to report. The type of what is
	stored does not show the reference, so the value may not be stored at all."""
	source = _PRELUDE.replace("as lib;\n", "as lib;\nimport std.concurrent as conc;\n") + "pub fn main() nothrow -> Int {\n\t" + _MADE + "var b = lib.shelf(); " + _KEPT[name] + "\n\treturn b.s.tag();\n}\n"
	errors = _errors_of_a_check(tmp_path, source, _dep_args(library, "acme.lib"))
	assert [(d["message"], d["code"], (d["line"], d["column"])) for d in errors] == [(_ESCAPES, "E_SHARED_HOLDS_REFERENCE", _position_of(source, "move k;\n\tvar b"))]


def test_package_function_that_keeps_a_value_made_in_a_generic_function_is_rejected_by_a_compile(tmp_path: Path, library: Path) -> None:
	"""The conversion is in an instance, and the package function is reached through a function that is not generic."""
	source = _PRELUDE + """\
fn stow(b: &mut lib.Shelf, var s: lib.Sink) nothrow -> Void { lib.keep<type Int>(b, move s, 0); }
fn put_away<T>(b: &mut lib.Shelf, var x: T) nothrow -> Void { val s: lib.Sink = move x; stow(b, move s); }
pub fn main() nothrow -> Int { val h = lib.Handle(tag = 42); var b = lib.shelf(); put_away(b, Loose(h = Optional::Some(&h))); return b.s.tag(); }
"""
	cp, out_bin = _compile(tmp_path, source, _dep_args(library, "acme.lib"))
	assert cp.returncode != 0 and not out_bin.exists()
	assert "interface value 'Sink' made from 'Loose' leaves the scope it is made in" in cp.stderr, cp.stderr[-1500:]


_USER = """\
module acme.user;
import acme.lib as lib;

export { through_a_generic_function, through_a_plain_function, for_any };

struct Keeper { h: &lib.Handle }
implement lib.Sink for Keeper { pub fn put(self: &mut Keeper, h: &lib.Handle) nothrow -> Void { self.h = h; } pub fn tag(self: &Keeper) nothrow -> Int { return self.h.tag; } }
pub fn through_a_generic_function(h: &lib.Handle) nothrow -> Int { val k = Keeper(h = h); var s: lib.Sink = move k; return lib.read<type Int>(s, 0); }
pub fn through_a_plain_function(h: &lib.Handle) nothrow -> Int { val k = Keeper(h = h); var s: lib.Sink = move k; return lib.read_plain(s); }
pub fn for_any<T>(h: &lib.Handle, x: T) nothrow -> Int { val k = Keeper(h = h); var s: lib.Sink = move k; return lib.read<type T>(s, move x); }
"""


def test_package_that_lends_such_a_value_to_another_package_is_built_and_used(tmp_path: Path) -> None:
	"""Building a package checks its functions a second time, on a path of its own."""
	pkgs = tmp_path / "pkgs"
	_build_package(tmp_path / "a", pkgs, "acme.lib", _LIBRARY)
	_build_package(tmp_path / "b", pkgs, "acme.user", _USER, *_dep_args(pkgs, "acme.lib"))
	_assert_runs(tmp_path, """\
module main;
import acme.lib as lib;
import acme.user as user;
pub fn main() nothrow -> Int { val h = lib.Handle(tag = 14); return user.through_a_generic_function(h) + user.through_a_plain_function(h) + user.for_any<type Int>(h, 0); }
""", _dep_args(pkgs, "acme.lib", "acme.user"), 42)
