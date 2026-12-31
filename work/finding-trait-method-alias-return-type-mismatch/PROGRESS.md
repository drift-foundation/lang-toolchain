# Progress

Filed 2026-12-30 with a repro. **Status: fixed on 2026-12-31, first review answered, awaiting review.** Revalidated on 4f49558f: `repro.drift` fails as filed.

## Root cause

Confirmed. `parse_drift_workspace_to_hir` (`lang/driftc/parser/__init__.py`) rewrites every type reference of a module to its defining
module with that module's import aliases. For a trait it visited the `require` clause only, not the method signatures. The alias
stayed in `TypeExpr.module_alias`, and every later reader handled it in its own way: the conformance check in `type_checker.py`
took it for a module name, `call_resolver.py` ignored it and used the trait's module, and the package encoder dropped it.

Fix: visit the parameter and return types of trait methods in the same pass. No change in the call resolver or the encoder.

Second cause, found by the first review: the conformance check in `type_checker.py` passed the module of the outer type name to
`resolve_opaque_type` as the context of the whole expression. In `l.Box<S>` the unqualified `S` was then looked up in `l`, not in
the trait's module. A matching implementation was rejected and one with `l.S` passed the check. The context is now always the
trait's module; a qualified name carries its own `module_id`. The call resolver already did this. For a trait from a package the
check was right before, because the encoder writes the module of every type argument.

## Answers to the open questions

- Parameter types: affected in the same way (`E_TRAIT_METHOD_PARAM_MISMATCH`). Fixed.
- Other types of an aliased module: all affected (structs, variants, interfaces; standard library or own modules), at any depth of
  type arguments, also in a trait from another module or a package, and in calls through a type parameter bounded by the trait. Fixed.
- Interfaces as declarations: their method signatures are not visited either. This is hidden in most programs, because interface
  schemas find an unqualified name in other modules; it shows when the interface's module has a type of the same name. Not part of
  this task: `work/finding-interface-method-alias-same-name/`.
- Older compilers: from the history, not run. The pass has skipped trait method signatures since at least fcf44b9a (2026-02-07); the
  conformance check that reports the mismatch came with 83c9d202 (2026-02-19). An implementation alone may have been accepted before
  that; the type of a call was already wrong.

## Decisions

- `doc/refactor_triggers.md` scanned: no entry matches (none is about name resolution of declarations).
- `DRIFTC_VERSION` stays 0.41.0 (release rule), ABI 23. `PAYLOAD_VERSION` not raised: the encoding is the same, only the module id
  recorded for such a type is now right.
- Side effect: an unknown alias or an unexported type in a trait method signature is reported at the trait, also when nothing implements it.
