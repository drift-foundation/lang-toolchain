# An interface cannot extend an interface of another module

LANGUAGE_BUG (a valid program is rejected), open. Compiler 0.41.0, on 10f42a04 with the fix for interface method aliases. Found while making that
fix. Repro: `main.drift` with `z.drift`.

- **Observed:** `pub interface J : q.I` with `import z as q` gives "unknown nominal type main:I (INTERFACE)".
- **Confirmed:** the alias pass in `parse_drift_workspace_to_hir` (`lang/driftc/parser/__init__.py`) does not visit the parents of an interface, so
  `_generic_type_expr_from_parser` drops the alias and the parent is looked up in the module of `J`.
- **Observed:** visiting the parents there is not enough. With a parent module that sorts before `main` (`a`) the program then compiles and exits 42;
  with `z` it is rejected with "unknown nominal type z:I".
- **Inferred:** interfaces are declared and their parents looked up module by module in one loop (the pre-declaration loop, with a second lookup in
  the per-module lowering), so a parent from a later module is not declared yet.
- **Open:** a parent from a package; a generic parent (`q.I<Int>`).
