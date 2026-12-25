# Finding: a value that is moved on some paths only is destroyed before its scope ends on the others

Found under `work/finding-site3-creation-site-cleanup` ("the parent" below), in its fifth review, 2026-12-25; promoted to a top-level
finding the same day, because it concerns ordinary locals and is scheduled on its own. LANGUAGE_BUG, stage 2
(`cleanup_authoring`). **It must be closed before parent slice 3 and before `finding-conditional-discard-no-flag`**: both send more values the same way.

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Header as in the parent's `REPROS.md`; this is R75 there. `go(false)` prints `drop loc_z`, then `end`. Spec 4.12: locals are
destroyed "in reverse declaration order when a block closes". A local that is a lock or a lease would be released before the code it
protects.

```drift
fn eat(d: D) nothrow -> Void { console.print("eat\n"); return; }
fn go(k: Bool) nothrow -> Int { val z = mk("loc_" + "z"); if k { eat(move z); } console.print("end\n"); return 1; }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

- In a loop body (R83) and with two locals of which each branch moves one (R82): the same.
- With a second droppable local in the scope that is live, or moved for certain, the order is right: the drop then stays at the end
  of the scope. So the time of one value's `destroy` depends on an unrelated one.
- With `core.drop_value(move z)` in place of the call the order is right too, by accident: the value has no flag and the site-3
  sweep drops it (R76, R77).

## Confirmed (code path)

- If every candidate of a `CleanupHook` is path-dependent and flagged, `cleanup_authoring.py:416-440` calls
  `_try_per_arm_elaboration` (`:622-769`). It puts the drops at the end of each predecessor block, or in a new block on the edge,
  and leaves nothing at the hook.
- It never looks at the instructions between the start of the hook's block and the hook. The statements after the `if` are there.
- The module comment says that this is equivalent to scope exit because "the merge is a no-op CFG join" (`:103-107`). That is true
  only if the hook is the first instruction of the block.

## Relation to the parent

In the parent's fifth prototype R76, R77 and R81, which run right today, destroyed the value too early. With this fix they stay
right (sixth prototype, **Observed**).
