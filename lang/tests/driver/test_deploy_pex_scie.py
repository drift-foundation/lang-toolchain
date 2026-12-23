# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
Staged PEX --scie eager deploy artifact regression tests.

Validates the deployed bin/driftc PEX executable in an isolated temporary
staged layout.  These tests exercise artifact behavior that external consumers
care about, without invoking the publish step or mutating any persistent
deploy location.

Coverage:

  1. Staged bin/driftc is a real PEX/scie artifact, not a shell wrapper
  2. No ambient Python packages are required (PEX is self-contained)
  3. Staged install tree can be treated as read-only from the consumer
  4. Signed stdlib package loading/verification works through the artifact
  5. Runtime archive link path works through the staged artifact
  6. Deploy-root resolution works correctly through symlinked entry paths
  7. Public drift CLI subcommands backed by tools/ packages are bundled
  8. bin/driftc and bin/drift booted from the unzipped PEX cache (the
     container path) resolve the install root from the scie launcher
  9. The deploy steps take Python and pex from the interpreter running
     them, not from a checkout .venv: PEX and stdlib package builds from a
     checkout with no .venv, and the missing-pex refusal names that
     interpreter
  10. bin/driftc bundles exactly the compiler's third-party deps (lark,
     cryptography, zstandard) at their requirements.txt pins; llvmlite (a
     dev/test dependency the compiler never imports) is not bundled

Out of scope:

  - Real publish to ~/opt/drift
  - current symlink switching via publish step
  - Long-lived machine-global deploy state

Runnable directly via pytest without a prior just deploy.
Requires pex installed for the interpreter running pytest (the deploy steps
run `sys.executable -m pex`); the PEX tests are skipped otherwise.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from lang.codegen.llvm.test_utils import host_word_bits, sanitizer_timeout
from lang.driftc.driftc import main as driftc_main
from lang.drift.crypto import compute_ed25519_kid
from tools.deploy.steps.bundle import bundle_compiler, bundle_docs_and_examples, bundle_runtime_archives
from tools.deploy.steps.pex import build_drift_pex, build_driftc_pex, pex_available, read_pinned_version
from tools.deploy.steps.stdlib import build_stdlib_package

ROOT = Path(__file__).resolve().parents[3]

# Same detection the deploy steps use (pex importable by sys.executable).
_skip_no_pex = pytest.mark.skipif(
	not pex_available(),
	reason="pex not installed for the interpreter running pytest",
)
_skip_deploy_disabled = pytest.mark.skipif(
	os.environ.get("DRIFT_DEPLOY_TEST") == "0",
	reason="deploy tests disabled via DRIFT_DEPLOY_TEST=0",
)


def _b64(data: bytes) -> str:
	return base64.b64encode(data).decode("ascii")


def _sha256_hex(data: bytes) -> str:
	return sha256(data).hexdigest()


def _write_file(path: Path, text: str) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def _public_key_bytes(pub) -> bytes:
	if hasattr(pub, "public_bytes_raw"):
		return pub.public_bytes_raw()
	return pub.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)


def _write_trust_store(path: Path, *, kid: str, pub_b64: str, namespaces: list[str]) -> None:
	"""v1 role-tagged trust store; bootstrap kid covers both roles."""
	obj = {
		"format": "drift-trust",
		"version": 1,
		"keys": {kid: {"algo": "ed25519", "pubkey": pub_b64}},
		"namespaces": {ns: {"authors": [kid], "certifiers": [kid]} for ns in namespaces},
		"revoked": [],
	}
	_write_file(path, json.dumps(obj, separators=(",", ":"), sort_keys=True))


_TEST_SCI = "sha256:" + ("0" * 64)


def _emit_v1_sidecars(
	pkg_path: Path,
	*,
	package_id: str,
	package_version: str,
	priv: Ed25519PrivateKey,
	target: str,
	namespaces: list[str],
) -> None:
	"""Emit `<pkg>.author-claim` + `<pkg>.cert-claim.<kid>.json` next
	to the .dmp.  Replaces the v0 `_write_sig_sidecar`; the v1 trust
	gate verifies these instead of the gone `.sig` envelope.
	"""
	from lang.driftc.packages.author_claim_v1 import make_author_claim_body, AuthorClaimBody
	from lang.driftc.packages.cert_claim_v1 import make_cert_claim_body, CertClaimBody, CertSuite, Toolchain
	from tools.drift_author.author_publish import (
		SignAuthorClaimOptions, sign_and_write_author_claim,
	)
	from tools.drift_deploy.cert_emit import (
		SignCertClaimOptions, sign_and_write_cert_claim,
	)

	priv_seed = priv.private_bytes(
		encoding=serialization.Encoding.Raw,
		format=serialization.PrivateFormat.Raw,
		encryption_algorithm=serialization.NoEncryption(),
	)
	artifact_sha256 = "sha256:" + _sha256_hex(pkg_path.read_bytes())

	sign_and_write_author_claim(SignAuthorClaimOptions(
		body=make_author_claim_body(
			artifact_kind="package", package_id=package_id, version=package_version,
			namespaces=tuple(namespaces),
			source_content_id=_TEST_SCI,
			required_deps=(), 			release_utc="2026-05-19T00:00:00Z",
		),
		seed32=priv_seed,
		sidecar_dir=pkg_path.parent,
	))
	sign_and_write_cert_claim(SignCertClaimOptions(
		body=make_cert_claim_body(
			artifact_kind="package", artifact_path=f"{package_id}.dmp", package_id=package_id, version=package_version,
			artifact_sha256=artifact_sha256, source_content_id=_TEST_SCI,
			target=target,
			toolchain=Toolchain(driftc_version="0.31.0", drift_rt_abi=1, driftc_commit="test"),
			dep_graph=(),
			cert_suite=CertSuite(id="drift-deploy/test", version="1.0",
				result="pass",
				result_evidence_sha256="sha256:" + ("f" * 64)),
			run_id=f"test-{package_id}",
			run_started_utc="2026-05-19T00:00:00Z",
			evidence_sha256="sha256:" + ("0" * 64),
		),
		seed32=priv_seed,
		sidecar_dir=pkg_path.parent,
	))


# ---------------------------------------------------------------------------
# Module-scoped fixtures: build the deploy tree and scie cache ONCE per
# worker process instead of per-test.  Each PEX deploy test creates ~920 MB
# of temp files (dist + scie extraction cache).  With 5 tests, the old
# per-test approach accumulated ~4.6 GB in page cache, exhausting RAM on
# 14–16 GB machines under ASAN.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def _shared_deploy_dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
	"""Build PEX + compiler bundle + signed stdlib once for the module."""
	base = tmp_path_factory.mktemp("pex_shared")
	dist = base / "dist"
	dist.mkdir(parents=True, exist_ok=True)
	build_driftc_pex(ROOT, dist)
	build_drift_pex(ROOT, dist)
	bundle_compiler(ROOT, dist)
	bundle_runtime_archives(ROOT, dist)
	bundle_docs_and_examples(dist)

	# Build and sign a test stdlib package.
	priv = Ed25519PrivateKey.generate()
	pub_raw = _public_key_bytes(priv.public_key())
	kid = compute_ed25519_kid(pub_raw)
	pub_b64 = _b64(pub_raw)

	build_dir = base / "_pkg_build"
	module_dir = build_dir / "std" / "testlib"
	_write_file(
		module_dir / "testlib.drift",
		"""module std.testlib;

export { ANSWER };

pub const ANSWER: Int = 42;
""",
	)
	empty_stdlib = base / "_empty_stdlib"
	empty_stdlib.mkdir(parents=True, exist_ok=True)
	pkg_path = dist / "lib" / "stdlib" / "std.dmp"
	pkg_path.parent.mkdir(parents=True, exist_ok=True)
	rc = driftc_main([
		"--dev",
		"-M", str(build_dir),
		"--stdlib-root", str(empty_stdlib),
		str(module_dir / "testlib.drift"),
		"--package-id", "std",
		"--package-version", "0.0.0-test",
		"--package-target", "test-target",
		"--source-content-id", _TEST_SCI,
		"--emit-package", str(pkg_path),
	])
	assert rc == 0, "failed to build std package"
	_emit_v1_sidecars(
		pkg_path, package_id="std", package_version="0.0.0-test",
		priv=priv, target="test-target",
		namespaces=["std.*", "lang.*", "drift.*"],
	)
	# Bundled compiler reads core trust from `core_trust_v1.json`
	# (v1 loader); also emit `core_trust.json` for any path that
	# still consults the legacy filename so deploy bundles keep
	# working through the cutover.
	_write_trust_store(
		dist / "lib" / "compiler" / "lang" / "driftc" / "packages" / "core_trust_v1.json",
		kid=kid,
		pub_b64=pub_b64,
		namespaces=["std.*", "lang.*", "drift.*"],
	)
	return dist


@pytest.fixture(scope="module")
def _shared_scie_base(pex_scie_base: Path) -> Path:
	"""Alias the session-scoped scie cache for module-scoped use."""
	return pex_scie_base


def _write_consumer(tmp_path: Path) -> Path:
	src = tmp_path / "consumer" / "main.drift"
	_write_file(
		src,
		"""module main;

import std.testlib as testlib;

pub fn main() nothrow -> Int {
	return testlib.ANSWER;
}
""",
	)
	return src


def _pex_run_env(scie_base: Path) -> dict[str, str]:
	"""Clean env for PEX subprocess: no ambient Python, shared scie cache."""
	env = dict(os.environ)
	for key in ("PYTHONPATH", "PYTHONSAFEPATH", "DRIFT_PYTHON", "VIRTUAL_ENV"):
		env.pop(key, None)
	env["SCIE_BASE"] = str(scie_base)
	return env


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_binary_is_not_a_shell_script(_shared_deploy_dist: Path) -> None:
	"""Verify bin/driftc is a native executable, not a bash wrapper."""
	driftc = _shared_deploy_dist / "bin" / "driftc"
	assert driftc.exists()
	assert os.access(str(driftc), os.X_OK)
	# Read the first 4 bytes — should be ELF magic or a #! shebang for the
	# scie launcher, but NOT "#!/usr/bin/env bash" or "#!/bin/bash".
	header = driftc.read_bytes()[:128]
	assert not header.startswith(b"#!/usr/bin/env bash"), "bin/driftc is still a bash wrapper"
	assert not header.startswith(b"#!/bin/bash"), "bin/driftc is still a bash wrapper"


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_deployed_self_sufficient_no_ambient_python(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""
	Deployed PEX executable works without ambient Python packages.

	Verifies the key deploy contract: the PEX embeds its own interpreter
	and third-party deps (lark, cryptography, zstandard).  No pip-installed
	packages on the host should be required.
	"""
	src = _write_consumer(tmp_path)
	out_ir = tmp_path / "out.ll"

	run_env = _pex_run_env(_shared_scie_base)

	result = subprocess.run(
		[
			str(_shared_deploy_dist / "bin" / "driftc"),
			"-M", str(src.parent),
			str(src),
			"--target-word-bits", str(host_word_bits()),
			"--emit-ir", str(out_ir),
			"--json",
		],
		text=True,
		capture_output=True,
		env=run_env,
		cwd=tmp_path,
		timeout=sanitizer_timeout(180),
	)
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert out_ir.exists()


_BUNDLE_PROBE = "import importlib.util, json, os; info = json.load(open(os.path.join(os.environ['__PEX_ENTRY_POINT__'], 'PEX-INFO'))); print(json.dumps({'requirements': sorted(info['requirements']), 'found': {m: importlib.util.find_spec(m) is not None for m in ('lark', 'cryptography', 'zstandard', 'llvmlite')}}))"


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_driftc_bundles_pinned_deps_without_llvmlite(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""bin/driftc bundles lark, cryptography and zstandard at their pins, not llvmlite, and still compiles.

	Regression (0.38.0): the driftc PEX used to bundle llvmlite, which the
	compiler never imports (it is a dev/test dependency with its own LLVM).
	"""
	env = _pex_run_env(_shared_scie_base)
	env["HOME"] = str(tmp_path / "home")
	env["PEX_ROOT"] = str(tmp_path / "pex-root")
	env["PEX_INTERPRETER"] = "1"
	driftc = _shared_deploy_dist / "bin" / "driftc"
	probe = subprocess.run([str(driftc), "-c", _BUNDLE_PROBE], text=True, capture_output=True, env=env, cwd=tmp_path, timeout=sanitizer_timeout(180))
	assert probe.returncode == 0, f"stdout={probe.stdout}\nstderr={probe.stderr}"
	info = json.loads(probe.stdout.strip().splitlines()[-1])
	want = sorted(read_pinned_version(ROOT, dep) for dep in ("lark", "cryptography", "zstandard"))
	assert all("==" in req for req in want), want
	assert info["requirements"] == want
	assert not any(req.lower().startswith("llvmlite") for req in info["requirements"]), info
	assert info["found"] == {"lark": True, "cryptography": True, "zstandard": True, "llvmlite": False}, info

	src = tmp_path / "main.drift"
	_write_file(
		src,
		"""module main;

pub fn main() nothrow -> Int {
	return 0;
}
""",
	)
	out_ir = tmp_path / "out.ll"
	run_env = _pex_run_env(_shared_scie_base)
	result = subprocess.run(
		[str(driftc), "-M", str(tmp_path), str(src), "--target-word-bits", str(host_word_bits()), "--emit-ir", str(out_ir), "--json"],
		text=True,
		capture_output=True,
		env=run_env,
		cwd=tmp_path,
		timeout=sanitizer_timeout(180),
	)
	assert "ModuleNotFoundError" not in result.stderr, result.stderr
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert out_ir.exists()


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_deployed_drift_author_subcommand_is_bundled(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""The deployed `drift` PEX must bundle tools.drift_author.

	Regression: drift 0.32.16 shipped the public `drift author`
	dispatcher in lang.drift.cli, but the deployed PEX omitted the
	backing tools.drift_author package and failed with ModuleNotFoundError.
	"""
	run_env = _pex_run_env(_shared_scie_base)
	result = subprocess.run(
		[
			str(_shared_deploy_dist / "bin" / "drift"),
			"author",
			"--help",
		],
		text=True,
		capture_output=True,
		env=run_env,
		cwd=tmp_path,
		timeout=sanitizer_timeout(180),
	)
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert "drift author" in result.stdout
	assert "--manifest" in result.stdout
	assert "ModuleNotFoundError" not in result.stderr


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_deployed_readonly_install_tree(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""
	Deployed PEX works when the install tree is read-only.

	The scie extraction cache is outside the install tree (in $HOME or
	$SCIE_BASE).  No writes should touch lib/runtime/ or other lib/ dirs.

	Uses a private copy of the deploy tree because it chmod's runtime dirs.
	"""
	dist = tmp_path / "dist"
	shutil.copytree(str(_shared_deploy_dist), str(dist))

	src = tmp_path / "main.drift"
	_write_file(
		src,
		"""module main;

pub fn main() nothrow -> Int {
	return 0;
}
""",
	)
	out = tmp_path / "a.out"

	# Make runtime dir read-only.
	runtime_root = dist / "lib" / "runtime"
	for path in [runtime_root, *runtime_root.rglob("*")]:
		if path.is_dir():
			path.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
		else:
			path.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

	run_env = _pex_run_env(_shared_scie_base)

	result = subprocess.run(
		[
			str(dist / "bin" / "driftc"),
			"--target-word-bits", "64",
			"-M", str(tmp_path),
			str(src),
			"-o", str(out),
		],
		text=True,
		capture_output=True,
		env=run_env,
		cwd=tmp_path,
		timeout=sanitizer_timeout(180),
	)
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert out.exists()
	assert not list(runtime_root.rglob(".build.lock"))


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_deployed_signed_stdlib_package_verification(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""
	Signed stdlib package is loaded and verified by the PEX-deployed compiler.
	"""
	src = _write_consumer(tmp_path)
	out_ir = tmp_path / "out.ll"

	run_env = _pex_run_env(_shared_scie_base)

	result = subprocess.run(
		[
			str(_shared_deploy_dist / "bin" / "driftc"),
			"-M", str(src.parent),
			str(src),
			"--target-word-bits", str(host_word_bits()),
			"--emit-ir", str(out_ir),
			"--json",
		],
		text=True,
		capture_output=True,
		env=run_env,
		cwd=tmp_path,
		timeout=sanitizer_timeout(180),
	)
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert out_ir.exists()
	# Verify the JSON output indicates success.
	output = json.loads(result.stdout.strip())
	assert output.get("exit_code") == 0


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_deployed_runtime_archive_link(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""
	Runtime archive linking works from the PEX-deployed toolchain.

	Compiles a trivial program to a linked binary (not just IR) to verify
	that the deployed pre-built runtime archives are found and usable.
	"""
	src = tmp_path / "main.drift"
	_write_file(
		src,
		"""module main;

pub fn main() nothrow -> Int {
	return 7;
}
""",
	)
	out = tmp_path / "test_bin"

	run_env = _pex_run_env(_shared_scie_base)

	result = subprocess.run(
		[
			str(_shared_deploy_dist / "bin" / "driftc"),
			"-M", str(tmp_path),
			str(src),
			"-o", str(out),
		],
		text=True,
		capture_output=True,
		env=run_env,
		cwd=tmp_path,
		timeout=sanitizer_timeout(180),
	)
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert out.exists()

	# Run the compiled binary and verify exit code.
	run = subprocess.run([str(out)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert run.returncode == 7


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_entry_resolves_deploy_root_through_symlink(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""
	The PEX entry point resolves the deploy root correctly when invoked
	through a symlink (as happens with <dest>/current -> drift-VERSION/).
	"""
	# Create a symlink mimicking the current -> version dir layout.
	link = tmp_path / "current"
	link.symlink_to(_shared_deploy_dist)

	src = tmp_path / "main.drift"
	_write_file(
		src,
		"""module main;

pub fn main() nothrow -> Int {
	return 0;
}
""",
	)
	out_ir = tmp_path / "out.ll"

	run_env = _pex_run_env(_shared_scie_base)

	result = subprocess.run(
		[
			str(link / "bin" / "driftc"),
			"-M", str(tmp_path),
			str(src),
			"--target-word-bits", str(host_word_bits()),
			"--emit-ir", str(out_ir),
			"--json",
		],
		text=True,
		capture_output=True,
		env=run_env,
		cwd=tmp_path,
		timeout=sanitizer_timeout(180),
	)
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert out_ir.exists()


# ---------------------------------------------------------------------------
# Unzipped-PEX execution (container regression).
#
# In a container the deployed launchers ran pex from its unzipped cache, where
# `sys.argv[0]` is `$PEX_ROOT/unzipped_pexes/<n>/<hash>` instead of the
# launcher.  The entry points used to derive the install root from
# `sys.argv[0]`, never found `lib/compiler`, and failed with
# `ModuleNotFoundError: No module named 'lang'`.  These tests run the built
# artifact's unzipped PEX with the scie interpreter and the exact environment
# the scie launcher exports (SCIE / SCIE_ARGV0), under a fresh PEX_ROOT and
# HOME, so the install root can only come from the launcher path.
# ---------------------------------------------------------------------------

_LAUNCH_PROBE = "import json, os, sys; print(json.dumps({'python': sys.executable, 'entry': os.environ['__PEX_ENTRY_POINT__'], 'SCIE': os.environ['SCIE'], 'SCIE_ARGV0': os.environ['SCIE_ARGV0']}))"


def _unzipped_pex_launch(launcher: Path, tmp_path: Path, scie_base: Path) -> tuple[list[str], dict[str, str]]:
	"""Return (argv prefix, env) that boot `launcher`'s PEX from its unzipped cache.

	The launcher itself is run once (PEX_INTERPRETER=1) to report the scie
	interpreter, the unzipped PEX directory and the SCIE / SCIE_ARGV0 values
	it exports.  The returned command runs that interpreter on the unzipped
	directory, so `sys.argv[0]` is the cache path, with the launcher's SCIE
	variables and a fresh PEX_ROOT / HOME.
	"""
	probe_env = _pex_run_env(scie_base)
	probe_env["HOME"] = str(tmp_path / "probe-home")
	probe_env["PEX_ROOT"] = str(tmp_path / "probe-pex-root")
	probe_env["PEX_INTERPRETER"] = "1"
	probe = subprocess.run([str(launcher), "-c", _LAUNCH_PROBE], text=True, capture_output=True, env=probe_env, cwd=tmp_path, timeout=sanitizer_timeout(180))
	assert probe.returncode == 0, f"stdout={probe.stdout}\nstderr={probe.stderr}"
	info = json.loads(probe.stdout.strip().splitlines()[-1])
	entry = Path(info["entry"])
	assert entry.parent.parent.name == "unzipped_pexes", f"not an unzipped PEX cache path: {entry}"
	assert (entry / "PEX-INFO").is_file()

	env = _pex_run_env(scie_base)
	for key in [k for k in env if k.startswith(("PEX_", "SCIE", "__PEX"))]:
		del env[key]
	home = tmp_path / "fresh-home"
	home.mkdir()
	env["HOME"] = str(home)
	env["PEX_ROOT"] = str(tmp_path / "fresh-pex-root")
	env["SCIE_BASE"] = str(scie_base)
	env["SCIE"] = info["SCIE"]
	env["SCIE_ARGV0"] = info["SCIE_ARGV0"]
	return [info["python"], str(entry)], env


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_driftc_runs_from_unzipped_pex_cache_through_symlinked_install(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""bin/driftc booted from the unzipped PEX cache, installed as current -> dist."""
	link = tmp_path / "current"
	link.symlink_to(_shared_deploy_dist)
	cmd, env = _unzipped_pex_launch(link / "bin" / "driftc", tmp_path, _shared_scie_base)
	assert env["SCIE_ARGV0"] == str(link / "bin" / "driftc")

	src = tmp_path / "main.drift"
	_write_file(
		src,
		"""module main;

pub fn main() nothrow -> Int {
	return 0;
}
""",
	)
	out_ir = tmp_path / "out.ll"
	result = subprocess.run(
		cmd + ["-M", str(tmp_path), str(src), "--target-word-bits", str(host_word_bits()), "--emit-ir", str(out_ir), "--json"],
		text=True,
		capture_output=True,
		env=env,
		cwd=tmp_path,
		timeout=sanitizer_timeout(180),
	)
	assert "ModuleNotFoundError" not in result.stderr, result.stderr
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert out_ir.exists()


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_driftc_unzipped_pex_cache_resolves_root_from_scie_argv0_symlink(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""Without SCIE, the symlinked SCIE_ARGV0 launcher path is resolved to the install root."""
	link = tmp_path / "current"
	link.symlink_to(_shared_deploy_dist)
	cmd, env = _unzipped_pex_launch(link / "bin" / "driftc", tmp_path, _shared_scie_base)
	del env["SCIE"]
	result = subprocess.run(cmd + ["--version"], text=True, capture_output=True, env=env, cwd=tmp_path, timeout=sanitizer_timeout(180))
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert result.stdout.startswith("driftc ")


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_drift_runs_from_unzipped_pex_cache(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path,
) -> None:
	"""bin/drift booted from the unzipped PEX cache resolves lib/compiler."""
	cmd, env = _unzipped_pex_launch(_shared_deploy_dist / "bin" / "drift", tmp_path, _shared_scie_base)
	result = subprocess.run(cmd + ["author", "--help"], text=True, capture_output=True, env=env, cwd=tmp_path, timeout=sanitizer_timeout(180))
	assert "ModuleNotFoundError" not in result.stderr, result.stderr
	assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert "drift author" in result.stdout


@_skip_no_pex
@_skip_deploy_disabled
@pytest.mark.parametrize("tool", ["driftc", "drift"])
def test_pex_unzipped_pex_cache_without_scie_env_fails_loudly(
	tmp_path: Path, _shared_deploy_dist: Path, _shared_scie_base: Path, tool: str,
) -> None:
	"""No argv[0] fallback: without the launcher's SCIE variables the entry refuses clearly."""
	cmd, env = _unzipped_pex_launch(_shared_deploy_dist / "bin" / tool, tmp_path, _shared_scie_base)
	del env["SCIE"]
	del env["SCIE_ARGV0"]
	result = subprocess.run(cmd + ["--version"], text=True, capture_output=True, env=env, cwd=tmp_path, timeout=sanitizer_timeout(180))
	assert result.returncode == 1, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert f"error: {tool}: cannot locate the Drift install root" in result.stderr
	assert "ModuleNotFoundError" not in result.stderr


# ---------------------------------------------------------------------------
# Deploy interpreter: the deploy steps run the interpreter that runs the
# deploy (sys.executable) and that interpreter's pex (`python -m pex`).  They
# used to hard-code `<repo_root>/.venv/bin/{pex,python3}`, so a deploy run by
# any other Python (a CI image venv, a system Python) failed or silently used
# a different interpreter.  These tests deploy from a checkout that has no
# .venv at all.
# ---------------------------------------------------------------------------


def _checkout_without_venv(tmp_path: Path) -> Path:
	"""A checkout of ROOT with no .venv.

	Top-level entries are symlinked, except stdlib/, which is copied: the
	stdlib package's source content id refuses sources that resolve outside
	the checkout.
	"""
	checkout = tmp_path / "checkout"
	checkout.mkdir()
	for entry in ROOT.iterdir():
		if entry.name == "stdlib":
			shutil.copytree(entry, checkout / entry.name)
		elif entry.name != ".venv":
			(checkout / entry.name).symlink_to(entry)
	assert not (checkout / ".venv").exists()
	return checkout


@_skip_no_pex
@_skip_deploy_disabled
def test_pex_build_from_checkout_without_venv_uses_running_interpreter(
	tmp_path: Path, _shared_scie_base: Path,
) -> None:
	"""driftc/drift PEX build without a checkout .venv, for the running Python's version."""
	checkout = _checkout_without_venv(tmp_path)
	dist = tmp_path / "dist"
	driftc = build_driftc_pex(checkout, dist)
	drift = build_drift_pex(checkout, dist)
	assert not (checkout / ".venv").exists()

	want = f"{sys.version_info.major}.{sys.version_info.minor}"
	probe = "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
	for launcher, dep in ((driftc, "lark"), (drift, "cryptography")):
		env = _pex_run_env(_shared_scie_base)
		env["HOME"] = str(tmp_path / "home")
		env["PEX_ROOT"] = str(tmp_path / "pex-root")
		env["PEX_INTERPRETER"] = "1"
		result = subprocess.run([str(launcher), "-c", f"import {dep}; {probe}"], text=True, capture_output=True, env=env, cwd=tmp_path, timeout=sanitizer_timeout(180))
		assert result.returncode == 0, f"{launcher}: stdout={result.stdout}\nstderr={result.stderr}"
		assert result.stdout.strip().splitlines()[-1] == want


@_skip_deploy_disabled
def test_stdlib_package_build_from_checkout_without_venv(tmp_path: Path) -> None:
	"""The stdlib package step compiles with the running interpreter, no checkout .venv."""
	checkout = _checkout_without_venv(tmp_path)
	stage = tmp_path / "stage"
	stage.mkdir()
	dmp, sci = build_stdlib_package(checkout, stage, "0.0.0-test")
	assert dmp == stage / "std.dmp"
	assert dmp.is_file() and dmp.stat().st_size > 0
	assert sci.startswith("sha256:")
	assert not (checkout / ".venv").exists()


@pytest.mark.parametrize("step", ["build_driftc_pex", "build_drift_pex"])
def test_pex_step_without_pex_refuses_naming_the_running_interpreter(tmp_path: Path, step: str) -> None:
	"""Missing pex: the refusal names the deploy interpreter and how to install pex for it."""
	checkout = _checkout_without_venv(tmp_path)
	venv = tmp_path / "bare-venv"
	subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=sanitizer_timeout(120))
	python = venv / "bin" / "python3"
	env = dict(os.environ)
	for key in ("PYTHONSAFEPATH", "VIRTUAL_ENV", "PYTHONHOME"):
		env.pop(key, None)
	env["PYTHONPATH"] = str(ROOT)
	dist = tmp_path / "dist"
	code = f"from pathlib import Path; from tools.deploy.steps.pex import {step}; {step}(Path({str(checkout)!r}), Path({str(dist)!r}))"
	result = subprocess.run([str(python), "-c", code], text=True, capture_output=True, env=env, cwd=tmp_path, timeout=sanitizer_timeout(120))
	assert result.returncode == 1, f"stdout={result.stdout}\nstderr={result.stderr}"
	assert f"error: pex is not installed for the Python running the deploy ({python})" in result.stderr, result.stderr
	pex_req = read_pinned_version(ROOT, "pex")
	assert f"{python} -m pip install '{pex_req}'" in result.stderr, result.stderr
	assert ".venv" not in result.stderr, result.stderr
	assert not dist.exists()


def test_pex_missing_hint_quotes_interpreter_path_with_space(tmp_path: Path) -> None:
	"""Missing pex: for an interpreter path with a space the install hint is a correctly quoted command."""
	import shlex

	checkout = _checkout_without_venv(tmp_path)
	venv = tmp_path / "bare venv"
	subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=sanitizer_timeout(120))
	python = venv / "bin" / "python3"
	env = dict(os.environ)
	for key in ("PYTHONSAFEPATH", "VIRTUAL_ENV", "PYTHONHOME"):
		env.pop(key, None)
	env["PYTHONPATH"] = str(ROOT)
	dist = tmp_path / "dist"
	code = f"from pathlib import Path; from tools.deploy.steps.pex import build_driftc_pex; build_driftc_pex(Path({str(checkout)!r}), Path({str(dist)!r}))"
	result = subprocess.run([str(python), "-c", code], text=True, capture_output=True, env=env, cwd=tmp_path, timeout=sanitizer_timeout(120))
	assert result.returncode == 1, f"stdout={result.stdout}\nstderr={result.stderr}"
	pex_req = read_pinned_version(ROOT, "pex")
	hints = [line.strip() for line in result.stderr.splitlines() if " -m pip install " in line]
	assert len(hints) == 1, result.stderr
	assert hints[0] == f"{shlex.quote(str(python))} -m pip install '{pex_req}'", result.stderr
	assert shlex.split(hints[0]) == [str(python), "-m", "pip", "install", pex_req], result.stderr
