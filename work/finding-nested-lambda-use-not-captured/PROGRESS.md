# Progress

**Fixed.** A refactor trigger matched; the owner has ruled on it (see "Refactor triggers"). 0.41.0, ABI 23 (no boundary change). LANGUAGE_BUG.

## Claims re-verified on 23f45471

- Item 1, a name used only in the nested lambda: still broken. The message for `repro.drift` is now `cannot borrow from moved or uninitialized 'd'`; a move, a boxed lambda or a `captures(copy ..)` list in the nested lambda gives `unknown name` or `type 'Unknown'`.
- Item 2, the outer body reads and only the nested lambda changes: still broken, `cannot take mutable borrow while borrow active`.
- The cause named in `FINDING.md` is right: capture discovery returned at a nested `HLambda`. Finding `lambda-use-in-nested-node-not-captured` (05U) did not change that.

## Fix

- `stage1/capture_discovery.py`: the body walk is its own function, `_collect_uses`, which changes no node. For a nested lambda the outer walk adds what that lambda captures:
  a `captures(..)` list as written, otherwise the uses of the nested body with their capture mode (`_implicit_capture_kind`, now one function for both). REF is a read, REF_MUT is `mutated`,
  MOVE is a move. A move of a field is only a read outside: the nested lambda reports that error itself.
- A boxed nested lambda captures what it reads by move, so the outer lambda does too. This is the rule of a named function (`val r = run(| | => b); return b;` is a use after move, also for an `Int`).
- `driftc.py::_drain_hidden_lambda_specs`: the walks that give the captures of a lambda body new binding ids did not enter an f-string hole, a keyword argument, an arm of a `try` expression or a place index;
  `stage1/lambda_validate.py` did not enter an f-string hole or an assertion. A nested lambda there kept the ids of the enclosing function: `unknown name`, also with
  `captures(copy b)` on the outer lambda (observed on 23f45471). Both now enter them.

## Corpus

An outer `captures(..)` list must now name what nested lambdas capture. Capture discovery of base and candidate was compared on every lambda with a nested one in the tree's `.drift` files and in the
string constants of its Python tests that parse as a program (118 programs, 29 more do not parse on their own; 42 such lambdas, 15 with a list): no new diagnostic. Two captures changed: this repro, and `c11` of `test_owned_field_read_not_copied.py`
(a negative test that still passes).

The corpus did not show that the first candidate (1c1892ed) rejected programs that work on the base; see the next section.

## After the first review

- **A part next to the whole.** The outer body moves or replaces `g`, a nested lambda uses `g.n`: the nested use became a capture of its own and hit `overlapping lambda captures`. A part that only nested lambdas use is now covered by a wider MOVE or REF_MUT capture (`_covered_by_wider_capture`).
  The same two uses in one lambda stay rejected, as before.
- **Double free.** Cause and fix: `finding-move-capture-changed-then-moved-double-free` (one storage and one owner for a by-value capture in an immediate lambda, `hir_to_mir.py`).
  The first candidate's own program also leaked at `boxed_takes_string` under Valgrind; the same fix covers that.
- **Comparison with 23f45471:** 351 generated programs, each of 11 uses in the outer body (none, field reads, borrow, `&mut` argument, push, field write, assignment, move) with each of 10 in a nested immediate or boxed lambda, in both orders.
  The candidate accepts 291: all clean under Valgrind, 289 with the value of a model, the other 2 are `finding-boxed-lambda-reads-field-of-moved-value`. It rejects 60, and the base compiles none of these.
  One form outside that set does compile on the base: the outer body writes `g.items` and a nested lambda borrows the whole `g`. The base returns a wrong value (0, not 2), the candidate rejects it: `finding-lambda-part-and-whole-capture-overlap`.

## Rework on main f3fcb416 (after 06E and 03E)

- Destruction order of the captures, a capture moved on one path only, and a double free of a captured Copy struct: see `finding-move-capture-changed-then-moved-double-free/PROGRESS.md`.
- **One existing assertion changed, approved by the owner (2026-12-29).** `lang/tests/driver/test_nested_explicit_borrow_capture.py:41`, `test_nested_write_through_shared_capture_rejected` (03E): the expected message for `(| | captures(&x) nothrow => { (| | nothrow => { *x = 4; })(); })();`
  changed from `cannot take mutable borrow while borrow active on 'x'` to `capture 'x' is shared; capture &mut x to mutate`. The program, the check that the compiler fails and the check that no binary exists are as before; it is rejected at the same place (4:51). No other test that is on the assigned base 1ae48521 is edited; new coverage is in new files. Reasons:
  - The old message was an effect of the defect fixed here: the outer lambda did not see the nested mutation, so only the borrow checker stopped the program. Now the outer list is checked against it, as spec 22.2.2 says ("any body operation that requires mutation through `x` is an error; capture `&mut x` instead").
  - The same write in one lambda gives the new message on f3fcb416 already, pinned by 03E's `test_explicit_borrow_capture_deref.py`; so does the nested `x = 4`. Only the nested `*x = 4` and method calls such as `ys.push(4)` differed.
  - `test_nested_lambda_captures.py::test_a_captures_list_covers_nested_lambdas[outer_list_shares_what_is_pushed_to]` pins the new message, and no other, for the nested `ys.push(9)`.
- Tests on the final candidate: see the handoff. The memcheck files are not run (owner lane).

## Refactor triggers

- Capture discovery: no entry matches (the walker entry is about the borrow checker's walkers).
- The lowering fix **matches** "Creation-site lifetime registration for all site-3-only owned locals", class 3. The earlier claim here that no entry matches was wrong: the scan was made before `hir_to_mir.py` was changed and not repeated.
  Owner ruling of 2026-12-29: class 3 stays in this Job, the rest belongs to the 00J series (`finding-site3-creation-site-cleanup`), and `doc/refactor_triggers.md` is not edited here. Details: `finding-move-capture-changed-then-moved-double-free/PROGRESS.md`.

## Tests

`lang/tests/driver/test_nested_lambda_captures.py`, `lang/tests/memcheck/test_nested_lambda_captures.py` (written, not run: owner lane).

- Driver file: its first version fails 8 of 8 on 23f45471 with the reported errors; 8 of 8 pass here.
- `sh tools/baton/verify.sh lang/tests/driver/test_nested_lambda_captures.py`: 98 passed.
- Existing lambda test files (stage1, stage2, borrow checker, driver, packages), none edited: 295 passed in 1303.40s.

## Met, not fixed

- New: `finding-lambda-in-catch-arm-uses-binder`, `finding-boxed-lambda-reads-field-of-moved-value`, `finding-lambda-part-and-whole-capture-overlap`.
- Already filed, seen through nested lambdas too: `finding-lambda-field-and-variable-captures` (a boxed lambda that captures `a.n` and `b`), `finding-explicit-borrow-capture-deref` (`*b` with `captures(&b)`).
