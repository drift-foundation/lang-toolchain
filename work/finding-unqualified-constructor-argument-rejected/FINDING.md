# Finding: an unqualified variant constructor is rejected as an argument of a free function, an interface method or a function value

LANGUAGE_BUG (rejects a valid program), open. Found while correcting nested call arguments of methods. Not fixed.

Spec section 10.3: an unqualified constructor call takes its variant type from context, "e.g., an annotation, a parameter type, or a function
return type".

- **Observed**, with `fn get(x: Optional<Int>) nothrow -> Int`:

  | Program | Result |
  |---|---|
  | `get(Some(7))` | `E-CTOR-EXPECTED-TYPE`, then `no matching overload for function 'get' with args [Unknown]` |
  | `s.put(Some(7))`, `s` of an interface type | `argument 1 type mismatch` (72635a84 too) |
  | `val f = get; f.call(Some(7))` | `function value argument type mismatch (have Unknown, expected Optional)` (72635a84 too) |
  | `c.call(Some(7))`, `c` a `core.Callback1<Optional<Int>, Int>` | `Callback1.call argument 1 type mismatch` (72635a84 too) |

- **Observed, control:** declared methods and the built-in array methods accept it; so does binding the argument to an annotated variable first.
- **Confirmed (code path):** free calls type an `HCall` argument with `defer_infer_diag = False` and no expected type
  (`resolve_call_expr` in `lang/driftc/checker/call_resolver.py`); the interface and function value branches of `resolve_method_call` compare the
  argument type with the parameter before anything types a waiting argument again.
- **Open:** overloads. With several candidates the parameter type is known only after the choice.
