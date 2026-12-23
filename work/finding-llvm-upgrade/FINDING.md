# Finding: Drift builds and links with whatever clang is on PATH; move to the latest stable LLVM

Owner decision (2026-12-22): Drift uses the latest stable LLVM, with the same major version on this host and the
Baton worker image, in phases.

- Phase 1, Job 00D: compatibility probe, nothing switches (`JOB-probe.md`).
- Phase 2, Job 00G: driftc and deploy name their clang and refuse older versions (`JOB-switch.md`, written after
  phase 1 reports).
- Phase 3, owner: worker image rebuild at the Baton 14.5 move (with the ASAN runtime the image lacks today).

## Observed (2026-12-23, 0.38.0)

- Host: Ubuntu 25.10, clang 20.1.8 (`/usr/lib/llvm-20`). Worker image: Debian clang 19, with `lld`, without the
  ASAN runtime.
- The toolchain takes `clang` from `PATH`: `lang/driftc/driftc.py:14461` (codegen and link),
  `tools/deploy/deploy.py:124` (runtime archives), `tools/deps_check.py:48`, the `justfile` (`CLANG_BIN`,
  `runtime-libs`, `lang-codegen-test-pex`), `lang/codegen/ir_cases/e2e_runner.py` (`CLANG_BIN`), and about 37
  `shutil.which("clang")` sites in `lang/` and `tools/`.
- driftc emits textual LLVM IR that clang compiles and links; newer LLVM releases change IR syntax and attributes,
  so IR accepted by clang 19/20 may be rejected or warned about by a newer one.
- No minimum clang version is checked anywhere.
- llvmlite (dev tools only) carries its own LLVM and is not part of this.
