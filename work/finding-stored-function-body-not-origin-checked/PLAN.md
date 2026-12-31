# Plan (proposed, not started)

1. Regression first: the three repros as rejected programs with message and position, check-only and full build; the
   same lambdas returning owned values, and one that returns a reference derived from its `&T` parameter, compile and
   run.
2. Pass `type_checker.lambda_fn_specs()` to `analyze_ref_origins` (both calls in `main()`, and the one in
   `compile_stubbed_funcs` if its caller has specs) and analyse each body as a function of its own, with the type
   tables of `spec.origin_fn_id` and `spec.call_info_by_callsite_id`, as `_borrow_check_lambda_definitions` does.
3. Record its summary under `spec.fn_id`, so that `FN(n)` at a call of the stored function is precise and no longer
   judged by types. This can make programs acceptable that are rejected today; list them.
4. Check that no summary of a generated lambda function gets into `origin_summaries` of a package unless a consumer
   can use it.
5. Scan `doc/refactor_triggers.md`.
