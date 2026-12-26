# Plan

Proposed: in `_add_throw_exits` also join the place states after each statement that may throw. This rejects a `catch` that uses a variable moved by a call that itself throws (`try { send(move msg); } catch { log(&msg); }`): decide first whether that is wanted (it is by the move rules), then enumerate the corpus. Same question for the arms of a `try` expression.
