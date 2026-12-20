#!/bin/sh
# Verification gate for Baton Jobs on drift-lang.
#
# Run from any directory as `sh tools/baton/verify.sh`; it works on the
# checkout that contains it. Job usage:
#   --verification sh --verification tools/baton/verify.sh
#
# Environment it relies on (the drift-lang team worker image):
#   /opt/drift-venv       project venv (requirements.txt + pex), linked in as .venv
#   /opt/drift-pex-root   pex cache warmed at image build (Python download, wheels)
#   just, clang, zlib1g-dev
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

ln -sfn /opt/drift-venv .venv
just runtime-libs
PYTHONPATH=. exec .venv/bin/python -m pytest -n8 lang/tests/driver/test_deploy_pex_scie.py tools/deploy
