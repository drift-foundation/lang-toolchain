# Progress

**Resolved in 0.41.0** (LANGUAGE_BUG, ABI 23 unchanged, no package format change) by `lang/driftc/borrow_checker_pass.py`: `_boxed_borrows` / `_boxed_loans`.

## Claims re-verified on 8d8a4761

- `repro.drift`, the plain `String`, `peek(d)`, and the callback created after the move all compile. `repro.drift` is rejected now.
- The open question: yes, a write to the captured value, a `&mut` borrow of it, and every use beside a callback that writes its capture (an exclusive borrow) were missed too. So were a move beside a boxed argument of the same call (`run_with(| | => d.s.byte_length(), eat(move d))`) and a callback that captured a reference and outlives the last use of that reference.

## Fix

The mechanism existed for one case only: a callback that borrows a caught error held its loans up to its last use. It now covers every value: the boxing call checks the borrows of its lambda as an immediately invoked lambda does (`_add_lambda_capture_loans`), and its value carries the loans (`_carried_loans`), so that the binding, or the call it is an argument of, holds them. Exclusive captures give exclusive loans. Where a callback may go is still decided by `validate_lambdas_non_retaining`. A lambda that the compiler boxed for an argument takes its loans at the box and no longer a second time at the outer call (`boxed=True`): two exclusive loans of one lambda would conflict.

Second part, from the review: a boxed lambda that uses `p: &mut T` as a whole moves `p` into the callback, and a plain assignment through `p` afterwards (`*p = 3`, `p.n = 3`) was accepted and stored through a null pointer. The assignment only looked at the loans on its target. It now also asks whether the reference it goes through was moved (`_reject_write_through_moved_ref`), whether or not the callback is still used. A write through a reference no longer records the state of the place behind it (`_set_written`): that entry hid a later move of the reference from reads and from `+=`.

## Refactor triggers

`doc/refactor_triggers.md` scanned, no entry matches. Nearest: the walker consolidation (its triggers are a new walker or a new escape rule; this adds neither, it feeds the existing loan and liveness code).

## Tests

`lang/tests/driver/test_local_callback_borrow_loans.py` (its three rejection tests fail on 8d8a4761; the 28 compile-and-run cases pass there too) and `lang/tests/memcheck/test_local_callback_borrow_loans.py` (written, not run: owner lane).

Corpus: the 229 programs outside `stdlib/` and `work/` that contain a lambda or a callback (e2e cases, `examples/`, `issues/`, `tools/perf`), and with them the stdlib, were compiled to IR: no new rejection. The ones that fail either expect their error or are old (`issues/` snapshots, a missing module, a missing `module` line). After the second part (writes through a taken reference), the 32 of them that also assign to a field, an element or through a reference were compiled again, with the stdlib: no new rejection.

## Met, not fixed

- New: `work/finding-use-after-move-of-self`: use after move of `self` compiles.
- `work/finding-boxed-borrow-outlives-its-value`: its first hole is this one and is closed; its second (`repro_method.drift`, a method that returns a callback with `captures(&d)`) is open.
- `work/finding-assigned-field-hides-move`: closed only for places behind a reference; an owned struct (`p.s = ..; eat(move p); p.s`) is unchanged and open.
- Known: a struct or array that holds a reference takes no loan, captured or not.
