# Finding: open defects recorded in mid-2026 notes, never re-checked against the current toolchain

Owner decision 2026-12-23: before self-hosting work, re-check each item below against current main (0.38.0+,
ABI 23). Each was recorded between May and August 2026 (0.31.87 – 0.34.x); some may be fixed, some stale.

1. **Boxed-callback capture gaps** (0.33.74–0.33.75 era). Recorded as open: the borrow checker never descends into
   lambda bodies; no binding-level escape dataflow (`lambda_validate.py::_check_boxed_capture_escapes` is
   use-aware by position only); implicit deep copy of non-Copy fields on capture. Related regressions:
   `lang/tests/driver/test_callback_arg_nonretaining_param.py`.
2. **Dispatch through a require-bound `&T`** (0.33.77 era): `&Concrete → &Interface` widening was fixed (borrowed
   interface views), with "require-bound `&T` dispatch" deferred. Also recorded then: generic impl targets and
   let-position widening deferred.
3. **Throw-only lambda with an explicit return type** (2026-06-05): `(|| -> Int => { throw Bad(code = 1); })()` is
   rejected ("lambda with explicit return type must return a value") while `fn f() -> Int { throw ... }` is
   accepted. The checker fix is small, but codegen then miscompiled nested-block (`rc=134`) and if-prelude bodies
   (`'%fieldNN' defined with type 'ptr' but expected 'i8'`). A `// NOTE:` at the checker site documents the
   deferral. Also noted: a lambda inside a match arm could not capture the arm's binder (`unknown name 'e'`).
4. **maria-client v1 blockers** (reported against 0.31.87): Issue 1, `arc.get().field.method()` rejected ("cannot
   copy value") while `&arc.get().field` works; Issue 3, `conc.sleep` in main returned after ~1 ms instead of the
   requested time once `rpc.connect()` had run (runtime/scheduler suspicion). drift-mariadb-client has certified on
   every release since; Issue 3 may have been fixed or worked around downstream.
5. **Default fiber stack size** (ask from drift-workflows, 0.33.90): the `std.concurrent` default executor stack is
   256 KiB (`stdlib/std/concurrent/concurrent.drift`, `stack_bytes = 262144`; also
   `lang/language_runtime/posix/thread_runtime.c`), while ~360 KiB was measured under `DRIFT_DEBUG=1`; downstream
   installs a 2 MiB default as a workaround. Related parked Job 005 (fiber stack overflow diagnostic).
