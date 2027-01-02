# An interface can inherit one generic interface with two different sets of type arguments

LANGUAGE_BUG (suspected: an invalid program is accepted, and a value is read as another type), open. Compiler 0.41.0, on 09c58783. Found while working on
`work/finding-diamond-upcast-calls-wrong-method`; independent of the vtable layout. Repro: `main.drift`.

- **Observed:** with `M : I<Int>`, `L : I<String>` and `J : M, L`, an implementation of `J` that has only `i(x: Int) -> Int` is accepted. The `J` converted
  to `L` takes `m.i("abc")`, which passes a String to the Int method. Direct parents (`J : I<Int>, I<String>`) are rejected with "has duplicate parent entries".
- **Confirmed:** `interface_linearization` and `interface_instance_view_map` (`lang/driftc/core/types_core.py`) key ancestors by the base of the
  interface. The view map keeps the type arguments of the first path only, so the second view is neither checked nor given its own thunk.
- **Open:** whether to reject the declaration of `J` (two methods named `i` that differ in type, like the duplicate method rule). The specification does not say.
- Related: `work/finding-generic-interface-impl-not-checked` (an implementation that names a generic interface instance is not checked at all).
