# Finding: a `nothrow` function used as a value in two functions does not compile

LANGUAGE_BUG (valid code rejected), open. Met while writing the tests for `work/finding-local-named-like-a-const-reads-the-const`; older than that work and independent of it.

- **Observed:** `repro.drift` passes `six` as a `Fn(Int) nothrow -> Int` argument in two functions. clang stops: `invalid redefinition of function '__nothrow_wrap_six'`. Expected exit code: 78. One use alone compiles.
- **Confirmed (code path):** `_ensure_nothrow_wrap_thunk` in `lang/codegen/llvm/llvm_codegen.py` remembers the wrappers that it made in `_nothrow_wrap_thunks`, a field of the per-function builder, but appends their text to the module. The second function makes the wrapper again.
- **Proposed:** keep that memory in the module builder, where the text goes.
