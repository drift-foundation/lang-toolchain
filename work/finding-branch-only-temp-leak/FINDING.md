# Finding: a temporary materialized in only one branch of a ternary or `try` expression is never dropped

LANGUAGE_BUG (leak), open. Met while probing by-value reads of Copy values (`work/finding-copy-aggregate-branch-value-double-free/DIAGNOSIS.md` section 7); not caused by that defect and not fixed with it.

**Observed** (0.40.0, the candidate of the bare-read fix; valgrind `--leak-check=full`). All three exit 0.

| Program | Lost |
|---|---|
| `leak_ternary_temp.drift`: `val g = yes ? mkh("h").tag : mk("u");` | the `String`s of the temporary `H` (2 blocks) |
| `leak_ternary_index.drift`: `val g = yes ? xs[0] : mk("u");` | 23 bytes in 1 block |
| `leak_try_field.drift`: `val g = try boomh(false).tag catch { mk("u") };` | the `String`s of the temporary `H` (2 blocks) |

On the source commit f45bc04a the first and third lost one `String` less, because the result shared (stole) the field
of the leaked temporary; since the bare-read fix the branch stores its own copy and the whole temporary is lost.

Reproduce (any file below): `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib --allow-unsafe <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Observed** (0.41.0 candidate, and a65feec0): the value of a `catch` arm too. `val g = try boomi(true) catch { res("a").n };`
never destroys the temporary, and neither does `try f() catch { mk_cstr().get() }`.

**Confirmed for the ternaries** (`dump_mir.py` of the bare-read finding): the hidden local (`__field_src_*`, `__idx_tmp*`)
is stored in one branch only, and the final MIR has no drop for it.

**Inferred.** The "path dependent, not zero-safe, no flag" skip in `lang/driftc/stage2/cleanup_authoring.py`: a local that
is initialized on some paths only and has no drop flag is not dropped at all.
