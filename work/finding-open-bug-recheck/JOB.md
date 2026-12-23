# Job brief: re-check five recorded open defects against current main (verdicts only, no fixes)

Read `FINDING.md`. Record everything in `PROGRESS.md` (implementer-owned). Put each repro program under
`repros/<n>-<slug>/` in this folder. No change outside this folder.

## For each of the five items

- A **minimal repro** (Drift source plus the exact command), built and run on the source commit, under `$TMPDIR`
  (`DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"`).
- The **observed result** (exit code, diagnostic text or output), and the **expected result per the spec**
  (`doc/design/drift-lang-spec.md`, cite the section) where the spec decides it.
- A **verdict**: FIXED (with the commit or version that fixed it, if you can find it in `git log` / `doc/history.md`),
  STILL OPEN (and whether it is a LANGUAGE_BUG per AGENTS.md: miscompile, crash, wrong acceptance/rejection), BY
  DESIGN (the spec says so), or STALE (the described code or API no longer exists).
- For STILL OPEN items: the suspected subsystem and file, and a one-paragraph proposal for a follow-up Job (scope,
  tier, version ruling). Do not fix anything here.

Item-specific notes:
- Item 4 Issue 3 needs a real network peer only if no local repro reproduces it; try a local socket pair or a
  `std.net` loopback first. If it cannot be reproduced without MariaDB, say so and stop on that item.
- Item 5 is a sizing question, not a bug: measure peak fiber stack use of a few stdlib-heavy programs in the normal
  and `DRIFT_DEBUG=1` lanes (state how), and report the numbers next to the 256 KiB default.

## Summary table at the end of `PROGRESS.md`

One row per item: verdict, repro path, LANGUAGE_BUG yes/no, proposed follow-up.

## Rules

AGENTS.md applies (LANGUAGE_BUG classification; no spec edits). Run only the repros and single named test files; no
full suite, no sanitizer or valgrind lanes (list the commands the owner should run if one is needed). No version
bump.
