# Progress

State: implemented, awaiting review.

Re-verified on `53308a6b`: the three observations of `FINDING.md` hold. Also accepted there: fields and elements of a `val`, parameters, `self` by value, lambda and callback parameters, `match`, `for`, `catch` binders, and an immediate lambda with `captures(move n)`. `T[0] = 8` for a block constant array, and a callback that assigns a captured constant, crash in SSA.

**Root cause (confirmed):** the `HAssign` branch of `lang/driftc/type_checker.py` checked only references on the way to the place, never `binding_mutable`; the `HAugAssign` branch had its own copy of the rule, which did not see a reference that `r.n` goes through without a written `*`.

**Fix:** `_check_assignment_writable`, used by both branches. `stage1/ast_to_hir.py`: the renaming of match binders dropped the location of `=`.

**Correction after review:** the seeding of the parameters marked `self: &mut T` as mutable whatever its declaration, so `self = &mut *o` rebound it. The mark is gone; a borrow through `self` was already allowed by its type, as for every other `&mut` parameter.

**Kept:** `r = v` for `r: &mut T` and a `v` of type `T` writes the referent, whatever declares `r`. The specification does not describe this form; in-tree programs use it (`callable_fn_ptr_throwing_field_nothrow_via_refmut`, `test_throwing_fn_struct_field_storage.py`).

**Does in-tree code rely on the defect?** A text scan of every tracked `.drift`, `.py` and `.md` file found two fixtures, `string_array_store_len` and `string_array_store_read` (`val xs; xs[1] = ..`). Spec §12.2 forbids that, so they declare `var` now. Nothing in `stdlib`.

**Refactor triggers:** `doc/refactor_triggers.md` scanned; no entry matches.

**Found and not fixed** (own folders): `finding-assignment-to-a-captured-var-in-a-callback-is-lost`, `finding-assignment-of-a-wrong-type-is-not-reported`.
