# Job brief: `move`, `copy` and `share` cannot name a variable

Read `FINDING.md`. Log in `PROGRESS.md` (implementer-owned). AGENTS.md applies (regression first, Rule 2: no
internal error reaches a user).

## Deliverable

1. **Regression first:** the `share`/`move`/`copy` parameter repros from `FINDING.md` crash on the source commit.
2. **Reject** `move`, `copy` and `share` as the name of a variable: a function or lambda parameter, a `val`/`var`
   binding, a `for` binder, a match-arm binder, a catch binder, and any other binding position you find (list
   them). One diagnostic at the name, with a stable code: "`share` is a keyword and cannot name a variable; choose
   another name". Prefer one central check over per-production guards; keep the grammar deterministic.
3. **Keep working:** module-path segments (`std.core.copy`), member names after `.` (`x.share()`), function and
   method names (`Share::share`, `std.json`'s `share`), and lambda capture items. A positive test for each.
4. **No internal error** for any spelling of the original repro: `share.len`, `share.f()`, `move.x`, `copy[0]`.
   If the name is rejected at its declaration, the uses report nothing more (no cascade of internal errors).
5. **Spec:** apply exactly the edit below (owner-approved 2026-12-25); change nothing else.
6. **Version:** 0.41.0 (set it if main is below; extend its `doc/history.md` entry if another 0.41 Job opened
   it). Migration note: rename a variable called `move`, `copy` or `share`. `DRIFT_RT_ABI_VERSION` unchanged.

## Approved spec edit (§9.1, apply verbatim)

In the keyword list, replace "`move`, `copy`, `true`, `false`." with "`move`, `copy`, `share`, `true`, `false`."

Replace the note

> `move` and `copy` are also accepted as identifiers in binding positions (e.g., parameter names) via the `ident`
> grammar rule.

with

> `move`, `copy` and `share` cannot name a variable: using one as a parameter, a `val`/`var` binding, or a loop,
> lambda, match or catch binder is a compile-time error. They remain valid as module-path segments
> (`std.core.copy`), as member names after `.` (`x.share()`), and as function and method names (the `Share`
> trait's `share`).

## Verification

`sh tools/baton/verify.sh` plus the new and touched test files (parser and driver). No directory sweeps.

## Out of scope

Other keywords; `captures`/`default`/contextual keywords (§9.3).
