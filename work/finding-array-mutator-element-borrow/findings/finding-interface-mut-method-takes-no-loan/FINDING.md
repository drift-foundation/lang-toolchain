# Finding: A `&mut self` interface method takes no loan of its receiver

LANGUAGE_BUG. Found while working on `work/finding-array-mutator-element-borrow` (its parent). Observed on 860e6b9e; the parent's change does not affect it. Repro: `repro.drift` next to this file.

- **Observed:** `val r = &c; val k = c.bump(); return peek(r) + k;` compiles for an owned interface value `c` and `bump(self: &mut Self)`.
- **Confirmed:** interface calls have no method resolution and their CallInfo leaves the receiver out, so
  `borrow_checker_pass.py::_method_call_param_layout` returns no receiver mode and the receiver is visited as a read.
- **Not observed:** a memory error; the receiver's storage does not move. It breaks the exclusivity rule of spec 1.3.
