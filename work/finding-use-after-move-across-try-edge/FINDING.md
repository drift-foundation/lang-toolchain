# Finding: a value moved inside `try` can be used in the `catch` block

LANGUAGE_BUG (borrow checker accepts a use after move; the program aborts), open. Met while probing by-value reads of Copy values (`work/finding-copy-aggregate-branch-value-double-free/DIAGNOSIS.md` section 7); not caused by that defect and not fixed with it.

**Observed** (0.40.0, the candidate of the bare-read fix; the same on its source commit f45bc04a).

| Program | Result |
|---|---|
| `try_edge_call.drift`: `try { val n = take(move p); f(true); } catch { return p.s.byte_length(); }` | compiles; aborts with `[drift:contract] String tombstone observed (byte access)` |
| `try_edge_throw.drift`: `val e = NoteErr(...); try { throw e; } catch { return e.note.byte_length() - 6; }`, `NoteErr` not Copy | compiles; the same abort |

Reproduce (any file below): `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib --allow-unsafe <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Expected.** `use after move of 'p'` / `'e'` in the catch block (spec 4.1: after a move the source is invalid). The same
read placed after the `try` statement is rejected.

**Inferred.** The borrow checker's flow state at the entry of a catch block does not include the moves made in the
`try` body before the throwing point: the edge from the body to the handler carries the state from before the `try`.

**Note.** After the bare-read fix a `throw e` of a *Copy* error duplicates `e` (spec 4.1), so `e` is validly usable in
the catch block; this finding is about values that are not Copy.
