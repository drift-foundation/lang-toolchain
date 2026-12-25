# Plan

1. Owner confirms the reading: `rethrow` consumes the caught error of the innermost arm.
2. Regression first: (a) and (b), the binderless form, and a `rethrow` in a loop inside the arm. A `rethrow` on one path only,
   with no later use, must still compile (parent R22-R24).
3. In the move check, treat `rethrow` as a move of the current arm's error. `catch _` and binderless arms need a stand-in for
   the name, so that a second `rethrow` is reported.

Version: minor (rejects programs that compile today).
