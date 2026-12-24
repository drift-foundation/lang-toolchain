# Finding: a by-value read of a non-Copy field of an owned value deep-copies it

LANGUAGE_BUG. Job 00K item 1c (`work/finding-open-bug-recheck/PROGRESS.md`), not specific to captures. Observed on 7e5ac403.

- `work/finding-open-bug-recheck/repros/1-boxed-callback-captures/c_double_destroy_local.drift` (`val a = h.res`, `Res` has a destructor):
  one Res constructed, `destroy` runs twice. `c_double_destroy_in_boxed`: same in a boxed callback.
  `c_noncopy_field_in_boxed` (`Array<String>` field): silently deep-copied. Control `c_control_whole_local`
  (`val a = h`) is rejected correctly.
- Expected (§1.3, §4.1, §4.13.1: use `mem.replace`): rejected at the field read.
- Confirmed: `type_checker.py` HField branch calls `_require_copy_value` only when the read goes through a
  reference; an owned subject is checked only for interface content (`E_IFACE_FIELD_COPY`). The borrow checker then
  marks the subject moved while lowering copies it and still destroys the subject.
- Refactor trigger to rule on: "Carry implicit-move classification structurally" (SECOND implicit-consume position).
