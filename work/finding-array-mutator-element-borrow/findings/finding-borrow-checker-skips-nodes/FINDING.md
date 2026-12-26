# Finding: The borrow checker does not look inside some statements and expressions

LANGUAGE_BUG. Found while working on `work/finding-array-mutator-element-borrow` (its parent). Observed on 860e6b9e; the parent's change does not affect it. Repro: `repro.drift` next to this file.

- **Observed:** with `val r = &xs[0]` live, a mutation of `xs` is accepted when it sits in an `if` or `while` inside a match arm, or in the operand
  of `cast<..>`, an f-string, `assert(..)`, an index (`ys[xs.remove(1)]`) or `try .. catch`. It is the same for `xs.push(9)`, `grow(xs)` and `xs = [1]`.
- **Confirmed:** match arms are checked statement by statement by `_transfer_block`, whose last case is `# other stmts: continue`, so `HIf`, `HLoop`,
  `HTry` and `HAssert` there are ignored; arms never reach `_build_cfg`. `_visit_expr` ends with "Literals and other rvalues need no action", which
  also covers `HCast`, `HFString`, `HTryExpr`, `HUnsafeExpr`; index expressions are reduced to a place.
- **Inferred:** moves in those positions are not tracked either, and an arm's moves are not joined into the state after the match.
- Lambda bodies are a separate finding (`work/finding-borrowcheck-lambda-bodies`). *Uses* of a reference in these positions do count since the parent's change.
