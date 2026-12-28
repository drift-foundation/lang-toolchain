# Progress

Filed 2026-12-25 with a repro, from the Copy-aggregate bare-read fix (0.40.0).

**Status: fixed in 0.41.0 (ABI 23), awaiting review.**

- The claims in `FINDING.md` held on 7354285e: `fst();` left one live block.
- Fix, in `lang/driftc/stage2/hir_to_mir.py`: the early return for cheap copies in `_visit_stmt_HExprStmt` is gone. The
  statement tail, the Ok branch of a throwing call and `String` intrinsics share `_drop_discarded_result`, which asks the drop policy.
- Review correction: `_visit_expr_HField` had a separate path for struct fields named `len`, `cap`, `capacity` and `gen`. It
  did not mark the value as a view of the struct, so the new drop freed a `String` its struct still owned. The path is
  removed; a declared field always takes the general projection path. That also releases a temporary read as `make().gen;`,
  which leaked before.
- Tests: e2e `discarded_string_call`, `discarded_string_ownership`, `discarded_string_named_fields`.
- Other defects met, filed and not fixed here: `work/finding-discarded-intrinsic-result-leak/`,
  `work/finding-struct-field-named-len-binding-type/`.
