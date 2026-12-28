# Finding: a catch binder with the name of a lambda parameter, read in its arm, is rejected

Parent: `work/finding-site3-creation-site-cleanup`. Raised 2026-12-26 by the implementer of slice 1, while writing the fixture
`catch_binder_shadows_owned_param`. LANGUAGE_BUG, capture discovery (suspected). The parent does not depend on it: slice 1 fixed the
unused binder (R47), and this shape is left out of its fixture.

## Observed (source commit `8bdb4bbc`, driftc 0.40.0, and the slice-1 candidate: the same)

Header as in the parent's `REPROS.md`.

```drift
fn go() nothrow -> Int { return (|e: D| => { var s = 0; try { s = s + fa(7); } catch A(e) { s = s + e.n; } catch { s = 99; } return s + e.name.byte_length(); })(mk("outer_" + "e")); }
pub fn main() nothrow -> Int { val r = go(); console.print("after\n"); return r - 14; }
```

```
X.drift:12:34: error: cannot borrow from moved or uninitialized 'e' [E-AUTO-59927fda]
```

Expected: exit 0, `drop outer_e` once, as for the same body in a named function (R44).

The same lambda compiles and runs right when

- the arm does not read its binder (R47; fixed in slice 1, an internal compiler error before);
- the lambda has an explicit capture list (`|e: D| captures(move z) => …`; in the fixture as `lambda_param_with_capture`);
- the binder has another name than the parameter.

## Confirmed (code path)

- The diagnostic comes from the borrow check of the **enclosing** function `go`, not of the lambda's own function. Its bindings there
  are `e` = 4 (the lambda parameter), `s` = 5, `e` = 6 (the catch binder); the read in the arm has id 6, the read after the `try` id 4.
- The borrow checker does not walk a lambda body. For an immediate call it asks capture discovery what the lambda takes from outside
  (`_apply_lambda_capture_moves`, `_add_lambda_capture_loans`, `borrow_checker_pass.py`).
- `discover_captures` (`lang/driftc/stage1/capture_discovery.py`) knows the lambda's own bindings by **id** for parameters, `val`s and
  consts (`lambda_local_ids`, lines 94–107). For a catch arm it only adds the binder's **name** to `lambda_local_names` (lines 303–336),
  and that set is consulted only in the branch for an explicit capture list (lines 441–454).

## Inferred

With no capture list, the read of binding 6 is taken for a use of an outer local, so the lambda "captures" its own catch binder, which
has no value in `go`. Not explained yet: why a binder with a different name passes (the place the borrow checker builds may be keyed by
name somewhere on the way).

## Proposed

Add the arm's `binder_id` to `lambda_local_ids`, for `HCatchArm` and `HTryExprArm` (the second carries it since slice 1). The
name-keyed suppression then has no user for catch binders and can go.

## Open

- Whether an expression-form arm inside a lambda has the same defect (`HTryExpr` is walked as an expression at line 341).
- Whether the hidden lambda function's own check is right once the enclosing function passes.
