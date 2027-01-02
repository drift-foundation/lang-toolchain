# A `>>` in the type arguments of the second parent of an interface is a syntax error

LANGUAGE_BUG (suspected; valid code rejected), open. Compiler 0.41.0, on 53308a6b. Found while writing tests for interfaces with several parents,
a change that does not touch the parser. Repro: `main.drift`.

- **Observed:** `interface C : I<Int>, N<Box<Int>> { }` fails with "Unexpected token Token('SHR', '>>')". The same `>>` in the first parent
  (`C : I<Box<Int>>, N<Int>`) parses, and so does `N<Box<Int> >`.
- **Inferred:** the token filter in `lang/driftc/parser/parser.py` splits `>>` into two `>` only in its type mode, and leaves that mode at the comma
  after the first parent.
