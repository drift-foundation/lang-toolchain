# Plan (proposed, not started)

1. Regression first: `repro.drift`, plus `Optional<Arc<T>>`, a `try` attempt, a `catch` arm, an `and` operand and a loop. The cells fit
   into the e2e fixture `branch_only_temporary_matrix` (temporary × position × way out).
2. Make the two rules agree. Either R1 zeroes every non-parameter local that `cleanup_authoring` drops unguarded while
   path-dependent, or `cleanup_authoring` / `drop_flags` treat a variant as zero-safe only if R1 zeroes it. The first keeps one
   rule for variants. Pin the agreement in a stage-2 test.
