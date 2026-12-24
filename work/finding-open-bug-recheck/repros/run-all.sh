#!/bin/sh
# Rebuild and rerun every repro of items 1-4 in the normal lane, plus the lane-sensitive ones with DRIFT_DEBUG=1.
# Usage, from the repository root (needs TMPDIR; about 16 minutes):
#   d=work/finding-open-bug-recheck/repros; sh $d/run-all.sh > $d/results.txt
# Each "### " header is the exact command that was run; run it from the repository root.
here=$(cd "$(dirname "$0")" && pwd) || exit 2
cd "$here/../../.." || exit 2
d=work/finding-open-bug-recheck/repros
filter() { grep -v '\[driftc\] link' | sed "s#$here/##g; s#$TMPDIR#\$TMPDIR#g"; }
one() { echo "### $1"; sh -c "$1" 2>&1 | filter; }
echo "# Run each command below from the repository root, with TMPDIR set. Diagnostic paths are shortened to be relative to $d/."
for f in $d/[1-4]*/*.drift; do one "sh $d/run.sh $f"; done
for f in $d/1*/b_escape_via_variant_ref.drift $d/3*/*.drift $d/4*/*.drift; do one "DRIFT_DEBUG=1 sh $d/run.sh $f"; done
