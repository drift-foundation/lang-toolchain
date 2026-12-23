# Finding: three classes of owned local are dropped only by the Return-boundary sweep ("site-3")

Source: `doc/refactor_triggers.md`, entry "Creation-site lifetime registration for all site-3-only owned locals"
(read it in full; it is the authoritative description). Owner decision 2026-12-23: fire it now, design first, as
preparation for self-hosting (`work/selfhost-driftc/PLAN.md` Phase 3 would otherwise port the sweep into Drift and
then delete it).

## Recorded facts (from the registry entry, 2026-07-20; revalidate)

- The string_arc endgame (0.33.86–0.33.87) relocated the structural site-3 sweep behind the coordinated late-cleanup
  phase (Option A). Measured then over the 924-fixture corpus: 1,088 site-3 drops.
- Three lifetime classes still rely on it:
  1. named error binders (`catch e`): deliberately unregistered (`# materialize-audit: allow consumed`), inline drops
     on only some exit edges plus a single-candidate rethrow hook;
  2. anonymous `catch _` binders: `_canonical_local(None, "_")` → `__discard*` slots, also unregistered;
  3. immediate-lambda MOVE/SHARE capture locals: the body local loaded from the env field skips
     `_register_drop_local` (registry cites `hir_to_mir.py:5768-5777`; line numbers have moved), and the stack
     immediate env has no drop thunk, so site-3's Return drop is the live release authority. One struct member
     measured: `closures_share_capture_arc_generic::__lambda_main_0_0::app` (`Arc`).
- Registering catch binders alone does not let site-3 go: class 3 remains.
- Why it was deferred: catch/unwind ownership in HIR→MIR is this compiler's densest bug cluster (throw-unwind
  Destructible drop; typed-catch binder into ctor field double-free; match-arm `move` binder zeroed variant;
  VT-capture atexit UAF; cb_drop phantom destroy of moved-out captures).
