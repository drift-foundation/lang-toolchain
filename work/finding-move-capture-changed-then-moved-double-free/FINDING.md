# Finding: a move-captured value that an immediate lambda changes and then moves is freed twice, and one that it keeps is never freed

LANGUAGE_BUG (memory error in an accepted program). Reported by the review of `work/finding-nested-lambda-use-not-captured`; it does not need a nested lambda. Repro: `repro.drift` next to this file.

- **Observed** on 23f45471: `(| | nothrow => { ys.push(3); return eat_all(move ys); })()` compiles and aborts, invalid free under Valgrind. The same with `captures(move ys)`. The boxed form and the same statements outside a lambda are clean.
- **Confirmed:** the prologue of an immediate lambda (`HIRToMIR._emit_lambda_capture_prologue`) loads a by-value capture into a local named after it, but the slot stayed in `_lambda_capture_slots`:
  reads and in-place changes went to the slot of the environment, `move x` and `x = ..` to the local. A `push` that grows the array frees the block that the local still names. For a boxed lambda the slot is the only storage.
- **Observed** on 23f45471, same prologue: a capture by move that the body does not move out leaks (`(| | captures(move ys) nothrow => ys.len)()`, or a move on one path only); so does a `String` captured by `copy`.
- **Confirmed:** the local of a MOVE or SHARE capture was not registered for the release at scope exit, and storing a `String` loaded from the slot counted as a second owner.
- **Refactor trigger: matches** "Creation-site lifetime registration for all site-3-only owned locals" in `doc/refactor_triggers.md`: a leak and a double drop of its class 3, the MOVE/SHARE capture locals of an immediate lambda. The owner's ruling on it is in `PROGRESS.md`.
