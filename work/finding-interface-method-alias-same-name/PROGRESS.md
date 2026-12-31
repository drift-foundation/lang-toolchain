# Progress

Filed 2026-12-31 with a repro. **Status: fixed on 2026-12-31, awaiting review.** Revalidated on 10f42a04: `repro.drift` fails as filed.

## Root cause

1. Confirmed as filed: the alias pass in `parse_drift_workspace_to_hir` did not visit `prog.interfaces`, and
   `_generic_type_expr_from_parser` dropped the unresolved alias. The pass now visits the parameter and return types of interface methods.
2. An unqualified name was stored in the method schema without a module. `TypeTable._eval_generic_type_expr` then falls back to a type of
   that name in any module (`find_unique_nominal_by_name`: struct, then variant, then interface). `_interface_method_type_expr` now records
   the interface's module, except for names that belong to no module. The fallback itself is unchanged (`Optional` and variant arms use it).

## Open question: which type is taken when the interface's module has none of that name and two other modules do

Settled by the spec, no question to the owner was needed. §7.1: an import binds a module name; §3.4 lists the only unqualified types that are not
declared in the module.
- `a.P`: the `P` that `a` exports, whatever other modules have.
- `P`: neither. Observed before: with a struct in one module and a variant in the other, the struct was taken; with one other module, its type
  was taken. Function signatures, trait methods and fields of non-generic structs reject both, checked on the same programs.

## Decisions

- `doc/refactor_triggers.md` scanned: no entry matches (none is about name resolution of declarations).
- `DRIFTC_VERSION` stays 0.41.0 (release rule), ABI 23. `PAYLOAD_VERSION` stays 4: same encoding, only the module id recorded for a type changes.
- No existing history "Not covered" item is closed by this.
- In-tree sources and tests were searched for interface methods with qualified or undeclared unqualified types: none needs a migration.

## Found on the way (separate findings)

- `work/finding-interface-parent-from-another-module/`
- `work/finding-unknown-unqualified-type-not-reported/`
