# Finding: the toolchain's Python dependencies are well behind current releases

Filed 2026-12-22 (owner: "we are the users, we can demand latest practical"). Baton Job 00C.

## Confirmed (tree at filing)

- `requirements.txt` is the one pin list. The deploy reads it (`tools/deploy/steps/pex.py`, `read_pinned_version`):
  the driftc PEX bundles `lark`, `llvmlite`, `cryptography`, `zstandard`; the drift CLI PEX bundles `cryptography`,
  `zstandard` (`zstandard` may be a `>=` constraint, the others must be `==` or are unpinned).
- `pex` itself is not in `requirements.txt`: `doc/toolchain-build-workflow.md` and `tools/deps_check.py` say
  `pip install pex` unpinned; the deploy's missing-pex hint uses "the `requirements.txt` pin when there is one".
  The developer venv and the Baton worker image both have pex 2.91.1.
- `cryptography` users: `lang/drift/crypto.py`, `keygen.py`, `cli.py` (Ed25519 sign/verify, key serialization);
  tests `test_trust_verify_package_cli.py`, `test_external_consumer.py`, the ownership-matrix `pkgb_runner.py`
  (has a fallback for older cryptography versions).
- `llvmlite` is bundled into the driftc PEX, but no live compiler code imports it: the only importers are
  `tools/test-llvm/test_codegen.py` (the `just` LLVM smoke recipe), `tests/e2e_runner.py`, `tests/ssa_*` and
  `lang-obsolete/`. `test_deploy_pex_scie.py` names it among the bundled deps.

## Observed versions (PyPI, 2026-12-22)

| package | pinned | latest |
|---|---|---|
| cryptography | 42.0.8 | 51.0.1 |
| llvmlite | 0.44.0 | 0.50.0 |
| lark | 1.3.1 | 1.3.1 |
| zstandard | >=0.23.0 (venv 0.25.0) | 0.26.0 |
| pex | unpinned (2.91.1 installed) | 2.109.4 |
| pytest | 9.0.1 | 9.2.0 |
| pytest-xdist | 3.8.0 | 3.9.0 |
| pluggy | 1.6.0 | 1.7.0 |
| iniconfig | 2.3.0 | 2.3.1 |
| packaging | 25.0 | 26.4 |
| Pygments | 2.19.2 | 2.21.1 |
| exceptiongroup | 1.3.1 | 1.3.2 |
| tomli | 2.3.0 | 2.5.0 |
| typing_extensions | 4.15.0 | 4.16.0 |

`cffi` (2.0.0 installed, 2.1.1 latest) and `pycparser` come in through cryptography and are not pinned.

## Inferred

cryptography 42 → 51 is the one with security weight (it bundles OpenSSL in its wheels). The Ed25519 API Drift uses
has been stable across these majors, so little or no source change is expected; the risk is in serialization
defaults and deprecations, which the signing/trust tests cover.
