# Finding: a lambda in a `catch` arm cannot use the binder of the arm

LANGUAGE_BUG (valid program rejected), open. Met while fixing `work/finding-nested-lambda-use-not-captured`; independent of it. Repro: `repro.drift` next to this file.

- **Observed** on 23f45471 and unchanged by that fix: `catch Odd(e) { return (| | nothrow => { return e.n; })(); }` in a named function is rejected, `unknown name 'e'`; it should exit 6.
- **Observed:** with the whole `try` inside another lambda the message is `unknown field 'n' on Error value. Typed catch field projection is only supported on the immediate catch binder in this release`.
- **Contract:** spec 22.2.1: a free root that resolves to an outer binding is captured.
- **Inferred:** a catch binder has no binding id before type checking, so capture discovery finds no root to capture; and the typed error of the binder (`e.n`) is not carried into the lambda body, which is checked as a function of its own.
- **Not tested:** a boxed lambda, an untyped `catch (e)` arm, the arm of a `try` expression.
