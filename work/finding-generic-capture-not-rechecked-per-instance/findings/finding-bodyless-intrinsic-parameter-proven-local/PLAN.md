# Plan

Not started. Proposed order:

1. Unit test for `analyze_non_retaining_params`: a callable parameter of an `@intrinsic` with an empty body, with and
   without a THREAD annotation, must not become LOCAL; an ordinary function with an unused callback stays LOCAL.
2. Skip functions without a body in the analysis; keep explicit THREAD and STATIC.
3. Driver test: the program in `FINDING.md`, stdlib from source and as a package.
