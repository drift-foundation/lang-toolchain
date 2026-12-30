# Progress

**Resolved by the capture check in `lang/driftc/borrow_checker_pass.py::_apply_lambda_capture_moves`**, 0.41.0, ABI 23 (no boundary change). LANGUAGE_BUG.

## Claims re-verified on 72635a84

- `repro.drift` compiles and the second read gives 0. The cause in `FINDING.md` is right, and wider: the borrow checker skipped every by-value capture that is not a move.
- The same omission, also accepted before: `captures(copy x)` and `captures(share x)` after `move x`, boxed and immediate (the shared one aborts at run time), and all these captures while a `&mut` borrow of the value is in use (outside a lambda the read is rejected).

## Fix

COPY and SHARE captures are checked as a read of the captured place where the lambda is created (spec 4.1, 22.2.2). Capture kinds and lowering are unchanged.

The boxed form gives the diagnostic of the immediate form, message and code: `cannot borrow from moved or uninitialized 'g'`. An implicit field read is checked as the shared borrow that the immediate form takes; no loan is kept, because the boxed lambda owns its copy. The first candidate gave `use after move of 'g'` (as the comment in `repro.drift` says); changed after review. Items of a `captures(..)` list give `use after move of 'x' [E_USE_AFTER_MOVE]` in both forms.

## Refactor triggers

`doc/refactor_triggers.md` scanned, no entry matches. Nearest: the walker consolidation (no new walker or escape rule here) and the implicit-move classification (no new consuming position, no capture-slot route changed).

## Tests

`lang/tests/driver/test_lambda_by_value_capture_reads.py` (its rejection tests, one of them comparing the boxed with the immediate form, fail on 72635a84; the ten compile-and-run cases pass there too) and `lang/tests/memcheck/test_lambda_by_value_capture_reads.py` (written, not run: owner lane).

Corpus (first candidate, not repeated after the review): the 213 `main.drift` files under `lang/` and `examples/` that contain a lambda were compiled to IR; the only use-after-move errors are in two cases that expect one.

## Met, not fixed

- New: `finding-local-callback-borrow-not-tracked`: a boxed lambda bound by `val` that *borrows* the captured value (`d.s.byte_length()`) is still accepted after, or across, the move.
- Already filed: `finding-assigned-field-hides-move` (a field assigned before the move reads as valid, in a lambda too).
