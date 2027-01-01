# Progress

Filed 2026-12-31 with a repro. **Status: open; no fix started.**

**2026-12-31: fixed, awaiting review.** Re-verified on 45b43eb4; no entry of `doc/refactor_triggers.md` matches.

- The diagnosis holds. The alias pass visits the parents now. Interfaces are declared in all modules, then their schemas are defined, then the
  inheritance is checked (`_declare_interfaces`, used by the pre-declaration and by the per-module lowering).
- Not in the diagnosis: a parent later in the *same* module was rejected as well. Fixed by the same change.
- Open case "parent from a package": wrong as well. The package importer (`type_table_link_v0.py`) had the same order dependence, so a package with a
  child that sorts before its parent could not be imported. Fixed there in the same way.
- Open case "generic parent": right once the parent is found (`q.I<Int>`, `K<A, B> : q.I<B>`, `L<A> : q.I<Array<A>>`).
- Regression: `lang/tests/driver/test_interface_parent_from_another_module.py`.
- Found on the way, independent of modules and not fixed here: `finding-diamond-upcast-calls-wrong-method`,
  `finding-generic-interface-impl-not-checked`, `finding-interface-parent-alias-and-arity`.
