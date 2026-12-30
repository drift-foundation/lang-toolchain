# Plan

Proposed, not implemented.

The interface call has to be left to the program that knows all implementations, as the analysis already does
for a callable that comes in through a parameter (`K` / `KR` / `KX` edges, resolved by the caller).

1. Regression first, driver level, with a real package (helpers in `lang/tests/driver/pkg_test_helpers.py`):
   build `lib` of `FINDING.md` as a package; the consumer with `Keeper` must be rejected, the consumer with an
   implementation that keeps nothing must compile and run. Same pair for the second shape. Confirm both
   rejected programs compile on the current tree first.
2. Summary form: for a call of an interface method on a value that is, or is reachable from, a parameter,
   record the call instead of applying the implementations found at that moment: interface (module, name),
   method, the receiver atom and the argument atoms per position (a local of the callee as `LOC`), and a
   result atom for what the call gives. A function whose body is in the compilation keeps being analysed
   with the implementations of that compilation; the recorded call is what a *package* exports.
3. Consumer: when applying a summary that carries such a call, resolve it with `dispatch_targets` of the
   consumer's program and apply the union of those summaries to the instantiated atoms, as `_apply_summary`
   does for `K` edges. `LOC` arguments become the dead local, so a store of it into the receiver is reported
   at the consumer's call (`cannot store a reference to a local of the called function ..`).
4. The module payload changes again (`origin_summaries` entries gain the recorded calls): decide together with
   the open payload-version question of the parent Job.

Affected files: `lang/driftc/stage1/ref_origins.py`, `lang/tests/driver/test_ref_containing_escape.py` (or a
new package test file), `doc/history.md`. User-visible (a program that compiled is rejected): minor version
bump.
