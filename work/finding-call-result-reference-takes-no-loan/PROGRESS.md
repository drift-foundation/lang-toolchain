# Progress

Promoted from `work/finding-array-mutator-element-borrow/findings/`. **Status: open; research done, no fix started.**

- `DIAGNOSIS.md`: every repro re-run on main (5353365a) and on the 0.38.0 source, the cause, what a prototype rejects.
- `PLAN.md`: four decisions for the owner, then the fix. Waiting for those decisions.
- `repros/`: the probe programs and their runner, the corpus check, the prototype patch. They are for this folder only.

The text of `FINDING.md` is as filed on 860e6b9e. Since then `core.callback0(| | captures(copy r) ..)` over `val r = &xs[0]` was fixed (commit 03d482a4).
Its list and `HashMapItemRef` cases, only compiled then, were run now: both read freed memory.
