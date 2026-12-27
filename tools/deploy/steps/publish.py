# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
Deploy step: publish the staged distribution with one rename; never replace.

Publishes the staged tree as a flat layout directly under DEST
(bin/, lib/, doc/, examples/).  No partial tree is ever exposed.
"""

from __future__ import annotations

import json
from pathlib import Path

from tools.deploy.steps.metadata import DeployMetadata


def generate_manifest(dist: Path, meta: DeployMetadata) -> None:
	"""Write lib/manifest.json into the staged distribution.

	Emits the dual-runtime ``runtimes`` map alongside the legacy
	``runtime_variants`` list.  The orchestrator capability check keys on
	``runtimes.normal.lib`` and ``runtimes.debug.lib`` to verify the staged
	toolchain supports both lanes; both entries must reference files that
	actually exist on disk relative to the distribution root.

	Vocabulary contract (do not deviate):
	  - external lane name "normal"      → on-disk variant subdir "default"
	    + unsuffixed archive ``libdrift_rt_abi<N>.a``
	  - external lane name "debug"       → on-disk variant subdir "debug"
	    + ``_debug``-infix archive ``libdrift_rt_debug_abi<N>.a``
	"""
	from tools.deploy.steps.bundle import RUNTIME_VARIANTS

	from lang.language_runtime import runtime_archive_name
	bundled_variants = [
		v for v in RUNTIME_VARIANTS
		if (dist / "lib" / "runtime" / v / runtime_archive_name(v)).exists()
	]

	# Build the dual-runtime map.  Each lane's ``lib`` is a path relative to
	# the distribution root so the manifest stays valid under arbitrary
	# install prefixes; the orchestrator capability check resolves it
	# against the staged toolchain root.
	runtimes: dict[str, dict[str, str]] = {}
	# external "normal" lane → on-disk "default" variant subdir.
	normal_rel = Path("lib") / "runtime" / "default" / runtime_archive_name("default")
	if (dist / normal_rel).exists():
		runtimes["normal"] = {"lib": str(normal_rel)}
	# external "debug" lane → on-disk "debug" variant subdir, _debug-infix archive.
	debug_rel = Path("lib") / "runtime" / "debug" / runtime_archive_name("debug")
	if (dist / debug_rel).exists():
		runtimes["debug"] = {"lib": str(debug_rel)}

	manifest = {
		"driftc_version": meta.driftc_version,
		"runtime_abi_version": meta.abi_version,
		"git_commit": meta.git_commit_full,
		"build_utc": meta.build_utc,
		"host_platform": meta.host_platform,
		"host_arch": meta.host_arch,
		"entrypoint": "pex-scie-eager",
		"runtime_variants": bundled_variants,
		"runtimes": runtimes,
	}

	out_path = dist / "lib" / "manifest.json"
	out_path.parent.mkdir(parents=True, exist_ok=True)
	out_path.write_text(
		json.dumps(manifest, indent=2) + "\n",
		encoding="utf-8",
	)


class DestinationNotEmpty(Exception):
	"""``--dest`` exists and is not an empty directory: the deploy refuses it."""


def check_dest_is_new(dest: Path) -> None:
	"""Refuse a deploy destination that already holds anything.

	A deploy only ever creates its destination: *dest* must not exist, or must
	be an empty directory (the build orchestrator creates each run's toolchain
	directory empty before deploying into it).  Anything else -- a previous
	toolchain, a parent directory holding other trees, a file -- is refused
	before anything is built, moved or deleted.  Replacing an old toolchain is
	the owner's explicit step: remove or rename it, then deploy.
	"""
	if not dest.exists() and not dest.is_symlink():
		return
	if dest.is_dir() and not dest.is_symlink() and not any(dest.iterdir()):
		return
	if dest.is_dir() and not dest.is_symlink():
		entries = sorted(p.name for p in dest.iterdir())
		shown = ", ".join(entries[:8]) + (", ..." if len(entries) > 8 else "")
		held = f"it already holds: {shown}"
	elif dest.is_symlink():
		held = "it is a symlink"
	else:
		held = "it exists and is not a directory"
	raise DestinationNotEmpty(
		f"refusing --dest {dest}: {held}. A deploy never replaces or deletes "
		f"anything; point --dest at a new directory (for example "
		f"~/opt/drift/staged/toolchain/drift-<version>+abi<N>), or remove or "
		f"rename the existing one yourself first."
	)


def publish_flat(dist: Path, dest: Path) -> None:
	"""Publish the staged distribution flat at *dest* with one rename.

	The staged tree in *dist* is renamed to *dest* so that bin/, lib/,
	doc/ etc. live immediately under *dest* with no inner versioned
	subdirectory or ``current`` symlink.  No partial tree is ever exposed.

	*dest* must not exist or must be an empty directory
	(:func:`check_dest_is_new`); rename(2) replaces an empty directory
	atomically.  Nothing existing is ever replaced or deleted.
	"""
	check_dest_is_new(dest)
	dest.parent.mkdir(parents=True, exist_ok=True)
	dist.rename(dest)
	print(f"[deploy] published: {dest}", flush=True)
