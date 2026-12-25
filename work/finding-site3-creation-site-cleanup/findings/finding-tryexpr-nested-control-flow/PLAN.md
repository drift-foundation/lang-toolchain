# Plan

1. Owner decision on the two points under "Open" in `FINDING.md`. No spec edit without approval.
2. Regression first: a driver test that expects `E-TRYEXPR-CONTROLFLOW` for the three programs and for the same statements
   inside `match`, a loop and a nested `try`. It must fail on the base.
3. Make the check recursive. Do not go into lambda bodies: their `return` belongs to the lambda.
4. Search stdlib, tests and examples for expression-form arms that would now be rejected, and list them.

Version: minor (rejects programs that compile today).
