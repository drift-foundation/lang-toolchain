# Plan

1. Regression first: add `lambda_param_used` to the fixture `catch_binder_shadows_owned_param` (statement and expression form, immediate
   lambda and callback), or a fixture of its own. It must fail on the base with the diagnostic in `FINDING.md`.
2. Answer the two points under "Inferred" and "Open" in `FINDING.md` on the current tree before changing code.
3. Fix in capture discovery: a catch binder is a binding of the lambda, known by the id on its arm. Remove the name-keyed suppression if
   nothing else needs it.
4. Run the lambda capture tests that name the 0.31.39 fix ("Bug Q2", an explicit capture list around `catch X(e)`).

Version: minor (a program that is rejected today compiles). ABI unchanged.
