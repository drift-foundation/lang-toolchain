# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A type that implements `Destructible` is never implicitly copied (spec §1.3, §4.2, §5.11).

A struct or variant whose fields are all scalars / `String` used to be copied by a bare read even though it has a
destructor: ConstShare synthesis derived `ConstShare` from the fields alone, and the checker then wrapped the read in
an implicit `const_share()`.  One value was constructed and `destroy` ran twice (a file descriptor closed twice).
The structural Copy walk had the same hole for a Destructible variant held in a struct field.

The negatives share one compile; each site is one line, matched by its diagnostic's line.  The compile-and-run
companion checks the accepted forms destroy exactly once and that types without a destructor still duplicate.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main

ROOT = Path(__file__).resolve().parents[3]

_PRE = """module main;
import std.core as core;
import std.core.shareable as shareable;

pub struct Res { pub n: Int }
implement core.Destructible for Res { pub fn destroy(self: Res) nothrow -> Void { } }

pub struct Named { pub s: String, pub n: Int }
implement core.Destructible for Named { pub fn destroy(self: Named) nothrow -> Void { } }

pub variant Slot { Open(fd: Int), Closed }
implement core.Destructible for Slot { pub fn destroy(self: Slot) nothrow -> Void { } }

pub struct Gen<T> require T is shareable.ConstShare { pub v: T }
implement<T> core.Destructible for Gen<T> require T is shareable.ConstShare { pub fn destroy(self: Gen<T>) nothrow -> Void { } }

pub struct Holder { pub r: Res }
pub struct SlotHolder { pub slot: Slot }
pub variant Maybe { Has(r: Res), Nothing }

fn use_res(r: Res) nothrow -> Int { return r.n; }
fn assert_cs<T>() nothrow -> Void require T is shareable.ConstShare { }
"""


def _not_copy(name: str, ty: str) -> str:
	return f"cannot copy '{name}': type '{ty}' is not Copy (use move {name})"


# site -> (one-line function, expected message text)
_REJECTED: dict[str, tuple[str, str]] = {
	"let_int_field": ("fn t1() nothrow -> Int { val h = Res(n = 1); val a = h; return a.n; }", _not_copy("h", "Res")),
	"let_string_field": ("fn t2() nothrow -> Int { val h = Named(s = \"x\", n = 1); val a = h; return a.n; }", _not_copy("h", "Named")),
	"assignment": ("fn t3() nothrow -> Int { val h = Res(n = 1); var a = Res(n = 2); a = h; return a.n; }", _not_copy("h", "Res")),
	"call_argument": ("fn t4() nothrow -> Int { val h = Res(n = 1); return use_res(h); }", _not_copy("h", "Res")),
	"return_local": ("fn t5() nothrow -> Res { val h = Res(n = 1); return h; }", _not_copy("h", "Res")),
	"return_parameter": ("fn t6(h: Res) nothrow -> Res { return h; }", _not_copy("h", "Res")),
	"struct_field_init": ("fn t7() nothrow -> Int { val h = Res(n = 1); val w = Holder(r = h); return w.r.n; }", _not_copy("h", "Res")),
	"variant_payload": ("fn t8() nothrow -> Int { val h = Res(n = 1); val m = Maybe::Has(h); return 0; }", _not_copy("h", "Res")),
	"ternary_branch": ("fn t11(b: Bool) nothrow -> Int { val h = Res(n = 1); val a = b ? h : Res(n = 2); return a.n; }", _not_copy("h", "Res")),
	"match_arm_binder": ("fn t12(var o: Optional<Res>) nothrow -> Int { match move o { Some(r) => { val a = r; return a.n; }, None => { return 0; } } }", _not_copy("r", "Res")),
	"through_reference": ("fn t13(w: &Holder) nothrow -> Int { val a = w.r; return a.n; }", "cannot copy value of type 'Res'"),
	"reference_into_owned_let": ("fn t9(r: &Res) nothrow -> Int { val a: Res = r; return a.n; }", "cannot copy value of type 'Res'"),
	"reference_into_owned_return": ("fn t10(r: &Res) nothrow -> Res { return r; }", "cannot copy value of type 'Res'"),
	"struct_containing_it": ("fn t14() nothrow -> Int { val w = Holder(r = Res(n = 1)); val a = w; return a.r.n; }", _not_copy("w", "Holder")),
	"variant_containing_it": ("fn t15() nothrow -> Int { val m = Maybe::Has(Res(n = 1)); val a = m; return 0; }", _not_copy("m", "Maybe")),
	"destructible_variant": ("fn t16() nothrow -> Int { val v = Slot::Open(1); val a = v; return 0; }", _not_copy("v", "Slot")),
	"struct_containing_destructible_variant": ("fn t17() nothrow -> Int { val w = SlotHolder(slot = Slot::Open(1)); val a = w; return 0; }", _not_copy("w", "SlotHolder")),
	"generic_struct": ("fn t18() nothrow -> Int { val g = Gen<type String>(v = \"x\"); val a = g; return 0; }", _not_copy("g", "Gen<String>")),
	"const_share_requirement": ("fn t19() nothrow -> Int { assert_cs<type Res>(); return 0; }", "ConstShare"),
	"const_share_requirement_variant": ("fn t20() nothrow -> Int { assert_cs<type Slot>(); return 0; }", "ConstShare"),
}


def _errors(tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str) -> tuple[int, list[dict]]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	capsys.readouterr()
	rc = driftc_main(["--stdlib-root", str(ROOT / "stdlib"), "--test-build-only", str(src), "--json"])
	out = capsys.readouterr().out
	payload = json.loads(out) if out.strip() else {}
	return rc, [d for d in payload.get("diagnostics", []) if d.get("severity") == "error"]


def test_bare_read_of_a_destructible_value_is_rejected_at_every_site(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	lines = _PRE.splitlines()
	site_by_line: dict[int, str] = {}
	for site, (code, _msg) in _REJECTED.items():
		lines.append(code)
		site_by_line[len(lines)] = site
	lines.append("pub fn main() nothrow -> Int { return 0; }")
	rc, errs = _errors(tmp_path, capsys, "\n".join(lines) + "\n")
	assert rc != 0, "every site copies a Destructible value; the program must be rejected"
	by_site: dict[str, list[str]] = {site: [] for site in _REJECTED}
	stray: list[dict] = []
	for err in errs:
		site = site_by_line.get(err.get("line"))
		if site is None:
			stray.append(err)
		else:
			by_site[site].append(err.get("message", ""))
	wrong = {site: by_site[site] for site, (_code, msg) in _REJECTED.items() if not any(msg in m for m in by_site[site])}
	assert not wrong, f"sites without the expected diagnostic (site -> messages): {wrong}"
	assert not stray, f"errors outside the sites: {stray}"


# Not in the shared compile: before the fix the literal aborted the compiler (no `const_share()` wrap for array
# literals), and the element read is diagnosed by a later phase that an earlier type error hides.
@pytest.mark.parametrize("main_body, expected", [
	pytest.param("val h = Res(n = 1); val xs = [h]; return xs.len;", _not_copy("h", "Res"), id="array_literal"),
	pytest.param("var xs: Array<Res> = []; xs.push(Res(n = 1)); val a = xs[0]; return a.n;", "cannot copy value of type 'Res'", id="array_element"),
])
def test_destructible_value_read_through_an_array_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str], main_body: str, expected: str) -> None:
	rc, errs = _errors(tmp_path, capsys, _PRE + f"pub fn main() nothrow -> Int {{ {main_body} }}\n")
	assert rc != 0
	assert any(expected in e.get("message", "") for e in errs), errs


def test_moved_and_borrowed_destructible_values_are_destroyed_exactly_once(tmp_path: Path) -> None:
	"""Compile-and-run companion over the e2e fixture, so the accepted forms are proven to lower and execute."""
	case = ROOT / "lang" / "tests" / "codegen" / "e2e" / "destructible_scalar_fields_destroyed_once"
	expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
	out_bin = tmp_path / "bin"
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(case / "main.drift"), "--entry", "main::main", "-o", str(out_bin)],
		cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=sanitizer_timeout(300),
	)
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:1500]}\nstderr:\n{cp.stderr[:1500]}"
	run = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert (run.returncode, run.stdout) == (expected["exit_code"], expected["stdout"]), run.stderr
