# Finding: `core.callback0(f)` with a named function value crashes the compiler

LANGUAGE_BUG (compiler crash on a program the checker accepts), open. Met while probing by-value operands of the
intrinsics (0.41.0). Predates that work (same result on 7354285e).

**Observed.** `repro.drift` stops the compiler with `NotImplementedError: callback0 requires a function pointer constant or
lambda in v1`. The same with `val f: Fn() nothrow -> Int = one;`. Passing `one` itself or a lambda was not part of the probe.

Reproduce: `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib repro.drift --entry main::main -o $TMPDIR/out`.

**Confirmed (code path).** `HIRToMIR._lower_intrinsic_call_expr` (`lang/driftc/stage2/hir_to_mir.py`) raises it; the call
resolver accepts any operand of function type.

**Open.** Whether the call is rejected with a diagnostic or a function value is boxed.
