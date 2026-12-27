#!/bin/sh
# Verification gate for Baton Jobs on drift-lang.
#
# Run from any directory as `sh tools/baton/verify.sh [PYTEST_PATH...]`; it
# works on the checkout that contains it. Optional arguments are extra pytest
# paths (relative to the checkout root), run in the same pytest invocation as
# the default set; with none, only the default set runs. Job usage:
#   --verification sh --verification tools/baton/verify.sh
#
# Environment it relies on (the drift-lang team worker image):
#   /opt/drift-venv       project venv (requirements.txt + pex); its Python is run
#                         directly, nothing is linked into the checkout
#   /opt/drift-pex-root   pex cache warmed at image build (Python download, wheels)
#   just, clang, zlib1g-dev
#
# The deploy steps under test take Python and pex from the interpreter running
# them (sys.executable, `python -m pex`), so running pytest with the image venv
# Python is all the PEX build needs. The runtime archives are built by
# `just runtime-libs` itself, with RUNTIME_LIBS_PYTHON set to the image venv
# Python; the recipe is the only place the archive build command is written.
#
# The gate runs with a whitelisted environment and a read-only image. HOME,
# TMPDIR, XDG_CACHE_HOME and PYTHONPYCACHEPREFIX are on the Run's disk-backed
# temp space and allow execution. PEX_ROOT and XDG_CACHE_HOME are pointed under
# $TMPDIR; the warmed pex cache is copied there first so the Python download is
# not repeated; resolving wheels still reaches the package index. DRIFT_TMP_ROOT
# is pointed under $TMPDIR too, so the tests' session temp root (compiled test
# programs, several GiB) stays out of the checkout: Baton counts every file in
# the checkout, git-ignored ones included, against its size ceiling.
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
DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"
export PEX_ROOT XDG_CACHE_HOME DRIFT_TMP_ROOT
mkdir -p "$PEX_ROOT" "$XDG_CACHE_HOME" "$DRIFT_TMP_ROOT"
cp -a /opt/drift-pex-root/. "$PEX_ROOT"/
df -h "$TMPDIR"

python=/opt/drift-venv/bin/python3
if ! command -v just >/dev/null 2>&1; then
	echo "verify.sh: just not found" >&2
	exit 2
fi
just RUNTIME_LIBS_PYTHON="$python" runtime-libs
# As many workers as this container may use CPUs (or DRIFT_TEST_JOBS).
jobs=$("$python" tools/pytest_jobs.py)
echo "verify.sh: $jobs pytest workers"
PYTHONPATH=. exec "$python" -m pytest -n"$jobs" lang/tests/driver/test_deploy_pex_scie.py tools/deploy tools/baton "$@"
