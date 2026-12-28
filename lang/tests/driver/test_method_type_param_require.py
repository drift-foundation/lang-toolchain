# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
A type parameter cannot stand on the trait side of a `require` clause.

`require T is I`, with `I` a type parameter of the enclosing declaration, used to
be accepted and proved at the call site against the interface the caller passed
for `I`.  `require` names traits only (spec §5.6, §6.7), a type argument is never
a trait, and interfaces are not valid there, so no instantiation can satisfy such
a clause: it is rejected where it is written, for a method, a free function, a
struct, a trait and an `implement` header alike.

A type parameter used as an ARGUMENT of a trait (`F is core.Fn1<A, R>`) is
unaffected; `test_type_param_as_trait_argument_still_substituted` pins it for a
free function.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from lang.driftc.driftc import main as driftc_main
from lang.driftc.parser import stdlib_root


def _run_driftc_json(tmp_path: Path, source: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, list[dict]]:
	mod_root = tmp_path / "mods"
	main_src = mod_root / "main" / "main.drift"
	main_src.parent.mkdir(parents=True)
	main_src.write_text(source, encoding="utf-8")
	root = stdlib_root()
	args = ["-M", str(mod_root), str(main_src), "--dev", "--json"]
	if root:
		args += ["--stdlib-root", str(root)]
	rc = driftc_main(args)
	out = capsys.readouterr().out
	payload = json.loads(out) if out.strip() else {}
	return rc, [d for d in payload.get("diagnostics", []) if d.get("severity") == "error"]


# `Thing` implements `Face`, and every declaration is used with an argument that
# used to satisfy its clause.
_TYPE_PARAM_ON_TRAIT_SIDE = """
module main;

pub interface Face {
	fn value(self: &Self) nothrow -> Int;
}

pub struct Thing {
	pub n: Int
}

implement Face for Thing {
	pub fn value(self: &Thing) nothrow -> Int {
		return self.n;
	}
}

pub struct Holder<T> {
	pub v: T
}

implement<T> Holder<T> {
	pub fn check<I>(self: &Holder<T>) nothrow -> Int
		require T is I // reject
	{
		return 1;
	}
}

fn check<T, I>(x: T) nothrow -> Int
	require T is I // reject
{
	val _ = x;
	return 1;
}

pub struct Pair<T, I>
	require T is I // reject
{
	pub v: T
}

pub trait Convert<I>
	require Self is I // reject
{
	fn convert(self: &Self) nothrow -> Int;
}

pub struct Wrapper<T, I> {
	pub v: T
}

implement<T, I> Wrapper<T, I>
	require T is I // reject
{
	pub fn get(self: &Wrapper<T, I>) nothrow -> Int {
		return 1;
	}
}

pub fn main() nothrow -> Int {
	val h = Holder<type Thing>(v = Thing(n = 7));
	val p = Pair<type Thing, Face>(v = Thing(n = 7));
	return h.check<type Face>() + check<type Thing, Face>(Thing(n = 7));
}
""".lstrip()


def test_type_param_on_trait_side_of_require_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	rc, errors = _run_driftc_json(tmp_path, _TYPE_PARAM_ON_TRAIT_SIDE, capsys)
	assert rc != 0
	expected = [n for n, line in enumerate(_TYPE_PARAM_ON_TRAIT_SIDE.splitlines(), 1) if line.endswith("// reject")]
	assert len(expected) == 5
	assert sorted((e["line"], e["code"]) for e in errors) == [(line, "E-REQUIRE-NOT-A-TRAIT") for line in expected], errors
	for err in errors:
		assert " is I`: 'I' is a type parameter. `require` takes traits; " in err["message"], err


_TYPE_PARAM_AS_TRAIT_ARGUMENT = """
module main;

import std.core as core;

fn apply<F, A, R>(var f: F, a: A) nothrow -> R require F is core.Fn1<A, R> {
	return f.call(move a);
}

fn inc(x: Int) nothrow -> Int {
	return x + 1;
}

pub fn main() nothrow -> Int {
	return apply<type Fn(Int) nothrow -> Int, Int, Int>(inc, 41);
}
""".lstrip()


def test_type_param_as_trait_argument_still_substituted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	rc, errors = _run_driftc_json(tmp_path, _TYPE_PARAM_AS_TRAIT_ARGUMENT, capsys)
	assert rc == 0 and not errors, errors
