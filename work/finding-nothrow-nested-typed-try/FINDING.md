# Finding: a `nothrow` function may not nest a typed `try` in a catch-all `try`

LANGUAGE_BUG (valid program rejected), open. Met while writing tests for moves across the `try` edge; not related to that defect.

**Observed** (0.41.0 candidate; `repro.drift`). `try { try { f(true); } catch Other(e) { .. } } catch { .. }` in a `nothrow` function is rejected: `function main is declared nothrow but may throw`. The same with the expression form inside: `try { val k = try f(true) catch Other(e) { 1 }; } catch { .. }`.

**Expected.** Accepted: what the inner `try` does not match is caught by the outer catch-all (lowering routes it there), so nothing leaves the function (spec 14.6.1).

**Inferred.** The nothrow check counts the unmatched throw of the inner `try` as leaving the function without looking at the `try` around it.
