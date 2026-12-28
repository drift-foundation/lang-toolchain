# Plan (proposed, not started)

1. Regression first: an e2e case with `alloc_track_leak` for a struct, an `Array` and a type with a destructor (destroyed exactly once).
2. List the intrinsics that reach the final `lower_expr` of the branch and classify each result as owned or view.
3. Replace the `String` test by `_drop_discarded_result` for every owned result.
