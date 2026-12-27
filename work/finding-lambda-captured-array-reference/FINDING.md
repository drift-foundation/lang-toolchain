# Finding: A lambda that implicitly captures an array reference uses the reference as the array

LANGUAGE_BUG. Found while working on `work/finding-array-mutator-element-borrow` (its parent until it was promoted to `work/`). Observed on 860e6b9e; the parent's change does not affect it. Repro: `repro.drift` next to this file.

- **Observed:** with `p: &mut Array<Int>`, `(| | nothrow => { p.push(9); })()` aborts with `drift_alloc_array: out of memory (bytes=...)`: the length and
  capacity are read from the wrong place. With `p: &Array<String>`, `return p.len;` in the lambda stops the compiler with
  `internal: MIR lowering contract failure (field place base is not a struct ... TypeKind.ARRAY)`.
- **Inferred:** a borrowed capture of a binding that already is a reference is `&(&mut Array)`, and the body dereferences once.
