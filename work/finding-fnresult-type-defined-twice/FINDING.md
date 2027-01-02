# Finding: a function value and a throwing function with the same result type define an LLVM type twice

Found while probing the borrow rules of 0.41. **Observed** on main `3667d221` and with that change; not caused by it. No memory-safety defect: the build fails.

Repro: `repro.drift`. `clang failed: .. error: redefinition of type '%FnResult_lang_core__lang_core_Optional_Ref_Int__.._Error'`. Expected: it links and returns 0.
Needed together: a function that can throw with result `Optional<&Int>`, and a call through a function value whose result is the same type.

**Inferred:** two places of the LLVM lowering emit the `FnResult` type for the result type, and one of them does not look whether the other did.
Perhaps related: the check of Job 099 saw `invalid redefinition of function '__nothrow_wrap_same'` when one named function is passed twice as a function value.
