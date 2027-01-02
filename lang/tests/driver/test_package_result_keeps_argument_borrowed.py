# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""What the result of a package function borrows (spec 3.10) is known in the program that uses the package.

The bodies of the package decide, and the program does not type-check those of generic functions: the package says what a
call borrows (`origin_summaries`).  That includes that a result was reached through a `&mut` inside the argument, which
keeps the argument itself borrowed (the mark `M`, payload version 7).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from lang.tests.driver.test_package_interface_implementations import _assert_runs, _build_package, _dep_args, _errors_of_a_check

_LIBRARY = """\
module acme.lib;

export { Window, View, element, second, view };

pub struct View<T> { pub r: &T }
pub struct Window<T> { pub m: &mut Array<T>, pub first: &T }
implement<T> Window<T> {
	pub fn cur(self: &Window<T>) nothrow -> &T { return &self.m[0]; }
	pub fn opt_mut(self: &mut Window<T>) nothrow -> Optional<&mut T> { return Optional::Some(&mut self.m[0]); }
	pub fn kept(self: &Window<T>) nothrow -> &T { return self.first; }
	pub fn clear(self: &mut Window<T>) nothrow -> Int { self.m.clear(); return 0; }
}
pub fn element<T>(xs: &Array<T>) nothrow -> &T { return &xs[0]; }
pub fn second<T>(a: &T, b: &T) nothrow -> &T { return b; }
pub fn view<T>(xs: &Array<T>) nothrow -> View<T> { return View(r = &xs[0]); }
"""

_PRELUDE = "module main;\nimport acme.lib as lib;\nfn opt(o: Optional<&mut Int>) nothrow -> Int { match o { Some(x) => { return *x; }, None => { return 0; } } }\n"
_WINDOW = "val f = 7; var xs = [42, 2]; var w = lib.Window<type Int>(m = &mut xs, first = &f); "
_MUT = "cannot take mutable borrow while borrow active on '{}'"

# name: (body with `@` where the error is, message)
_REJECTED: dict[str, tuple[str, str]] = {
	"argument": ("var xs = [42]; val r = lib.element(xs); @xs.clear(); return *r;", _MUT.format("xs")),
	"result_that_holds_a_reference": ("var xs = [42]; val v = lib.view(xs); @xs.clear(); return *v.r;", _MUT.format("xs")),
	"reached_through_a_mut_field": (_WINDOW + "val r = w.cur(); w.clear@(); return *r;", _MUT.format("w")),
	"mut_reached_through_a_mut_field": (_WINDOW + "val r = w.opt_mut(); w.clear@(); return opt(move r);", _MUT.format("w")),
}
_VALID = {
	"first_used": ("var xs = [42]; val n = *lib.element(xs); xs.clear(); return n;", 42),
	"other_argument": ("var a = 1; val b = 42; val r = lib.second(a, b); a = 2; return *r;", 42),
	"copied_out": (_WINDOW + "val r = w.kept(); val z = w.clear(); return *r;", 7),
	"used_before": (_WINDOW + "val m = *w.cur(); val n = m + opt(w.opt_mut()); val z = w.clear(); return n;", 84),
}


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> Path:
	tmp_path = tmp_path_factory.mktemp("lib")
	_build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY)
	return tmp_path / "pkgs"


def test_a_change_of_the_argument_while_the_result_is_used_is_rejected(tmp_path: Path, library: Path) -> None:
	lines = _PRELUDE.splitlines()
	want = []
	for name, (body, message) in _REJECTED.items():
		head, tail = f"fn {name}() nothrow -> Int {{ {body} }}".split("@")
		lines.append(head + tail)
		want.append((message, len(lines), len(head) + 1))
	errors = _errors_of_a_check(tmp_path, "\n".join([*lines, "pub fn main() nothrow -> Int { return 0; }", ""]), _dep_args(library, "acme.lib"))
	assert [(d["message"], d["line"], d["column"]) for d in errors] == want


def test_an_argument_that_the_result_does_not_borrow_is_free(tmp_path: Path, library: Path) -> None:
	functions = [f"fn {name}() nothrow -> Int {{ {body} }}" for name, (body, _result) in _VALID.items()]
	wrong = " + ".join(f"({name}() == {result} ? 0 : 1)" for name, (_body, result) in _VALID.items())
	_assert_runs(tmp_path, _PRELUDE + "\n".join([*functions, f"pub fn main() nothrow -> Int {{ return 42 + {wrong}; }}", ""]), _dep_args(library, "acme.lib"), 42)
