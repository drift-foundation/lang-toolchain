# Plan (proposed, not started)

1. Regression first: `repro.drift` returns 0 and prints `destroy` twice.
2. Pass `destructible_moves=False` for a match-arm result, and check the other callers that keep the default (`return`, `=`).
