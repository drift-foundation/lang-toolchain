# Plan: testing Drift's memory and runtime safety

Plan only. Nothing is implemented here. Source commit `860e6b9e` (driftc 0.40.0, runtime ABI 23), worker image
(clang 19.1.7, valgrind present, 32 logical cores). How each number was obtained is in `PROGRESS.md`. This is the
third revision; it answers two reviews (what changed each time is listed in `PROGRESS.md`).

Labels: **Observed** = measured or run here. **Confirmed** = read in the code or a checked-in document.
**Inferred** = my explanation or judgement, not proven. **Proposed** = a design to be reviewed. **Open** = undecided.

## 1. Summary

- **Observed.** `doc/history.md` since 0.31.0 records 176 defect fixes (84 of them labelled LANGUAGE_BUG, CORE_BUG or
  RUNTIME_BUG). Compiler internal errors (39) and false rejections (36) are 43% of them. Memory-safety defects
  (double free, leak, zeroed read, silent copy, bad borrow, use after free) are 49 (28%). Scheduler, carrier and
  race defects are 15 (9%).
- **Observed.** Where the history says who found a defect (118 rows), a downstream team found 62 (53%) and an in-tree
  lane found 11 (9%). Of the 49 memory-safety defects, 21 were visible only under Valgrind/ASAN or as a leak, and 10
  were silent acceptances that no run-time lane can see.
- **Confirmed.** Sanitizers run in two places. `just test` has targeted checks: 14 driver test files build a
  program with `--sanitize=address,undefined` and run it (a fifteenth only checks the flags and the archive that
  is linked), and 21 driver files run Valgrind when it is installed. The whole corpus runs under memcheck and
  under ASAN only in the owner's full suite. Missing: a corpus-wide UBSAN run,
  ASAN leak detection (off), ThreadSanitizer, fuzzing, a seeded stress lane. The `lang/tests/memcheck` suite
  (50 files) is in no aggregate recipe, and several test directories are in no recipe at all (section 2).
- **Observed.** In an ASAN build the Drift-generated code is not instrumented: the emitted functions carry no
  `sanitize_address` attribute, so clang adds no checks to them (probe P6, section 7). ASAN sees the C runtime and
  libc calls only. The memcheck lane is the only one that checks loads and stores emitted by the compiler.
- **Confirmed.** In the source e2e runner a fixture with `alloc_track_leak: true` links the `alloc_track` runtime
  archive in every lane, including the ASAN lane, and that archive is built without sanitizer flags. A test that
  wants both oracles must run in separate passes (section 5.1). The three package and PEX runners have no
  allocation tracking at all, and the stdlib-package runner has no Valgrind mode either (section 2).
- **Inferred.** Three test types would have caught 127 of the 176 first: rewrites of existing fixtures (68: 64
  that must not change behaviour, 8 of them by splitting the program at a package boundary, and 4 that must be
  rejected), a wider ownership-shape matrix with must-reject twins (40), and operation-sequence tests of the
  stdlib concurrency lifecycles (19). These are sections 5.1 to 5.3. An existing lane caught 11 and a build-mode
  differential would have caught 6 (section 5.4).
- **Observed.** Four small probes found safe code reaching undefined or message-less behaviour today: integer
  division by zero, an oversized shift, deep recursion on the main thread, and a size overflow in
  `std.text.repeat` (section 7). They are candidates for the owner to file; none is fixed or worked around here.

## 2. Where tests run today

**Confirmed** from `justfile`, `run-all-tests.sh`, `tools/baton/verify.sh`, `tools/emit_test_plan.py`, `pytest.ini`.

| Lane | Command | Contents | Sanitizer |
|---|---|---|---|
| Worker gate | `sh tools/baton/verify.sh [paths]` | deploy tests (57 tests, 60 to 77 s over the runs listed in `PROGRESS.md`) plus the paths a worker names | none by default; workers may not run the memcheck/ASAN/UBSAN lanes (`AGENTS.md`, Baton Job text) |
| Owner test | `just test` | uniform pytest lanes (stage1-4, parser, core, borrow_checker, type_checker, method_registry, packages, traits, 2 repo audits), `lang/tests/driver`, `lang/codegen/llvm/tests`, the e2e corpus, gdb, deploy, 12 package-consumer cases, 4 `pkgb_*` | targeted only: 14 driver files build and run programs with `--sanitize=address,undefined`; 21 driver files run Valgrind if installed; 50 e2e fixtures use alloc-track |
| Owner full suite | `run-all-tests.sh` | `just perf-protocols`, then `DRIFT_MEMCHECK=1 just test`, then `DRIFT_ASAN=1 just test` | memcheck, ASAN (no UBSAN: `DRIFT_UBSAN` is not set) |
| Certification | `just certify` | `ownership-corpus-verify`: compile-only audit of 1338 fixtures against a reviewed ledger baseline | none (nothing is run) |
| On demand | `just test-memcheck`, `lang-memcheck-stdlib-pkg`, `ownership-matrix-asan`, `ownership-matrix-memcheck`, `ownership-matrix-pkgb-asan`, `-pkgb-memcheck`, `ext-e2e-report`, `ext-consumer-test-nightly`, `lang-codegen-test-pex` | see section 3 | as named |

- **Observed.** No file in the tree outside `work/` calls the "on demand" recipes (`grep` over `justfile`, `*.sh`,
  `*.py`, `*.md`). `lang/tests/memcheck` is excluded from pytest collection by `pytest.ini` (`norecursedirs`), so
  `DRIFT_MEMCHECK=1 just test` does not run it. **Open:** whether an external schedule runs them.
- **Observed.** These test directories appear in no recipe and no uniform lane: `lang/tests/checker` (17 files,
  97 tests), `lang/tests/tools` (11 files), `lang/tests/modules` (1), `lang/driftc/checker/tests`,
  `lang/driftc/core/tests`, `lang/compiler_infra/tests` (a C test). `tools/emit_test_plan.py` records that the
  repo audits were in the same state until 2026-07-08.
- **Observed.** `lang/tests/ownership_corpus/reviewed-baseline/BASELINE.md` names driftc 0.35.0 / ABI 22; the tree
  is 0.40.0 / ABI 23. **Open:** whether `just certify` passes on this commit (not run; a full compile of the corpus).
- **Confirmed.** There is no scheduled nightly lane in the tree. `ext-consumer-test-nightly` is a recipe name only.

How the runtime archive is chosen (**Confirmed**, `lang/language_runtime/__init__.py:86-109, 225-239`): the first
match of `alloc_track`, `asan_ubsan`, `asan`, `ubsan`, `debug`, `default`. Allocation tracking wins over both
sanitizers, and its archive is compiled with `-DDRIFT_ALLOC_WRAP_ENABLED=1` only. The e2e runner turns allocation
tracking on when the fixture sets `alloc_track_leak` or `alloc_track_no_leak_if_enabled`, or when
`DRIFT_ALLOC_TRACK=1` is in the environment (`lang/tests/codegen/e2e/runner.py:314-320, 856-870`). The driver's own
`--sanitize` path never selects `alloc_track` (`lang/driftc/driftc.py:9814-9816, 14540-14563`).

This differs by runner (**Confirmed**). Only the source runner `E/runner.py` implements allocation tracking: the
archive choice, the `--wrap=malloc` link flags (`:285-295`) and the check of the statistics line (`:479-495`). The
other three pass `alloc_track_enabled=False` and ignore both the fixture key and the environment variable:
`E/pkg_consumer_runner.py:328` (stdlib as a package), `E/__ownership_matrix__/pkgb_runner.py` (user package
boundary) and `E/pex_e2e_runner.py`. So under a sanitizer variable they link the sanitizer archive, and they have
no leak check of their own. `pkgb_runner.py` and `pex_e2e_runner.py` can run under Valgrind;
`pkg_consumer_runner.py` cannot (no `DRIFT_MEMCHECK` handling), so the 12 blocking package-consumer cases of
`just test` have no leak oracle in any lane, the memcheck leg of the full suite included.

Cost basis (**Observed**): one `driftc` compile of a small program with `--stdlib-root stdlib` takes 27 to 36 s
wall in the worker image (five samples). A compiled concurrency fixture runs in 1 ms to 0.55 s (three fixtures,
three runs each). The e2e runner uses one job per physical core (`runner.py:1132-1150`), 16 here. Any generated-program
lane must therefore put many cases in one program, as the ownership matrix already does.

## 3. Defect classes and current coverage

Status is one of **covered** (a systematic lane exists for the class), **partly** (a lane exists but only for the
shapes someone wrote down, or only in the owner's full suite), **not covered**.

| # | Class | Status | What catches it today | Main gap |
|---|---|---|---|---|
| 1 | Use after free | partly | memcheck e2e, `lang/tests/memcheck`, `om_*`; ASAN for the C runtime and libc calls | ASAN does not instrument Drift code (P6); shapes; three open checker holes |
| 2 | Double free | partly | same, plus runtime String contract aborts | Destructible and Copy-aggregate shapes |
| 3 | Leak | partly | memcheck leak kinds (owner suite), Valgrind leak checks in driver tests, alloc-track on 50 fixtures | ASAN leak detection off; no fd/thread leaks; `test-memcheck` in no lane |
| 4 | Out of bounds | partly | compiler-emitted checks, 9 fixtures | runtime helper path aborts with no message; raw buffers |
| 5 | Uninitialized / zeroed read | partly | memcheck, borrow checker "use of uninitialized" | zeroed reads are silent in normal runs |
| 6 | Invalid borrow / aliasing | partly | 91 borrow-checker tests, about 91 reject fixtures | no matrix; lambda bodies unchecked |
| 7 | Implicit copy of an owning value | partly | 0.40.0 regressions | Copy by field shape (0.42 brief); no matrix |
| 8a | Stack overflow: deep recursion | partly | one driver test for std.json depth | no test overflows on purpose; drop glue recurses |
| 8b | Stack overflow: large frames | not covered | none | one guard page, no stack probing; not covered by Job 005 either (Job 11 below) |
| 8c | Stack overflow: fiber stacks | partly | guard page exists; no diagnostic | finding queued (Job 005) |
| 9 | Heap exhaustion | not covered | 3 abort fixtures for negative sizes | no failure injection, no limit, size arithmetic wraps |
| 10 | Unbounded recursion in compiler passes | partly | parser limits, 8 deep-input tests, 1 direct stage-2 cycle-guard test | other type-graph walkers, generic instantiation depth |
| 11 | Carrier starvation / blocking on a carrier | partly | behavioural tests for FIFO, regular-file and directory I/O with stall hooks | no detector; std streams open; stall hooks exist for 5 operations only |
| 12 | Data races | partly | targeted multi-carrier timing tests (channel close, read_dir park/cancel/resume) | no ThreadSanitizer, no seeded soak lane; `Send`/`Sync` not enforced in v1 |
| 13 | FFI boundary | partly | 8 `ffi*` fixtures, `test_ffi_c.py`, `std.ffi` lifetime tests, ABI stamp | no sweep of the FFI-safe type list or of the rejection list; no user errno surface |
| 14a | Compiler internal errors reaching users | partly | 21 test files check for `Traceback` | no top-level handler, no corpus-wide check |
| 14b | Runtime aborts without a diagnostic | partly | 20 abort fixtures, 18 check stderr | `drift_error_raise` aborts silently |
| 15 | Scheduler wake / timer / cancel correctness (added) | partly | 136 concurrency fixtures (132 run a binary, 5 named stress), driver tests with timing hooks | no repetition, no seeded perturbation; 126 of them only ever run on one carrier |
| 16 | Build-mode divergence, source vs package (added) | partly | 12 blocking package-consumer cases, 4 `pkgb_*`, hand-written package tests (`lang/tests/packages`, 471 tests) | about 792 stdlib-package cases are report-only; no leak check in package mode; user-package boundary only where a test was written |
| 17 | Miscompile without memory corruption (added) | partly | e2e exit code and stdout | only written shapes |
| 18 | Integer undefined behaviour (added) | not covered | literal range rejects only | division by zero, shifts, `Int::MIN / -1` |
| 19 | Undefined behaviour in the C runtime (added) | partly | 14 driver files run ASAN+UBSAN binaries in `just test` | no corpus-wide UBSAN run |
| 20 | `unsafe` gate escape (added) | partly | 7 `*unsafe*` fixtures, 3 driver files | no enumeration of unsafe operations |
| 21 | False rejection of valid programs (added) | partly | regressions | not a safety class, but see 4.3 |

### 3.1 Notes per class

Paths are relative to the repository root. `E/` is `lang/tests/codegen/e2e/`, `D/` is `lang/tests/driver/`.

**1, 2, 3, 5: use after free, double free, leak, zeroed read.**
- **Confirmed.** `DRIFT_MEMCHECK=1` wraps each e2e binary in `valgrind --tool=memcheck --fair-sched=yes
  --leak-check=full --errors-for-leak-kinds=definite,indirect --error-exitcode=97` (`E/runner.py:371-378`).
  `DRIFT_ASAN=1` or `--sanitize=address` passes `-fsanitize=address` to clang and selects the `asan` runtime
  archive, so the C runtime is instrumented.
- **Observed** (probe P6). The Drift side of an ASAN build is not instrumented. The IR of a small program built
  with `--sanitize=address` has 1490 function definitions and none has the `sanitize_address` attribute; the object
  clang makes from it with `-fsanitize=address` has no call to `__asan_report_*`, `__asan_load*` or `__asan_store*`.
  **Inferred:** ASAN reports a Drift-side defect only when the bad access happens inside the C runtime or a libc
  function it intercepts (`free`, `memcpy`), or when the allocator itself detects it (double free). A load through
  a dangling pointer emitted by the compiler is invisible to ASAN and visible to memcheck.
- **Observed.** The e2e corpus has 1394 directories and 1393 `expected.json` files: 799 expect exit 0, 264 expect a
  compile failure (non-empty `diagnostics`, exit 1; 7 more carry an empty `diagnostics` list and exit 0), 20 expect
  an abort (exit -6). 10 set `skip_memcheck`.
- **Observed.** `lang/tests/memcheck`: 50 files, 102 tests (`just test-memcheck` only).
- **Observed.** Leak checks that exist: (a) memcheck leak kinds on the whole corpus, owner full suite only;
  (b) 30 files under `D/` reference Valgrind and 21 of them gate on `shutil.which("valgrind")`: they run in a plain
  `just test` when Valgrind is installed and ASAN is not active, for example
  `D/test_string_release_elision.py:154-186`; (c) 50 fixtures set `alloc_track_leak: true`: the `alloc_track`
  runtime variant counts live blocks and the source runner fails on a non-zero count (`E/runner.py:479-483`);
  `DRIFT_ALLOC_TRACK=1` turns it on for every fixture that runner runs. (c) is the only one that needs no
  Valgrind, and it exists in the source runner only (section 2).
- **Confirmed.** Because of the archive order in section 2, those 50 fixtures link the `alloc_track` archive in the
  ASAN lane too when `E/runner.py` runs them: their C runtime is not ASAN-instrumented there. The package and PEX
  runners do the opposite: they always link the sanitizer archive and never check for leaks.
- **Confirmed.** `ASAN_OPTIONS` defaults to `detect_leaks=0` in `E/runner.py:118-119`,
  `E/pkg_consumer_runner.py:125-126`, `E/__ownership_matrix__/pkgb_runner.py:357` and `tools/drift_test_run.py:68`.
  Only `E/pex_e2e_runner.py:202` sets `detect_leaks=1`. The ASAN lane therefore reports no leak.
- **Confirmed.** The runtime turns some String misuse into an abort in a normal build: `String flags: reserved bit
  set`, `String tombstone observed` (`lang/language_runtime/string_runtime.c:66, 272, 361, 381`). Other types have no
  such check, and a zeroed scalar or variant reads as a valid value.
- **Confirmed.** Ownership matrix (`E/__ownership_matrix__/_gen.py`, 1716 lines; 51 `om_*` fixtures, in `just test`
  and checked fresh by `ownership-matrix-check`). Axes: 14 transfer sites plus `match_bind`, 3 value shapes (local,
  call result, one-level `holder.field`), 3 types (Int, String static and heap, `Token` with a destructor counter;
  Token appears in 7 fixtures, with 2 shapes). Oracle: the program checks itself and exits 0; memory errors need a
  sanitizer lane. No `om_*` fixture sets an alloc-track key (**Observed**).
- **Observed.** Not in the matrix (word search over `om_*/main.drift`): lambdas and captures, boxed callbacks,
  try/catch/throw, ternary, interfaces, `Arc`/`Box`, virtual threads, nested projections (`a.b.c`, `arr[i].f`),
  Copy-declared aggregates holding a String, `&mut` reborrows, `Array<Token>` (deferred in the generator, lines
  1155-1167), and every must-reject case. Package mode has 4 separate `pkgb_*` fixtures.
- **Confirmed.** Ownership corpus (`doc/ownership-corpus-gate.md`, `tools/drift_corpus_audit.py`): compile-only, 14
  ledger counters, hard gates that must be zero (for example `c1_must_drop_without_release`,
  `c3_moveout_not_owned`). It runs no binary and compares no build modes.
- **Confirmed.** No MemorySanitizer and no `-ftrivial-auto-var-init` (`grep` for `fsanitize=memory`, `msan`).

**6, 7: invalid borrow, implicit copy.**
- **Observed.** `lang/tests/borrow_checker`: 15 files, 91 tests, no `parametrize`. 181 fixture names contain
  `rejected`; about 91 of the compile-fail fixtures are about ownership or borrowing.
- **Confirmed.** These are regressions per incident. The matrix generator defers negatives (lines 1164-1167).
- **Confirmed** open holes, each with a repro under `work/`: the borrow checker never checks lambda bodies
  (`finding-borrowcheck-lambda-bodies`); a value whose type contains a reference can outlive its referent
  (`finding-ref-containing-type-escape`); `Array.push` ignores live element borrows
  (`finding-array-mutator-element-borrow`); a Copy aggregate holding a String is freed twice as a branch value
  (`finding-copy-aggregate-branch-value-double-free`); Copy is inferred from field shapes
  (`finding-copy-by-declaration`). All five were found by hand-written probes (Job 00K and its follow-ups), not by a
  lane.

**4: out of bounds.**
- **Confirmed.** Lowering emits a bounds check that throws `std.err:IndexError`
  (`lang/driftc/stage2/hir_to_mir.py`, `_emit_index_error_throw`); codegen also calls `drift_bounds_check`
  (`lang/language_runtime/array_runtime.c:111-115, 201-249`), which ends in `drift_error_raise`.
- **Observed.** 9 fixture names contain `oob`, `bounds` or `index_error`. `E/nothrow_oob_aborts` accepts any stderr.
- Gap: raw-buffer and `mem.Ptr` paths under `unsafe` are trusted; no test sweeps index values (negative,
  `len`, `Int::MAX`) over every indexable stdlib type.

**8: stack overflow.**
- **Confirmed.** A spawned fiber gets an `mmap`ed stack with one `PROT_NONE` guard page; if `mmap` or `mprotect`
  fails the runtime falls back to `malloc` with no guard (`lang/language_runtime/posix/thread_runtime.c:1317-1337`).
  Default 262144 bytes (`:1857-1858`, `:2081`); the root virtual thread gets 8 MiB (`:3813`). No `sigaltstack`, no
  SIGSEGV handler (`grep`), so an overflow is a bare SIGSEGV. **Observed:** probe P4 (section 7), exit 139, empty
  stderr.
- **Observed.** One regression: `D/test_std_json_deep_input_fiber_no_signal.py` (std.json at depth 128 and 2000 on a
  default fiber, normal and debug builds). No test overflows a stack on purpose; no test has a large frame.
- **Confirmed.** `work/finding-fiber-stack-overflow-diagnostics` (Job 005) is queued and plans the diagnostic and
  its subprocess tests for genuine recursive overflow and for an unrelated SIGSEGV (its `PLAN.md:74-93`). Its
  `FINDING.md:54` states that a large frame can jump past the one-page guard when stack probing is absent, and
  leaves guard width and probing to be "investigated separately". So large frames (8b) are in no queued work.
- **Confirmed.** No stack probing: no `probe-stack`, `stack-probe` or `-fstack-clash-protection` in
  `lang/codegen`, `lang/driftc`, `lang/language_runtime` or `justfile` (`grep`), and the IR of probe P6 has no
  `probe-stack` attribute (**Observed**). **Inferred**, not reproduced: a function whose frame is larger than one
  page plus the stack left can write below the guard page without touching it.
- **Confirmed.** `work/finding-json-deep-ops-fiber-overflow/PROGRESS.md` records that drop glue still recurses per
  nesting level.
- **Confirmed.** No ASAN fiber-switch annotations (`__sanitizer_start_switch_fiber`): ASAN's view of fiber stacks is
  approximate, which limits what the ASAN lane can report for stack errors on fibers.

**9: heap exhaustion.**
- **Confirmed.** Allocation failure aborts; the String allocator does so with no message
  (`lang/language_runtime/string_runtime.c:146-157`). `drift_alloc_array` checks `elem_size * cap` overflow
  (`array_runtime.c:43-73`).
- **Confirmed.** No allocation-failure injection and no memory limit in any test (`grep` for `setrlimit`,
  `RLIMIT_AS`, `ulimit -v`). `DRIFT_MASSIF` only profiles; nothing asserts a peak.
- **Observed.** Integer size arithmetic wraps: probe P5 (section 7).

**10: unbounded recursion in compiler passes.**
- **Confirmed.** Parser limits: 256 nested blocks, 256 nested expressions (`lang/driftc/parser/parser.py:216`).
  The driver raises the Python recursion limit to 32768 around a compile (`lang/driftc/driftc.py:3040-3055`).
  Recursive value types are rejected (`validate_no_recursive_value_types`).
- **Observed.** Deep-input tests: `lang/tests/parser/test_parser_nesting_limit.py`,
  `test_parser_expr_nesting_limit.py`, `D/test_else_if_chain_pipeline.py`, `D/test_long_add_chain_pipeline.py`,
  `D/test_deep_nested_generic_pipeline.py`, `D/test_nested_if_deep_pipeline.py`,
  `D/test_recursive_value_type_package_path.py`, `D/test_arc_get_recursive_struct.py`.
- **Confirmed.** One direct pass test: `lang/tests/stage2/test_drop_classifier_recursive_type_guard.py` (2 tests, in
  the stage-2 uniform lane). It builds a malformed `TypeTable` with a by-value self-loop by hand, because the
  driver rejects such a type before stage 2 (`lang/driftc/driftc.py:12364-12375`), runs the ownership-normalization
  pass directly, and checks that it terminates and still classifies a cycle containing a `String` as droppable.
  No source program can reach that walker with a cyclic type, so no source-level sweep replaces this test.
- Gap: no limit on generic instantiation depth; type-graph walkers are guarded one by one after each incident
  (three rows in history: the validation that was skipped on the package path, and two walkers in stage 2), and
  only one walker has a direct test; long method chains and deep type nesting in lowering are untested.
  `issues/clang-failure-deep-source-line` is open.

**11, 15: carriers and the scheduler.**
- **Confirmed.** The default executor has one carrier (`thread_runtime.c:2081`); the blocking pool has 4 workers.
- **Observed.** 136 distinct fixtures have a concurrency prefix (`conc*`, `vt_*`, `condvar*`, `lockfree*`, `chan*`,
  `std_sync*`; every `concurrent*` name is also a `conc*` name). 4 of them expect a compile error and never
  produce a binary (`E/runner.py:603-621, 659-682` returns before execution); 132 run a binary. Of those 132, 6
  build their own executor in the source (5 with `max_threads(1)`, 1 with `max_threads(2)`; for example
  `E/concurrent_default_executor_override/main.drift:43-50`) and 126 use the default executor, which has one
  carrier. 14 fixture names in the whole corpus contain `stress`, 5 of them within those prefixes.
- **Confirmed.** The carrier count is set only by the program (`executor_policy_builder`); the runtime reads no
  environment variable for it (`grep` for `getenv` in `lang/language_runtime`). So no existing fixture can be run
  "with four carriers" from outside without a new control. Driver tests include `D/test_exec_block_admission.py` (18),
  `D/test_signal_await.py` (8), `D/test_std_io_carrier_blocking.py` (3), `D/test_liveness_interrogator.py`.
- **Confirmed.** Carrier blocking is tested by behaviour, one operation at a time: a real FIFO that blocks
  (`D/test_std_io_carrier_blocking.py:11-22`); regular files with the stall hook `DRIFT_IO_TEST_STALL_MS`
  (`D/test_std_io_file_pool.py:69-72, 680-690`); directory reads with `DRIFT_FS_TEST_STALL_MS`
  (`D/test_std_fs_read_dir.py:196-254`). Each checks that a compute thread still runs while the operation is
  stalled. There is no syscall-level detector: an operation nobody wrote such a test for is not checked.
  `doc/liveness.md` states there is no watchdog.
- **Confirmed.** What the stall hooks reach. The runtime has three kinds of blocking-pool job: the directory walk
  (`lang/language_runtime/posix/fs_runtime.c:346`), the pooled file operation, which is open, read, write or close
  (`:751`), and name resolution (`lang/language_runtime/posix/thread_runtime.c:4619-4638`).
  `DRIFT_FS_TEST_STALL_MS` stalls the directory walk (`fs_runtime.c:227-237`); `DRIFT_IO_TEST_STALL_MS`, narrowed
  by `DRIFT_IO_TEST_STALL_OPS`, stalls the four pooled file operations (`:517-539, 680-686`). That is five
  operations. Name resolution has no hook, and neither have the console writes
  (`lang/language_runtime/console_runtime.c`), `drift_random_fill` or the socket paths.
- **Confirmed.** Targeted timing tests exist for the scheduler. `D/test_std_fs_read_dir.py:733-779` runs four
  carriers and widens the park window with `DRIFT_TEST_PARK_PAUSE_US`; `:917-972` races a timer against a cancel and
  checks for a single claim; `:1137-1157` uses `DRIFT_TEST_DIRECT_RESUME_PAUSE_MS` and `DRIFT_TEST_NO_REACTOR_THREAD`.
  `D/test_signal_await.py:270-294` measures process CPU ticks to catch a busy spin. The runtime has four such hooks
  (`DRIFT_TEST_PARK_PAUSE_US`, `DRIFT_TEST_DIRECT_RESUME_PAUSE_MS`, `DRIFT_TEST_WORKER_UNPARK_PAUSE_MS`,
  `DRIFT_TEST_NO_REACTOR_THREAD`), each with a fixed delay at one point.
- **Confirmed.** No repeat or soak lane and no seeded perturbation; `tools/run_loop.py` can loop a binary but no
  recipe uses it.
- Open defect: `work/finding-std-streams-regular-file-blocking`.

**12: data races.**
- **Confirmed.** Targeted tests with real parallelism exist: `D/test_channel_close_race.py` (eight carriers,
  concurrent send against receiver drop, checks that every payload is accounted for) and the four-carrier
  `read_dir` tests above. **Observed:** 4 files under `lang/tests` set `max_threads` above 1 (`grep`).
- **Confirmed.** No ThreadSanitizer, helgrind or drd anywhere; no general race detector, so a race is found only
  where a test was written for that interleaving.
- **Confirmed.** The specification defines `Send` and `Sync` (`doc/design/drift-lang-spec.md:1582-1600`) and records
  that v1 does not enforce them in the compiler. The only thread rule the compiler applies is `E_ESCAPE_THREAD`
  (`lang/driftc/borrow_checker_pass.py:509`). So safe code can share non-`Sync` data across carriers today; tests
  for that wait on the enforcement feature (section 5.7).
- Two C unit tests exist for the runtime (`lang/tests/runtime/reactor_stale_fd_event_test.c`,
  `lang/compiler_infra/tests/test_drift_error_phase1.c`).

**13, 20: FFI and the unsafe gate.**
- **Confirmed.** The shipped contract (`doc/design/drift-lang-spec.md:3823-3852`, sections 17.5.1 and 17.5.2):
  an `extern "C"` signature may use `Int`, `Uint`, `Int32`, `Uint32`, `Uint64`, `Byte`, `Bool`, `Float`,
  `RawPtr<T>`, and `Void` as a return type. Not FFI-safe: `String`, `Array`, `Fn`, `FnResult`, `Optional`, structs,
  variants. Not supported at all (`:4474-4484`, section 21.7): `extern "C" struct`, C function pointers, variadics,
  callbacks from C into Drift, `dlopen`, `&T`/`&mut T` parameters. `lang/driftc/type_resolver.py:287-324, 359-375`
  enforces the type list.
- **Observed.** Tests today: 8 `ffi*` fixtures (8 fixtures have `c_sources`), 7 `*unsafe*` fixtures,
  `D/test_ffi_c.py` (13 tests; `:224-232` expects a `String` parameter to be rejected as "not FFI-safe"),
  `D/test_abi_version_stamp.py` (23 tests). The Drift-side wrappers in `std.ffi` (`with_cstr`, `OwnedCStr`,
  `OwnedCBytes`, `CStringScope`, `ReleasedCBytes`) have lifetime and paired-release tests in
  `D/test_b5_ffi_api_teeth.py:2-21` and, under Valgrind, `lang/tests/memcheck/test_b5_owned_types_lifecycle.py:2-17,
  106-122` (which no lane runs, section 2).
- **Confirmed.** errno: `stdlib/std/ffi/ffi.drift` has no errno accessor, so user FFI code has no errno surface. The
  runtime's own mapping from errno to Drift errors is tested with injection hooks
  (`DRIFT_FS_TEST_READDIR_FAIL_ERRNO`, `DRIFT_FS_TEST_CLOSE_FAIL_ERRNO`; `D/test_std_fs_read_dir.py:989-1006`);
  7 driver files reference errno.
- Gap: no test sweeps every FFI-safe type in parameter and return position, and none sweeps the whole rejection
  list; the compiler's layout of runtime structs is not checked against the C headers; the 0.42 brief changes
  `ReleasedCBytes` to move-only.

**14: internal errors and aborts.**
- **Confirmed.** `lang/driftc/driftc.py` `main()` has no catch-all; an uncaught Python exception is a traceback.
  Boundary handlers produce `internal: ...` diagnostics with no issue link. No string `internal compiler error`
  exists in the driver. `AGENTS.md` (Checker / Lowering Contract, Rule 2) requires one.
- **Observed.** 21 test files check for `Traceback`. No test sweeps the 264 compile-fail fixtures for
  `internal:` or `(checker bug)`.
- **Confirmed.** The LLVM module is never verified by the driver; clang rejects invalid IR at link time.
- **Confirmed.** `drift_error_raise` is `abort()` with no message (`lang/compiler_infra/error_dummy.c:88-91`).

**16: build modes.**
- **Confirmed.** `E/pkg_consumer_runner.py` can run every stdlib-importing fixture (about 792) against a signed
  `std.dmp`; `just test` blocks on 10 (`ext-e2e-smoke`) plus 2 (`ext-e2e-boundary`). The 0.31.0 entry notes that its
  own e2e fixture cannot reach the faulty branch in source mode.
- **Confirmed.** What that runner does and does not do. It packages the standard library (`:177-208`) and compiles
  the fixture as a consumer of it (`:441-459`). It never emits the fixture, or any part of it, as a package, and
  it skips fixtures that ship their own producer (`:403-410`). So it sees divergences caused by the stdlib arriving
  as a package, and nothing about a user package boundary. It has no leak check and no Valgrind mode (section 2).
- **Observed.** The user package boundary is tested where someone wrote a test: `lang/tests/packages` (44 files,
  471 tests, a uniform lane of `just test`), `D/test_external_consumer.py` (27 tests), 4 `pkgb_*` fixtures through
  `pkgb_runner.py`. 68 fixtures of the corpus have more than one module (49 of them run a binary); all are
  compiled as one workspace.
- **Confirmed.** A permanent diagnostic exists for comparing the two stdlib modes directly:
  `DRIFT_DUMP_TYPE_QUERIES=1` prints the copy and drop classification of each type
  (`lang/driftc/driftc.py:750-766`; used by `D/test_pkg_typetable_copy_status_divergence.py`).
- **Confirmed.** Debug builds (`DRIFT_DEBUG=1`) are a separate runtime archive; the full corpus is not run in the
  debug lane by any recipe. Two recent defects showed in the debug lane first (std.json depth, the variant
  reference escape in Job 00K).
- **Confirmed.** Artifact contracts differ by build mode too: the 0.36.0 defect was `drift inspect build-info`
  failing on an ASAN-linked binary only (`doc/history.md:491-502`; regression
  `D/test_abi_version_stamp.py::test_build_info_survives_asan_link`).

**18, 19: integer and C undefined behaviour.**
- **Confirmed.** Codegen emits plain `add`/`sub`/`mul`/`sdiv`/`udiv`/`srem`/`urem`/`shl`/`lshr` with no guard
  (`lang/codegen/llvm/llvm_codegen.py:9437-9459`). The specification defines overflow (section "Overflow",
  `doc/design/drift-lang-spec.md:328-331`) and is silent on division by zero and shift counts (`grep`).
- **Observed.** Probes P1 to P3 (section 7).
- **Confirmed.** UBSAN on the C runtime runs today only where a driver test asks for it: 15 files under `D/` pass
  `--sanitize=address,undefined`, and the driver then links the `asan_ubsan` archive, built on demand. 14 of them
  run the program they built, for example `D/test_ref_to_interface_coercion.py:243-260` and
  `D/test_exec_block_admission.py:744-749`. The fifteenth, `D/test_driftc_wrapper_env_modes.py:544-553`, builds only
  and checks the clang flags and the archive path. The e2e runner honours
  `DRIFT_UBSAN=1` (`E/runner.py:269-274, 296-301`), but no recipe sets it, and `just runtime-libs` does not prebuild
  the `ubsan` archives. UBSAN on the Drift side instruments nothing, because user code reaches clang as LLVM IR.

## 4. Evidence from history

Scope: `doc/history.md` lines 1 to 13760, which is 0.40.0 back to the 0.31.0 entry. Every defect fix in the
compiler, runtime or stdlib is a row, whether or not the text labels it LANGUAGE_BUG; the label column keeps the
strict set visible. Features, refactors, packaging, trust and performance entries are left out. The rows are in
Appendix A. The root `history.md` covers 0.33.27 to 0.33.64, which `doc/history.md` does not; its 27 rows are in
Appendix B and are not in the totals below unless stated.

The class, "seen as" and "found by" columns are **Observed** from the text. "First catch" is **Inferred**: the
cheapest test type of section 5 that generates the triggering shape *and* has an oracle that sees the symptom.
Where an earlier revision assigned a type that could not reach the faulty path or whose oracle could not see
the symptom, either the row moved or the test type in section 5 was extended; the changed rows (14 in the second
revision, 10 in the third) are listed in `PROGRESS.md`.

### 4.1 Counts by class (176 rows)

| Class | Rows | Seen as | Found by (where stated) |
|---|---|---|---|
| Compiler internal error (ICE) | 39 | compile error 37, link 2 | downstream 15, feature work 7, lane 3 |
| False rejection | 36 | compile error | downstream 22, audit 4 |
| Double free | 16 | crash 8, sanitizer only 5 | downstream 6, audit 3 |
| Leak | 11 | leak only | lane 5, audit 4 |
| Scheduler correctness | 10 | hang 5, wrong timing 5 | downstream 4 |
| Miscompile | 9 | wrong output 5, crash 2 | downstream 2, feature work 2 |
| Other (diagnostics, tooling, stdlib logic) | 9 | mixed | downstream 5 |
| Build-mode divergence | 8 | reject 4, ICE, link, accept | downstream 3 |
| Implicit copy | 6 | silent accept 5 | probes 2 |
| Zeroed / uninitialized read | 6 | wrong output 4 | probes 1 |
| Invalid borrow accepted | 5 | silent accept | review, feature work, audit |
| Use after free | 5 | sanitizer only 4 | downstream 2 |
| Other missing check | 4 | silent accept | audit 2 |
| Carrier starvation | 3 | hang | downstream 1 |
| Compiler recursion | 3 | RecursionError | downstream 1, lane 1 |
| Stack overflow | 2 | SIGSEGV | probes 1 |
| Data race | 2 | not stated | not stated |
| Runtime abort without message | 1 | abort | not stated |
| FFI | 1 | clang rejects IR | feature work |
| Out of bounds, heap exhaustion | 0 | | |

With Appendix B added (203 rows): ICE 45, false rejection 42, double free 20, leak 12, miscompile 11.

### 4.2 Which classes produce most bugs

- **Observed.** By count: internal errors and false rejections (75 of 176). Both are the same root shape, "two
  language features meet on a path nobody compiled": a lambda at a `Callback` slot, a `match` on a borrowed variant,
  a call that returns `&T` followed by a projection, a typed catch through an alias.
- **Observed.** By harm: the ownership group (double free 16, leak 11, copy 6, zeroed read 6, borrow 5, use after
  free 5 = 49). 10 were silent acceptances, 10 showed only under a sanitizer, 11 were leaks, 10 crashed a normal run.
- **Observed.** Scheduler, race and carrier defects (15) arrive in batches: the 0.33.32 batch (9 rows) and three
  separate stale-wake fixes (0.31.83, 0.31.86, 0.31.89) with one symptom, `conc.sleep` returning at once after an
  earlier park.
- **Observed.** Zero rows for out-of-bounds and heap exhaustion. **Inferred:** bounds checks are emitted centrally
  and work; heap exhaustion is untested, so absence of rows is absence of looking.

### 4.3 Recurring trigger shapes

**Observed** from the entries; each is an axis for section 5.

1. *Value of a control-flow expression that owns something*: ternary and `match` results, match on a field, a
   lambda's block tail (0.34.1 three rows, 0.40.0 four rows, 0.33.39, the open Copy-aggregate finding).
2. *Field or index projection out of an owned value or a temporary*: `h.res`, `mk().root`, `arr[i].s.f`,
   `make(n).a`, captured `p.field` (0.40.0, 0.34.1, 0.33.58, 0.33.19, 0.33.69 to 0.33.75).
3. *Closure environments*: capture kind, zero-back, alias marks, drop thunks, nested boxed callbacks, a callback
   moved across `conc.spawn` (18 of the 63 rows between 0.33.1 and 0.33.83).
4. *Bound versus inline*: `val r = f(); r.x.m()` works and `f().x.m()` does not, or the reverse (0.31.74, .87, .88,
   .90, 0.33.38, 0.33.43, 0.34.1). The 0.33.91 rule that deletes redundant `&` moved correct code onto the
   double-freeing inline form.
5. *Same body, different container*: named function against lambda (Job 00K controls), free function against
   associated function, function pointer and boxed callback (0.33.91, 0.35.0), statement against expression form.
6. *Type substitution*: `Int32`/`Uint32`, `Byte`, `Float`, `Void`, heap against static String, a type with a
   destructor, a move-only payload (0.33.64, 0.33.37, 0.31.80, 0.31.96, 0.33.3). Static String literals hide
   double releases; three entries say so.
7. *Names and visibility*: a user local called `t1`, sibling binders with one name, an alias in place of a type, a
   private error where a `pub` one worked (0.33.45, 0.33.88, 0.31.97, 0.31.103, 0.31.106, 0.31.63).
8. *Module and package boundary*: correct in one compilation unit, wrong when the callee lives in another module or
   a published package (8 primary rows; 8 more rows of other classes show in only one build mode).
9. *Throw path*: cleanup on the unwind edge (0.31.107, 0.33.46, 0.33.35).
10. *Handle lifecycles in the stdlib*: `VirtualThread<T>` R1 to R8, park kinds followed by `sleep`, cancel against
    each wait kind.
11. *One fault in an otherwise valid program*: a wrong element type, an undeclared throw, a lambda whose
    throwability does not fit, was accepted or produced a cascade of unrelated diagnostics (0.33.91, 0.35.0,
    0.31.106, 0.31.30).

### 4.4 First-catching test, by type

**Inferred.** Test types are defined in section 5.

| First catch | Rows | Classes |
|---|---|---|
| T2 equivalence rewrites | 64 | false rejection 31, ICE 22, miscompile 6, package divergence 5 |
| T2- breaking rewrites (must be rejected) | 4 | missing check 3, diagnostics 1 |
| T1+ ownership matrix, runs | 22 | double free 9, ICE 6, copy 2, zeroed read 2, use after free 2, leak 1 |
| T1- ownership matrix, must-reject twins | 18 | borrow 5, copy 4, zeroed read 3, double free 2, ICE 2, use after free 1, missing check 1 |
| T9 operation sequences | 19 | scheduler 8, leak 3, carrier 2, double free 2, others 4 |
| An existing lane or test did catch it | 11 | leak 5, ICE 3, compiler recursion 1, double free 1, false rejection 1 |
| T4 fuzzing with a crash oracle | 7 | ICE 6, other 1 |
| T3 build-mode differential | 6 | package divergence 2, false rejection 1, leak 1, double free 1, artifact contract 1 |
| T5 scheduler stress | 6 | race 2, scheduler 2, use after free 1, double free 1 |
| T7 resource-bound sweeps | 5 | stack 2, compiler recursion 2, abort 1 |
| T8 FFI contract tests | 2 | FFI 1, leak 1 |
| T6 carrier detector | 1 | carrier 1 |
| T10 invariant checkers | 1 | checker state 1 |
| None of the proposed types | 10 | stdlib logic and diagnostics text 4, miscompile 3, false rejection 2, package emission 1 |

T1 together is 40 rows, T2 together 68. The 84 labelled rows split: T2 31, T1+ 14, T1- 14, T9 12, an existing
lane or test 4, T7 3, T3 2, T2- 2, T6 1, none 1. The one labelled row with no proposed type (0.33.70) is credited
to its hand-written regression below. The 49 memory-safety rows split: T1+ 16, T1- 15, T9 7, an existing lane 6,
T3 2, T5 2, T8 1.

**Which boundary a package row needs.** The third revision separates two things the earlier ones merged.
*Stdlib as a package* is a build mode: the same fixture, with the standard library arriving as `std.dmp`. T3 runs
it, and 4 history rows need exactly that (0.31.95 link error, 0.31.10 and 0.31.11 classification divergence and
the leak it caused, 0.31.0 double drop). *A user package boundary* is not a build mode of an existing fixture: the
fixture has to be split into a producer package and a consumer, which among the proposed types only a rewrite
does (T2, rewrite (c) in section 5.2). 8 rows need that and moved from T3 to T2: lines 2312, 2324, 3283, 3673,
5318, 5408, 5852, 9652. Their symptoms are all compile-time (false rejection or internal error in the producer or
the consumer), which the T2 oracle sees.

**Rows an existing lane or test caught (11).** These need no new test type; what they show is which lane has to
run before a change is certified. **Observed** from the history text; paths checked on the source commit.

| Row (line) | Lbl | Lane that caught it | Cases named in the history | Regression in the tree |
|---|---|---|---|---|
| 0.33.79 (2218) | - | memcheck leg of the full suite | `E/main_argv_content`, `E/array_extend_borrowed_source_string_no_uaf` | the same two fixtures |
| 0.33.33 (3053) | L | a direct stage-2 pass test written for the first cycle-guard fix; it exposed the second walker | `lang/tests/stage2/test_string_arc_recursive_type_guard.py` (that name is gone) | `lang/tests/stage2/test_drop_classifier_recursive_type_guard.py` (same shape: hand-built cyclic `TypeTable`, pass run directly) |
| 0.31.94 (6891) | - | memcheck leg (`DRIFT_MEMCHECK=1`), `Invalid free()` | `E/array_pop_move_out_non_copy` and the `E/std_regex_*` fixtures | the same fixtures |
| 0.31.91 (7162) | L | memcheck e2e | `E/std_io_file_builder_chunked_large` | `E/borrow_tmp_match_loop_outer_scope_drop` |
| same entry (7175) | - | memcheck e2e | 6 of the 7 `E/std_io_*` fixtures of that slice | the same fixtures |
| 0.31.84 (7904) | - | driver suite after certification | `test_compiler_provenance_survives_link` (no test of that name on the source commit) | build-info tests in `D/test_abi_version_stamp.py` |
| 0.31.82 (8065) | - | stage-2 pytest lane after certification | `lang/tests/stage2/test_maybe_uninit_local_lowering.py` (links a binary) | `D/test_codec_gzip_native_deps.py` |
| 0.31.40 (10926) | L | e2e corpus in the full driver gate of 0.31.39 | `E/concurrent_cancel_before_start_race_stress`, `E/concurrent_sleep_task_join_timeout_regression`, `E/et_budget_yield_forward_progress`, `E/et_close_no_stale_replay`, `E/et_pending_replay_no_hang` (a sixth, `..._race_stress_diagnostic`, is no longer in the tree) | `D/test_generic_callback_lambda_throwability_inference.py` |
| 0.31.37 (11157) | - | certify-lane smoke compile | the smoke compile itself | none named |
| 0.31.12 (12601) | - | memcheck, partial-move fixtures | `E/match_subset_bind_leaves_unbound_fields_dropped` | `lang/tests/memcheck/test_partial_move_copy_binder_string_slot_leak.py` (in no lane, section 2) |
| 0.31.8 (12754) | L | ownership-ledger triage over the e2e corpus (Phase 3A, compile-time) | leak in `std.json::_parse_object_throwing` | `lang/tests/stage2/test_hir_to_mir_path_insensitive_moved_locals.py`, `lang/tests/stage2/test_drop_flags.py` |

The two 0.33.33 rows are different tests. Line 3035 (the validation that was skipped on the package-consumer
path) is a front-end rejection: a sweep over recursive type shapes in source and package mode (T7c) generates it,
and `D/test_recursive_value_type_package_path.py` pins it. Line 3053 (walkers in stage 2 with no cycle guard) cannot
be reached from source at all, because the driver now rejects the cyclic type before stage 2
(`lang/driftc/driftc.py:12364-12375`); it was found, and is still pinned, by a test that hands a malformed
`TypeTable` to the pass directly. The second revision counted it under T7c, which was wrong; it is credited to
that existing test. T7 now also proposes that direct test for every type-graph walker (section 5.6), as a second
net, not as a first catch.

**Labelled rows the first revision left without a test (3).**

| Row (line) | Now | Why this type sees it | Regression in the tree |
|---|---|---|---|
| 0.33.91 (1285) `Array.extend` accepted a wrong element type | T2- | replace one argument by a value of another type; expect a type-mismatch diagnostic at that argument | `D/test_array_extend_source_type.py::test_bare_wrong_source_is_type_mismatch` |
| 0.31.63 (9545) private error fields not projected | T2 | visibility toggle: `pub error` to `error` inside one module must not change output | `D/test_pub_error_throw_catch.py::test_throw_private_error_projects_fields_through_synthesized_diagnostic` |
| 0.31.30 (11892) Unknown-receiver cascade | T2- | inject one throwability fault into a lambda; expect exactly one diagnostic, at the lambda | `D/test_callback3_bare_lambda_param_inference.py::test_p7_throws_mismatch_does_not_cascade_unknown_param_diagnostics` |

**Row 0.33.70 (line 2680, labelled): package emission that must be rejected.** `--emit-package` serialized a
snapshot taken before type-checking, without the capture decision for a projected lambda capture; the fix makes
emission fail with a diagnostic and write no package (`doc/history.md:2680-2693`). The second revision gave it to
T3. That was wrong twice: T3's package runner never emits the fixture as a package, and a "same verdict as source
mode" comparison would have rewarded the silent emission, since source mode accepts the program. The expectation
is specific to emission (rejected, with this diagnostic, and no `.dmp` written) and cannot be derived from the
source-mode result. It is credited to the hand-written regression
`lang/tests/packages/test_package_emit_projected_capture_rejected.py` (three tests: two rejections that also assert
no artifact, one control that still packages). T2's package-split rewrite could act as a second net only for
shapes whose emission expectation has been recorded (section 5.2); it is not counted.

**Rows none of the proposed types catch (the other 9, all unlabelled).** Each has a hand-written regression; they
stay hand-written. `D/test_string_byte_view.py` and `E/std_parse_int_bytes` (line 1689, a documented offset contract);
`D/test_blocking_executor_exports.py` (2117); `D/test_ref_to_interface_pkg_topology.py` (2304);
`E/scalar_match_const_*` (2939); `D/test_dotted_output_scratch_paths.py` (3623);
`D/test_stdlib_pub_error_carriers.py` (9128); `E/pub_error_synthesized_variant_field_projection` (9573);
`D/test_exception_context_json.py` (10059); `D/test_pretty_type_name_diagnostic_rendering.py` (11790).

Caveats. T1 and T2 need a memcheck or alloc-track run to see the 21 memory defects that do not crash; ASAN alone
is not enough for defects in Drift-emitted code (P6). Grammar fuzzing alone scores low: 6 of the 39 internal
errors are reachable by syntax-level mutation; the others need a well-typed program that reaches lowering. The 11
rows an existing lane or test caught are mostly leaks under memcheck, found after the change was written, some
after certification.

## 5. Proposed test types

**Proposed** throughout. Cost to build is in Jobs (one Job = one implementation plus review cycle of the size this
repository runs today). "Where" uses the lanes of section 2 plus a nightly lane, which does not exist yet (Open,
section 9).

Run-cost estimates are **Inferred** from these figures; nothing here was run as a lane.

- C = 30 s for one compile with the source stdlib (**Observed**: 27 to 36 s, five samples). A compile that ends in
  a front-end diagnostic takes about 10 s (**Observed**: 6 s and 10 s for two compile-error fixtures; 14 s and
  18 s when the failure is the entry-point check, which comes later).
- Run of a small compiled program: under 1 s (**Observed**: 1 ms, 2 ms and 0.55 s for three concurrency fixtures).
- J = 16 parallel jobs in the e2e runner (one per physical core); 8 pytest workers in the worker gate.
- So one pass over N one-program fixtures costs about N x 30 / 16 seconds: 150 fixtures 5 minutes, 136 fixtures
  4.5 minutes, the 1393-fixture corpus 44 minutes of compile time at most.
- Valgrind adds a start-up cost per binary, assumed 2 to 5 s for small programs (**Open**: not measured; workers
  may not run that lane). ASAN and UBSAN builds compile through the same pipeline at the same cost.

### 5.1 T1: ownership-shape matrix, wider, with must-reject twins

- **What.** Extend `E/__ownership_matrix__/_gen.py`. New axes, from 4.3: control-flow wrapper (ternary, match arm
  value, block tail, loop body with `break`/`continue`, early `return`, throw path through `try`/`catch`); projection
  depth (`a.b.c`, `arr[i].f`, `mk().f`, through a `&T`-returning call); container (named function, immediate lambda,
  stored lambda, boxed callback, nested boxed callback, callback moved to `conc.spawn`); capture kind (move, copy,
  share, implicit); types (Copy-declared aggregate holding a String, `Optional<String>`, variant with a
  destructor, interface value, `Arc<T>`, `Box<T>`, `Array<Token>` once legal, `Int32`).
- **Twins (T1-).** For each positive cell, generate the illegal neighbour and expect a diagnostic with a code: use
  after move, second use of a consumed place, copy of a non-Copy value (including a by-value `match` on a non-Copy
  field, the two 0.40.0 rows), write while borrowed, returning or storing a reference to a local (directly, inside
  `Optional`, inside a user variant, through a capture), mutation of a container with a live element borrow. Each
  twin has a named-function control so a difference between containers is itself a failure.
- **Oracle and archive selection.** The generated fixtures do *not* set `alloc_track_leak`, so the environment of
  the pass alone picks the runtime archive. Four passes over the same fixtures:

  | Pass | Selected by | Runtime archive | What it sees |
  |---|---|---|---|
  | counters and leaks | `DRIFT_ALLOC_TRACK=1`, no sanitizer variable | `alloc_track` | destructor counters (exactly one `destroy` per value), exit 0, String contract aborts, live blocks at exit |
  | memcheck | `DRIFT_MEMCHECK=1` | `default`, under Valgrind | every load and store, including Drift-emitted code; definite and indirect leaks |
  | ASAN + UBSAN | `DRIFT_ASAN=1 DRIFT_UBSAN=1`, alloc-track off | `asan_ubsan` | the C runtime and libc calls: double free, heap misuse reached through the runtime, undefined behaviour in C |
  | negative | none (compile only) | none | compile exit 1 with the expected code, never `internal:` |

  The first pass replaces the plain run: the `alloc_track` archive is the default archive with the allocator
  wrapped, and the fixtures check their own counters in it. The ASAN pass must not have `DRIFT_ALLOC_TRACK` set,
  otherwise it silently links the uninstrumented archive (section 2); Job 1 makes the runner refuse that
  combination. Until Job 5 (ASAN instruments Drift code) lands, memcheck is the pass that sees use after free in
  generated code. The package-mode variants run through `pkgb_runner.py`, which has no allocation tracking
  (section 2): their first pass checks counters and exit code only, and their leak oracle is the memcheck pass
  (`just ownership-matrix-pkgb-memcheck` exists) until Job 4 ports tracking into that runner.
- **Catches.** Classes 1, 2, 3, 5, 6, 7, 14a; 40 history rows, the five open holes of section 3.1.
- **Build.** 3 Jobs: (a) twins and the container axis on the existing sites, (b) control-flow and projection axes,
  (c) type axis and package-mode variants through `pkgb_runner.py`. Pairwise combination, not the full product:
  the full product of the axes above is over 10^5 cells; pairwise coverage is a few hundred cells packed into about
  100 to 150 fixtures.
- **Run.** About 150 fixtures, each pass compile-bound: counters-and-leaks pass 5 minutes; negative twins are in
  the same generated files where the language allows several errors per file, otherwise about 10 s each; memcheck pass
  5 minutes plus Valgrind start-up, 6 to 15 minutes; ASAN+UBSAN pass 5 minutes plus one archive build.
- **Where.** Generator freshness check and a named subset of about 16 fixtures in the worker gate (counters-and-leaks
  pass only, about 1 minute at 8 workers); the counters-and-leaks pass and the negatives in `just test`; memcheck
  and ASAN+UBSAN passes in the owner full suite, which already runs `just test` under each.
- **Risk.** The first runs will fail on the open findings. Cells that hit a known open finding carry an explicit
  expected-failure entry in the generator table naming the defect, removed by the fixing Job, so the matrix can
  land before the fixes without masking them.

### 5.2 T2: rewrites of existing fixtures

- **What, equivalence (T2).** A tool that takes a passing fixture and applies one rewrite that must not change
  behaviour, then compiles and runs both. Rewrites, from 4.3: bind an inline subexpression to a `val` and the
  reverse; wrap an expression in a block, an immediately-invoked lambda, `true ? e : e`, a one-arm `match`; wrap a
  statement in `try { } catch` that rethrows; move a function body into a lambda, an associated function, a method;
  move a function to a second module, and to a second package; rename locals and binders to compiler-like names
  (`t1`, `__bb_entry`) and to each other's names in sibling scopes; replace a type by an alias; toggle visibility
  inside one module (`pub error` to `error`, `pub fn` to `fn`); replace `Int` by `Int32`/`Uint32`/`Uint64`, a static
  String by a heap String, a struct by one with a destructor counter.
- **What, breaking (T2-).** The same tool applies one rewrite that must make the program invalid: replace one
  argument by a value of another type; remove a `move`; add a `throw` of an error the signature does not declare;
  make a lambda throw at a `nothrow` slot; add two independent faults in two functions.
- **Package split (rewrite c).** The tool moves declarations into a producer module, emits it with
  `--emit-package` and signs it the way `pkgb_runner.py` does for its four fixtures, and compiles the rest as a
  consumer. This is the only proposed test that puts a user package boundary into an arbitrary fixture; T3 does
  not (section 5.4). Its expectations are per step and are never inherited from the source-mode result:
  emission either succeeds, and then the consumer's verdict, exit code and stdout must equal the original's; or
  emission is rejected with a diagnostic on the reviewed emission allow-list, and then no `.dmp` file may exist.
  A shape whose emission must be rejected (a projected lambda capture, since 0.33.70) is recorded on that list
  as must-reject, so a silent emission of it fails.
- **Oracle.** T2: same exit code and stdout as the original; no `Traceback`, no `internal:`, no clang error. A
  rewrite that the language legitimately rejects (for example a capture that now needs `move`) must fail with a
  diagnostic code from an allow-list per rewrite; anything else is a finding. Under memcheck the rewritten program
  must also be clean. T2-: the compile fails; the expected diagnostic code is reported at the rewritten site; each
  injected fault is reported (no suppression of an independent one); no diagnostic mentions an `Unknown` type or a
  compiler-internal name at another site.
- **Catches.** Classes 14a, 21, 17, 16 (the user-package half), missing checks, and through the memory lanes 1
  and 2; 68 history rows first (64 + 4), 83 with Appendix B. 8 of the 64 need the package split.
- **Build.** 3 Jobs: (a) the rewrite engine on the Lark parse tree with source spans
  (`lang/driftc/parser/grammar.lark` is a single file, kept in sync with the spec by
  `tools/check-spec-grammar-single-source.py`), with the syntactic rewrites and the breaking rewrites; (b)
  type-aware rewrites, which need the checker's types (outlining, type substitution); (c) module and package split.
- **Run.** One rewrite of one fixture is one compile; a package split is two compiles and a signing step, about
  a minute. A fixed sample of 30 is 1 minute at 16 jobs. A seeded sample
  of 200 per night is 6 to 7 minutes. A full pass (the 799 fixtures that exit 0, times about 15 rewrites, 11985
  compiles) is about 6 hours at 16 jobs.
- **Where.** A fixed seed sample of about 30 in `just test`; a rotating seed in the nightly lane; a full pass before
  certification. Failures are minimised and checked in as ordinary regressions.
- **Risk.** The allow-list of legitimate rejections is where real defects can hide; it is reviewed like test
  expectations.

### 5.3 T9: operation-sequence tests for stdlib lifecycles

- **What.** Small model-based tests: enumerate short sequences of operations on one handle and check an invariant.
  First models, from 4.3 item 10: (a) `VirtualThread<T>`, `Future<T>`, `FutureGroup<T>`: spawn ok or submit error,
  then any order of cancel, join, join_timeout, join_any, drop, with payload types Int, String, move-only,
  destructor counter; invariant: each payload destroyed exactly once, no hang. (b) Park kinds in pairs: sleep,
  timed I/O wait that times out, I/O wait that completes at once, blocking-pool job, condvar wait, signal wait,
  each followed by `sleep(d)`; invariant: elapsed time is at least `d`. (c) Cancel against each wait kind;
  invariant: returns `cancelled` within a bound. (d) Channel send/receive/close/drop orders. (e) Container
  iterator invalidation sequences. (f) Readiness sources left in each terminal state (peer hangup on a FIFO, a
  signal delivered with no waiter, a closed socket) while every virtual thread is parked.
- **Oracle.** Destructor counters, elapsed-time bounds, a per-test timeout, alloc-track; then memcheck. Plus an
  **idle-CPU invariant**: while every virtual thread is parked, the process CPU time (`utime + stime` from
  `/proc/<pid>/stat`) over a one-second window stays under a small bound. A timeout or an elapsed-time check does
  not see a reactor that spins while the program still makes progress; `D/test_signal_await.py:270-294` already
  measures it this way for one case. This is what catches the 0.33.68 signalfd spin and the 0.37.0 FIFO hangup spin.
- **Catches.** Classes 15, 1, 2, 3, 11; 19 history rows, including all eight `VirtualThread` rows, four of the
  five stale-wake rows and both busy-spin rows.
- **Build.** 2 Jobs (lifecycle models; park, cancel and idle models). The sequences are generated into a few Drift
  programs each, in the style of the ownership matrix.
- **Run.** About 20 generated programs: 40 s of compile at 16 jobs; runs are bounded by the sleeps and the idle
  windows, budget 60 s per program, 2 minutes in parallel. Under 3 minutes normal; budget 10 minutes under memcheck
  (the timing invariants need `--fair-sched=yes` and loose bounds there; the idle-CPU invariant is skipped under
  Valgrind).
- **Where.** `just test`; memcheck and ASAN in the owner full suite; a subset in the worker gate.

### 5.4 T3: build-mode differential

- **What.** Run the same fixture, unchanged, in every build mode and compare. Modes: (S) standard library from
  source against the standard library as a signed `std.dmp` (`E/pkg_consumer_runner.py` exists, about 792
  fixtures); (D) normal against `DRIFT_DEBUG=1`; (C) a front-end check without `--entry` against full elaboration
  with `--entry` against the test-helper pipeline; (X) the PEX binary against the module
  (`E/pex_e2e_runner.py` exists).
- **What it is not.** T3 never emits a fixture as a package: mode (S) packages the standard library and compiles
  the fixture as its consumer (section 3.1, class 16). A user package boundary, and every expectation about
  `--emit-package` of user code, belongs to T2's package split (section 5.2) and to the hand-written package
  tests. The second revision counted 9 such rows here; they are moved (section 4.4).
- **Oracle.** (a) Same compile verdict, exit code and stdout in every mode; the existing `expected.json`. This is
  sound for these modes because each of them is meant to preserve the behaviour of a whole program; it is not
  applied to package emission, where the right answer can be a rejection. (b) Artifact contracts on the produced
  binary in every build mode, the sanitizer builds included: `drift inspect build-info <binary> --json` succeeds
  and reports the same compiler and ABI version, and the ABI stamp check passes. The 0.36.0 defect was visible
  only to such a read on an ASAN-linked binary; comparing exit code and stdout cannot see it. (c) A leak check in
  mode (S). It does not exist today: `pkg_consumer_runner.py` passes `alloc_track_enabled=False`, adds no allocator
  wrappers and reads no statistics (`:324-338, 502-557`), so setting `DRIFT_ALLOC_TRACK=1` for that pass changes
  nothing. The Job ports the three pieces from the source runner (`E/runner.py:285-318` archive choice and
  `--wrap` flags, `:479-495` the statistics check, `:860-874` the per-fixture and environment switch). Then the
  comparison is: live blocks at exit in mode (S) equal live blocks in source mode for the same fixture. That is
  what sees the 0.31.11 leak, which existed only with the packaged stdlib. Until the port lands, that row is
  pinned by `D/test_drop_policy_copy_short_circuit_bug.py` (the classification, no run-time leak check) and by
  `lang/tests/memcheck/test_pkg_vs_raw_stdlib_drop_policy_divergence.py` (under Valgrind, in no lane until Job 1).
  (d) A classification comparison in mode (S): compile both modes with `DRIFT_DUMP_TYPE_QUERIES=1` and require the
  copy and drop classification of every type to agree. That sees the 0.31.10 divergence at compile time, before
  it becomes a leak or a double drop.
- **Catches.** Class 16 (the stdlib-package half) and masked cases of 1, 2, 3, 8; 6 history rows first: 4 in mode
  (S), 1 in mode (C), 1 by the artifact read.
- **Build.** 1 Job: make `pkg_consumer_runner.py` blocking over its whole selection with a reviewed exclusion list;
  port allocation tracking into it (and into `pkgb_runner.py`, same three pieces); the classification comparison;
  a debug-lane pass; the artifact-contract reads for five binaries per build mode; a comparison report. The port
  is the only new code of substance; the rest is wiring.
- **Run.** Mode (S): 792 fixtures, at most 25 minutes if a compile against `std.dmp` costs what a source-mode
  compile costs (**Open**: it may be much less; the owner command is in section 8). The pass runs once, with
  tracking on; the check reads one line at exit and adds no measurable time. The source-mode counts it is compared
  with need tracking on for the same 792 fixtures in source mode: either the ordinary e2e pass of the full suite
  is run with `DRIFT_ALLOC_TRACK=1` (no extra pass; **Open** whether every fixture is clean under it, not run
  here), or one more source pass over those fixtures, at most 25 minutes. The classification comparison uses the
  output of the same two compiles (**Open**: the size of that output, not measured). Debug lane: one more corpus
  pass, at most 44 minutes of compile time. Artifact reads: seconds.
- **Where.** Owner full suite for modes (S) and (D); the 12 blocking cases stay in `just test`.

### 5.5 T11: lane hygiene, using what already exists

- **What.** (a) Wire the unrun test directories of section 2 into a lane, or delete them with a reason.
  (b) Add `just test-memcheck` and `lang-memcheck-stdlib-pkg` to the owner full suite. (c) Run the ASAN leg of the
  full suite with `DRIFT_UBSAN=1` as well, so the whole corpus links `asan_ubsan`, and prebuild that archive in
  `just runtime-libs`. (d) Archive selection: under a sanitizer variable the e2e runner links the sanitizer archive
  even for fixtures that set `alloc_track_leak`, and checks their leak expectation in the non-sanitizer passes only;
  `DRIFT_ALLOC_TRACK=1` together with a sanitizer variable is an error. Today those 50 fixtures run uninstrumented
  in the ASAN lane. (e) Turn on ASAN leak detection, after measuring false reports from fiber stacks. (f) A
  corpus-wide assertion that no compile-fail fixture prints `Traceback`, `internal:` or `(checker bug)`.
  (g) Re-verify the ownership-corpus baseline, which names 0.35.0.
- **Catches.** Classes 3, 19, 14a, and whatever the unrun suites cover.
- **Build.** 1 Job, small. (c), (d) and (e) may surface existing reports that need triage first.
- **Run.** (c), (d), (f): no extra pass, they change what an existing pass links or checks. (b): 102 tests, each a
  compile and a Valgrind run, about 8 minutes at 8 workers (**Open**: not measured, command in section 8). (a):
  about 280 unit tests by `def test_` count (97 + 173 + 3 + 3 + 4), expected a few minutes (**Open**: not run here).
- **Where.** Owner full suite; (a) and (f) in `just test`.

### 5.6 T7: resource-bound sweeps

- **What.** (a) Depth sweeps: for every stdlib routine that walks a nested value (std.json, regex, drop glue of
  nested containers, `clone`, `Diagnostic` rendering, formatters) generate inputs at depth 10^2 to 10^6 on a
  default fiber, normal and debug builds; expect a result or a documented error, never a signal. (b) Genuine fiber
  overflow by recursion belongs to Job 005 and is not repeated here. (c) Compiler depth sweeps: nesting of types,
  generic instantiation depth, method chains, match nesting, long expressions on one line, and recursive or cyclic
  type shapes (direct, through a generic, through an alias, through `Optional`/`Array`/`Arc`), each in source mode
  and with the type defined in a package; expect a diagnostic or a successful build, never `RecursionError`, a
  traceback or a clang failure. These sweeps stop at the front end for cyclic types, because the driver rejects
  them before stage 2. So (c) has a second part that does not go through the driver: for every pass that walks the
  type graph recursively, a direct test on a hand-built cyclic `TypeTable`, in the shape of the existing
  `lang/tests/stage2/test_drop_classifier_recursive_type_guard.py`; it must terminate and return the documented
  fixpoint. The Job starts by listing those walkers; today one has such a test. (d) Heap: run selected programs
  under `RLIMIT_AS` and expect the runtime's allocation-failure message; size arithmetic at the edges (`repeat`,
  `with_capacity`, `reserve`, buffer sizes) expects a defined error. (e) Index sweeps over every indexable stdlib
  type: a defined error, or an abort that prints a message.
- **Large frames are a separate test with its own Job** (Job 11 in section 6), because neither this sweep nor Job
  005 covers them. Facts: one guard page below each fiber stack and no stack probing in generated code
  (**Confirmed**, section 3.1); that a large frame can step over the guard is **Inferred** and not reproduced.
  The test: on a spawned fiber with the default 256 KiB stack, recurse with small frames until less than one page
  is left, then call a function whose frame is much larger than a page (64 KiB and 1 MiB) and whose first write is
  to the far end of the frame. A debug-runtime test hook maps a canary region directly below the guard page so the
  result does not depend on what `mmap` happened to place there. **Expected outcome:** the process stops with the
  guard-page fault (SIGSEGV today, the Job 005 message once that lands) before the function runs; the canary is
  unmodified; the marker printed after the call never appears. Any other result (the marker is printed, the canary
  is changed, or the fault address is below the guard page) is a memory-safety defect in safe code and is handled
  as a LANGUAGE_BUG: the failing test first, then the fix (stack probing in codegen, a frame-size limit, or a wider
  guard; **Open**, the owner's choice). The same test on the root thread and in the debug build.
- **Catches.** Classes 8, 9, 10, 4, 14b; 5 history rows first; probes P4 and P5.
- **Build.** 2 Jobs (stdlib depth and heap; compiler depth), plus the large-frame Job. (d) needs an owner ruling on
  what allocation failure must print.
- **Run.** (a), (d), (e): about 12 programs in two build modes, depth and index as run-time arguments, so 24
  compiles and many short runs: about 2 minutes at 8 pytest workers. (c): the source changes with the depth, so
  every point is a compile. Budget: 6 nesting shapes at 5 depths (16, 64, 256, 1024, 4096) in source mode, and 6
  recursive type shapes in source and package mode, 42 compiles, each with a 120 s timeout that counts as a
  failure. Expected 42 x 30 / 8 = under 3 minutes; bounded at 42 x 120 / 8 = 11 minutes. The direct walker tests
  are unit tests with no compile: seconds. Large frames: 2 programs in 2 build modes, 4 compiles, about 1 minute.
- **Where.** `just test`; debug lane in the owner full suite.

### 5.7 T5 and T6: scheduler stress, race detection, carrier detector

What exists (section 3.1): targeted tests that widen one window with a fixed delay (`DRIFT_TEST_PARK_PAUSE_US` and
three more hooks), run four or eight carriers, and check an invariant (single claim, every payload accounted for).
They pin the interleavings someone has already thought of. T5 adds the two things that are missing.

- **T5 what.** (a) *Seeded soak lane.* Generalise the four existing hooks into one seeded hook in the debug
  runtime (`DRIFT_TEST_SCHED_SEED`): at park, unpark, claim, direct resume, worker unpark and teardown it yields or
  sleeps for a pseudo-random time derived from the seed, so a failure reproduces from its seed. The e2e runner
  gets a "run the built binary N times" option; today it compiles once per run.
  (b) *General race detector.* Build the runtime with `-fsanitize=thread` and run the two C unit tests and a C
  driver for the park/unpark, reactor and blocking-pool paths. **Open:** whether TSAN can follow the hand-written
  context switch (`lang/language_runtime/posix/drift_context.S`); if not, restrict TSAN to the C-level harness
  without fibers. (c) `Send`/`Sync`: the specification defines them and v1 does not enforce them, so there is
  nothing to test yet; must-reject tests for sharing non-`Sync` data across carriers belong to the Job that adds
  the enforcement (a feature dependency, not budgeted here).
- **T5 workload.** The 136 names are four different things (counts from section 3.1):

  | Group | Fixtures | In the repeat lane |
  |---|---|---|
  | compile-error fixtures | 4 | no: there is no binary; they stay compile checks in the ordinary e2e pass |
  | build their own executor | 6 (5 with one carrier, 1 with two) | yes, with seeds, at the carrier count they set; never overridden |
  | default executor, expectation holds on any carrier count | at most 126 | yes, with seeds, on four carriers |
  | default executor, expectation assumes one carrier | the rest of the 126 | yes, with seeds, on one carrier |

  A fixture such as `E/concurrent_default_executor_override` proves a saturation property that holds only with
  the one worker it configures, so forcing four carriers on it would break a correct test. The 126 fixtures on
  the default executor run on one carrier today, and nothing can change that from outside (section 3.1): running
  them on four needs a new test-only control in the debug runtime (`DRIFT_TEST_DEFAULT_CARRIERS`, **Proposed**).
  Which of them keep their expectation on four carriers is **Open**: 59 of the 136 carry a `stdout` expectation,
  and an output order that is fixed on one carrier need not be on four. So the Job begins with a triage run that
  marks each of the 126 in its `expected.json` as "any carrier count" or "one carrier only", reviewed like any
  expectation change. A fixture that fails on four carriers is either a real race, which is a finding, or a
  fixture that assumes one carrier, which is marked; it is never silently dropped from the lane. Driver race tests
  keep their own configuration (`D/test_channel_close_race.py:80-88` uses eight carriers on purpose; 6 driver files
  set a carrier count in their programs) and are repeated by a seed loop inside the test, because each compiles
  its own program.
- **T5 oracle.** The fixture's own expectation, no hang within the timeout, the idle-CPU invariant of T9 where the
  fixture ends parked, and the runtime assertions of T10(b) when built.
- **T6 what.** A watchdog in the `debug` runtime archive (`DRIFT_DEBUG=1` builds; the default archive gets none,
  see open question 5): a carrier that has not returned to its scheduler loop for longer than a threshold while
  its run queue is non-empty prints the liveness dump and aborts. The liveness interrogator already keeps the
  state (`doc/liveness.md`). Then a sweep over the operations that can block in the kernel, scoped by what a test
  can actually stall (section 3.1):

  | Operation | Stall control today | What the sweep needs |
  |---|---|---|
  | file open, read, write, close (4) | `DRIFT_IO_TEST_STALL_MS` with `DRIFT_IO_TEST_STALL_OPS` | nothing new |
  | directory walk (1) | `DRIFT_FS_TEST_STALL_MS` | nothing new |
  | name resolution (1) | none: the pool job calls `getaddrinfo` with no hook | one new stall hook in that job function |
  | console write to stdout and to stderr (2) | none | no hook: a real condition, the stream connected to a pipe that nobody reads until it is full |
  | socket accept, connect, send, receive (4) | none | no hook: a real loopback peer that does not connect, accept or read |

  So 5 operations can be swept today and 12 after one new hook and two small harnesses. The second revision's
  "about 40 operations" was a guess and is withdrawn; the runtime has three kinds of blocking-pool job and a
  short list of other kernel calls. `drift_random_fill` is left out: `getrandom` blocks only before the kernel
  pool is initialised and a test cannot stall it. The console row is next to, but not the same as, the open
  finding `finding-std-streams-regular-file-blocking` (std streams on a regular file): `drift_console_write` calls
  `fwrite` on stdout (`lang/language_runtime/console_runtime.c:19`), and that it blocks the carrier on a full pipe
  is **Inferred**; this case would show it, and would then fail until it is fixed.
- **T6 pass condition.** A silent watchdog alone proves nothing, because an operation that was never stalled
  leaves it silent too. A case passes only with all of these. (1) *The operation was stalled:* its measured
  duration is at least the stall time, and for the hooked operations the runtime's entry counter advanced
  (`drift_fs_test_walk_entries`, `drift_fs_test_file_op_entries` are exported for tests); a case whose operation
  returned early fails as "not stalled". (2) *Another virtual thread made progress during the stall:* a counter
  thread recorded at least a fixed number of increments between the start and the end of the stalled call.
  (3) *In the debug build, the watchdog was armed and stayed silent.* A positive control in every run proves it
  is armed: a test-only call that blocks the carrier on purpose must make the watchdog fire with the liveness
  dump. In the normal build the same programs run with (1) and (2) only. The existing FIFO, regular-file and
  `read_dir` tests already check (1) and (2) for their operations.
- **Catches.** Classes 12, 15, 11, and class 1 at teardown; 7 history rows first (T5 6, T6 1), more as a second net
  for T9.
- **Build.** T5: 2 Jobs (seeded hook, carrier control, triage and the repeat lane; TSAN harness). T6: 1 Job
  (watchdog, the name-resolution hook, the two harnesses, the sweep); a user-visible runtime change only if the
  watchdog ships outside test builds (Open).
- **Run.** T5(a): one compile pass over the 132 fixtures that produce a binary, against the debug archive:
  132 x 30 / 16 = about 4 minutes. The triage run happens once, inside the Job, and is not a lane cost. Repeats:
  at most 126 x N runs on four carriers, 4 at a time on 16 cores, plus 6 x N at the fixtures' own carrier count.
  With a mean run of 1 s (**Open**: three fixtures measured at 1 ms, 2 ms and 0.55 s; fixtures with sleeps and
  timeouts take longer), N = 5 is 126 x 5 / 4 = under 3 minutes and N = 50 is 26 minutes; every fixture the triage marks
  "one carrier only" runs 16 at a time and shortens this. Driver race tests: about 5 tests, N runs of about 2 s
  inside each, 8 minutes at N = 50 if run one after another. Budget: N = 5 in the owner full suite, 8 minutes
  with the compile pass; N = 50 nightly, 40 minutes. T5(b): a C harness, no Drift compile; budget 5 minutes.
  T6 sweep: today's scope is 5 operations in 2 programs, each built in the normal and the debug build: 4 compiles
  and 10 stalls of 2 s, about 1 minute at 8 workers. With the new controls, 12 operations in 4 programs: 8
  compiles and 24 stalls of 2 s plus the positive control, under 3 minutes.
- **Where.** T5: nightly lane and before certification; N = 5 in the owner full suite. T6 sweep: `just test` for
  the normal build, the debug lane of the owner full suite for the watchdog.

### 5.8 T8: FFI contract tests

The first revision budgeted calls that the specification excludes. Since the second revision this section follows
the shipped contract (section 3.1, class 13) and splits the work by what can run today.

- **(a) Supported extern calls.** One C helper library and one generated Drift caller. For every FFI-safe type
  (`Int`, `Uint`, `Int32`, `Uint32`, `Uint64`, `Byte`, `Bool`, `Float`, `RawPtr<T>`), as each of the first eight
  parameters and as the return type, with boundary values (0, 1, maximum, minimum, sign bit set, NaN and
  infinities); `Void` returns; out-parameters through `RawPtr<T>`; more than six integer and more than eight
  float arguments, so stack-passed arguments are covered. The helper checks what it receives and echoes it.
  Oracle: values round-trip exactly. Existing: 8 `ffi_c_*` fixtures and `D/test_ffi_c.py` cover a handful of
  signatures.
- **(b) Drift-side wrappers (`std.ffi`).** Ownership pairing for `with_cstr`, `CStringScope`, `OwnedCStr`,
  `OwnedCBytes`, `ReleasedCBytes`: each buffer released exactly once, by the side that owns it, on the normal path
  and on the throw path; the C helper counts frees. Existing: `D/test_b5_ffi_api_teeth.py` and
  `lang/tests/memcheck/test_b5_owned_types_lifecycle.py` already check lifetimes and paired release; the work is
  to put the memcheck file into a lane (Job 1) and to add the missing cells: the throw path, and the must-reject
  twin for copying a `ReleasedCBytes` once the 0.42 brief makes it move-only.
- **(c) Rejection tests.** Every type the specification lists as not FFI-safe (`String`, `Array`, `Fn`,
  `FnResult`, `Optional`, struct, variant) in parameter and in return position, and every unsupported form
  (`extern "C" struct`, C function pointer, variadic, `&T`/`&mut T` parameter): rejected with the FFI diagnostic,
  never `internal:`. Existing: one case (`D/test_ffi_c.py:224-232`, `String` parameter). Plus the unsafe gate: each
  unsafe operation without `--allow-unsafe` is rejected.
- **(d) Not testable today, feature dependencies.** Callbacks from C into Drift, callbacks on a foreign thread,
  structs by value and C function pointers are excluded by the specification (section 21.7). Tests for them are
  part of whatever Job adds the feature; they are not budgeted here and no follow-up Job below contains them.
- **(e) errno.** Two separate things. *User FFI:* `std.ffi` has no errno accessor, so the only correct pattern
  today is a C shim that returns errno as its result. **Inferred:** reading errno in a second extern call would be
  wrong even if an accessor existed, because a virtual thread can move to another carrier between the two calls.
  The test here is documentation-shaped: a fixture that shows the shim pattern and passes. A user-visible errno
  surface would be a language/stdlib feature (owner's decision, **Open**, section 9). *Runtime error mapping:* the
  runtime's own wrappers map errno to Drift errors, tested today with injection hooks for two operations
  (`read_dir`, `close`). Proposed: an errno-mapping sweep that gives each runtime wrapper with a failure path an
  injection point and checks the Drift error kind and message for a table of errno values.
- **(f) Compiler to runtime helpers.** Heap `String` arguments passed by value to runtime externs are released
  exactly once (the 0.31.92 `drift_env_get` leak): a generated caller for every runtime extern that takes a
  `String`, under alloc-track. Generated C `_Static_assert`s on size and offset for every runtime ABI struct the
  compiler lays out itself, produced from the compiler's layout tables. Duplicate identical `extern "C"`
  declarations across modules compile (the 0.33.82 row).
- **Catches.** Classes 13, 20, 3; 2 history rows. Low count in history, but downstream packages (TLS, MariaDB
  client) live on this boundary and the 0.42 brief changes it.
- **Build.** 2 Jobs: (a) + (c) + (f); (b) + (e).
- **Run.** (a), (f): 2 or 3 generated programs, about 1 minute at 8 workers. (c): about 30 rejection cases, 10 s
  each when one file holds one error, under 1 minute at 8 workers. (b), (e): about 6 programs, 1 minute, and the same
  again under memcheck. Under 4 minutes in total.
- **Where.** `just test`; the memcheck part in the owner full suite.

### 5.9 T4: fuzzing with a crash oracle

- **What.** (a) Token-level mutation of corpus files (delete, duplicate, swap, splice two files) and (b) grammar
  generation from `grammar.lark`.
- **Phases.** Two invocations of the driver. *Front end only:* `driftc` with neither `-o` nor `--emit-ir`; the
  driver returns before code generation in that case (`lang/driftc/driftc.py:14066-14070`). *Full pipeline:* the
  same input with `-o`, for inputs the front end accepted. (`--test-build-only` is not a phase switch: it only
  enables `@test_build_only` declarations, `driftc.py:9723-9725`; the first revision was wrong about it.)
- **Oracle.** The compiler exits 0 or 1 with diagnostics that have codes and spans; never a traceback,
  `internal:`, a hang past a timeout, or memory growth past a limit; no diagnostic text contains a
  compiler-internal identifier.
- **Catches.** Classes 14a, 10; 7 history rows first. Lower yield than T2 for the reason in 4.4, but it is the only
  type that exercises error recovery and diagnostics on invalid input.
- **Build.** 1 Job for (a), 1 Job for (b). Needs T11(f) and a top-level internal-error handler first, otherwise
  every finding is "a traceback".
- **Run.** Time-boxed at 30 minutes per night. Without a batch mode every input pays the stdlib load: 10 s for
  a rejected input, 30 s for an accepted one, so 16 jobs give about 1000 to 3000 inputs per night. **Open:** an
  in-process batch mode that loads the stdlib once; it would raise that by an order of magnitude or more and is
  the first thing the Job should measure.
- **Where.** Nightly lane only; findings become regressions.

### 5.10 T10: invariant checkers in test builds

- **What.** (a) An independent MIR check, enabled for the whole corpus in test runs: on every path each owned
  local is dropped or moved exactly once, and no load follows a move. The ownership ledger hard gates cover part of
  this; the proposal is a second, path-sensitive implementation that shares no code with lowering. (b) Runtime
  assertions in the debug archive for single-claim resume and park-token state. (c) LLVM verification of every
  emitted module in test runs. (d) Checker-state assertions in test runs: no `Unknown` type reaches MIR, every
  call node has its `CallInfo`, and a speculative probe leaves the checker state as it found it (the 0.35.0 row).
- **Catches.** Classes 1, 2, 3, 5 at compile time for every fixture, with no run; class 15; 1 history row first
  and a second net under T1 and T2.
- **Build.** (a) is the largest item here: a design Job first, then 2 to 3 Jobs. It overlaps the registered
  refactor trigger "Carry implicit-move classification structurally from borrow-check to MIR lowering"
  (`doc/refactor_triggers.md`) and the self-hosting plan; it should be decided with them. (b) 1 Job. (c), (d) small.
- **Run.** Nothing exists to measure, so these are budgets the Jobs must meet, not estimates. (a): at most 5% of
  compile time, 1.5 s on a 30 s compile, which is about 2 minutes on a corpus pass at 16 jobs. (c): bounded by
  what clang already spends; compiling the 7.4 MB module of a ten-line program at `-O2` takes 2.7 s (**Observed**),
  and a parse-and-verify step is a fraction of that (`opt` is not in the worker image, so the step itself is not
  measured). (b), (d): assertions on existing state, no measurable cost; (b) exists only in the debug archive.
- **Where.** `just test` and the worker gate, since none of it needs a sanitizer.

### 5.11 T12: integer semantics

- **What.** Tests for division and remainder by zero, `Int::MIN / -1`, shift counts at and above the width, overflow
  of `Int`/`Uint` in normal and debug builds, narrowing casts.
- **Blocked on a ruling.** The specification is silent on division by zero and shift counts; today they are LLVM
  undefined behaviour in safe code (probes P1, P3). No test can be written until the owner decides the semantics.
  This plan proposes none: `AGENTS.md` reserves that to the owner.
- **Build.** 1 Job after the ruling.
- **Run.** One generated program with the case chosen by a run-time argument: about 6 operations by 6 integer
  types by 6 edge values, 216 cases, in the normal and the debug build. 2 compiles and 432 runs of milliseconds
  each (one process per case, so a trap in one does not hide the next): about 1 minute. If the ruling also covers
  constant operands, about 20 compile-time rejection cases at 10 s each: under 1 minute at 8 workers.
- **Where.** `just test`; the worker gate can run it.

### 5.12 Summary

| Type | Classes | History rows first | Build | Added run time | Runs in |
|---|---|---|---|---|---|
| T11 lane hygiene | 3, 14a, 19 | (enables others) | 1 Job | 8 min (`test-memcheck`); the rest changes existing passes | owner suite, `just test` |
| T1 matrix and twins | 1, 2, 3, 5, 6, 7 | 40 | 3 Jobs | 5 min per pass; 1 min gate subset | gate subset, `just test`, owner suite |
| T2 rewrites, T2- | 14a, 17, 21, 16, 1, 2 | 68 | 3 Jobs | 1 min sample; 7 min nightly; 6 h full pass | `just test` sample, nightly, pre-cert |
| T9 operation sequences | 15, 1, 2, 3, 11 | 19 | 2 Jobs | 3 min; 10 min under memcheck | `just test`, owner suite |
| T3 build-mode differential | 16, 3 | 6 | 1 Job | up to 25 min stdlib-package pass (up to 25 more for source-mode leak counts), up to 44 min debug pass | owner suite |
| T7 resource sweeps, large frames | 8, 9, 10, 4, 14b | 5 | 3 Jobs | 2 min + 3 min (bounded 11) + 1 min | `just test`, owner suite |
| T5 stress and TSAN | 12, 15 | 6 | 2 Jobs | 8 min at N = 5; 40 min nightly; 5 min TSAN | owner suite, nightly, pre-cert |
| T6 carrier detector | 11 | 1 | 1 Job | 1 min for the 5 operations stallable today; under 3 min for 12 | `just test`, owner suite (debug) |
| T8 FFI contract tests | 13, 20 | 2 | 2 Jobs | under 4 min | `just test`, owner suite |
| T4 fuzzing | 14a, 10 | 7 | 2 Jobs | 30 min box | nightly |
| T10 invariant checkers | 1, 2, 3, 5, 15 | 1 | 4 to 5 Jobs | budget: 5% of compile time | `just test`, gate |
| T12 integer semantics | 18 | 0 | 1 Job after a ruling | 1 to 2 min | `just test`, gate |

## 6. Follow-up Jobs, in order

Cheapest and highest yield first. Release suggestions are relative: these are test-only changes unless noted, so
by the versioning rule they ride with the next release that is cut rather than forcing one. Items marked
*visible* change compiler or runtime behaviour and need a minor bump of their own.

| # | Job | Objective (one line) | Release | Classes |
|---|---|---|---|---|
| 1 | Lane hygiene | Wire the unrun test directories and `test-memcheck` into lanes; `DRIFT_UBSAN=1` on the ASAN leg; sanitizer archive wins over alloc-track in sanitizer passes; corpus-wide "no internal error" assertion; re-verify the corpus baseline. | next (0.41) | 3, 14a, 19 |
| 2 | Matrix twins and containers | Add must-reject twins and the named-function / lambda / boxed-callback axis to the ownership matrix, with expected-failure entries for the open findings. | 0.41, before the borrow-checker fixes land so they are measured against it | 6, 7, 1, 2 |
| 3 | Matrix control flow and projections | Add the control-flow wrapper, projection depth and throw-path axes with destructor counters; passes per section 5.1. | 0.42, with the Copy-by-declaration work | 1, 2, 3, 5, 7 |
| 4 | Build-mode differential | Make the stdlib-package runner blocking over its whole selection in the owner suite, with allocation tracking ported into it and a type-classification comparison; add a debug-lane corpus pass and artifact-contract reads per build mode. | 0.42 | 16, 3, 8 |
| 5 | ASAN instruments Drift code | In `--sanitize=address` builds mark generated functions `sanitize_address`, and annotate fiber switches for ASAN; expected-failure triage of what the ASAN lane then reports. *visible* | 0.42 (minor bump) | 1, 2, 4 |
| 6 | Lifecycle sequences | Generated operation sequences for `VirtualThread`/`Future`/`FutureGroup` and channels with payload-type axis. | 0.42 | 15, 1, 2, 3 |
| 7 | Park, cancel and idle sequences | Pairs of park kinds followed by `sleep`, cancel against each wait kind, readiness sources left in terminal states; timing and idle-CPU invariants. | 0.42 | 15, 11 |
| 8 | Rewrite engine, syntactic | Rewrite tool on the parse tree: bind/inline, wrap, rename, visibility, and the breaking rewrites; fixed-seed sample in `just test`. | 0.43 | 14a, 21, 17 |
| 9 | Internal-error handler | Top-level handler: every uncaught compiler exception becomes one "internal compiler error" with context (Checker / Lowering Contract, Rule 2). *visible* | 0.43 (minor bump) | 14a |
| 10 | Stdlib depth and heap sweeps | Depth sweeps for nested-value routines and drop glue on a default fiber in both lanes; size-arithmetic edge tests; index sweeps. | 0.43, after Job 005 | 8, 9, 4, 14b |
| 11 | Large frames and the guard page | Test that a frame larger than the guard page cannot step over it (expected outcome in section 5.6); if it can, fix it as a LANGUAGE_BUG. *visible if a fix is needed* | 0.43, after Job 005 | 8b |
| 12 | Matrix types and package mode | Type axis (Copy aggregate with String, interface value, `Arc`, `Box`, `Int32`) and `pkgb` variants, whose leak oracle is the memcheck pass or the tracking ported by Job 4. | 0.43 | 1, 2, 7, 16 |
| 13 | Rewrite engine, module and package split | Move declarations to another module and to a signed producer package; emission expectations recorded per shape (accepted, or rejected with no artifact); compare the consumer with the original. | 0.44 | 16, 14a, 21 |
| 14 | Rewrite engine, typed | Outlining into lambda / method / associated function, type substitution, alias substitution. | 0.44 | 14a, 21, 17, 1, 2 |
| 15 | Carrier watchdog | Watchdog in the debug archive for a carrier stuck with a non-empty queue; sweep of the 5 operations that have stall controls, then name resolution, console and socket operations with one new hook and two harnesses; each case proves the stall and the progress. *visible if shipped outside tests* | 0.44 | 11 |
| 16 | Seeded scheduler soak lane | One seeded perturbation hook at park, unpark, claim, resume, teardown; a test-only carrier-count control; triage of the 126 default-executor fixtures; run-N-times option in the e2e runner. | 0.44 | 15, 12, 1 |
| 17 | FFI supported calls and rejections | Sweep every FFI-safe type in parameter and return position; every not-FFI-safe type and unsupported form rejected; runtime struct layout asserts; String-taking runtime externs under alloc-track. | 0.44 | 13, 20, 3 |
| 18 | `std.ffi` wrappers and errno mapping | Throw-path and move-only cells for the `std.ffi` owners; errno-mapping sweep over runtime wrappers with injection hooks. | with the 0.42 `ReleasedCBytes` change if possible, else 0.44 | 13, 3 |
| 19 | Compiler depth sweeps | Type nesting, instantiation depth, chains, recursive type shapes in source and package mode; diagnostic expected, never `RecursionError`. | 0.45 | 10, 14a |
| 20 | TSAN harness | C-level harness for park/unpark, reactor and blocking pool under ThreadSanitizer; decide fiber support. | 0.45 | 12 |
| 21 | Token and grammar fuzzing | Nightly, time-boxed, crash oracle; needs Job 9 and a measurement of an in-process batch mode. | 0.45 | 14a, 10 |
| 22 | Integer semantics tests | After the owner rules on division by zero and shifts. *visible* | when ruled | 18 |
| 23 | MIR ownership verifier, design | Design Job for an independent exactly-once drop check; decide against the refactor-trigger registry and self-hosting. | after 0.45 | 1, 2, 3, 5 |

Why this order. Job 1 costs least and makes later results visible. Jobs 2 and 3 address the class with the worst
outcomes and line up with the borrow-checker and Copy work already briefed for 0.41 and 0.42, which otherwise will
be verified by hand-written probes again. Job 5 is small in the compiler (**Inferred**: one function attribute
plus the fiber annotations) and turns the existing ASAN lane into a check of generated code; it is not first
because its first run is likely to need triage and it is a visible change. Jobs 4, 6 and 7 reuse existing runners
and generators; Job 4 has few history rows of its own (6) but is mostly wiring and gives package mode its first
leak check. The rewrite engine (8, 13, 14) has the highest row count but is a new tool, so it follows the cheap
extensions; within it the package split (13) now comes before the typed rewrites (14), because 8 history rows
need a user package boundary and nothing else proposed here creates one. The soak lane, TSAN and fuzzing have the
highest build cost per history row and need a nightly lane. The FFI Jobs contain only what the shipped contract
allows; callbacks from C and structs by value wait for their feature.

Not proposed as Jobs here because they are already tracked: Job 005 (fiber overflow diagnostics for recursive
overflow), the five open soundness findings of section 3.1, `finding-std-streams-regular-file-blocking`. Not
proposed because they depend on a feature that does not exist: `Send`/`Sync` enforcement tests, C-to-Drift
callback tests.

## 7. Candidate defects seen while measuring

**Observed** on the source commit, default flags unless stated. Sources and commands are in `PROGRESS.md`. None is
fixed or worked around here. They are reported for the owner to classify and file; I did not create finding
folders outside this one.

| Probe | Program | Result | Note |
|---|---|---|---|
| P1 | `10 / b` with `b == 0` at run time | exit 10, no message | IR is a bare `sdiv`; the specification does not define division by zero. LLVM undefined behaviour in safe code. |
| P2 | `Int::MAX + 1` | wraps to negative, exit 7 | Allowed for release builds by the specification ("may wrap"); debug-build trapping ("should trap") not tested. |
| P3 | `1u64 << 70` | result is neither 0 nor 64 | Bare `shl`; shift count is not defined by the specification. LLVM poison in safe code. |
| P4 | recursion 5 * 10^7 deep on `main` | SIGSEGV, exit 139, empty stderr | Root thread, 8 MiB stack. Same class as Job 005, which is scoped to fibers. |
| P5 | `text.repeat(s, n)` with `len(s) * n` over 2^63 | abort, exit 134, empty stderr | `stdlib/std/text.drift` computes `sn * n` unchecked; a `nothrow` function aborts with no message. |
| P6 | array push and index loop, built with `--sanitize=address` | runs correctly; 0 of 1490 emitted functions carry `sanitize_address`; the object has no `__asan_report_*` / `__asan_load*` / `__asan_store*` reference | Not a defect in a program; a hole in the ASAN lane. Drift-emitted loads and stores are unchecked under ASAN. Job 5. |

- P1 and P3 are the strongest: suspected subsystem is LLVM codegen of integer division and shifts
  (`lang/codegen/llvm/llvm_codegen.py:9437-9459`). Whether they are LANGUAGE_BUGs or a specification gap is the
  owner's call (**Open**); the regression tests are Job 22.
- P5 **Inferred:** the wrapped size makes a small buffer, and the bounds check in `buffer_write` then fails inside a
  `nothrow` function, which ends in the silent `drift_error_raise`. Not verified beyond the exit code.
- P6 **Confirmed** cause: the only `sanitize_address` text in the module is the `no_sanitize_address` on the
  build-info global (`lang/codegen/llvm/llvm_codegen.py:1463-1478`); clang instruments only functions that carry
  the attribute when it compiles IR. Limits: one program, ASAN only; whether adding the attribute produces false
  reports on fiber stacks is **Open** and is the triage part of Job 5.

## 8. Commands for the owner

Not run here (long, or lanes a worker may not run). All from the repository root.

- `just test-memcheck` and `just lang-memcheck-stdlib-pkg`: are they green on this commit, and how long do they take?
- `just ext-e2e-report`: full stdlib-package pass; time and number of differences from source mode. (It has no
  leak check and no Valgrind mode today; that is Job 4.)
- `DRIFT_ALLOC_TRACK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize`: is the
  whole corpus clean under allocation tracking in source mode? If yes, the T3 leak comparison needs no extra
  source pass.
- `DRIFT_DEBUG=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize`: corpus in the
  debug lane.
- `./.venv/bin/python3 -m pytest lang/tests/checker lang/tests/tools lang/tests/modules lang/driftc/checker/tests
  lang/driftc/core/tests`: the directories no recipe runs.
- `ASAN_OPTIONS=detect_leaks=1:halt_on_error=1 just ownership-matrix-asan`: how many leak reports with leak
  detection on, and are any false (fiber stacks)?
- `just certify`: does the 0.35.0 corpus baseline still verify at 0.40.0?
- Corpus-wide UBSAN trial: `DRIFT_ASAN=1 DRIFT_UBSAN=1 PYTHONPATH=. ./.venv/bin/python3
  lang/tests/codegen/e2e/runner.py --summarize`: how many `runtime error:` reports, and how long compared with the
  ASAN leg alone?
- The 50 alloc-track fixtures under ASAN with the sanitizer archive: no command exists today (the fixture key
  forces the `alloc_track` archive); this is Job 1(d).
- `DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $(ls
  lang/tests/codegen/e2e | grep '^om_')`: Valgrind cost per small fixture, for the T1 and T9 estimates.

## 9. Open questions for the owner

1. Is there a nightly lane outside this repository? T2, T4 and T5 assume one; without it they shrink to
   fixed-seed samples in the owner full suite.
2. May workers run a small sanitizer subset in the gate (the generated matrix only)? The current rule forbids it;
   the plan relies on alloc-track and runtime contract aborts in the gate instead.
3. Division by zero and shift counts: trap, throw, or defined result? (section 7)
4. Allocation failure: what must the runtime print, and is it part of the user contract? (T7)
5. Should the carrier watchdog exist in shipped debug builds or only in test builds? (T6)
6. Should Appendix B's source, the root `history.md`, be merged into `doc/history.md`? It holds 0.33.27 to 0.33.64
   and is not referenced by the brief.
7. Large frames: if Job 11's test shows the guard page can be stepped over, which fix: stack probing in generated
   code, a compile-time frame-size limit, or a wider guard?
8. Should user FFI get an errno surface, or is "return errno from the C shim" the documented contract? (T8e)
9. Is instrumenting Drift code under `--sanitize=address` wanted (Job 5), given it changes what that flag does?
10. Is a test-only control for the default executor's carrier count acceptable in the debug runtime (Job 16)?
    Without it the soak lane can perturb timing but cannot add parallelism to the 126 default-executor fixtures.

## Appendix A: `doc/history.md` since 0.31.0, classified

Columns. *line*: line in `doc/history.md` on the source commit. *lbl*: L = the text says LANGUAGE_BUG, C = CORE_BUG,
R = RUNTIME_BUG, `-` = not labelled. *class*: section 3 names; ABORT is class 14b, ACCEPT is a missing check other
than borrow or copy, OTHER is diagnostics, tooling or stdlib logic. *seen as*: ICE compile-time internal error, REJ
false rejection, ACC silent acceptance, CRASH signal or abort in a normal run, SAN visible only under
Valgrind/ASAN, WRONG wrong output or timing, HANG, LEAK, LINK, DIAG diagnostic text, n/s not stated. *found by*: DS
downstream team, LANE an in-tree lane, AUD audit, tripwire or hand-written probe matrix, REV review, FEAT while
building or fixing something else, n/s not stated. *first catch*: section 5 type; `T1+` matrix run, `T1-`
must-reject twin, `T2` equivalence rewrite (the package split included), `T2-` breaking rewrite, `E` an existing
lane or test caught it (table in 4.4), `-` none proposed (list in 4.4).

Three found-by values come from `work/` rather than the history text: rows 5, 43 and 85 of 0.40.0 (Job 00K
probes, `work/finding-open-bug-recheck/PROGRESS.md`). The eight 0.33.1 rows R1 to R8: R1 was the downstream report,
R2 to R8 came from the hand-enumerated matrix written in response, recorded as AUD.

| ver | line | lbl | defect | class | seen as | found by | first catch |
|---|---|---|---|---|---|---|---|
| 0.40.0 | 5 | L | std.json encode_canonical / clone_deep recurse per nesting level; default fiber overflows | STACK | CRASH | AUD | T7 |
| 0.40.0 | 43 | L | bare read of a Destructible struct copies it; destroy runs twice | COPY | ACC | AUD | T1- |
| 0.40.0 | 59 | L | structural Copy walk ignored destructors on variants | COPY | ACC | n/s | T1- |
| 0.40.0 | 85 | L | by-value read of a non-Copy field of an owned value copies the field | COPY | ACC | AUD | T1- |
| 0.40.0 | 107 | L | match h.opt on a non-Copy field cleared the field | UNINIT | WRONG | n/s | T1- |
| 0.40.0 | 108 | L | match o.h.opt copied the nested field and destroyed it twice | DF | n/s | n/s | T1- |
| 0.40.0 | 110 | L | for x in h.items iterated over a copy of the field | COPY | ACC | n/s | T1+ |
| 0.40.0 | 111 | L | for x in h.items rejected when h is a reference | REJECT | REJ | n/s | T2 |
| 0.40.0 | 113 | L | for over a Copy/ConstShare field inside a lambda aborted the compiler | ICE | ICE | n/s | T2 |
| 0.40.0 | 115 | L | match on a Copy field holding a String cleared it; second match aborts | UNINIT | CRASH | n/s | T1+ |
| 0.40.0 | 117 | L | compiler-written throw_self rebuilt a pub error from field copies | COPY | CRASH | n/s | T1+ |
| 0.37.0 | 235 | L | std.io file open/read/write/close ran blocking syscalls on the carrier | CARRIER | HANG | n/s | T6 |
| 0.37.0 | 272 | - | reactor kept a FIFO hangup latched; virtual thread busy-spun | CARRIER | HANG | n/s | T9 |
| 0.37.0 | 287 | - | cancelled virtual thread retried reactor file I/O until the deadline | SCHED | HANG | n/s | T9 |
| 0.36.0 | 491 | L | ASAN build padded .drift_build_info; drift inspect failed | OTHER | WRONG | DS | T3 |
| 0.35.0 | 578 | L | block-bodied lambda with interface-typed tail value lost its coercion | ICE | ICE | n/s | T2 |
| 0.35.0 | 584 | L | stored lambda ending in a throwing value-match returned 0 | MISCOMPILE | WRONG | n/s | T2 |
| 0.35.0 | 587 | L | stored lambda ending in a throws call reached LLVM as FnResult<Unknown> | ICE | ICE | n/s | T2 |
| 0.35.0 | 611 | - | divergent function with a dead break: missing return reached MIR lowering | ICE | ICE | FEAT | T4 |
| 0.35.0 | 670 | L | extracted stored lambda left orphaned callsite entries; validator rejected | ICE | ICE | n/s | T2 |
| 0.35.0 | 688 | - | speculative call probe mutated state its rollback could not restore | OTHER | n/s | AUD | T10 |
| 0.35.0 | 710 | - | global error-cascade suppressor hid an independent Unknown | ACCEPT | ACC | n/s | T2- |
| 0.35.0 | 734 | L | any value use of a pending stored-lambda binding was rejected | REJECT | REJ | n/s | T2 |
| 0.35.0 | 748 | L | bare lambda in a Callback-typed let/return slot reached MIR as raw HLambda | ICE | ICE | n/s | T2 |
| 0.35.0 | 760 | L | associated calls bypassed the callbackN wrapper for Callback params | ICE | ICE | n/s | T2 |
| 0.35.0 | 782 | - | borrowing a named function crashed lowering (AttributeError) | ICE | ICE | n/s | T4 |
| 0.34.2 | 840 | - | annotated Result binding initialised with Ok(v) rejected | REJECT | REJ | n/s | T2 |
| 0.34.2 | 841 | - | unannotated val r = Ok(v) passed checking, ICE in codegen | ICE | ICE | n/s | T2 |
| 0.34.2 | 842 | - | return Ok(v) double-wrapped the result | MISCOMPILE | n/s | n/s | T2 |
| 0.34.1 | 901 | - | borrow of a ternary/match rvalue at a &T formal double-freed | DF | CRASH | n/s | T1+ |
| 0.34.1 | 928 | L | owned ternary result bound to a variable double-freed | DF | CRASH | n/s | T1+ |
| 0.34.1 | 966 | - | inline match in argument position typed Void: no matching overload | REJECT | REJ | n/s | T2 |
| 0.34.1 | 982 | L | field projection of an rvalue temp at a &T formal released twice | DF | CRASH | DS | T1+ |
| 0.33.91 | 1283 | L | associated-function bare &T arguments accepted, clang rejected the IR | ICE | ICE | AUD | T2 |
| 0.33.91 | 1285 | L | Array.extend accepted a mismatched element type and ran | ACCEPT | ACC | AUD | T2- |
| 0.33.91 | 1287 | L | module-less Ref/fn type keys stamped with caller module; impl unreachable | REJECT | REJ | AUD | T2 |
| 0.33.91 | 1290 | L | nested-index borrow argument rejected with a spurious copy error | REJECT | REJ | AUD | T2 |
| 0.33.91 | 1295 | L | boxed-callback dispatch rejected a legal &mut argument | REJECT | REJ | AUD | T2 |
| 0.33.91 | 1359 | L | fn-pointer call with a bare place at &T accepted, then invalid IR | ICE | ICE | n/s | T2 |
| 0.33.91 | 1386 | - | keyword argument on a function value: internal "(checker bug)" | ICE | ICE | REV | T4 |
| 0.33.91 | 1392 | - | arity-mismatch diagnostic on a function value: UnboundLocalError | ICE | ICE | REV | T4 |
| 0.33.90 | 1423 | - | recursive std.json parser overflowed a default fiber on deep input | STACK | CRASH | n/s | T7 |
| 0.33.90 | 1482 | - | Destructible local conditionally moved then overwritten: ICE | ICE | ICE | FEAT | T1+ |
| 0.33.88 | 1604 | L | sibling typed catches reusing one binder name rejected | REJECT | REJ | n/s | T2 |
| 0.33.88 | 1620 | L | string_byte_at out of range aborted with no message | ABORT | CRASH | n/s | T7 |
| 0.33.88 | 1689 | - | parse_int_bytes returned an absolute offset, documented as relative | OTHER | WRONG | n/s | - |
| 0.33.84 | 1982 | - | "lit" + move s: ICE on the string release-arm tripwire | ICE | ICE | DS | T1+ |
| 0.33.83 | 2029 | L | match-arm bodies skipped the explicit-move call-argument gate | UNINIT | WRONG | n/s | T1- |
| 0.33.83 | 2036 | L | by-value match of a non-Copy place untracked; re-match reads zero | UNINIT | WRONG | n/s | T1- |
| 0.33.83 | 2046 | L | match on a move-captured scrutinee in a lambda read a zeroed payload | UNINIT | WRONG | n/s | T1+ |
| 0.33.82 | 2082 | - | lambda hoisted from a generic instantiation lost type-parameter bindings | ICE | ICE | DS | T2 |
| 0.33.82 | 2091 | - | lambda return inference took the return of a nested lambda | REJECT | REJ | FEAT | T2 |
| 0.33.82 | 2096 | - | unqualified module const in a method body: missing binding_id | ICE | ICE | DS | T2 |
| 0.33.82 | 2105 | - | duplicate identical extern "C" declarations emitted twice | FFI | ICE | FEAT | T8 |
| 0.33.82 | 2117 | - | BlockingExecutor names missing from std.concurrent exports | REJECT | REJ | DS | - |
| 0.33.79 | 2218 | - | ArrayIndexLoad misclassified; a String reference orphaned (in branch) | LEAK | LEAK | LANE | E |
| 0.33.79 | 2231 | - | callback env drop ran destroy on a moved-out capture slot | DF | CRASH | DS | T1+ |
| 0.33.79 | 2260 | - | Arc<T>.get() on a self-referential T: RecursionError | CREC | ICE | DS | T7 |
| 0.33.78 | 2272 | - | &outer(&inner(move x)) rejected | REJECT | REJ | DS | T2 |
| 0.33.77 | 2304 | - | two generic-interface impls on one struct dispatched through each other | MISCOMPILE | WRONG | FEAT | - |
| 0.33.77 | 2312 | - | E-IMPL-DUPLICATE rejected impls with different type arguments | REJECT | REJ | FEAT | T2 |
| 0.33.77 | 2324 | - | package-loaded impls not seeded; widening invisible | PKG | REJ | FEAT | T2 |
| 0.33.77 | 2367 | - | owned upcast of a non-implementing type: NotImplementedError | ICE | ICE | FEAT | T4 |
| 0.33.76 | 2405 | - | E_ESCAPE_REF_CAPTURE false positive for a non-retaining parameter | REJECT | REJ | DS | T2 |
| 0.33.75 | 2478 | - | COPY-kind capture-slot read not marked alias; String released twice | DF | SAN | REV | T1+ |
| 0.33.75 | 2483 | - | whole-root REF capture read lacked the alias mark (latent) | DF | n/s | AUD | T1+ |
| 0.33.74 | 2514 | L | nested boxed callback capturing the outer lambda's parameter: SSA ICE | ICE | ICE | n/s | T2 |
| 0.33.74 | 2523 | L | boxed callback copied a &T capture's raw pointer into a heap env | BORROW | ACC | n/s | T1- |
| 0.33.74 | 2527 | L | implicit BORROW capture stored a stack address in an escaping env | BORROW | ACC | n/s | T1- |
| 0.33.74 | 2557 | L | interface-typed field read by value lowered to a raw alias | COPY | ACC | n/s | T1- |
| 0.33.70 | 2591 | L | REF projected lambda capture crashed LLVM codegen | ICE | ICE | FEAT | T2 |
| 0.33.70 | 2611 | L | capture env REF-load / COPY construction missed the alias mark | DF | SAN | FEAT | T1+ |
| 0.33.70 | 2655 | L | Copy struct with a String captured via projection: heap use after free | UAF | SAN | REV | T1+ |
| 0.33.70 | 2680 | L | --emit-package serialized pre-typecheck HIR without the capture decision | PKG | ACC | n/s | - |
| 0.33.69 | 2769 | L | implicit projected MOVE capture copy-read a field without zeroing it | UAF | SAN | DS | T1- |
| 0.33.68 | 2864 | L | reactor busy-spun on an unread signalfd with no waiter | CARRIER | HANG | DS | T9 |
| 0.33.42 | 2939 | - | named scalar-const match arms: shadowing, val rejection, Uint coercion | OTHER | n/s | n/s | - |
| 0.33.33 | 3035 | L | recursive value-type validation skipped on the package-consumer path | CREC | ICE | n/s | T7 |
| 0.33.33 | 3053 | L | string_arc type walkers had no cycle guard | CREC | ICE | LANE | E |
| 0.33.32 | 3084 | - | await_signal returned a fabricated Interrupt on misuse | OTHER | WRONG | n/s | T9 |
| 0.33.32 | 3113 | - | parked VT resumed on a second carrier before its context was saved | RACE | n/s | n/s | T5 |
| 0.33.32 | 3121 | - | blocking pool drained after reactor/executor teardown | UAF | n/s | n/s | T5 |
| 0.33.32 | 3131 | - | reactor resume paths not single-claim (event and timer both claim) | RACE | n/s | n/s | T5 |
| 0.33.32 | 3141 | - | park/unpark lost wake | SCHED | HANG | n/s | T5 |
| 0.33.32 | 3145 | - | stale park token from a duplicate resumer | SCHED | WRONG | n/s | T5 |
| 0.33.32 | 3154 | - | conc.sleep consumed a late timer wake from an earlier park | SCHED | WRONG | DS | T9 |
| 0.33.32 | 3160 | L | cancel did not re-enqueue a started, fiber-parked VT | SCHED | HANG | n/s | T9 |
| 0.33.32 | 3169 | - | blocking-pool atexit join unbounded; stuck syscall hung process exit | SCHED | HANG | n/s | T9 |
| 0.33.32 | 3182 | - | blocking job completing at its deadline: double free / spurious unpark | DF | n/s | n/s | T5 |
| 0.33.24 | 3283 | - | throw of an inline ctor with a nested qualified ctor across packages: ICE | ICE | ICE | DS | T2 |
| 0.33.23 | 3324 | - | throw mod.Type(...) and throw e (bare local) rejected | REJECT | REJ | DS | T2 |
| 0.33.23 | 3341 | - | statement-form catch-all try in a nothrow lambda kept the throw effect | REJECT | REJ | DS | T2 |
| 0.33.23 | 3359 | - | expression-match arm with trailing value plus return: ICE | ICE | ICE | DS | T4 |
| 0.33.23 | 3386 | L | stored lambda called as a match-arm result typed Unknown | REJECT | REJ | n/s | T2 |
| 0.33.19 | 3517 | L | field projection off a struct temporary leaked the other owned fields | LEAK | LEAK | DS | T1+ |
| 0.33.16 | 3623 | - | scratch .ll paths collided for dotted -o in parallel builds | OTHER | LINK | DS | - |
| 0.33.14 | 3673 | C | interface + inherent same-name overload lost on the consumer side | PKG | REJ | DS | T2 |
| 0.33.7 | 3877 | L | by-value call arguments accepted a bare non-Copy owner | ACCEPT | ACC | n/s | T1- |
| 0.33.6 | 4111 | L | bare Arc capture passed by value: env slot not zeroed, double drop | DF | SAN | DS | T1- |
| 0.33.5 | 4301 | L | hidden-lambda capture ids collided with match-arm binder ids | ICE | ICE | DS | T2 |
| 0.33.4 | 4446 | L | match-arm binder not visible to a lambda in the arm body | REJECT | REJ | DS | T2 |
| 0.33.3 | 4575 | - | VirtualThread<T> failed to compile for a move-only T | REJECT | REJ | DS | T9 |
| 0.33.1 | 4820 | L | R1: VT dropped while its callback runs; write into freed result buffer | UAF | SAN | DS | T9 |
| 0.33.1 | 4823 | L | R2: drop of a submit-error VT double-freed the result buffer | DF | SAN | AUD | T9 |
| 0.33.1 | 4826 | L | R3: drop of a completed unjoined VirtualThread<String> leaked the result | LEAK | LEAK | AUD | T9 |
| 0.33.1 | 4829 | L | R4: cancel then join returning CANCELLED leaked the published value | LEAK | LEAK | AUD | T9 |
| 0.33.1 | 4832 | L | R5: same leak through join_timeout | LEAK | LEAK | AUD | T9 |
| 0.33.1 | 4834 | L | R6: FutureGroup.join_any raw peek double-released a String result | DF | CRASH | AUD | T9 |
| 0.33.1 | 4847 | L | R7: join_any read the uninitialised result of a cancelled future | UNINIT | SAN | AUD | T9 |
| 0.33.1 | 4861 | L | R8: join_any hung forever on a future whose submission failed | SCHED | HANG | AUD | T9 |
| 0.31.107 | 5154 | L | DriftError envelope double-freed across an unmatched typed catch arm | DF | CRASH | DS | T1+ |
| 0.31.106 | 5316 | - | throws E never verified against what the body can throw | ACCEPT | ACC | AUD | T2- |
| 0.31.106 | 5318 | - | narrow throws list dropped from package metadata | PKG | REJ | FEAT | T2 |
| 0.31.106 | 5332 | - | throws Alias (alias of a pub error) rejected | REJECT | REJ | AUD | T2 |
| 0.31.106 | 5408 | - | trait index marked a loaded trait missing: ResolutionError | ICE | ICE | FEAT | T2 |
| 0.31.104 | 5609 | - | --entry elaboration: false "cannot move from a reference" in stdlib generic | REJECT | REJ | DS | T3 |
| 0.31.103 | 5695 | - | typed catch through a pub type alias lost the field schema | REJECT | REJ | DS | T2 |
| 0.31.102 | 5852 | - | cross-package method via pub interface impl: missing trait metadata | PKG | ICE | DS | T2 |
| 0.31.101 | 6021 | - | &"literal" plus a later callbackN lambda: bogus moved __tmp_borrow | REJECT | REJ | DS | T2 |
| 0.31.100 | 6163 | - | &e.field on a typed catch binder rejected | REJECT | REJ | DS | T2 |
| 0.31.98 | 6367 | - | Arc<Interface>.get().method() SIGSEGV: thunk used the wrong return ABI | MISCOMPILE | CRASH | DS | T2 |
| 0.31.97 | 6563 | - | synthesized const_share: two variant arms sharing a binder name, SSA crash | ICE | ICE | DS | T2 |
| 0.31.96 | 6683 | - | Void nothrow callback lambda crashed throw_checks (KeyError) | ICE | ICE | DS | T2 |
| 0.31.95 | 6792 | - | package-consumer Arc::as_interface: helper body not emitted, link error | PKG | LINK | DS | T3 |
| 0.31.94 | 6891 | - | Array get/pop staging slots scope-dropped: double free | DF | SAN | LANE | E |
| 0.31.92 | 7097 | - | drift_env_get / drift_env_has leaked a heap key String | LEAK | LEAK | AUD | T8 |
| 0.31.91 | 7162 | L | __borrow_tmp for an rvalue receiver not registered: String leaked | LEAK | LEAK | LANE | E |
| n/s | 7175 | - | drift_io_open did not release its by-value path String | LEAK | LEAK | LANE | E |
| 0.31.90 | 7255 | L | & of a field through a &T-returning call copied the field | MISCOMPILE | WRONG | FEAT | T2 |
| 0.31.89 | 7358 | - | FAST-I/O direct resume left a stale park_token; next sleep instant | SCHED | WRONG | DS | T9 |
| 0.31.88 | 7456 | L | arc.get().field.method() rejected as a copy | REJECT | REJ | DS | T2 |
| 0.31.88 | 7532 | - | by-value self method moved a field out of borrowed storage | BORROW | ACC | REV | T1- |
| 0.31.87 | 7598 | L | &call().field on a non-Copy field rejected as a copy | REJECT | REJ | DS | T2 |
| 0.31.86 | 7712 | R | timed I/O wait double-registered its wake timer | SCHED | WRONG | DS | T9 |
| 0.31.84 | 7904 | - | fat-Arc construction emitted a call without !dbg; verifier rejected | ICE | ICE | LANE | E |
| 0.31.83 | 7955 | R | conc.sleep double-registered its wake timer | SCHED | WRONG | DS | T9 |
| 0.31.82 | 8065 | - | source-mode link omitted -lz: undefined deflate/inflate | ICE | LINK | LANE | E |
| 0.31.81 | 8128 | L | mem.replace rejected a named &mut T argument | REJECT | REJ | DS | T2 |
| 0.31.80 | 8259 | L | Byte / Float comparisons not inferred as Bool | REJECT | REJ | DS | T2 |
| 0.31.76 | 8643 | L | variant ctor accepted &String for a String payload with no retain | DF | CRASH | DS | T1+ |
| 0.31.76 | 8652 | L | field assignment of &String into a String field crashed LLVM lowering | ICE | ICE | DS | T1+ |
| 0.31.75 | 8722 | - | return s_ref from a -> String function: internal diagnostic | ICE | ICE | DS | T1+ |
| 0.31.74 | 8772 | - | method chain on a &T-returning rvalue rejected | REJECT | REJ | DS | T2 |
| 0.31.73 | 8815 | - | cross-module callback wrap pointed the vtable at the FnResult wrapper | MISCOMPILE | CRASH | DS | T2 |
| 0.31.72 | 8861 | - | callbackN(other_mod.fn) on a nothrow function rejected as throwing | REJECT | REJ | DS | T2 |
| 0.31.70 | 8951 | - | missing move surfaced as an internal MIR validation failure | ICE | ICE | DS | T1- |
| 0.31.69 | 9035 | - | copy of a &T subject typed &T: invalid LLVM IR | ICE | ICE | DS | T1+ |
| 0.31.67 | 9128 | - | stdlib Result error carriers not pub error; auto-try rejected | REJECT | REJ | DS | - |
| 0.31.63 | 9545 | L | private error fields not projected through the synthesized Diagnostic | MISCOMPILE | n/s | n/s | T2 |
| 0.31.63 | 9573 | - | variant-tag error field double-quoted in params JSON | MISCOMPILE | WRONG | n/s | - |
| 0.31.63 | 9652 | - | cross-package Diagnostic impl: no matching to_json_text | PKG | REJ | n/s | T2 |
| 0.31.50 | 10059 | - | outer ^-capture frame missing from e.context | MISCOMPILE | WRONG | REV | - |
| 0.31.45 | 10579 | L | borrowed-variant match rebuilding the ctor: payload loaded with wrong type | ICE | LINK | FEAT | T2 |
| 0.31.44 | 10668 | L | NameError in _resolve_struct_field_type | ICE | ICE | FEAT | T2 |
| 0.31.41 | 10833 | L | borrowed-aggregate escape through a method-call auto-borrow accepted | BORROW | ACC | FEAT | T1- |
| 0.31.40 | 10926 | L | generic Callback fallback flipped a lambda from nothrow to throws | REJECT | REJ | LANE | E |
| 0.31.39 | 11007 | L | catch-arm binder treated as an outer capture in a lambda | REJECT | REJ | DS | T2 |
| 0.31.38 | 11080 | L | auto-try state leaked into a lambda body | REJECT | REJ | DS | T2 |
| 0.31.37 | 11157 | - | DMIR registry collision assertion fired while decoding templates | ICE | ICE | LANE | E |
| 0.31.35 | 11274 | - | match &mut r scrutinee loan never dropped; later use rejected | REJECT | REJ | DS | T2 |
| 0.31.35 | 11280 | - | Optional<&mut T> escape of a &mut match-arm binder accepted | BORROW | ACC | AUD | T1- |
| 0.31.34 | 11494 | - | primitive payload binder under match &v rejected in arithmetic | REJECT | REJ | n/s | T2 |
| 0.31.33 | 11620 | - | field write through a shared & match binder: "(checker bug)" at MIR | ICE | ICE | DS | T1- |
| 0.31.33 | 11645 | - | match on a Ref<Variant>-typed value rejected | REJECT | REJ | DS | T2 |
| 0.31.32 | 11705 | - | internal __match_binder names leaked into diagnostics | OTHER | DIAG | DS | T4 |
| 0.31.31 | 11790 | - | type names rendered wrongly in diagnostics | OTHER | DIAG | DS | - |
| 0.31.30 | 11892 | L | lambda re-typed without an expected type: Unknown-receiver cascade | OTHER | DIAG | DS | T2- |
| 0.31.18 | 11989 | L | ownership ledger stale after drop_flags inserted instructions: SSA ICE | ICE | ICE | DS | T1+ |
| 0.31.17 | 12134 | - | bare lambda in a Callback-typed field/let/return aborted codegen | ICE | ICE | n/s | T2 |
| 0.31.15 | 12351 | L | mem.replace returned a dangling old value for refcounted types | UAF | SAN | AUD | T1+ |
| 0.31.10 | 12541 | - | prelude trait impl keys differ raw vs package: copy_status diverged | PKG | n/s | n/s | T3 |
| 0.31.11 | 12556 | L | needs_drop short-circuited to False for Copy types that have a drop | LEAK | LEAK | FEAT | T3 |
| 0.31.12 | 12601 | - | partial-move match skipped cleanup of a Copy-classified String field | LEAK | LEAK | LANE | E |
| 0.31.8 | 12754 | L | path-insensitive moved-locals skipped the drop of a conditionally moved local | LEAK | LEAK | LANE | E |
| 0.31.6 | 12941 | - | Arc intrinsic inside a move-captured lambda: MIR contract failure | ICE | ICE | DS | T2 |
| 0.31.0 | 13655 | - | match Optional<String> double drop on the packaged-stdlib path | DF | CRASH | DS | T3 |

## Appendix B: root `history.md`, 0.33.27 to 0.33.64, classified

Same columns; *line* is the line in the root `history.md`. These 27 rows are not in the section 4 totals unless a
sentence says so. Entries about `drift deploy`, `drift trust` and `drift author` are left out.
The one row marked `E` (0.33.30, line 389, labelled) was caught by the strict e2e runner on the fixture written for
the feature in the same entry (`E/for_in_byvalue_constshare_local`), which passed through the CLI `--entry` path and
failed through the test-helper pipeline; T3's CLI-against-test-helper comparison generalises it.

| ver | line | lbl | defect | class | seen as | found by | first catch |
|---|---|---|---|---|---|---|---|
| 0.33.64 | 1 | C | zero-value abort for an i32 field when tombstoning a droppable struct | ICE | ICE | DS | T2 |
| 0.33.63 | 43 | C | indexing a closure-captured array used the empty capture local | UNINIT | CRASH | DS | T2 |
| 0.33.62 | 75 | C | generic destructor in an interface-dispatched impl not emitted in package mode | PKG | LINK | DS | T3 |
| 0.33.58 | 206 | C | arr[i].s.f + "" freed the live array element's String buffer | DF | CRASH | DS | T1+ |
| 0.33.55 | 270 | L | passing assert with a heap-built message leaked the message | LEAK | LEAK | DS | T1+ |
| 0.33.46 | 279 | C | arr.push(throwing_call()) of a heap String double-freed | DF | CRASH | DS | T1+ |
| 0.33.46 | 284 | C | array literal with can-throw call elements double-freed | DF | n/s | AUD | T1+ |
| 0.33.45 | 291 | C | user variable named t1/t2 collided with a compiler temp | ICE | ICE | DS | T2 |
| 0.33.45 | 299 | - | block-label prefix __bb_ collidable with a user local (latent) | ICE | n/s | AUD | T2 |
| 0.33.44 | 304 | - | borrow through an explicit deref place typed Unknown | REJECT | REJ | AUD | T2 |
| 0.33.43 | 313 | L | &arr[i] local typed Unknown; second concat rejected | REJECT | REJ | n/s | T2 |
| 0.33.39 | 321 | C | match arm ending in move local dropped the value before the move | UNINIT | WRONG | DS | T1+ |
| 0.33.38 | 329 | C | discarded Array.pop()/remove()/swap_remove() result skipped the mutation | MISCOMPILE | WRONG | DS | T2 |
| 0.33.37 | 337 | L | &local nested in a cast double-dropped the Destructible local | DF | CRASH | DS | T1+ |
| 0.33.37 | 342 | L | Int32/Uint32 comparison raised NotImplementedError | ICE | ICE | n/s | T2 |
| 0.33.36 | 349 | L | match-arm binding unknown inside nested try / block / assert | REJECT | REJ | n/s | T2 |
| 0.33.36 | 352 | - | catch binder shadowing a match-arm binder renamed toward the wrong one | REJECT | REJ | AUD | T2 |
| 0.33.35 | 357 | L | typed-catch Error view accepted as a native ctor payload: double release | ACCEPT | CRASH | DS | T1- |
| 0.33.35 | 362 | L | variant field of generic struct type lowered to Pair<Unknown, Unknown> | OTHER | n/s | FEAT | T10 |
| 0.33.35 | 363 | L | type argument of a qualified generic resolved in the generic's module | OTHER | n/s | FEAT | T10 |
| 0.33.35 | 364 | L | bare local nominal name hijacked by a same-named re-export alias | REJECT | REJ | FEAT | T2 |
| 0.33.31 | 372 | L | implicit const_share callsite-id collision called the wrong monomorph | MISCOMPILE | ICE | n/s | T2 |
| 0.33.31 | 377 | - | incomplete has-any-call scan could lose a monomorphization (latent) | OTHER | n/s | AUD | T10 |
| 0.33.30 | 385 | - | for over a bound by-value Iterable local rejected | REJECT | REJ | FEAT | T2 |
| 0.33.30 | 389 | L | ConstShare synthesis ran in the CLI but not in the test-helper pipeline | OTHER | n/s | LANE | E |
| 0.33.29 | 393 | L | for-in over a by-value variant Iterable passed the alloca pointer | ICE | ICE | FEAT | T2 |
| 0.33.29 | 402 | L | reusing a for-in variable name across sibling loops: SSA ICE | ICE | ICE | FEAT | T2 |
