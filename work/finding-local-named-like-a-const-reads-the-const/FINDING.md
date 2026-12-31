# Finding: a local or parameter named like a module `const` reads the constant

LANGUAGE_BUG (silent wrong value), open. Met while fixing `work/finding-use-after-move-of-self`; independent of it and older than it.

- **Observed:** `repro.drift` (`const n: Int = 3;`, `fn f(n: Int) -> Int { return n; }` called with 7, and a local `val n = 7`) compiles and exits 33; 77 is expected.
- **Observed:** when the types differ (`const d: Int = 3;` and a local `d` of a struct type, `d.s.byte_length()` or `d.n`), the compiler stops with a Python traceback: `NotImplementedError: LLVM codegen v1: StructGetField subject type mismatch (have drift.int, expected %Struct_main_D_..)`.
- **Confirmed (code path):** the type checker resolves the local (lexical scopes first, then constants; the comment "Resolution order" above its constant lookup says so). `lang/driftc/stage2/hir_to_mir.py`, in the lowering of `HVar` ("we also accept an unqualified name and resolve it within the current module"), looks the name up in the constant table before it looks at the binding, also when `binding_id` is set. The type lookup and the address-of lowering in the same file ask for `binding_id is None` first.
- **Proposed:** skip the constant lookup there when `expr.binding_id` is set, unless the binding is a local `const` (those are lowered from their own table; to be checked).
- **Not this finding:** the borrow checker exempted such names from the move check as well; that is fixed (0.41.0).
