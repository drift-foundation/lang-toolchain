# Finding: a match arm that yields a name of a Copy type with a destructor moves it

LANGUAGE_BUG (wrong value in an accepted program), open. Met while fixing the value of `unsafe` blocks (0.41.0). Predates
that fix (same result on a65feec0).

**Observed.** `repro.drift` returns 3 and prints `destroy` once: `o` was moved into `g` and reads as zero afterwards. With
`val g = o;`, `unsafe { o }` or a `catch` arm it returns 0 and prints `destroy` twice: a bare read of a Copy value
duplicates it (spec §4.1).

Reproduce: `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Confirmed (code path).** `_lower_match` and its Bool and scalar variants in `lang/driftc/stage2/hir_to_mir.py` call
`_lower_owning_consume(arm.result, ...)` with the default `destructible_moves=True`, the rule for consume intrinsics.
