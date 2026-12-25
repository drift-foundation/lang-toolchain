# Finding: a local named `__x` that is moved on only some paths is never dropped on the others

Parent: `work/finding-site3-creation-site-cleanup`. Found 2026-12-25 while testing `__` names for the second review of the parent.
LANGUAGE_BUG, stage 2 (drop flags and destructible planning). It concerns ordinary locals, so it should be promoted to a top-level
finding.

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Header as in the parent's `REPROS.md`. `drop loc_z` is printed for `go(true)` and never for `go(false)`; net 3 against a baseline
of 2. With the local called `z` both calls print it.

```drift
fn eat(d: D) nothrow -> Int { return d.name.byte_length(); }
fn go(k: Bool) nothrow -> Int { val __z = mk("loc_" + "z"); var r = 0; if k { r = eat(move __z); } return r; }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 5; }
```

## Confirmed (code path)

- The local is registered and its hook lists it. `drop_flags.py:122` gives no flag to a `__` name unless it is
  `__match_binder_*`, so `cleanup_authoring` meets a path-dependent candidate without a flag and skips it silently.
- The sweep does not help: `destructible_authority.py:223` excludes `__` names too.
- `parser/grammar.lark:4` says double underscore is reserved for the compiler, but the rule at `:7` rejects only names that **end**
  in `__`. The language specification has no rule about `__` names.

## Relation to the parent

The parent gives catch binders and immediate captures their flag by role (`MirFunc.owner_slots`), whatever their name is. It does not
touch ordinary locals, and it does not need this fix.
