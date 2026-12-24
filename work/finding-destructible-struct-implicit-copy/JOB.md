# Job brief: a Destructible struct is never implicitly copied

Read `FINDING.md` (and N3 in the 00K PROGRESS.md it cites). Log in `PROGRESS.md`. AGENTS.md applies: regression
first (e2e compile-and-run + checker negative), confirm it fails on the base, then the root-cause fix.

- Find why a bare read copies a Destructible struct whose fields are scalars/String (verify or replace the
  ConstShare-synthesis hypothesis) and fix it at the root: a type that implements `Destructible` is not copyable
  unless it implements `Copy` (if the spec allows that combination at all: check, and report if it does not).
- Negative: `val a = h` on such a type is rejected with the move hint. Positive: `move h` works; a Copy struct
  without a destructor still copies. Also struct fields, array elements, call arguments, returns.
- Enumerate newly rejected code in stdlib, examples and the four downstream repos (list it; migrate in-tree
  callers; list downstream ones for the owner).
- Version: compiler minor, the 0.40.0 soundness batch (another Job may have taken 0.40.0 first: then the next minor
  the tree is at plus one — state it). ABI 23 unless a boundary changes. `doc/history.md` with migration.
- Run only the gate and the test files you add or touch; list the memcheck/ASAN commands for the owner.
