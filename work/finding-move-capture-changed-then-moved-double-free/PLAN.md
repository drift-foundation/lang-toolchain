# Plan

One storage and one owner. The prologue of an immediate lambda moves a by-value capture out of the slot into the body local (`MoveFromRef`), registers the local for the release at scope exit like a local of a named function, and takes the slot out of
`_lambda_capture_slots`. Boxed lambdas keep the slot.

Order: the captures go to the front of the lambda's function scope, before the parameters, so scope exit destroys them after the body's locals and the parameters, the last one of the capture list first
(`finding-site3-creation-site-cleanup/DESIGN.md` 3.3, `DECISIONS.md` Q1). `drop_flags.py` sets the flag of a conditionally moved local at a `MoveFromRef` too, not only at a `StoreLocal`.
