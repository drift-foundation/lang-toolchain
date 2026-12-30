# Finding: a lambda given directly to a built-in array method ends in an internal error

LANGUAGE_BUG (internal error), open. Found while correcting nested call arguments of methods; the lambda here is the argument itself, not inside a
nested call. Not fixed.

- **Observed** on 72635a84:

  | Program | Result |
  |---|---|
  | `xs.push(\| \| captures(copy k) nothrow => { return k; })`, `xs: Array<Int>` or `Array<core.Callback0<Int> >` | `No MIR lowering for expr HLambda` |
  | `xs.push(\| \| nothrow => { return 7; })`, same arrays | clang rejects the IR (`global variable reference must have pointer type`) |

- **Confirmed (code path):** `resolve_method_call` in `lang/driftc/checker/call_resolver.py` gives an `HLambda` argument the type Unknown, and the array methods
  accept Unknown. Declared methods wrap a lambda for a callback parameter (`_implicit_callback_wrap`); the array methods do not.
- **Proposed:** wrap it when the element is a callback, report a mismatch otherwise.
- **Observed** on 72635a84, the same internal error with the lambda in one branch of a conditional expression
  (`flag ? (| | captures(copy k) nothrow => { return k; }) : 0`): `xs.push(<it>)` on `Array<Int>` and `val v: Int = <it>;`. A free function and a struct
  field reject it with a diagnostic; a variant payload does since 0.41.0.
- **Confirmed (code path):** `H.HTernary` in `lang/driftc/type_checker.py` returns Unknown for branches of different types without reporting it.
