# Progress

State: resolved together with `work/finding-bound-depends-on-callers-imports/`; awaiting review.

**Root cause (confirmed).** `driftc.py` gives each module a set of visible modules: its imports and their re-exports, plus every
module that comes from a package. Method resolution (`call_resolver.py`) and the requirement check (`traits/enforce.py`) used that
set to decide whether a `pub` method may be called and which impls exist. With the stdlib as a package the set always held it.

**Fix.**
- `call_resolver.py`: `_member_method_visible` (inherent and interface methods: `pub`, or the own module) and
  `_trait_method_visible` (also the module of the trait or of the type). The list of exempt `std.core` types is gone; the rule covers it.
- `linked_world.py`: `impl_world(modules)` has every impl except one in a module of its own (neither the trait's nor the type's) that is
  not in `modules`. `enforce.py` proves requirements there, with what the caller and the declaring module see; `type_checker.py` asks it
  about `ConstShare`.
- `_enclosing_type_private_to` (review finding): a method of a type that its module does not export is not visible elsewhere, whatever is
  imported and whether the module is source or a package. The parser records the exported type names in `TypeTable.exported_types_by_module`.
  An instantiated generic body is exempt: it was checked as a template. The qualified form `lib.Show::show(&x)` resolves in
  `resolve_qualified_member_ufcs` and asks the same function.
- Unknown results of a rejected call are marked as explained, so users of the value stay silent. A rejected struct constructor does not
  fall through to the free-function path. An error around such an argument is dropped only when the call would resolve, infer and meet its
  bounds with that argument left out (`_assume_caused_args_match`, `_infer_failure_beyond_caused_args`, `_unmet_beyond_caused_args`).
  Interface calls, calls of function values, borrows, `op=`, `assert` and `*` skip only the operand whose error is already reported. The indices
  of a borrowed place are checked even when its base has failed (`&x[b.nosuch()]`). A field read of a failed value (`x.n[0]`) still adds
  "indexing requires an Array value": `test_causal_unknown_provenance.py` relies on a field read not being explained by its base.

**Conflict with an existing test (needs the owner's decision).**
`lang/tests/driver/test_external_consumer.py::test_ext_std_core_non_prelude_still_hidden` demands that `Cell.get`, on a value from a
package, is rejected without `import std.core` when the stdlib is source. That is this defect: spec 7.0.1 allows the call, and the
same program builds with the stdlib as a package. The test is unedited and fails with the fix. Proposed: turn it into an acceptance
test, or delete it, since `test_visibility_independent_of_imports.py` covers the rule.

**Still open.**
- `lang/tests/codegen/e2e/trait_cross_module_impl_hidden` (method call) and `lang/tests/driver/test_require_visibility.py` (bound) pin
  that a trait impl in a module of its own must be visible to the caller. Kept. With that module in a package the call is accepted, so the builds still differ there.
  Spec 5.6.1 says only that lookup "respects visibility".
- A source build has only the modules that are imported somewhere, so `"x".byte_at(0)` (in `std.text`) needs an import somewhere in
  the program; with the stdlib as a package it does not.

`doc/refactor_triggers.md` was scanned: no entry matches.

**Verified on the final tree.** `tools/baton/verify.sh`: 90 passed. `lang/tests/driver/test_visibility_independent_of_imports.py`: 105 passed.
The JSON case, the bound case and the cascade fail on the source commit; the cases added for the review fail on the proposal that was reviewed.
`test_ext_std_core_non_prelude_still_hidden` failed when last run, before the last review round; see above. The full suite was not run.

**Seen on the way, not part of this fix.**
- A `pub` field of a type that its module does not export can still be read from another module (`_ensure_field_visible` looks only at the field).
- `pub struct P<T> { pub a: T, pub b: Array<T> }` in module `lib`: `lib.P(a = 1, b = [1])` fails with "cannot infer type arguments", also on the source commit.
