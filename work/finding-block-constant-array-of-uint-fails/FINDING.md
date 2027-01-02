# Finding: a block constant of type `Array<Uint>` is an error of clang

LANGUAGE_BUG (valid code does not compile), open. Met while fixing `work/finding-constant-array-lent-to-a-function-is-freed`; older than that work and independent of it.

- **Observed:** `repro.drift` stops with `clang failed: ... expected type`; the emitted global is `[2 x i64] [i64 <lang.driftc.core.types_core.UintConst object at 0x...>, ...]`. The same constant at module scope works. `Array<Uint64>` takes the same path (not run). The specification (3.9) lists both element types and gives block constants the same initializer rules.
- **Confirmed (code path):** `_visit_stmt_HLocalConst` in `lang/driftc/stage2/hir_to_mir.py` keeps the result of `_eval_hir_const_value`, whose elements are `UintConst` or `Uint64Const`. `validate_const_value` (`lang/driftc/core/types_core.py`) unwraps them for a module constant. For a scalar `_emit_local_const` converts with `int(val)`; for an array it passes the list on.
- **Proposed:** store the value that `validate_const_value` returns.
