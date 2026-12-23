# Progress: LLVM upgrade, phase 1 (Job 00D) — compatibility probe

Implementer-owned. Probe run 2026-12-23 in the Baton worker image (Debian, image clang 19.1.7, binutils `ld`, no
`ld.gold`, no `gdb`), source `689abcbf` (driftc 0.38.0, runtime ABI 23). Nothing in the tree, the image or the gate
was switched. Logs and JUnit ledgers are attached to the Job handoff (`attachments/logs/`), not kept here.

## LLVM release probed

- Release: **LLVM 23.1.8** (`llvmorg-23.1.8`, published 2026-12-15, `prerelease: false`). It is the latest
  non-rc release in the llvm-project GitHub releases list on 2026-12-23 (23.1.0 … 23.1.8 after 23.1.0-rc3).
- Asset: `LLVM-23.1.8-Linux-X64.tar.zst` (1 196 156 092 bytes), from
  `https://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.8/`.
- sha256: `d14d3b1a4aa77813d489e79ea27c9dd8f9d560f6be416ece307dffaf8e3a4c0b` (computed on download; equals the
  `digest` GitHub publishes for the asset). The `.tar.xz` asset of the same release has the
  published digest `086f7f95f2273575072ad9adaabb5336eaa81ea3a9636543c08ef956de4e3d9e` (not downloaded here).
- Unpacked under `$TMPDIR/llvm23/LLVM-23.1.8-Linux-X64` (no `zstd` binary in the image; streamed through the venv's
  `zstandard` with `max_window_size=2**31`, the frame needs a large window). Kept: `bin/` clang, clang-23, clang++,
  clang-cpp, lld, ld.lld, llvm-ar/ranlib, llvm-nm, llvm-size, llvm-objdump, llvm-objcopy/strip, llvm-readobj/readelf,
  llvm-symbolizer, llvm-dwarfdump, llvm-as, llvm-dis, llc, opt, llvm-config; `lib/clang/23/`; `lib/*.so*` (lldb and
  mlir dropped); `lib/x86_64-unknown-linux-gnu/` (libc++, libc++abi, libomp, libunwind — see B1).
- `clang --version`: `clang version 23.1.8 (https://github.com/llvm/llvm-project 8bd1f7f0e77138b8a5a310dd1d74e74510aa32a3)`,
  target `x86_64-unknown-linux-gnu` (Debian's is `x86_64-pc-linux-gnu`). The clang binary needs only libc, libm,
  libstdc++, libgcc_s, libz; it ran unmodified on this image. It links with the system `/usr/bin/ld` (bfd) and the
  GCC 14 crt files, like the image clang. `llvm-ar` from the tarball is picked over binutils `ar` by
  `build_runtime_archive` once the tarball `bin/` is first on `PATH`.
- Used by putting that `bin/` first on `PATH`; `clang --version` was checked before every run (first line of each
  log). The environment for every run: `DRIFT_TMP_ROOT=$TMPDIR/drift-tmp`, `XDG_CACHE_HOME=$TMPDIR/cache`, image venv
  Python `/opt/drift-venv/bin/python3`, and a per-clang runtime archive cache `DRIFT_RUNTIME_LIB_CACHE_DIR=$TMPDIR/rt19`
  or `$TMPDIR/rt23` (needed because of B2). `build/tests/lang` was deleted after the runs that create it.

## Environment note (not a clang finding)

The worker cgroup allows 2 CPUs (`cpu.max 200000 100000`) on a 16-core/32-thread host. The e2e runner's `-j auto`
takes the physical core count (16), so a first 24-case run timed out every case at the 40 s per-case alarm, with
clang 19 **and** clang 23 alike (about 18 s of Python front end per case, serially). All e2e runs below use
`-j 2 --timeout 180`; those first `-j auto` logs were superseded and not kept.

## Step 2 — runs with clang 23.1.8

| Run | Command | clang 23 result | clang 19 (image) |
| --- | --- | --- | --- |
| Gate | `sh tools/baton/verify.sh --junitxml=…` | rc 0, 36 collected / 36 passed, 62 s; archives built by clang 23 (`.comment` checked) | rc 0, 36/36, 57 s (final gate, below) |
| Codegen tests | `PYTHONPATH=. /opt/drift-venv/bin/python3 -m pytest -n8 lang/codegen/llvm/tests -W default` | rc 0, 69 collected / 69 passed, 0 skipped, 3.7 s | not rerun (unchanged code; 2 of the 69 tests call clang) |
| IR cases | `PYTHONPATH=. /opt/drift-venv/bin/python3 lang/codegen/ir_cases/e2e_runner.py` | rc 0, `fnresult_ok: ok`, `scalar_main: ok` | — |
| e2e sample, tarball as unpacked | `DRIFT_E2E_BUILD_ROOT=$TMPDIR/e2e23 PYTHONPATH=. …/python3 lang/tests/codegen/e2e/runner.py --summarize --ordered -j 2 --timeout 180 <cases>` | **rc 1: 22 failed, 2 skipped**; every run case exits 127, first error `a.out: error while loading shared libraries: libunwind.so.1: cannot open shared object file` (B1) | — |
| e2e sample, normal lane, tarball `lib/x86_64-unknown-linux-gnu/libunwind*` moved aside | same command | rc 0, 24: 23 ok, 1 skipped (`assert_expr_text`: requires debug-style lane), 233 s | rc 0, 24: 23 ok, 1 skipped, 246 s |
| e2e sample, debug lane (`DRIFT_DEBUG=1`, DWARF emitted, links libdw/libunwind/libelf), libunwind aside | `DRIFT_DEBUG=1 DRIFT_E2E_BUILD_ROOT=$TMPDIR/e2e23d …` same | rc 0, 24/24 ok, 228 s | rc 0, 24/24 ok, 234 s |
| driftc CLI (production link path), `throw_catch_print`, as unpacked | `…/python3 -m lang.driftc.driftc --dev --stdlib-root stdlib <case>/main.drift --entry main::main -o …` | normal lane: builds, runs rc 0 (links only `-lz`). **Debug lane: link fails**, first error `/usr/bin/ld: …libdrift_rt_debug_abi23.a(…assert_runtime.o): undefined reference to symbol '_Ux86_64_getcontext'` / `libunwind.so.8: error adding symbols: DSO missing from command line` (B1) | — |
| driftc CLI debug lane, libunwind aside | same with `DRIFT_DEBUG=1` | builds, runs rc 0; NEEDED libdw.so.1, libunwind.so.8, libunwind-x86_64.so.8, libelf.so.1, libz.so.1 | — |

The e2e sample, 24 cases named one by one (the same list for every e2e run above):

- exceptions and unwinding: `throw_catch_print`, `try_call`, `abi_entrypoint_cross_module_throw_catch`,
  `exception_heap_string_uaf`, `catch_binderless_handle`;
- closures and callbacks: `callable_composed_callbacks`, `callback_move_capture_nested_callback`,
  `callable_callback_in_hashmap_value`, `arc_get_in_move_capture_lambda`;
- strings: `string_concat_call_temp_no_leak`, `string_arc_loop_release`, `string_byte_at_method`, `array_string`;
- arrays: `array_clear_reserve_shrink`, `array_borrow_iter_prev_boundaries`, `array_byte_commit_partial_fill`;
- concurrency / virtual threads: `concurrent_channel_string_payload`, `conc_sleep_in_spawned_vt`,
  `concurrent_reactor_timerfd_unpark`, `vt_join_timer_uaf`, `concurrent_cancel_join`;
- packages / cross-module: `fnptr_return_cross_package`, `scope_drop_cross_pkg_try` (the first pick,
  `pkgb_throws_auto_try_result`, is `package_consumer_only` and was skipped by this runner in the as-unpacked run; it
  was replaced before the other runs);
- debug info: `assert_expr_text` (debug-lane only) plus the whole list again under `DRIFT_DEBUG=1`.

### New clang warnings on driftc's IR

None. Every retained `ir.ll` of the sample (24 normal-lane, 24 debug-lane) was recompiled with `-Wall -Wextra` (`-O2`
normal, `-g` debug) by clang 23 and clang 19, and assembled with clang 23's `llvm-as`: no diagnostics apart from
`warning: overriding the module target triple with <default triple> [-Woverride-module]`, which **both** versions print
because driftc emits no `target triple`/`target datalayout` (pre-existing, see F4). The runtime C sources compiled in
all variants (default, debug, asan, ubsan, alloc_track) with the variant flags produce no warnings with either clang.

Silently auto-upgraded constructs (no warning today, see F3): the debug lane emits the intrinsic form
`call void @llvm.dbg.value(metadata …)` / `@llvm.dbg.declare` (`lang/codegen/llvm/llvm_codegen.py:1900-1901`, `:2484`,
`:2501`; about 16 000 calls in one sample IR). LLVM 19+ represent these as debug records; clang 23's parser converts
the intrinsic calls on load. The normal lane uses only `@llvm.trap`, `@llvm.used`, `@llvm.global_ctors`, `nonnull`.

### Debug info check

`llvm-dwarfdump --verify` (23.1.8) on the debug-lane `throw_catch_print` binary reports `Section contribution contains
invalid string offset occurred 1388 time(s)` for the clang 23 build **and** the clang 19 build; each runtime archive
object verifies clean with either clang. Pre-existing, identical under both clangs, not part of this upgrade; noted
for whoever owns DWARF emission. No gdb in the image, so the gdb tests did not run (owner commands below).

## Step 3 — ASAN

- The image clang 19 has no ASAN runtime: `clang -fsanitize=address h.c` fails with `cannot find
  /usr/lib/llvm-19/lib/clang/19/lib/x86_64-pc-linux-gnu/libclang_rt.asan.a`.
- The 23.1.8 tarball carries a working one: `lib/clang/23/lib/x86_64-unknown-linux-gnu/libclang_rt.asan.a`,
  `asan.so`, `asan_static.a`, `asan_cxx.a` (also ubsan, tsan, msan, lsan…). A C heap-use-after-free compiled with
  `-fsanitize=address -g` is reported (`ERROR: AddressSanitizer: heap-use-after-free … uaf.c:2:43`).
- Drift programs: `DRIFT_ASAN=1 …/python3 -m lang.driftc.driftc --dev --stdlib-root stdlib <case>/main.drift --entry
  <mod>::main -o …` for `throw_catch_print` and `concurrent_channel_string_payload` (VT channels, the custom context
  switch). driftc linked `clang -fsanitize=address -g -O2 -x ir … $TMPDIR/rt23/asan/libdrift_rt_abi23.a -lz
  -Wl,--as-needed`; both binaries carry ASAN instrumentation (48 `__asan_report*` symbols) and ran with
  `ASAN_OPTIONS=detect_leaks=1` to their expected exit 0, with no ASAN report.

## Step 4 — code size and speed, clang 19.1.7 against clang 23.1.8

Same machine, sequential, normal lane (`-O2`), runtime archives built fresh per clang. `.text` from `size -A`.

| Artifact | clang 19 `.text` | clang 23 `.text` | Δ |
| --- | ---: | ---: | ---: |
| runtime archive `default` | 59 465 | 58 996 | −0.8 % |
| runtime archive `debug` | 93 911 | 93 959 | +0.1 % |
| runtime archive `asan` | 234 620 | 234 700 | +0.0 % |
| `throw_catch_print` | 497 710 | 487 358 | −2.1 % |
| `concurrent_channel_string_payload` | 508 350 | 498 094 | −2.0 % |
| `array_string` | 497 022 | 486 670 | −2.1 % |
| string-view bench binary | 511 086 | 500 574 | −2.1 % |

The binary difference is the clang alone: linking clang 19's IR with clang 23, and clang 23's IR with clang 19, gives
exactly the same `.text` per clang (driftc's IR differs between runs only by the build-info timestamp and SSA temp
ordering).

Compile+link time, three runs each, median (seconds). "clang" is the exact driftc link command (IR → executable,
`-O2`, runtime archive, `-lz`) rerun on the retained IR; "driftc" is the whole CLI invocation, Python front end included.

| Binary | clang 19 clang | clang 23 clang | Δ | clang 19 driftc | clang 23 driftc | Δ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `throw_catch_print` | 2.771 | 1.839 | −33.6 % | 26.49 | 24.31 | −8.2 % |
| `concurrent_channel_string_payload` | 2.799 | 1.929 | −31.1 % | 27.14 | 25.36 | −6.5 % |
| `array_string` | 2.474 | 1.862 | −24.7 % | 26.45 | 24.74 | −6.5 % |

Runtime archive build (all sources, one variant): default 0.88 s → 0.49 s.

`lang/tests/driver/test_string_view_perf_tiers.py` (`PYTHONPATH=. …/python3 -m pytest <file>`): passes with clang 19
(1/1, 26.1 s) and with clang 23 (1/1, 25.3 s); no band failure. Absolute workload medians (µs, median over 5 fresh
launches of the bench built by each clang; a 2-CPU quota on a shared host, so differences under ~8 % are noise):

| Workload | clang 19 | clang 23 | Δ |
| --- | ---: | ---: | ---: |
| w1_byte_at | 206 | 216 | +4.9 % |
| w2_with_bytes | 95 | 103 | +8.4 % |
| w3_substring | 2131 | 2115 | −0.8 % |
| w4_view | 745 | 752 | +0.9 % |
| w5_byte_at_reads | 229 | 230 | +0.4 % |
| w5a_string_byte_at | 362 | 365 | +0.8 % |
| w7_iter | 314 | 298 | −5.1 % |
| w5b_source_reads | 239 | 221 | −7.5 % |
| w6_view_bulk | 96 | 101 | +5.2 % |

## Final gate (image clang, unchanged tree)

`build/` deleted first (see B2), then `sh tools/baton/verify.sh --junitxml=…` with Debian clang 19.1.7: rc 0, 36
collected / 36 passed, 63 s; the rebuilt archives carry `Debian clang version 19.1.7` in `.comment`.

## Report

### Go / no-go

**Go, with two conditions for phase 2.** driftc's IR is accepted by clang 23.1.8 with no new warning; the gate, the
69 codegen tests, both IR cases and the 24-case sample in the normal and debug lanes pass; ASAN works with the
tarball's runtime; binaries are about 2 % smaller and the clang step is 25–34 % faster; the perf tiers hold. The
conditions: (1) B1 must be fixed (or the install must not put LLVM's libunwind on clang's default library path) before
any install of the release tarball, otherwise every debug-lane driftc link and every e2e-runner binary breaks;
(2) B2 must be fixed with the switch, otherwise a checkout keeps linking runtime archives built by the old clang.

### Fixes phase 2 needs (not made here)

- **B1 — `-lunwind` binds to LLVM's libunwind (breaks; tarball installs).** The tarball's clang adds
  `-L<prefix>/lib/x86_64-unknown-linux-gnu` ahead of `/usr/lib/x86_64-linux-gnu`, and that directory holds LLVM's
  `libunwind.so` (soname `libunwind.so.1`). Drift's backtrace libs expect the nongnu libunwind (`libunwind.so.8`,
  `_Ux86_64_*`). Sites: `lang/driftc/link_selection.py:37` (`DEBUG_BACKTRACE_LIBS`) and `:41-46` (emits `-l<name>`
  after checking only that the lib exists in the system dirs); duplicated `_link_flags_for_lib` in
  `lang/tests/codegen/e2e/runner.py:248-256` (used in every lane), `lang/tests/codegen/e2e/pkg_consumer_runner.py:303-311`,
  `lang/tests/codegen/e2e/pex_e2e_runner.py:140-151`. What breaks: driftc debug lane fails to link
  (`_Ux86_64_getcontext` undefined); runner binaries get `NEEDED libunwind.so.1` and exit 127. Proposed: have
  `link_selection` pass the resolved system library by path (the `.so` it already found in
  `/usr/lib/x86_64-linux-gnu`, or `-l:libunwind.so.8`), so clang's own search dirs cannot shadow it, and make the three
  runners call `link_selection` instead of their copies. Independently, phase 3 (image) and the host install can drop
  `lib/x86_64-unknown-linux-gnu/libunwind*` from the unpack (or use apt.llvm.org packages under `/usr/lib/llvm-23`, which
  are not on the default `-L` path); with them moved aside every run above passed. A regression: link a debug-lane
  program with a fake `libunwind.so` first on clang's search path and assert NEEDED `libunwind.so.8`.
- **B2 — runtime archive cache ignores the compiler (stale archives after a switch).** `lang/language_runtime/__init__.py`
  `_needs_rebuild` (`:150-163`) and `build_runtime_archive` (`:173-`) rebuild on source mtime only; the cache path
  (`build/runtime_libs/<variant>/libdrift_rt_abi23.a`) has no clang identity. Observed: after the clang 23 gate,
  `just runtime-libs` with clang 19 printed the archives and kept the clang-23-built objects (`.comment: clang version
  23.1.8`). ELF objects mix without error today, so nothing failed, but a version floor is not enforced on the archives
  and ASAN/UBSAN variants depend on the compiler's sanitizer runtime. Proposed: record the resolved clang path and its
  `--version` first line in a stamp next to each archive (or put the clang major in the cache path) and rebuild on
  mismatch; `tools/deploy/deploy.py` `_build_runtime_archives` goes through the same function.
- **F3 — debug intrinsics to debug records (preventive, nothing breaks in 23).** `lang/codegen/llvm/llvm_codegen.py:1900-1901`
  declares `@llvm.dbg.declare`/`@llvm.dbg.value`, `:2484` and `:2501` emit `call void @llvm.dbg.value(metadata …)` /
  `@llvm.dbg.declare(metadata ptr %…)`. LLVM upgrades these on parse today; the upgrade path is the compatibility
  layer that a later release may drop. Proposed: emit `#dbg_value(<ty> <v>, !<var>, !<expr>, !<loc>)` and
  `#dbg_declare(ptr %<a>, !<var>, !<expr>, !<loc>)` records and drop the two declarations. Checked: clang 19 compiles
  the records form (clang 23's `llvm-dis` output of a debug-lane IR) without error, so it is safe at a floor of 19 or
  23. Needs the debug-lane e2e and gdb tests.
- **F4 — no `target triple` in driftc IR (cosmetic, pre-existing).** Every clang compile of driftc IR prints
  `-Woverride-module` (stderr is discarded on success). Optional: emit `target triple` from `clang -print-target-triple`
  of the named clang, or leave it; not needed for the switch.
- Not a phase-2 item, recorded for the owner: `llvm-dwarfdump --verify` errors on debug-lane binaries (both clangs,
  above); `doc/toolchain-build-workflow.md:108` tells users to set `CLANG_BIN`/`CLANG`, which driftc and deploy ignore.

### Places that must name the clang (phase 2)

Production: `lang/driftc/driftc.py:14461` (codegen + link, `shutil.which("clang")`); `tools/deploy/deploy.py:124`
(runtime archives for the deployed tree); `lang/language_runtime/__init__.py:191` (`llvm-ar` or `ar`, follows `PATH`);
`tools/corpus_compile_contract.py:139` and `:143` (must match driftc); `tools/drift_corpus_fingerprint.py:184`
(records the clang identity); `tools/deps_check.py:48`; `justfile:3` (`CLANG_BIN := "clang"`), `:363`
(`lang-codegen-test-pex`), `:531-539` (`runtime-libs`, `DRIFT_RUNTIME_CLANG`); `doc/toolchain-build-workflow.md:108`.

Test helpers and tests: `lang/tests/codegen/e2e/runner.py:227`, `:843`; `pkg_consumer_runner.py:280`;
`pex_e2e_runner.py:129`, `:369`; `lang/codegen/ir_cases/e2e_runner.py:56-57` and `lang/codegen/llvm/tests/test_llvm_codegen_e2e.py:35-36`
(`CLANG_BIN` then `clang`); `lang/tests/tools/test_drift_corpus_fingerprint.py:76-77`, `:224`;
`tools/baton/test_runtime_libs_recipe.py:23-50`; and the driver tests `test_abi_version_stamp.py` (441, 492, 650, 719,
788, 896), `test_driftc_wrapper_env_modes.py` (150, 212, 273, 305, 362, 436, 466: `bash -lc "command -v clang"`),
`test_external_consumer.py` (763, 925, 2046), `test_deploy_runtime_readonly.py` (131, 271), `test_opaque_pointer_llvm20.py:149`,
`test_ffi_c.py:53`, `test_driftc_codegen_e2e.py:25`, `test_driftc_codegen_void_e2e.py:23`, `test_reactor_stale_fd_event.py:28`,
`test_b5_compiler_observation_guards.py:175`, `test_deploy_self_sufficient_python_bundle.py:186`,
`test_string_byte_view_counts.py:415`, `test_bounds_check_params_json_escape.py:92`, `test_runtime_selection_sentinel.py:124`,
`test_rvalue_arg_temp_drop_ab.py:272` (literal `"clang"`), `test_instantiation_odr.py:52`, `test_driftc_package_v0.py:3600`,
`test_string_trace_cache.py:138`, `test_regex_scratch_counts.py:404`. (Found with
`grep -rnE "which\(['\"]clang|['\"]clang['\"]|CLANG_BIN|DRIFT_RUNTIME_CLANG|command -v clang|llvm-ar" lang tools justfile doc`.)

Proposed shape: one resolver module (for example in `lang/driftc/`) used by every site above: an explicit override
(one environment variable), else the versioned name `clang-23` on `PATH` (both apt.llvm.org packages and the release
tarball ship `bin/clang-23`; the tarball's `clang` is a symlink to it), else refuse. `llvm-ar` from the same directory as the
resolved clang (apt.llvm.org also ships `llvm-ar-23`; the tarball only `llvm-ar`). Tests take the resolver, not `shutil.which("clang")`.

Minimum version check: `clang -dumpversion` prints `19.1.7` (Debian) and `23.1.8` (tarball); or
`clang -E -dM -x c /dev/null` and read `__clang_major__` (19 / 23), which is vendor-neutral. Check the major once per
resolved path (cache by path + mtime), refuse below the floor with a clear driftc diagnostic (not a link failure), and
have `tools/deps_check.py` and deploy run the same check. The ASAN runtime can be checked with
`clang -print-file-name=libclang_rt.asan.a`: it prints a bare name when missing (image clang 19) and an absolute path
when present (23.1.8).

### Owner host commands (wide checks with the new clang)

```bash
# 1. Unpack LLVM 23.1.8 outside the checkout; keep LLVM's libunwind off clang's search path (B1).
mkdir -p ~/opt/llvm-23.1.8 && cd ~/opt/llvm-23.1.8
curl -LO https://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.8/LLVM-23.1.8-Linux-X64.tar.xz
echo "086f7f95f2273575072ad9adaabb5336eaa81ea3a9636543c08ef956de4e3d9e  LLVM-23.1.8-Linux-X64.tar.xz" | sha256sum -c
tar -xJf LLVM-23.1.8-Linux-X64.tar.xz
mkdir -p unwind-aside && mv LLVM-23.1.8-Linux-X64/lib/x86_64-unknown-linux-gnu/libunwind* unwind-aside/

# 2. In the drift-lang checkout, in one shell: new clang first, stale archives out (B2).
export PATH="$HOME/opt/llvm-23.1.8/LLVM-23.1.8-Linux-X64/bin:$PATH"
clang --version            # must print: clang version 23.1.8
rm -rf build/runtime_libs
just runtime-libs

# 3. Full suite, memcheck, ASAN, gdb.
./run_all_tests.sh         # the owner's full-suite script
just test-memcheck
just ownership-matrix-memcheck
just ownership-matrix-pkgb-memcheck
just ownership-matrix-asan
just ownership-matrix-pkgb-asan
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/pkg_consumer_runner.py --summarize
just lang-gdb-test

# 4. Afterwards, back to the host clang 20: drop the clang 23 archives again.
rm -rf build/runtime_libs
```

The `.tar.zst` asset (sha256 above) works the same with `tar --zstd -xf` where `zstd` is installed. The host clang
20 has its own ASAN runtime, so the ASAN results on the host compare 20 against 23; the image has none (phase 3).
