# Job brief: run the borrow checker on every lambda body

Read `FINDING.md`. Log in `PROGRESS.md`. AGENTS.md applies (regression first; refactor-trigger scan: rule on the
entry named and record it).

- Run `BorrowChecker` on every hidden-lambda body (boxed, immediate, nested), with capture roots as initialised
  places of the right ownership/borrow kind (move, copy, share, `&`, `&mut`).
- Before changing behaviour: list stdlib, examples, lang/tests and downstream lambda bodies that become rejected;
  migrate in-tree ones correctly (no masking); list downstream ones for the owner.
- Tests: negatives for each a1/a2/a3 shape and nested lambdas; positives that must stay accepted; compile-and-run.
- Version: compiler minor in the 0.40.0 soundness batch, ABI 23; history entry. Gate + named test files only;
  list sanitizer commands.
