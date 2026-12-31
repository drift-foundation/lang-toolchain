# An unqualified type name that nothing declares is not reported

LANGUAGE_BUG (an invalid program is accepted, or the compiler crashes), open. Compiler 0.41.0, on 10f42a04 with the fix for interface method
aliases. Found while making that fix. Repro: `main.drift`.

- **Observed:** `fn mk(i: Optional<Nope>)` ends in a traceback: `NotImplementedError: LLVM codegen v1: unsupported param type id 388 for function mk`.
- **Observed:** `fn mk(h: &Nope)` and `fn mk(j: &Zed<Int>)` compile, and the program runs. An interface method with such types compiles too.
- **Confirmed:** `resolve_opaque_type` (`lang/driftc/core/type_resolve_common.py`) ends in `ensure_named`, which makes a FORWARD_NOMINAL
  in the current module. No later step reports one that nothing declares.
- **Observed (related):** an unqualified name in a variant arm takes the type of another module: `pub variant V { One(p: P) }` with `import a as a;`
  and a `P` only in `a` compiles, and `V::One(a.P(x = 42))` runs. By spec 7.1 it must be `a.P`. Same source: `find_unique_nominal_by_name` in
  `TypeTable._eval_generic_type_expr`. A field of a struct that is not generic is rejected.
- **Open:** fields of generic structs; whether in-tree code relies on the fallback.
