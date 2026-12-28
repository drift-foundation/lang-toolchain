# Plan (proposed, not started)

1. Regression first: `repro.drift` compiles and returns 0.
2. Infer an arm's result with `_infer_block_result` (added for `unsafe` and `catch`), and let the arm's binders hide outer
   names as well.
