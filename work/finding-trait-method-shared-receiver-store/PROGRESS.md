# Progress

Implemented by Job 08D on ee7adb09 and accepted by review there; now applied to main on top of Job 087 (the body of a lambda used
as a function value), awaiting review. Item 2 of the plan is decided as a mix: a generic function has a second summary, computed
with all implementations of the trait, and a call uses it only when a type argument involves a type whose implementation does
more than its parameter types say. The union alone rejected valid programs: with one storing `Equatable` implementation in the
program, every `HashMap<String, ..>` inside `std.json` was an error.

- `lang/driftc/stage1/ref_origins.py`: `implementations_beyond_types`, `involved_summaries`, `_involved_call`, `trait_targets`.
- `lang/driftc/driftc.py`: the generic functions of the packages are checked again until no such implementation is new.
- `lang/tests/driver/test_trait_method_implementations.py`, unchanged from 08D. On main without the change
  `test_implementation_that_keeps_its_argument_is_rejected_by_a_check[qualified_call]` and
  `test_implementation_the_package_did_not_know_is_seen[feed]` fail: no error is reported.

Where 08D and 087 meet:

- A lambda that became a function has a second summary too when the function it is written in is generic. Its second pass is
  reported when that of the function is, called or not. The function value says which pass made it (`involved_fn_refs`), so
  `made<type Idle>()` is judged as before in a program that also has `Keeper`.
- The lambdas in package functions that are checked again are given to the analysis (`_lambda_specs_to_analyse`). On main they
  were not: a package function that calls a stored lambda of its own was refused with "carries no origin summary" in a program
  that implements an interface which the package calls. The trait implementations of 08D would have met the same.
- `PAYLOAD_VERSION` stays 6: a package carries the first summaries only, in the same form. The new compiler checks the generic
  functions of a package built before this change again when an implementation that matters is in the program or in a package.

Refactor triggers: `doc/refactor_triggers.md` scanned again; no entry matches (none is about the origin analysis or trait dispatch).
Filed: `work/finding-destructor-stores-reference/`.

Seen, not new:

- `finding-trait-method-alias-return-type-mismatch` affects parameter types too: a trait in a package or in the program that
  declares `c: &core.Cell<..>` or `h: &order.Handle` cannot be implemented (E_TRAIT_METHOD_PARAM_MISMATCH).
- A stored lambda in a generic function cannot call a trait method on the type variable in a full build or a package: "requirement
  not satisfied: expected acme.lib.Put" (its body is type-checked without the `require` of the function). Only a check accepts
  it, so the second pass over such a lambda matters for a check today.
