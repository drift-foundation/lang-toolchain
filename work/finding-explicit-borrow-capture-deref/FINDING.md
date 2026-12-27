# Finding: `*x` is rejected in the body of `captures(&x)`

LANGUAGE_BUG. Found while fixing `work/finding-lambda-destroys-borrowed-capture`. Observed on 81ce1225 and unchanged by that fix. Repro: `repro.drift` next to this file.

- **Observed:** `val x = 3; return (| | captures(&x) nothrow => { return *x; })();` fails with `deref requires a reference value`. The same for
  `captures(&mut x)` with `*x = 4;`, and `x += 4;` is rejected (`augmented assignment '+=' is not supported for type 'RefMut'`).
- **Contract:** spec 22.2.2: `&x` binds `x: &T`, `&mut x` binds `x: &mut T`, and the body may use `*x`.
- **Confirmed:** the body is type-checked twice with different types for the name. In the enclosing function `type_checker.py` gives it `&T` or `T`
  depending on the position (`_explicit_capture_kind`); as a function of its own it is checked with `T` (`preseed_binding_types` in
  `driftc.py::_drain_hidden_lambda_specs`). A body must satisfy both. Lowering follows the second: a bare name reads the captured value.
- **Not a memory error:** the shapes that compile are lowered consistently since the fix.
