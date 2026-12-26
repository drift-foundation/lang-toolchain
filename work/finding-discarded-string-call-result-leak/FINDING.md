# Finding: the `String` result of a call used as a statement is not released

LANGUAGE_BUG (leak), open. Met while probing by-value reads of Copy values (`work/finding-copy-aggregate-branch-value-double-free/DIAGNOSIS.md` section 7); not caused by that defect and not fixed with it.

**Observed** (0.40.0, the candidate of the bare-read fix; the same on its source commit f45bc04a).
`leak_stmt_call.drift`: `fst();` with `fn fst() nothrow -> String`. Exits 0; valgrind: 26 bytes in 1 block definitely
lost. A discarded call that returns a struct holding a `String` (`mk("t");`) is released correctly.

Reproduce (any file below): `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib --allow-unsafe <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Confirmed (code path).** `HIRToMIR._visit_stmt_HExprStmt` (`lang/driftc/stage2/hir_to_mir.py`) returns early when
`_should_copy_value(expr_ty)` holds. `String` is a cheap copy, so the owned result of the call gets no `DropValue`.

**Inferred.** The early return was meant for values with no drop work (numbers); `String` is cheap to copy but still
owns a reference. A discarded read of a `String` *place* (`s;`, `h.s;`) must stay without a drop: it is a view.
