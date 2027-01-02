# Finding: `return &*self.m;` with a `&mut` field and a shared result is an internal error

Found while writing tests for the borrow rules of 0.41. **Observed** on main `3667d221` and with that change. Not a memory-safety defect: the program does not compile.

Repro: `repro.drift`. `driftc` reports
`<unknown location>:?:?: error: typecheck contract failure: SSA return type does not match declared signature for W::arr in entry`.
Expected: it compiles and returns 0. `*self.m` is an `Array<Int>`, so `&*self.m` is an `&Array<Int>`.

**Inferred:** the reborrow keeps the type `&mut Array<Int>` of the field, and nothing converts it to `&` on return. The message also breaks the rule that a contract failure
does not reach the user as a diagnostic without a position. Passing the field to a function that returns its `&` parameter works.
