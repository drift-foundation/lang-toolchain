# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The package payload format has one version number, 7, and the compiler reads that version only.

A module payload carries HIR as it is (`hir_funcs`, generic templates).  Version 3 changed that HIR: catch arms of
expression-form `try` carry `binder_id`, and `match` arm binders are named `__match_binder_.<N>_<source>`.  A version-2
payload has `__match_binder_<N>_<source>`, which this compiler takes for names from the source.  Version 5 dropped
`HThrow.bare_name`: a version-4 payload has a bare `throw e` as a marked move, which this compiler takes for `throw move e`.
Version 6 says that the body of every lambda used as a function value was checked for escaping references when the package
was built; a version-5 package may hold a generic function with such a lambda that nobody checked.
Version 7 marks in `origin_summaries` a result that was reached through a `&mut` or a raw pointer: a version-6 package has no
such mark, and the argument of a call into it would be taken for free while the result is in use (spec 3.10).
Before 1.0 there is no second reader (AGENTS.md, Pre-1.0 Compatibility Policy): such a package is refused, with a message
that names the version found and the version required, and must be rebuilt.

The manifest writer, the module payload writer and the reader's check take the number from one constant.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from lang.driftc.driftc import main as driftc_main
from lang.driftc.packages.dmir_pkg_v0 import canonical_json_bytes, sha256_hex, write_dmir_pkg_v0
from lang.driftc.packages.provider_v1 import load_package_v1

MODULE_ID = "acme.lib"


def _write_file(path: Path, text: str) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def _emit_lib_pkg(src_root: Path, pkg_path: Path) -> None:
	"""A library whose HIR has both things version 3 changed: a `match` arm binder and an expression-form catch
	binder."""
	module_dir = src_root.joinpath(*MODULE_ID.split("."))
	_write_file(
		module_dir / "lib.drift",
		f"""
module {MODULE_ID};

export {{ add }};

pub error Neg {{ n: Int }}

fn checked(a: Int) -> Int {{
	if a < 0 {{ throw Neg(n = a); }}
	return a;
}}

fn pick(o: Optional<Int>) nothrow -> Int {{
	return match o {{ Some(x) => {{ x }}, None => {{ 0 }} }};
}}

pub fn add(a: Int, b: Int) nothrow -> Int {{
	val x = try checked(a) catch Neg(e) {{ 0 - e.n }} catch {{ 0 }};
	return x + pick(Optional<Int>::Some(b));
}}
""".lstrip(),
	)
	argv = [
		"-M", str(src_root), str(module_dir / "lib.drift"),
		"--package-id", MODULE_ID, "--package-version", "0.0.0", "--package-target", "test-target",
		"--source-content-id", "sha256:" + ("0" * 64),
		"--emit-package", str(pkg_path),
	]
	assert driftc_main(argv) == 0


def _rewrite_pkg(emitted: Path, out_pkg: Path, *, payload_version: object) -> None:
	"""Write the emitted package again, unsigned, with `payload_version` set in the manifest and in every module
	payload.  Nothing else changes."""
	pkg = load_package_v1(emitted)
	manifest = dict(pkg.manifest)
	manifest["unsigned"] = True
	manifest["payload_version"] = payload_version
	modules: list[dict] = []
	blob_meta: dict[str, dict] = {}
	blobs: dict[str, bytes] = {}
	blob_types: dict[str, int] = {}
	blob_names: dict[str, str] = {}
	for entry in pkg.manifest["modules"]:
		mid = entry["module_id"]
		mod = pkg.modules_by_id[mid]
		payload_obj = dict(mod.payload)
		payload_obj["payload_version"] = payload_version
		iface_bytes = canonical_json_bytes(dict(mod.interface))
		payload_bytes = canonical_json_bytes(payload_obj)
		iface_sha = sha256_hex(iface_bytes)
		payload_sha = sha256_hex(payload_bytes)
		modules.append({**entry, "interface_blob": f"sha256:{iface_sha}", "payload_blob": f"sha256:{payload_sha}"})
		blob_meta[f"sha256:{iface_sha}"] = {"type": "exports", "length": len(iface_bytes)}
		blob_meta[f"sha256:{payload_sha}"] = {"type": "dmir", "length": len(payload_bytes)}
		blobs[iface_sha] = iface_bytes
		blobs[payload_sha] = payload_bytes
		blob_types[iface_sha] = 2
		blob_types[payload_sha] = 1
		blob_names[iface_sha] = f"iface:{mid}"
		blob_names[payload_sha] = f"dmir:{mid}"
	manifest["modules"] = modules
	manifest["blobs"] = blob_meta
	write_dmir_pkg_v0(out_pkg, manifest_obj=manifest, blobs=blobs, blob_types=blob_types, blob_names=blob_names)


def _consume(tmp_path: Path, pkg_root: Path, *, as_json: bool) -> int:
	consumer = tmp_path / "consumer"
	_write_file(
		consumer / "main.drift",
		"""
module main;

import acme.lib as lib;

pub fn main() nothrow -> Int {
	return lib.add(40, 2) - 42;
}
""".lstrip(),
	)
	argv = [
		"-M", str(consumer),
		"--package-root", str(pkg_root), "--allow-unsigned-from", str(pkg_root),
		"--dep", f"{MODULE_ID}@0.0.0",
		str(consumer / "main.drift"),
		"--emit-ir", str(consumer / "out.ll"),
	]
	return driftc_main(argv + (["--json"] if as_json else []))


def _package_with_version(tmp_path: Path, payload_version: object) -> Path:
	emitted = tmp_path / "emitted" / "lib.dmp"
	emitted.parent.mkdir(parents=True)
	_emit_lib_pkg(tmp_path / "src", emitted)
	pkg_root = tmp_path / "pkgs"
	pkg_root.mkdir()
	_rewrite_pkg(emitted, pkg_root / "lib.dmp", payload_version=payload_version)
	return pkg_root


def test_writers_and_reader_use_one_payload_version(tmp_path: Path) -> None:
	from lang.driftc.packages.provisional_dmir_v0 import PAYLOAD_KIND, PAYLOAD_VERSION, payload_refusal

	assert PAYLOAD_VERSION == 7
	emitted = tmp_path / "lib.dmp"
	_emit_lib_pkg(tmp_path / "src", emitted)
	pkg = load_package_v1(emitted)
	# Writer 1: the manifest.  Writer 2: every module payload.
	assert pkg.manifest["payload_kind"] == PAYLOAD_KIND
	assert pkg.manifest["payload_version"] == PAYLOAD_VERSION
	for mod in pkg.modules_by_id.values():
		assert mod.payload["payload_kind"] == PAYLOAD_KIND
		assert mod.payload["payload_version"] == PAYLOAD_VERSION
	# The reader's check: that version and no other.
	assert payload_refusal(PAYLOAD_KIND, PAYLOAD_VERSION) is None
	for other in (PAYLOAD_VERSION - 1, PAYLOAD_VERSION + 1, 0, None, str(PAYLOAD_VERSION), True):
		text = payload_refusal(PAYLOAD_KIND, other)
		assert text is not None and f"payload_version {other!r}" in text and f"payload_version {PAYLOAD_VERSION}" in text
	assert payload_refusal("other-kind", PAYLOAD_VERSION) is not None


def test_version_7_package_is_read(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""Control for the refusal below: the same rewritten package, with the number unchanged, compiles."""
	pkg_root = _package_with_version(tmp_path, 7)
	rc = _consume(tmp_path, pkg_root, as_json=True)
	out = capsys.readouterr().out
	assert rc == 0, out
	assert json.loads(out)["exit_code"] == 0


@pytest.mark.parametrize("found", [2, 3, 4, 5, 6])
def test_other_payload_version_is_refused_naming_both_versions(tmp_path: Path, capsys: pytest.CaptureFixture[str], found: int) -> None:
	pkg_root = _package_with_version(tmp_path, found)
	rc = _consume(tmp_path, pkg_root, as_json=True)
	out = capsys.readouterr().out
	assert rc == 1, out
	payload = json.loads(out)
	assert payload["exit_code"] == 1
	diag = payload["diagnostics"][0]
	assert diag["phase"] == "package" and diag["severity"] == "error"
	msg = diag["message"]
	assert f"payload_version {found}" in msg, msg
	assert "reads only payload_kind 'provisional-dmir', payload_version 7" in msg, msg
	assert MODULE_ID in msg and "rebuild the package" in msg, msg


def test_version_2_refusal_on_stderr_without_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	pkg_root = _package_with_version(tmp_path, 2)
	rc = _consume(tmp_path, pkg_root, as_json=False)
	err = capsys.readouterr().err
	assert rc == 1
	assert "error: " in err and "payload_version 2" in err and "payload_version 7" in err, err
	assert "Traceback" not in err
