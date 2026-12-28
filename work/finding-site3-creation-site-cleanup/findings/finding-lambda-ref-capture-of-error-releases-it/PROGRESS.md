# Progress

2026-12-27: filed by the implementer of slice 1 with two repros, seen on the source commit, on the reviewed checkpoint and on the
slice-1 candidate. No code written. Independent of the parent's slices, though slice 2 (catch-arm owner scope) touches the binder's
cleanup; it can be promoted to a top-level finding.

2026-12-27, later: **closed, fixed directly in the parent's slice 1** (its revision after the fifth review, which asked for it:
the parent's capture resolution had made the defect reachable through a catch binder). What was found, against this folder's
`FINDING.md`:

- **Confirmed** cause, wider than filed: for every explicit reference capture (`captures(&x)`, `captures(&mut x)`) the driver typed
  the hidden lambda's environment field and its local for `x` with the type of `x` itself, where both hold the address of `x`. The
  lambda's prologue stored the address into that local and registered it for destruction. For an `Error` that is the release seen
  here; for a `String`, and for a struct with a `String` field, the compiler stopped in clang (a retain, or a field read, of a
  pointer). A `Cell`, which the existing tests use, needs no destruction and so showed nothing.
- Fix: `lang/driftc/driftc.py` (hidden-lambda lowering) gives the field and the local the reference type before the prologue;
  `lang/driftc/stage2/hir_to_mir.py` (`_emit_lambda_capture_prologue`) stores the field as it is and registers no destruction for
  such a local, and the two places that infer the type of a read of a captured name read through the reference for explicit captures
  as they did for implicit ones.
- Pins: `lang/tests/driver/test_param_declared_binding_ids.py`,
  `test_reference_capture_of_a_catch_binder_runs_in_both_forms` and
  `test_reference_capture_borrows_and_the_enclosing_function_keeps_ownership`; both repros of `FINDING.md` are functions of their
  source (`stmt_ref` and `expr_ref` for the binder, `local_ref` for the ordinary local), next to a `String`.
- Not measured: memcheck and ASAN on those tests (the owner's lanes).
