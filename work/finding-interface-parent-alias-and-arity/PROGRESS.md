# Progress

Filed 2026-12-31 with a repro. **Status: open; no fix started.**

**2027-01-01: type-argument count fixed.** Re-verified on 09c58783; no entry of `doc/refactor_triggers.md`
matches.

- Count: the diagnosis holds. `_declare_interfaces` compares the counts and reports a wrong one at the parent. Regression:
  `lang/tests/driver/test_interface_parent_type_argument_count.py` (same module, another module, standard library).
- Alias, observed today: an alias of an interface is accepted as the type of a value (`val b: A = w;`). It is not accepted as a parent, and
  `implement A for W` is rejected too ("unknown trait 'A' in implement block"). The same for an alias of a trait. No change made.
- Found on the way, not fixed here: `finding-type-argument-count-not-checked`.

**2027-01-01: both parts done, awaiting review.** Owner decision: a type alias may not name a parent; it is rejected at the parent with the name of the
interface to write. The owner approved a sentence for section 6.1 of the specification; it is landed separately, not by this work.

- `_declare_interfaces` gets the aliases of the sources (the type table does not have them yet at that point) and reports an alias, following it
  through other aliases and modules. Regression: `lang/tests/driver/test_interface_parent_type_alias.py`.
