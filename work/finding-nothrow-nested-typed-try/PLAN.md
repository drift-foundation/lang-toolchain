# Plan (proposed, not started)

1. Regression first: `repro.drift` compiles and returns 2; without the outer catch-all it stays rejected.
2. Find where the throw effect of a `try` without a catch-all is computed, and apply the enclosing `try` to it.
