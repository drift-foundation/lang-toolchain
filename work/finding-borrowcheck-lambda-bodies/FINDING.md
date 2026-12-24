# Finding: the borrow checker never checks lambda bodies

LANGUAGE_BUG. Job 00K item 1a (`work/finding-open-bug-recheck/PROGRESS.md`). Observed on 7e5ac403.

- `work/finding-open-bug-recheck/repros/1-boxed-callback-captures/a1_use_after_move_in_body.drift`: compiles; destroy, then
  "String tombstone observed", abort 134. Control `a1_control_named_fn` is rejected (E-AU...).
- `a2_write_while_borrowed_in_body`: compiles, reads freed memory. Control rejected.
- `a3_use_after_move_immediate_lambda`: immediate lambdas too.
- Expected (§1.3, §4.13): rejected.
- Confirmed: `borrow_checker_pass.py::_visit_expr` handles HLambda by applying capture moves and returning; the
  BorrowChecker loops in `driftc.py` (labels borrow_check, borrow_check_cli) iterate typed source functions only;
  the hidden-lambda worklist re-runs only `validate_lambdas_non_retaining`.
- Refactor trigger to rule on: "Consolidate borrow-checker walkers" (escape through a closure capture).
