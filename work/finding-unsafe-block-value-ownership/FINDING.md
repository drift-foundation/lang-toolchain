# Finding: an `unsafe { ... }` block used as a value drops its locals too early and cannot name them in its result

LANGUAGE_BUG (use after free in an accepted program; a valid program rejected), open. Met while probing by-value reads of Copy values (`work/finding-copy-aggregate-branch-value-double-free/DIAGNOSIS.md` section 7); not caused by that defect and not fixed with it.

**Observed** (0.40.0, the candidate of the bare-read fix; the same on its source commit f45bc04a).

| Program | Result |
|---|---|
| `unsafe_tail.drift`: `return unsafe { val g = mk("t"); g.text.byte_length() - 6 };` | compiles; aborts with `[drift:contract] String tombstone observed (byte access)` |
| `block_result_unsafe.drift`: `val g = unsafe { val a = mk("a"); a };` | rejected: `unknown name 'a'` |
| `block_result_catch.drift`: `val g = try boom(true) catch { val a = mk("a"); a };` | rejected: `unknown name 'a'`, then `catch arm type Unknown does not match attempt type Tag` |
| a match arm `1 => { val a = mk("a"); a }` | correct |

Reproduce (any file below): `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib --allow-unsafe <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Confirmed (code path), first row.** `HIRToMIR._visit_expr_HUnsafeExpr` (`lang/driftc/stage2/hir_to_mir.py`) lowers the
block's statements, pops the block scope (which drops `g`), and only then lowers the result expression, which reads `g`.

**Inferred, rows 2 and 3.** The type checker types the result expression of an `unsafe` block and of a catch arm outside
the scope of the block's own statements. Spec 8.5 says a catch arm's block produces the value, so its locals are in
scope for the result, as they are in a match arm.
