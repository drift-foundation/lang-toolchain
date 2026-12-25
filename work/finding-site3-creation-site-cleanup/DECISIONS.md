# Owner decisions on DESIGN.md (2026-12-25)

Slawomir's answers to DESIGN.md 6.2. Where a decision differs from DESIGN.md, this file wins.

## Q4: schedule

Slices 1–3, plus `work/finding-edge-drop-before-scope-end` (a child finding of this one until it was promoted), go into **0.40** as bug fixes. Order: slice 1 before slice 2; the edge-drop child before slice 3. Slices 4 and 5, and `finding-conditional-discard-no-flag`, go into **0.41**.

## Q1: destruction order among captures (CHANGED from the design)

DESIGN.md 3.3 proposed env field order (first captured, first destroyed, as callbacks do today, R21). The owner chose the opposite: **captures are destroyed in reverse order of the capture list**, last captured first. This applies to **both** immediate lambdas and callbacks, so callbacks change too.

Reason: a capture may be a lock guard or a lease. Guards must release in reverse order of acquisition, just as locals do (spec 4.12).

Today callbacks destroy captures in capture-list order (R21) and immediate lambdas by local name, through the sweep (R20). Locals are destroyed in reverse declaration order. The target is reverse capture-list order for both lambda kinds. A test that orders captures by name must use names whose alphabetical order differs from their capture order, so it can tell the two rules apart.

The owned parameters of an empty lambda body are destroyed last declared first, as DESIGN.md proposed (R50).

**Approved spec edit**, `doc/design/drift-lang-spec.md` §4.12, inserted right after the sentence "Locals are destroyed **in reverse declaration order** when a block closes.":

> A lambda's captures are destroyed in reverse order of its capture list, after its body's locals.

This approval covers only that sentence, in that place. Any other spec change still needs its own approval. Slice 3 makes the edit and changes both lambda kinds to match it.

## Q2: COPY captures

Yes. Slice 3 also covers `copy` captures. R17 shows a copy-captured String leaking on every call.

## Q3: edits to existing tests

Approved, and only these:
- **Slice 1**:
  - the `payload_version == 2` pins in `lang/tests/packages/test_package_v0_determinism.py:70` and `lang/tests/driver/test_driftc_package_v0.py:731` become 3;
  - the statement in `test_catch_binder_sibling_name_reuse.py` that the arm has no `binder_id` changes.
- **Slice 5**: the site-3 sweep pins listed in 4.4.

Behavior assertions stay as they are. Each Job lists every test edit it made in PROGRESS.md.

## Q5: the gate after slice 5

Slice 5 (0.41) adds `return_unowned_live` as an **audit-only** gate. The corpus and test lane must stay at zero, and user compiles are not affected. After one full release with zero hits in the corpus and in the downstream builds, it becomes a hard stop. That promotion is a separate Job.
