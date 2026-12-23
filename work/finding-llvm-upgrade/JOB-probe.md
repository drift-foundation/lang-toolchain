# Job 00D brief: LLVM upgrade, phase 1 — compatibility probe (no switch)

Read `FINDING.md` first. Record everything in `PROGRESS.md` (implementer-owned, this folder). It is the only file
you change.

## Goal

Find out whether Drift works with the latest stable clang, and what phase 2 must change. Nothing in the tree, the
image or the gate switches.

## Steps

1. Take the latest stable LLVM release (not an rc) from the llvm-project GitHub releases, x86_64 Linux tarball.
   Unpack it under `$TMPDIR`; you may extract only what clang needs (`bin/clang*`, `bin/ld.lld`, `bin/llvm-ar`,
   `lib/clang/`, the libraries they load). Record the version, the asset name and its sha256. Use it by putting its
   `bin/` first on `PATH`; the toolchain finds clang there. Check with `clang --version` before every run.
2. Run with the new clang first on `PATH`, `DRIFT_TMP_ROOT` under `$TMPDIR` and the image venv Python:
   - the gate: `sh tools/baton/verify.sh`;
   - `PYTHONPATH=. /opt/drift-venv/bin/python3 -m pytest -n8 lang/codegen/llvm/tests`;
   - the IR cases: `PYTHONPATH=. /opt/drift-venv/bin/python3 lang/codegen/ir_cases/e2e_runner.py`;
   - a sample of at most 25 Drift e2e cases, named one by one:
     `DRIFT_E2E_BUILD_ROOT="$TMPDIR/e2e" PYTHONPATH=. /opt/drift-venv/bin/python3 lang/tests/codegen/e2e/runner.py
     --summarize <case> ...`, covering exceptions and unwinding, closures and callbacks, strings, arrays,
     concurrency/virtual threads, packages, and debug info. List the cases you chose.
   The first two write a few small files under `build/tests/lang` in the checkout and have no override; delete that
   directory after each run.
   Record every command, its result, and each failure with its first error. Record every new clang warning on
   driftc's IR (e.g. deprecated attributes or syntax), with the IR construct and where driftc emits it.
3. ASAN: compile and run one small Drift program with the ASAN runtime archive and `-fsanitize=address` using the
   new clang. Say whether the release tarball carries a working ASAN runtime (the image's clang 19 does not).
4. Code size and speed, image clang 19 against the new clang: the `.text` size of three e2e binaries of your choice
   and of the runtime archives, the compile+link time of those binaries (three runs, median), and
   `lang/tests/driver/test_string_view_perf_tiers.py` with each clang (a band failure there is data to report, not a
   breakage: the test is sensitive to code placement).

## Report (end of `PROGRESS.md`)

- Go or no-go, and why.
- The fixes phase 2 needs (file and IR construct, what breaks, proposed change). Do not make them here.
- A list of the places that must name the clang for phase 2 (driftc, deploy, deps_check, justfile, test helpers),
  and how a minimum version could be checked.
- The exact commands the owner should run on the host for the wide checks (full suite, memcheck, ASAN with the new
  clang).

## Rules

- AGENTS.md applies. Only the steps above run: no full suite, no e2e directory sweep, no memcheck/ASAN lanes.
- Everything you download or build stays under `$TMPDIR`, never in the checkout.
- If a download is refused or the network is unavailable, stop and report; do not substitute another source silently.
- No version bump; `doc/history.md` is unchanged.
