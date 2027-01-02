# Finding: a local whose type comes from a constant array cannot be indexed

LANGUAGE_BUG (valid code rejected), open. Met while fixing `work/finding-constant-array-lent-to-a-function-is-freed`; older than that work and independent of it.

- **Observed:** `repro.drift` is rejected with "indexing requires an Array value". So is `const N: Array<Int> = [4, 7]; val a = move N; return a[1];`. With a declared type (`val r: &Array<Int> = &T;`) both compile and work, and so does `(*r)[1]`.
- **Confirmed (code path):** the message comes from the second checker (`report_index_subject_not_array` in `lang/driftc/checker/__init__.py`), not from the type checker.
- **Inferred:** `_infer_expr_type` there gives no type for a name that is a constant, so the local is recorded as unknown. That is the same gap as in `work/finding-lowercase-constant-is-an-unknown-name`; one fix may close both.
