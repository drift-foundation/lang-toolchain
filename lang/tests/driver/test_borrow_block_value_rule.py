# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The borrow checker's own rule for the value of a block (`E_BORROW_OUTLIVES_BLOCK`).

The origin analysis (`lang/driftc/stage1/ref_origins.py`) runs first and reports these programs with its block rule, so
through the driver the borrow checker's rule is not reached for them. It is kept: it judges the loans of a direct
borrow, which is a second, independent look at the same value. These tests take the origin analysis out of the way and
pin what the borrow checker then says by itself. Its rule covers the value of a `catch` arm and of an `unsafe`
expression; the value of a `match` arm is judged by the origin analysis only.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from lang.driftc import driftc
from lang.driftc.parser import stdlib_root

_PRELUDE = """\
module main;

pub struct Handle { pub tag: Int }
pub error Failed { note: String }
fn boomo(b: Bool) -> Optional<&Error> { if b { throw Failed(note = "x"); } return Optional<&Error>::None(); }
fn boomh(h: &Handle, b: Bool) -> &Handle { if b { throw Failed(note = "x"); } return h; }
fn usee(o: Optional<&Error>) nothrow -> Int { match o { Some(x) => { return 42; }, None => { return 1; } } }
"""

_BORROWS = "the value of this block borrows '{name}', which is dropped at the end of the block [E_BORROW_OUTLIVES_BLOCK]"

# (body, the local the value of the block borrows)
_REJECTED: dict[str, tuple[str, str]] = {
	"binder_of_a_catch_arm": ("""
pub fn main() nothrow -> Int { val g = try boomo(true) catch e { Optional::Some(&e) }; return usee(g); }
""", "e"),
	"local_of_a_catch_arm": ("""
pub fn main() nothrow -> Int { val a = Handle(tag = 1); val g = try boomh(a, true) catch { val b = Handle(tag = 42); &b }; return g.tag; }
""", "b"),
	"local_of_an_unsafe_expression": ("""
pub fn main() nothrow -> Int { val g = unsafe { val b = Handle(tag = 42); &b }; return g.tag; }
""", "b"),
}

_VALID = """
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val g = try boomh(a, true) catch e { &a }; val u = unsafe { val k = 1; &a }; return g.tag + u.tag - 42; }
"""


def _check_without_the_origin_analysis(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, body: str) -> tuple[int, list[str]]:
	# The analysis still runs: the borrow checker needs what it found out (`borrow_facts_out`). Only its errors are dropped.
	analyze = driftc.analyze_ref_origins

	def without_errors(*args: object, **kwargs: object) -> list:
		analyze(*args, **kwargs)
		return []

	monkeypatch.setattr(driftc, "analyze_ref_origins", without_errors)
	src = tmp_path / "main.drift"
	src.write_text(_PRELUDE + body, encoding="utf-8")
	rc = driftc.main(["--stdlib-root", str(stdlib_root()), "--allow-unsafe", str(src), "--test-build-only"])
	return rc, [line for line in capsys.readouterr().err.splitlines() if " error: " in line]


@pytest.mark.parametrize("name", sorted(_REJECTED))
def test_borrow_checker_rejects_a_block_value_that_borrows_a_local_of_the_block(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, name: str) -> None:
	body, local = _REJECTED[name]
	rc, errors = _check_without_the_origin_analysis(tmp_path, capsys, monkeypatch, body)
	assert rc != 0, "program was accepted"
	assert len(errors) == 1 and errors[0].endswith(_BORROWS.format(name=local)), errors


def test_borrow_checker_accepts_a_block_value_that_borrows_a_local_outside_the_block(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
	rc, errors = _check_without_the_origin_analysis(tmp_path, capsys, monkeypatch, _VALID)
	assert rc == 0 and errors == [], errors
