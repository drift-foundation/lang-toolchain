# Plan

1. Answer the three points under "Open" in `FINDING.md` on the current tree, with programs; reduce the repro to the smallest lambda that
   still fails.
2. Regression first: an e2e fixture with the shapes that fail (immediate lambda and callback, `Bool` parameter and `Bool` local, used as
   a condition and as a value), compiled in full and run. It must fail on the base with the clang error in `FINDING.md`.
3. Scan `doc/refactor_triggers.md` for an entry about capture kinds or `Bool` storage before choosing the fix.
4. Fix at the place that decides how the env field of an implicit by-reference capture is read.

Version: minor (a program that does not compile today compiles). ABI unchanged unless the env layout has to change.
