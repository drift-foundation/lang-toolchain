# Progress

State: fix and tests written, awaiting review.

- Re-verified on `53308a6b`: both observed shapes abort, and so does every other reference to a constant array (32 shapes in the test).
- The diagnosis holds. Of the two proposals the second was taken: the temporary of a lent constant array is a view that no scope releases. The specification (3.9) says that each use is a header that points at the shared global, and a duplicate would allocate on every call. Nothing can write through the reference: every `&mut` of a constant is rejected (pinned).
- Same place, fixed with it: `&T[1]` of a module constant was an internal error, and `&N[1]` of a block constant was the address of the header.
- Refactor triggers: none fires.
- Filed: `finding-block-constant-array-of-uint-fails`, `finding-index-of-a-local-inferred-from-a-constant`, `finding-exported-constant-array-of-a-package-is-rejected`; one observation added to `finding-assignment-to-an-immutable-binding-is-accepted`.
