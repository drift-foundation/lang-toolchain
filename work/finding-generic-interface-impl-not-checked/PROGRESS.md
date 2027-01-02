# Progress

Filed 2026-12-31 with a repro. **Status: open; no fix started.**

**2027-01-01: fixed, awaiting review.** Re-verified on 09c58783; no entry of `doc/refactor_triggers.md` matches.

- The diagnosis holds. `validate_interface_impls` takes the schema from the base of the instance and the type arguments from the instance, and passes the
  instance to `interface_instance_view_map`, so the methods of a parent get the arguments of the parent.
- Open case, wrong as well: a header with a wrong number of type arguments (`implement I for W`, `I<Int, Int>`, also `N<Int>` for an `N` without type
  parameters) resolves to no type and was skipped; using it ended in an internal error. The check for missing arguments existed but was not reachable.
  Reported at the header now.
- A child with a malformed parent (`K<A> : I`, `finding-interface-parent-alias-and-arity`) is still accepted at the declaration; an implementation
  of it is now rejected, with a mismatch message that does not name the cause.
- Regression: `lang/tests/driver/test_generic_interface_impl_checked.py`.
- Found on the way, for every interface and not fixed here: `finding-interface-impl-receiver-not-checked`.

**2027-01-01, review answered, awaiting review.** The review found that a generic interface whose method names `Int32` or `Uint32` could no longer be
implemented. Confirmed: `TypeTable._eval_generic_type_expr` did not know the two types. Fixed there, which also fixes plain interfaces, calls through an
interface, fields of generic structs and payloads of variants. The other builtin types, error types, `RawPtr`, `Fn` types (also throwing) and the
containers were compared between both evaluations with programs: no other difference.
