# Progress: creation-site cleanup for the site-3-only locals

Implementer-owned. State on 2026-12-28: **slice 2 (catch-arm owner scope) implemented as 0.40.0, awaiting review**. Slice 1 is on
main (`edbb04ab`). The design was accepted with the owner's decisions of 2026-12-25 (`DECISIONS.md`). Slices 3-5 are not started.

Order of this file: slice 2; the merge of slice 1 onto main; the log of slice 1 on its old base; the design log, unchanged, under "Design
phase". The design's source commit is `7e5ac403` (driftc 0.39.0, ABI 23), and "prototype" there is the scratch patch it describes.

## Slice 2: catch-arm owner scope (0.40.0, ABI 23)

Source commit `edbb04ab`; "base" in this section is that commit, exported to scratch with `git archive`. `F` is
`lang/driftc/stage2/hir_to_mir.py`. Counts, times and logs of the runs are in the Job handoff.

### Version: 0.40.0, as the Job and `DECISIONS.md` Q4 require

`lang/versions.py` says 0.40.0 and ABI 23, and the note is the last section of the 0.40.0 entry of `doc/history.md`. The source commit had 0.41.0. The first two
revisions kept that, with the reasons below. The second review found that keeping it needs an explicit amendment by the owner; there is none, so the written
requirement holds. No runtime signature, layout or calling convention changed.

**For the owner to know before integration.** This takes the version of the tree back, and other text still says 0.41.0:

- `99e7b280` set 0.41.0 and opened its entry; 29 commits followed it, 22 of them with a change to `doc/history.md`. That entry is still the first in the file,
  with its heading unchanged (AGENTS.md: only the owner edits release headings).
- Slice 1 (`edbb04ab`), on which this slice builds, has its section there, with "rebuild every package with 0.41.0". Two test files say "0.41.0" in a comment.
- If 0.41.0 is the right line after all, only the version line and the place of the section have to go back.

### What changed

| `DESIGN.md` 2.2, 3.2, section 5 row 2 | done in |
|---|---|
| one owner slot per caught error, in an owner-only scope of the arm; both `try` forms; `catch A(e)`, `catch e`, `catch _`, `catch` | `F` `_open_catch_arm`, `_close_catch_arm`; `_visit_stmt_HTry` and `_visit_expr_HTryExpr` call them |
| an owner-only scope takes no other local | `F` `_push_scope(owner_only=True)`, `_registering_scope`, used by `_register_drop_local` and `_hand_over_result_temps` |
| `MirFunc.owner_slots` | `stage2/mir_nodes.py` |
| drop flag by role, every `MoveOut` of a member counts | `stage2/drop_flags.py` (`is_owner_slot`, `_has_moveout`). The rule for other locals is unchanged |
| the assertion of 3.2 | `stage2/cleanup_authoring.py`; the driver reports it as `internal: cleanup authoring contract failure (...)`, as it does for its neighbor passes, and not as a traceback |
| deleted: inline cleanup of both forms, the single-candidate throw hook, the `__discard*` branch of `_canonical_local`, one comment about them | `F` |

Refactor triggers (AGENTS.md): this slice is part of the fired entry "Creation-site lifetime registration for all site-3-only owned
locals". Scanned again: no other entry matches. The entry's text (classes 1 and 2) is not edited: `doc/refactor_triggers.md` is outside this
Job's paths, and the design closes the entry in slice 5.

### Claims of the design checked against this tree

| claim | result |
|---|---|
| R1-R8 on the base | **Confirmed**, with one difference: R7 leaks three envelopes, not two (net 14 against 10). The conditional `rethrow` out of `catch _` leaks as well now. **Inferred:** since slice 1 the slot is named from the checker's binding of `_` and not `__discard*`, so it gets a flag, and the sweep leaves flagged locals to a hook that did not exist |
| R22-R24, R37, R46, R47, R49, R64-R67 have no defect on the base | **Confirmed** as printed in `REPROS.md`. **Widened:** followed by a call that throws to an outer `try` of the same function, the same shapes leak on the base on the path that keeps the error (as R4). That is why two fixtures made mostly of these programs fail there |
| R43 | runs since slice 1 |
| `catch _` needs no name in the program, so its slot is an invented one (2.2) | **Changed.** `_` is an ordinary binder to the checker: it has a binding id. Lowering names its slot from that id, like any binder's; a program can read and move `_` in the arm (**Observed** on the base and now: `catch A(_) { .. _.n .. }`, `move _`), and with an invented slot it would meet an empty one. Pinned in `catch_arm_inner_try_keeps_error` |
| the invented slot is called `__caught_err*` (2.2) | **Changed** to `__try_err_caught*`. See "Names" |
| `drop_flags` skips every `__` name but `__match_binder_*`, so an invented slot or `__e` gets no flag (2.2) | **No longer true.** Since 0.41.0 ("A temporary made in one branch of an expression only is destroyed") an internal name is admitted if a hook sees it path-dependent. So the slots of R22-R24 and R37 would have a flag without the role. The role is still needed: for a discard of a binder with an ordinary name (R64, R65), for criteria 2a and 2c, and for the assertion |
| an arm's value is lowered outside the arm's block (2.2, "Expression form order") | **No longer true.** Since 0.41.0 the value belongs to the block (`_lower_value_block`) and is stored before the block's scope ends; its temporaries go to the scope around. That scope is now the arm's owner-only scope, so the hand-over passes it by (`_registering_scope(below=1)`). Pinned by `try_expr_arm_result_temporary`, whose output is the same on the base |
| no slot can reach the assertion | Holds for every program tried here (tests, the fixtures below, the probe's corpus) |
| the pair `MoveOut` + `DropValue` of an owner slot can only come from the program (2.2) | **Confirmed**: the inline arm cleanup is gone; the other places name `__match_scrut_tmp*` and `__assign_old_*` |

**Names.** `__try_err_caught*` instead of the design's `__caught_err*`. The name has no meaning to any pass: flag and assertion ask
`owner_slots`. The reason is an existing test: `stage2/test_creation_site_owner_slots.py` (slice 1) finds a binder's slot as "a local, not called
`__try_err*`, that a caught error is stored in", and expects one. With the design's name nine of its cases also counted the invented slot of the
`catch { .. }` arm next to it. No test edit is approved for this slice (Q3), and `driver/test_hidden_lambda_local_types.py` already treats
`__try_err*` as the family of the compiler's own error slots, so the invented slot has a name of that family. If the owner prefers the
design's name, that helper needs an edit.

### Regression first

The new tests on the base (new files copied in, nothing else changed):

| test file | base | what fails there |
|---|---|---|
| `driver/test_catch_arm_owner_scope.py` (8 fixtures) | 6 failed, 2 passed | `catch_arm_inner_try_keeps_error`, `catch_arm_inner_try_then_rethrow`: SIGSEGV. `catch_arm_exits_release_error`, `catch_arm_rethrow_caught_inside`, `catch_binder_conditional_discard`, `try_expr_arm_throwing_call`: allocations left (40, 12, 4 and 24 blocks; one caught error is 4). The two that pass pin today's behavior, as the design has it: `try_expr_arm_result_moves_binder`, `try_expr_arm_result_temporary` |
| `memcheck/test_catch_arm_error_lifetime.py` | 26 failed, 191 passed | `break` and `continue` with a binder; `rethrow` after an inner throw (all binders); a throwing call under an outer `try` (both forms); `rethrow`, `throw e`, `move e` on one path and `return` on the other; the ASAN case |
| `stage2/test_catch_arm_owner_slots.py` | all but one fail | no `owner_slots`; the hand-built pins |

The rows of the table that pass on the base are the ones without a defect; the design asks for the whole table. The rows added after the first review
(unconditional discards, the binder as the arm's value) are of that kind.

### Pins

- 3.1, 3.2 and 4.3 for binders: `stage2/test_catch_arm_owner_slots.py`. It lowers 109 small functions through the driver pipeline (14 shapes for
  every kind of binder, 13 more for named ones, among them `catch __e`), and follows **every path** of the MIR after cleanup authoring with the drop
  flags evaluated: an owner slot is never emptied twice, never overwritten while it holds an error, and holds none at a `Return`. That covers
  both branches of R22, R23, R37 and R64-R67. Next to it: the arm-end hook lists the slot alone; a throw caught inside the arm has no hook with
  the arm's slot, one that leaves the arm has it after the store of the new error; one flag-guarded drop after the statements that follow the
  `if`, or one drop on the edge if nothing follows; no second drop after an unconditional discard, for
  `core.drop_value(move e)` and `(move e);`, in both `try` forms; a binder that is the arm's value (`catch e { move e }`) goes from the slot into the
  result before the arm's hook and is dropped nowhere; a binder and the parameter or local it
  shadows end in their own scopes; no site-3 drop in any of them; hooks are built in two places only; the assertion, on hand-built MIR and as a
  diagnostic of the driver; the flag by role.
- 4.2: `memcheck/test_catch_arm_error_lifetime.py`, one program with 216 cases, and one ASAN case for R2. A caught error captured by an
  immediate lambda (6.1) is a row.
- The negative case for a `break` in an expression-form arm (4.2) belongs to `findings/finding-tryexpr-nested-control-flow` and is not here.

### Site-3 probe

Done again after the first review: the first run left out fixtures whose program exits with 1 on purpose (`void_throw` among them), did not have the
controls R34, R35 and R72, covered six more names on the candidate than on the base, and this file said wrongly what the six were.

The probe of `DESIGN.md` 1.3 (a wrapper around `build_destructible_plan`, stopped after the plan slot), with the same inputs on both trees: all 342
fixtures with a `catch` in their own code but the 15 whose `expected.json` declares diagnostics (they must not compile), and 20 programs of
`REPROS.md`. Single-file fixtures are compiled in groups, each under a module name of its own; every compile has the library's functions too. All 327 fixtures
and 20 programs reach the plan slot on both trees. **Observed:**

| site-3 drops | base | candidate |
|---|---|---|
| class 1 and 2, the caught error | 112: 58 in `std.concurrent`, 41 user binders, 13 `catch _` | **0** |
| class 3, a capture | 4 | 4, the same: `z` in four immediate lambdas of slice 1's fixtures (slice 3) |
| owned parameter of an empty lambda body: R34, R35 | 1 each | 1 each (slice 3) |
| ordinary local discarded on some paths: R72 | 1 | 1 (`finding-conditional-discard-no-flag`) |

The controls show that the probe sees what is left. Not probed: the 15 rejected fixtures, which the records name, and the fixtures without a
`catch` of their own, where only a library function could be of class 1 or 2.

### Ownership corpus

A sample; it does not establish 4.6 for the whole universe. That is the owner's `just ownership-corpus-verify` (lane rule). The Job handoff has the
counters of every fixture of the sample on both trees (`corpus-counters.json`).

`tools/drift_corpus_audit.py --only` over 43 fixtures on both trees: every 40th name of the reviewed baseline's 969 (25), eleven chosen for their `catch`
shapes (one of them is among the 25), and the eight new ones. All compile on both. **Observed:**

- 34 of the 35 old fixtures: `events`, `c3_moveout_owned` and `site_class:moveout_expansion` rise together and nothing else moves. By 7 in 15 of them, also in
  programs without any `try`: that is the library. By 8, 9 or 10 in the others, which have arms of their own. `algo_binary_search_basic` has 8 as 4.6
  says; `closures_share_capture_arc_generic` has 7, where 4.6 has 10 for all slices together, 3 of them for the capture.
- **One rule of 4.6 is too narrow:** `catch_binder_visible_in_arm` moves its binder always (`val moved = move e;`). The deleted inline cleanup emptied
  the empty slot once more; that `MoveOut` is gone, so `c3_moveout_zero_safe` falls by 1, `c3_moveout_owned` rises by 8, and `events` and
  `site_class:moveout_expansion` by 7. The three counters do not rise by the same amount in a fixture whose arm always gives its error away.
- The new fixtures: `c3_moveout_flag_guarded` rises in three (rethrow, discard and move on one path), as 4.6 allows; `c3_moveout_zero_safe` falls in three, as above.
- **Hard gates:** all zero on the candidate. On the base `c3_moveout_not_owned` is 29, all in five of the new fixtures. **Inferred:** the inline
  cleanup and the throw hook emptied a slot that `rethrow`, a move or an earlier throw had emptied. The 35 old fixtures have zero on both.

### Test edits (`DECISIONS.md` Q3)

None. Three new test files and eight new e2e fixtures; no existing test or fixture was changed.

### Cost

Each arm now ends in a cleanup hook, and `cleanup_authoring` rebuilds the ledger of the function after every hook it changes. **Observed** on
one `main` with 60 expression-form `try` of three arms each: 49 s on the base, 60 s now, of which about 27 s are the standard library. One
measurement; smaller functions were not timed. The rebuild per hook is older than this slice.

### Not changed

- `findings/finding-typed-catch-view-scope`: its scope exists now (`_open_catch_arm`). The view is still registered where it is first used.
- `findings/finding-rethrow-consumes-caught-error`: a second `rethrow` after one that was caught inside the arm still sends an empty error on
  (SIGSEGV where it is read), and a read of the binder still gives 0. **Observed** the same on both trees.
- `findings/finding-tryexpr-nested-control-flow`: the checker still accepts a nested `break`, `return` or `rethrow` in an expression-form arm. Those
  programs leaked one error (**Observed** on the base, net 6) and do not any more (net 2): the arm's scope covers these exits too.
- `findings/finding-conditional-discard-no-flag`: the rule for ordinary locals is as it was.

### Verification

The gate with the three new test files as arguments, once on the base (new files copied in) and once on the final candidate, each in a copy under
`$TMPDIR`. The memcheck file is a new test file of this Job, and the acceptance asks for its result before and after, so it is run by name; the memcheck and ASAN
**lanes** were not run.

The first attempt also ran unchanged existing files (try/catch lowering, cleanup authoring, drop flags, site 3, catch binders). That is outside the Job's
verification scope, was not repeated, and is no evidence for this candidate. It did find the name clash described under "Names".

### After the first review

| finding | answer |
|---|---|
| release target | kept in that revision; changed to 0.40.0 after the second review, see "Version" |
| probe and corpus evidence | both done again with the same inputs on both trees; the records are in the handoff; the two sections above are rewritten. Two statements were wrong: what the six extra fixtures were, and that the library accounts for 8 (it is 7) |
| missing cases | unconditional discards, both spellings, now also in expression form and with `__e` (memcheck file), and for both spellings and forms in the stage-2 pin; a binder that is the arm's value itself, in the stage-2 file, the memcheck file and `try_expr_arm_result_moves_binder`. Source can express that case: the attempt has the type `Error` and throws from its argument (`try made(fa(n)) catch e { move e }`). What cannot be written is an attempt that is itself a throwing function returning `Error`: code generation does not support that result type (older, not part of this) |

No compiler source changed in that revision, and only the version line in the next.

### Not run, for the owner

No full suite, no memcheck, valgrind, ASAN or UBSAN lane, no ownership-corpus run over the whole universe. From `DESIGN.md` 4.5:

```
just test-memcheck
DRIFT_ASAN=1 just test                               # or the ASAN half of run-all-tests.sh
just ownership-matrix-asan && just ownership-matrix-memcheck
just ownership-corpus-verify                         # eight new fixtures appear as new names; then promote after review
```

The new file and the eight fixtures alone:

```
PYTHONPATH=. ./.venv/bin/python3 -m pytest -v lang/tests/memcheck/test_catch_arm_error_lifetime.py
C="catch_arm_inner_try_keeps_error catch_arm_inner_try_then_rethrow catch_arm_exits_release_error catch_arm_rethrow_caught_inside catch_binder_conditional_discard try_expr_arm_throwing_call try_expr_arm_result_moves_binder try_expr_arm_result_temporary"
DRIFT_ASAN=1 DRIFT_UBSAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $C
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $C
```

### Next

Review of slice 2. Then slice 3 (`work/finding-edge-drop-before-scope-end` is closed), which adds the captures to `owner_slots`.

## Slice 1 on main (0.41.0, ABI 23)

Slice 1 was accepted on 2026-12-28 on base `8bdb4bbc` (0.40.0), 31 commits behind main. This section is its merge onto main `23f45471`. "Main" is
that commit. The section after it is the log on the old base: its version, line numbers and test counts are of that base, and where the two
disagree this section holds.

### How the conflicts were resolved

Each file was merged three-way (old base, main, accepted slice). Conflicts, and places that merged without one but were wrong:

| file | main had | result |
|---|---|---|
| `stage2/hir_to_mir.py`, `driftc.py`: explicit reference captures | `captures(&x)` and implicit `&` captures hold a reference in the slot and in the local, for both kinds (0.40.0, "A borrowed capture of a lambda is a reference to the value"); `lambda_capture_ref_is_value` is gone | main's code, unchanged. The slice's own fix of the same defect (fifth review) is dropped, also the parts of it that merged cleanly (`explicit_ref` in the capture prologue, `explicit_ref_roots` in the driver). Its two tests stay and pass |
| `hir_to_mir.py`: name of the hidden env parameter | the same line without the deleted flag | `hidden_env_param_name(lambda_id)` in both places |
| `checker/__init__.py`, `user_facing_binding_name` | also shows `__shadowing_<N>_<name>` as `<name>` and `__recv<N>` as "the receiver" (leading-dot arguments) | all three: a `match` binder only in its dotted form, then main's two forms |
| `borrow_checker_pass.py` | two new messages that print a place's name (move of a borrowed capture; `&mut` through a shared reference, reworded) and an early return between the move checks | main's control flow and wording; the two new messages go through `user_facing_binding_name` too |
| `type_checker.py`, parameter ids | `wanted = param_types.keys()`, for an order that does not depend on the hash seed | main's order, read from the slice's `declared_param_ids` |
| `stage1/capture_discovery.py` | the walk of `for`, `match`, `assert`, f-string and `catch` bodies; a catch binder is known by its name in its arm | main's walk; the slice's source spelling in the shared-capture message. A comment that said a `try` expression's binder never has an id is corrected |
| `provisional_dmir_v0.py`, `ast_to_hir.py`, `borrow_materialize.py`, `normalize.py`, `place_canonicalize.py` | unrelated changes next to the slice's | both |
| `doc/history.md` | | the slice's section moved from the 0.40.0 entry, where the merge put it, to the end of the 0.41.0 entry; "rebuild with 0.41.0"; the bullets on reference captures removed (main's own entry); "Not fixed here" checked again (below). No heading line changed |

Main's four `HIRToMIR` constructions are the same four; each passes `param_binding_ids`. Main adds no other place that builds a `HCatchArm` or
`HTryExprArm`. The leading-dot names `__recv<N>` and `__shadowing_<N>_<name>` are plain identifiers and were left as they are: the design
names four forms (2.2), and a source binding with such a name still has its own id and so its own slot. **Open:** its diagnostics would show
the suffix only.

### Where the changes meet

**Observed:** a catch binder with the name of a lambda's own parameter, read in its arm, needs both sides. On main the capture walk no longer
takes the binder for a capture, and the compile then stops with `param drop disagreement` because binder and parameter share a slot; with the
slice it runs. New fixture `catch_binder_in_lambda_bodies` (statement and expression form, in a `for` body, boxed with an `assert`, in two
instantiations of a generic function, and a binder with the name of a leading-dot receiver), added to the list of
`driver/test_catch_binder_slot_identity.py`, which this slice created.

### Test edits (`DECISIONS.md` Q3), complete list

- `lang/tests/packages/test_package_v0_determinism.py`: `payload_version == 2` becomes `== 3`.
- `lang/tests/driver/test_driftc_package_v0.py`: the same.
- `lang/tests/driver/test_catch_binder_sibling_name_reuse.py`: module docstring only; it says "since 0.41.0".

No assertion on behavior changed, and no other existing test was edited.

### Verification

Everything ran in a copy of the candidate under `$TMPDIR`. The final gate's command, counts, time and log are in the Job handoff.

Not run, for the owner: the commands under "Not run, for the owner" below, with `catch_binder_in_lambda_bodies` added to the two fixture lists.

## Slice 1 on its old base (0.40.0, ABI 23)

Source commit `8bdb4bbc` (driftc 0.40.0, ABI 23). "Base" in this section is that commit, exported to scratch with `git archive`. Everything
ran in the drift-lang worker image (2 CPUs, 4 GiB). Logs, the test ledger and the per-program results are attachments of the Job handoff.

### Log

- 2026-12-26, first attempt: regressions, fix, pins, history entry, child finding. The attempt ended without a response (the provider
  process was killed); its edits were kept as the Job's checkpoint commit. No verification had been recorded.
- 2026-12-27, second attempt: read the checkpoint against `DESIGN.md`, `DECISIONS.md` and the tree (below), added one pin (`match` binders
  of a synthesized `const_share`), ran the regressions on the base and on the candidate, ran the gate on both, wrote this log.
- 2026-12-27, first review: changes requested, three findings and notes on the verification scope. Third attempt, same day: reproduced
  each finding, fixed them, added pins, ran the gate again with the changed test files as its arguments. Answers below.

- 2026-12-27, second review: changes requested, two more gaps in parameter identity, one more diagnostic, and the gate evidence.
  Fourth attempt, same day: reproduced each, fixed them, added pins, ran the gate from a copy of the candidate. Answers below, after
  those to the first review.

- 2026-12-27, third review: changes requested, one more gap in parameter identity for package bodies and two more diagnostics.
  Fifth attempt, same day: reproduced both, fixed them, found and fixed one more diagnostic by trying the checker's errors over a
  `match` binder one by one, added pins. That attempt's session ended while its candidate gate was running; none of its edits or runs
  were kept. Sixth attempt: the same edits made again from the reviewed checkpoint, and every run made again. Answers below, after
  those to the second review.

- 2026-12-27, fourth review: changes requested, two capture paths that still select the wrong slot. Seventh attempt, same day:
  reproduced both, fixed them, added pins, filed one child finding for an older defect that the second fix makes reachable. Answers
  below, after those to the third review.
- 2026-12-27, fifth review: changes requested, one finding: the child finding of the fourth revision (a lambda that captures an
  `Error` by reference releases it) is a regression for a catch binder and has to be fixed here. Eighth attempt, same day: fixed at
  its cause, which is wider than the child finding said; child finding closed. Answers below, after those to the fourth review.
- 2026-12-28, sixth review: changes requested, one finding: a catch binder read in an expression-form `try` in a generic function
  or a method of a generic type is rejected once instantiated; the base compiles it. Owner's start note of the same day: add that
  program as compile-and-run regressions that fail on the candidate, fix the root cause, re-run the Job's existing tests, change
  nothing else. Ninth attempt: done so. Answers below, after those to the fifth review.

### Answers to the first review of slice 1

"Previous candidate" is the reviewed tree, checkpoint `ba3cc7f0`, exported to scratch with `git archive`.

1. **Pass 1 of the CLI did not give the type checker the declared parameter ids. Fixed; narrowed.** **Observed** on the previous candidate:
   Pass 1 takes the id of the nested `val e` for the unread parameter `e` (`param_bindings` `[7, 5]` against the declared `{e: 4, k: 5}`).
   Without packages the driver checks every function a second time, with the map, and lowers from that result, so the reviewer's program
   compiles and runs right through `--dev --stdlib-root`. When a package is consumed (the deployed stdlib is one) lowering reuses the Pass 1
   result: the program compiles, runs, and **the outer parameter is never destroyed**. Fix: Pass 1 passes
   `preseed_scope_bindings=hir_block.param_binding_ids` (`driftc.py`); `check_function` also reads the map from the body it is given when
   the caller passes none (`type_checker.py`); and where there is no map at all (HIR decoded from a package, a lambda body) the scan for a
   parameter's id skips every id that a declaration inside the body carries (`HLet`, `HLocalConst`, `HParam`, `match` and `catch` binders).
2. **The id counter did not know the supplied parameter ids. Fixed.** **Observed** on the previous candidate with the fixture below, whose
   first function has an unread owned parameter and six catch arms: `NotImplementedError: LLVM codegen v1: phi with mixed incoming types`.
   A body that declares nothing has no id for the counter to start above, and the first arm got the parameter's id. Fix: `check_function`
   moves the counter past every supplied and every declared parameter id before it allocates one (`type_checker.py`).
3. **Borrow errors printed the generated name of a `match` binder. Fixed.** **Observed**: `use after move of '__match_binder_.1_x'`. The
   14 messages of `borrow_checker_pass.py` that print a place's base name, and the note about a captured borrow, now go through
   `user_facing_binding_name`. The place itself keeps the internal name. A source name `__match_binder_1_e` is printed as written.
4. **Verification scope. Changed as asked, except the place of the runtime archives.** The gate was run with the changed test files as
   its arguments (`sh tools/baton/verify.sh -n 2 <files>`; the last `-n` wins). No unchanged test file was run this time; the 13-file
   run of the first proposal is not repeated and is not part of this candidate's evidence. **Observed:** with the runtime archives built
   under `$TMPDIR` (`DRIFT_RUNTIME_BUILD_ROOT`) the gate test `test_pex_deployed_readonly_install_tree` fails, on the base as on the
   candidate, because the deploy step takes the archives from `build/runtime_libs` of the checkout only
   (`tools/deploy/steps/bundle.py:164`). The gate was therefore also run as the script is written, and `build/` was removed from the
   checkout afterwards. Changing the script or the deploy step is outside this Job's scope.

### Answers to the second review of slice 1

"Reviewed checkpoint" is `43e103b2`, exported to scratch with `git archive`.

1. **A local directly in the body replaced the declared parameter id. Fixed.** **Observed** on the reviewed checkpoint with
   `fn direct_val(e: D) nothrow -> Int { val e = 5; … return e; }`: the stage-1 map gives `e` the id of the `HLet` (3 and 3), the
   program compiles and runs, and `outer_a` is never destroyed; with a droppable local the incoming value is destroyed when the local is
   initialized. **Observed** the same on the base: it is older than this slice, and the first revision made the checker's first pass trust that map. Fix:
   `lower_function_block` (`stage1/ast_to_hir.py`) reads the parameters' ids before it lowers a statement.
2. **The fallback for package bodies could hand a parameter's id to a catch. Fixed.** **Observed** on the reviewed checkpoint: a
   consumer of a package whose first function is `pub fn f(e: Bool) nothrow -> Int { assert(e); return try fa(7) catch e { 1 }; }` is
   rejected with `lib.drift:6:9: error: use of uninitialized 'e'`. Fix, both parts in `type_checker.py`: `_seed_binding_id_counter` ends
   with a walk of every node of the body (`iter_hir_walk`), so the counter starts above every id the HIR carries, also in forms its own
   walk does not follow; and `check_function` moves the counter past every parameter id, whatever its source, before the parameters are
   seeded.
3. **The shared-capture error printed the generated name. Fixed.** **Observed** when a package is emitted:
   `capture '__match_binder_.1_x' is shared; capture &mut __match_binder_.1_x to mutate`. Without `--emit-package` the same program
   printed `x` already (another diagnostic path). `stage1/capture_discovery.py` now prints the source spelling in both places of the
   message; the note about a captured reference value in `borrow_checker_pass.py` does too.
4. **Gate evidence. Done as asked.** The base gate ran first. Then the gate ran, unchanged, from a copy of the whole candidate under
   `$TMPDIR` (every tracked and new file; compared with the candidate's digests before the run), with its runtime archives in that
   copy's own `build/runtime_libs`, and with all eight new and edited test files as arguments at 2 workers. This file, the history
   entry and every source and test file were closed before that run started; its numbers are therefore not here but in the Job
   handoff (`test-ledger.json` and the log).

Pins added to `lang/tests/driver/test_param_declared_binding_ids.py` (five tests, nine in the file): the body-level `val` compiled and
run, and its checker result and MIR (the map's id is not the `HLet`'s, the slot `e` keeps type `D` and is never stored to); the package
function compiled into a consumer and run, and its checker result and MIR after decoding (no map, parameter and arm ids apart, the
parameter's slot `Bool`, the binders' slots `Error`); the shared-capture error with both spellings and no generated name in a message
or note. All five fail on the reviewed checkpoint.

Pins of the first revision: `lang/tests/driver/test_param_declared_binding_ids.py` (four tests: the consumer build run; the consumer build's checker
result and MIR, with the parameter's declared id, a slot of its own type and no store to it; the catch arms of three functions with
ids apart from the parameter's; the two spellings in borrow errors) and the e2e fixture `param_unread_owner_keeps_its_slot` (nine
functions, each destroying its outer value once), added to the list of `test_catch_binder_slot_identity.py`.

Found while writing the fixture, older than this slice and not part of it: an immediate lambda without a capture list that uses a
`Bool` parameter of the enclosing function as a condition does not compile (clang). Child finding
`findings/finding-immediate-lambda-implicit-bool-capture`. The fixture passes the flag as a lambda parameter.

### Answers to the third review of slice 1

"Reviewed checkpoint" is `c464ba03`, exported to scratch with `git archive`.

1. **A package parameter named only in a capture list lost its identity. Fixed.** **Observed** on the reviewed checkpoint with the
   review's function as the first of a library module: the consumer build stops with a Python traceback,
   `RuntimeError: SSA: load before store for local '__b1' … fn=acme.pkgcap::f`. The recovery of a parameter's id for a body without a
   declaration map looked at `HVar` only; the capture entry kept the stage-1 id, the parameter got a fresh one. Fix
   (`type_checker.py`, `_scan_param_binds`): an `HExplicitCapture` that names a parameter is a reference to it, under the same
   exclusion of ids declared in the body. The complete counter walk stays.
2. **Two diagnostics printed the generated match name. Fixed, and a third one found and fixed.** **Observed** on the reviewed
   checkpoint: the hints `copy __match_binder_.1_x` and `move __match_binder_.2_x` of a `share` expression, and
   `no matching overload for function '__match_binder_.3_f' with args []`. To look for more, one function was written for each checker
   error I could think of that names a binding (share, call through a function value with wrong arity, keyword and type arguments,
   call of a non-function, unknown field and method, assignment and `+=` to an immutable binder, `&mut` of it, passing it to a
   `&mut` parameter), each over a `match` binder. One more printed the generated name:
   `cannot auto-borrow '__match_binder_.12_x' as &mut: …`. The others print no binding name there (the plain assignment reports
   nothing in the type check; its error belongs to the borrow check, whose messages the first revision covered). Fixes:
   `type_checker.py` (the two share hints; the auto-borrow messages; a note of the `&mut` error that is attached only when a span is
   missing) and `checker/call_resolver.py` (the arity error) go through `user_facing_binding_name`. **Open:** this was a search by
   example, not a proof that no message is left; a diagnostic that prints a binder's name through a path not tried here would still
   show the generated form.

Pins added to `lang/tests/driver/test_param_declared_binding_ids.py` (three tests, twelve in the file): the package function with the
capture list compiled into a consumer and run; its checker result and MIR after decoding (the capture entry carries the parameter's
id, the catch arm another, the environment is loaded from the slot `e`, no `__b<N>` local exists); and the checker errors above in one
source, with the four fixed texts, a source name `__match_binder_1_e` and `__match_binder_1_f` verbatim, and no generated name in any
message or note. All three fail on the reviewed checkpoint and on the base.

### Answers to the fourth review of slice 1

"Reviewed checkpoint" is `700fdc9d`, exported to scratch with `git archive`.

1. **A normalized temporary could take a package parameter's id. Fixed.** **Observed** on the reviewed checkpoint with the review's
   function: the consumer build stops with a Python traceback, `NotImplementedError: LLVM codegen v1: cannot load from address-taken
   local '__tmp_borrow1' without a known type`. Fix (`stage1/normalize.py`, `_assign_missing_binding_ids`): after its own scan, a walk
   of every node of the block (`iter_hir_walk`: `binding_id`, the arms' `binder_id` and `binder_ids`), and the declared parameter ids
   passed in from `normalize_hir`; a temporary's id is above all of them. This happens before the driver takes the block for the
   package.
2. **An explicit capture inside a catch arm reached the shadowed parameter. Fixed.** **Observed** on the reviewed checkpoint: the
   review's function in both forms compiles and returns the parameter's value (exit 42); with `captures(move e)` in the arm, a read of
   the parameter after the `try` is rejected with `use after move of 'e'`. Fix (`type_checker.py`, the capture list of an `HLambda`): a
   capture entry that already carries an id is resolved against the scopes that enclose the lambda, as an `HVar` is; the lambda's own
   scope is skipped. The entry's id, the ids of the reads in the lambda body (which resolve through the lambda's scope) and the
   capture kinds derive from that one id. Both forms of the review's function are now rejected:
   `cannot copy 'e': type 'Error' is not Copy (use move e)`.
   - **Seen while pinning (Observed):** the driver checks a function more than once on the path without packages, and the checks share
     HIR nodes below the arms. The ids of a later check are written into the lambda that an earlier check's body also holds. Lowering
     uses the last check, whose body is consistent; the pin therefore looks at the last check only. Not changed, and older than this
     slice (a read of the binder in an arm is rewritten the same way).
   - **An older defect is now reachable (Observed):** `catch e { (| | captures(&e) …)() }` was rejected on the base and on the
     reviewed checkpoint with `cannot borrow from moved or uninitialized '_b'`, an error that names nothing in the program. It now
     compiles, and aborts at run time in the runtime's String contract check. The cause is not the catch binder: a reference capture of
     an `Error` held in an ordinary local (`val x = move e; (| | captures(&x) …)()`) aborts the same way on the base. The lambda
     releases what it borrowed. Child finding `findings/finding-lambda-ref-capture-of-error-releases-it`. `captures(move e)` works and
     is what the pins use. **This is a compile error turned into a run-time abort for that one shape; it is not fixed here**, and the
     history entry says so.

### Answers to the fifth review of slice 1

"Reviewed checkpoint" is `c4f921c7`, exported to scratch with `git archive`.

1. **Borrowing a catch binder in a lambda released the error. Fixed, at its cause.** The review's trace is right in every step that
   I checked, and the cause reaches further than a catch binder and further than `Error`. **Observed** before the fix, by printing
   what the prologue of each hidden lambda is given: for `captures(&x)` of an `Error`, a `String`, a struct and a `Cell` alike, the
   environment field type and the type of the lambda's local were the type of `x`, not a reference. **Observed** results on the
   reviewed checkpoint: the binder in both forms and an `Error` in an ordinary local compile and abort (exit 134); a heap `String`
   and a struct with a `String` field captured by reference do not compile (clang: `drift_string_retain` of a pointer; `extractvalue`
   of a pointer); the `String` case fails the same way on the base. So an explicit reference capture of anything that needs
   destruction, in an immediately called lambda, did not work before this slice either; the fourth revision made the binder reach it.
   Fix, three places:
   - `lang/driftc/driftc.py`, hidden-lambda lowering: for a whole-local capture of kind `REF`/`REF_MUT` from an explicit capture list
     the environment field type is the reference to the root's type (it was overwritten with the root's type), and the lambda's local
     gets that reference type before the body and its prologue are lowered (it was corrected only after lowering, when the cleanup
     hook had the root's type already).
   - `lang/driftc/stage2/hir_to_mir.py`, `_emit_lambda_capture_prologue`: for such a capture the local receives the field as it is,
     no copy of a view, and is not registered for destruction. Where the driver left the local untyped as a reference (it does so when
     it does not know the root's type), the local takes the field's reference type there.
   - the same file, the two places in type inference that give the type of a read of a captured name: with the field typed as a
     reference, an explicit capture is read through it as an implicit one is. **Observed:** without this the field read `h.n` in a
     lambda with `captures(&h)` no longer compiled (the name was a `&H` to inference and an `H` to the read, which loads through the
     address). Before, the driver's overwrite made the field type the root's, and inference returned that; the result for the body
     is therefore unchanged.
   The first step alone (the local's type) fixed `Error` and the struct and left `String` failing: the field's type is what later
   passes read on the instruction that takes the field out of the environment. That is the evidence for changing the field type as
   the review asks, and not the local alone.
   - The child finding is closed (fixed directly); its `PROGRESS.md` has the outcome.
   - `doc/refactor_triggers.md` scanned for this defect: no entry's trigger is an explicit reference capture typed as an owner (the
     capture entries there are about callback captures and implicit moves). No runtime signature or layout changed: ABI 23 stays.
   - **Not measured:** the tests run the programs without memcheck or ASAN. That the error is released exactly once is pinned
     structurally (no release, retain or drop in any of the lambdas' emitted code; the release stands in the function around them),
     and by the run.
   - **Not looked at:** a lambda with an explicit reference capture that is NOT called on the spot (stored, or passed as a
     callback). Those go through the same driver code; the existing tests of that kind were run (see Verification), nothing was
     added for them.

Pins added to `lang/tests/driver/test_param_declared_binding_ids.py` (two tests, nineteen in the file): one source with the binder
borrowed in a statement-form arm (twice in a row) and in an expression-form arm, both under a parameter `e: Int` that is read after
the arm, an `Error` in an ordinary local, and a heap `String` borrowed twice. Compiled in full and run; and, in process: the capture
entries carry the arm's id, the six lambdas' field and local types are `&Error` / `&String` when the prologue has run and nothing is
registered for destruction, no lambda's emitted code has a release, retain or drop, and the function around each has the release.

### Answers to the sixth review of slice 1

"Reviewed checkpoint" is `9ff94a05`, exported to scratch with `git archive`.

1. **A catch binder read in an expression-form `try` in a generic function was rejected after instantiation. Fixed, at the cause the
   review names.** Regression first: the new file `lang/tests/driver/test_generic_catch_binder_instantiation.py` (4 tests) on the
   working copy before any edit, which is the reviewed checkpoint: 4 failed, with `use of uninitialized 'e'` on each of the six
   expression-form lines and `use of uninitialized 'x'` on the statement-form lines.
   - **Confirmed** cause, as the review's trace has it: `inst_hir = normalize_hir(template_hir)` in the driver. Normalization builds
     new statements and arms and keeps the expressions below them, so the instantiation's body and the template's body had two arms
     and one `HVar` for the read. The checker allocates a catch binder's id per check; the instantiation's check wrote its id into the
     shared read (`_clear_var_binding_ids` had cleared it there first), and the template's arm kept the id of the template's own
     check. The borrow checker checks the template too.
   - Why other bindings never showed it: a `val` has its id from stage 1, the same in every check, so a shared read gets the same id
     again. A catch binder is the binding whose id the checker allocates.
   - Why the base compiled the expression form: there the borrow checker found the binder's ids by name in the arm, whatever the arm
     said. This slice replaced that with the arm's id, which is right only if the arm and its reads belong to one body. The statement
     form used the arm's id before this slice and is rejected on the base (the review's `a01b`; reproduced by the new test).
   - Fix (`lang/driftc/driftc.py`, one line and its comment): the instantiation's body is normalized from a deep copy of the
     template's body. The driver copies HIR the same way for hidden lambdas and for the package snapshot. Nothing in the borrow
     checker changed: it still marks the arm's id and nothing else.
   - The statement form is fixed by the same line, and pinned. I kept that pin although the owner's note names the expression-form
     program only: it is the same cause, no further code, and the review asks for a child finding otherwise.
   - **Measured:** the copies cost under 0.05 s in a compile of 27 s (the expression-form test source, 133 block copies counted
     including nested blocks).
   - **Not changed, by the owner's note ("change nothing else"):** the review's non-blocking notes. No pin was added that reads
     through a captured reference; `ref_receiver_captured_cell_run` was not run.
   - **Still true and not changed:** without packages the driver checks one function more than once, and those checks share nodes
     (the fourth review's answer). The new identity test looks at every body the borrow checker is given, templates and
     instantiations, in both forms, and finds each read under its arm's id; it would show a body of that kind that goes to the borrow
     checker in a stale state. It cannot show one that does not reach the borrow checker.
   - `doc/refactor_triggers.md`: no entry's trigger is an instantiation that shares nodes with its template.

Pins, `lang/tests/driver/test_generic_catch_binder_instantiation.py` (new, 4 tests): one program with generic functions that read
an expression-form catch binder (one instantiation; two, one of them with a parameter that is destroyed; two `try` with one binder
name; an arm whose value is a `String` field of the error) and a method of a generic variant, compiled and run, output compared line
by line; the same for the statement form (function with two instantiations, and a method); and for each form, in process, every
body handed to the borrow checker (templates and instantiations): each read of the binder carries its arm's id, and no read object
belongs to two functions.

Pins added to `lang/tests/driver/test_param_declared_binding_ids.py` in the fourth revision (five tests, seventeen in the file then): the package with the
temporary compiled into a consumer and run; the body as it comes out of the package before any check (the temporary's id is not the
capture's) and after (parameter, temporary and catch arm have three ids; the environment is loaded from the slot `e`); a source with a
lambda in a statement-form arm, in an expression-form arm and before the `try`, compiled and run; its identities (inside an arm the
capture's id is the arm's, before the `try` it is the parameter's; the parameter's slot is never moved from or stored to); and the
rejection of the review's function in both forms.

### What changed

| `DESIGN.md` 2.2 / section 5 row 1 | done in |
|---|---|
| `HTryExprArm.binder_id`, set by the checker | `stage1/hir_nodes.py`; `type_checker.py` (the expression-form arm now records its id, as the statement form did) |
| kept through every HIR rewrite | every construction of `HTryExprArm` and `HCatchArm` outside the two that create an arm from the AST: `ast_to_hir.py` (the match-arm rename), `borrow_materialize.py`, `place_canonicalize.py`. The rename of a statement-form arm uses `dataclasses.replace`, which keeps the field. `normalize.py`, `hir_utils.py`, the driver's walkers and capture discovery read arms and build none. The package codec writes and reads every dataclass field |
| stage 2 names the slot from the arm's id, both forms | `HIRToMIR._catch_binder_id`; in strict typed mode a named binder without an id stops the compile |
| `_find_binder_binding_id` deleted | gone; nothing in stage 2 scans an arm body for a binder |
| parameter binding ids passed to `HIRToMIR` | `param_binding_ids`, from `TypedFn.param_bindings`, at all four constructions in `driftc.py`; stored before the constructor asks for any slot. A parameter's raw name goes to those ids only |
| the four invented names | `core/internal_names.py` makes and recognizes them: `__match_binder_.<N>_<src>`, `<name>.b<id>`, `__imm_env_.<N>`, `__env_.<N>`. `_canonical_local`, `user_facing_binding_name` and the borrow checker's shortcut ask `is_match_binder_name` |
| `payload_version` 3, one constant | `PAYLOAD_KIND`, `PAYLOAD_VERSION` and `payload_refusal` in `packages/provisional_dmir_v0.py`; the manifest writer, the payload writer and the reader's check use them |

Refactor triggers (AGENTS.md): this slice is part of the registered entry "Creation-site lifetime registration for all site-3-only owned
locals", fired by the owner on 2026-12-23. No other entry matches. The entry stays open until slice 5.

### Claims of the design checked against this tree

| claim | result |
|---|---|
| the binder's identity is found by a scan that has no case for `throw` and finds nothing for an unused binder (1.4) | **Confirmed**, R9 and R10 on the base |
| `_canonical_local` gives the parameter's slot to any binding with its name that is not yet in `_local_binding_ids`, and the constructor asks while that set is empty (2.2) | **Confirmed**, R43-R48 on the base |
| the three stage-2 name filters can keep the old prefix test (2.2) | **Confirmed**: `drop_flags.py`, `destructible_authority.py` and `string_ownership_analysis.py` test `startswith("__match_binder_")`, which the new form also passes. Not changed |
| the number stands in three places and the reader's text says "requires payload_version 2" (2.2) | **Confirmed**. **Narrowed:** the reader's check was an `AssertionError`, so a wrong version ended in a Python traceback. It is now a `package` diagnostic with exit code 1, on stderr and in `--json`; the design asked only for the text |
| the search for the binder is in stage 2 (1.4) | **Widened (Observed):** not only there. The borrow checker had the same name-keyed search for expression-form arms. R9 in expression form was rejected on the base with a spanless `use of uninitialized 'e'`. It now uses the arm's id, as it did for the statement form. The search stays as the path for an arm without an id (HIR that the checker has not seen), for both forms, as before |
| `e__b8` in R62 | the number is the binding id of the inner `e` and depends on the text before it. With the header of `REPROS.md` it is 8 on this base too; in the fixture, which has another header, it is 9 |
| R47 (a binder with the name of a lambda parameter) | **Narrowed:** fixed for a binder that the arm does not read, as R47 has it. If the arm reads the binder and the lambda has no capture list, the program is rejected before lowering, on the base and now (`cannot borrow from moved or uninitialized 'e'`; run again on both trees in this attempt). That is capture discovery, not slot identity: child finding `findings/finding-catch-binder-named-like-lambda-param`. The fixture has the shape with a capture list, which works |

Seen and left alone, outside the four names of 2.2:
- `__b<id>` as a whole name (`hir_to_mir.py` `_expr_from_capture_key`, `_place_from_capture_key` and the capture prologue; `driftc.py` in the
  hidden-lambda preseed) is still a plain identifier. It is used only for a binding id that has no recorded name. Whether a program can reach
  that was not examined. **Open**, not filed.
- `__discard*` and the registration of the binder are slice 2.
- Debug info takes its names from the MIR locals. A shadowing local is now `<name>.b<id>` there and a `match` binder
  `__match_binder_.<N>_<src>`; a debugger needs quotes for a name with a dot. The history entry names the new forms.

### Regression first

The programs of `REPROS.md`, each compiled in full and run, on the base and on the candidate (**Observed**):

| program | base `8bdb4bbc` | candidate |
|---|---|---|
| R9 | exit 251 (`e.n` reads 0) | exit 0 |
| R10 | does not compile: `internal: MIR lowering contract failure (field place base is not a struct (checker bug): TypeKind.ERROR …)` | exit 0, `drop outer_e` once |
| R43, R44, R45 | the same internal error | exit 0, `drop outer_e` once |
| R46 | the same internal error | exit 0, `drop outer_e` once per call (two calls) |
| R47 | the same internal error, in `__lambda_go_0_0` | exit 0, `drop outer_e` once |
| R48 | the same internal error with `TypeKind.SCALAR` | exit 0, `drop outer_e` once |
| R57, R58 | the same internal error, `base=__match_binder_e` | exit 0, `drop outer_e` once |
| R59 | clang rejects the IR: the env struct stored where a `ptr` is expected | exit 0, `drop cap_z` once |
| R60 | clang rejects the IR: env struct against `D` | exit 0, `drop cap_z`, `drop outer_e`, once each |
| R61 | Python traceback: `NotImplementedError: LLVM codegen v1: local '__env_0' storage type mismatch` | exit 0, `drop par_p`, `drop cap_z`, once each |
| R62 | clang rejects the IR: `D` against `DriftString` | exit 0, `drop three_e`, `drop one_e`, once each |

Every base cell is what `REPROS.md` records for `7e5ac403`; every candidate cell is its prototype column. These 14 single runs are
from the first proposal (the reviewed candidate). They were not repeated after the revision; the fixtures, which hold the same
programs, were.

The new tests on the base (the six new test files and the five fixtures copied into the export; nothing else changed there): 34 failed, 1 passed and
one file could not be collected (16 failed with the tests of the first revision, 21 with those of the second, 24 with those of the third, 29 with those of the fourth, 31 with those of the fifth; the one that passes is named in the table). "Reviewed" is the candidate of the first proposal, `ba3cc7f0`, with the tests of the revision.

| test file | base | candidate |
|---|---|---|
| `driver/test_catch_binder_slot_identity.py` (5 fixtures) | 5 failed. `catch_binder_sibling_throw_use` stops at `use of uninitialized 'e'` (its expression-form function), so the wrong value of R9 shows in the R9 row above and not here; the other four stop in lowering. Reviewed: `param_unread_owner_keeps_its_slot` fails with `phi with mixed incoming types` | 5 passed |
| `driver/test_package_payload_version.py` | 5 failed (no constant; version 2 is read; versions 3 and 4 end in an `AssertionError` that says "requires payload_version 2") | 5 passed |
| `borrow_checker/test_try_expr_arm_marks_own_binding.py` | 2 failed (no `binder_id`; `use of uninitialized 'e'`) | 2 passed |
| `stage2/test_creation_site_owner_slots.py` | not collected: `lang.driftc.core.internal_names` does not exist | 24 passed |
| `driver/test_param_declared_binding_ids.py` (4 tests of the first revision) | 4 failed. Reviewed (`ba3cc7f0`): 4 failed (the parameter is not destroyed; `param_bindings` is `[5, 3]` for the declared `[2, 3]`; the first catch arm has the parameter's id 1; `use after move of '__match_binder_.1_x'`) | 4 passed |
| the same file, 5 tests of the fourth revision | 5 failed. Reviewed checkpoint `700fdc9d`: 5 failed | in the candidate gate |
| `driver/test_generic_catch_binder_instantiation.py` (4 tests of the sixth revision) | 3 failed, **1 passed**: the expression-form program compiles and runs on the base (the regression was this slice's); the statement form is rejected with `use of uninitialized 'x'`; the two identity tests fail. Reviewed checkpoint `9ff94a05`: 4 failed | in the candidate gate |
| the same file, 2 tests of the fifth revision | 2 failed (the compile stops with `param 'e' in stmt_ref: has_drop() is True at post-pass but was 'no_drop' at lowering time`: on the base the binder takes the parameter's slot, the defect this slice began with). Reviewed checkpoint `c4f921c7`: 2 failed (the full compile stops in clang on the `String` lambda; in process the lambdas' field and local types are `Error` and `String`) | in the candidate gate |
| the same file, 3 tests of the third revision | 3 failed. Reviewed checkpoint `c464ba03`: 3 failed, the capture case with `SSA: load before store for local '__b1'` | in the candidate gate |
| the same file, 5 tests of the second revision | 5 failed (the body-level `val`: `outer_a` is not destroyed, as on the reviewed checkpoint; the package function is rejected when its package is emitted, `use of uninitialized 'e'`). Reviewed checkpoint `43e103b2`: 5 failed | in the candidate gate |

The first four fixtures also passed in the e2e lane's own runner (`lang/tests/codegen/e2e/runner.py --summarize`, 4 of 4) for the first
proposal; that run was not repeated.

### Test edits (`DECISIONS.md` Q3)

Three existing files, and nothing else in them:

| file | edit |
|---|---|
| `lang/tests/packages/test_package_v0_determinism.py:70` | `payload_version == 2` becomes `== 3` |
| `lang/tests/driver/test_driftc_package_v0.py:731` | the same |
| `lang/tests/driver/test_catch_binder_sibling_name_reuse.py` | module docstring only: the statement that expression-form arms carry no `binder_id`, and the text of pin 3 that repeated it. No code line and no assertion changed |

No behavior assertion changed. No other existing test was edited. The tests that name `__match_binder_` need no edit: the hygiene tests
look for the prefix in diagnostics (`driver/test_match_binder_diagnostic_hygiene.py`, run, passes), and
`stage2/test_drop_flags.py` and `stage2/test_destructible_authority.py` build their MIR by hand with names that the unchanged prefix
filters accept (not run).

New files: `lang/tests/driver/test_catch_binder_slot_identity.py` (compiles and runs the five fixtures),
`lang/tests/driver/test_param_declared_binding_ids.py`,
`lang/tests/driver/test_package_payload_version.py`, `lang/tests/stage2/test_creation_site_owner_slots.py` (the naming pins of 4.3 that
belong to slice 1), `lang/tests/borrow_checker/test_try_expr_arm_marks_own_binding.py`, and the e2e fixtures
`catch_binder_sibling_throw_use`, `catch_binder_unused_shadows_owned_local`, `catch_binder_shadows_owned_param`,
`source_names_like_invented_names`, `param_unread_owner_keeps_its_slot`.

Pins of 4.3 that wait for slice 2, because they need the binder in a scope: "one hook that lists the binder", and every pin about
`owner_slots`.

### Verification

The runs of the last attempt, in this order, none of them side by side with another gate run. Worker image, 2 CPUs, 4 GiB, no swap.
Counts, times, exit codes and logs are in the Job handoff (`test-ledger.json`, `logs/`); this file was closed before the candidate gate
started, so that the gate ran on the final bytes of every file of the candidate.

| run | tree | command |
|---|---|---|
| gate | base `8bdb4bbc`, export under `$TMPDIR` | `sh tools/baton/verify.sh -n 2` |
| the new test file of the sixth revision | reviewed checkpoint `9ff94a05`, export under `$TMPDIR`, with that file copied in | `pytest -n 2 lang/tests/driver/test_generic_catch_binder_instantiation.py` |
| the six new test files | base, with those files and the five fixtures copied in | `pytest -n 2 <6 files>` |
| gate with the nine new and edited test files and five existing files on explicit reference captures | copy of the candidate under `$TMPDIR` | `sh tools/baton/verify.sh -n 2 <14 files>` |

- The nine files: the six new ones (`driver/test_catch_binder_slot_identity.py`, `driver/test_package_payload_version.py`,
  `stage2/test_creation_site_owner_slots.py`, `borrow_checker/test_try_expr_arm_marks_own_binding.py`,
  `driver/test_param_declared_binding_ids.py`, `driver/test_generic_catch_binder_instantiation.py`) and the three edited ones of
  the list above.
- On the base the expression-form run test of the newest file **passes**: that program is the regression of this slice's earlier
  candidates, not a defect of the base. Its three other tests fail there.
- The `-n 2` after the script's own `-n8` is the one pytest uses; the container has 2 CPUs.
- Development runs on the working copy are not evidence and are listed in the handoff. The two fail-before runs followed one after
  the other, then the candidate gate alone.
- Nothing was built in the checkout: the gate's archives are in the copy's `build/runtime_libs`, every other build under `$TMPDIR`.
- Not run on this revision: the 14 single programs of "Regression first", the e2e runner, any unchanged test file outside the gate's
  default set. The gate runs of the earlier attempts were for earlier candidates and are not this candidate's evidence.

### Not run, for the owner

No memcheck, valgrind, ASAN or UBSAN lane, no full suite, no ownership-corpus run. Slice 1 adds no memcheck file (4.2 starts with slice 2).
Commands, from `DESIGN.md` 4.5:

```
just test-memcheck
DRIFT_ASAN=1 just test                               # or the ASAN half of run-all-tests.sh
just ownership-matrix-asan && just ownership-matrix-memcheck
just ownership-corpus-verify                         # the five new fixtures appear as new names; then promote after review
```

The five fixtures alone, under ASAN/UBSAN and under valgrind:

```
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize catch_binder_sibling_throw_use catch_binder_unused_shadows_owned_local catch_binder_shadows_owned_param source_names_like_invented_names param_unread_owner_keeps_its_slot
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize catch_binder_sibling_throw_use catch_binder_unused_shadows_owned_local catch_binder_shadows_owned_param source_names_like_invented_names param_unread_owner_keeps_its_slot
```

### Child findings of slice 1

| finding | status | relation |
|---|---|---|
| `findings/finding-catch-binder-named-like-lambda-param` | **closed** on main 0.41.0: main's capture walk and this slice together; outcome in its `PROGRESS.md` | capture discovery and slot identity |
| `findings/finding-lambda-ref-capture-of-error-releases-it` | **closed**: fixed directly in the revision after the fifth review; outcome in its `PROGRESS.md` | hidden-lambda lowering in the driver and the capture prologue |
| `findings/finding-immediate-lambda-implicit-bool-capture` | **closed** on main 0.41.0 by "An immediate lambda reads a captured `Bool` or a captured field through its reference"; outcome in its `PROGRESS.md` | lambda capture lowering |
| `findings/finding-implicit-capture-of-catch-binder` | open, no code; found in the merge, seen on main, on the accepted slice and on the candidate | capture discovery; independent of every slice; can be promoted |

### Next

Review of slice 1 on main, then slice 2 (catch-arm owner scope), which uses the arm's id from this slice.

## Design phase

State on 2026-12-25: design revised after the fifth review. No source, test, spec or version change in that phase.

### Deliverables

- `DESIGN.md`: the design. `REPROS.md`: 85 programs, with results on the base and on the prototype.
- `findings/`: nine child findings, and one that is a top-level finding now (below).

### Log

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

### Answers to the first review

| # | finding | result | change |
|---|---|---|---|
| 1 | a `rethrow` caught inside the arm makes `__caught_err*` path-dependent | reproduced: the first prototype leaks where the base does not (R22, R23) | drop flag for `__caught_err*`, assertion, new proof (`DESIGN.md` 2.2, 3.1, 3.2); fixture and matrix row |
| 2 | the env owner is below the unwind range of an expression-form `try` | reproduced: R25 and R27 not fixed by the first prototype | the env owner gets its own owner-only scope (2.3); handler in the same function in every argument row (4.2) |
| 3 | SHARE and COPY do not consume the source | the table row was wrong; the code and the prototype were right | row split (3.1); R27, R28 and a fixture that reads the source afterwards |
| 4 | R8 mixed a valid and a forbidden shape | confirmed. Only the forbidden half leaked on the base, so a split was not enough | new valid R8 with the same leak; the forbidden shape is a child finding; the matrix keeps control flow to the statement form |

### Answers to the second review

| # | finding | result | change |
|---|---|---|---|
| 1 | an empty immediate lambda body returns before the prologue and the exit hook | reproduced, a leak on the base too (R29, R31-R33); owned parameters of such bodies are dropped by the sweep only (R34, R35) | the early return goes, prologue and hook run for `{}` (`DESIGN.md` 1.2, 2.3, 3.1); `{}` and `{ return; }` are separate rows (4.2); fixture and pins; slice 3 |
| 2 | the flag and the assertion go by spelling | reproduced: the second prototype leaks in R37 where the base does not; R38-R42 leak on the base | `MirFunc.owner_slots` holds the role, flag and assertion read it (2.1, 2.2, 3.2); both branches in MIR and lifetime tests with `__` names |
| 3 | a binder shares the slot of a parameter with its name | reproduced: ICE on the base (R43-R47), also for a `val` (R48); the second prototype, run on R43 and R44, has it too | a parameter's raw name goes to its own binding id only (2.2, 3.1); fixture, pins; slice 1 |
| 4 | slice 5 asked for too little | right, it was a mistake in the text | slices 1-4 landed and the full matrix green before the deletion; what can be developed independently is a separate paragraph (section 5) |

### Answers to the third review

| # | finding | result | change |
|---|---|---|---|
| 1 | assigning to a capture called `__z` loses the old value | reproduced in the third prototype (R51-R56) | both overwrite classifiers read `owner_slots`, with the Array zeroing from the same set; a planner check (`DESIGN.md` 2.1, 2.3, 3.1); fixture `imm_capture_overwrite`, lifetime row, pins; slice 3 |
| 2 | a binder can still share a slot with a parameter or with the env carrier | reproduced on the base and in the third prototype (R57-R61); R62 is a further case | invented names get a dot, the match-binder shortcut asks for that form (2.2); `payload_version` 3, because packages carry HIR; fixture `source_names_like_invented_names`, pins; slice 1 |
| 3 | R41 gets no flag | right, the text was wrong. Read in the final MIR: no flag, zeroed slot, one unguarded drop | 3.2 has a table by type, the pins are split in two groups (4.3); R63 for variants |

### Answers to the fourth review

| # | finding | result | change |
|---|---|---|---|
| 1 | a conditional discard gives an owner slot no flag, and the assertion stops the compile | reproduced (R64, R65, R68, R70, R71); the base runs R64 and R65 right and aborts in R68 | every `MoveOut` of an owner slot counts; the full admission rule and why the pair can only come from the program (`DESIGN.md` 2.2, 2.3, 3.2); edges for `B` and `C` (3.1); fixture `catch_binder_conditional_discard`, rows in both lifetime files and a pin (4.1-4.3); acceptance of slices 2 and 3. Ordinary locals: `finding-conditional-discard-no-flag`, a condition of slice 5 |
| 2 | `payload_version` 3 breaks two exact pins and the reader's message | right | both tests in 4.4 and Q3; one constant for both writers, the reader and its message (2.2); acceptance of slice 1 |
| notes | view registration in an owner-only scope; stale output in the R62 log; open numbers | right | the view becomes a second owner slot (`finding-typed-catch-view-scope`); the run script deletes old output first and R62 was run again; numbers stay as stated |

### Answers to the fifth review

| # | finding | result | change |
|---|---|---|---|
| 1 | with a flag, a value can be destroyed before its scope ends | reproduced on base and prototype (R75-R85) | edge form only if the hook is the first instruction of its block: `finding-edge-drop-before-scope-end`, before slice 3 and before the finding for ordinary locals (`DESIGN.md` 3.2, section 5); rows in 3.3; wording in 3.1, 3.2 and 4.3; fixture `imm_capture_drop_at_scope_end` and output after every conditional move in 4.2; counters in 4.6; risk in 6.1. No early destruction is kept, so no question to the owner |

### What was measured and how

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

### The prototype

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

### Child findings

| finding | status | relation |
|---|---|---|
| `findings/finding-conditional-discard-no-flag` | open, fix tried in the prototype; from review 4, finding 1 | **after the edge finding and slices 2 and 3, before slice 5** |
| `work/finding-edge-drop-before-scope-end` | promoted to a top-level finding, its status is there; from review 5 | **before slice 3** |
| `findings/finding-typed-catch-view-scope` | resolved 2026-12-30 (its `PROGRESS.md`) | after slice 2, which adds the arm scope it needs |
| `findings/finding-arm-result-temporaries` | open, waits for an owner decision; case (c) added | independent; slices 2 and 4 keep today's behavior |
| `findings/finding-iife-return-only-in-try` | open, no code | unrelated to cleanup; promote to a top-level finding |
| `findings/finding-tryexpr-nested-control-flow` | open, waits for an owner decision; from review finding 4 | checker; independent |
| `findings/finding-rethrow-consumes-caught-error` | resolved 2026-12-30 (its `PROGRESS.md`) | checker; independent |
| `findings/finding-argument-values-on-throw` | open, no code | every call, not only immediate ones; promote to a top-level finding |
| `findings/finding-double-underscore-locals` | open, waits for an owner decision; from review 2, finding 2 | ordinary locals; independent; promote to a top-level finding |
| `findings/finding-interface-overwrite` | open, no code; from review 3, finding 1 | every local; independent; promote to a top-level finding |

### Not done

- No memcheck, valgrind, ASAN or UBSAN run, on the base or on the prototype. Commands for the owner: `DESIGN.md` 4.5. The
  proposed fixtures do not exist yet.
- The prototype was not probed on the other 133 `std.concurrent` fixtures. No full suite and no full ownership-corpus run.
- LLVM IR of immediate lambdas before and after was not compared (risk in `DESIGN.md` 6.1).

### Next

Reviewer verdict, then owner answers to Q1-Q5 (`DESIGN.md` 6.2), then `finding-edge-drop-before-scope-end` and slice 1. R2 and R11
are memory errors in 0.39.0 (Q4).
