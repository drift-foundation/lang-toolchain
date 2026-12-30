# Finding: a struct constructor with named fields out of order, written as a call argument, swaps the fields

LANGUAGE_BUG (silent miscompile), open. Met while testing `finding-leading-dot-argument-not-lowered`; independent of it.

- **Observed** on 7354285e: `g(P(b = 1, a = 3))` passes `P(a = 1, b = 3)`. `repro.drift` exits 1, expected 0. With the fields in
  declaration order (`P(a = 3, b = 1)`) it exits 0, and `val x = P(b = 1, a = 3);` is right as well. The same with a constructor called through
  a module (`lib.Pair(b = 1, a = 3)`) and as the argument of a method.
- Expected: spec "Evaluation order": arguments are evaluated in source order, then assigned to the fields by name.
- **Inferred:** the named arguments reach the lowering in source order and the argument path loses the field indices
  (`checker/call_resolver.py`, `ctor_arg_field_indices`). Not traced.

## Added 2026-12-30: variant constructors

- **Observed** on bb20e10a: `V::Full(n = 1, res = move r)` for `variant V { Full(res: Res, n: Int), Empty }` is rejected with
  `argument 0 to <call> has type Int, expected main.Res`; `W::Full(n = 1, s = s)` with a `String` likewise (`variant.drift`). Valid code is
  rejected here, not miscompiled. The declaration order works, and so does `val q = V::Full(n = 1, res = Res(n = 3))` with a temporary.
- **Inferred:** the same loss of `ctor_arg_field_indices`, seen by the borrow checker's type check. Not traced.
