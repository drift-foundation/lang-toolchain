# Plan (proposed, not started)

1. Regression first: the five programs with the expected output of FINDING.md. Each reads `a.n` after the bare use and checks
   the destruction of both values; a `move a` control checks a single destruction.
2. `_lower_owning_consume` copies a bare name of a Copy type whether or not it has a destructor; `destructible_moves` goes. The
   source stays live and its scope or environment destroys it.
3. Check that the scope-exit cleanup destroys the source exactly once. The comment there introduced the move to avoid a second
   destruction of one instance, which a real duplicate does not cause.
