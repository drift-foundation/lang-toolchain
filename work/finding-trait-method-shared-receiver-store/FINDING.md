# Finding: a trait method that stores through `&self` is not judged when the stdlib is a package

LANGUAGE_BUG (use after free in safe code), open. Met while closing the "implementations of the consumer" gap of the
origin analysis (interface methods called by a package template, 0.41.0).

**Observed.** `repro.drift` calls `Put::put(s, h)` in a generic function `feed<T>(s: &T, h: &Handle) require T is Put`.
The implementation for `Keeper` keeps `h` in a `core.Cell`. `hold` passes a local handle to `feed`.

- With the stdlib as a package (`--dep std@..`, what a deployed toolchain does) the program compiles and reads the dead
  frame of `hold`: exit code 16 in one run, neither 42 nor 9.
- `--test-build-only` with the stdlib from source reports nothing either.
- A full build with the stdlib from source rejects it: `cannot store a reference to 'h' through parameter 's'`.

**Confirmed (code path).** `lang/driftc/stage1/ref_origins.py`: a trait method on a type variable has no resolved
declaration, so `_eval_call` uses `_conservative_summary`, which reads the effects off the parameter types. A `&T`
receiver is taken to receive nothing, so a store made through interior mutability is missed; an argument that the
implementation keeps for good (`retained`) is missed as well. The full source build finds the store because there the
analysis also covers the instances; the driver's own pass covers templates only.

**Proposed.** Judge such a call by the implementations of the trait as well, as `dispatch_targets` does for interfaces, or
by the instance that the type arguments select. With packages in play the same question arises as for interfaces: an
implementation the package did not know. `package_functions_to_check_again` answers it for interfaces only.
