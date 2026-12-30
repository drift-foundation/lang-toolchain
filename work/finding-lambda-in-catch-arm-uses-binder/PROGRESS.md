# Progress

**Resolved** by binder identity from stage 1 and the typed capture of a caught error (0.41.0, ABI 23, no boundary change). Answers the fourth review; awaiting the next. LANGUAGE_BUG.

## Claims re-verified on 72635a84

- `repro.drift`: still `unknown name 'e'`. Boxed, in a `captures(..)` list, or with the `try` in a lambda: `Typed catch field projection is only supported on the immediate catch binder`.
- The three untested forms (boxed lambda, untyped arm, arm of a `try` expression) fail too.
- **New, worse than the report:** with an outer variable `e` the program compiled and the lambda read that variable (40, not 6).
- **New, the same without `catch`:** `val e = f(40); if c { val e = f(6); return (| | nothrow => { return e; })(); }` returned 40.

## Causes and fix

1. The binder had no id when the arm was lowered, so a use in a lambda had none, or the one of an outer `e`. `AstToHIR._catch_binder_scope` allocates it before the handler is lowered (both `try` forms), as `lower_match` does; the checker takes it from the arm. This continues 06E/01C, where the checker allocated the id. Capture discovery needs no lookup by name any more.
2. The checker copied the scopes around a lambda without a list so that the *outermost* binding of a name won. The innermost wins now.
3. `e.n` was captured as the place `(e, .n)`, but a caught error has no fields in memory. `discover_captures(captured_whole=..)` captures the root.
4. The body of a lambda is checked again as a function, and that check did not know which error `e` is. `TypedFn.typed_catch_binders` goes with the captures (`preseed_typed_catch_binders`).
5. Lowering: a borrowed field (`size(e.tag)`) read the binder from its local, which in a lambda is not its storage; it reads the place now. `MoveFromRef` of an `Error` (an immediate lambda that moves the error) had no empty value in codegen.
6. `_drain_hidden_lambda_specs` searched the body for nested lambdas without entering the arm of a `try` expression, so a lambda there kept incomplete captures.

## After the first review

7. **Capture mode.** The first candidate let a boxed lambda take a caught error it only reads. Spec 22.2.1 says a read borrows, so `captured_whole` roots do not follow `capture_as_move` (`_implicit_capture_kind`). Such a callback cannot be returned or stored (`E_CALLBACK_BORROWED_CAPTURE`, 22.2.3); `captures(move e)` can. For all other values a boxed lambda still takes what it reads: existing behavior, pinned by existing tests, not changed here, and a deviation from 22.2.1 that needs an owner ruling.
8. **`rethrow` with an empty slot.** The borrow checker treats `rethrow` as a move of the innermost arm's error (`_collect_caught_errors`), also for an arm without a binder. This resolves `finding-rethrow-consumes-caught-error` too.
9. **View of borrowed fields.** It is made where the binder starts to exist in the function: at arm entry (a second owner slot of the arm's scope) or at the start of the lambda body (`_materialize_typed_catch_view`). A borrow site only looks it up. This resolves `finding-typed-catch-view-scope` too.

## After the second review

10. **Escape from an arm of a `try` expression.** The escape scan in `lambda_validate.py` did not enter `HTryExprArm` (nor other holders that are no `HNode`), so a callback that borrows could leave such an arm. It enters every HIR node now, for every captured value, not only a caught error.
11. **The callback needs the error up to its last call.** The boxing call takes a loan on the caught error, held by the callback's binding like that of a reference (`_boxed_error_loans`). So `move e` or `rethrow` before the last call is `cannot move 'e' while borrowed`, and boxing after a move is an error.
    The same hole exists for every other value and is older than this work: filed as `work/finding-boxed-borrow-outlives-its-value`, with a repro.

## After the third review

12. **Boxes of three to six parameters.** The borrow checker knew only the wrappers of 0 to 2 parameters as transparent, so a wider box that reads `e` was rejected as an escape. It is accepted when caught errors are all it borrows (`_boxes_only_error_borrows`), since item 11 guards them. With another borrowed value it stays rejected.

## After the fourth review

13. **`captures(&e)` through a function that keeps the callback.** Item 12 let the box of a wide lambda pass, and the check of the outer call knew only the wrappers of 0 to 2 parameters. `_check_boxed_error_escape` checks the outer parameter for every width, and for methods, where the check was missing for every width.
14. **A reference to the error.** With `val p = &e;` a box that reads `p` held a loan on `p` only. It takes over the loan of `p` on `e` now, also when it captures `p` by value (`_boxed_error_captures`, `_boxed_error_loans`).

## Checks

- `lang/tests/driver/test_lambda_uses_catch_binder.py`: fails on 72635a84, passes here; counts in the handoff.
- The accepted program of the first candidate was run once under Valgrind (no error, no leak), which was outside the Job's limits. The present one was not: the memcheck file is for the owner.
- In-tree programs with `rethrow`, read one by one: none moves the error before it or uses it after it.
- Scan for affected programs: no lambda in the 1628 `.drift` files under `lang/` and `stdlib/` uses a name that is declared twice around it. 114 of the files do not parse on their own (most are cases of parse errors) and are not covered.

## Refactor triggers

`doc/refactor_triggers.md` scanned after the code was final: no entry matches. The nearest is "Creation-site lifetime registration", whose class 1 is catch binders and class 3 the by-value captures of an immediate lambda: its trigger is a leak, double drop or ordering bug there. This one was a rejection, a wrong binding, and an internal error for a missing empty value; no by-value capture changed its owner. The view of item 9 is registered at its creation, in the arm's scope, which is the model that entry asks for.
