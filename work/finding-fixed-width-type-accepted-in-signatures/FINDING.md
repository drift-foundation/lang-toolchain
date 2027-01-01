# A reserved fixed-width type is accepted in signatures and fields

LANGUAGE_BUG (an invalid program is accepted), open. Compiler 0.41.0. Found while making undeclared type names an error.

- **Observed:** spec 3.1 reserves `Int8`, `Int16`, `Int64`, `Uint8`, `Uint16`, `F32`, `F64` in user code. `val x: Uint8` in a body and a parameter
  of an interface method are rejected with `E_FIXED_WIDTH_RESERVED`; `fn f(x: Int8) nothrow -> Int`, `fn f(x: &Int8) nothrow -> Int` and
  `variant V { A(x: Int8), B }` compile when nothing uses them.
- **Confirmed:** the checker looks for these names only where it resolves a type expression of a body, in interface schemas and in a variant
  constructor call. The name becomes a forward nominal. The check for undeclared names (`_report_undeclared_type_name` in
  `lang/driftc/parser/__init__.py`) skips these names, because `test_fixed_width_reserved.py` expects them from the type checker.
- **Open:** whether fields of structs and the other declarations behave the same.
