# Plan

1. Answer the two points under "Open" in `FINDING.md` on the current tree. The second may need an owner decision.
2. Regression first: both programs of `FINDING.md`, statement and expression form, compiled in full and run.
3. Resolve an implicit capture of a catch binder to the id on its arm, as slice 1 does for an entry of a capture list.
   At the least, the internal error must become a diagnostic that names the binder.

Version: minor. ABI unchanged.
