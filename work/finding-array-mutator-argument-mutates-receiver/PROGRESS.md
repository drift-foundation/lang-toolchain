# Progress

State: findings of the first review answered, awaiting review. Base 2e6afaa4, version 0.41.0 (user-visible change, AGENTS.md versioning rule), ABI 23. Promoted from the element-borrow finding.

## Re-verification on 2e6afaa4

Reproduced. `repro.drift` stops at its first assertion (`xs.push(xs.remove(0))` kept the old length). As e2e cases on the base:
`array_push_removed_from_same_array` exits 4 instead of 3, `array_push_argument_grows_array` aborts (-6),
`array_method_argument_changes_array` crashes (-11).

## Decision: evaluate the arguments first, do not reject

- The specification has no rule that rejects these programs. §1.3 forbids another use of the owner while it is borrowed; no borrow is
  live when the argument runs, and the borrow checker takes the receiver's loan after the arguments. §2.x says arguments evaluate left to right.
- The specification does not say at which point the automatic receiver borrow (§3.6) starts. A declared `self: &mut T` method still rejects
  the same shape (`conflicting borrows in the same statement`). No spec text or type-checker rule was changed; whether the two
  should agree is a question for the owner.

## Change

`stage2/hir_to_mir.py::_lower_array_intrinsic_method`: one loop lowers all arguments, left to right, before the `LoadRef` of the
header; the branches read `arg_vals`. The PLAN proposed moving the `LoadRef` in each branch; one place cannot be forgotten by a later method.
The receiver's address is still computed before the arguments. If the array is inside an array element, the argument may move it:
`bs[0].items.get(grow(bs))`. The borrow checker held the element for the mutating methods only, so with the first version of this change that
program crashed (segmentation fault; found by the review). `borrow_checker_pass.py` now holds the element for `get` too
(`borrows_receiver`), and the program is rejected like its `push` form. An argument that only reads `bs` is accepted.

Checked for `get`, all rejected: the element reached through a reference to the outer array, through `&mut bs[0].items`, `&bs[0]`, a `for`
variable and a `bs.get(0)` payload.

It also settles, in the same loop:
- `insert` evaluated its value before its index;
- `xs.get(f());` with an unused result did not evaluate `f()`;
- `xs.get(grow(xs) + 10)` tested the index against the old length, and `set` could write into the freed buffer.

## Refactor-trigger scan

"String ownership-authoring conformance matrix" is the closest entry (double free, "container transfer"). It does not match: the defect
is a stale array header, independent of the element type (the repro uses Int), not a wrong retain, release or droppable set. No other entry is near.

## Found on the way, not fixed (own folders)

- `work/finding-leading-dot-argument-not-lowered`: `xs.push(.len)` crashes the compiler.
- `work/finding-push-immediate-lambda-argument-type`: `xs.push((| | => ..)())` is typed against the array.

## Verification

Worker container, 2 CPUs, normal lane, on the state after the first review.

| What | Collected / passed / failed / skipped | Time |
| --- | --- | --- |
| The three new e2e cases on the base | 3 / 0 / 3 / 0 | 67 s |
| `test_array_mutator_receiver_loan.py`, new element `get` sites, before the borrow checker change | the 4 new sites were accepted | |
| `test_array_mutator_receiver_loan.py` | 18 / 18 / 0 / 0 | 93 s |
| `test_array_*.py`, `lang/tests/borrow_checker`, `stage2/test_hir_to_mir_array.py`, ABI stamp, contract and audit files | 199 / 198 / 1 / 0 | 875 s |
| 106 e2e cases on arrays, containers and vectors, with the three new ones | 106 / 106 / 0 / 0 | 1260 s |
| Gate `sh tools/baton/verify.sh` | 57 / 57 / 0 / 0 | 62 s |

- The one failure was a new test site, `bs[0].items.get(more_bags(bs));` as a statement. It was rejected as intended, but the
  test needs a line and the error had none. An error in a call used as a statement has no line for the `push` form either
  (existing limitation, not changed). The site is now `val o = ..`; the file was run again (18 of 18). No compiler source changed after the long runs.

Logs: in the Job's attachments. Not run here, for the owner (memcheck, ASAN):

```
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize array_push_removed_from_same_array array_push_argument_grows_array array_method_argument_changes_array
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize array_push_removed_from_same_array array_push_argument_grows_array array_method_argument_changes_array
just ownership-matrix-asan
just ownership-matrix-memcheck
./run-all-tests.sh
```
