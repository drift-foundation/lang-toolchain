# Finding: the caught error can be used again after a `rethrow` that was caught inside the same arm

Parent: `work/finding-site3-creation-site-cleanup`. Found 2026-12-24 while testing path-dependent error slots for the parent's
section 3.2. LANGUAGE_BUG. The parent does not depend on it and does not change it.

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Header as in the parent's `REPROS.md`.

```drift
// (a) SIGSEGV, exit 139
fn go(n: Int) -> Int { try { val q = fa(n); } catch _ { try { rethrow; } catch { } rethrow; } return 0; }
pub fn main() nothrow -> Int { return (try go(4) catch A(x) { x.n } catch { 77 }) - 4; }

// (b) `e.n` reads 0 instead of 4, exit 252
fn go(n: Int) nothrow -> Int { var r = 0; try { val q = fa(n); } catch A(e) { try { rethrow; } catch { } r = e.n; } catch { r = 50; } return r; }
pub fn main() nothrow -> Int { return go(4) - 4; }
```

The parent's prototype gives the same results.

## Confirmed (code path)

`rethrow` moves the error out of the arm's slot (`_visit_stmt_HRethrow`, `hir_to_mir.py:10052`), also when an inner `try` catches
it. The arm then goes on with an empty slot. The checker only tests that `rethrow` is inside a catch
(`type_checker.py:13713-13722`).

## Inferred

`Error` is move-only and "ownership moves back to unwinder" (spec 14.5), so a use after `rethrow` is a use after move and should
be a compile error, as it is for `move e`.
