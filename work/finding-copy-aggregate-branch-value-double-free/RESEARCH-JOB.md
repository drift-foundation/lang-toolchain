# Research brief: diagnose the Copy-aggregate double free (no fix)

Read `FINDING.md` and `repro.drift`. Write `DIAGNOSIS.md` in this folder and log in `PROGRESS.md`. Change nothing
else: the fix is a later Job that starts from your diagnosis.

## DIAGNOSIS.md must contain

1. **Reproduction** of every row of the FINDING table on the source commit (normal build, and ASAN for at least the
   repro), with the exact commands. Mark rows that no longer reproduce.
2. **Root cause**, Confirmed from code: for each failing position (ternary branch, match-arm result, discarded
   statement, `mem.replace` new value, the `h;` statement for a non-Copy local with a destructor, the second `match`
   on an `Optional<String>` local), the producer and consumer in `stage2/hir_to_mir.py` (and anywhere else), and why
   the value is taken as owned where `val` / argument / push copy it (`_copy_if_ref_alias`, `CopyValue`). Name the
   functions and line numbers. Show the MIR for the repro before and after the point it goes wrong.
3. **Every affected position**: search for other expression positions with the same shape (block results, loop
   results, `try` results, lambda returns, f-string holes, ...) and test each with a small program; table of
   position → correct / double free / leak.
4. **Refactor trigger**: `doc/refactor_triggers.md` "String ownership-authoring conformance matrix" — does this bug
   meet its trigger? Recommend minimal fix or the refactor, with the scope of each.
5. **Proposed patch shape**: where the copy (or ownership transfer) belongs, one central place if possible, and
   what must not change; risks to the 0.40 changes on main (00M, 00N).
6. **Regression plan**: the e2e and driver tests the fix Job should add (positive, negative, compile-and-run,
   memcheck/ASAN commands).

Label each claim Observed / Confirmed / Inferred / Proposed. Run the gate and the small programs you need.
