# Job brief: design for creation-site cleanup of the site-3-only locals (design only, no code)

Read `FINDING.md` and the registry entry it names. Write the design as `DESIGN.md` in this folder and your log in
`PROGRESS.md` (implementer-owned). No source, test or doc change outside this folder.

## Deliverable: `DESIGN.md`

1. **Current state, measured on the source commit.** Where the relocated site-3 sweep lives now and how it decides
   what to drop; every site that leaves a class-1/2/3 local unregistered; a fresh count of site-3 drops per class over
   the ownership corpus (say how you counted). Anything the registry says that is no longer true.
2. **The target model.** For each class, the creation-site drop authority (`_register_drop_local` /
   `_materialize_owned_temp` or a new one), how it reaches `_emit_scope_cleanup_hook` → `cleanup_authoring`, and what
   replaces the inline binder fall-through/rethrow cleanup and the single-candidate throw hook. The immediate vs
   callback lambda distinction (callback captures are owned by the heap env + cb drop thunk; immediate ones are not).
3. **Proof obligations.** `MoveOut`-before-transfer on every propagation edge so `verdict_at` returns skip /
   `MUST_NOT_DROP` on moved-out paths; destruction-order equivalence against today's order (or the owner-visible
   change, stated); how each historical bug in the cluster (FINDING.md) stays fixed.
4. **Test plan.** The memcheck and ASAN matrix across catch / rethrow / `_` binders / immediate-lambda MOVE/SHARE
   shapes (normal exit, throwing exit, move-return), with fixture names and which existing regressions cover what.
   Corpus check: the ownership-corpus diff expected (drops move from Return to their CleanupHook).
5. **Slices.** An ordered implementation plan in Jobs of reviewable size, each with its version ruling (internal
   lowering only → patch bump allowed only if proven user-neutral; otherwise minor) and its acceptance criteria;
   the last slice deletes the site-3 sweep.
6. **Risks and open questions** for the owner, labelled Observed / Confirmed / Inferred / Proposed / Open
   (AGENTS.md).

## How to investigate

- Read the code; you may compile small programs with driftc from the checkout and inspect MIR/IR, under `$TMPDIR`
  (`DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"`).
- You may run single named test files and the ownership-corpus tooling to measure. No full suite, no sanitizer or
  valgrind lanes (list the commands the owner should run instead).

## Rules

AGENTS.md applies. No spec change. No version bump (design only).
