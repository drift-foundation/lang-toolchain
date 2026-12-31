# A trait method whose return type is named through a module alias cannot be implemented

LANGUAGE_BUG (suspected; a valid program is rejected), open. Compiler 0.41.0, commit e671ceba. Met while writing probes
for Job 080, not related to it. Repro: `repro.drift`.

- **Observed:** a trait that declares `-> core.Callback0<Int>` and an implementation that declares the same text are
  reported as different types: `E_TRAIT_METHOD_RETURN_MISMATCH`, "expects core.Callback0<Int> but got
  std.core.Callback0<Int>". A call of the method then fails too: "no matching method 'call' for receiver
  __local__::main.Callback0<Int>".
- **Inferred:** the return type in the trait is resolved without the import aliases of its module (`core` is kept as
  if it were a module name), the one in the implementation with them.
- **Open:** whether parameter types, other generic types of an aliased module, and interfaces are affected; whether an
  older compiler accepted it.
