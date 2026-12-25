# Plan

Do this after `finding-edge-drop-before-scope-end` and parent slices 2 and 3, and before slice 5. Without the edge finding, a flag
for these locals would destroy them too early (R76, R77), which the sweep does not do today.

1. Regression first, driver compile-and-run: R72, R73 and R74, for a `val`, a `var`, a parameter and a `match` binder; with
   `core.drop_value(move z)` and with `(move z);`; both branches; types Destructible struct, String, `Callback0<Int>`, a caught
   error in a `var`; in a loop. R72 and R74 fail on the base; R73 passes and must stay so. Then the order, with output after the
   `if`: R76 and R77 pass and must stay so; R84 (a local of a nested block is dropped at the function's `Return`) and R85 (not the
   reverse of the declarations) fail on the base. A memcheck case for both branches.
2. Proposed: every `MoveOut` counts in `drop_flags`, for every local that passes the name filter. The parent does this for
   `owner_slots` already. `_has_user_moveout` and its exception go away.
3. Before step 2, check again that lowering emits no `MoveOut` + `DropValue` pair of its own on a local without a `__` name. After
   parent slice 2 there are two left, on `__match_scrut_tmp*` and `__assign_old_*`.
4. A stage-2 pin: a local whose only move is a conditional discard has a flag, and one drop on the live edge.
5. `stage2/test_cleanup_authoring.py::test_authoring_skips_path_dependent_non_variant` pins the silent skip for a local without a
   flag. It needs no change.

Why not earlier: while the inline arm cleanup exists, the pair is also the compiler's own. And a capture that no hook lists is
dropped by the sweep only while it has no flag.

**Observed:** the parent's fifth prototype has step 2. R72–R74 and the `match` binder are right with it, with the sweep and (R72,
R73) without it.

Version: minor (programs that aborted or did not compile now run).
