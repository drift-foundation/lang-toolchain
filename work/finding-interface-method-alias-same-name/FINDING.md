# An interface method signature ignores import aliases when its module has a type of the same name

LANGUAGE_BUG (a valid program is rejected), open. Compiler 0.41.0, commit 4f49558f. Found while fixing
`work/finding-trait-method-alias-return-type-mismatch/`, which has the same cause for traits. Repro: `repro.drift`.

- **Observed:** `pub interface Mk { fn mk(self: &Self) nothrow -> core.Callback0<Int> }` in a module that also declares
  `pub struct Callback0<T>`: the call `b.mk()` has the type `main.Callback0<Int>`, so "no matching method 'call' for receiver
  __local__::main.Callback0<Int>". With an own `P` and `l.P` from another module: `E_INTERFACE_METHOD_RETURN_MISMATCH`, "expects P but got lib.P".
- **Observed:** without a type of the same name the program compiles and runs (return and parameter types, `std.core` and own modules).
- **Observed:** `core.Nope` in an interface method gives "unknown return type in interface method 'mk'" without a source position; in a
  function or a trait it is "module 'std.core' does not export type 'Nope'" at the type.
- **Confirmed:** the alias pass in `parse_drift_workspace_to_hir` (`lang/driftc/parser/__init__.py`) does not visit
  `prog.interfaces`. `_generic_type_expr_from_parser` then keeps `module_id` (None) and drops `module_alias`.
- **Open:** which type is taken when the interface's module has none of that name and two other modules do.
