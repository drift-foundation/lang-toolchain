#!/bin/sh
# Build one repro and run it. Usage, from the repository root:
#   sh work/finding-open-bug-recheck/repros/run.sh work/finding-open-bug-recheck/repros/<n>-<slug>/<name>.drift [extra driftc args...]
# Environment: TMPDIR (required), PY (default: image venv), DRIFT_DEBUG=1 for the debug lane.
# BUILD_ONLY=1 stops after the compile.
# Artifacts go under $TMPDIR, never in the checkout. Always exits 0 unless the setup is broken:
# read the "compile rc" and "run rc" lines.
set -u
: "${TMPDIR:?}"
src=$(realpath "$1"); shift
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
export DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"
export PYTHONPATH="$root"
out="$TMPDIR/recheck"
mkdir -p "$DRIFT_TMP_ROOT" "$out"
bin="$out/$(basename "$(dirname "$src")")-$(basename "$src" .drift)"
rm -f "$bin"
mod=$(sed -n 's/^module \([A-Za-z0-9_.]*\);.*/\1/p' "$src" | head -1)
cd "$root" || exit 2
"${PY:-/opt/drift-venv/bin/python3}" -m lang.driftc.driftc --dev --stdlib-root stdlib "$src" --entry "$mod::main" -o "$bin" "$@"
echo "compile rc=$?"
[ -n "${BUILD_ONLY:-}" ] && exit 0
if [ -x "$bin" ]; then
	timeout 60 "$bin"
	echo "run rc=$?"
fi
