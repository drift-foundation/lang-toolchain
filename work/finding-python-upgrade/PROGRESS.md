# Progress: Python upgrade, phase 1 (Job 00E, compatibility probe)

Implementer-owned. Probe run 2026-12-23 in the drift-lang worker image (Debian 13 trixie, glibc 2.41, image
Python 3.13.5 at `/opt/drift-venv`, 32 cores). Nothing in the tree, the image or the gate was switched; this file
is the only change.

**Source tested.** Every run below was made in the second review-correction round, against checkout HEAD
`feff5f3d8221d275a1e3310fcd62cc2dac4bc8d3` (`689abcbf` plus this file). The runs used a copy of the checkout,
`cp -a /output $TMPDIR/src`; `diff -r -x .git` found the copy identical to the checkout (`logs/python-setup.log`).
Every ledger records HEAD and tree of both the checkout and the copy, that
`git diff --stat 689abcbf HEAD -- . ':!work'` is empty, and that neither has tracked changes. So the code under
test is byte-identical to the Job source `689abcbf`. Only this report differs, and the final candidate changes
nothing outside `work/finding-python-upgrade/`. The earlier rounds' runs gave the same results. Their logs were
not delivered to this round, so every check was run again here and its log is attached.

**Where things were written.** Everything went under `$TMPDIR`: the Python download (`$TMPDIR/py315/dl`), its
install (`py315/inst`), the venv (`py315/venv`), the pip cache, `PEX_ROOT` (`pex`, seeded from
`/opt/drift-pex-root`), `XDG_CACHE_HOME` (`cache`), `DRIFT_TMP_ROOT` (`drift-tmp`, all pytest temp trees and the
gate-built deploy tree), the junit XML, the scie check, the timing outputs and the owner-script harness. Because
the runs used the copy at `$TMPDIR/src`, the gate step `just runtime-libs` wrote its archives to
`$TMPDIR/src/build/runtime_libs` and pytest wrote `$TMPDIR/src/.pytest_cache`. Nothing was written into the
checkout. All of it is discarded with the attempt.

Evidence is in the Job attachments under `logs/`. Every command run has a `<name>.log` (the command line, the
environment, full output and `[exit code N] [duration S]`) and a `<name>.ledger.json` (command, cwd, exit code,
start time, duration, source identity, `PEX_ROOT`/`XDG_CACHE_HOME`/`DRIFT_TMP_ROOT`/`PYTHONPATH`/`TMPDIR`, host,
cores). For pytest runs the ledger also has the collected, executed, passed, failed, errors and skipped counts,
the failed ids and the xdist worker count, taken from the junit XML.

## 1. The Python probed

- Latest stable CPython: **3.15.3**. python.org's release API (published, non-pre-release) lists 3.15.3 as the
  newest 3.x release. 3.16.0a3 exists and was skipped because it is an alpha.
- Source: python-build-standalone (astral-sh), release tag **`20261215`** (GitHub "latest" release),
  asset `cpython-3.15.3+20261215-x86_64-unknown-linux-gnu-install_only.tar.gz` (73,403,623 bytes).
- Archive sha256: **`77d546b24ce1aa47a12680ce41ed6daab65f55777fe56de6592a1bab71dbe49f`**. It matches the
  release's `SHA256SUMS` entry and the GitHub asset digest (`logs/fetch-python.log`, which also records the python.org and pbs release queries and ends `MATCH`).
- `python3 -VV`: `Python 3.15.3 (main, Dec 15 2026, 20:44:05) [Clang 23.1.3 ]`. OpenSSL 3.5.10, SQLite
  3.55.0. `ssl`, `sqlite3`, `lzma`, `bz2`, `zlib`, `ctypes`, `readline`, `venv` and `ensurepip` all import.
  `include/python3.15/Python.h` ships, so C extensions and mypyc can build against it (`logs/python-setup.log`).
- How it was made: the archive was fetched with stdlib `urllib` (the image has no curl), checked against
  `SHA256SUMS`, unpacked to `$TMPDIR/py315/inst`, and the venv was made with
  `$TMPDIR/py315/inst/python/bin/python3 -m venv $TMPDIR/py315/venv`.

## 2. Installing `requirements.txt`

Command: `$TMPDIR/py315/venv/bin/python -m pip install --cache-dir $TMPDIR/pipcache -v -r requirements.txt`
(pip 26.3.1, rc 0). Log: `logs/pip-install.log` (verbose resolver output, every downloaded wheel file name, `pip list`).

**Every package installed from a wheel. Nothing built from source and nothing failed.** `requirements.txt` was
not changed.

| package | pin | wheel installed |
|---|---|---|
| cryptography | 51.0.1 | `cp315-abi3.abi3t-manylinux_2_34_x86_64` |
| llvmlite | 0.50.0 | `cp315-cp315-manylinux_2_27_x86_64.manylinux_2_28_x86_64` |
| zstandard | 0.26.0 | `cp315-cp315-manylinux2014_x86_64.manylinux_2_17…_2_28` |
| tomli | 2.5.0 | `cp315-cp315-manylinux2014_x86_64…` (compiled wheel) |
| pex | 2.109.4 | `py3.py312-none-any` |
| exceptiongroup 1.3.2, iniconfig 2.3.1, lark 1.3.1, packaging 26.4, pluggy 1.7.0, Pygments 2.21.1, pytest 9.2.0, pytest-xdist 3.9.0, typing_extensions 4.16.0 | as pinned | `py3-none-any` |
| *cffi* (unpinned, via cryptography) | — | 2.1.1 `cp315-cp315-manylinux2014_x86_64` |
| *pycparser* (unpinned, via cffi) | — | 3.12 `py3-none-any` |
| *execnet* (unpinned, via pytest-xdist) | — | 2.1.2 `py3-none-any` |

Notes:

- The per-version wheels the finding was worried about (llvmlite, zstandard) both exist for cp315 at the current
  pins.
- cryptography's wheel needs glibc ≥ 2.34. The image (2.41) and Ubuntu 25.10 (2.42) both have that.
- Three transitive packages are not pinned in `requirements.txt`: cffi, pycparser and execnet. cffi is
  per-version, and on 3.15 it resolved to 2.1.1. That is not a breakage, only an open pin decision for phase 2.

## 3. Gate steps, named driver tests, llvmlite smoke (all on 3.15.3)

Environment for every run, set the same way `tools/baton/verify.sh` sets it:
`PEX_ROOT=$TMPDIR/pex` (seeded first with `cp -a /opt/drift-pex-root/. $PEX_ROOT/`),
`XDG_CACHE_HOME=$TMPDIR/cache`, `DRIFT_TMP_ROOT=$TMPDIR/drift-tmp`. `PY=$TMPDIR/py315/venv/bin/python3`.
Every command ran with the checkout copy `$TMPDIR/src` as its working directory. The pytest runs also got
`--junitxml=$TMPDIR/junit/<name>.xml`, which feeds the ledger counts.

| # | command | result | duration | evidence |
|---|---|---|---|---|
| a | `just RUNTIME_LIBS_PYTHON=$PY runtime-libs` | rc 0; 4 archives built (default, debug, asan, alloc_track; ABI 23) | 2.0 s | `315-runtime-libs` |
| b | `PYTHONPATH=. $PY -m pytest -n8 -rA -W default lang/tests/driver/test_deploy_pex_scie.py tools/deploy tools/baton` | rc 0; **36 collected, 36 executed, 36 passed**, 0 failed, 0 skipped | 59.4 s | `315-gate` |
| c | `PYTHONPATH=. $PY -m pytest -n8 -rA -W default lang/tests/driver/test_trust_verify_package_cli.py lang/tests/driver/test_external_consumer.py lang/tests/driver/test_abi_version_stamp.py lang/tests/driver/test_match_by_ref_variant.py` | rc 1; **104 collected, 104 executed, 103 passed, 1 failed**, 0 skipped | 501.4 s | `315-driver` |
| d | `$PY tools/test-llvm/test_codegen.py "$TMPDIR/smoke.o"` | rc 0; IR printed; "Wrote object file to: …/smoke.o" (840 bytes) | 0.1 s | `315-llvmlite-smoke` |

The one failure, `lang/tests/driver/test_abi_version_stamp.py::test_build_info_survives_asan_link`, has
nothing to do with Python. Its first error is
`/usr/bin/ld: cannot find /usr/lib/llvm-19/lib/clang/19/lib/x86_64-pc-linux-gnu/libclang_rt.asan_static.a`
(and `libclang_rt.asan.a`): the image has no clang ASAN runtime, because `/usr/lib/llvm-19/lib/clang/19/lib/`
does not exist and no `libclang_rt.asan*` file is installed anywhere (`logs/asan-runtime-check.log`). I reran that one test on the image Python 3.13.5 with
`PYTHONPATH=. /opt/drift-venv/bin/python3 -m pytest -rA lang/tests/driver/test_abi_version_stamp.py::test_build_info_survives_asan_link`.
It fails the same way: 1 collected, 1 executed, 1 failed, with the same two `ld` errors
(`logs/313-asan-compare.log` / `.ledger.json`, 22.4 s). So it is an existing image limitation, not something 3.15
introduced, and it belongs with the ASAN lane the owner runs.

Deprecation and other warnings: both pytest runs used `-W default`. Neither printed a "warnings summary", and
neither log contains `DeprecationWarning` / `PendingDeprecationWarning` / `FutureWarning` / `SyntaxWarning`.
Most driver tests run driftc in subprocesses, where pytest does not see warnings, so I added one direct check
of driftc on the stdlib-heavy step-5 program. It was run as
`PYTHONPATH=$TMPDIR/src <py> -X dev -W always -m lang.driftc --stdlib-root stdlib --entry main::main examples/json/effective_drift_json_api.drift -o …`
and gave rc 0 and **0 warning lines** on 3.15.3 and on 3.13.5 (`logs/315-xdev-warnings`, `logs/313-xdev-warnings`).

**No new warnings on 3.15.**

## 4. The deploy bundle (driftc scie built on 3.15.3)

Run (b) built the deploy tree with `build_driftc_pex` / `build_drift_pex` from the module fixture
`_shared_deploy_dist`, one per xdist worker. pex 2.109.4 on 3.15 used science 0.21.0, which it downloaded into
`$PEX_ROOT/scies/0/science/0.21.0`; the warmed image cache only has 0.18.1. I copied gw0's tree
(`$DRIFT_TMP_ROOT/pytest/pytest-of-node/pytest-0/popen-gw0/pex_shared0/dist`) to `$TMPDIR/scie-dist`, so later
pytest runs could not rotate it away. Its `bin/driftc` has sha256 `75bebffd…9960` and `bin/drift` has
`f8d81e2f…cfc7` (full digests in the log). The scie bytes differ from the earlier rounds' builds because the
build is not byte-reproducible; the embedded Python archive is the same. I then checked it by hand with a clean
environment and an empty scie cache:
`env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin SCIE_BASE=$TMPDIR/scie-out/sciebase`. Every command and exit code:
`logs/315-scie-hello.log` (+ `.ledger.json`). Raw inspect output: `logs/315-scie-inspect-driftc.json`.

- **It runs.** `bin/driftc --version` printed `driftc 0.38.0 (ABI 23)` (rc 0), and `--help` shows argparse's
  `usage: python3.15 …/bin/driftc`.
- **It compiles hello.** `bin/driftc --stdlib-root $TMPDIR/src/stdlib --entry main::main $TMPDIR/src/examples/hello.drift -o $TMPDIR/scie-out/hello/hello`
  exited 0 and linked against the bundle's `lib/runtime/default/libdrift_rt_abi23.a`. The binary is 122,040
  bytes, and running it printed `hello, drift` (rc 0). I used `--stdlib-root` on purpose: the test fixture's
  bundled `lib/stdlib/std.dmp` is a test-signed package with only `std.testlib`. Without the flag, hello
  fails (rc 1) with `imported module 'std.console' not found`. That is a property of the fixture, not of
  Python, and it is in the same log.
- **It bundles 3.15.3**, checked two ways:
  1. `SCIE=inspect bin/driftc`: the lift manifest's `python-distribution` file is
     `cpython-3.15.3+20261215-x86_64-unknown-linux-gnu-install_only.tar.gz`, size 73,403,623, hash
     `77d546b24ce1aa47a12680ce41ed6daab65f55777fe56de6592a1bab71dbe49f`. That is the same archive, size and
     sha256 as section 1. The `configure` binding runs `{python-distribution}/python/bin/python3.15`.
     `SCIE=inspect bin/drift` names the same distribution file, size and hash.
  2. After the runs, the empty `SCIE_BASE` contains
     `77d546b2…e49f/cpython-3.15.3+20261215-…/python/bin/python3.15`, and running that interpreter with `-VV`
     prints `Python 3.15.3 (main, Dec 15 2026, 20:44:05) [Clang 23.1.3 ]`.

  For scope: the gate test `test_deploy_pex_scie.py` checks only that the scie's interpreter `major.minor`
  equals the build interpreter's (lines 755-765), and its link test compiles a generated program
  (lines 497-539), not `examples/hello.drift`. The two hand checks above cover the patch version, the exact
  archive, and hello.

## 5. Compile time (driftc from source, three runs each)

I timed `PYTHONPATH=$TMPDIR/src <py> -m lang.driftc --stdlib-root $TMPDIR/src/stdlib --entry main::main <src> -o <out>`
as wall clock, after one warm-up compile per combination. The runs alternated between the two Pythons. The
machine has 32 cores and nothing else of mine was running. Every compile exited 0. The log, with source
identity, both `-VV` strings and the medians, is `logs/timing.log` (+ `.ledger.json`); the raw numbers are in
`logs/results.tsv`.

| program | 3.13.5 (image, Debian build) runs → **median** | 3.15.3 (pbs) runs → **median** | change |
|---|---|---|---|
| `examples/hello.drift` | 24.44, 24.39, 24.46 → **24.44 s** | 22.79, 22.86, 22.73 → **22.79 s** | −6.8 % |
| `examples/json/effective_drift_json_api.drift` (std.json, std.core, std.console) | 24.30, 24.48, 24.51 → **24.48 s** | 22.85, 22.83, 22.85 → **22.85 s** | −6.7 % |

Both are dominated by compiling the stdlib from source, which is why hello and the JSON program take nearly the
same time. The comparison is not a pure interpreter-version comparison: the 3.13 side is Debian's build and the
3.15 side is python-build-standalone's PGO+LTO clang build. 3.15 is not slower. The earlier rounds measured
−5.8 % / −8.4 % and −6.5 % / −3.3 %, which is the same direction.

## 6. Inventory for phase 2: files that name a Python version

These are tracked files outside `work/`, excluding historical entries in `doc/history.md`. Hits like
`0.33.13` that only look like a Python version are excluded.

| file:line | what it says | phase-2 action (proposed) |
|---|---|---|
| `README.md:147` | prerequisite "Python 3.13+" | change to the new floor (3.15) and say where to get it |
| `doc/toolchain-build-workflow.md:79` | prerequisite "Python 3.13+"; `:100` `python3 -m venv .venv` | new floor; venv made from the chosen interpreter, not distro `python3` |
| `justfile:33` (`venv` recipe) | `python3 -m venv .venv`: whatever `python3` is on PATH (3.13 on host and image) | take the interpreter from a variable (e.g. `VENV_PYTHON`) pointing at the 3.15 install, or refuse when `python3` is below the floor |
| `tools/deps_check.py` | has no Python version check at all | add a floor check (`sys.version_info >= (3, 15)`) so a 3.13 `.venv` is reported |
| `tools/deploy/steps/pex.py:57-59, 103, 172` | `--scie-python-version` from the running interpreter's `major.minor` | no change needed: it follows the deploy Python and produced a 3.15 scie |
| `lang/tests/driver/test_deploy_pex_scie.py:755-756` | scie `major.minor` == build interpreter | no change needed: version-neutral |
| `tools/deploy/driftc-wrapper.sh:10` | comment "Prerequisites: Python 3.10+" (old bash wrapper) | stale either way: fix the comment, or delete the file if nothing installs it any more (check first) |
| `doc/perf-analysis-mypyc.md:9,11,34,184` | "Python 3.13", `apt install python3.13-dev` | dated analysis; update the install hint (pbs ships `Python.h`) or label it as a 3.13-era record |
| `lang/tests/ownership_corpus/reviewed-baseline/fingerprint.json:73-76`, `metadata.json:4` | baseline recorded on host `.venv` 3.13.7 (`cache_tag cpython-313`) | a Python switch changes the toolchain fingerprint composite. The baseline must be re-observed after the switch (owner: `just ownership-corpus-verify` / promote). It already names `libdrift_rt_abi22`, so it is stale regardless |
| `lang/tests/tools/test_drift_corpus_check.py:273,454` | literal `"python": "3.13.7"` in fixtures | test data only, version-neutral: no change needed |
| `tools/baton/verify.sh:11,33,49`, `justfile:6` | `/opt/drift-venv` (no version) | no change, provided the image rebuild (phase 3) makes `/opt/drift-venv` from 3.15 and warms `/opt/drift-pex-root` with `--scie-python-version 3.15` (and science 0.21.0) |
| image Dockerfile | not in this repository; FINDING.md records it as `drift-lang-claude:5` with Debian `python3` and the pex cache warmed with `--scie-python-version 3.13` | phase 3 (owner) |

No CI config, `pyproject.toml`, `python_requires` or `.python-version` file exists in the tree.

## Report

### Go / no-go: **GO**

- Every pin in `requirements.txt` installs from a cp315 (or pure or abi3) wheel on 3.15.3. Nothing is built
  from source and no pin has to change.
- The gate passes on 3.15.3: runtime-libs rc 0, pytest 36/36.
- The named driver tests pass, 103/104. The only failure is the image's missing clang ASAN runtime, and it
  fails the same way on 3.13.5.
- The llvmlite 0.50.0 smoke passes.
- The driftc scie built on 3.15.3 runs, compiles and links hello (the program prints `hello, drift`), and
  bundles exactly the pbs 3.15.3 archive (sha256 `77d546b2…e49f`).
- No new deprecation or syntax warnings appeared.
- Compile time is about 7 % faster (3–8 % across all rounds).

Residual risk, because only the declared subset ran here: the full suite (memcheck, ASAN, perf), the ownership
corpus and a signed `just deploy` have not been run on 3.15. Those are the owner's wide checks below.

### Fixes phase 2 needs (proposals, not made here)

1. `justfile` `venv` recipe: it builds `.venv` from `python3` on PATH, which is 3.13 on both host and image.
   Let it take the interpreter from a variable that defaults to the chosen 3.15 install, or make it refuse below
   3.15.
2. `tools/deps_check.py`: add a Python floor check, so a leftover 3.13 `.venv` fails `just deps-check` clearly
   instead of quietly building 3.13 scies.
3. `README.md:147` and `doc/toolchain-build-workflow.md:79`/`:100`: change the floor from 3.13+ to 3.15+ and
   document the source (pbs install_only, sha256-pinned) and how to make the venv from it.
4. `requirements.txt` (decision): pin the unpinned per-version transitive cffi (2.1.1 resolved on 3.15), and
   possibly pycparser 3.12 and execnet 2.1.2. Then the 3.15 resolution is reproducible like the other pins.
   tomli and exceptiongroup are backports that are unused on ≥ 3.11 and could be dropped. This is optional and
   needs its own owner ruling.
5. `tools/deploy/driftc-wrapper.sh:10`: fix or remove the stale "Python 3.10+" comment; check first whether
   anything still installs it.
6. `doc/perf-analysis-mypyc.md`: update the `python3.13-dev` hint, or mark the document as a 3.13-era record.
7. Version ruling for phase 2: changing the bundled CPython of the deployed `driftc`/`drift` and the
   prerequisite is user-visible. Under AGENTS.md that is a minor bump (`0.39.0`). The runtime ABI is unchanged.
   This is for the owner to rule; no bump was made here.
8. After the switch, re-observe the ownership-corpus baseline (fingerprint `python` and `cache_tag` change).
9. Phase 3 image: build `/opt/drift-venv` from 3.15.3 and warm `/opt/drift-pex-root` with
   `--scie-python-version 3.15`. pex then fetches the same pbs archive plus science 0.21.0, so gate runs do not
   hit the network for them.

### Where the host and the image should get 3.15

Checked 2026-12-23:

- Ubuntu 25.10 (questing): packages.ubuntu.com lists `python3.15` only for later series ("stonking",
  "tenacious"). The deadsnakes PPA has no questing dist (it has noble, resolute, …).
- Debian 13 (trixie): packages.debian.org lists `python3.15` only in forky, sid and experimental, not trixie or
  trixie-backports.

**Recommendation: use python-build-standalone `install_only` for both host and image, pinned by release tag and
sha256** (3.15.3, `20261215`, `77d546b2…e49f`). This is the same CPython build that pex puts into the deployed
scies, so the build, test and shipped interpreters are the same bytes. It was shown working here: it makes a
venv, all wheels install, and it includes headers, ssl and sqlite. Install it into a fixed prefix, e.g.
`/opt/python/3.15.3` (image) and `/opt/python/3.15.3` or `~/.local/python/3.15.3` (host), and make
`.venv` / `/opt/drift-venv` from it. Drawbacks: there are no distro security updates, so the owner bumps the
tag and sha256 by hand, and pbs builds use clang and a static OpenSSL, which does not matter for this
toolchain. A distro or deadsnakes package is not available for either OS, and building CPython from source
is the costlier fallback.

### Owner host commands (wide checks on 3.15.3, Ubuntu 25.10)

Save the script below (also attached as `py315-wide-checks.sh`, the same bytes) and run it as
`CHECKOUT=<path to the drift-lang checkout> sh py315-wide-checks.sh`. `PREFIX` defaults to
`~/.local/python/3.15.3`. It needs `curl`, `sha256sum`, `tar`, GNU `mv` (for `-T`) and `just` on PATH.

What it guarantees:

- It stops on any setup error (`set -eu`). The download uses one explicit file name with `curl -o`, and the
  sha256 check and `tar` use that same name. The `+` / `%2B` mismatch of `curl -O` cannot happen.
- The interpreter is unpacked into `$PREFIX.partial`, and only renamed to `$PREFIX` after extraction
  succeeds. A failed sha256 check stops before anything is unpacked, and before the venv is touched.
- Before any side effect, it makes every path absolute and canonical. `PREFIX` must be absolute and may not
  contain `.`, `..` or empty components. Symlinks in its longest existing ancestor are resolved. `CHECKOUT` is
  resolved with `cd -P`, so a relative `CHECKOUT` such as `drift-lang` is taken from the starting directory.
  The swap, the venv creation and the restore all use the same absolute `$CHECKOUT/.venv` and
  `$CHECKOUT/.venv-3.13`.
- It refuses to start, and touches nothing (no download, no `PREFIX` install, no venv move), in these cases:
  - `PREFIX` is relative, is `/`, or has a `.`, `..` or empty component.
  - `PREFIX` or `PREFIX.partial` **overlaps** `.venv` or `.venv-3.13`: it is the same path, inside one of
    them, or contains one of them (for example `PREFIX=$CHECKOUT/.venv-3.13`, `PREFIX=$CHECKOUT`, or a
    symlinked spelling of either).
  - The checkout cannot be entered, or `.venv` is not a real venv directory (no `pyvenv.cfg`, or a symlink).
  - `.venv-3.13` already exists.
- Right before the swap it checks again that nothing is at `.venv-3.13`, because the install may have created
  paths. The swap is `mv -T`, which renames onto the target path itself. It never moves the source *into* an
  existing directory. After the move it checks that `.venv` is gone and `.venv-3.13/pyvenv.cfg` exists.
- The restore trap is installed only after that move succeeds, so the only `.venv` it removes is the new
  3.15 one. The trap runs on every exit, including errors, Ctrl-C and TERM. It puts the 3.13 venv back with
  `mv -T`, and only when `.venv-3.13` is still a venv. Otherwise it prints that the 3.13 venv was **not**
  restored; it never claims a restore it did not make.
- The wide checks run one after another even if one fails. The exit codes are printed at the end, and the
  script exits non-zero if any check failed.
- The deploy check is optional and runs only when `DRIFT_SIGN_KEY_FILE` is set. `just deploy` refuses without
  a signing key (`justfile:613-620`, `tools/deploy/deploy.py:86-101`). Prerequisite:
  `DRIFT_SIGN_KEY_FILE` must name the host's provisioned deploy key file (base64-encoded 32-byte Ed25519
  seed). The recipe uses it for the author prepublish (`deploy-prepublish-stdlib-author`, which writes
  `build/release-sidecars/`) and for the certifier claim. With it unset, the script prints
  `deploy rc=skipped`. The deploy goes to a fresh `mktemp -d` destination, never the host's normal deploy
  root, which stays on 3.13 until phase 2.

Corrections from review:

- First review: the first version accepted a relative `CHECKOUT`, `cd`'d into it and then used
  `"$CHECKOUT/.venv-3.13"` in the trap, which a relative path resolves inside the checkout. A relative
  `PREFIX` changed meaning after the `cd` in the same way, and the `.venv` guards ran only after the install.
  Fixed in the second version.
- Second review: the second version accepted an absolute `PREFIX` equal to `$CHECKOUT/.venv-3.13` while that
  path was absent. The install then created `.venv-3.13`, the plain `mv .venv .venv-3.13` nested the 3.13 venv
  inside it as `.venv-3.13/.venv`, and the trap moved the whole interpreter install to `.venv` and printed
  "restored". The old venv ended up at `.venv/.venv`. This version fixes it with the overlap refusal, the
  recheck before the swap, `mv -T`, and the `pyvenv.cfg` checks described above.

Testing. The script was tested with `test-owner-script.sh` (attached), run under both `dash` and `bash`. Each
case is run from the checkout's parent directory with `CHECKOUT=drift-lang`. The harness makes a throwaway tree
under `$TMPDIR` for each case. That tree holds the real `.venv` (`pyvenv.cfg` plus marker `orig-313`), and
decoys at `drift-lang/drift-lang/.venv` and `drift-lang/drift-lang/.venv-3.13`.

These parts are real: `sha256sum`, `tar`, `mv`, the pbs 3.15.3 archive from section 1, `python -m venv` on
the installed interpreter, and `pip install` (offline, with an empty `requirements.txt`). These are stubs:
`curl` (it copies the archive to the `-o` path or fails, and records every call), `just`, `./run-all-tests.sh`
and `tools/test-llvm/test_codegen.py`.

Logs: `logs/owner-script-test-dash.log` and `logs/owner-script-test-bash.log`. Result: **19/19 cases pass in
both shells.**

| Case | Expected exit | Checked |
| --- | --- | --- |
| success, fresh install | 0 | `.venv` is `orig-313`, no `.venv-3.13`, decoys untouched, "restored" printed, `PREFIX` is 3.15.3, no `.partial`, wide checks ran, deploy skipped |
| success, `PREFIX` already installed | 0 | no download; venv restored |
| setup failure (`pip install` fails) | ≠0 | venv and decoys untouched, "restored" printed |
| a wide check fails (suite rc 3) | 1 | `rc=3` reported, venv restored |
| TERM during the suite | 130 | venv restored |
| relative `PREFIX=py` | 1 | no download, nothing created, venv and decoys untouched |
| **`PREFIX=$CHECKOUT/.venv-3.13` (absent)**: the reviewer's case | 1 | no download, no `.venv-3.13`, no nested `.venv`, venv untouched |
| `PREFIX=$CHECKOUT/.venv-3.13/py` | 1 | same |
| `PREFIX=$CHECKOUT/.venv` / `$CHECKOUT/.venv/py` | 1 | same |
| `PREFIX=$CHECKOUT` (contains both venvs) | 1 | same |
| `PREFIX=<symlink to checkout>/.venv-3.13` | 1 | same (the symlink is resolved) |
| `PREFIX=$CHECKOUT/x/../.venv-3.13` and `$CHECKOUT//.venv-3.13` | 1 | same (refused spellings) |
| missing `.venv` | 1 | no download, `PREFIX` not created, no `.venv-3.13` |
| existing `.venv-3.13` | 1 | no download, `PREFIX` not created, both unchanged |
| checkout does not exist | 1 | no download, `PREFIX` not created |
| download fails | ≠0 | curl was called, venv and decoys untouched, no `PREFIX` or `.partial` |
| `.venv-3.13` appears during the install (the curl stub creates it) | 1 | the recheck refuses, "appeared before the swap" is printed, the venv is not moved or nested, no restore is claimed |

The same harness run against the second version, which was the script in the previous proposal, fails 7 of
the 19 cases in both shells (`logs/owner-script-test-previous-version-{dash,bash}.log`). They are:

- the reviewer's case, and `PREFIX` inside the backup path, through a symlink, with `..` and with `//`. In
  each, the 3.13 venv is nested and the trap still prints "restored".
- `PREFIX` inside `.venv`: the interpreter is downloaded and installed into the 3.13 venv.
- the race case: the venv is moved into the directory that appeared. In the reviewer's case the log
shows the exact failure the review describes: after "restored the 3.13 .venv", `.venv` holds the interpreter
(`bin include lib share`) and the 3.13 venv is at `.venv/.venv`.

The real `run-all-tests.sh`, `just ownership-corpus-verify` and `just deploy` were not run here, by the brief's
rules.

```sh
#!/bin/sh
# Wide checks for the Python 3.15.3 probe (Job 00E), owner host (Ubuntu 25.10, GNU coreutils).
# Usage: CHECKOUT=~/src/drift-lang sh py315-wide-checks.sh
# Stops on any setup error. The 3.13 .venv is moved aside and always restored on exit.
set -eu
unset CDPATH
CHECKOUT=${CHECKOUT:?set CHECKOUT to the drift-lang checkout}
PREFIX=${PREFIX:-$HOME/.local/python/3.15.3}
PBS_TAG=20261215
PBS_FILE=cpython-3.15.3+20261215-x86_64-unknown-linux-gnu-install_only.tar.gz
PBS_URL=https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_TAG/cpython-3.15.3%2B20261215-x86_64-unknown-linux-gnu-install_only.tar.gz
PBS_SHA256=77d546b24ce1aa47a12680ce41ed6daab65f55777fe56de6592a1bab71dbe49f

die() { echo "error: $*" >&2; exit 1; }
# canon PATH: absolute path with symlinks resolved in its longest existing ancestor; the part that does not
# exist yet is appended as written. ".", ".." and empty components are refused so the result is literal.
canon() {
	case $1 in /*) ;; *) return 1 ;; esac
	case $1 in *//*) return 1 ;; esac
	case /$1/ in */./*|*/../*) return 1 ;; esac
	c_head=${1%/}; c_tail=
	while [ -n "$c_head" ] && [ ! -d "$c_head" ]; do
		c_tail=/${c_head##*/}$c_tail
		c_head=${c_head%/*}
	done
	c_head=$(cd -P -- "${c_head:-/}" && pwd -P) || return 1
	printf '%s\n' "${c_head%/}$c_tail"
}
# overlaps A B: true if A and B are the same path or one contains the other.
overlaps() {
	case $1/ in "$2"/*) return 0 ;; esac
	case $2/ in "$1"/*) return 0 ;; esac
	return 1
}
# absent PATH: nothing (not even a dangling symlink) is at PATH.
absent() { [ ! -e "$1" ] && [ ! -L "$1" ]; }

# 0. Checks before any side effect. All paths become absolute and canonical here, so the swap and the restore
#    use the same directories wherever the script was started from.
PREFIX_GIVEN=$PREFIX
case $PREFIX in /*) ;; *) die "PREFIX must be an absolute path (got '$PREFIX_GIVEN')" ;; esac
PREFIX=$(canon "$PREFIX") || die "PREFIX must be an absolute path without ., .. or empty components (got '$PREFIX_GIVEN')"
[ "$PREFIX" != / ] || die "PREFIX must not be /"
CHECKOUT=$(cd -P -- "$CHECKOUT" && pwd -P) || die "cannot enter the checkout"
VENV=$CHECKOUT/.venv
BACKUP=$CHECKOUT/.venv-3.13
[ -d "$VENV" ] && [ ! -L "$VENV" ] && [ -f "$VENV/pyvenv.cfg" ] || die "$VENV is not a venv directory; nothing to keep for rollback"
absent "$BACKUP" || die "$BACKUP already exists; resolve it by hand"
for p in "$PREFIX" "$PREFIX.partial"; do
	for q in "$VENV" "$BACKUP"; do
		! overlaps "$p" "$q" || die "PREFIX $PREFIX overlaps $q; install the interpreter outside the checkout venvs"
	done
done

# 1. Install pbs CPython 3.15.3 into $PREFIX (sha256-checked; skipped if already there)
if [ ! -x "$PREFIX/bin/python3" ]; then
	absent "$PREFIX" || die "$PREFIX exists but has no bin/python3; remove it by hand"
	absent "$PREFIX.partial" || die "$PREFIX.partial exists; remove it by hand"
	dl=$(mktemp -d)
	curl -fL -o "$dl/$PBS_FILE" "$PBS_URL"
	echo "$PBS_SHA256  $dl/$PBS_FILE" | sha256sum -c -
	mkdir -p "$(dirname "$PREFIX")"
	mkdir "$PREFIX.partial"
	tar -C "$PREFIX.partial" --strip-components=1 -xzf "$dl/$PBS_FILE"
	absent "$PREFIX" || die "$PREFIX appeared during the install; left the unpacked tree in $PREFIX.partial"
	mv -T "$PREFIX.partial" "$PREFIX"
	rm -rf "$dl"
fi
"$PREFIX/bin/python3" -c 'import sys; assert sys.version_info[:3] == (3, 15, 3), sys.version; print(sys.version)'

# 2. Swap the checkout venv; the original is kept as .venv-3.13 and restored by the trap.
#    The install above may have created paths, so the backup is checked again right before the move, and
#    mv -T renames onto the path itself: it never moves the source into an existing directory.
cd "$CHECKOUT"
absent "$BACKUP" || die "$BACKUP appeared before the swap; nothing was moved"
mv -T "$VENV" "$BACKUP"
restore() {
	# Reached only after the move above succeeded, so $VENV (if any) is the new 3.15 venv.
	if [ -f "$BACKUP/pyvenv.cfg" ] && [ ! -L "$BACKUP" ]; then
		rm -rf "$VENV"
		mv -T "$BACKUP" "$VENV"
		echo "restored the 3.13 .venv"
	else
		echo "error: $BACKUP is missing or not a venv; the 3.13 .venv was NOT restored" >&2
	fi
}
trap restore EXIT
trap 'exit 130' INT TERM HUP
absent "$VENV" && [ -f "$BACKUP/pyvenv.cfg" ] || die "the venv swap did not leave $BACKUP as the 3.13 venv"
"$PREFIX/bin/python3" -m venv "$VENV"
"$VENV/bin/python3" -m pip install -r requirements.txt
just deps-check
smoke=$(mktemp -d)
"$VENV/bin/python3" tools/test-llvm/test_codegen.py "$smoke/smoke-315.o"
rm -rf "$smoke"

# 3. Wide checks: each runs even if an earlier one fails; exit codes reported at the end
rc_suite=0; rc_corpus=0; rc_deploy=skipped
./run-all-tests.sh || rc_suite=$?            # perf, then `just test` under memcheck and ASAN
just ownership-corpus-verify || rc_corpus=$? # expect a toolchain-fingerprint move (python 3.13.7 -> 3.15.3)
# Optional deploy: `just deploy` refuses without a signing key. It needs DRIFT_SIGN_KEY_FILE (base64 32-byte
# Ed25519 seed, the host's provisioned deploy key) for the author prepublish and the certifier claim.
if [ -n "${DRIFT_SIGN_KEY_FILE:-}" ]; then
	dest=$(mktemp -d)/drift-315-deploy
	rc_deploy=0
	{ just deploy -- --dest "$dest" && "$dest/bin/driftc" --version && SCIE=inspect "$dest/bin/driftc" | grep -F "$PBS_FILE"; } || rc_deploy=$?
	echo "deploy tree: $dest"
fi
echo "run-all-tests.sh rc=$rc_suite; ownership-corpus-verify rc=$rc_corpus; deploy rc=$rc_deploy"
[ "$rc_suite" = 0 ] && [ "$rc_corpus" = 0 ] && { [ "$rc_deploy" = 0 ] || [ "$rc_deploy" = skipped ]; }
# 4. On exit the trap restores the 3.13 .venv (until phase 2 lands).
```

## Evidence and scope

- Changed paths: `work/finding-python-upgrade/PROGRESS.md` only.
- Source identity: every ledger names checkout HEAD `feff5f3d` (tree in the ledger), the run copy's HEAD, an
  empty `git diff --stat 689abcbf HEAD -- . ':!work'` and no tracked changes. The final candidate differs from
  `feff5f3d` only in this file, so these measurements apply to it unchanged. The final gate ran on the final
  candidate bytes (below).
- Attached with this correction, all produced in this round:
  - `logs/fetch-python`, `logs/python-setup`, `logs/pip-install` (section 1 and 2);
  - `logs/315-runtime-libs`, `logs/315-gate` (36/36), `logs/315-driver` (104 collected and executed, 103
    passed, 1 failed) and `logs/315-llvmlite-smoke` (section 3);
  - `logs/313-asan-compare` and `logs/asan-runtime-check` (the ASAN failure on 3.13.5 and the missing clang
    runtime);
  - `logs/315-xdev-warnings` and `logs/313-xdev-warnings`;
  - `logs/315-scie-hello` and `logs/315-scie-inspect-driftc.json` (section 4);
  - `logs/timing` and `logs/results.tsv` (section 5);
  - `logs/owner-script-test-{dash,bash}.log` (this script) and
    `logs/owner-script-test-previous-version-{dash,bash}.log` (the previous proposal's script);
  - `logs/verify-final` (the declared gate, `sh tools/baton/verify.sh`, on the image Python, run on a copy of
    the final candidate under `$TMPDIR`);
  - `py315-wide-checks.sh` (the same bytes as the script above) and `test-owner-script.sh`.
  Each `logs/<name>` is a `.log` plus a `.ledger.json`.
- Scratch was created as described at the top of this file (pbs tag `20261215`, the checkout copy, a venv made
  from the pbs interpreter, test temp trees under `$DRIFT_TMP_ROOT`). It is not kept.
- Not run, by the brief's rules: the full suite, the memcheck and ASAN lanes, the ownership corpus and a
  signed deploy. They are listed above for the owner.

# Progress: Python upgrade, phase 2 (the switch to CPython 3.15, 0.39.0)

Implementer-owned. Written for the Job that replaces 00F (brief: `JOB-switch.md`). Source: `bc2fdf95`. Run
2026-12-23 in the worker image (image v6: `/opt/drift-venv` is python-build-standalone 3.15.3, `Python 3.15.3
(main, Dec 15 2026, 20:44:05) [Clang 23.1.3 ]`). Owner rulings applied as written in `JOB-switch.md`; the Job
inbox and the ruling history were empty.

## Phase-1 "fixes phase 2 needs", revalidated against `bc2fdf95`

All still applied: `just venv` used `python3` on PATH; `tools/deps_check.py` had no Python check; the deploy
bundled whatever `major.minor` ran it; the docs said "Python 3.13+"; `driftc-wrapper.sh` said "Python 3.10+";
`doc/perf-analysis-mypyc.md` named `python3.13-dev`. Nothing in the tree imports `tomli` or `exceptiongroup`
(`git grep`), and pytest 9.2.0 requires them only below 3.11 (`exceptiongroup>=1; python_version < "3.11"`,
`tomli>=2; python_version < "3.11"`, from its installed metadata). cryptography 51.0.1 requires
`cffi>=2.1.1` on 3.15.

## What changed

- **One floor.** `lang/versions.py`: `PYTHON_FLOOR = (3, 15)` and `PYTHON_FLOOR_SOURCE` (where to get it; the
  refusals print it). `from __future__ import annotations` added so the module still imports on an old Python
  that is about to be refused.
- **`just deps-check`** (`tools/deps_check.py`): `python_floor_problem()` runs first in `main()`, before clang,
  pkg-config or the compile; below the floor it fails with the found version, the interpreter path, the floor and
  the source. New `--python-only` runs only that check (`just venv` and `just deploy` use it).
- **`just venv`**: new `VENV_PYTHON` variable, default `python3.15` (the name distro, deadsnakes and pbs installs
  all provide). A missing `.venv` is made from it only if it exists and passes `deps_check.py --python-only`;
  otherwise the recipe refuses with a message naming `VENV_PYTHON` and README "Prerequisites". An existing
  `.venv` that fails the floor check is refused and left in place (no `rm -rf` from the recipe; the message says
  to remove it and rerun), instead of the old path that would reinstall requirements into it.
- **The deploy**: `require_python_floor()` in `tools/deploy/steps/pex.py`, called
  - by `deploy.py` right after argument parsing, before the key check, metadata, runtime archives or PEX;
  - at the top of `build_driftc_pex` / `build_drift_pex`, before pex runs, so the other entry points (the
    `justfile` pex-e2e recipe, tests) are covered too;
  - and `just deploy` runs `deps_check.py --python-only` on `.venv` before `deploy-prepublish-stdlib-author`,
    which would otherwise build and sign the stdlib first.
  `detect_python_version()` is unchanged: a 3.15 interpreter still bundles 3.15.
- **`requirements.txt`**: `cffi==2.1.1`, `pycparser==3.12`, `execnet==2.1.2` added (each the latest release on
  PyPI, `pip index versions`, 2026-12-23; the same versions the image venv resolved); `tomli` and
  `exceptiongroup` removed. A fresh venv from the image's 3.15.3 installs exactly the 15 pins plus pip, and
  `pip check` reports no broken requirements (checked by hand under `$TMPDIR`, not kept).
- **Docs**: `README.md` and `doc/toolchain-build-workflow.md` give the floor, say neither Ubuntu 25.10 nor
  Debian 13 packages 3.15, give the pbs download (URL, file name, sha256 check, unpack to
  `$HOME/.local/python/3.15.3`) and `just VENV_PYTHON=... venv`; `python3-venv` is dropped from the
  prerequisites (pbs ships `venv`). `doc/perf-analysis-mypyc.md` is labelled a 3.13-era record and its
  `python3.13-dev` hint says pbs 3.15 ships `Python.h`.
- **`tools/deploy/driftc-wrapper.sh`**: nothing installs it (no reference in `tools/deploy/steps`, `deploy.py` or
  the `justfile`; `bin/driftc` is the PEX scie). Only two existing tests mention it, in a docstring and an
  assertion message (`lang/tests/driver/test_deploy_runtime_readonly.py:127,236`). Deleting it would mean
  editing those existing tests, which AGENTS.md reserves for an explicit OK, so I fixed the comment
  ("Python 3.15+ (the toolchain floor, lang/versions.py PYTHON_FLOOR)") and leave the deletion to the owner.
- **Version**: `DRIFTC_VERSION` 0.38.0 → 0.39.0; `DRIFT_RT_ABI_VERSION` stays 23. `doc/history.md` entry with
  the migration (install 3.15, `rm -rf .venv`, `just VENV_PYTHON=... venv`, redeploy, re-observe the
  ownership-corpus baseline).

Not changed: `lang/tests/driver/test_deps.py` (it runs the whole deps-check, which needs pkg-config; the owner runs
it), clang/LLVM, the worker image, the ownership-corpus baseline.

## Regressions: `tools/deploy/test_python_floor.py` (21 tests after correction 1; 19 in the first proposal)

In `tools/deploy` so the declared gate collects them. A stand-in interpreter (a `sh` wrapper that runs the test
interpreter with a `sitecustomize` setting `sys.version_info` to a chosen version, and records each invocation)
stands for an old Python.

- deps-check: 3.13 and 3.14 refused by the full `deps_check.py` (one `deps-check:` line, so nothing after the
  floor ran); `--python-only` refuses 3.13 and accepts 3.15, 3.16, 4.0.
- deploy: `deploy.py` under 3.13 exits 1 with the floor message, prints no `[deploy]` line and creates nothing
  under `--dest`'s parent; `build_driftc_pex` / `build_drift_pex` under a patched `sys.version_info` 3.13 raise
  `SystemExit(1)` without running pex (patched `subprocess.run` asserts) or creating `dist`;
  `require_python_floor()` accepts 3.15.3 and 3.16.0; `just deploy` with a 3.13 `.venv` fails on the floor before
  the prepublish step (no `DRIFT_SIGN_KEY_FILE` complaint, no `build/`, the only recipe call to the venv Python
  is the floor check).
- venv: `VENV_PYTHON` defaults to `python3.15`; a 3.13 `VENV_PYTHON` is refused and no `.venv` is made; a missing
  one is refused; a 3.15 one is accepted and asked for `-m venv .venv` (the stand-in fails that step on purpose,
  so no real venv is built); an existing 3.13 `.venv` is refused, left untouched, and nothing is installed.
- `PYTHON_FLOOR == (3, 15)`; the stand-in really reports the chosen version, and records and refuses `-m venv`
  (exit 3) and `-m pip` (exit 4) before exec, so no test can reach pip in the interpreter running pytest.

The `venv`/`deploy` tests copy the `justfile` into a temp checkout with `lang/` and `tools/` symlinked to the real
tree. The recorded calls ignore `tools/pytest_jobs.py`: the `justfile` runs `.venv/bin/python3
tools/pytest_jobs.py` at parse time for `PYTEST_AUTO_JOBS`.

## Verification (attachments `logs/`, each with `.log` and `.ledger.json`)

Runs were sequential, in copies under `$TMPDIR` so the gate's `build/runtime_libs` and pytest cache stayed out of
the checkout: the base is `git archive bc2fdf95` (tree `b812714b…`, equal to `bc2fdf95^{tree}`); the candidate is
`cp -a` of the checkout, `diff -r -x .git` identical to it at run time. Environment: as `tools/baton/verify.sh`
sets it (`PEX_ROOT`, `XDG_CACHE_HOME`, `DRIFT_TMP_ROOT` under `$TMPDIR`), pytest `-n8`, 32 cores.

| run | command | result | duration |
|---|---|---|---|
| `base-gate` | `sh tools/baton/verify.sh lang/tests/driver/test_deploy_pex_scie.py -rA --junitxml=…` on base | rc 0; 36 collected, 36 executed, 36 passed, 0 skipped | 63.0 s |
| `base-plus-new-regressions` | the new test file on base | rc 1; collection error: base `lang.versions` has no `PYTHON_FLOOR` | 0.9 s |
| `base-plus-new-regressions-literal-floor` | the same file with that import replaced by `PYTHON_FLOOR = (3, 15)` (`base-variant-test_python_floor.py`) on base | rc 1; 19 collected, 19 executed, 2 passed, 17 failed: every behaviour test fails on base; the two passing are the constant and the stand-in self-check | 1.6 s |
| `candidate-gate` | `sh tools/baton/verify.sh lang/tests/driver/test_deploy_pex_scie.py -rA --junitxml=…` on the candidate | rc 0; **55 collected, 55 executed, 55 passed, 0 failed, 0 skipped** (the 36 above plus the 19 new) | 58.7 s |
| `candidate-driftc-version` | `PYTHONPATH=. /opt/drift-venv/bin/python3 -m lang.driftc --version` | `driftc 0.39.0 (ABI 23)` | 0.5 s |

The gate builds the driftc/drift scies on the image's 3.15.3 and checks that the scie's interpreter `major.minor`
equals the build interpreter's, so it covers "3.15 ships 3.15". After these runs only this file changed
(`work/` only); no code or test byte differs from what was tested.

## Owner host commands (on a host with 3.15)

```sh
# 1. CPython 3.15.3 and a fresh .venv (README "Prerequisites" has the download and sha256 check)
rm -rf .venv && just VENV_PYTHON="$HOME/.local/python/3.15.3/bin/python3" venv
just deps-check
# 2. the floor regressions and the deps smoke the image cannot run (no pkg-config there)
PYTHONPATH=. ./.venv/bin/python3 -m pytest -v tools/deploy/test_python_floor.py lang/tests/driver/test_deps.py
# 3. full suite
./run-all-tests.sh
# 4. signed deploy to a fresh destination, then check the bundled CPython.
#    Needs DRIFT_SIGN_KEY_FILE already exported (the host's provisioned base64 32-byte Ed25519 seed file).
: "${DRIFT_SIGN_KEY_FILE:?export DRIFT_SIGN_KEY_FILE first}"
dest=$(mktemp -d)/drift
just deploy -- --dest "$dest"
"$dest/bin/driftc" --version                      # driftc 0.39.0 (ABI 23)
SCIE=inspect "$dest/bin/driftc" | grep -F cpython-3.15.3+20261215
echo "deploy tree: $dest"
# 5. ownership corpus: the baseline fingerprint records Python 3.13.7; re-observe on 3.15, then promote
just ownership-corpus-verify
just ownership-corpus-promote
```

Optional: with the old 3.13 `.venv` kept aside, `just venv` and `just deps-check` should both refuse it.

## Open, for the owner

- `typing_extensions==4.16.0` stays pinned: cryptography needs it only below 3.11 and nothing in the tree imports
  it, so it is in the same position as tomli/exceptiongroup, but the ruling named only those two.
- `tools/deploy/driftc-wrapper.sh` is dead (see above); deleting it needs the two test-text edits.
- The cross-team release announcement (AGENTS.md "Announcements") is the host's to publish; not done here.

## Correction 1 (review of the first proposal, checkpoint `e2b907d7`)

1. Stand-in isolation. The stand-in `python3` (`tools/deploy/test_python_floor.py` `_WRAPPER`) now records and
   refuses `-m pip` (exit 4) as well as `-m venv` (exit 3) before it execs the test interpreter, so a regressed
   recipe cannot upgrade or install into the environment running pytest. New self-check
   `test_stand_in_refuses_venv_and_pip[venv-3|pip-4]`: nothing is printed, the call is logged.
   `test_venv_refuses_existing_venv_below_floor` keeps its assertion that the only recorded call is the floor
   check (no install attempted). Mutation check (`logs/mutant-existing-venv-guard-removed.log`, a `git archive
   e2b907d7` copy under `$TMPDIR` with the candidate test file and the existing-venv `elif` guard deleted from the
   `justfile`): the recipe reaches `-m pip install --upgrade pip`, the stand-in refuses it, `just` fails with exit
   code 4 and the test fails; `/opt/drift-venv` `pip --version` and `pip freeze` digest were identical before and
   after.
2. Owner host commands, step 4: requires an already exported `DRIFT_SIGN_KEY_FILE` (`${…:?}` check), saves the
   destination in `dest`, and reuses it for `just deploy -- --dest`, `driftc --version` and `SCIE=inspect`, as in
   the phase-1 owner script. `bash -n` parses the block.
3. README.md and `doc/toolchain-build-workflow.md`: download, `sha256sum -c`, `mkdir` and `tar` are chained with
   `&&`. Checked by running the block with the download replaced by a bogus file: `sha256sum` fails, rc 1, and no
   install directory is created.

Verification, sequential, on `/opt/drift-venv` (CPython 3.15.3), `tools/baton/verify.sh` with `-n8`:

| run | command | result | duration |
|---|---|---|---|
| `base-gate` | `sh tools/baton/verify.sh lang/tests/driver/test_deploy_pex_scie.py -rA --junitxml=…` on a `git archive e2b907d7` copy | rc 0; 55 collected, 55 executed, 55 passed, 0 skipped | 61 s |
| `candidate-gate` | the same, in this checkout (correction 1) | rc 0; **57 collected, 57 executed, 57 passed, 0 failed, 0 skipped** (55 + the two stand-in self-checks) | 58 s |
| `mutant-existing-venv-guard-removed` | `pytest -v tools/deploy/test_python_floor.py -k "existing_venv or stand_in"` on the mutant copy | rc 1; 4 selected, 3 passed, 1 failed (the intended failure, recipe exit 4 on the refused pip) | <1 s |

Changed paths in this correction: `tools/deploy/test_python_floor.py`, `README.md`,
`doc/toolchain-build-workflow.md`, `work/finding-python-upgrade/PROGRESS.md`.

State: awaiting review.
