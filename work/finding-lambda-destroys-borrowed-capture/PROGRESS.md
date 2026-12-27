# Progress

**Fixed, awaiting review.** One change with `../finding-lambda-captured-array-reference`. Version 0.40.0 and ABI 23 unchanged.

## Re-verified on 81ce1225

- `repro.drift`: two "destroy". With `Array<Int>` / `Array<String>` / a struct holding both: double free or crash. `captures(&d)`: clang failure.
- Also wrong there: `x += 4` in the body was lost (a copy was changed); `v.push(3); v[0] = 5;` wrote to the old array.

## Causes (confirmed) and changes

| Cause | Change |
|---|---|
| `_emit_lambda_capture_prologue` loaded the referent of a REF / REF_MUT slot into a local and registered it for drop | the local holds the reference in the slot; `_is_borrowed_capture` keeps `+=`, element writes and by-value consumers off that local |
| `driftc.py::_drain_hidden_lambda_specs` retyped the slot from "reference to the binding" to the binding's type | it is retyped to a reference to the binding |
| `_lambda_capture_ref_is_value` told explicit captures apart, but the body is type-checked the same way for both | flag removed |
| a bare `captures(&d)` name given to a `&` parameter became `&*(&d)`, a bitwise copy that was destroyed | `type_checker.py`: a borrow that the compiler adds to such a name refers to the captured value |
| `p.len` captured as a field place `len` | the type checker marks a computed property (`HField.computed`); the capture is of the subject |
| `bump(p)` with `p: &mut T` taken for a read | the type checker marks a mutable reborrow (`reborrowed_mut`); it captures `&mut`. Same for `*p = v`, `xs[0] = v` |
| `p` and `p.n` both captured: `&p.n` conflicts with the reborrow of `p` | overlapping borrowed captures become one capture of the wider place |

MOVE, SHARE and COPY storage is untouched. The marks are not written to packages (the consumer type-checks again). No boundary shape changed.

The inferred cause in `FINDING.md` was right for implicit captures. The explicit form had a second one in the type checker (row 4).

## Refactor triggers

Scanned `doc/refactor_triggers.md`. None fires. "Implicit-move classification", condition (b), is about a mis-routed *consuming* use of a MOVE
slot; here nothing is consumed. "Creation-site lifetime registration" is about MOVE / SHARE capture locals. "Borrow-checker walkers": not touched.

## Found on the way, not fixed (each has a folder in `work/`)

- `finding-explicit-borrow-capture-deref`: `*x` is rejected in the body of `captures(&x)`; needs a language decision.
- `finding-nested-lambda-use-not-captured`: a use inside a nested lambda does not count for the lambda around it.
- Fixed as a side effect: `match &o` on a captured `o` in an immediate lambda (listed by 00P as a code generation failure).

## Verification

Worker container, 2 CPUs, CPython 3.15.3, normal lane, `DRIFT_TMP_ROOT` under `$TMPDIR`. Logs and a ledger are attached to the proposal.

| What | Passed / collected | Time |
|---|---|---|
| The new driver and stage1 files on 81ce1225 | 4 / 118: the 4 are the rejected-use controls; the 107 cases share one program, which does not compile there | 132 s |
| Gate with 14 test files (list in the ledger) | 277 / 278; one compiler process was killed (exit -9, 8 workers on 2 CPUs) | 595 s |
| That test alone (`test_lambda_bodies_are_checked_when_the_stdlib_is_a_package`) | 1 / 1 | 55 s |
| Default gate, `sh tools/baton/verify.sh` | 57 / 57 | 57 s |
| e2e runner, 26 closure / lambda / capture fixtures, `--jobs 2` | 26 / 26 | 232 s |
| 68 test files on lambdas, captures, callbacks and auto-borrow | 528 / 529 | 2649 s |

- The 68-file run was before the last lowering edit. Its failure, `test_hidden_lambda_capture_local_types_ref.py`, asks for a local of type `&T` named after
  a borrowed capture; the edit added it (the local holds the reference). That file and the directly affected ones ran again after it; the rest did not.
- Single programs on 81ce1225: `captures(&d)` with `peek(d)` fails in clang, `x += 4` returns 3 instead of 7, `p.len` stops in MIR lowering.
- The 107 programs also ran once under valgrind by hand: no error, no definite leak. The memcheck and ASAN lanes did not run.

### After the review (2026-12-26, changes requested)

- The new local in the capture prologue broke `lang/tests/driver/test_owned_temp_materialization_audit.py` (reproduced: 1 failed, 7 passed). It stays
  unregistered and has the marker `# materialize-audit: allow non-owning`: it holds a pointer, the enclosing function owns the referent.
- Two cases more in `test_lambda_borrowed_captures.py`, where `p.len` is the only use of `p: &Array<String>` (a parameter and a local).
- That audit had not been run before. 15 test files that audit the compiler's source ran now: 121 / 121. The gate with 9 test files, that audit included: 209 / 209.

For the owner:

```sh
PYTHONPATH=. ./.venv/bin/python3 -m pytest -v lang/tests/memcheck/test_lambda_borrowed_captures.py lang/tests/memcheck/test_lambda_body_moves.py lang/tests/memcheck/test_copy_aggregate_no_leak.py lang/tests/memcheck/test_spawn_cb_move_capture_zero_back.py
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 -m pytest -v lang/tests/driver/test_lambda_borrowed_captures.py lang/tests/driver/test_borrowcheck_lambda_bodies.py
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize copy_aggregate_captures closures_explicit_captures_copy_mut closures_immediate_capture_block closures_share_capture_arc_generic lambda_match_by_value_capture_destroyed_once scope_fn1_borrowed_capture_accepted
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize copy_aggregate_captures closures_explicit_captures_copy_mut closures_immediate_capture_block closures_share_capture_arc_generic lambda_match_by_value_capture_destroyed_once scope_fn1_borrowed_capture_accepted
```
