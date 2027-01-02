# Progress

Filed 2026-12-31 with a repro. **Status: fixed, awaiting review.**

## Checked against `53308a6b`

`repro.drift` exits 70. An `Array` aborts in the second call (index 0 of an empty array), a captured `&Int` is null there. The code path in `FINDING.md` is right: the implicit capture of the nested callback is a move out of the environment of the outer one.

## Where this differs from `FINDING.md` and `PLAN.md`

They propose to reject the program with `E_CLOSURE_CALL_ONCE`. It is accepted now and returns 77.

- The checked-in spec (§22.2.1) says that a read-only use does not move. The program has no move, so the outer closure does not move out of its capture, and the approved wording for §22.4 ("a nested closure that captures it by move") does not apply to it. That a boxed lambda took the value by move was the defect.
- Two tests in the tree accept the shape and call the outer callback once: `test_local_named_like_a_const.py` (`captured_by_a_nested_lambda`) and `test_nested_lambda_captures.py` (`boxed_in_boxed`).
- There is no `core.callback_onceN` yet, so a rejected program that calls the outer callback once would have no right spelling.

Effect on the parent: a nested callback that captures implicitly is call-once only for a written `move` or a by-value `match` of a value that is not Copy. The row "a nested boxed lambda that uses `x` without a capture list" in section 2 of its `DESIGN.md`, and the test for it in section 8, need that change.

## The fix

`lang/driftc/stage1/capture_discovery.py`: an implicit capture does not take a value that a lambda around it keeps (`EnclosingCaptures`). It copies a Copy value and borrows any other. `validate_lambdas_non_retaining` decides the final captures of nested lambdas and passes this, for the typed functions and for each lambda body before it is lowered; the borrow checker passes it where it discovers captures itself. Lowering did not change: it follows the recorded capture kind.

The outer callback still takes by value what a nested one reads (`_CaptureUsage.taken`), so it can be returned. If it also writes the value, itself or in a lambda inside it, it borrows it `&mut`. It gets the same mode whatever lambdas are between it and the nested callback (`_kept` in `_collect_uses`).

Kept as they were: a block constant, a local of the outer callback, what an immediately invoked lambda captured by `move`, explicit lists.

Refactor triggers scanned. "Carry implicit-move classification structurally": does not fire, because no consume was routed wrong; the nested callback must not consume at all. No other entry matches.

## Left open (parent)

- An assignment to a `captures(move n)` capture is lost (`n = 7; return n` returns the old value, with no nested callback). Observed on `53308a6b`; it is X3 in section 10 of the parent's `DESIGN.md`.
- Explicit moves, and a by-value `match` of a value that is not Copy, in a callback or in a nested one.

## First review

- A write in the outer callback, with the nested one in an immediately invoked lambda, still gave a silent wrong value (11 for 47): the walk did not know below the immediate lambda that the outer callback keeps the value, and that one captured by move, where an assignment is lost (X3). Fixed, with the write before and inside the immediate lambda as tests.
- A Copy value that the callback around holds as a `copy` capture was still moved by the innermost one, so a later use was an error. It is copied now.

Seen and left alone: an outer callback whose only write is inside an immediate lambda, with no callback in it that reads the value, takes the value by move. Its result is right, and a use of the variable outside is an error, not a wrong value.

## Second review

- A block constant that is not Copy, captured through three callbacks, was rejected with `E_CALLBACK_BORROWED_CAPTURE` when the innermost callback leaves the middle one (77 on `53308a6b`). The check of a lambda body knew the constants from outside only for the lambdas directly in it. `EnclosingCaptures.const_ids` now carries them, and the walk in `validate_lambdas_non_retaining` uses them at every depth. Tests: the six `block_constant_*` cases.
