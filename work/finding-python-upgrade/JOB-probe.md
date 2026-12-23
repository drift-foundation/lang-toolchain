# Job 00E brief: Python upgrade, phase 1 — compatibility probe (no switch)

Read `FINDING.md` first. Record everything in `PROGRESS.md` (implementer-owned, this folder). It is the only file
you change.

## Goal

Find out whether the toolchain works on the latest stable CPython, and what phase 2 must change. Nothing in the
tree, the image or the gate switches.

## Steps

1. Take the latest stable CPython release (not a pre-release). Get it as a python-build-standalone
   `install_only` build for x86_64 Linux, unpacked under `$TMPDIR`. Record the exact version, the release tag and
   the archive's sha256.
2. Make a venv from it under `$TMPDIR` and `pip install -r requirements.txt`. For every package, record whether it
   installed from a wheel, built from source (and what that needed), or failed. Do not change `requirements.txt`; if
   a pin fails, check whether any release of that package works and record it.
3. Run on that Python, with `PEX_ROOT`, `XDG_CACHE_HOME` and `DRIFT_TMP_ROOT` under `$TMPDIR` as
   `tools/baton/verify.sh` sets them:
   - the gate's own steps: `just RUNTIME_LIBS_PYTHON=<new venv python> runtime-libs`, then
     `PYTHONPATH=. <new venv python> -m pytest -n8 lang/tests/driver/test_deploy_pex_scie.py tools/deploy tools/baton`;
   - `lang/tests/driver/test_trust_verify_package_cli.py`, `lang/tests/driver/test_external_consumer.py`,
     `lang/tests/driver/test_abi_version_stamp.py`, `lang/tests/driver/test_match_by_ref_variant.py`;
   - the llvmlite smoke: `<new venv python> tools/test-llvm/test_codegen.py "$TMPDIR/smoke.o"`.
   Record every command, its result, and every failure with its first error. Also record the deprecation warnings
   pytest reports that are new on this Python.
4. The deploy bundle: the gate's PEX tests build a driftc scie on the new Python. Confirm the built `driftc` runs,
   compiles `examples/hello.drift` (`--entry main::main`), and bundles the new Python (say how you checked).
5. Compile time: compile `examples/hello.drift` and one larger stdlib-heavy program with driftc from source on the
   image Python 3.13 and on the new Python, three runs each. Report the medians.
6. Inventory for phase 2: every file that names Python 3.13 or a Python version (docs, `deps_check`, `justfile`,
   tests, the image Dockerfile reference in docs).

## Report (end of `PROGRESS.md`)

- Go or no-go, and why.
- The fixes phase 2 needs (file, what breaks, proposed change). Do not make them here.
- Where the host (Ubuntu 25.10) and the worker image (Debian) should get this Python, with a recommendation.
- The exact commands the owner should run on the host for the wide checks (full suite on the new Python).

## Rules

- AGENTS.md applies. Only the steps above run: no full suite, no directory sweeps beyond the gate's, no
  memcheck/ASAN lanes.
- Everything you download or build stays under `$TMPDIR`, never in the checkout.
- If a download is refused or the network is unavailable, stop and report; do not substitute another source silently.
- No version bump; `doc/history.md` is unchanged.
