# Plan

1. Regression first: a driver compile-and-run test for both repros, and the same with a
   declared return type.
2. Find which side is wrong (see "Open" in `FINDING.md`). Prefer passing the checker's lambda return type to stage 2 over
   widening the stage-2 inference.

Version: minor (accepts programs that failed with an internal error).
