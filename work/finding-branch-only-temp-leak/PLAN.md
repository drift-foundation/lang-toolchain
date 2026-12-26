# Plan (proposed, not started)

1. Regression first: memcheck carriers for the three programs.
2. Give a branch-only temporary a drop at the end of its branch, or a drop flag (the creation-site cleanup design of `work/finding-site3-creation-site-cleanup/` has the owner-slot model for path-dependent locals; check whether its slices cover these temporaries before fixing separately).
