# Finding: an assignment to a captured `var` in a callback is lost

LANGUAGE_BUG (silent wrong value, compiler crash), open. Met while fixing `work/finding-assignment-to-an-immutable-binding-is-accepted`; older than that work (same result on `53308a6b`) and independent of it.

- **Observed:** `repro.drift` exits 7, not 8; also with `captures(copy n)`. With `n += 1` instead of `n = 8` the compiler crashes: `RuntimeError: SSA: load before store for local 'n'`.
- **Observed:** a field of a captured struct (`s.n = 8`) is written, and an immediately invoked lambda with `captures(move n)` gives 8.
- **Inferred:** `_visit_stmt_HAssign` in `lang/driftc/stage2/hir_to_mir.py` handles a whole-name target that is a capture slot only for borrowed captures; for an owned one it stores to a local of that name, while a read takes the slot.
- **Open:** the specification (§22.2.2) says `move x` and `copy x` bind `x: T`, not whether the captured name can be assigned. If it can, the value must persist between calls, and the old value must be released; if not, both forms need a diagnostic.
