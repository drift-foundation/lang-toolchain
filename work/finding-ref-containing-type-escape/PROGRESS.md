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
