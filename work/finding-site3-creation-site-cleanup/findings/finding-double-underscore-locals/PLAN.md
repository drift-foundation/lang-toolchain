# Plan

1. Owner decides between two ways:
   - **By role (recommended).** Lowering marks the locals that come from a source binding, as the parent's `owner_slots` does for
     its slots, and the exclusions ask for that mark. No program is rejected.
   - **Reserve the names.** The parser rejects source names that begin with `__`, as its comment already claims. This changes what the
     language accepts, so it needs the owner's approval and a spec text.
2. Regression first: the repro above for `val`, `var` and a parameter; types Destructible, String, Array, a caught error in a `var`.
3. Look at every other `startswith("__")` test in stage 2 for the same mistake (`string_ownership_analysis.py:994`,
   `destructible_authority.py:223`).

Version: minor either way.
