# Finding: the toolchain runs on Python 3.13; move it to the latest stable Python

Owner decision (2026-12-23): Drift moves to the latest stable CPython, in phases.

- Phase 1, Job 00E: compatibility probe, nothing switches (`JOB-probe.md`).
- Phase 2, Job 00F: the switch (`JOB-switch.md`, written after phase 1 reports).
- Phase 3, owner: worker image rebuild at the Baton 14.5 move.

## Observed (2026-12-23, 0.38.0)

- Host: Ubuntu 25.10, `/usr/bin/python3` 3.13.7; the dev venv `.venv` is made from it (`just venv`).
- Worker image (`drift-lang-claude:5`): Debian `python3` 3.13.5, `/opt/drift-venv` and a pex cache warmed with
  `--scie-python-version 3.13`.
- The deployed `bin/driftc` / `bin/drift` are PEX scies that bundle their own CPython. The version is the deploy
  interpreter's `major.minor` (`tools/deploy/steps/pex.py` `detect_python_version()`, passed as
  `--scie-python-version`); pex fetches that CPython from python-build-standalone.
- Docs state the floor as "Python 3.13+" (`README.md:147`, `doc/toolchain-build-workflow.md:79`).
- Pins (`requirements.txt`): cryptography 51.0.1, llvmlite 0.50.0, pex 2.109.4, zstandard 0.26.0, lark 1.3.1,
  pytest 9.2.0, pytest-xdist 3.9.0 and their dependencies. cryptography ships abi3 wheels; zstandard and llvmlite
  ship per-Python-version wheels, so a new Python can lack them.

## Open (for phase 2)

- Where the host and image get the new Python: neither OS ships it. One source for both (python-build-standalone,
  the same CPython the scie bundles) is the obvious candidate; phase 1 should confirm or argue otherwise.
- Every place that names 3.13 or assumes it.
