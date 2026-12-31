# Progress

Filed 2026-12-30 with a repro. **Status: fixed in 0.41.0, awaiting review.**

- **Revalidated** on source commit 0024dfa6: all three observed shapes are accepted. A `&self` receiver has the same defect: `run(| | => peek(self))` followed by another use of `self` compiled and ended in a segmentation fault; with `h: &D` it was already rejected.
- **Fix** (`lang/driftc/borrow_checker_pass.py`): the test for the name `self` in `_state_for` is gone, and with it two others that only served it: `from_typed_fn` called any binding named `self` a parameter, and `check_block` started any binding named `self` as valid.
- **Who relied on it: nobody.** A receiver is in `TypedFn.param_bindings`, so `check_block` starts it as valid; in a lambda body a captured `self` is a `CAPTURE` binding, which starts as valid too. No state had to be added.
- **Same exemption for another name:** `_state_for` also called a binding valid when a module `const` had its name. A constant has no binding and is `GLOBAL`, so the test did nothing but hide moves of locals (`val s = ..; eat(move s); s.byte_length()` beside `const s: String` compiled and aborted). Removed in the same change. That lowering reads the constant instead of such a local is a different defect: `work/finding-local-named-like-a-const-reads-the-const`.
- **In-tree code rejected: none.** One program importing all 41 stdlib modules compiles, as do the in-tree programs that move `self` or use it in a lambda (24 found by text search; 17 compiled on their own here, the other 7 need their test's modules, flags or placeholders and were covered by running those tests; programs assembled at test run time were not searched).
- **Refactor triggers** (`doc/refactor_triggers.md`): scanned, no entry matches. No walker was added or changed, and lowering is not involved.
- **Tests:** `lang/tests/driver/test_use_after_move_of_self.py`, `lang/tests/memcheck/test_use_after_move_of_self.py` (the memcheck lane is run by the owner). No existing test was changed.
