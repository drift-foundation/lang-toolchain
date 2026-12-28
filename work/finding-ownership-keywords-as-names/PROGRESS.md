# Progress (implementer)

State: awaiting review.

## Baseline

The `FINDING.md` crashes reproduce on the source commit e9200541 for all three keywords. `share[0]` did not crash
there; it reported a misleading operator error.

## What changed

- `grammar.lark`: every binding position uses `var_name` (accepts `error` as a name, as before) or `plain_var_name`
  (does not, as before). LALR conflict set unchanged apart from the rule rename.
- `parser.py` `_BindingNameCallbacks`: the one check, run when either rule is reduced. A check on the finished tree
  would lose to a syntax error at a later use, e.g. `captures(copy share)`. The parser stops at the first bad name in
  a file, as it does for other parse errors.
- `E_KEYWORD_BEFORE_DOT` for `share.x` with no such variable declared, e.g. after `import a.share;`.
- Both errors keep their exact position inside an f-string hole (stripped space, escapes and newlines included).
- Spec §9.1, version 0.41.0, history entry.

Binding positions covered: function, method, trait-method, interface-method and `extern "C"` parameters; lambda
parameters; `val`/`var`; local and module `const`; all `for` forms; match binders (positional, named, `var`,
qualified); catch binders (statement and expression, all forms). Lambda, match and `const` names were already
rejected, but with a raw parser message.

## For the reviewer to judge

- `x.move()`, `x.copy()` and `Trait::share(&x)` did not parse at the source commit, although the approved §9.1 text
  calls these names valid and the brief lists `Share::share`. The grammar now accepts them.
- `const` is not in the approved §9.1 list of binders; it was already an error and now gets the same diagnostic.

## Not changed

- Leading-dot expressions (spec "Receiver placeholder", `R.f(.len)`, `R[.len]`) have no lowering at all and still crash without
  any keyword involved: `val n = .len;`, `a[.len - 1]`. Separate LANGUAGE_BUG, needs its own finding.
- A bare call to a function named with a keyword, `share(x)`, is still the operator applied to `(x)`.
- An escaped quote inside an f-string hole, `f"{g(\"a\")}"`, is reported as an unterminated hole. Separate defect.
- Struct fields named with a keyword are still rejected with the raw parser message.
- Refactor triggers scanned: none match.
