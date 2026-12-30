# Progress

2026-12-24: filed with repros and code path. Waiting for the owner's reading (`PLAN.md` step 1). No code written.

2026-12-30: **resolved** by the borrow checker rule in `borrow_checker_pass.py` (`_collect_caught_errors`): `rethrow` moves the error of the innermost arm, with or without a binder. Done with
`work/finding-lambda-in-catch-arm-uses-binder`, whose review required it, because a lambda can take the error now. Basis: spec 14.5.2, "Ownership moves back to unwinder"; the owner has not
confirmed the reading separately (`PLAN.md` step 1). Pinned in `lang/tests/driver/test_lambda_uses_catch_binder.py` (`rethrown_*`, `used_after_rethrow`).
