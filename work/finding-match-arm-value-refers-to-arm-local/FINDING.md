# Finding: a match arm may yield a reference to its own local or temporary

LANGUAGE_BUG (use after free in an accepted program), open. Met while fixing the same positions of `unsafe` blocks and
`catch` arms (0.41.0). Predates that fix (same result on a65feec0).

**Observed.** Both programs compile and abort with `[drift:contract] String tombstone observed (byte access)`.

| Program | Arm | Expected |
|---|---|---|
| `ref_to_local.drift` | `{ val a = mk("a"); &a }` | rejected, as `unsafe` and `catch` do since 0.41.0 (`E_BORROW_OUTLIVES_BLOCK`) |
| `ref_to_temporary.drift` | `{ same(mk("a")) }` | runs and returns 0, as `val g = same(mk("a"));` and `unsafe { same(mk("a")) }` do |

Reproduce: `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Confirmed (code path).** `BorrowChecker._visit_expr` calls `_check_value_outlives_locals` for `HTryExpr` and
`HUnsafeExpr`, not for `HMatchExpr`. `HIRToMIR._lower_match` (and the Bool and scalar variants) registers the temporaries
of the arm's result in the arm's scope, so they are dropped at the end of the arm; `_lower_value_block` hands them to the
surrounding scope (`_hand_over_result_temps`). The same holds for a raw pointer: `match 1 { default => { mk_cstr().get() } }`
yields a pointer into a string that was freed at the end of the arm (**Inferred** from that code path, not run).

**Related.** A reference that an ordinary call returns is not tracked by the borrow checker at all, so
`{ val a = mk("a"); same(a) }` is accepted in a match arm, an `unsafe` block, a `catch` arm and (as a store into an outer
variable) in a plain block. That is the general rule missing in `work/finding-ref-containing-type-escape/DIAGNOSIS.md`,
section 6 P3, not this finding.
