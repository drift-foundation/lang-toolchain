# Plan (proposed, not started)

1. Regression first: one compile-and-run case per row of the table in `FINDING.md`, plus the `String` controls.
2. Rule on the "String ownership-authoring conformance matrix" trigger; the rows above are candidate cells.
3. Give branch results, discarded statements and the new value of `mem.replace` the same copy step as `val` binding.
4. Run the cases under memcheck and ASAN.
