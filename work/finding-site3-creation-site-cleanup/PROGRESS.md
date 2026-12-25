# Progress: creation-site cleanup for the site-3-only locals (design)

Implementer-owned. State on 2026-12-25: **design revised after the fifth review, awaiting review**. No source, test, spec or version
change.

Source commit `7e5ac403` (driftc 0.39.0, ABI 23). Base is that commit; "prototype" is the scratch patch described below.

## Deliverables

- `DESIGN.md`: the design. `REPROS.md`: 85 programs, with results on the base and on the prototype.
- `findings/`: ten child findings (below).

## Log

1. **First attempt.** Read the code, counted the site-3 drops, wrote the repros, built the prototype, wrote the design. It
   ended at the 7,200 s limit with this log and `DESIGN.md` 2.7 unfinished. Its scratch files were deleted with the attempt.
2. **Second attempt.** Removed the trailing space in `DESIGN.md` 4.2, wrote this log, completed 2.7 from a rerun of the
   prototype. Sent for review.
3. **Review: changes requested, four findings.** All four are right. Findings 1, 2 and 4 were reproduced with programs before the
   design was changed.
4. **Second review: changes requested, four findings.** All four are right. Findings 1, 2 and 3 were reproduced with programs, and
   the prototype was changed until they passed. Looking at finding 1 turned up a fourth shape that only the sweep serves: owned
   parameters of a lambda with an empty body. Their destruction order changes when the hook takes over (R50, Q1).
5. **Third review: changes requested, three findings**, and a note that the test ledger gave a wrong worker count for the gate. All are
   right. Findings 1 and 2 were reproduced with programs; for finding 3 the final MIR of R38, R41 and R63 was read. Checking finding 2
   turned up two more names of the same kind (`__env_<N>` and the suffix `__b<id>`, which this design itself had proposed to use), and
   checking finding 1 turned up `finding-interface-overwrite`.
6. **Fourth review: changes requested, two findings and three notes.** Both findings are right. Finding 1 was reproduced: the fourth
   prototype stops at its own assertion for R64, R65, R68 and R71. The proposed rule was checked against every place in lowering
   that emits the pair, and holds. Trying the same gap with an ordinary local showed more than expected: the base destroys the value
   twice (R72), and where the discard does not run it is the sweep that drops the value (R73). So the child finding for ordinary
   locals must be closed before slice 5.
7. **Fifth review: changes requested, one finding.** It is right. The fifth prototype destroys a value before the statements that
   follow the `if` in three programs that the base runs right (R76, R77, R81), and the base does the same to ordinary moved locals
   (R75, R82, R83). None of the earlier programs printed at that place. The proposed condition was tried, on the prototype and alone
   on the base; every order is right with it. It becomes a finding of its own, before slice 3.

## Answers to the first review

| # | finding | result | change |
|---|---|---|---|
| 1 | a `rethrow` caught inside the arm makes `__caught_err*` path-dependent | reproduced: the first prototype leaks where the base does not (R22, R23) | drop flag for `__caught_err*`, assertion, new proof (`DESIGN.md` 2.2, 3.1, 3.2); fixture and matrix row |
| 2 | the env owner is below the unwind range of an expression-form `try` | reproduced: R25 and R27 not fixed by the first prototype | the env owner gets its own owner-only scope (2.3); handler in the same function in every argument row (4.2) |
| 3 | SHARE and COPY do not consume the source | the table row was wrong; the code and the prototype were right | row split (3.1); R27, R28 and a fixture that reads the source afterwards |
| 4 | R8 mixed a valid and a forbidden shape | confirmed. Only the forbidden half leaked on the base, so a split was not enough | new valid R8 with the same leak; the forbidden shape is a child finding; the matrix keeps control flow to the statement form |

## Answers to the second review

| # | finding | result | change |
|---|---|---|---|
| 1 | an empty immediate lambda body returns before the prologue and the exit hook | reproduced, a leak on the base too (R29, R31-R33); owned parameters of such bodies are dropped by the sweep only (R34, R35) | the early return goes, prologue and hook run for `{}` (`DESIGN.md` 1.2, 2.3, 3.1); `{}` and `{ return; }` are separate rows (4.2); fixture and pins; slice 3 |
| 2 | the flag and the assertion go by spelling | reproduced: the second prototype leaks in R37 where the base does not; R38-R42 leak on the base | `MirFunc.owner_slots` holds the role, flag and assertion read it (2.1, 2.2, 3.2); both branches in MIR and lifetime tests with `__` names |
| 3 | a binder shares the slot of a parameter with its name | reproduced: ICE on the base (R43-R47), also for a `val` (R48); the second prototype, run on R43 and R44, has it too | a parameter's raw name goes to its own binding id only (2.2, 3.1); fixture, pins; slice 1 |
| 4 | slice 5 asked for too little | right, it was a mistake in the text | slices 1-4 landed and the full matrix green before the deletion; what can be developed independently is a separate paragraph (section 5) |

## Answers to the third review

| # | finding | result | change |
|---|---|---|---|
| 1 | assigning to a capture called `__z` loses the old value | reproduced in the third prototype (R51-R56) | both overwrite classifiers read `owner_slots`, with the Array zeroing from the same set; a planner check (`DESIGN.md` 2.1, 2.3, 3.1); fixture `imm_capture_overwrite`, lifetime row, pins; slice 3 |
| 2 | a binder can still share a slot with a parameter or with the env carrier | reproduced on the base and in the third prototype (R57-R61); R62 is a further case | invented names get a dot, the match-binder shortcut asks for that form (2.2); `payload_version` 3, because packages carry HIR; fixture `source_names_like_invented_names`, pins; slice 1 |
| 3 | R41 gets no flag | right, the text was wrong. Read in the final MIR: no flag, zeroed slot, one unguarded drop | 3.2 has a table by type, the pins are split in two groups (4.3); R63 for variants |

## Answers to the fourth review

| # | finding | result | change |
|---|---|---|---|
| 1 | a conditional discard gives an owner slot no flag, and the assertion stops the compile | reproduced (R64, R65, R68, R70, R71); the base runs R64 and R65 right and aborts in R68 | every `MoveOut` of an owner slot counts; the full admission rule and why the pair can only come from the program (`DESIGN.md` 2.2, 2.3, 3.2); edges for `B` and `C` (3.1); fixture `catch_binder_conditional_discard`, rows in both lifetime files and a pin (4.1-4.3); acceptance of slices 2 and 3. Ordinary locals: `finding-conditional-discard-no-flag`, a condition of slice 5 |
| 2 | `payload_version` 3 breaks two exact pins and the reader's message | right | both tests in 4.4 and Q3; one constant for both writers, the reader and its message (2.2); acceptance of slice 1 |
| notes | view registration in an owner-only scope; stale output in the R62 log; open numbers | right | the view becomes a second owner slot (`finding-typed-catch-view-scope`); the run script deletes old output first and R62 was run again; numbers stay as stated |

## Answers to the fifth review

| # | finding | result | change |
|---|---|---|---|
| 1 | with a flag, a value can be destroyed before its scope ends | reproduced on base and prototype (R75-R85) | edge form only if the hook is the first instruction of its block: `finding-edge-drop-before-scope-end`, before slice 3 and before the finding for ordinary locals (`DESIGN.md` 3.2, section 5); rows in 3.3; wording in 3.1, 3.2 and 4.3; fixture `imm_capture_drop_at_scope_end` and output after every conditional move in 4.2; counters in 4.6; risk in 6.1. No early destruction is kept, so no question to the owner |

## What was measured and how

| what | how | result |
|---|---|---|
| site-3 drops per class, base | probe around `build_destructible_plan`, 969 `compiled_ok` corpus fixtures (`DESIGN.md` 1.3), first attempt; its records were lost | 1,133: named binders 1,121, `catch _` 11, immediate-lambda capture 1, other 0 |
| the same, recount | third attempt, all 969 fixtures: 795 in groups of 30, 174 one by one; records attached to the handoff of that attempt | 1,133, every row the same |
| site-3 drops, sixth prototype | same probe, 836 of the 969 fixtures (`DESIGN.md` 2.7) | 0 |
| R1-R85, base and sixth prototype | full compile and native run, with an `LD_PRELOAD` malloc/free counter | as in the table in `REPROS.md` |
| corpus counters, base against prototype | string-arc audit records of two fixtures, first and second prototype version | +8 and +10 in three counters (`DESIGN.md` 4.6) |
| discard with the owner-slot-only rule; sweep deleted | fifth prototype: R64-R74 on a copy with that rule; R72 and R73 on copies whose planner plans no site-3 drop | R64-R71 right, R72-R74 as on the base; R73 leaks without the sweep unless the child finding is fixed |
| flag and place of the drop | final MIR of R64 and R79 on the sixth prototype | a flag, one drop behind it, after the statements that follow the `if` |
| destruction order | R75-R85 on base, fifth and sixth prototype; R75, R76, R82 and R83 also on the base with only the new condition | as in `REPROS.md` |
| hooks whose drops move from the edges to the hook | the 836 fixtures, instrumented copy of the sixth prototype | five hooks with flagged candidates alone; two have something before the hook, both with Strings only (`DESIGN.md` 4.6) |
| corpus counters, base against the base with only the new condition | string-arc audit of two fixtures | six counters move by 1 and by 3 (`DESIGN.md` 4.6) |
| flag or zeroed storage | final MIR of R38, R41 and R63 on the fourth prototype, printed after the overwrite pass | flag and one edge drop for R38; no flag, zero store and one unguarded drop for R41 and R63 |
| focused tests, sixth prototype | `pytest -n 2`, 82 files | 525 run, all passed |
| focused tests, base with only the new condition | `pytest -n 2`, 24 files | 133 run, 133 passed |

## The prototype

246 changed lines in ten files (`DESIGN.md` 2.7), in scratch only. It is evidence for the model and not a proposed implementation.
Steps, in order:

1. A catch-arm scope for both `try` forms and the body-local owner for immediate by-value captures. The inline cleanup and
   the throw hook are removed.
2. The caller-side owner for the immediate env.
3. `HCatchArm.binder_id` used where it exists.
4. The arm scope reduced to the owner slot. Before this step it also owned the temporaries of the arm's result expression,
   and a program that runs today aborted. That led to `finding-arm-result-temporaries` and to the owner-only rule.
5. After the first review: the drop flag for `__caught_err*`, the env owner in its own owner-only scope, the assertion against a
   silent skip, and two audit markers.
6. After the second review: `owner_slots` in place of the name prefixes, the parameter binding ids, and the prologue and exit hook
   for empty lambda bodies.
7. After the third review: both overwrite classifiers read `owner_slots`, and invented names contain a dot.
8. After the fourth review: every `MoveOut` counts for the flag. Tried first for owner slots only, as the design has it for slices 2
   and 3, then for all locals, as the child finding proposes.
9. After the fifth review: the edge form of a flagged drop only if the hook is the first instruction of its block. The assertion
   went back to `owner_slots` only. The results are for this version unless a row says otherwise.

It keeps the old binder scan as a fallback and does not fix the other child findings.

## Child findings

| finding | status | relation |
|---|---|---|
| `findings/finding-conditional-discard-no-flag` | open, fix tried in the prototype; from review 4, finding 1 | **after the edge finding and slices 2 and 3, before slice 5** |
| `findings/finding-edge-drop-before-scope-end` | open, fix tried in the prototype and alone on the base; from review 5 | **before slice 3**; can be first of all; promote to a top-level finding |
| `findings/finding-typed-catch-view-scope` | open, no code | after slice 2, which adds the arm scope it needs |
| `findings/finding-arm-result-temporaries` | open, waits for an owner decision; case (c) added | independent; slices 2 and 4 keep today's behavior |
| `findings/finding-iife-return-only-in-try` | open, no code | unrelated to cleanup; promote to a top-level finding |
| `findings/finding-tryexpr-nested-control-flow` | open, waits for an owner decision; from review finding 4 | checker; independent |
| `findings/finding-rethrow-consumes-caught-error` | open, waits for the owner's reading; includes a SIGSEGV | checker; independent |
| `findings/finding-argument-values-on-throw` | open, no code | every call, not only immediate ones; promote to a top-level finding |
| `findings/finding-double-underscore-locals` | open, waits for an owner decision; from review 2, finding 2 | ordinary locals; independent; promote to a top-level finding |
| `findings/finding-interface-overwrite` | open, no code; from review 3, finding 1 | every local; independent; promote to a top-level finding |

## Not done

- No memcheck, valgrind, ASAN or UBSAN run, on the base or on the prototype. Commands for the owner: `DESIGN.md` 4.5. The
  proposed fixtures do not exist yet.
- The prototype was not probed on the other 133 `std.concurrent` fixtures. No full suite and no full ownership-corpus run.
- LLVM IR of immediate lambdas before and after was not compared (risk in `DESIGN.md` 6.1).

## Next

Reviewer verdict, then owner answers to Q1-Q5 (`DESIGN.md` 6.2), then `finding-edge-drop-before-scope-end` and slice 1. R2 and R11
are memory errors in 0.39.0 (Q4).
