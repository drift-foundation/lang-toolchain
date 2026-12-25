# Plan

1. Regression first: `Callback0<Int>` in a `var`, in a struct field, in an `Array` element, in an `Optional`; assignment once, in a loop,
   and after a conditional move; a user interface as well as a callback.
2. Proposed: give `type_needs_drop` an interface case, or let it ask `compute_drop_policy`, so that two answers to one question go
   away. `is_nullsafe_drop` already calls an interface null-safe; check that dropping a zeroed interface value does nothing.
3. The parent's planner check asks `type_needs_drop`, so it covers interface types by itself once step 2 is in.

Version: minor (destructors run that did not run before).
