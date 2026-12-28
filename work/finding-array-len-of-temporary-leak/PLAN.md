# Plan (proposed, not started)

1. Regression first, with the allocation-tracking e2e runner (`alloc_track_no_leak_if_enabled`).
2. Materialize an owned rvalue subject (`_materialize_owned_temp`) in the `len` / `cap` / `gen` branches, by the same test as the general path.
