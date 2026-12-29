# Plan (proposed)

1. Regression first: the rows of `FINDING.md` as driver negatives; `copy r` with `r: &String`, `&ConstArc<T>` and a Copy struct stay accepted.
2. `HCopy`: check the type that is duplicated (`duplicate_ty`), not the type of the operand.
3. `match` on `*r` or on a field read through a reference: owner decision between rejecting it and matching by reference.
4. Migration count over `stdlib/`, `examples/` and the e2e corpus before choosing the version bump.
