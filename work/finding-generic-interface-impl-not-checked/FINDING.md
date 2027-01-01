# An implementation of a generic interface is not checked against the interface

LANGUAGE_BUG (invalid programs are accepted and miscompiled), open. Compiler 0.41.0, on 45b43eb4. Found while fixing parents from another module; it
needs one module and no parent, and is independent of that fix. Repro: `main.drift`.

- **Observed:** with `interface I<T> { fn i(self: &Self, x: T) nothrow -> T }`, all of these compile: `implement I<Int> for W { }` (the method is
  missing), `implement I<Int> for W` with `i(x: String) -> String`, and `main.drift`. For an interface without type parameters, also one with a
  generic parent (`J : I<Int>`), the same mistakes are reported.
- **Confirmed:** `validate_interface_impls` (`lang/driftc/type_checker.py`) resolves `I<Int>` to the TypeId of the instance, which is of kind INTERFACE,
  so it is not replaced by the base. `interface_bases` has only bases: `schema is None`, and the `continue` skips all checks. A comment there
  describes the skip, for the implements relation.
