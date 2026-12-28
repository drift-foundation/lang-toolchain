# Finding: a binding initialized from a struct field named `len` has no known type

LANGUAGE_BUG (valid program rejected), open. Met while testing the discarded `String` result fix (0.41.0); present before it.

**Observed** (0.41.0, on 7354285e and on the candidate of that fix). `repro.drift`: `struct Holder { len: String }`,
`val y = h.len; if y != "len" { ... }` is rejected with
`string binary ops require String operands and support only +, ==, !=, <, <=, >, >=`.
Comparing `h.len` directly is accepted, and the same program with a field named `gen` compiles and runs.

**Confirmed (code path).** In `lang/driftc/checker/__init__.py`, the `H.HField` arm of `_infer_expr_type` handles the names
`len`, `cap` and `capacity` first and goes straight to `_len_cap_result_type`, which returns `None` for a struct. It never
looks for a declared field. The type checker (`lang/driftc/type_checker.py`) and the place walker in the same checker file
(`H.HPlaceField`) both look up the declared field first.

**Inferred.** `cap` and `capacity` fail the same way; only `len` was run.
