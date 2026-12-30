# Finding: a local alias of a function boxed in two functions defines its wrapper twice

LANGUAGE_BUG (clang rejects the emitted IR of a valid program), open. Found while probing nested calls; independent of them. Not fixed.

- **Observed** on 72635a84, with `fn call0<T>(var f: core.Callback0<T>) nothrow -> T { return f.call(); }` and `fn seven() nothrow -> Int`:

  ```drift
  fn a() nothrow -> Int { val f = seven; return call0(f); }
  fn b() nothrow -> Int { val f = seven; return call0(f); }
  ```

  ends in `clang failed: ... invalid redefinition of function '__nothrow_wrap_seven'`.
- **Observed, control:** twice in one function compiles; so does `call0(seven)` in both functions.
- **Confirmed (code path):** `_ensure_nothrow_wrap_thunk` (`lang/codegen/llvm/llvm_codegen.py`) remembers emitted wrappers in
  `_nothrow_wrap_thunks`, a field of the per-function builder, while the wrapper is defined in the module.
- **Proposed:** keep that record on the module builder.
