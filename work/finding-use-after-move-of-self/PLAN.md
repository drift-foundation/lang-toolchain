# Plan (proposed, not started)

1. Regression first: `repro.drift` and the `&mut self` lambda form are rejected; reads of `self` before the move stay accepted.
2. Remove the name test in `_state_for`; give `self` a state where it has none.
3. Count the in-tree sources that this rejects.
