# Plan

Do this after parent slice 2, which adds the catch-arm scope.

1. Regression first: a driver compile-and-run test with the two shapes in `FINDING.md` and a loop shape (borrow inside
   `while`, then after it). All must fail on the base with exit 134.
2. When opening a catch arm, scan the arm body for a borrow of a field of this binder. If there is one, call
   `_get_or_materialize_typed_catch_storage` right after the binder store. Replace its call of `_register_drop_local` (`:6779`),
   which skips an owner-only scope: append the view to the arm scope directly and add it to `owner_slots`, as `open_catch_arm` does
   with the error. Binder identity comes from the arm (parent slice 1), not from a name match.
3. Delete the lazy call at the borrow sites, or turn it into an assertion that the view exists.
4. Keep `test_typed_catch_binder_field_borrow.py` (V1–V6) green, including the mixed-schema rejection.
5. A stage-2 pin: the arm-end hook lists the view and the error, in both `try` forms, and no hook of the scope around the `try`
   lists the view. Memcheck: `val r = try fa(3) catch A(e) { use1(e.tag) } catch { 0 };`, which leaks today.

Version: minor (programs that aborted now run).
