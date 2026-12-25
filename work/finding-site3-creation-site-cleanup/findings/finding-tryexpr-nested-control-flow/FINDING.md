# Finding: control flow nested in a block is accepted in an expression-form catch arm

Parent: `work/finding-site3-creation-site-cleanup`. Raised 2026-12-24 by the review of the parent design: the old repro R8 used
this shape. LANGUAGE_BUG, checker. The parent does not depend on it.

Spec 8.5: "Catch blocks in expression form may **not** contain `return`, `break`, `continue`, or `rethrow`" (diagnostic
`E-TRYEXPR-CONTROLFLOW`).

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Header as in the parent's `REPROS.md`. All three compile and run; each must be rejected.

```drift
fn brk(i: Int) nothrow -> Int { var s = 0; while s < 2 { s = s + 1; val x = try fa(i) catch A(e) { if e.n > 1 { break; } e.n } catch { 0 }; } return s; }
fn ret(i: Int) nothrow -> Int { val x = try fa(i) catch A(e) { if e.n > 1 { return 5; } e.n } catch { 0 }; return x; }
fn reth(i: Int) -> Int { val x = try fa(i) catch A(e) { if e.n > 1 { rethrow; } e.n } catch { 0 }; return x; }
```

`brk(4)` also leaks the caught error (net 6 against a baseline of 2). A `break` directly in the arm is rejected with
`E-TRYEXPR-CONTROLFLOW`, as it should be.

## Confirmed (code path)

`arm_result_type` in `lang/driftc/checker/__init__.py:2629-2645` looks at `block.statements` only. It does not look into
`if`, `match`, loops or nested `try`. No test in `lang/tests` names the diagnostic.

## Open

- A `break` or `continue` whose loop is itself inside the arm, and a `rethrow` in a nested catch arm, do not leave the arm. The
  spec text, read literally, forbids them too. Ask the owner before accepting or rejecting them.
- A `throw` statement in the arm is not in the 8.5 list and is accepted today (tested inside an `if`). Spec forbids it for expression-form `match`.
