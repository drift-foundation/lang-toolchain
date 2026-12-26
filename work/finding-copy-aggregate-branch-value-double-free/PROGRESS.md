# Progress

Filed 2026-12-25 with a repro; diagnosed by the research Job (`DIAGNOSIS.md`, `probes.py`, `dump_mir.py`, `prototype.diff`).

**Status: fixed in this candidate (0.40.0, ABI 23), awaiting review.** Implementation Job, 2026-12-25, on source commit `f45bc04a`.

## Revalidation of the diagnosis on the source commit

- **Observed:** `probes.py` on `f45bc04a` gives exactly the totals of `DIAGNOSIS.md` §3: 223 probes, 66 ok, 94 use after free,
  41 wrong value, 7 leak, 5 compiler crash, 10 rejected. `prototype.diff` applies and gives 199 ok.
- **Confirmed:** causes A, B1 and B2 as described. Nothing in the diagnosis was disproved. Three points were narrowed or added:
  - `throw move e` does not parse (`expected ';' after statement`), so the only way to throw a named error is the bare
    `throw e`. For a Copy error that form now duplicates (item below); there is no moving form for it.
  - The leak `lambda.immediate.string_copy_capture` (§3, §7 item 7) is the COPY-capture leak already recorded as R17 in
    `work/finding-site3-creation-site-cleanup/` (slice 3). It was not filed again.
  - §7 item 2 was reproduced with a non-Copy error holding a `String`; an error with only `Int` fields reads back fine
    after `throw e` and does not show it.

## What changed

Compiler (`lang/driftc`):

- `stage2/hir_to_mir.py`, the eight points of `DIAGNOSIS.md` §5:
  1. `_copies_on_bare_read` (Copy, and the copy is not cheap) and `_consume_moves` (not Copy). Used by
     `_lower_owning_consume` and the scrutinee path. `DropPolicy`, `is_cheap_copy` and `_should_copy_value` are unchanged.
     The predicate reads `copy_status` directly and is marked as a `PHASE 1 RESIDUAL`, as the `DropPolicy` contract asks.
  2. `_visit_expr_HVar` and the capture-slot read mark the load of such a local as a view (`_mark_ref_alias_if_non_bitcopy`).
  3. `_lower_owning_consume` returns an owned value: it copies a view before returning. `_lower_call_arg` now delegates to
     it (the fold the diagnosis suggested); its only own rule left is the `&T` parameter. The flag `destructible_moves`
     keeps the one difference between the two: a consume intrinsic moves a type that is both Copy and Destructible, a
     call argument copies it, as before. Ternary branches, the `try` attempt and catch arm and the interface conversion
     copy a view. Exception fields (`throw E(tag = t)`), `throw e` of a struct value and immediate-lambda arguments go
     through `_lower_value_copying_view`: the plain `lower_expr` plus the copy of a view, and never a `MoveOut` (see
     "Review correction" below).
  4. `_visit_stmt_HExprStmt`: a discarded view or bare name is not dropped.
  5. Match scrutinee: a by-value scrutinee that is Copy with drop work is held by a scope-registered `__match_scrut_src`
     temp; arms move out of that, never out of the name. Closes the `default`-arm leak.
  6. Capture prologue copies a view into the registered body local; an immediate lambda's Copy-aggregate copy capture
     is owned by a caller scope local (`__imm_cap*`), the stack environment holds a view.
  7. `_lower_raw_consume_operand`: a bare `String` name given to `drop_value` / `mem.write` / `ptr_write` / `maybe_write`
     is copied (the String-stake pass has no value position there).
  8. Array literal: no second copy after `_copy_if_ref_alias` already copied.
- `throw e` of a Copy error (deliverable 3): `stage1/hir_nodes.py` (`HThrow.bare_name`), `stage1/ast_to_hir.py`,
  `stage1/place_canonicalize.py`, `stage1/borrow_materialize.py` (carry the flag), `type_checker.py` (when the value's
  type is Copy, unwrap the stage1 `HMove` back to the bare name in the HIR, so the borrow checker keeps `e` usable and
  lowering copies it). The decision is in the HIR (Checker / Lowering Rule 1). Spec §4.1 settles it ("Bare `x`
  duplicates"); no specification text was changed.

**Must-not-change list of §5:** `_emit_cfg_result_extract`, `DropPolicy` and its contract tests, the `E_OWNED_FIELD_COPY`
check and the assertion in `_copy_if_ref_alias`, moves of non-Copy names, and bitcopy types are untouched. Pinned for
`Point` and `Optional<Int>` by `test_copy_aggregate_lowering.py::test_bitcopy_types_get_no_copyvalue` and for a non-Copy
name by `::test_bare_non_copy_name_is_moved_not_copied` (both pass on the source commit and on the candidate).

One lowering change reaches a type outside the finding: an array literal element that is a `String` *field* (`[h.s, h.s]`)
is now copied once (step 1) instead of copied, copied again and the first copy dropped. Same result, fewer instructions.

## Review correction (2026-12-26)

The independent review requested one change (F1, blocking) and it is made.

- **Defect in the first proposal (Confirmed).** The immediate-lambda argument site was changed from `lower_expr(a)` to
  `_lower_owning_consume(a, None)`. That function moves a bare name whose type is not Copy, and a `&mut T` is not Copy.
  `_lower_call_arg` never gets there for a reference parameter (its `REF` guard); the immediate-lambda site has no
  parameter type and no guard. So `(|x: &mut Tag| ...)(mm)` moved the reference `mm` out and zeroed it; the next use of
  `mm` went through a null reference. The source commit lowers the argument as a plain load. This broke the
  must-not-change item "moves of non-Copy names". My probes had no reference-typed immediate-lambda argument.
- **Fix.** `_lower_value_copying_view` (`stage2/hir_to_mir.py`): `lower_expr`, then the copy of a view, and no move.
  The three sites that were a plain `lower_expr` on the source commit use it: immediate-lambda arguments, exception
  fields and the struct value of `throw e`. With that, the set of sites that can emit a `MoveOut` for a bare name is
  the one of the source commit. The other callers of `_lower_owning_consume` (return, assignment, match-arm result,
  consume intrinsics, and call operands through `_lower_call_arg`) moved a bare non-Copy name before and still do.
- **Exception fields, re-checked as the review asked.** A bare non-Copy name there is rejected by the type checker
  (`throw ResErr(r = a)`: `cannot copy 'a': type 'Res' is not Copy (use move a)`), so no failing program was reachable;
  the site is switched anyway, so that it cannot move.
- **Regression first.** `test_copy_aggregate_lowering.py::test_immediate_lambda_argument_is_never_moved_out_of_its_name`
  (a `&mut Tag`, a `&Tag` and a `Tag` argument) with `::test_immediate_lambda_copy_argument_is_one_copy`, and the
  compile-and-run `test_copy_aggregate_reads.py::test_reference_name_passed_to_an_immediate_lambda_stays_usable` (a
  `&mut` name written and read after the call, passed twice; a `&` name). On the first proposal the `&mut` pin and the
  compile-and-run test fail (exit -11); on the source commit and on the corrected candidate they pass, except the
  `Tag` copy pin, which is part of the original defect and fails on the source commit.

## Tests

New, all failing on `f45bc04a` and passing on the candidate (numbers under "Evidence"):

- e2e: `copy_aggregate_bare_read`, `copy_aggregate_branch_value`, `copy_aggregate_match_twice`,
  `discarded_statement_not_dropped`, `copy_aggregate_captures`, `consume_intrinsics_copy_operand`. Built from the
  probe programs that are correct after the fix, plus scenarios for a user Copy variant and `Optional<String>` at the
  positions the probes cover only for `Tag`.
- `lang/tests/driver/test_copy_aggregate_reads.py`: compile-and-run companions (Rule 3) of the first two fixtures and of
  the smallest repro; negatives that stay rejected (bare non-Copy name in a ternary branch, match arm, catch arm and
  binding: `use move`; `match o` twice on `Optional<Res>`: use after move).
- `lang/tests/stage2/test_copy_aggregate_lowering.py`: MIR pins.
- `lang/tests/memcheck/test_copy_aggregate_no_leak.py`: valgrind over the first five fixtures. **Not run** (memcheck lane).
- Ownership matrix, `lang/tests/codegen/e2e/__ownership_matrix__/_gen.py`: `copy_struct` type row (scenarios read the
  source again), sites `ternary_branch`, `catch_arm`, `statement`, `mem_replace` for every type row, `rematch_source`
  pattern for `om_match_bind_copy_struct`. 31 new `om_*` fixtures; the 51 existing ones are byte-identical
  (`_gen.py --check`: 82 fixtures up to date).

Changed expectation (owner ruling on item 4, 2026-12-25):

- `lang/tests/stage2/test_match_scrut_copy_store_emits_copyvalue.py::test_match_scrut_copy_store_branch_emits_copyvalue_for_refcounted_variant`:
  the last assertion, `assert not saw_copy_of_scrut_ty`, is now `assert saw_copy_of_scrut_ty`, with a comment giving the
  reason (spec §4.1; the copy is owned by a scope-registered temp and does not leak). The two assertions before it
  (a `MoveOut` of the scrutinee type, stored into `__match_scrut_tmp*`) still hold: the arm moves out of the temp.
  Nothing else in the file changed, as ruled; its module and test docstrings therefore still describe the old "moved,
  never copied" contract and are stale.

No other existing test was edited.

## Evidence

Logs and JSON ledgers are attached to the Job response (`attachments/`, index in `verification.json`); the commands are
there and in the handoff. Worker image, normal lane. All candidate figures below are from the corrected candidate
(`lang` tree `735b613d`), re-run in full after the review correction; source-commit runs are on an export of `f45bc04a`
with only the new test files and fixtures copied in.

| Run | `f45bc04a` | candidate |
|---|---|---|
| `sh tools/baton/verify.sh` plus the new and touched test files (115 tests) | 103 passed, 12 failed: 9 in `test_copy_aggregate_lowering.py`, 3 in `test_copy_aggregate_reads.py` | 115 passed |
| `test_copy_aggregate_reads.py` (in the gate run) | 3 failed (two fixture companions and the smallest repro), 6 passed (the five negatives and the `&mut` immediate-lambda test) | 9 passed |
| `test_copy_aggregate_lowering.py` (in the gate run) | 9 failed, 6 passed (bitcopy x2, non-Copy move, the three never-moved immediate-lambda pins) | 15 passed |
| six e2e fixtures (runner, normal lane) | 0 of 6 pass | 6 of 6 |
| 31 new `om_*` fixtures (runner, normal lane) | 16 fail (the `copy_struct` rows with a named source), 15 pass (String / Int controls, `array_literal`, `extend_source`, `return_value`) | 31 of 31 |
| e2e runner over 179 fixtures: the 37 above, the 51 existing `om_*`, the 30 `cfrv_*`, 61 match / optional / closure / lambda / throw / pub_error / 00M / 00N cases | not run | 179 of 179 |
| `probes.py`, 223 probes | 66 ok, 94 uaf, 41 wrong value, 7 leak, 5 ICE, 10 rejected (run for the first proposal; not repeated) | 201 ok, 6 leak (one is the deliberate `control.leak`), 5 ICE, 1 wrong value, 10 rejected |

The gate run includes `test_match_scrut_copy_store_emits_copyvalue.py` (3 tests; unedited on the source commit, edited on
the candidate), the 00M test `test_destructible_never_implicitly_copied.py`, the 00N test
`test_owned_field_read_not_copied.py`, `stage1/test_ast_to_hir_try_throw.py`, `test_throw_value_forms.py` and
`test_pub_error_throw_catch.py`.

The 135 probes that changed from failing to ok are the 133 of the prototype plus the two `throw.copy_error_*`. The 12
that still fail are the separate defects below.

Further runs on the corrected candidate, around the touched code:

- 39 stage2 / stage1 / checker unit files (match, ternary, try, consume intrinsics, drop policy, lambda lowering,
  `stage1/test_ast_to_hir_try_throw.py`, `checker/test_hir_flow.py`): 162 passed.
- 15 driver files (captures, immediate lambdas, pub errors, throw, exception locals, const-share, drop policy, discard
  timing): 106 passed.
- The reviewer's probe scripts, unchanged: `r2.imm_mutref_write` and `r.imm_mutref` are ok (they failed on the first
  proposal); the other `r.imm_*` and `r2.*` probes are as on the first proposal.
- `test_result_ok_copy_struct_string_retain.py` needs `./.venv/bin/python3`, absent in the worker image (it fails the same
  way on the source commit); not run.

Scratch check, not the lanes: each of the six fixtures compiled with `--sanitize address` and run, and the normal binary
run under `valgrind --leak-check=full`: no ASAN report, 0 bytes lost, no invalid access. The same for the two `&mut`
programs of the review.

## Separate defects, filed and not fixed (`DIAGNOSIS.md` §7)

| §7 item | Finding |
|---|---|
| 1 | `work/finding-move-capture-consume-intrinsic-ice/` (meets condition (b) of the implicit-move refactor trigger) |
| 2 | `work/finding-use-after-move-across-try-edge/` |
| 3, 4 | `work/finding-unsafe-block-value-ownership/` |
| 5 | `work/finding-ternary-ref-branch-ice/` |
| 6 | `work/finding-immediate-lambda-capture-codegen-ice/` |
| 7 | `work/finding-branch-only-temp-leak/`, `work/finding-discarded-string-call-result-leak/`; the immediate-lambda String capture leak is R17 of `work/finding-site3-creation-site-cleanup/` |
| new | `work/finding-throw-bare-name-implicit-move/`: `throw e` moves a bare non-Copy name (spec §1.3 says never silently) and `throw move e` does not parse. Needs an owner decision; not changed here |

## Refactor trigger

"String ownership-authoring conformance matrix" fired; the instance is recorded in `doc/refactor_triggers.md` (root-cause
fix plus bounded matrix, trigger stays open). "Carry implicit-move classification ..." is not fired by this defect; the
first finding above meets its condition (b) and carries the ruling.

## For the owner

- Lanes not run here: ASAN and memcheck over the six fixtures, `test_copy_aggregate_no_leak.py`, and the ownership-matrix
  recipes. Commands are in the handoff.
- `just ownership-matrix-memcheck` selects by name (`string_heap_concat|diag_entry|token`) and skips the `copy_struct` row.
  The `justfile` is outside this Job's scope.
- `lang/tests/ownership_corpus/reviewed-baseline/` (0.35.0) was not re-run; lowering of bare reads of these types changed.
- Cost, as the diagnosis said: one retain / release pair per bare read of such a value, including `return t`.
