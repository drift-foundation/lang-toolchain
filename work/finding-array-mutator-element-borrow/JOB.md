# Job brief: mutating built-in container methods take a &mut loan on the receiver

Read `FINDING.md`. Log in `PROGRESS.md`. AGENTS.md applies (regression first).

- Enumerate every built-in container method (Array, Deque, HashMap, String, ...) that mutates its receiver and test
  each against a live borrow of the receiver or an element; record the matrix.
- Fix at the root: these calls carry the receiver as `&mut` to the borrow checker (one central place, not one guard
  per method).
- Tests: a negative per method family, the positive controls (no live borrow; borrow ended before the call), one
  compile-and-run. Enumerate newly rejected in-tree and downstream code.
- Version: compiler minor in the 0.40.0 soundness batch, ABI 23 unless a boundary changes; history entry.
  Gate + named test files only.
