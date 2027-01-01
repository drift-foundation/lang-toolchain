# Finding: a module constant with a lowercase name cannot be read

LANGUAGE_BUG (valid code rejected), open. Met while fixing `work/finding-local-named-like-a-const-reads-the-const`; older than that work and independent of it.

- **Observed:** `const n: Int = 3;` and `return n;` is `unknown name 'n' [E-UNKNOWN-NAME]`. With the name `N` it compiles. The specification (3.9) has no rule on the case of the name.
- **Confirmed (code path):** the second checker reports it: `_infer_expr_type` for `HVar` in `lang/driftc/checker/__init__.py` looks among the locals and the functions, and reports every other name that starts with a lowercase letter. It never looks at the constants.
- **Proposed:** ask `lookup_const` there, with the module that the type checker recorded on the name (`module_id`).
