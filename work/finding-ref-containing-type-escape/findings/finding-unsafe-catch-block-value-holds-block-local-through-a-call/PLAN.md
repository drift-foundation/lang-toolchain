# Plan

Proposed, not implemented.

1. Regression first, in `lang/tests/driver/test_ref_containing_escape.py` next to the block-value cases: the
   program of `FINDING.md` and its `catch` arm twin are rejected by a check-only run and by a compile, with
   message and position; valid twins (the value holds a local outside the block; the value is used inside the
   block) compile and run 42. Compiler flag `--allow-unsafe` for the `unsafe` form.
2. In `lang/driftc/stage1/ref_origins.py`, `_eval_inner`: call `_leave_block(expr, result, origin)` before the
   scope is popped, for `HUnsafeExpr` and for each arm of `HTryExpr`.
3. Run `lang/tests/driver/test_block_value_ownership.py` in full and the e2e cases `unsafe_expr_basic`,
   `try_expr_catch_value`, `try_expr_binder`, `catch_arm_match_binder`; decide the open question on two
   messages with the owner.

Affected files: `lang/driftc/stage1/ref_origins.py`, `lang/tests/driver/test_ref_containing_escape.py`,
`doc/history.md`. User-visible (a program that compiled is rejected): within 0.41.0 as part of the same
unreleased rule, or a minor bump if it lands after the release.
