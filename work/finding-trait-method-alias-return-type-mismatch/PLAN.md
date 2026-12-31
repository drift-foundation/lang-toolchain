# Plan (proposed, not started)

1. Regression first: `repro.drift` compiles and exits 42; the same with an aliased type in a parameter.
2. Find where the trait's return type is resolved for the comparison (`type_checker.py`, the code that reports
   `E_TRAIT_METHOD_RETURN_MISMATCH`) and resolve it in the trait's module, aliases included.
3. A real mismatch stays rejected.
