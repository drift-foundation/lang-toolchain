# Job brief: a test plan for Drift's memory and runtime safety (plan only)

Read `FINDING.md`. Write `PLAN.md` (and `PROGRESS.md`) in this folder. Change nothing else. No version bump.

## PLAN.md must contain

1. **Defect classes.** At least: use after free, double free, leak, out-of-bounds, uninitialized read, invalid
   borrow / aliasing, implicit copy of an owning value, stack overflow (deep recursion, large frames, fiber
   stacks), heap exhaustion, unbounded recursion in compiler passes, carrier starvation and blocking calls on a
   carrier, data races across fibers/threads, the FFI boundary (ownership transfer, lifetimes, errno, callbacks),
   panics/aborts reaching users as internal errors. Add classes you find.
2. **Current coverage per class**, measured on the source commit: which lane or test family catches it, how (with
   file paths), and how you checked. Mark each class covered / partly / not covered.
3. **Evidence from history.** For the LANGUAGE_BUGs in `doc/history.md` since 0.31, classify by defect class and by
   which test would have caught it first. Say which classes produce most bugs.
4. **Proposed test types** for the gaps: for example grammar- or corpus-driven fuzzing of parser/checker/lowering,
   ownership-shape generation beyond the current matrix, differential runs (normal vs ASAN vs memcheck), stress and
   soak lanes for the scheduler, FFI contract tests, a debug-build invariant checker. For each: what it catches,
   rough cost to build and to run, where it runs (worker gate, owner full suite, certification, nightly).
5. **An ordered list of follow-up Jobs**, each with a one-line objective, a release suggestion and the defect
   classes it covers, cheapest-highest-yield first.

Clearly separate Observed / Confirmed / Inferred / Proposed. Run only the gate plus anything small you need to
measure; list longer commands for the owner instead of running them.

## Out of scope

Implementing any test or lane. Spec changes. Security of the package/signing pipeline (separate topic).
