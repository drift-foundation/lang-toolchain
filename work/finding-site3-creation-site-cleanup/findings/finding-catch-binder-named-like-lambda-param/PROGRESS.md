# Progress

2026-12-26: filed by the implementer of slice 1 with repro and code path. No code written. Independent of the parent's slices; it can
be promoted to a top-level finding.

2026-12-28: **closed, resolved by two changes together** on main 0.41.0. The capture walk of "A use inside a `for`, a `match` or an assertion
of a lambda is captured" knows a catch binder by its name inside its arm and no longer takes it for a capture. That alone moved the failure to
lowering (`param drop disagreement`: binder and parameter shared a slot); slice 1 of the parent gives the binder its own. Both forms, also in a
`for` body and boxed, are pinned by the e2e fixture `catch_binder_in_lambda_bodies`.
