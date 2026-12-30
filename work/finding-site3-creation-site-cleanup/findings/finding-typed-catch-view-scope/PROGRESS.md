# Progress

2026-12-24: filed with repro and code path. Queued behind parent slice 2. No code written.

2026-12-25: the plan now says how the view is registered, since the parent's arm scope is owner-only (fourth review of the parent, note 1).

2026-12-28: parent slice 2 is written: the arm scope is `_open_catch_arm` / `_close_catch_arm` in `hir_to_mir.py`, the set is
`MirFunc.owner_slots`. The view is still registered at its first use; the finding stays open.

2026-12-30: **resolved** as `PLAN.md` proposes: `_open_catch_arm` makes the view after the error's slot and registers it there as a second owner slot; the borrow site only looks it up. A lambda that
captured the binder makes its own at the start of its body. Done with `work/finding-lambda-in-catch-arm-uses-binder`. Pinned in `lang/tests/driver/test_lambda_uses_catch_binder.py` (`first_borrow_*`,
`borrow_*`). The leak of the expression form (step 5) is covered by the program of `lang/tests/memcheck/test_lambda_uses_catch_binder.py`, which the owner runs.
