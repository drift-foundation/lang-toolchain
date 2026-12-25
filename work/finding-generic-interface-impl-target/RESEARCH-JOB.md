# Research brief: diagnose this finding ahead of its implementation Job (no fix)

Read `FINDING.md` (and `JOB.md` if present: it is the later implementation brief). Write `DIAGNOSIS.md` in this
folder and log in `PROGRESS.md`. Change nothing else. The implementation Job starts later from a newer main and
revalidates everything here, so state the source commit and keep facts checkable.

## DIAGNOSIS.md must contain

1. **Reproduction** of every observed case in FINDING.md on the source commit, with exact commands and output.
   Mark cases that no longer reproduce. Add the smallest repro you can.
2. **Code paths**, Confirmed from code: producer and consumer of the defect, with file, function and line numbers.
3. **Root cause**, with evidence. Keep hypotheses separate from facts.
4. **Every affected position or variant** you can find with small programs, as a table: shape → observed result.
5. **Refactor trigger**: scan `doc/refactor_triggers.md`; say whether an entry fires and what that would mean.
6. **Proposed patch shape**: where the fix belongs (one central place if possible), which files, what must not
   change, risks and interactions with other open 0.40/0.41 work.
7. **Regression plan**: the positive, negative and compile-and-run tests the implementation should add, plus
   memcheck/ASAN commands where memory is involved, and an estimate of in-tree code the change will reject.

Label claims Observed / Confirmed / Inferred / Proposed / Open. Run the gate and the small programs you need, nothing
wider.
