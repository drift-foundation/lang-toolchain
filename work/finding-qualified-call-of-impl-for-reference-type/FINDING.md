# Finding: `Trait::method(r)` fails in clang when the trait is implemented for a reference type

LANGUAGE_BUG (Checker/Lowering Rule 2: an internal failure reaches the user), open. Found while answering review round 2 of
`work/finding-by-value-operand-read-through-reference/`. Top-level: that Job neither causes nor needs it.

**Observed** on `bb20e10a` and on that Job's candidate: `repro.drift` passes the checker, then
`error: clang failed: '%.t6' defined with type '%Struct_main_Cell_..' but expected 'ptr'`. The method spelling `r.go()` compiles and runs.

**Confirmed:** for `Go::go(h.r)` the call reaches `_apply_autoborrow_args` with the parameter type `Cell`, not `&mut Cell`
(qualified-call branch of `resolve_call_expr` in `lang/driftc/checker/call_resolver.py`).

**Inferred:** the qualified path strips the reference from the receiver type before it takes `Self` from it.

**Consequence for by-value reads:** the operand rule of that Job does not see `Go::go(h.r)` as a slot of a reference type. The program does not
build, so nothing is duplicated today. When this is fixed, `Go::go(h.r)` must be rejected as `h.r.go()` is.
