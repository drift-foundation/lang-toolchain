# Finding: the result of `mem.replace` used as a statement is not released unless it is a `String`

LANGUAGE_BUG (leak), open. Met in the review of the discarded `String` result fix (0.41.0); present before it and not caused by it.

**Observed** (0.41.0, on 7354285e and on the candidate of the `String` fix; allocation tracking on). Both programs exit 0.

| Program | Live at exit |
|---|---|
| `leak_replace_struct.drift`: `mem.replace(h, Holder(...));`, `Holder` holds a `String` | 1 block, 24 bytes |
| `leak_replace_array.drift`: `mem.replace(a, [3, 4]);` on an `Array<Int>` | 1 block, 24 bytes |

Reproduce: copy a program to a new e2e case as `main.drift`, with `"alloc_track_leak": true` in its `expected.json`, and run
`lang/tests/codegen/e2e/runner.py <case>`.

**Confirmed (code path).** `HIRToMIR._visit_stmt_HExprStmt` (`lang/driftc/stage2/hir_to_mir.py`) lowers an intrinsic call
in its own branch and returns. After `lower_expr` that branch drops the result only when the return type is `String`.
`REPLACE` yields the old value through `MoveOut`, so the statement owns it, whatever its type.

**Open.** Which other value-returning intrinsics can yield an owned non-`String` result as a statement, and whether any of
them yields a view that must stay without a drop. Each needs a look before the type test is removed.
