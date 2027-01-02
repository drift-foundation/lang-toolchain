# Finding: a reference that a callee stores through an argument does not hold what it borrows

LANGUAGE_BUG (use after free in safe code), open. Found on 5353365a while fixing "the borrow in the result of a method does
not hold its receiver"; that fix covers what a call returns, not what it stores. Not caused by it: accepted before as well.

**Observed** (`repro.drift` compiles without an error and aborts with `[drift:contract] String tombstone observed (concat)`):
- `rs.push(b.text()); val z = move b; .. *rs[1] ..` with `rs: Array<&String>`.
- `log.note(b.text()); val z = move b; .. *log.last ..` with `fn note(self: &mut Log, s: &String) { self.last = s; }`.
- `val p = &mut log; p.last = b.text(); val z = move b; .. *log.last ..`: no call, a store through a local reference.

Rejected already: the same with `log.last = b.text();` (a store into a part of the variable itself).

**Expected** (spec §1.3): `move b` is rejected, `b` is borrowed while `rs` or `log` is used.

**Confirmed (code path).** `borrow_checker_pass.py` gives a binding loans when it is bound or assigned (`_bind_loans`).
Nothing adds loans to the binding behind an argument of a call, nor to the one that a dereferenced reference points at.

**Proposed.** The origin analysis knows the store: `OriginSummary.stores` has the pairs (target, source). `_note_sources` in
`stage1/ref_origins.py` could record them next to `CallSource`, and the borrow checker bind the loans of the source operand
(`_operand_loans`) to the base binding of the target. For a target reached through a reference, the loans of that reference
name the places behind it, and so the binding to extend.

**Open.** A summary judged by the parameter types alone says that any `&mut` argument may receive any other argument; taken
literally that may reject valid programs.
