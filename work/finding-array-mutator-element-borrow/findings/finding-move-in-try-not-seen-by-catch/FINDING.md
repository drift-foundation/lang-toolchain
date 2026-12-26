# Finding: A move in a `try` body is not seen in its `catch`

LANGUAGE_BUG. Found while working on `work/finding-array-mutator-element-borrow` (its parent). Observed on 860e6b9e; the parent's change does not affect it. Repro: `repro.drift` next to this file.

- **Observed:** `try { val z = move xs; val k = fail(); } catch { return xs.len; }` compiles, prints `left 0` and returns 0: the handler reads the
  emptied variable. No memory error: a moved-out variable is reset.
- **Confirmed:** the block of a `catch` starts with the moved/valid state from *before* the `try` body. Since the parent's change it does get the
  loans made in the body (`borrow_checker_pass.py::_add_throw_exits`); moves were left out on purpose, see PLAN.
