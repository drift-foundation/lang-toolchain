#!/bin/sh
# Verification gate for Baton Jobs on drift-lang.
#
# Run from any directory as `sh tools/baton/verify.sh`; it works on the
# checkout that contains it. Job usage:
#   --verification sh --verification tools/baton/verify.sh
#
# Environment it relies on (the drift-lang team worker image):
#   /opt/drift-venv       project venv (requirements.txt + pex); its Python is run
#                         directly, nothing is linked into the checkout
#   /opt/drift-pex-root   pex cache warmed at image build (Python download, wheels)
#   clang, zlib1g-dev
#
# The deploy steps under test take Python and pex from the interpreter running
# them (sys.executable, `python -m pex`), so running pytest with the image venv
# Python is all the PEX build needs. The runtime archives are built the way
# `just runtime-libs` builds them, with the same Python.
#
# The gate runs with a whitelisted environment: HOME and XDG_CACHE_HOME are
# small noexec memory filesystems and the image is read-only, so everything pex
# writes goes under $TMPDIR (disk-backed, executable). The warmed cache is copied
# there first so the Python download is not repeated; resolving wheels still
# reaches the package index.
set -eu

: "${TMPDIR:?TMPDIR must name a writable, disk-backed scratch directory}"
if [ ! -d /opt/drift-venv ] || [ ! -d /opt/drift-pex-root ]; then
	echo "verify.sh: /opt/drift-venv or /opt/drift-pex-root missing; run in the drift-lang worker image" >&2
	exit 2
fi

repo_root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$repo_root"

PEX_ROOT="$TMPDIR/pex"
XDG_CACHE_HOME="$TMPDIR/cache"
export PEX_ROOT XDG_CACHE_HOME
mkdir -p "$PEX_ROOT" "$XDG_CACHE_HOME"
cp -a /opt/drift-pex-root/. "$PEX_ROOT"/
df -h "$TMPDIR"

python=/opt/drift-venv/bin/python3
clang_bin=$(command -v clang || true)
if [ -z "$clang_bin" ]; then
	echo "verify.sh: clang not found" >&2
	exit 2
fi
DRIFT_RUNTIME_CLANG="$clang_bin" PYTHONPATH=. "$python" -c "from pathlib import Path; import os; from lang.language_runtime import build_runtime_archive; root=Path('.').resolve(); clang=os.environ['DRIFT_RUNTIME_CLANG']; [print(build_runtime_archive(root, clang=clang, variant=v)) for v in ('default','debug','asan','alloc_track')]"
PYTHONPATH=. exec "$python" -m pytest -n8 lang/tests/driver/test_deploy_pex_scie.py tools/deploy
