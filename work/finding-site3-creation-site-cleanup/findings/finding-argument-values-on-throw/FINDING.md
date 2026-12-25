# Finding: an owned argument is never destroyed when a later argument throws

Parent: `work/finding-site3-creation-site-cleanup`. Found 2026-12-24 while testing argument errors for the parent's immediate
env. LANGUAGE_BUG, stage 2 (HIR→MIR). It concerns every call, so it should be promoted to a top-level finding.

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Header as in the parent's `REPROS.md`. `drop argx` is never printed, and one String leaks (net 3 against a baseline of 2).

```drift
fn take(d: D, n: Int) nothrow -> Int { return d.name.byte_length() + n; }
fn go(n: Int) -> Int { return take(mk("arg" + "x"), fa(n)); }
pub fn main() nothrow -> Int { return try go(3) catch { 0 }; }
```

The same happens for the arguments of an immediate lambda,
`(|p: D, q: Int| => { return p.name.byte_length() + q; })(mk("arg" + "x"), fa(n))`, and with the handler around the call.

## Confirmed (code path)

Argument values are plain MIR values until the call. The hook on the Err edge of a later argument lists only locals of open
scopes, so it cannot see them (`_lower_can_throw_call_value`, `hir_to_mir.py:11650`).

## Relation to the parent

Parent slice 4 gives the captured values an owner while arguments are evaluated. It does not cover the argument values.
