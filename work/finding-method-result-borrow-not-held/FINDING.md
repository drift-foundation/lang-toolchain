# Finding: the borrow in the result of a method does not hold its receiver

LANGUAGE_BUG (invalid program accepted), open. Found on 45b43eb4 while fixing the leading-dot receiver temporary; not caused
by it and not needed to close it: the programs below have no leading dot.

**Observed** (`repro.drift`, compiled with `--dev`, compiles without an error):
- `val r = b.text(); b = make("2"); console.println(f"{*r}");` with `text(self: &B) -> &String` prints the string of the
  new value of `b`.
- `val q = p.text(); val z = move p; ... *q` aborts with `[drift:contract] String tombstone observed (concat)`.
- Also accepted (compiled, not run): the receiver is an element `bs[at(0)]`, followed by `bs.push(..)`, `bs[0] = ..`,
  `bs = ..` or `move bs`, with the result used after it; each with a number and with a leading dot as the argument.

**Expected** (spec §1.3): rejected, `b` is borrowed while `r` is used.

**Inferred**: `borrow_checker_pass.py` drops the loan of the auto-borrowed receiver when the call ends, although the result
carries it.

**Open**: free functions, `&mut` receivers, results that hold the reference in a struct or an `Optional`.
