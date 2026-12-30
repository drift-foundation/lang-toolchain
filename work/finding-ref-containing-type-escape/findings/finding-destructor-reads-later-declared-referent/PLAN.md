# Plan

Proposed, not implemented.

1. Regression first (driver test next to the store cases, compile and run for the valid twin): the program of
   `FINDING.md` is rejected with the store message; the same program without the `Destructible`
   implementation compiles and runs 42; `var r = &a; val b = ..; r = &b;` compiles and runs.
2. In `ref_origins.py`: record the order of declaration per binding (`_declare`, `_temp`), and add to the
   store rule for a local holder: referent in the same scope, declared after the holder, and the holder's type
   runs a destructor that can see the reference (`TypeTable.is_destructible` / `destructor_fns`, searched by
   value through fields, arms and elements). Same message as the scope case: the referent does not live as
   long as the holder.
3. Owner decision on the two open questions of `FINDING.md` before step 2.

Affected files: `lang/driftc/stage1/ref_origins.py`, `lang/tests/driver/test_ref_containing_escape.py`,
`doc/history.md`. User-visible (a program that compiled is rejected): minor version bump.
