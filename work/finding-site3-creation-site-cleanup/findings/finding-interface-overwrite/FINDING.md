# Finding: assigning to a local of a callback type never drops the old callback

Parent: `work/finding-site3-creation-site-cleanup`. Found 2026-12-25 while testing assignments to captures for the third review of the
parent. LANGUAGE_BUG, stage 2 (overwrite cleanup). It concerns ordinary locals, so it should be promoted to a top-level finding.

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Header as in the parent's `REPROS.md`. The program prints `set` and `drop cb_two`; `drop cb_one` never appears, and it ends at net 4
against a baseline of 2.

```drift
fn go() nothrow -> Int { val p = mk("cb_" + "one"); val q = mk("cb_" + "two"); var z: core.Callback0<Int> = core.callback0(| | captures(move p) => { return p.name.byte_length(); }); val z2: core.Callback0<Int> = core.callback0(| | captures(move q) => { return q.name.byte_length(); }); z = move z2; console.print("set\n"); return z.call(); }
pub fn main() nothrow -> Int { return go() - 6; }
```

The same assignment to a MOVE capture of an immediate lambda behaves alike once the parent's design is applied.

## Confirmed (code path)

`DropClassifier.type_needs_drop` (`destructible_authority.py:87-139`) has cases for String, Error, Array, struct and variant, and none
for an interface type, so it answers "no drop". The local is in neither set of `classify_destructible_locals`, and
`destructible_planner.py` plans nothing for the store. The scope-exit hook uses `compute_drop_policy`, which does know interfaces; so
the last value is dropped. Spec 16.1.1 asks for the old value too.

## Relation to the parent

The same missing case is why the site-3 sweep never dropped a captured callback (parent `DESIGN.md` 1.1, third blind spot). The parent
does not need this fix: its planner check asks the same `type_needs_drop`, so it stays silent on interface types until this is closed.
