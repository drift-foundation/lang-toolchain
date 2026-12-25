# Finding: temporaries created in an arm's result expression have the wrong lifetime (never destroyed in `catch` arms, dangling borrow from `match` arms)

Parent: `work/finding-site3-creation-site-cleanup`. Found 2026-12-24 while checking what an arm scope would do to
expression-form `try`. LANGUAGE_BUG. Can be promoted to a top-level finding; the parent does not depend on it.

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Header as in the parent's `REPROS.md`.

```drift
fn ln(d: &D) nothrow -> Int { return d.name.byte_length(); }
fn idn(d: &D) nothrow -> &String { return &d.name; }

// (a) catch arm: `drop tmp` is never printed
fn go() nothrow -> Int { val r = try fa(3) catch { ln(mk("tmp")) }; console.print("use\n"); return r; }

// (b) match arm: the temporary is destroyed at arm end, then its borrowed field is read
fn go3(o: Optional<Int>) nothrow -> Int { val k = "k" + "k"; val r: &String = match o { Some(v) => { &k }, None => { idn(mk("tm" + "p")) } }; console.print("use3\n"); return r.byte_length(); }
```

(a) runs to the end but `destroy` never runs. (b) prints `drop tmp`, `use3`, then
`[drift:contract] String tombstone observed (byte access)` and SIGABRT (exit 134). The catch form of (b),
`val r: &String = try fr(3, k) catch { idn(mk("tm" + "p")) };`, does not abort, because of the leak in (a).

(c) The attempt expression has the same problem as (a). A temporary created after a throwing call is never destroyed, not even
when nothing throws. `go(0 - 3)` prints `after` and never `drop tmp`:

```drift
fn ln2(n: Int, d: &D) nothrow -> Int { return d.name.byte_length() + n; }
fn go(n: Int) nothrow -> Int { val r = try ln2(fa(n), mk("tmp")) catch { 0 }; console.print("after\n"); return r; }
```

## Confirmed (code path)

(a) `_visit_expr_HTryExpr` lowers `arm.result` in the scope around the `try`. The `__borrow_tmp*` is registered there but
stored only on the catch path, so it is path-dependent at the scope exit. `drop_flags` skips `__` names other than
`__match_binder_*`, and `cleanup_authoring` then takes its `path_dependent_non_variant_skip` branch.

(c) is the same: the attempt is lowered in the scope around the `try`, so its temporaries are registered there but are stored
only on the path that did not throw.

(b) `_lower_match` lowers `arm.result` in the arm scope, whose hook destroys the temporary before the join. The borrow
checker accepts the escaping borrow.

## Consequence for the parent

An arm scope that owned these temporaries would fix (a) and turn accepted programs into (b). The parent's prototype did
exactly that at first (abort on the catch form of (b)). So the parent keeps result temporaries registered where they are
today; see its `DESIGN.md` 2.2.
