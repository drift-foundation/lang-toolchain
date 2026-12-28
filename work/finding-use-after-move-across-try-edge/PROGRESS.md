# Progress

Filed 2026-12-25 with a repro, from the Copy-aggregate bare-read fix (0.40.0).

**2026-12-27: fixed in 0.41.0, ABI 23; awaiting review.** LANGUAGE_BUG. Both repros still reproduced on the source commit `a65feec0`; both are now rejected in the catch block.

- **Root cause** (confirms the inference in `FINDING.md`): `_add_throw_exits` in `lang/driftc/borrow_checker_pass.py` gave the handlers the loans of the `try` body but not its moves.
- **Fix**: `_add_throw_point` carries the full state to the handlers from each point that can throw (a call whose call info says it can throw, after its operands; `throw`; `rethrow`). The `try` expression uses the same mechanism (`_visit_attempt`). A catch-all arm ends the propagation to outer handlers.
- **Alternatives** (`_visit_alternatives`): the branches of a ternary are checked from separate copies of the state after the condition and joined at their normal ends; each keeps its own throwing exits. The right operand of `and` / `or` is joined with the path that skips it: without that, a refill in it hid an earlier move of the body from the catch.
- **Refactor triggers**: scanned `doc/refactor_triggers.md`; none matches. No new walker or escape rule, and no change to lowering.
- **Tests**: `lang/tests/driver/test_use_after_move_across_try_edge.py`; e2e `use_after_move_in_catch_rejected`, `use_after_move_thrown_error_in_catch_rejected`, `value_usable_in_catch_when_not_moved`.
- **Known limit**: the state from before the `try` still reaches the catch, so a value moved before the `try` and refilled in its body before anything can throw is still reported as moved in the catch (as before this change).
- **Filed separately**: `work/finding-assigned-field-hides-move`, `work/finding-nothrow-nested-typed-try`.
