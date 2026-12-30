# Progress

**2026-12-29: filed, open.** Filed during the fifth correction turn of Job 01W. Not fixed there: the form has a
rule of another owner (the borrow checker's `E_BORROW_OUTLIVES_BLOCK`), the interaction of the two rules is an
open question, and the existing test file for these blocks could not be run in full within the turn. The
`match` arm form of the same gap is fixed in that turn. Listed under "Not covered" in the Job's
`doc/history.md` section.

**2026-12-30: closed, fixed directly.** Fixed in the sixth correction turn of Job 01W, on the owner's decision
(start note of that turn: apply the block rule to the value of a `catch` arm and of an `unsafe` expression).

- Root cause as filed: the origin analysis did not judge the value of these two forms when it left the block.
- Fix: `lang/driftc/stage1/ref_origins.py`, `_eval_inner`: `_leave_block` is called for the value of an
  `HUnsafeExpr` and of each `HTryExpr` arm. The plan's step 2 was not enough by itself: a temporary that the
  value of these two forms makes lives on in the scope around the block (existing behaviour, pinned by
  `test_block_value_ownership.py`), so the value is evaluated with `_eval_block_value`, which records that scope
  for its temporaries; a temporary made by a statement of the block ends with the block and is rejected.
- The open question of `FINDING.md` (two rules for one form): the block rule reports first, because the origin
  analysis runs before the borrow checker; the borrow checker's `E_BORROW_OUTLIVES_BLOCK` code is left in place
  and no in-tree program reaches it any more in the cases its test pins. A local already reported by a store
  inside the block is not reported a second time by the block rule.
- Regression tests: `lang/tests/driver/test_ref_containing_escape.py`, the cases
  `test_value_of_a_catch_arm_or_an_unsafe_expression_*` (rejected by check-only and by compile, valid
  companions that run 42), including the safe-code program of the sixth review
  (`try boom(true) catch { val b = [42, 1, 2]; first(b) }`).
- Existing test changed with the owner's approval: `test_wrong_block_values_are_rejected` in
  `lang/tests/driver/test_block_value_ownership.py` expects the analysis's messages for its eight programs.
- Recorded in the parent `PROGRESS.md` and in the Job's `doc/history.md` section; the "Not covered" entry is
  removed there.

**2026-12-30, correction of the closing entry above (seventh correction turn of Job 01W).** The entry above
said the form was closed. It was not: the seventh review showed that the binder of an expression-form `catch`
arm (`catch e { .. }`, `catch Failed(e) { .. }` in a `try` expression) was not a local of the arm for the
analysis. `HTryExprArm` carries the binder's name and no binding id, so the binder was never declared; a
binding that is not declared is taken for a variable of an enclosing function, which outlives every local. So
`val g = try f() catch e { wrap(e) };` and `catch e { r = wrap(e); 5 }` were accepted and read the freed error
(the store rule had the same gap; the block rule of the sixth turn judged the value but could not see the
binder as a local).

- Fix: `lang/driftc/stage1/ref_origins.py`. `_FnPass.__init__` finds the binding of each arm's binder
  (`_find_try_arm_binder`: the binding of a use of the name inside the arm that no declaration inside the arm
  accounts for), adds it to `declared`, and the `HTryExpr` case of `_eval_inner` declares it in the scope of
  the arm. The same code runs for a lambda body, which has a pass of its own.
- A binder that the arm never uses has no binding to find and needs none: nothing can refer to it.
- Owner ruling in the start note of the turn: `catch Failed(e) { sames(e.note) }` (a reference to a field of
  the binder, handed back by a call) is rejected, consistent with the borrow checker's rejection of
  `&e.note`. Pinned.
- Regression tests: `lang/tests/driver/test_ref_containing_escape.py`,
  `test_reference_to_the_binder_of_a_catch_arm_that_leaves_the_arm_is_rejected` (check-only) and
  `.._is_rejected_by_a_compile` (eight programs each, two of them in a lambda body), valid companions in
  `test_binder_of_a_catch_arm_used_inside_the_arm_compiles_and_runs`.
- The borrow checker's `E_BORROW_OUTLIVES_BLOCK` rule stays (owner decision L2 of the same note); what it says
  by itself is pinned by `lang/tests/driver/test_borrow_block_value_rule.py`.

**State: closed, fixed directly, with the binder case included.**
