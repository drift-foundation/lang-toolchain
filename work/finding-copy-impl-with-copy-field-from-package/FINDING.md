# Finding: `implement Copy` is rejected when a field is a Copy struct from a package

LANGUAGE_BUG (valid code rejected), open. Met while checking `work/finding-by-value-read-through-reference/`; another check, so top-level.

**Observed** (source commit `3c33da73`, 0.41.0). `main.drift` with `klib.drift` compiled as a source file builds. With `klib` as a package:

```
main.drift:5:1: error: core.Copy impl target must be structurally Copy in v1 [E_COPY_IMPL_NONCOPY_TARGET]
```

**Confirmed (code path).** `validate_trait_impls` in `lang/driftc/type_checker.py`: a struct field counts as Copy only if the struct is in
`_copy_declared`, which is collected from the `impls` of the current build. Impls read from packages (`external_impl_metas`) are not in it.
The Copy query is not asked.

**Proposed.** Collect `_copy_declared` from the external impls too. Regression: the two files here, as source and as package, and a field whose
package struct is not Copy, which must stay rejected.
