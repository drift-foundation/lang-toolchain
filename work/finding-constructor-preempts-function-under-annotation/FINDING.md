# Finding: with an expected variant type, a constructor is chosen over a visible function of the same name

LANGUAGE_BUG (wrong call target, silent), open. Found while correcting nested call arguments of methods. Not fixed.

- **Observed** on 72635a84, with `fn Some(x: Int) nothrow -> Optional<Int> { return Optional::Some(x + 1); }`:
  `val x: Optional<Int> = Some(7);` holds 7. The function is not called.
- **Contract:** `doc/history.md` ("an arm-name spelling never preempts an ordinary symbol"); `Some(7)` without an expected type calls the function.
- **Fixed in 0.41.0 for arguments:** a call already resolved to a function of the expected type keeps it when it is typed again.
- **Confirmed (code path):** `resolve_call_expr` in `lang/driftc/checker/call_resolver.py` tries `resolve_unqualified_variant_ctor` first whenever there
  is an expected type; an annotated initializer is typed only once, with it.
- **Open:** a struct named like an arm. `val o: Out = Wrap(Circle(5))` with a struct `Circle` and an arm `Circle` is accepted today as the arm; asking
  for ordinary owners first would reject it. Needs an owner decision.
