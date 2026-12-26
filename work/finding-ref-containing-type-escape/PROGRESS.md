# Progress

**2026-12-25, research Job: `DIAGNOSIS.md` written; no code changed.** Source commit `9f5ba89a` (0.40.0, ABI 23).

- All cases in `FINDING.md` still reproduce. LANGUAGE_BUG: yes. Commands and results: `DIAGNOSIS.md` section 1.
- 88 probe programs (four only on request) map the affected shapes; programs and runner are in the appendix of
  `DIAGNOSIS.md`. The class is wider than filed: plain `&T` can escape as well, through a return the check does not visit,
  a re-assignment, a method argument, or a store into an outer variable.
- `JOB.md` needs a decision before it starts: its single step, one transitive type predicate, fixes 1b but not N1. N1 also
  needs an origin analysis that fails closed, and a store rule that does not exist today (sections 3 and 6).
- Refactor trigger "Consolidate borrow-checker walkers": fires for the return/store part, not for 1b (section 5).
- Questions for the owner: `DIAGNOSIS.md` section 6, Q1 to Q4, and the scope question in section 5.
- Five adjacent defects were met and not fixed: section 4, A1 to A5. Each needs its own finding; A1 (references inside
  aggregates take no loan) is the serious one.

Estimates come from a scratch prototype and two scratch copies of the source commit with one test changed. They were built
under `$TMPDIR` from `git archive HEAD`, never in the checkout, and only the prototype source is kept, as a handoff
attachment. The implementation Job must revalidate everything on its own base.

## Verification

- `sh tools/baton/verify.sh`: 57 collected, 57 passed, none skipped (67 s, 8 workers); log in the handoff.
- Not run: the full suite, sanitizer and memcheck lanes, and the existing tests named in section 7.

**2026-12-26, implementation Job, 1b only (owner ruling 2026-12-25, option A on Q1): awaiting review.** Source commit
`81ce1225` (0.40.0, ABI 23). N1 (returned or stored values) is not touched; Q2 and Q4 are postponed; p16 stays rejected.

- Revalidated on `81ce1225`: c03, c05, c06, c07, c09 and `b_escape_via_variant_ref` still compiled; c01, c02, c04, c10
  were rejected; p05 ran 42. The line numbers in `DIAGNOSIS.md` section 2 had moved (00P); the code paths had not.
- Regression first: the new negatives failed on the source commit (11 driver cases, 5 borrow-checker cases, the e2e
  case), then the fix.
- P1: `TypeTable.contains_ref` with the three-valued `ContainsRef`, in `core/types_core.py`. `_contains_kind` had no
  caller and is removed.
- P2: used in `stage1/lambda_validate.py::_unsafe_boxed_capture` (its `_is_ref_valued_type` is removed) and in the
  borrow checker's capture test (`_capture_holds_reference`, behind `_has_ref_valued_move_or_copy_capture`).
  `_is_optional_ref_type` and `_is_ref_binding_id` stay: the loan tracking uses them. The return and store checks in
  `type_checker.py` and `_lambda_captures_borrowed_aggregate` are unchanged.
- UNKNOWN (interface value, type variable) is not rejected by the capture checks. c08 stays accepted.
- Refactor trigger scan (`doc/refactor_triggers.md`, all entries): none fires. "Consolidate borrow-checker walkers"
  asks for a new escape rule, taint propagation or a liveness walker; this is the existing capture rule with a
  corrected type test, and no walker is added or changed.
- Contrary to `DIAGNOSIS.md` section 6 P1 ("replace all four tests"): only the two capture tests are replaced, as the
  Job objective says; section 3 of the diagnosis shows why the return tests cannot simply take the predicate.
- New finding filed: `work/finding-generic-capture-not-rechecked-per-instance` (a generic function's escaping
  callback capturing `T`; also affects a plain `&T`; predates this Job).
- In-tree code newly rejected: none found; the comparison and its limits are in the handoff.
