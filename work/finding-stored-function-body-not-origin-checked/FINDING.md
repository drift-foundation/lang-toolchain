# The body of a lambda stored as a function value is not seen by the origin analysis

LANGUAGE_BUG (use after free accepted from safe code), open. Compiler 0.41.0, ABI 23, commit e671ceba. Found while
deciding the role of the per-instance capture check (Job 080). That Job does not fix it: it is a defect of the origin
analysis, independent of the capture check, and it is there without any generic function.

A lambda without captures that is given a function type (`val f: Fn(Int) nothrow -> .. = |n: Int| nothrow => {..};`)
may return or store a reference to a local of its own body.

- **Observed:** all three repros in this folder compile and read freed memory: `repro_return.drift` (`Optional<&T>`
  returned, SIGABRT), `repro_return_ref.drift` (plain `&T` returned, SIGSEGV), `repro_store.drift` (stored through a
  `&mut` parameter, SIGABRT).
- **Observed (controls, both rejected):** the first program with a named function instead of the lambda, and with the
  lambda wrapped in `core.callback1(..)`: `returned value holds a reference to 'h', which does not outlive the function`.
- **Confirmed (code path):** the type checker replaces such a lambda in the HIR by an `HFnPtrConst`
  (`type_checker.py`, `fnptr_consts_by_node_id`) and keeps the lambda in a `LambdaFnSpec` (`lambda_fn_specs()`).
  `analyze_ref_origins` gets `typed_fns` only. `_FnPass._eval_inner` sees the `HFnPtrConst`, not an `HLambda`, so
  `_eval_lambda`, which checks a lambda body where it is written, never runs for it. The generated function has no
  summary either, so a call of `f` is judged by its parameter types, which cannot say that the result holds a local
  of the callee.
- **Confirmed:** `_borrow_check_lambda_definitions` (`driftc.py`) has the same situation and takes
  `type_checker.lambda_fn_specs()` as a second argument.
- **Open:** the block rule in such a body (expected to be missed too, not run); a stored lambda in a package (its
  specs are per module; not run); whether the release note of 0.41.0 ("every lambda body") must be corrected.

Effect on the capture check: `called_in_a_stored_function` in `lang/tests/driver/test_generic_capture_escape.py` is
rejected by the per-instance check only because of this gap. When it is closed, the return rule reports that program
first and that test's expectation has to follow (an existing test: needs the owner's approval).
