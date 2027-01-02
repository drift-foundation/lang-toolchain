# An assignment of a value of the wrong type is not reported by the checker

LANGUAGE_BUG (an invalid program ends in a clang error instead of a diagnostic), open. Compiler 0.41.0, on 5353365a. Found while fixing the
assignment of a concrete value to an interface variable.

- **Observed:** `pub fn main() nothrow -> Int { var x = 1; x = "a"; return 42; }` fails in clang:
  `'%.t2' defined with type 'i64' but expected '%DriftString = type { i64, ptr }'`.
- **Observed:** the same for two structs: `var x = Row(n = 1); x = mk();` with `fn mk() nothrow -> Owns`.
- **Confirmed:** the `HAssign` branch of `type_stmt` (`lang/driftc/type_checker.py`) types the value and the target and compares them only for
  `&T` to `T` and, since the interface fix, if one side is an interface. `HLet` and `_type_return_value` end their ladders with a general
  mismatch diagnostic; `HAssign` has none.
- **Proposed:** end the assignment ladder with the diagnostic of the other two (`_slot_type_mismatch_message("assignment", ..)`), with the same
  allowances for integer literals.
- **Open:** `r = v` for a reference `r: &mut T` is lowered as a write through `r`; whether the specification allows that spelling must be settled
  before the diagnostic can treat it as valid or not. The value is typed without the target as its expected type unless the target is an
  interface, so `var o: Optional<Int> = ..; o = Optional::None();` asks for type arguments; passing the expected type belongs to the same change.
- A regression must cover an assignment inside a generic function, a package type (distinct TypeIds of one nominal type) and a function value.
