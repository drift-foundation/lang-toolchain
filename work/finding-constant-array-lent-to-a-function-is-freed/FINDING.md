# Finding: lending a constant array frees read-only memory

LANGUAGE_BUG (memory safety: abort in safe code), open. Met while fixing `work/finding-local-named-like-a-const-reads-the-const`; older than that work and independent of it.

- **Observed:** `repro.drift` (`const T: Array<Int> = [4, 7];` and `see(T)` with `fn see(xs: &Array<Int>)`) compiles and aborts with `free(): invalid pointer` (exit 134); 7 is expected. A block constant that an immediately invoked lambda captures by borrow does the same: `const N: Array<Int> = [4, 7]; return (| | nothrow => N.len)();`.
- **Confirmed (code path):** `ConstArray` builds an array header that points into a read-only global (`_lower_const_array` in `lang/codegen/llvm/llvm_codegen.py`). The two constant branches of `_lower_addr_of_place` in `lang/driftc/stage2/hir_to_mir.py` put that header into an owned temporary, which is released at the end of the scope.
- **Proposed:** duplicate the array first (`M.ArrayDup`, as `_capture_local_const` in the same file does), or use a temporary that is not released. A constant that is read in place (`T[1]`) is not affected.
