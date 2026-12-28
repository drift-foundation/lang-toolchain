# Plan

1. Reduce on the current tree and answer the two points under "Open" in `FINDING.md`.
2. Regression first: an e2e fixture with `captures(&x)` of an `Error` in a local and of a catch binder, immediate lambda and callback,
   compiled in full and run, also for the memcheck and ASAN lanes. It must fail on the base as recorded.
3. Scan `doc/refactor_triggers.md` before choosing the fix.
4. Fix where the hidden lambda function's capture local gets its type or its cleanup, so that a by-reference capture is never released
   by the lambda.

Version: minor (a program that aborts today runs). ABI unchanged unless the environment layout has to change.
