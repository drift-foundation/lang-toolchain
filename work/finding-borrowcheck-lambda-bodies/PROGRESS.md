# Progress

## Research Job: diagnosis ahead of the implementation

Brief: `RESEARCH-JOB.md`. Result: `DIAGNOSIS.md`. State: revised after the first review, awaiting review. Only these two
files are added: no compiler, test, spec or version change.

- Source commit `9f5ba89a242d4b0a9bc8868929fd5c590dbd54a6`.
- All cases in `FINDING.md` reproduce. Programs and commands are in `DIAGNOSIS.md` (section 1 and the appendix).
- The prototype ran on an export of the source commit under `$TMPDIR`, never in this checkout. Its patch and all logs
  are attached to the proposal.
- Refactor-trigger scan: whole registry read, no entry fires (`DIAGNOSIS.md` section 5).

| Check | Result |
|---|---|
| Rows 1-20 and 22, source commit | all accepted; results as in the table |
| Rows 1-20 and 22, prototype | every bad body reported except 2, 7 and 22; `fn_pointer` covers 7; 2 and 22 are Open 1 |
| Row 21 (valid) | source commit: 2 destroys; prototype: rc=3, 1 destroy |
| Row 23 | source commit: accepted, 2 destroys; prototype: rejected |
| Row G, alone in its program | accepted on both; still a gap (Open 2) |
| `accepted`, 19 valid cases | same exit codes and destroy counts on both |
| Stdlib as a package (a1, `minimal`, `nested_nonretaining`) | source commit: accepted, accepted, wrongly rejected; prototype: rejected, rejected, runs 22 |
| Corpus | 53 programs (45 e2e, 6 examples, 2 for the stdlib text lambdas) compiled through lowering with the prototype: 125 lambda bodies checked, no diagnostic |
| Gate, source commit | `sh tools/baton/verify.sh`: 57 collected, 57 passed, rc=0 |
| Gate, this candidate | `sh tools/baton/verify.sh`: 57 collected, 57 passed, rc=0 |

Not run: the full suite, the full e2e corpus, memcheck and ASAN (commands for the owner in `DIAGNOSIS.md` section 7).

### Changes after the first review

- The programs and scripts moved out of this folder; what the diagnosis needs is now inside it.
- Row 21 is valid under the spec (§10.4, §11.5, §22.2.1). The proposed fix now captures by move for a by-value `match`,
  so row 21 is a positive test and row 23 a negative one. The former third open question is closed.
- Row G was measured in a program of its own.
- Package claims name only the cases that were run. a1 was rerun that way and its log kept.
- Corrected: `accepted` case 13 (was 12); which planned tests fail today; the gate time.

For the owner: two open questions (`DIAGNOSIS.md` section 6), and four separate defects that need findings of their own
(section 8). A1 comes first: an immediate lambda destroys a value it only borrowed.

## Implementation Job: borrow-check every lambda body

Brief: `JOB.md`. State: implemented, awaiting review. Base `2e6afaa4` (0.40.0, ABI 23); version and ABI unchanged, the
0.40.0 entry of `doc/history.md` has a new section "Lambda bodies are borrow-checked" with migration notes.

### What `DIAGNOSIS.md` got right and what changed since

Revalidated on the base before any edit (programs from the appendix of `DIAGNOSIS.md`, built with the base tree):

| Case | Base | Now |
|---|---|---|
| a1 (`a1_use_after_move_in_body`) | compiles; `destroy`, `String tombstone observed`, rc=134 | rejected 17:34 `cannot borrow from moved or uninitialized 'd'` |
| a2 (`a2_write_while_borrowed_in_body`) | compiles; rc=1 (freed memory) | rejected 11:3 `cannot write to 'xs' while it is borrowed` |
| a3 (`a3_use_after_move_immediate_lambda`) | compiles; rc=50 | rejected 7:64 `use after move of 'a'` |
| `variants` rows 1, 4-20 | compile, wrong results | rejected, one error per body |
| `variants` rows 2, 22 (called twice) | accepted | accepted (Open 1, below) |
| `share_moved_twice` | compiler crash (`SSA: load before store`) | rejected `use after move of 'd'` |
| `fn_pointer` | rc=50 | rejected |
| rows 21, M (valid by-value `match`) | 2 destroys | 1 destroy, same exit codes |
| row 23 (owner uses `o` after the lambda matched it) | accepted, 2 destroys | rejected `use after move of 'o'` |
| `generic_two_instances` | rc=20 | one error |
| `accepted`, 19 cases | pass | same exit codes and destroy counts |
| stdlib as a package: `minimal`, a1 | accepted | rejected |
| stdlib as a package: `nested_nonretaining` | (diagnosis: wrongly rejected) | runs 22 |
| `generic_boxed_only` (row G) | accepted | accepted (Open 2) |

Two rows of the diagnosis no longer hold on this base, because 00O (`4f430c24`) changed the checker in between:

- Row L (`captured_ref_liveness`) is already rejected on the base: a use of a reference inside a lambda counts as a use
  (`_ref_binding_ids_in_expr`). Item 5 of the proposed patch was not needed and is not in this change.
- Control C (`captured_ref_only_use`) now **compiles** on the base and returns 1 (freed memory). The diagnosis warned
  about exactly this. It is the enclosing function's rule for a callback that holds a copy of a reference, already
  recorded as open in `work/finding-array-mutator-element-borrow/findings/finding-call-result-reference-takes-no-loan`
  ("a callback that captured one"). Not changed here; the planned control test "stays rejected" was dropped.

### Change

- `lang/driftc/driftc.py`: `_borrow_check_lambda_body` in `compile_stubbed_funcs`, called from both lambda worklists
  (hidden lambdas after the nested-lambda validation, function-pointer lambdas after `_typevar_callinfo_diags`). On an
  error the body is not lowered. Errors are reported once per span and message, so a lambda in a generic function
  instantiated N times reports once. The package-consumer call of `compile_stubbed_funcs` passes `semantic_world`.
- `lang/driftc/borrow_checker_pass.py`: `BorrowChecker.lambda_captures` (`from_typed_fn(.., lambda_captures=..)`).
  `PlaceKind.CAPTURE` roots start `VALID`. A `&` capture is an entry loan (shared, whole body), so writes, moves and
  `&mut` borrows of it are the ordinary conflicts. A move out of a `&` or `&mut` capture is
  `E_MOVE_OF_BORROWED_CAPTURE`. A capture counts as defined before any statement for the scoped-callback rule.
- `lang/driftc/stage1/capture_discovery.py`: a bare root that is the scrutinee of a by-value `match` is captured by
  move when `match_consumes(key)` says the match consumes it; `match_consumes_capture(binding_types, type_table)` is the
  one test (not a reference, not Copy, type known). Passed by every caller that has types: `type_checker.py` (4 sites),
  `lambda_validate.py` (3), `non_retaining_analysis.py`, `borrow_checker_pass.py`, `hir_to_mir.py` (2), `driftc.py`.
- No stdlib, example, spec, MIR-lowering or ABI change.

Not taken from the diagnosis: checking bodies inside the enclosing function (its "alternative"). The brief asks for the
check on the hidden-lambda bodies, and the check then covers exactly what is lowered (Checker/Lowering Rule 1).

### Refactor-trigger scan (`doc/refactor_triggers.md`, whole registry read)

| Entry | Ruling | Why |
|---|---|---|
| Consolidate borrow-checker walkers | not fired | No new walker and no new escape rule: the existing checker runs on more bodies, and capture discovery got one more usage flag in its existing walk |
| Carry implicit-move classification structurally | not fired; the closest call, for the reviewer to confirm | Sharpened condition (b) is another capture-slot mis-route at a consume site. Rows 21/23 were a by-value `match` consuming a value captured by borrow. The wrong decision was the capture *kind*, made in capture discovery; with the kind right the consume goes through the already routed and pinned `_ensure_arm_scrut_ptr` path for a move capture. The registered rewrite runs after borrow checking and would not have changed the kind. No second implicit-consume position was added (condition a) |
| Add span / provenance to borrow-checker walkers | not fired | No walker changed its return shape |
| Creation-site lifetime registration | not fired | No cleanup registration changed. An immediately invoked lambda that now captures by move relies on the existing class-3 release (observed: one `destroy` on both paths of `matched_by_value_on_the_path_*`) |
| String ownership-authoring conformance matrix | not fired | No lowering or cleanup change |
| the DMIR, `RawBuffer` and FFI-handle entries | not fired | Unrelated subsystems |

### Newly rejected lambda bodies

Listed with the check in place and before any migration, by `scan_lambda_bodies.py` (attached to the proposal; it ran in
`$TMPDIR`): it runs each program through `compile_stubbed_funcs`, counts the lambda bodies the new check ran on, and
records their diagnostics, every error of the compile, and every lambda whose captures the by-value-`match` rule changed.

| Corpus | Programs | Lambda bodies checked | Diagnostics | Capture kinds changed |
|---|---|---|---|---|
| `lang/tests/codegen/e2e` cases with a lambda | 177 (163 lowered; 14 expect a diagnostic earlier and got it) | 362 | 0 | 0 |
| `examples/` (every file with a lambda) | 6 | 17 | 0 | 0 |
| `tools/perf` | 2 | 5 | 0 | 0 |
| stdlib | lowered with each of the above | counted above when reached | 0 | 0 |

Total: 185 programs, 384 lambda bodies checked, no diagnostic, no error outside the 14 expected ones.

- **In tree: none. No Drift source was edited.**
- Sources inside `lang/tests/**/*.py` (111 files mention a lambda): covered for the 33 test files run below, not for
  the others. The owner's full suite is the complete check.
- **Downstream: not enumerated here.** No downstream repository is in the worker container. To list the sites, build
  each one with this compiler; every site is an error with file and line. Shapes to expect are in the migration notes
  of `doc/history.md`.

### Tests

- New: `lang/tests/driver/test_borrowcheck_lambda_bodies.py` (30 rejected bodies in one compile, 4 function-pointer
  bodies, 4 owner uses after a by-value `match` in a lambda, once-per-generic, the capture diagnostic's code, 29
  compile-and-run cases, the package build), `lang/tests/borrow_checker/test_lambda_body_captures.py` (8 unit tests),
  `lang/tests/memcheck/test_lambda_body_moves.py` (29 cases, for the owner: not run here).
- New e2e cases: `lambda_body_use_after_move_rejected`, `lambda_body_write_while_borrowed_rejected`,
  `lambda_match_by_value_capture_destroyed_once` (compile and run; the owner's sanitizer lanes over the e2e corpus
  cover it).
- Regression first: on the base the new driver file fails 11 of 35 (the 24 that pass are valid bodies that were
  already handled correctly) and all three e2e cases fail (two compile, the third aborts on a double destroy).
- No existing test was changed.

### Open (for the owner)

1. A boxed callback whose body moves out of its own capture can be called twice (rows 2, 22). Spec §22.4 says such a
   closure is `FnOnce` only. In-tree code relies on the shape for callbacks that run once
   (`examples/sync_mpsc_queue/main.drift:24`). Not in this Job's brief; needs a finding.
2. A lambda in a generic function nobody instantiates is not checked (row G).
3. A build that emits nothing (`--test-build-only` without `-o` / `--emit-ir`) stops before lambda bodies are lowered
   and so does not report these errors. Every build that produces a binary, IR or a package does.

### Defects met on the way (not caused or fixed here; each needs its own finding)

| Defect | Evidence |
|---|---|
| `match &o { .. }` on an implicitly captured `o` in an immediately invoked lambda stops the compiler: `LLVM codegen v1: VariantTagRef value type mismatch` | same on the base; `Optional<Int>` and `Optional<D>` |
| An implicit capture that is used only inside a `match` arm is `unknown name` (`E-UNKNOWN-NAME`): capture discovery does not walk arm bodies | same on the base |
| A borrow conflict on an auto-borrowed argument of a call statement (`grow(xs);`) has no source location, in named functions too | same on the base |
| A reference binding captured implicitly and passed on as `&mut` (`p: &mut Int`, `(| | => { bump(p); })()`) did not build (clang rejected the IR; `finding-lambda-captured-array-reference`). It is now reported by the body check as `cannot take mutable borrow while borrow active on 'p'`: capture inference takes the use for a read and captures `&p` | base: clang failure; now: a diagnostic. Inference should capture `&mut p` |
| A1, A2, A4 of `DIAGNOSIS.md` section 8 | still reproduce on the base; A1 is `finding-lambda-destroys-borrowed-capture`. A3 (moves in `try` expressions, f-strings, map literals) is rejected on the base since 00O |

### Verification

In the worker container (2 CPUs, 4 GiB), CPython 3.15.3, normal lane, `DRIFT_TMP_ROOT=$TMPDIR/drift-tmp`. Logs, junit
files, the scan output and a ledger with the source identity are attached to the proposal.

| What | Collected / passed / failed / skipped | Time |
|---|---|---|
| Gate on the base: `sh tools/baton/verify.sh` | 57 / 57 / 0 / 0 | 80 s |
| Gate on the candidate with the new test files: `sh tools/baton/verify.sh lang/tests/driver/test_borrowcheck_lambda_bodies.py lang/tests/borrow_checker/test_lambda_body_captures.py` | 100 / 100 / 0 / 0 | 159 s |
| 33 test files on lambdas, captures and the borrow checker (the 2 new ones, the 15 other files of `lang/tests/borrow_checker`, 2 of `lang/tests/stage1`, 14 of `lang/tests/driver`; named in the handoff), `-n 2` | 248 / 248 / 0 / 0 | 1244 s |
| The new driver file on the base | 35 / 24 / 11 / 0 | 123 s |
| e2e runner, the 3 new cases, candidate | 3 / 3 / 0 / 0 | 38 s |
| e2e runner, the 3 new cases, base | 3 / 0 / 3 / 0 | 46 s |
| Scan of 185 in-tree programs with a lambda (above) | 384 bodies checked, 0 diagnostics | about 33 min |

- The 248-test run preceded one edit of the new driver file (its compiled program is now shared by parallel workers);
  the file ran again inside the candidate gate, 35 / 35.
- Not run: the full suite, the full e2e corpus (the scan stops before code generation), the memcheck and ASAN lanes.

For the owner (sanitizer lanes; the rejected shapes do not compile, so these cover the accepted ones):

```sh
PYTHONPATH=. ./.venv/bin/python3 -m pytest -v lang/tests/memcheck/test_lambda_body_moves.py lang/tests/memcheck/test_spawn_cb_move_capture_zero_back.py
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 -m pytest -v lang/tests/driver/test_borrowcheck_lambda_bodies.py
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize lambda_match_by_value_capture_destroyed_once
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize lambda_match_by_value_capture_destroyed_once
```

## Follow-up Job: lambda programs that the compiler crashed on or rejected

Source commit `2037f5e3`. The four items come from "Defects met on the way" above and `DIAGNOSIS.md` section 8. State:
awaiting review.

| Item | On the source commit | Evidence (parent commit fails, commit passes) |
|---|---|---|
| 1. `match &o` on an implicit capture | already fixed by 02B (`88d852b0`) | parent: `VariantTagRef value type mismatch`; now `Optional<Int>` gives 3, `Optional<D>` 33 |
| 2. capture used only in a `match` arm | already fixed by 05U (`23f45471`) | parent: `use of uninitialized 'k'`; now 43 |
| 3. A2, `*xs = [7]` | already fixed by 03E (`2037f5e3`) | parent: `deref requires a reference value`; now 2 |
| 3. A2, `xs = [7]` | compiles and runs since 02B; whether the spelling should be accepted stays open (spec 22.2.2) | parent: clang rejects the IR; now 2. Not pinned by a test |
| 4. A4, `p.xs.len` through a capture | already fixed by 02B (`88d852b0`) | parent: `field place base is not a struct`; now 32 |
| 4. A4, unannotated lambda ending in a returning `match` | **reproduces; fixed here** | was `Void function must not have a return value`; now 3 |

Cause of the last one (Confirmed): `HIRToMIR._lower_lambda_immediate_call` inferred the return type again, from the last
statement only, and fell back to `Void`. The checker had recorded `Int` in the call's `CallInfo`. Lowering now reads that
(Checker/Lowering Rule 1). An `if` tail and a block tail had the same failure.

Review follow-up: a statement-form `match` tail was lowered as a value (`_lower_lambda_block`), so an arm with a dead
`catch` stopped the compiler (`value-producing match arm must yield a value or terminate`), in immediate, boxed and stored
lambdas, annotated or not. It is now lowered as a statement, and the existing divergent-body finalizer seals the join.

Found with it: a lambda with a value on some paths only (`match` or `if` with an arm that runs off the end, or a bare
`return;` under `-> Int`) also ended in an internal error, annotated or not. The checker now rejects it with
`E-LAMBDA-MISSING-RETURN`, as spec 22.1.1 requires and as a named function is already rejected.

Refactor-trigger scan: whole registry, no entry fires. This is a return type that lowering guessed; no ownership, walker,
span or package-format defect is involved.
