# Progress

Filed 2026-12-25 with a repro. **Status: diagnosed (research Job); no fix started, no compiler code changed.**

- `DIAGNOSIS.md`: reproduction, root cause, position table, trigger ruling, patch shape, regression plan.
- `probes.py`: generates, compiles and runs the 223 programs behind the position table.
- `dump_mir.py`: prints a function's MIR as lowered and final.
- `prototype.diff`: the change used to test the diagnosis. Evidence, not a reviewed patch.

## Results

- The defect is wider than filed: a bare local of a Copy type holding a `String` is wrong in nearly every by-value position
  (`val g = t`, `f(t); f(t)`), not only as a branch value.
- `FINDING.md` corrections: a `catch` arm value is **not** correct (use after free); `val`, argument and `push` are correct for a field only;
  `mem.replace(slot, t)` empties `t` instead of freeing it twice.
- Refactor trigger "String ownership-authoring conformance matrix": fires.

## For the owner

1. Approve changing the one test that pins the defect
   (`test_match_scrut_copy_store_emits_copyvalue.py::..._emits_copyvalue_for_refcounted_variant`).
2. Decide what `throw e` does for a Copy error `e` used afterwards (duplicate, or an error).
3. File the seven separate defects in `DIAGNOSIS.md` §7. Item 1 meets the fire condition of the implicit-move trigger.
