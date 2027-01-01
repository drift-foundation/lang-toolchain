# Progress

Filed 2026-12-31 with a repro. **Status: review findings answered, awaiting review.**

- Re-verified on 45b43eb4: `&Nope`, `&Zed<Int>`, `Optional<Nope>` in an unused function, fields, arms and aliases were accepted; a used one crashed.
- Refactor triggers: none matches (they concern borrow-checker walkers, ownership and package discriminators).
- An unqualified name is checked in `_resolve_type_expr_in_file`, the pass that resolves qualified ones. That pass skipped `assert`, map literals,
  `copy`/`share`, local and module constants, `throws` lists, type applications that are not calls, and the arguments of interface parents. It
  walks them now, for qualified names too.
- The lookups by unique name in `TypeTable._eval_generic_type_expr` and in both `_lower_generic_expr` are gone, for types and aliases.
- Open cases: fields of generic structs took the type of another module, as variant arms did. No `.drift` source in the tree relied on it.
- Found and filed: `finding-implement-header-implicit-type-parameter`, `finding-fixed-width-type-accepted-in-signatures`.
- Review 1: an `implement` block without a parameter list no longer hides undeclared names, except where a trait implementation writes its target
  type (spec 5.4.1; what remains, a crash included, is in the finding above). A trait as a type argument is reported everywhere.
- Existing tests that contradict the fix are not edited; they need Slawomir's approval (listed in the handoff with a patch).
