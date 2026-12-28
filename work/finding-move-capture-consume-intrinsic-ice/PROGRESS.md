# Progress

Filed 2026-12-25 with a repro, from the Copy-aggregate bare-read fix (0.40.0).

## 2026-12-28: implemented (0.41.0), ready for review

Re-verified on 7354285e: both programs still stop with `SSA: load before store for local 'a'`. The Open question is closed by
the owner's ruling 9a: the bare name is rejected.

- **Type checker** (`lang/driftc/type_checker.py`). The explicit-move gate looked at the declared parameter type, the type
  variable `T` for an intrinsic, and deferred. `_walk_implicit_cs`, which reaches every nested expression and lambda body, now
  collects the consuming-intrinsic calls; each operand goes through the same gate with the parameter type of the call site.
  Covers `drop_value`, `replace`, `write`, `ptr_write`, `maybe_write` and `dealloc` (its `RawBuffer<T>` operand is not Copy
  and an ordinary call already rejects the bare name). `Arc<T>` and other ConstShare types are rejected too: these operands
  were never shared implicitly.
- **Lowering** (`lang/driftc/stage2/hir_to_mir.py`). Confirming the explicit form found the same crash for `move a` of a
  `share` capture in a boxed lambda, at every use, not only the intrinsics: `_move_from_callback_capture_slot` took `move`
  captures only, although a `share` capture has no body local either. It takes both now, and a `share` capture whose drop can
  run user code gets the liveness flag of a `move` capture, so the environment does not destroy an emptied slot.
- Not changed: a bare name of a type both Copy and Destructible. It should duplicate (spec §4.1) but is moved, and crashes in a
  boxed lambda. Filed as `finding-consume-intrinsic-copy-destructor`.

Refactor trigger "Carry implicit-move classification structurally": considered, not fired. The rejected operand was the last
known by-value argument that accepted a bare non-Copy name, so no implicit consume is added or kept; the `share` crash was in
the shared slot helper under an explicit `move`, which the structural rewrite would not have changed.

## Existing tests that used the bare form

Migrated to `move` at the bare operands of 10 test files and 5 e2e fixtures, one test function renamed
(`test_bare_non_copy_name_is_moved_not_copied` lost its `bare`). No expectation, assertion or fixture result changed. The
owner approved exactly this edit on 2026-12-28, and confirmed the `move`-only edits in 7 stdlib files and
`examples/maybe_uninit_local.drift` and the rejection of a bare `mem.dealloc(buf)`.

Left alone: `lang/tests/memcheck/test_consume_intrinsic_uaf_carrier.py` fails on 7354285e already (a redundant `&mut raw`), and
one of its two programs is the rejected bare form.

New findings filed: `finding-consume-intrinsic-copy-destructor`, `finding-consume-intrinsic-reference-operand`, `finding-callback-of-function-value-ice`.
