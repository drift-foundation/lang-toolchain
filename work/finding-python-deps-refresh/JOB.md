# Job brief: move the toolchain's Python dependencies to current releases

Read `FINDING.md` first and revalidate it against the source commit (versions may have moved again: take the latest
release of each at the time you work, and record what you took and why in `PROGRESS.md`, implementer-owned, in this
folder).

## Owner rulings

- Latest practical releases of every package in `requirements.txt`, cryptography first.
- pex: pin it in `requirements.txt` (latest, `pex==2.109.4` at filing); the deploy's missing-pex hint, `tools/deps_check.py`
  and `doc/toolchain-build-workflow.md` use that pin.
- llvmlite: drop it from the driftc PEX (the compiler never imports it; it carries its own LLVM, unrelated to the clang
  that builds and links Drift, which Job 00D moves). Keep it in `requirements.txt`, at the latest release, for the dev
  tools that use it (`tools/test-llvm`, `tests/`); update `test_deploy_pex_scie.py`'s bundled-deps list and add a
  regression that the driftc PEX does not contain llvmlite (and still runs).
- zstandard: exact pin (`zstandard==0.26.0` at filing); the deploy's `allow_gte` path for it goes (one contract), and
  the "Install it with" hints in `lang/drift/dmir_pkg_v0.py` / `lang/driftc/packages/zdmp.py` name the pin.
- Version: `DRIFTC_VERSION` 0.37.0 → 0.38.0 (the deployed bundle changes); `DRIFT_RT_ABI_VERSION` stays 23.

## Scope

- `requirements.txt` (one pin list; keep it sorted as today).
- Source changes only where a new release needs them (deprecations, changed defaults); say which and why.
- Docs that name versions or the install command: `doc/toolchain-build-workflow.md`, `tools/deps_check.py` hints.
- `doc/history.md` entry and `lang/versions.py` per the version ruling.
- Not in scope: the Baton worker image (`pex==2.91.1` and the warmed pex cache there are rebuilt by the owner at the
  Baton 14.5 move). Until then the gate's PEX tests miss the image's warm cache and fetch the new wheels into
  `$TMPDIR`: slower, expected, not a failure to work around.

## Tests (existing tests unchanged unless a new release breaks one; then stop and report)

Gate: `sh tools/baton/verify.sh`, plus:
- signing and trust: `lang/tests/driver/test_trust_verify_package_cli.py`, `lang/tests/driver/test_external_consumer.py`,
  and every other test that imports `cryptography` or `zstandard` (list them in `PROGRESS.md`);
- deploy bundle: `tools/deploy/test_pex_bundling.py`, `lang/tests/driver/test_deploy_pex_scie.py`;
- the `just` LLVM smoke recipe (llvmlite stays a dev dependency).

Do not run the full suite or the sanitizer/valgrind lanes; list their exact commands in the handoff. After the Job,
the owner refreshes the developer venv (`pip install -r requirements.txt`), runs the full suite and certifies.

## Rules

- AGENTS.md applies (no compat shims: if a new release changes behaviour, migrate callers; Baton Job text rule).
- Build all test artifacts under `$TMPDIR`, never inside the checkout (`DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"`).
- A package whose latest release breaks Drift in a way that needs more than a local fix: pin the newest release that
  works, record the failure in `PROGRESS.md`, and say so in the handoff.
