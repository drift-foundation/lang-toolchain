# Finding: an immediate lambda whose `return` statements are all inside a nested statement is typed Void and fails in lowering

Parent: `work/finding-site3-creation-site-cleanup`. Found 2026-12-24 while writing capture repros. It is independent of
the parent and should be promoted to `work/finding-iife-return-only-in-try/`; this Job may only write in the parent folder.

## Observed (source commit `7e5ac403`, driftc 0.39.0)

```drift
module main;
pub fn main() nothrow -> Int { return (| | => { try { return 1; } catch { return 9; } })() - 1; }
```

`error: internal: MIR lowering contract failure (Void function must not have a return value (checker bug))`, exit 1.

The same error comes from an `if`/`else` as the last statement, with no `try`:

```drift
module main;
pub fn main() nothrow -> Int { val k = 1; return (| | captures(copy k) => { if k == 1 { return 1; } else { return 9; } })() - 1; }
```

## Confirmed (code path)

`_lower_lambda_immediate_call` (`hir_to_mir.py:5432`) infers the return type from the last body statement only when that
is an expression or a `return`; anything else becomes Void (`hir_to_mir.py:5637-5643`). The body then lowers `return 1` in a Void
function.

## Open

Whether the checker already has the right type for this lambda (then stage 2 should use it) or infers Void too.
A lambda with a declared return type was not tried.
