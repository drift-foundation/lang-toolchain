# Job 00F brief: Python upgrade, phase 2 — switch the toolchain to CPython 3.15

Read `FINDING.md` and `PROGRESS.md` first. `PROGRESS.md` is the phase-1 probe report (Job 00E, GO for 3.15.3). Its
"Fixes phase 2 needs" list is the starting point, not a spec: revalidate it against the source commit. Record what
you do in a new section at the end of `PROGRESS.md` (implementer-owned).

## Owner rulings

- Python: CPython **3.15**, from python-build-standalone `install_only` (3.15.3, release `20261215`, sha256
  `77d546b24ce1aa47a12680ce41ed6daab65f55777fe56de6592a1bab71dbe49f`) on host and image. The floor is 3.15.
- `requirements.txt`: exact-pin the transitive packages that come in unpinned (cffi, pycparser, execnet) at their
  latest releases. Drop `tomli` and `exceptiongroup` (backports, unused on 3.11+), after checking that nothing
  imports them and that pytest on 3.15 does not need them.
- Version: `DRIFTC_VERSION` 0.38.0 → **0.39.0** (the bundled CPython and a prerequisite change);
  `DRIFT_RT_ABI_VERSION` stays 23. `doc/history.md` entry with a migration note (install 3.15, recreate `.venv`).
- One contract, no fallbacks (AGENTS.md pre-1.0 rule): below 3.15 is refused, not warned about.

## The worker image is already on 3.15

`/opt/drift-venv` in the worker image is now made from python-build-standalone 3.15.3 (owner, image v6), and the
pex cache is warmed for `--scie-python-version 3.15`. The gate runs on 3.15. The image also carries `clang-23`;
that is Job 00G's, not this Job's: leave clang alone.

## Scope

1. `justfile` `venv` recipe: it makes `.venv` from `python3` on `PATH` (3.13 on the host). Make it take the
   interpreter from one variable with a sensible default, and refuse an interpreter below 3.15 with a message that
   says where to get 3.15.
2. `tools/deps_check.py`: a Python floor check (`>= 3.15`), so a leftover 3.13 `.venv` fails `just deps-check`.
3. The deploy: it bundles the deploy interpreter's `major.minor` (`tools/deploy/steps/pex.py`). It must refuse a
   deploy interpreter below 3.15 before building, so a 3.13 venv cannot ship a 3.13 scie.
4. Docs: `README.md` and `doc/toolchain-build-workflow.md` prerequisites (floor 3.15, where to get it, how to make
   `.venv` from it); the stale "Python 3.10+" comment in `tools/deploy/driftc-wrapper.sh` (fix it, or delete the file
   if nothing installs it: check first); `doc/perf-analysis-mypyc.md` (label it a 3.13-era record, or update the hint).
5. `requirements.txt` per the rulings.
6. `lang/versions.py`, `doc/history.md`.

Out of scope: clang/LLVM (Job 00G); the worker image (done); the ownership-corpus baseline (its fingerprint records
the Python version; the owner re-observes it after this lands, with `just ownership-corpus-verify` / promote).

## Tests

Regressions (new): the deps-check floor, the deploy's floor refusal, and the `venv` recipe's refusal, each tested
without needing a real old Python (for example by pointing them at a stub interpreter that reports 3.13).

Gate: `sh tools/baton/verify.sh`, plus the files that hold the new regressions and
`lang/tests/driver/test_deploy_pex_scie.py`, `tools/deploy`. The image has no `pkg-config`, so
`lang/tests/driver/test_deps.py` cannot run there: if you change it, say so; the owner runs it.

Do not run the full suite or the sanitizer/valgrind lanes; list in the handoff the exact commands the owner should run
on a host with 3.15 (full suite, `lang/tests/driver/test_deps.py`, a signed deploy, the ownership-corpus check).

## Rules

- AGENTS.md applies (version rules, no shims, Baton Job text rule).
- Build all test artifacts under `$TMPDIR` (`DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"`), never in the checkout.
