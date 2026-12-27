# Finding: An immediate lambda destroys a value it only borrows

LANGUAGE_BUG. Found while working on `work/finding-array-mutator-element-borrow` (its parent until it was promoted to `work/`). Observed on 860e6b9e; the parent's change does not affect it. Repro: `repro.drift` next to this file.

- **Observed:** `(| | nothrow => { return read(r); })()` with `read(r: &R)` runs `R`'s destructor in the lambda and again in the caller. With an
  `Array<Int>` it is a double free, with `Array<String>` a segmentation fault. The explicit form `captures(&r)` fails in clang
  (`%.t4 defined with type 'ptr' but expected '%Struct_main_R'`): the lambda drops the reference as if it were the value.
- **Control:** calling `read(r)` directly, or a body that only reads a Copy field (`return r.n;`), destroys once.
- **Inferred:** the hidden lambda function registers the borrowed capture slot for scope-exit drop with the referent's type. Start at the
  capture prologue in `stage2/hir_to_mir.py` (`_load_capture_from_env`, `_emit_lambda_capture_prologue`, the `HCaptureKind.REF` branches).
