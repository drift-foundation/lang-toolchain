# Progress: the gdb lane ran no cases

Implementer-owned.

## 2026-12-25: lane repaired, lambda_captures is a strict known failure

No compiler, runtime or stdlib change, no version bump. The lane now finds its case and runs it under gdb. The case does
not pass: driftc emits no debug variables for parameters or lambda captures, and reports the lambda's file as
`<unknown>`. The owner ruled that this Job records that as a known failure and a separate compiler Job fixes it.

### Test edits

| File (under `lang/tests/gdb`) | Edit |
|---|---|
| `runner.py` | Root path fixed (`parents[3]`). An empty lane or an unknown case name is an error. Exit 77 when every case was skipped; the skip reason is in the summary. A gdb error now prints gdb's stderr. |
| `runner.py` | Reads an optional `known_failure.json` in a case directory. A pass fails the lane. So does a compile failure, or a gdb failure whose output does not match every pattern in the entry. |
| `lambda_captures/known_failure.json` | New, the only such entry. Holds the reason and three patterns: the lambda stop at `./<unknown>:N`, `info line` resolving to `main.drift`, and gdb finding no symbol `arr`. |
| `lambda_captures/gdb.txt` | Line 7 only: `info line *main` is now `info line main.drift:16` (owner ruling). gdb has no symbol `main` in this program, so the old command aborted the script. |
| `lambda_captures/main.drift` | Compiles again: `main` is `pub`, and `Point` gets a Copy implementation, at the end of the file so line 16 stays put. |
| `lambda_captures/expected.json` | Unchanged. |
| `test_gdb_runner.py` | New tests: discovery and loud skip without gdb, empty lane, unknown case, verdicts, known-failure strictness, the case compiles and runs. The smoke test runs every case and reports SKIPPED or XFAIL with the reason. |

`justfile`: `lang-gdb-test` passes `-rsx`, so pytest prints the skip or known-failure reason.

### For the compiler Job

- Fix the parameter and capture debug variables and the lambda's source file, then delete `known_failure.json`. A partial
  fix also fails the lane, because the entry's patterns stop matching.
- That alone may not make the case pass. The runner builds with `-O2`, and there gdb stops in `point_sum` before `add`
  and never in `point_ref_sum`. `gdb.txt` expects `add`, `point_sum`, `point_ref_sum`. With `DRIFT_DEBUG=1` the stops
  come in that order.

State: awaiting review.
