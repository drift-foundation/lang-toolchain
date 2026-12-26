# Finding: `throw e` moves a bare non-Copy name without `move`, and `throw move e` does not parse

Spec / implementation mismatch (likely LANGUAGE_BUG), open. Found while implementing "`throw e` of a Copy error
duplicates" in the Copy-aggregate bare-read fix (0.40.0); not changed there.

**Observed** (0.40.0, the candidate of the bare-read fix; the same on its source commit f45bc04a).

| Program | Result |
|---|---|
| `throw_noncopy.drift`: `val e = TagErr(...); try { throw e; } catch { return 0; }`, `TagErr` not Copy | accepted; `e` is moved into the thrown error |
| `throw_move.drift`: the same with `throw move e;` | rejected by the parser: `expected ';' after statement` |

Reproduce (any file below): `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib --allow-unsafe <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Conflict.** Spec 1.3: "A bare named non-`Copy` owner is never silently moved. Not by a call, not by a return, not by
an assignment, not by a constructor. The source must write `move` to transfer ownership." Spec 14.3.2: "Exception
throws use constructor syntax only". The compiler accepts `throw e` for a bare local of a declared error type and
moves it: `AstToHIR._visit_stmt_ThrowStmt` (`lang/driftc/stage1/ast_to_hir.py`) wraps the name in `HMove`, with the
comment that the user "does not have to write `throw move e`". Stdlib code relies on the form (`throw self;` in the
generated `throw_self`, `Err(e) => { throw e; }`).

**Since the bare-read fix.** A bare name of a *Copy* error is duplicated, as spec 4.1 says for every bare read of a Copy
value. Only the non-Copy case is left as described here.

**Open (owner decision).** Either the specification names `throw e` as a consuming form for a named error value
(and the grammar accepts `throw move e`), or the compiler requires `throw move e` and rejects the bare non-Copy name
with the `use move` hint. No specification text was changed.
