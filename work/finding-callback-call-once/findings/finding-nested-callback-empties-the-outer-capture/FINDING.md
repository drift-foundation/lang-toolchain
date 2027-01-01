# Finding: a nested callback empties a value that the outer callback captured

LANGUAGE_BUG (silent wrong value), open. **Relevant to the 0.41 release gate.** Parent: `work/finding-callback-call-once/`. Found by the review of `work/finding-local-named-like-a-const-reads-the-const`; older than that work.

- **Observed** (`45b43eb4`, and after that work): `repro.drift` exits 70; 77 is expected. `val N: Int = 7` is used in a callback inside a callback, and the outer one is called twice. The second call reads 0. A `String` or an `Array` is empty then. No `move` and no `captures(...)` is written.
- **Confirmed (code path):** an implicit capture of a boxed lambda that reads its name by value is a move capture. Building the inner callback goes through `_move_from_callback_capture_slot` in `lang/driftc/stage2/hir_to_mir.py`, which stores a zero value into the environment of the outer callback.
- **Relation to the parent.** This is the shape of `called_twice` case 6 in `DESIGN.md`, without `move` in the source and for a Copy type. Under the approved rule ("a nested closure that captures it by move") the outer closure is call-once, so the repro becomes `E_CLOSURE_CALL_ONCE`. Until that Job lands, the program compiles to a wrong value.
- **Works today:** `captures(copy N)` on the inner callback.
- **Not affected any more:** a block `const`; a captured constant stays a constant.
