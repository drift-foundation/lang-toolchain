# Job brief: iterative `encode_canonical` and `clone_deep`

Read `FINDING.md` and the measurement scripts it cites. Log in `PROGRESS.md`. AGENTS.md applies (regression first:
the extended test must fail on the base in the debug lane).

- Make `encode_canonical` and `clone_deep` iterative (explicit work stack on the heap), like the parser. Audit the
  rest of `std.json` for other per-level recursion (encode, equality, drop of deep values, path lookups) and list
  what you find; fix any that overflows at depth 128 in the debug lane, report the others.
- Output unchanged: canonical bytes identical to today's for every existing json test vector (key order, escaping,
  number form); `clone_deep` structurally equal and independent.
- Tests: extend `lang/tests/driver/test_std_json_deep_input_fiber_no_signal.py` (owner-approved 2026-12-24) to
  encode_canonical and clone_deep on a spawned default fiber at depth 128 and at a deep unbounded depth (e.g. 2000),
  normal and `DRIFT_DEBUG=1`; no signal, correct result.
- Default fiber stack size unchanged (256 KiB).
- Version: minor in the 0.40.0 soundness batch, ABI 23; history entry. Gate + named test files only; list the
  memcheck/ASAN commands for the owner.
