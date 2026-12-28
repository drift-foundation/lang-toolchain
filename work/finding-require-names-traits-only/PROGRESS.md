# Progress: `require` names traits only; `as_interface` validates "T implements I" itself

Implementer-owned. State: review of `005a73f7` answered, awaiting review. Base `7a5924d1`. Version was already 0.40.0 / ABI 23; both kept.

## What was done

1. **Clause check.** `lang/driftc/parser/__init__.py::_reject_non_trait_requires`, called from
   each of the three parser entry points once all modules are lowered, walks the parsed declarations: function, method,
   struct, trait, `implement` header (with or without methods). One `E-REQUIRE-NOT-A-TRAIT` per atom, at the atom, in
   the parser phase, so nothing downstream adds a second error. Package types are linked into the type table before any
   source is parsed, so their interfaces and aliases are found there too. Type aliases are followed with their arguments
   (`traits/world.py::names_interface`).
2. **Solver path removed.** The interface branch of `traits/solver.py::prove_is`, `TraitWorld.interfaces`,
   `interface_impls_by_iface_target`, `InterfaceDef`, `InterfaceImplRef`, the merge code in `linked_world.py`, the
   package-import code in `driftc.py`. Nothing but `require` used them.
   - **Callback case: kept.** "callback interface impl" proves `F is core.Fn1<A, R>` for `F = core.Callback1<A, R>`.
     The bound is a trait; only the subject is an interface value. `require F is core.Callback1<..>` is rejected.
3. **`as_interface`.** `require` dropped in `stdlib/std/core/arc.drift`. `type_checker.py::_check_arc_as_interface` runs
   at the one place that turns the resolved method into `CallTarget.intrinsic(ARC_AS_INTERFACE)`; the target is recorded
   (post-check IR, Rule 1) only when the check passes. It reads the implements relation interface coercions use
   (`_iface_impl_pairs`), exact per type instance and per interface instance. In a generic template a `T` or `I` that is
   still a type parameter is passed over: every instantiation re-checks the body with concrete types.
4. **Spec** §6.16.1 item 2, approved wording, nothing else.

## Decisions for the reviewer

- **`require T is I` with `I` a type parameter is rejected too** (same code, "is a type parameter"). It existed for
  `as_interface`; only an interface argument ever satisfied it, so without the solver path no call can. The substitution
  of type parameters into the trait side (`type_param_subst`) is deleted. `test_method_type_param_require.py`, which
  pinned the accepted form, is migrated under deliverable 4 (embedded sources over an interface): it now pins the
  rejection in five positions and that a type parameter as a trait ARGUMENT still works.
- **Trait guards** (`if T is I`) go through the same solver, so removing the path needed a decision for them: rejected,
  same code (§5.7 "TraitName", §6.7).
- **A method's `require` was not resolved through import aliases** (`import iface as i; fn m<U>() require U is i.X`), so
  an interface there would have been missed. The missing resolve call is added; as a side effect an aliased trait in
  that position, wrongly refuted before, now works. Guards resolve the same way now.
- **Diagnostic code of a rejected `as_interface` stays `E_REQUIREMENT_NOT_SATISFIED`**;
  `test_arc_as_interface_require.py` passes with its assertions unchanged (only its prose, and two comments in
  `test_fat_arc_interface_views.py`, described the old clause).
- **Generic and conditional implementations** (`implement<T> I for X<T>`, `implement I for X require ..`) still prove
  nothing for `as_interface`, as before.
- **An `Arc<Interface>` source is always rejected**, also when `implement Listener for Speaker` exists: a view has no
  concrete payload type, and code generation needs one.
- **A method's own type parameter is proved for the method's instantiation**, not for the receiver's type argument
  (`checker/call_resolver.py`, `resolve_method_call`). The positional binding is gone; the receiver's arguments are
  applied to the signature before inference. The `Copy` shortcut on the receiver no longer answers such a clause.
- **Verdict changes of `as_interface`:** `Sink<String>` on a type that implements only `Sink<Int>`, and a view of a view
  with a matching implementation, were compiler crashes, now rejected; a target inferred from the declared type was refused, now accepted (it is validated like any other).

## Enumeration of embedded sources (`lang/tests`, `*.py` and `*.drift`)

750 `X is N` atoms in `require` clauses over `lang`, `stdlib`, `examples`, `tools`, `issues`, `doc` (regex; prose
included). Over an interface, directly or through a type parameter: `test_require_interface_impl.py` (rewritten) and
`test_method_type_param_require.py` (migrated). No `*.drift` fixture, no other Python file.

## Child findings (present on the base; promote the open ones before closing this folder)

| Child | Status |
| --- | --- |
| `findings/finding-method-require-param-bound-to-receiver-arg` | fixed here (review finding 3) |
| `findings/finding-trait-guard-undecidable-in-instantiation` | open, not worked |
| `findings/finding-copy-clause-checks-first-receiver-arg` | open, not worked |

Refactor triggers (`doc/refactor_triggers.md`) scanned: none matches.

Verification results are in the handoff and its ledger, which name the exact source.
