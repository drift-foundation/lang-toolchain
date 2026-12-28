# Plan (proposed, not started)

1. Regression first: `repro.drift` runs and returns 0 (or is rejected, if the owner rules that way).
2. `_lower_owning_consume` loads a name of a reference type instead of moving it out of its local.
