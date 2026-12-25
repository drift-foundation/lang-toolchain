# Plan

1. Regression first: free function, method, constructor field, array literal, immediate lambda and callback call; the error
   leaving the function and caught around the call.
2. Proposed: when a later argument can throw, keep each owned argument in an owner slot in an owner-only scope, as parent
   `DESIGN.md` 2.3 does for the immediate env, and `MoveOut` all of them right before the call.
3. Check the cost: only calls with an owned argument before a throwing one should change.

Version: minor (destructors run that did not run before).
