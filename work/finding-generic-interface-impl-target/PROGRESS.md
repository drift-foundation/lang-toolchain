# Progress

State: merged with the `require` Job (20ac2490) on df87c526, awaiting review. 0.41.0, ABI 23 unchanged.
The bullets under "Original implementation" were written on the old base 99cd3594.

## Merge with the `require` Job

- `type_checker.py`: the header check, the removal of the deferral and the corrected diagnostics now sit on top of
  `_check_arc_as_interface` and `_iface_conditional_impl_pairs`, which are unchanged. Both checks read
  `_iface_impl_pairs`; a generic header is never in it.
- Order of errors: `require X is Interface` (parser phase) comes before the header check (type-check phase, before any
  body), which comes before every `as_interface` call. So a generic interface header that also has a bad `require`
  clause shows the clause error first; `test_require_interface_rejected_at_the_clause_in_every_position` pins that and
  is unchanged. No call is ever checked against a generic header.
- `implement<T> Alias for X<T>` is no hole: an alias on the left of `implement` is refused ("unknown trait"),
  generic or not.
- `test_require_interface_impl.py`: the two `Carrier` tests no longer exist; only
  `test_as_interface_generic_impl_proves_nothing` changes (owner approval 2026-12-28).
- The generic-interface branch of `traits/solver.py` was deleted by the `require` Job.

## Original implementation


- Regression first: the new `lang/tests/driver/test_generic_interface_impl_target.py` on the unmodified base:
  37 failed, 4 passed (two of the failures were mistakes in the tests, corrected since).
- `type_checker.py::generic_interface_impl_diagnostics`: one `E_GENERIC_INTERFACE_IMPL` per header with type
  parameters whose left side is a declared interface, found by declaration, so wrong interface arity is caught too.
  `driftc.py::_run_compile_cli` calls it on source and package implementations before any body is checked and stops
  there; `validate_interface_impls` calls it for callers without the CLI pass.
- `_iface_generic_impl_bases` and its three uses are deleted; a generic header is never recorded as an implementation.
- `llvm_codegen.py::_ensure_interface_vtable`: `NotImplementedError` is now an internal assertion with both types,
  function and source position; both driver branches report it as an internal error (tested on both).
- Both misleading diagnostics survived and are fixed: the type-parameter note, and
  full type names in initializer and return mismatches.
- Existing test changed, comment only: `test_ref_to_interface_coercion.py`.
- Refactor triggers: none fires (DIAGNOSIS.md, rechecked).
- Child finding: `findings/finding-interface-conversion-proof-gaps` (queued, not needed to close this one).

## Release target

Owner decision: 0.40.0 is released and certified, so its entry is closed. `lang/versions.py` stays at 0.41.0 / ABI 23
and the section with the migration notes is under the open 0.41.0 entry. This replaces the 0.40.0 wording in JOB.md
and the acceptance; the release heading line is not edited.
