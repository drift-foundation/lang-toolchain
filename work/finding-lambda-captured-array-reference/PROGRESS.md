# Progress

**Fixed, awaiting review**, in one change with `../finding-lambda-destroys-borrowed-capture`; its `PROGRESS.md` has the causes, tests and evidence.

- Re-verified on 81ce1225: `repro.drift` aborts in `drift_alloc_array`; `p.len` alone stops in MIR lowering, for an owned captured array too.
- Two causes. (1) The environment slot was retyped from `&(&mut Array<Int>)` to the binding's type `&mut Array<Int>`, so the one load gave the
  reference's own bytes as the array header. (2) `p.len` was captured as a field place `len`, which an array does not have.
- After the fix `repro.drift` exits 2.
