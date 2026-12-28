# Finding: a field assigned before the move of its struct can still be read after it

LANGUAGE_BUG (borrow checker accepts a use after move; the program aborts), open. Met while fixing moves across the `try` edge; not caused by that defect and not fixed with it (no `try` is involved).

**Observed** (0.41.0 candidate; `repro.drift`). `p.s = ..; val a = eat(move p); return p.s.byte_length();` compiles and aborts with `[drift:contract] String tombstone observed (byte access)`. Reading `p.n` the same way after `p.n = 5` also compiles.

Reproduce: `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib repro.drift --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Expected.** A use-after-move error, as when the field was not assigned (spec 4.1).

**Confirmed (code path).** `lang/driftc/borrow_checker_pass.py`: the assignment records `p.s` as VALID in `place_states`. Moving `p` sets only the entry of `p` to MOVED, and `_state_for` looks for the exact place before its prefixes.

**Inferred.** The join has the same gap: a place missing on one side counts as UNINIT there, even when its base is MOVED.
