# Progress: Python dependency refresh (Baton Job 00C)

Implementer-owned.

## Revalidation (2026-12-23)

PyPI latest at work time matches the FINDING.md table exactly (cryptography 51.0.1, llvmlite 0.50.0, lark 1.3.1,
zstandard 0.26.0, pex 2.109.4, pytest 9.2.0, pytest-xdist 3.9.0, pluggy 1.7.0, iniconfig 2.3.1, packaging 26.4,
Pygments 2.21.1, exceptiongroup 1.3.2, tomli 2.5.0, typing_extensions 4.16.0; unpinned transitive: cffi 2.1.1,
pycparser 3.12, execnet 2.1.2). The new pin list resolves cleanly with pip on CPython 3.13.5.

## What was taken

| package | before | after | note |
|---|---|---|---|
| cryptography | 42.0.8 | 51.0.1 | no source change needed |
| exceptiongroup | 1.3.1 | 1.3.2 | |
| iniconfig | 2.3.0 | 2.3.1 | |
| lark | 1.3.1 | 1.3.1 | already latest |
| llvmlite | 0.44.0 | **0.44.0** | NOT moved, see below |
| packaging | 25.0 | 26.4 | |
| pex | unpinned | 2.109.4 | new exact pin (owner ruling) |
| pluggy | 1.6.0 | 1.7.0 | |
| Pygments | 2.19.2 | 2.21.1 | |
| pytest | 9.0.1 | 9.2.0 | |
| pytest-xdist | 3.8.0 | 3.9.0 | |
| tomli | 2.3.0 | 2.5.0 | |
| typing_extensions | 4.15.0 | 4.16.0 | |
| zstandard | >=0.23.0 | ==0.26.0 | exact pin (owner ruling) |

`requirements.txt` is now strictly case-insensitively sorted (cryptography was listed after exceptiongroup before).

### llvmlite held at 0.44.0 (why not latest)

Observed: with llvmlite 0.45.0, 0.45.1, 0.46.0, 0.47.0, 0.48.0, 0.49.0 and 0.50.0 the `just lang-llvm-test` smoke
(`tools/test-llvm/test_codegen.py`) fails at line 15: `llvmlite.binding.initialize()` raises
`RuntimeError: llvmlite.binding.initialize() is deprecated and will be removed. LLVM initialization is now handled
automatically.` Every release after 0.44.0 breaks it.

Confirmed: deleting that one line (`llvm.initialize()`) makes the script pass on both 0.44.0 and 0.50.0 (tested on a
copy under `$TMPDIR`). `tests/` uses llvmlite only as an import probe (`import llvmlite` / `pytest.importorskip`), so
nothing else needs a change.

Decision: `tools/test-llvm/` is outside this Job's selected work scope, so the fix could not be made here. Per the
brief's fallback, llvmlite stays at 0.44.0, the newest release that works unchanged. The owner accepted this
(Job inbox seq 266). Follow-up for the owner: delete
`llvm.initialize()` from `tools/test-llvm/test_codegen.py` and move the pin to `llvmlite==0.50.0`. Since llvmlite
is no longer in the driftc PEX, this follow-up does not change the deployed bundle.

## Changes

- `requirements.txt`: pins above; pex added; zstandard exact.
- `tools/deploy/steps/pex.py`: driftc PEX no longer bundles llvmlite; `read_pinned_version` loses `allow_gte`
  (zstandard and pex were its only users; one exact-pin contract). The missing-pex hint now names `pex==2.109.4`.
- `tools/deploy/pex_entry.py`, `tools/deploy/steps/bundle.py` (bundle README text): bundled-deps lists drop llvmlite.
- `tools/deps_check.py`: missing-pex warning names the requirements.txt pin (read through `read_pinned_version`, so
  there is one place the pin lives).
- `doc/toolchain-build-workflow.md`: pex is pinned in requirements.txt; the add-to-existing-venv command names the
  pin.
- `lang/drift/dmir_pkg_v0.py`, `lang/driftc/packages/zdmp.py`: "Install it with" hints name `zstandard==0.26.0`.
- `lang/versions.py`: `DRIFTC_VERSION` 0.38.0; `DRIFT_RT_ABI_VERSION` stays 23.
- `doc/history.md`: 0.38.0 entry.

Test changes (`lang/tests/driver/test_deploy_pex_scie.py`):
- New regression `test_pex_driftc_bundles_pinned_deps_without_llvmlite`: the built `bin/driftc` PEX's PEX-INFO
  requirements equal exactly the requirements.txt pins of lark, cryptography and zstandard (all `==`); inside the
  PEX lark/cryptography/zstandard are importable and llvmlite is not; the PEX still compiles a program to IR.
  On base it would fail (requirements include `llvmlite==0.44.0`; llvmlite importable).
- Two existing tests called `read_pinned_version(ROOT, "pex", allow_gte=True)`; changed to
  `read_pinned_version(ROOT, "pex")` because the parameter is deleted (one contract). Assertions unchanged.
- Module docstring coverage list and the self-sufficient test docstring's deps list updated (no llvmlite).

## Out of scope, left for the owner

- `README.md:155` still says `./.venv/bin/pip install pex` (unpinned).
- `tools/drift_deploy/provenance.py:24` still hints `pip install 'zstandard>=0.23.0'`.
- `tools/test-llvm/test_codegen.py:15` (llvmlite above).
- The Baton worker image (`/opt/drift-venv` has cryptography 42.0.8, pex 2.91.1): the gate's in-process tests run
  with that venv's cryptography; the PEX builds resolve the new pins from the index.

## Tests importing cryptography or zstandard (brief list)

Direct importers (`grep -rln 'cryptography\|zstandard\|zdmp' lang/tests tools --include=test_*.py`), 44 files; the four
under `lang/tests/memcheck/` are the memcheck lane (not run here). The other 40 were run (see Verification). Also
imported by `lang/tests/driver/conftest.py` and `pkg_test_helpers.py` (so every driver test touches cryptography),
`lang/tests/codegen/e2e/pkg_consumer_runner.py` and `__ownership_matrix__/pkgb_runner.py`.

## Verification

- Gate (`sh tools/baton/verify.sh` + the four declared files) on the final candidate: 98 collected / 98 executed /
  98 passed, 0 skipped, 177 s. Base `0a20063d`: 97/97/97. The +1 is the new regression.
- The 40 non-memcheck importer files on the new pins (fresh venv from requirements.txt): 628 passed, 7 failed,
  3 skipped. All 10 non-passes came from the environment: `bin/driftc` used the system python3 because the checkout
  has no `.venv`, and pex was not on PATH. With the interpreter/PATH set they passed (145/145 and 3/3).
  ext-e2e-smoke cases: 10/10. `pkgb_runner`: 4/4.
- The owner's note (seq 266) stopped further wide runs. Not run: the four `lang/tests/memcheck/` importers.

Commands, logs and ledgers are in the handoff attachments (`verification.md`, `test-ledger.json`).
