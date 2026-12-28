# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""`implement` headers resolve a fully qualified trait name.

A trait written with its full module path (`implement std.core.Copy for P {}`,
no `import std.core`) names the same trait as the aliased spelling
(`import std.core as core; implement core.Copy for P {}`).  `std.core` only
re-exports `Copy`, `Share`, `Frozen` and `ConstShare` from submodules, so the
spelled path has to be resolved to the defining module.  When it was not, the
implementation was recorded for a trait that does not exist: accepted, no
diagnostic, no effect.

Accepted programs are compiled, linked and run; rejected ones must name the
header's problem.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

_ROOT = Path(__file__).resolve().parents[3]


def _driftc(args: list[str]) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--target-word-bits", "64", *args],
		cwd=str(_ROOT), capture_output=True, text=True, timeout=sanitizer_timeout(300),
		env={**os.environ, "PYTHONPATH": str(_ROOT)},
	)


def _compile_and_run(tmp_path: Path, sources: dict[str, str], *, extra_args: list[str] | None = None) -> subprocess.CompletedProcess[str]:
	paths = []
	for name, text in sources.items():
		path = tmp_path / name
		path.write_text(text, encoding="utf-8")
		paths.append(str(path))
	out_bin = tmp_path / "bin"
	cp = _driftc(["--dev", "--stdlib-root", str(_ROOT / "stdlib"), *(extra_args or []), *paths, "--entry", "main::main", "-o", str(out_bin)])
	assert cp.returncode == 0, f"full compile failed:\nstdout:\n{cp.stdout[:2000]}\nstderr:\n{cp.stderr[:2000]}"
	return subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=sanitizer_timeout(30))


def _compile_errors(tmp_path: Path, source: str) -> list[dict]:
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	cp = _driftc(["--stdlib-root", str(_ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(tmp_path / "bin"), "--json"])
	assert cp.returncode != 0, "program was accepted"
	assert cp.stdout.strip(), f"no JSON output:\n{cp.stderr[:2000]}"
	return [d for d in json.loads(cp.stdout)["diagnostics"] if d.get("severity") == "error"]


# `P` holds a String, so it is Copy only through its `implement`.  The explicit
# `copy a` is what proves that: with `std.core` imported, a bare `val b = a;` is
# also accepted for an undeclared `P`, through implicit ConstShare duplication.
@pytest.mark.parametrize("header", [
	pytest.param("import std.core as core;\nimplement core.Copy for P {}", id="imported-alias"),
	pytest.param("implement std.core.Copy for P {}", id="qualified-no-import"),
	pytest.param("import std.core as core;\nimplement std.core.Copy for P {}", id="qualified-with-import"),
])
def test_implement_copy_takes_effect(tmp_path: Path, header: str) -> None:
	module_header, _, impl = header.rpartition("\n")
	run = _compile_and_run(tmp_path, {"main.drift": f"""
module main;
{module_header}
struct P {{ x: Int, s: String }}
{impl}
pub fn main() nothrow -> Int {{
	val a = P(x = 7, s = "ab");
	val b = a;
	val c = copy a;
	return a.x + b.x + c.x + b.s.len + c.s.len;
}}
"""})
	assert run.returncode == 25, (run.returncode, run.stderr)


def test_other_core_traits_qualified_without_import(tmp_path: Path) -> None:
	"""`Share` (re-exported, like Copy), `Destructible` (declared in `std.core`)
	and a qualified `Copy` bound, all without `import std.core`."""
	run = _compile_and_run(tmp_path, {"main.drift": """
module main;
import std.console as console;

struct Data { x: Int, s: String }
implement std.core.Copy for Data {}

struct Owner { x: Int }
implement std.core.Share for Owner {
	pub fn share(self: &Owner) nothrow -> Owner { return Owner(x = self.x + 1); }
}
implement std.core.Destructible for Owner {
	pub fn destroy(var self: Owner) nothrow -> Void { console.println("destroyed"); }
}

fn dup<T>(t: &T) nothrow -> T require T is std.core.Copy { return *t; }

pub fn main() nothrow -> Int {
	val a = Data(x = 7, s = "ab");
	val b = dup(a);
	val o = Owner(x = 10);
	val p = share o;
	return a.x + b.x + o.x + p.x;
}
"""})
	assert run.returncode == 7 + 7 + 10 + 11, (run.returncode, run.stderr)
	assert run.stdout.splitlines() == ["destroyed", "destroyed"], run.stdout


_TRAITS_MODULE = """
module acme.traits;
export { Tag };
pub trait Tag { fn tag(self: &Self) nothrow -> Int; }
"""

_MERGE_MODULE = """
module acme.api;
export { acme.traits.* };
"""

_TAG_CONSUMER = """
module main;
use trait acme.api.Tag;
struct P { x: Int }
implement acme.api.Tag for P { pub fn tag(self: &P) nothrow -> Int { return self.x + 1; } }
fn tagged<T>(t: &T) nothrow -> Int require T is acme.api.Tag { return t.tag(); }
pub fn main() nothrow -> Int {
	val p = P(x = 20);
	return p.tag() + tagged(p);
}
"""


def test_user_merge_module_trait_qualified_without_import(tmp_path: Path) -> None:
	"""The rule is not specific to `std`: a trait reached through a user merge
	module resolves to the module that declares it."""
	run = _compile_and_run(tmp_path, {"traits.drift": _TRAITS_MODULE, "api.drift": _MERGE_MODULE, "main.drift": _TAG_CONSUMER})
	assert run.returncode == 42, (run.returncode, run.stderr)


def test_packaged_merge_module_trait_qualified_without_import(tmp_path: Path) -> None:
	"""Same program, with the trait and merge module loaded from a package."""
	from lang.tests.driver.pkg_test_helpers import publish_v1_pkg
	lib_dir = tmp_path / "lib"
	lib_dir.mkdir()
	src_files = []
	for name, text in (("traits.drift", _TRAITS_MODULE), ("api.drift", _MERGE_MODULE)):
		(lib_dir / name).write_text(text, encoding="utf-8")
		src_files.append(lib_dir / name)
	pkg_root = tmp_path / "pkg_root"
	trust_path = tmp_path / "trust.json"
	publish_v1_pkg(lib_dir=lib_dir, src_files=src_files, package_id="acme", package_version="1.0.0", namespace_glob="acme.*", dest_pkg_root=pkg_root, dest_trust_path=trust_path, stdlib_root_override=_ROOT / "stdlib")
	run = _compile_and_run(tmp_path, {"main.drift": _TAG_CONSUMER}, extra_args=["--package-root", str(pkg_root), "--dep", "acme@1.0.0", "--trust-store", str(trust_path)])
	assert run.returncode == 42, (run.returncode, run.stderr)


def test_unresolvable_qualified_header_is_rejected(tmp_path: Path) -> None:
	"""A qualified header that names nothing is an error at the header, never an
	implementation without effect.  `Send` / `Sync` are spec-defined but not
	provided by the standard library."""
	errs = _compile_errors(tmp_path, """
module main;
struct P { x: Int }
implement std.core.Send for P {}
implement std.core.Sync for P {}
implement std.nope.Copy for P {}
implement std.core.Copy for std.core.Missing {}
pub fn main() nothrow -> Int { return 0; }
""")
	got = {(d["line"], d["message"]) for d in errs}
	assert got == {
		(4, "module 'std.core' does not export trait 'Send'"),
		(5, "module 'std.core' does not export trait 'Sync'"),
		(6, "unknown module 'std.nope' in type reference 'std.nope.Copy'"),
		(7, "module 'std.core' does not export type 'Missing'"),
	}, errs


def test_sealed_traits_stay_sealed_when_qualified(tmp_path: Path) -> None:
	"""`Frozen` and `ConstShare` are compiler-derived; the `std.core` spelling
	must hit the same rejection as the aliased one."""
	errs = _compile_errors(tmp_path, """
module main;
struct P { x: Int }
implement std.core.Frozen for P {}
implement std.core.ConstShare for P {}
pub fn main() nothrow -> Int { return 0; }
""")
	assert {(d["line"], d.get("code")) for d in errs} == {(4, "E_FROZEN_USER_IMPL_REJECTED"), (5, "E_CONST_SHARE_USER_IMPL_REJECTED")}, errs
