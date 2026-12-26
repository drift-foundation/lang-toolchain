# Progress

**Closed: resolved by the parent's change.** The review of the parent required it (skipped `assert`, `if` in a match arm).

- Match arms, `try` expression arms and `unsafe` expressions are now checked as control flow of their own (`_run_flow`, `_run_arm`), and what they
  borrow or move is joined into the state after them. The operands of casts, f-strings, asserts, index expressions, error constructors and map
  literals are visited. The repro is rejected with `cannot write to 'xs' while it is borrowed`.
- Pinned by `test_mutation_is_rejected_while_borrowed` and `test_mutation_is_accepted_without_a_live_borrow` in
  `lang/tests/driver/test_array_mutator_receiver_loan.py`.
- Remainder: moves in a `try` body, `../finding-move-in-try-not-seen-by-catch`. Lambda bodies stay with `work/finding-borrowcheck-lambda-bodies`.
