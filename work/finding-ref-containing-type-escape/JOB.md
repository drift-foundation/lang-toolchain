# Job brief: one transitive "type contains a reference" test for every escape check

Read `FINDING.md`. Log in `PROGRESS.md`. AGENTS.md applies (regression first; Boundary Contract Guardrails).

- One central predicate: a type contains a reference if it is `&T`/`&mut T` or any field, variant payload, type
  argument or captured value contains one (with recursion guards). Use it in `lambda_validate.py` capture escapes
  and in the return and store escape checks; delete the shallow copies.
- Tests: N1 shapes (variant, Optional, struct, nested generic) rejected on return and on store into a longer-lived
  place; 1b capture shape rejected; positives (reference used within scope; owned values) accepted; compile-and-run.
- Enumerate newly rejected in-tree and downstream code.
- Version: compiler minor in the 0.40.0 soundness batch, ABI 23; history entry. Gate + named test files only.
