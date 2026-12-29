#!/usr/bin/env bash
# Sweep stale Drift scratch. Match session_root() in lang/test_support/drift_tmp.py.
# Shared TMPDIR buckets may also contain other tools' session-* directories.

set -euo pipefail

MINUTES=360
APPLY=0
DRIFT_BASE="/tmp/drift/ttl/1d"  # drift-tmp-root-audit: allow Drift's daily scratch bucket
BASE="${TMPDIR:-/tmp}"
if [[ "$BASE" -ef /tmp ]]; then
	BASE="$DRIFT_BASE"
fi

usage() {
	cat <<EOF_HELP
Usage: $(basename "$0") [--apply] [--minutes N] [--base DIR]

Sweep Drift session scratch directories (default parent: $BASE).

Options:
  --apply         Delete matching directories. By default only list them.
  --minutes N     Only consider directories older than N minutes (default 360).
  --base DIR      Override the parent directory.
  -h, --help      Show this help.

In a shared TMPDIR only drift-session-PID-STAMP matches. Drift's daily
bucket and dedicated --base directories also admit session-PID-STAMP.
EOF_HELP
}

while [[ $# -gt 0 ]]; do
	case "$1" in
		--apply) APPLY=1; shift ;;
		--minutes) MINUTES="$2"; shift 2 ;;
		--base) BASE="$2"; shift 2 ;;
		-h|--help) usage; exit 0 ;;
		*) echo "unknown arg: $1" >&2; usage; exit 2 ;;
	esac
done

if [[ ! -d "$BASE" ]]; then
	echo "[drift-janitor] base dir does not exist: $BASE (nothing to do)"
	exit 0
fi

BASE=$(realpath -e -- "$BASE")

# Only direct children, never symlinks. Keep the shared-bucket restriction
# even if --base names the current TMPDIR through another spelling.
prefix='(drift-)?session'
if [[ "$BASE" -ef /tmp || ( "$BASE" -ef "${TMPDIR:-/tmp}" && ! "$BASE" -ef "$DRIFT_BASE" ) ]]; then
	prefix='drift-session'
fi
matches=(-xdev -mindepth 1 -maxdepth 1 -regextype posix-extended -type d -regex ".*/$prefix-[0-9]+-[0-9]+" -mmin "+$MINUTES" -prune)

if [[ "$APPLY" -eq 1 ]]; then
	echo "[drift-janitor] APPLY mode: deleting Drift sessions under $BASE older than $MINUTES min"
	find "$BASE" "${matches[@]}" -exec rm -rf -- {} +
	echo "[drift-janitor] done"
else
	echo "[drift-janitor] DRY-RUN: would delete the following (use --apply to remove):"
	find "$BASE" "${matches[@]}" -print
fi
