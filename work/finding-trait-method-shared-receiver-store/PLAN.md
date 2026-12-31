# Plan

1. Regression: `repro.drift` rejected by a check, by a compile from source, and by a compile against the stdlib package;
   the same with an implementation that keeps the argument in a registry; valid companions that run.
2. Decide between the union of the implementations (rejects a generic function for an implementation it is never used
   with) and per-instance judgement at the call that fixes the type argument.
3. Extend the re-check of package functions to trait implementations if the union is chosen.
