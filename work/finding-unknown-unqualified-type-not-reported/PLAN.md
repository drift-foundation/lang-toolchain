# Plan (proposed, not started)

1. Regression first: the names above are errors at the type, in a function, a trait method, an interface method, a field and a variant arm.
2. Report an unqualified type name that is not a type parameter, a prelude type or a type of the module where the alias pass reports a qualified one
   (`_resolve_type_expr_in_file`), so that no forward nominal without a declaration is left.
3. Then drop the unique-name fallback for unqualified names in `_eval_generic_type_expr`, except for `Optional`.
