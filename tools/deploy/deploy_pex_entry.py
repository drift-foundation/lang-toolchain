#!/usr/bin/env python3
# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
Deploy-time PEX entry point for the drift CLI.

This module is the console_script entry point baked into the PEX --scie eager
executable that ships as bin/drift in a deployed Drift distribution.

It resolves the deploy tree layout relative to the scie launcher's real path
($SCIE, symlinks resolved; never sys.argv[0], which is the unzipped PEX cache),
configures the environment, then dispatches to the appropriate handler:

  drift deploy ...  → tools.drift_deploy.drift_deploy.run()
  drift <other> ... → lang.drift.cli.main()

Resource layout assumed (relative to the executable at <dist>/bin/drift):

  <dist>/lib/compiler/     — compiler Python sources (lang/ tree)

The PEX itself bundles the Python interpreter (--scie eager), third-party
dependencies (cryptography, zstandard), and the tools.drift_deploy /
tools.drift_author / tools.drift_doc packages (the latter two reached
indirectly through lang/drift/cli.py dispatchers for `drift author` and
`drift doc`).  The compiler sources in lib/compiler/ provide the
lang.drift.* CLI modules and deferred imports used by drift deploy at
runtime.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def _resolve_dist_root() -> Path:
	"""Return the deploy tree root from the scie launcher's real path.

	The deployed bin/drift is a PEX --scie eager executable.  The scie
	launcher (scie-jump) exports its own absolute path as `SCIE` and the
	name it was invoked as as `SCIE_ARGV0`.  `sys.argv[0]` is NOT the
	launcher: when pex boots from its unzipped cache it is
	`$PEX_ROOT/unzipped_pexes/<n>/<hash>`, so a root derived from it has no
	`lib/compiler` and the compiler import fails.  Symlinks
	(`<dest>/current -> drift-VERSION/`) are resolved, so the root is the
	real versioned install directory.
	"""
	launcher = os.environ.get("SCIE", "")
	if not launcher:
		# SCIE_ARGV0 is the invocation name; a bare name was found on PATH.
		argv0 = os.environ.get("SCIE_ARGV0", "")
		if argv0 and os.sep not in argv0:
			argv0 = shutil.which(argv0) or ""
		launcher = argv0
	if not launcher:
		print("error: drift: cannot locate the Drift install root: the scie launcher exported neither SCIE nor SCIE_ARGV0", file=sys.stderr)
		sys.exit(1)
	dist_root = Path(os.path.realpath(launcher)).parent.parent
	if not (dist_root / "lib" / "compiler").is_dir():
		print(f"error: drift: launcher {launcher} is not inside a Drift install tree (missing {dist_root / 'lib' / 'compiler'})", file=sys.stderr)
		sys.exit(1)
	return dist_root


def main() -> None:
	# Resolve the deploy tree root from the scie launcher's real path.
	dist_root = _resolve_dist_root()

	# Prepend compiler sources to sys.path so lang.* is importable.
	compiler_lib = str(dist_root / "lib" / "compiler")
	if compiler_lib not in sys.path:
		sys.path.insert(0, compiler_lib)

	# Remove CWD from sys.path to prevent ambient module shadowing.
	cwd = os.path.realpath(os.getcwd())
	sys.path = [p for p in sys.path if os.path.realpath(p) != cwd]
	# Re-insert compiler_lib in case it was the CWD.
	if compiler_lib not in sys.path:
		sys.path.insert(0, compiler_lib)

	# Dispatch: "drift deploy ..." → tools.drift_deploy, everything else → lang.drift.cli.
	if len(sys.argv) > 1 and sys.argv[1] == "deploy":
		from tools.drift_deploy.drift_deploy import run
		# Strip "deploy" from argv so drift_deploy sees its own flags.
		sys.argv = [sys.argv[0] + " deploy"] + sys.argv[2:]
		sys.exit(run())
	else:
		from lang.drift.cli import main as cli_main
		sys.exit(cli_main(sys.argv[1:]))


if __name__ == "__main__":
	main()
