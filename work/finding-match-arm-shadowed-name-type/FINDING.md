# Finding: a match arm that yields a local hiding an outer name gets the outer name's type

LANGUAGE_BUG (valid program rejected), open. Met while fixing the same defect of `unsafe` blocks and `catch` arms
(0.41.0). Predates that fix (same result on a65feec0).

**Observed.** `repro.drift` is rejected: `let-binding type does not match declared type`. It should compile and return 0.

Reproduce: `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Confirmed (code path).** `Checker._TypingContext._infer_expr_type` in `lang/driftc/checker/__init__.py` infers the
result of an arm in the scope around the `match`, so `a` is the outer `Int`. The type checker proper has the right type.
