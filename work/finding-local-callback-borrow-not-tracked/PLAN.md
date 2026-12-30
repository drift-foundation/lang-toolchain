# Plan (proposed, not started)

1. Regression first: `repro.drift` and the form that creates `cb` after the move are rejected; a callback whose last call is before the move stays accepted.
2. The binding of a local callback holds the loans of its lambda's borrow captures for as long as it is used, as a reference binding holds its loan. Taking the loan also reports a captured value that is already moved.
3. Count the in-tree programs that this rejects before choosing between a loan and rejecting implicit borrows in stored callbacks (spec 22.2.3).
