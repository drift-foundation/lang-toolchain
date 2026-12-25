# Finding: the typed-catch field view is materialized once, at first use, in whatever scope that use is in

Parent: `work/finding-site3-creation-site-cleanup`. Found 2026-12-24 while probing catch-binder lifetimes for the
design. LANGUAGE_BUG, stage 2 (HIR→MIR).

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Borrowing a field of a typed catch binder twice aborts when the first borrow is in a nested block. Header as in the
parent's `REPROS.md`.

```drift
fn use1(s: &String) nothrow -> Int { return s.byte_length(); }
fn go(n: Int) nothrow -> Int { try { return fa(n); } catch A(e) { var r = 0; if e.n > 5 { r = r + use1(e.tag); } r = r + use1(e.tag); return r; } catch { return 99; } }
pub fn main() nothrow -> Int { val a = go(1); val b = go(9); if a != 35 { return 1; } if b != 70 { return 2; } return 0; }
```

Result: `[drift:contract] String tombstone observed (byte access)`, SIGABRT (exit 134). The same happens when the first
borrow is in an `else` block that does not run (`if e.n > 5 { r = 1; } else { r = use1(e.tag); } return r + use1(e.tag);`
with `n = 9`).

In an expression-form arm the view leaks instead: `val r = try fa(3) catch A(e) { use1(e.tag) } catch { 0 };` leaks one
String (net 3 against a baseline of 2). There the view is registered in the scope around the `try`, is live only on the
catch path, and is skipped at the scope exit.

## Confirmed (code path)

`_get_or_materialize_typed_catch_storage` (`hir_to_mir.py:6617`) builds a parallel struct local on the first borrow,
registers it with `_register_drop_local` in the innermost open scope (`:6779`) and caches it by binding id for the whole
function (`:6646`, `:6781`). A later borrow outside that block gets the cached name, but the storage was dropped with the
block, or was never written on the path taken.

## Proposed

Materialize the view at arm entry, in the arm scope the parent design adds (parent `DESIGN.md` 2.2), when the arm body borrows a
field of the binder. The view then dominates every use and dies with the binder.

That scope is owner-only: `_register_drop_local` skips it and registers in the scope below. Called as it is today, the helper would
still put the view below the arm, where the expression form leaks it. So the view becomes a second owner slot: its name is appended
to the arm scope directly, after the caught error, and put in `MirFunc.owner_slots`. It is stored before the body runs, nothing
moves it, and it is live at every edge out of the arm, so it needs no flag. The hook drops it before the error. See `PLAN.md`.

The parent's prototype does not fix this one.
