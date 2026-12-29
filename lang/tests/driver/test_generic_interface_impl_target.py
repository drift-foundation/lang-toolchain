# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""An interface is implemented for concrete types only: `implement<T> I for
X<T>` is rejected at the header (E_GENERIC_INTERFACE_IMPL).

Before the rejection the header was accepted and the interface was marked
"some generic impl exists", which let ANY owned value convert to it; codegen
then had no vtable to emit and crashed, and a borrowed use reported that the
type "does not implement" the interface.

Also pinned here: the two diagnostics that misreported the same family of
programs (a type parameter offered as `&Interface`, and a reference
initializer / return named only as 'Ref')."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.core.types_core import TypeTable
from lang.driftc.impl_index import ImplMeta
from lang.driftc.packages.cert_claim_v1 import DepGraphEntry
from lang.driftc.parser import ast as parser_ast
from lang.driftc.parser import stdlib_root
from lang.driftc.type_checker import TypeChecker
from lang.tests.driver import pkg_test_helpers

ROOT = Path(__file__).resolve().parents[3]
CODE = "E_GENERIC_INTERFACE_IMPL"
ENV = {**os.environ, "PYTHONPATH": str(ROOT)}


def _driftc(tmp_path: Path, files: dict[str, str], *extra: str, link: bool = True, std: bool = False) -> tuple[subprocess.CompletedProcess, Path]:
	root = stdlib_root() if std else tmp_path / "empty_std"
	Path(root).mkdir(exist_ok=True)
	paths = []
	for name, text in files.items():
		p = tmp_path / name
		p.parent.mkdir(parents=True, exist_ok=True)
		p.write_text(text, encoding="utf-8")
		paths.append(str(p))
	out = tmp_path / "bin"
	cmd = [sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(root), *paths, "--entry", "main::main", *extra]
	if link:
		cmd += ["-o", str(out)]
	return subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), env=ENV, timeout=sanitizer_timeout(300)), out


def _errors(res: subprocess.CompletedProcess) -> list[dict]:
	assert res.stdout.strip(), res.stderr[-1500:]
	return [d for d in json.loads(res.stdout)["diagnostics"] if d["severity"] == "error"]


def _assert_only_header_error(tmp_path: Path, files: dict[str, str], *, line: int, file: str = "main.drift", link: bool = True, std: bool = False) -> dict:
	res, out = _driftc(tmp_path, files, "--json", link=link, std=std)
	assert res.returncode == 1, (res.stdout, res.stderr[-1500:])
	errs = _errors(res)
	assert [(e["code"], e["line"], e["column"]) for e in errs] == [(CODE, line, 1)], errs
	assert errs[0]["file"].endswith(file) and errs[0]["phase"] == "typecheck", errs
	assert "Traceback" not in res.stderr and not out.exists()
	return errs[0]


def _run(tmp_path: Path, files: dict[str, str], expect: int, *, std: bool = False) -> None:
	res, out = _driftc(tmp_path, files, std=std)
	assert res.returncode == 0, res.stderr[-1500:]
	ran = subprocess.run([str(out)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert ran.returncode == expect, (ran.returncode, ran.stderr[-500:])


# The header is on line 5.
_COMMON = """\
module main;
interface I { fn f(self: &Self) nothrow -> Int; }
struct X<T> { pub v: T }
fn take(i: &I) nothrow -> Int { return i.f(); }
implement<T> I for X<T> { pub fn f(self: &X<T>) nothrow -> Int { return 42; } }
interface A { fn own(self: &Self, i: I) nothrow -> Int; }
struct Y { pub n: Int }
implement A for Y { pub fn own(self: &Y, i: I) nothrow -> Int { return i.f(); } }
struct K { pub i: I }
fn make() nothrow -> X<Int> { return X<type Int>(v = 1); }
"""


@pytest.mark.parametrize("tail", [
	pytest.param("pub fn main() nothrow -> Int { return 0; }", id="unused"),
	pytest.param("pub fn main() nothrow -> Int { val x = make(); return x.f(); }", id="direct_call"),
	pytest.param("pub fn main() nothrow -> Int { val i: I = make(); return i.f(); }", id="owned_let"),
	pytest.param("fn up() nothrow -> I { return X<type Int>(v = 1); }\npub fn main() nothrow -> Int { val i = up(); return i.f(); }", id="owned_return"),
	pytest.param("pub fn main() nothrow -> Int { val y = Y(n = 1); val x = make(); return y.own(move x); }", id="owned_method_argument"),
	pytest.param("pub fn main() nothrow -> Int { val k = K(i = X<type Int>(v = 1)); return k.i.f(); }", id="owned_constructor_field"),
	pytest.param("pub fn main() nothrow -> Int { val x = make(); return take(&x); }", id="borrowed_argument"),
	pytest.param("pub fn main() nothrow -> Int { val x = make(); val r = &x; return take(r); }", id="borrowed_existing_reference"),
	pytest.param("pub fn main() nothrow -> Int { val x = make(); val i: &I = &x; return i.f(); }", id="borrowed_let"),
	pytest.param("pub fn main() nothrow -> Int { val i: I = 7; return i.f(); }", id="unrelated_type"),
])
def test_header_rejected_whatever_the_use(tmp_path: Path, tail: str) -> None:
	err = _assert_only_header_error(tmp_path, {"main.drift": _COMMON + tail + "\n"}, line=5)
	assert "'I'" in err["message"] and "concrete type" in err["message"] and "trait" in err["message"], err


# The header is on line 5 in every case.
_HEADERS = {
	"empty_interface": ("interface I {}", "implement<T> I for X<T> {}"),
	"blanket": ("interface I {}", "implement<T> I for T {}"),
	"two_parameters": ("interface I {}", "implement<T, U> I for P<T, U> {}"),
	"variant_target": ("interface I {}", "implement<T> I for V<T> {}"),
	"reference_target": ("interface I {}", "implement<T> I for &X<T> {}"),
	"unused_parameter": ("interface I {}", "implement<T> I for X<Int> {}"),
	"interface_argument": ("interface I<A> {}", "implement<T> I<T> for X<T> {}"),
	"interface_argument_concrete_target": ("interface I<A> {}", "implement<T> I<T> for X<Int> {}"),
	"fixed_interface_argument": ("interface I<A> {}", "implement<T> I<Int> for X<T> {}"),
	"missing_interface_argument": ("interface I<A> {}", "implement<T> I for X<T> {}"),
	"excess_interface_argument": ("interface I<A> {}", "implement<T> I<T, T> for X<T> {}"),
	"missing_method": ("interface I { fn f(self: &Self) nothrow -> Int; }", "implement<T> I for X<T> {}"),
	"constrained": ("interface I {} trait Tr { fn g(self: &Self) nothrow -> Int; }", "implement<T> I for X<T> require T is Tr {}"),
}


@pytest.mark.parametrize("name", list(_HEADERS))
def test_header_shapes_rejected(tmp_path: Path, name: str) -> None:
	iface, header = _HEADERS[name]
	src = f"module main;\n{iface}\nstruct X<T> {{ pub v: T }} struct P<T, U> {{ pub t: T, pub u: U }}\nvariant V<T> {{ One(v: T), Two }}\n{header}\npub fn main() nothrow -> Int {{ return 0; }}\n"
	_assert_only_header_error(tmp_path, {"main.drift": src}, line=5)


def test_check_only_build_rejects_the_header(tmp_path: Path) -> None:
	_assert_only_header_error(tmp_path, {"main.drift": _COMMON + "pub fn main() nothrow -> Int { return 0; }\n"}, line=5, link=False)


def test_text_diagnostic_and_string_instance(tmp_path: Path) -> None:
	src = _COMMON + 'pub fn main() nothrow -> Int { val d = X<type String>(v = "a"); val i: I = move d; return i.f(); }\n'
	res, out = _driftc(tmp_path, {"main.drift": src}, std=True)
	assert res.returncode == 1 and not out.exists()
	lines = [l for l in res.stderr.splitlines() if l.strip()]
	assert len(lines) == 1, res.stderr
	assert f"{tmp_path / 'main.drift'}:5:1: error: " in lines[0] and lines[0].endswith(f"[{CODE}]"), lines


def test_one_diagnostic_per_header(tmp_path: Path) -> None:
	src = """\
module main;
interface I {}
interface J {}
struct X<T> { pub v: T }
implement<T> I for X<T> {}
implement<T> J for X<T> {}
pub fn main() nothrow -> Int { val i: I = 7; val j: J = 7; return 0; }
"""
	res, _ = _driftc(tmp_path, {"main.drift": src}, "--json")
	assert [(e["code"], e["line"]) for e in _errors(res)] == [(CODE, 5), (CODE, 6)]


_API = "module api;\nexport { I, take };\npub interface I { fn f(self: &Self) nothrow -> Int; }\npub fn take(i: &I) nothrow -> Int { return i.f(); }\n"


def test_imported_interface_rejected_in_the_implementing_module(tmp_path: Path) -> None:
	files = {
		"api.drift": _API,
		"boxes.drift": "module boxes;\nimport api as a;\nexport { X };\npub struct X<T> { pub v: T }\nimplement<T> a.I for X<T> { pub fn f(self: &X<T>) nothrow -> Int { return 1; } }\n",
		"main.drift": "module main;\nimport api;\nimport boxes;\npub fn main() nothrow -> Int { val x = boxes.X<type Int>(v = 1); val i: api.I = move x; return i.f(); }\n",
	}
	_assert_only_header_error(tmp_path, files, line=5, file="boxes.drift")


def test_in_process_pipeline_rejects_the_header() -> None:
	"""`compile_stubbed_funcs` without the CLI's first pass reports it too, and
	the implements relation never records the header as an implementation."""
	table = TypeTable()
	table.ensure_int()
	iface = table.declare_interface("m", "I", type_params=[])
	table.define_interface_schema_methods(iface, [])
	impl = ImplMeta(impl_id=0, def_module="m", target_type_id=table.ensure_int(), trait_expr=parser_ast.TypeExpr(name="I", module_id="m"), impl_type_params=["T"])
	checker = TypeChecker(type_table=table)
	diags: list = []
	checker.validate_interface_impls([impl], signatures_by_id={}, diagnostics=diags)
	assert [d.code for d in diags] == [CODE]
	checker._record_iface_impl_relation(impl)
	assert not checker._iface_impl_pairs


# --- what stays accepted -------------------------------------------------


def test_generic_trait_and_inherent_impls_run(tmp_path: Path) -> None:
	_run(tmp_path, {"main.drift": """\
module main;
trait Size { fn size(self: &Self) nothrow -> Int; }
use trait Size;
struct X<T> { pub v: T }
implement<T> Size for X<T> { pub fn size(self: &X<T>) nothrow -> Int { return 40; } }
implement<T> X<T> { pub fn more(self: &X<T>) nothrow -> Int { return 2; } }
pub fn main() nothrow -> Int { val x = X<type Int>(v = 1); return x.size() + x.more(); }
"""}, 42)


def test_concrete_impls_run_owned_and_borrowed(tmp_path: Path) -> None:
	"""A plain struct, a closed generic target, and two closed instances of a
	generic interface: each is a concrete implementation."""
	_run(tmp_path, {"main.drift": """\
module main;
interface I { fn f(self: &Self) nothrow -> Int; }
interface G<A> { fn g(self: &Self, a: A) nothrow -> Int; }
struct Dog { pub n: Int }
struct X<T> { pub v: T }
implement I for Dog { pub fn f(self: &Dog) nothrow -> Int { return self.n; } }
implement I for X<Int> { pub fn f(self: &X<Int>) nothrow -> Int { return self.v; } }
implement G<Int> for X<Int> { pub fn g(self: &X<Int>, a: Int) nothrow -> Int { return self.v + 10; } }
implement G<Bool> for X<Int> { pub fn g(self: &X<Int>, a: Bool) nothrow -> Int { return self.v + 20; } }
fn take(i: &I) nothrow -> Int { return i.f(); }
fn take_int(i: &G<Int>) nothrow -> Int { return i.g(1); }
fn take_bool(i: &G<Bool>) nothrow -> Int { return i.g(true); }
pub fn main() nothrow -> Int {
	val d = Dog(n = 1);
	if take(&d) != 1 { return 1; }
	val di: I = move d;
	if di.f() != 1 { return 2; }
	val x = X<type Int>(v = 2);
	if take(&x) != 2 { return 3; }
	if take_int(&x) != 12 { return 4; }
	if take_bool(&x) != 22 { return 5; }
	val xi: I = move x;
	if xi.f() != 2 { return 6; }
	val gi: G<Int> = X<type Int>(v = 3);
	if gi.g(1) != 13 { return 7; }
	return 42;
}
"""}, 42)


@pytest.mark.parametrize("use, message", [
	("val i: I = X<type String>(v = \"a\"); return i.f();", "'X<String>' does not implement interface 'I'"),
	("val x = X<type String>(v = \"a\"); return take(&x);", "'X<String>' does not implement interface 'I'"),
	("val i: I = 7; return i.f();", "'Int' does not implement interface 'I'"),
])
def test_missing_concrete_impl_is_reported(tmp_path: Path, use: str, message: str) -> None:
	src = f"""\
module main;
interface I {{ fn f(self: &Self) nothrow -> Int; }}
struct X<T> {{ pub v: T }}
implement I for X<Int> {{ pub fn f(self: &X<Int>) nothrow -> Int {{ return self.v; }} }}
fn take(i: &I) nothrow -> Int {{ return i.f(); }}
pub fn main() nothrow -> Int {{ {use} }}
"""
	res, out = _driftc(tmp_path, {"main.drift": src}, "--json", std=True)
	errs = _errors(res)
	assert res.returncode == 1 and len(errs) == 1 and message in errs[0]["message"], errs
	assert "implement<T>" not in errs[0]["message"] and not out.exists(), errs


# --- diagnostics that misreported ----------------------------------------

_DOG = """\
module main;
interface Speaker { fn speak(self: &Self) nothrow -> Int; }
struct Dog { pub n: Int }
implement Speaker for Dog { pub fn speak(self: &Dog) nothrow -> Int { return self.n; } }
fn use_ref(s: &Speaker) nothrow -> Int { return s.speak(); }
"""


def test_type_parameter_is_not_said_to_lack_the_impl(tmp_path: Path) -> None:
	src = _DOG + "fn say<T>(x: &T) nothrow -> Int { return use_ref(x); }\npub fn main() nothrow -> Int { val d = Dog(n = 42); return say(d); }\n"
	res, _ = _driftc(tmp_path, {"main.drift": src}, "--json")
	errs = _errors(res)
	assert res.returncode == 1 and len(errs) == 1, errs
	assert "does not implement" not in errs[0]["message"], errs
	assert "'T' depends on a type parameter" in errs[0]["message"] and "'Ref<Speaker>'" in errs[0]["message"], errs


@pytest.mark.parametrize("slot, have, want, tail", [
	pytest.param("initializer", "Ref<Dog>", "Ref<Speaker>", "pub fn main() nothrow -> Int { val d = Dog(n = 42); val s: &Speaker = &d; return s.speak(); }", id="reference_initializer"),
	pytest.param("return", "Ref<Dog>", "Ref<Speaker>", "fn view(d: &Dog) nothrow -> &Speaker { return d; }\npub fn main() nothrow -> Int { return 0; }", id="reference_return"),
	pytest.param("initializer", "Sink<Int>", "Speaker", "interface Sink<A> { fn put(self: &Self, a: A) nothrow -> Int; }\nfn f(i: Sink<Int>) nothrow -> Int { val b: Speaker = move i; return 0; }\npub fn main() nothrow -> Int { return 0; }", id="interface_initializer"),
	pytest.param("return", "Speaker", "Sink<Int>", "interface Sink<A> { fn put(self: &Self, a: A) nothrow -> Int; }\nfn f(i: Speaker) nothrow -> Sink<Int> { return move i; }\npub fn main() nothrow -> Int { return 0; }", id="interface_return"),
])
def test_mismatch_names_both_full_types(tmp_path: Path, slot: str, have: str, want: str, tail: str) -> None:
	res, _ = _driftc(tmp_path, {"main.drift": _DOG + tail + "\n"}, "--json")
	errs = _errors(res)
	assert res.returncode == 1 and [e["message"] for e in errs] == [f"{slot} type '{have}' does not match declared type '{want}'"], errs


# A compiler whose codegen finds no implementations at all, so that a checked
# conversion reaches the vtable builder without one.
_BROKEN_INDEX = "import sys\nfrom lang.codegen.llvm import llvm_codegen\nfrom lang.driftc import driftc\nllvm_codegen._build_interface_impl_index = lambda *a, **k: {}\nsys.exit(driftc.main(sys.argv[1:]))\n"


def _assert_internal_error(res: subprocess.CompletedProcess, out: Path, iface: str, value: str) -> None:
	assert res.returncode == 1 and "Traceback" not in res.stderr and not out.exists(), res.stderr[-1500:]
	errs = _errors(res)
	assert len(errs) == 1 and errs[0]["phase"] == "codegen", errs
	msg = errs[0]["message"]
	assert msg.startswith("internal: LLVM lowering contract failure (compiler bug, please report it: ") and iface in msg and value in msg and "main.drift:" in msg, msg


def test_missing_vtable_implementation_is_an_internal_error(tmp_path: Path) -> None:
	(tmp_path / "std").mkdir()
	src, out = tmp_path / "main.drift", tmp_path / "bin"
	src.write_text(_DOG + "pub fn main() nothrow -> Int { val d = Dog(n = 42); return use_ref(&d); }\n", encoding="utf-8")
	cmd = [sys.executable, "-c", _BROKEN_INDEX, "--dev", "--stdlib-root", str(tmp_path / "std"), str(src), "--entry", "main::main", "--json", "-o", str(out)]
	res = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), env=ENV, timeout=sanitizer_timeout(300))
	_assert_internal_error(res, out, "Speaker", "Dog")


# --- packages ------------------------------------------------------------

_BOXES_GENERIC = "module boxes;\nimport api;\nexport { X, make };\npub struct X<T> { pub v: T }\nimplement<T> api.I for X<T> { pub fn f(self: &X<T>) nothrow -> Int { return 42; } }\npub fn make() nothrow -> X<Int> { return X<type Int>(v = 1); }\n"
_BOXES_CONCRETE = _BOXES_GENERIC.replace("implement<T> api.I for X<T> { pub fn f(self: &X<T>)", "implement api.I for X<Int> { pub fn f(self: &X<Int>)")
_OWNED = "val x = boxes.make(); val i: api.I = move x; return i.f();"
_BORROWED = "val x = boxes.make(); return api.take(&x);"

# Builds a package the way a compiler without the rejection did, so that the
# consumer meets a published generic header.
_OLD_COMPILER = "import sys\nfrom lang.driftc import type_checker, driftc\ntype_checker.TypeChecker.generic_interface_impl_diagnostics = lambda *a, **k: []\nsys.exit(driftc.main(sys.argv[1:]))\n"


class _Pkgs:
	def __init__(self, base: Path) -> None:
		self.base, self.root, self.store, self.trust = base, base / "pkgs", base / "trust.json", {}
		self.api = self.publish("api", _API)

	def publish(self, name: str, text: str, **opts) -> dict:
		folder = self.base / name
		folder.mkdir()
		src = folder / f"{name}.drift"
		src.write_text(text, encoding="utf-8")
		info = pkg_test_helpers.publish_v1_pkg(lib_dir=folder, src_files=[src], package_id=name, package_version="0.0.1", dest_pkg_root=self.root, merge_into_trust=self.trust, **opts)
		self.store.write_text(json.dumps(self.trust), encoding="utf-8")
		return info

	def publish_boxes(self, text: str) -> dict:
		dep = DepGraphEntry(package_id="api", version="0.0.1", artifact_sha256=self.api["artifact_sha256"], source_content_id=self.api["sci"], author_kid=self.api["kid"], cert_kid=self.api["kid"], dep_kind="direct")
		return self.publish("boxes", text, package_deps=(("api", "0.0"),), dep_pins=(("api", "0.0.1"),), package_root_overrides=[self.root], trust_store_for_build=self.store, cert_dep_graph=(dep,))

	def consume(self, tmp_path: Path, text: str, *deps: str, launch: tuple[str, str] = ("-m", "lang.driftc.driftc")) -> tuple[subprocess.CompletedProcess, Path]:
		(tmp_path / "main.drift").write_text(text, encoding="utf-8")
		out = tmp_path / "bin"
		cmd = [sys.executable, *launch, "--package-root", str(self.root), "--trust-store", str(self.store), *(a for d in deps for a in ("--dep", f"{d}@0.0.1")), str(tmp_path / "main.drift"), "--entry", "main::main", "--json", "-o", str(out)]
		return subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), env=ENV, timeout=sanitizer_timeout(300)), out


def _consumer(body: str) -> str:
	return f"module main;\nimport api;\nimport boxes;\npub fn main() nothrow -> Int {{ {body} }}\n"


def test_package_with_a_generic_header_is_not_emitted(tmp_path: Path) -> None:
	pkgs = _Pkgs(tmp_path)
	with pytest.raises(Exception) as exc:
		pkgs.publish_boxes(_BOXES_GENERIC)
	assert CODE in str(exc.value) or CODE in str(getattr(exc.value, "stderr", "")), exc.value
	assert not list((tmp_path / "boxes").glob("*.dmp"))


@pytest.mark.parametrize("use", [_OWNED, _BORROWED], ids=["owned", "borrowed"])
def test_interface_from_a_package_generic_header_in_source(tmp_path: Path, use: str) -> None:
	pkgs = _Pkgs(tmp_path)
	src = "module main;\nimport api;\nstruct X<T> { pub v: T }\nimplement<T> api.I for X<T> { pub fn f(self: &X<T>) nothrow -> Int { return 42; } }\npub fn main() nothrow -> Int { " + use.replace("boxes.make()", "X<type Int>(v = 1)") + " }\n"
	res, out = pkgs.consume(tmp_path, src, "api")
	assert res.returncode == 1 and not out.exists(), res.stderr[-1500:]
	assert [(e["code"], e["line"], e["column"]) for e in _errors(res)] == [(CODE, 4, 1)]


def test_consumer_of_an_already_published_generic_header(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	"""The dependency is named; the consumer's own file is not blamed."""
	pkgs = _Pkgs(tmp_path)
	real_run = subprocess.run

	def old_run(cmd, *a, **k):
		if list(cmd[1:3]) == ["-m", "lang.driftc.driftc"]:
			cmd = [cmd[0], "-c", _OLD_COMPILER, *cmd[3:]]
		return real_run(cmd, *a, **k)

	with monkeypatch.context() as m:
		m.setattr(subprocess, "run", old_run)
		pkgs.publish_boxes(_BOXES_GENERIC)
	for use in (_OWNED, _BORROWED, "return 0;"):
		res, out = pkgs.consume(tmp_path, _consumer(use), "api", "boxes")
		errs = _errors(res)
		assert res.returncode == 1 and not out.exists() and [e["code"] for e in errs] == [CODE], errs
		assert errs[0]["file"] is None and errs[0]["line"] is None, errs
		assert "module 'boxes'" in errs[0]["message"] and "package 'boxes'" in errs[0]["message"], errs


def test_concrete_impl_across_packages_runs(tmp_path: Path) -> None:
	pkgs = _Pkgs(tmp_path)
	pkgs.publish_boxes(_BOXES_CONCRETE)
	for use in (_OWNED, _BORROWED):
		res, out = pkgs.consume(tmp_path, _consumer(use), "api", "boxes")
		assert res.returncode == 0, (res.stdout, res.stderr[-1500:])
		assert subprocess.run([str(out)], timeout=sanitizer_timeout(30)).returncode == 42
		out.unlink()
	res, out = pkgs.consume(tmp_path, _consumer(_OWNED), "api", "boxes", launch=("-c", _BROKEN_INDEX))
	_assert_internal_error(res, out, "api::", "boxes::")
