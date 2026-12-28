# Plan (proposed, not started)

1. Regression first: `repro.drift` is rejected; a field assigned after the whole struct was assigned again stays accepted.
2. Setting the state of a place drops the entries of the places inside it; the join looks a missing place up through its prefixes.
