# Plan

1. Regression first: the program of `FINDING.md` as a driver test that builds and runs it and asserts the
   exit code `(a * 101) % 256` with `a` read from a run of the unnested form, plus the helper form that must
   return 42. Confirm that both fail on the current tree.
2. Scan `doc/refactor_triggers.md` (LANGUAGE_BUG rule).
3. Find the wrong binding: dump the MIR of the arm and compare the binding ids of the two binders, of their
   stores and of their drops.
4. Proposed fix shape (to be confirmed by step 3): give `HTryExprArm` a `binder_id` that the type checker
   fills in, as `HCatchArm` has, and make the lowering and the origin analysis
   (`_find_try_arm_binder` in `lang/driftc/stage1/ref_origins.py`) read it instead of searching by name.
5. Boundary: no ABI shape changes; version decision as for any accepted-program fix.
