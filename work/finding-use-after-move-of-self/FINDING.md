# Finding: use after move of `self` compiles

LANGUAGE_BUG (use after move accepted from safe code), open. Met while fixing `work/finding-local-callback-borrow-not-tracked`; independent of it, and the same on its source commit 8d8a4761 (observed there with a boxed lambda that took a `&mut self`; `repro.drift` was run on that Job's tree, which does not touch the code named below).

- **Observed:** `repro.drift` (`val a = eat(move self); return a * 10 + self.s.byte_length();` in a method that takes `self` by value) compiles and aborts, exit 134: `[drift:contract] String tombstone observed (byte access)`. With a parameter of any other name it is `use after move`.
- **Observed:** `val cb = core.callback0(| | nothrow => { inc(self); return 5; }); cb.call(); return self.n;` in a `&mut self` method, with `fn inc(h: &mut H)`: the lambda takes `self` by move, and the later `self.n` reads through an emptied reference. Compiles and aborts (`malformed String handle`). In a free function with `h: &mut H` it is `use after move of 'h'`.
- **Observed** (check only): a write through a `&mut self` that a boxed lambda took (`self.n = 3` after `run(| | => peek(self))`) stays accepted for the same reason. For any other name it is `use after move` since 0.41.0.
- **Confirmed (code path):** `lang/driftc/borrow_checker_pass.py::_state_for` returns `VALID` for every place whose base is named `self`, before it looks at the recorded state.
- **Proposed:** drop that exemption. Open: which callers rely on it (`check_block` starts parameters as `VALID`; lambda bodies and `self` bindings without a recorded state are to be checked), and how much in-tree code then fails.
