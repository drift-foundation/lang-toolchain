# Finding: reading `rows[i][j]` from an `Array<Array<Int>>` is rejected

LANGUAGE_BUG (suspected; valid program rejected), open. Met while testing `finding-leading-dot-argument-not-lowered`; independent of it.

- **Observed** on 7354285e: `return rows[0][1];` gives `cannot copy value of type 'Array' (use move <expr>)`, up to three times. No copy of the inner array
  is needed. `rows[0].len` and `gs[0].items[1]` (the inner array in a struct field) compile.
- Expected: the spec's array section says "Nested indexing works as expected (e.g., `matrix[row][col]`)".
- **Inferred:** `type_checker.py`, the `HIndex` branch, types the subject `rows[0]` as a value and applies `_require_copy_value` to it.
