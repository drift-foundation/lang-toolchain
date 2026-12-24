# Job brief: reject by-value reads of non-Copy fields from owned values

Read `FINDING.md`. Log in `PROGRESS.md`. AGENTS.md applies (regression first; refactor-trigger scan: rule on the
entry the finding names and record the decision).

- First count: how many reads in stdlib, examples, lang/tests and the four downstream repos are by-value reads of a
  non-Copy field from an owned subject (method, how counted). Record before changing anything.
- Fix in the checker (HField): such a read is rejected with a diagnostic pointing to `&h.f`, `move` of the whole
  value, or `mem.replace`. Lowering must no longer deep-copy there (Checker/Lowering Rule 1).
- Migrate in-tree callers to a borrow or `mem.replace` (no semantic masking: each migration is the correct form,
  not a workaround). List downstream sites for the owner.
- Tests: negatives (plain fn, boxed and immediate lambda, nested field), positives (borrowed read, Copy field,
  `mem.replace`), one compile-and-run.
- Version: compiler minor in the 0.40.0 soundness batch (see the batch note in the other briefs), ABI 23 unless a
  boundary changes; history entry with migration. Gate + named test files only; list sanitizer commands.
