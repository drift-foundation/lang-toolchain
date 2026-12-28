# Progress

2026-12-27: filed by the implementer of slice 1 with one repro, seen on the source commit and on the slice-1 candidate. No code written.
Independent of the parent's slices; it can be promoted to a top-level finding.

2026-12-28: **closed, resolved on main 0.41.0** by "An immediate lambda reads a captured `Bool` or a captured field through its reference"
(e2e fixture `immediate_lambda_borrowed_condition_and_field`). The repro of `FINDING.md` compiles and runs on the merged slice 1: result 1, the
argument destroyed once.
