# Progress

**Partly resolved in 0.41.0; open.**

- First hole (`repro.drift`: a value moved while a local callback borrows it): closed together with `work/finding-local-callback-borrow-not-tracked`, see its `PROGRESS.md`. The proposal in `FINDING.md` was followed, with `&mut` captures.
- Second hole (`repro_method.drift`: a method that returns the callback it is given, called with `captures(&d)`): open, not started.
- `core.callback3` to `callback6` and the internal error for an assigned lambda (`f = | | captures(&d) => ..`): open, not started. The loans that the first one waited for exist now.
