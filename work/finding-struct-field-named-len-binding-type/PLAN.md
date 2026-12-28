# Plan (proposed, not started)

1. Regression first: compile and run bindings from `String` fields named `len`, `cap` and `capacity`, by value and through a reference.
2. In the `H.HField` arm, look up a declared struct field before the `len`/`cap`/`capacity` rule. Keep that rule for `Array` and `String`.
