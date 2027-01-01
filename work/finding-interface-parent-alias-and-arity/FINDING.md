# The parent of an interface: type arguments are not counted, and a type alias is not accepted

LANGUAGE_BUG (suspected), open. Compiler 0.41.0, on 45b43eb4. Found while fixing parents from another module; the same in one module.

- **Observed:** a parent with too few type arguments (`main.drift`) or too many (`J : I<Int>` for an `I` without type parameters) is accepted at the
  declaration.
- **Observed:** a parent named through a type alias of an interface (`alias.drift`) is rejected with "unknown nominal type main:A (INTERFACE)".
- **Confirmed:** `_declare_interfaces` (`lang/driftc/parser/__init__.py`) looks the parent up by name and kind only.
- **Open:** whether an alias is meant to be accepted as a parent; the specification does not describe `interface J : I` in detail.
