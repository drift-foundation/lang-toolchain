# Progress

Fixed in `lang/codegen/llvm/llvm_codegen.py`; awaiting review.

- The diagnosis holds on `53308a6b`: the wrapper memory was per function, the text per module. The memory is now `nothrow_wrap_thunks` of the module builder, keyed by the function symbol.
- Keying by the old wrapper name would have hidden a second defect: `a::b_c` and `a_b::c` had the same name. Names now come from `_llvm_ident_part` (a hash is added when a character is replaced). This also fixes overloads (`g#1`) and the adapters `__fnthunk_"o::six"_0` of throwing fields.
- The wrappers put a `Bool` result into the carrier as `i1`, where the field is a byte. The four places that wrap an Ok result (also the thunk of a can-throw interface method) now share `_ok_wrapped_call_lines`.
- Refactor triggers: no entry fires. No ABI, payload format or spec change.
- Tests: `lang/tests/driver/test_nothrow_function_value_wrappers.py`; all 9 fail before the fix with errors of clang.
