# Finding: a lambda without a capture list cannot use the binder of the catch arm it stands in

Parent: `work/finding-site3-creation-site-cleanup`. Raised 2026-12-28 by the implementer while merging slice 1 onto main 0.41.0.
LANGUAGE_BUG, capture discovery (suspected). The parent does not depend on it.

## Observed

```drift
module main;
pub error A { n: Int, tag: String }
fn fa(n: Int) -> Int { if n >= 0 { throw A(n = n, tag = "x"); } return n; }
fn b4(k: Int) nothrow -> Int { var r = 0; try { r = fa(3); } catch A(e) { r = (| | nothrow => { return e.n; })(); } catch { } return r + k; }
pub fn main() nothrow -> Int { return b4(10); }
```

| tree | as above | with the parameter called `e` instead of `k` |
|---|---|---|
| main `23f45471` | `error: unknown name 'e'` | `internal: MIR lowering contract failure (field place base is not a struct (checker bug): TypeKind.ERROR …)` |
| slice 1 on its old base `8bdb4bbc` | `internal: … address-of place base type unknown in MIR lowering` | the same internal error with `TypeKind.SCALAR` |
| slice 1 on main | `error: unknown name 'e'` | the same internal error with `TypeKind.SCALAR` |

Expected: exit 13. Works today: `val n = e.n;` in the arm, and `n` in the lambda; or a capture list (`captures(move e)`, `captures(&e)`),
though a field of a captured typed binder is not readable in the lambda (`E_UNKNOWN_FIELD_ON_ERROR`, a stated limit of this release).

## Inferred

Captures are discovered before the type checker gives a catch binder its id. The read of `e` then has no id, or the id of an outer `e` that
stage 1 found, and the capture keeps it. Slice 1 corrects that id for entries of a capture list only.

## Open

- Whether a boxed callback, an expression-form arm and a whole-value use (`eat(move e)`) fail the same way.
- What a typed field read through an implicit capture should do, given `E_UNKNOWN_FIELD_ON_ERROR` for a listed one.
