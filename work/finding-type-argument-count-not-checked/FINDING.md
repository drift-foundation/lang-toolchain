# A wrong number of type arguments in a declaration is accepted

LANGUAGE_BUG (suspected), open. Compiler 0.41.0, on 09c58783. Found while fixing the same for the parent of an interface.

- **Observed:** `main.drift` compiles and runs: too few or too many type arguments for the type of a struct field, for a parameter type of an
  interface method, and for a type argument of a parent (`J : I<B>`, `K : I<Array<Int, Int>>`).
- **Observed:** a name that does not exist is accepted in the same place (`J : I<Nope>`); see `finding-unknown-unqualified-type-not-reported`.
- **Inferred:** `TypeTable._eval_generic_type_expr` (`lang/driftc/core/types_core.py`) gives the base type or Unknown for a wrong count, and nothing
  reports it at the declaration.
- **Open:** function signatures, local annotations and variant fields were not tried.
