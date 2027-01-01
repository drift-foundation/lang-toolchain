# `implement Debug for Box<T>` does not introduce the type parameter `T`

LANGUAGE_BUG (compiler and spec disagree), open. Compiler 0.41.0. Found while making undeclared type names an error.

- **Observed:** spec 5.4.1 writes a generic trait implementation as `implement Debug for Box<T> require T is Debug { ... }`, with no list
  after `implement`. The compiler accepts the header, but `T` is not a type parameter: a call on `Box<Int>` ends in
  "no matching method 'q' for receiver __local__::main.Box<Int>". `implement<T> Debug for Box<T>` works. Repro:

  ```drift
  module main;
  struct Box<T> { v: T }
  trait Q { fn q(self: &Self) nothrow -> Int }
  implement Q for Box<T> { pub fn q(self: &Box<T>) nothrow -> Int { return 42; } }
  pub fn main() nothrow -> Int { val b = Box<type Int>(v = 1); return b.q(); }
  ```

- **Observed:** a method of such a block crashes the compiler when it needs the layout of `T`, called or not. `pub fn q(self: Box<T>)`,
  `val p = &self.v;` and `val o: Optional<Box<T>> = Optional::None();` each end in
  `NotImplementedError: LLVM codegen v1: unsupported param type id ... for function Box<T>::Q::q`. The spec example itself
  (`return self.value.fmt();`) is rejected: "no matching method 'fmt' for receiver __local__::main.T".
- **Confirmed:** `ImplementDef.type_params` is empty for such a header, so `T` resolves to a forward nominal `main.T`. The check for undeclared
  names (`_is_unlisted_header_param` in `lang/driftc/parser/__init__.py`) spares a bare argument of the target type in a trait implementation,
  where the target type is written, so that it does not reject what the spec shows. A misspelled type there (`implement Q for Box<Nope>`) is
  therefore not reported, and crashes in the same way. All other uses of the name are reported.
- **Question for Slawomir:** does such a header introduce `T`?
  1. Yes, as the spec text says: fill `type_params` from the header. The crash goes away; a misspelled type becomes a parameter.
  2. No: the example in 5.4.1 gets `implement<T>` (a spec change), and `_is_unlisted_header_param` goes, so that every such name is reported.
- `lang/tests/driver/test_trait_diagnostic_goldens.py::test_golden_overlapping_impls_parser_phase` and `lang/tests/traits/test_trait_world.py`
  use the form without a list; the first must change with answer 2.
