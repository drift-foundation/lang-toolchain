# Progress

State: resolved together with `work/finding-method-visibility-depends-on-callers-imports/` (same root cause; the fix is described there);
awaiting review.

**Open question, answered.** Not meant. Spec 5.6: "Using a function with unmet trait requirements triggers a compile-time error". Whether
the type implements the trait is a fact about the program, not about the caller's imports. Judging in the declaring module's world, as
inferred in `FINDING.md`, would be wrong too: the caller's own type implements the trait in the caller's module. An impl in the module of
the trait or of the type now always counts, and so do the impls that the caller or the declaring module imports. Call resolution already
used the world of all modules; only the second check, `enforce_fn_requires` / `enforce_struct_requires`, was limited to the caller's.

Kept: an impl in a third module that neither imports does not count (`lang/tests/driver/test_require_visibility.py` pins it).

**Not fixed: the missing position.** `_rewrite_module_qualified_call` in `parser/__init__.py` turns `lib.need(...)` from a method call
into a function call and drops its `loc`, so every error about such a call has no position. Passing `loc` on fixes it (tried), but
`lang/tests/driver/test_copy_query_in_package_consumer.py` tells its two groups of errors apart by the missing position (`_errors`), and
this Job may not edit existing tests. It needs a Job of its own that may.
