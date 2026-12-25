# Finding: no plan for testing Drift's memory and runtime safety as a whole

Research, plan only (Baton Job 00B, labels `later`, `rsrch`).

Drift promises memory safety for code without `unsafe`, and a well-behaved runtime (bounded stacks, fair carriers, a
checked FFI boundary). Today that promise is tested piecemeal: each fixed LANGUAGE_BUG adds a regression, and a few
lanes sweep wider. Nobody has mapped which defect classes are covered systematically and which are only covered by
the bugs we happened to find. The 0.40 soundness batch (00M, 00N, 00O–00T) shows the gaps are real: each of those
was a silent copy, double free or unchecked borrow that no existing lane caught.

## What exists (Confirmed, main 95f351c2)

- `lang/tests/memcheck/` (51 driver tests under Valgrind memcheck); `just test-memcheck`, `lang-memcheck-stdlib-pkg`.
- Ownership matrix: generated e2e fixtures (`lang/tests/codegen/e2e/__ownership_matrix__/_gen.py`) with
  `ownership-matrix-asan`, `-memcheck`, and the package (`pkgb`) variants.
- `lang/tests/ownership_corpus/`; the e2e corpus (~1400 cases) runnable under `DRIFT_ASAN` / `DRIFT_UBSAN` /
  `DRIFT_MEMCHECK` / `DRIFT_MASSIF` lanes (`tools/drift_test_run.py`).
- Fiber stack sizing and overflow: work/finding-fiber-stack-overflow-diagnostics (Job 005).
- No fuzzing of the parser, checker or runtime; no differential testing; no stress lane for carrier starvation.
