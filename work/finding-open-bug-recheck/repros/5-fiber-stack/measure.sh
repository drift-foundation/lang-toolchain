#!/bin/sh
# Peak fiber stack use, normal and DRIFT_DEBUG=1 lanes. Usage: sh measure.sh   (needs TMPDIR)
set -u
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../../../.." && pwd); run="$here/../run.sh"
out="$TMPDIR/recheck/stack"; mkdir -p "$out"
clang -O1 -Wall -shared -fPIC -o "$out/stackpaint.so" "$here/stackpaint.c" -ldl || exit 2
fx="$root/lang/tests/codegen/e2e"
fixtures="std_regex_stress_adversarial std_regex_stress_compile_growth std_crypto_hkdf_sha256_vectors std_crypto_chacha20_poly1305_vectors codec_gzip_round_trip treemap_remove_cases std_log_context_nested_scopes std_net_tcp_stress_connections std_json_canonical std_json_encode_determinism_deep_mixed_snapshot std_time_iso_parse_format"
build() { # name source lane
	if [ "$3" = debug ]; then export DRIFT_DEBUG=1; else unset DRIFT_DEBUG; fi
	log=$(BUILD_ONLY=1 sh "$run" "$2" 2>&1); d=$(basename "$(dirname "$2")")
	mv "$TMPDIR/recheck/$d-$(basename "$2" .drift)" "$out/$1.$3" 2>/dev/null || { echo "BUILD FAILED $1 $3"; echo "$log"; }
	unset DRIFT_DEBUG
}
probe() { # label binary
	r=$(LD_PRELOAD="$out/stackpaint.so" timeout 120 "$2" 2>&1 >/dev/null); rc=$?
	echo "$1 rc=$rc $(echo "$r" | grep -o 'spawned=.*' || echo '(no report: process died)')"
}
for lane in normal debug; do
	build json_ops "$here/json_ops.drift" $lane
	build service_handler "$here/service_handler.drift" $lane
	for f in $fixtures; do build $f "$fx/$f/main.drift" $lane; done
	probe "$lane service_handler" "$out/service_handler.$lane"
	for op in parse encode canonical clone; do for d in 1 32 64 128; do
		export OP=$op DEPTH=$d; probe "$lane json_ops op=$op depth=$d" "$out/json_ops.$lane"; unset OP DEPTH
	done; done
	for f in $fixtures; do probe "$lane fixture $f" "$out/$f.$lane"; done
	# Without the shim: deepest document each operation survives on a default 256 KiB fiber.
	for op in parse encode canonical clone; do
		lo=1; hi=20000
		while [ $((hi - lo)) -gt 1 ]; do
			m=$(((lo + hi) / 2))
			if UNBOUNDED=1 OP=$op DEPTH=$m timeout 60 "$out/json_ops.$lane" >/dev/null 2>&1; then lo=$m; else hi=$m; fi
		done
		UNBOUNDED=1 OP=$op DEPTH=$hi "$out/json_ops.$lane" >/dev/null 2>&1; rc=$?
		echo "$lane json_ops op=$op unbounded: deepest ok=$lo, depth $hi exits rc=$rc"
	done
done
