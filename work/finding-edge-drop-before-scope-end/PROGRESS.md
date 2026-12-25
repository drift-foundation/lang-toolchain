# Progress: conditionally moved values are destroyed at the end of their scope (0.40.0)

Implementer-owned. Source commit `e9200541` (0.40.0, ABI 23). Status: **revised after the first review, ready for review**.
Programs named R.. are in `work/finding-site3-creation-site-cleanup/REPROS.md`. Everything ran in the drift-lang worker image. "Tests" below
says which run is the evidence and where each run put its artifacts. Logs, counts and the test ledger are in the Job handoffs.

## Log

- 2026-12-25: filed with repro, code path and a trial of the fix.
- 2026-12-25: promoted from a child of `finding-site3-creation-site-cleanup` to a top-level finding. The references in the parent's
  `DESIGN.md`, `DECISIONS.md` (path only, no decision changed) and `PROGRESS.md` point here. No stub is left.
- 2026-12-25: regression, fix, pins, history entry.
- 2026-12-25: first review: no defect in the change; changes requested for the verification (too many test files, no gate log for the
  source commit, a wrong statement about artifacts). Both gates were run again with the two new files only, and this file was corrected.
  No source, test or history change.

## Root cause and fix

The finding's code path is right on this tree. `author_cleanup` tried the edge form for every hook whose candidates are all
path-dependent and flagged. It now also asks for `hook_idx == 0`. Otherwise the flag-guarded drop at the hook is used, which was already
there for mixed candidates. That is the only change in code. The module comment, the docstrings of `author_cleanup` and
`_try_per_arm_elaboration` and the comment at the condition now say when an edge drop is the scope exit and when not.

`hook_idx == 0` is enough:
- The edge drop is the last thing in its predecessor block, or alone in a new block. With the hook first, nothing runs in between.
- Two hooks in one block: if the inner hook emitted a drop, the outer one is no longer first. If the inner drops went to the edges or
  the inner hook had nothing to drop, the outer one is first, and its drops are appended after the inner ones.
- After a guarded split the next hook can be first in the new block. Its predecessors are the two sides of the flag test, where a
  path-dependent outer local is still path-dependent, so the edge form declines there (seen for `two_scopes_end_together`).

Refactor triggers: `doc/refactor_triggers.md` scanned, none matches. The nearest, the String ownership matrix, asks for a leak, a
double free or a use after free; this is the time of one correct drop.

## Regression first

`conditional_move_drop_at_scope_end` (e2e, whole output compared), on the source commit against now:

| shape, path without the move | source commit | now |
|---|---|---|
| `val` (R75), `var`, parameter; last `Arc` stake; `Callback0<Int>`; moved in a `match` arm; returned expression | destroyed before the statements after the `if` | after them |
| each branch moves one of two locals (R82); both or none moved | the kept ones before `end` | after `end`, last declared first |
| loop body (R83), also with `continue` | before the rest of the round | at the end of the round |
| nested block after the `if`; the local belongs to a nested block | before the block's statements | at the end of its own scope |
| two scopes end together, both locals moved on some paths, a statement before the end | both before the statement | after it, inner first |
| live inner local, outer one moved on some paths, scopes end together, **no statement in between** | outer before inner | inner before outer |

The last row is new. `REPROS.md` says that two scopes that end together are right on the base "with the outer or both locals moved on some
paths". That holds only if the inner local is not live at its hook. The same condition fixes it, because the inner drop stands before the
outer hook. A stage-2 pin covers it.

`conditional_move_drop_at_scope_end_controls` holds the shapes that must stay: R76, R77, R81 (both branches), a second live local, nothing
after the `if`, an assignment after it, a match binder. Its output is the same on the source commit and now.

**Narrowed:** the plan expected a match binder to fail too. It does not (**Observed**): the arm's hook also lists `__match_partial_drop_*`,
which is never set when the binder takes the field. That is a candidate of another kind, so the drop always stayed at the hook. The
binder is a control here.

The original programs, both trees: R75, R82, R83 change to the order above; R76, R77 and R81 are byte-identical. So are R72 (still
aborts), R73, R84 and R85: they belong to `finding-conditional-discard-no-flag`.

## Tests

New, no existing test edited:
- `lang/tests/driver/test_conditional_move_drop_at_scope_end.py`: compiles and runs both fixtures. Source commit: 1 failed (the shapes),
  1 passed (the controls). Now: 2 passed.
- `lang/tests/stage2/test_cleanup_authoring_hook_position.py`: 9 cases that look at the block shape and execute the authored MIR for both
  branches: statement before the hook, no statement, two candidates, two hooks in one block, live inner local. Source commit: 6 failed,
  3 passed (the edge form with the hook first). Now: 9 passed.
- `conditional_move_drop_at_scope_end`, `conditional_move_drop_at_scope_end_controls` in `lang/tests/codegen/e2e`.

### The evidence: two gate runs

`sh tools/baton/verify.sh lang/tests/driver/test_conditional_move_drop_at_scope_end.py
lang/tests/stage2/test_cleanup_authoring_hook_position.py`, one after the other, each in its own clone under `$TMPDIR` and with its own
`TMPDIR`, so the runtime archives (`build/runtime_libs` of the clone) stayed there too. 8 workers.

| tree | collected | passed | failed | log |
|---|---|---|---|---|
| source commit `e9200541`, plus the two test files and the two fixtures | 68 | 61 | 7, all in the new files as listed above | `gate_base.log` |
| candidate `aa2873c0` | 68 | 68 | 0 | `gate_cand.log` |

57 of the 68 are the gate's own set; they pass on both. After `aa2873c0` only this file changed.

### Earlier runs of the first attempt

They went beyond the brief, which allows the gate and the new and touched test files only. They are listed for the record, are not needed
as evidence, and were not repeated:

- a gate with two unchanged `test_cleanup_authoring*.py` files added: 86 passed. It ran in the checkout, so `just runtime-libs` wrote its
  archives to `build/runtime_libs` there and not under `$TMPDIR`; the directory is git-ignored and was deleted before the handoff;
- 31 stage-2 files (30 of them unchanged) on cleanup, flags, site 3 and overwrite: 284 passed. 10 unchanged driver files: 45 passed;
- both new fixtures and two older ones through the e2e runner: 4 passed; its log was not kept.

The last two ran in scratch copies under `$TMPDIR`, as did the single programs above and the allocation count (allocations minus frees with an `LD_PRELOAD`
counter: 2 for both fixtures on both trees, the clean baseline).

## What else changes

- **stdlib:** one hook, in `std.fs::read_to_string`, whose value is a String: no program can see its release. **Observed** with a probe
  over 27 further fixtures, 21 of them on `std.concurrent`, `std.io` or `std.net`, chosen because the parent's count left most of the
  `std.concurrent` fixtures out. 26 compiled and show the same three hooks with flagged candidates alone, two of them first in their
  block. The 27th (`std_net_tcp_stream_raw_fd`) has no `main` under the probe's command line.
- **Ownership corpus:** nearly every fixture moves a little, because of `read_to_string`, as the parent's `DESIGN.md` 4.6 describes. Not
  repeated here. The two new fixtures appear as new names.
- **Version:** 0.40.0 was set already; the 0.40.0 history entry is extended with the release note that values are destroyed later than
  before in these shapes. ABI 23 is unchanged: no signature, layout or calling convention is touched.

## For the owner

Not run here:

```
just test-memcheck
DRIFT_ASAN=1 just test
just ownership-matrix-asan && just ownership-matrix-memcheck
just ownership-corpus-verify        # then promote after review
```

The two new fixtures alone:

```
C="conditional_move_drop_at_scope_end conditional_move_drop_at_scope_end_controls"
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $C
DRIFT_ASAN=1 DRIFT_UBSAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $C
```
