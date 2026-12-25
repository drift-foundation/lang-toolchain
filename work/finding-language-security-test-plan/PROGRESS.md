# Progress: security test plan (Job 00B)

State: third revision of `PLAN.md`, awaiting review. Two reviews requested changes: of the first revision
(checkpoint `1447ca39`, five findings) and of the second (checkpoint `6d8de684`, three findings and three smaller
corrections). Every finding was checked against the tree, found correct, and is answered in the two "Review
response" sections below. Source commit `860e6b9e` (driftc 0.40.0, ABI 23). Only this folder changed: `PLAN.md`
and `PROGRESS.md`. No code, no tests, no version bump.

## What was done

1. Read `FINDING.md` and `JOB.md`, the lane definitions (`justfile`, `run-all-tests.sh`, `tools/baton/verify.sh`,
   `tools/emit_test_plan.py`, `pytest.ini`), the ownership-matrix generator, the corpus gate document and the open
   safety findings under `work/`.
2. Measured current coverage on the source commit (commands below).
3. Classified `doc/history.md` lines 1 to 13760 (0.40.0 back to 0.31.0) and the root `history.md` lines 1 to 464.
4. Ran five small probes for behaviour the plan needed to state (integer semantics, stack, size overflow).
5. Wrote the plan: classes and coverage, history evidence, test types with cost and lane, ordered Jobs.
6. After the first review: re-read every cited source location, recounted the fixtures, re-assigned 14 "first
   catch" rows, ran one more probe (P6) and one timing measurement (M1), and rewrote sections 1 to 9 of the plan.
7. After the second review: read the three e2e runners, the runtime's stall hooks and blocking-pool jobs and the
   history text of every row assigned to the build-mode differential; re-assigned 10 more rows; rewrote the
   build-mode, scheduler-soak and carrier-watchdog sections; repeated M1 with the right entry point.

## Review response (third revision)

The review of checkpoint `6d8de684` is correct on all three findings and on the three smaller corrections; nothing
is disputed.

1. *The two 0.33.33 rows are different tests.* Confirmed: `lang/driftc/driftc.py:12364-12375` rejects a cyclic value
   type before stage 2, so no source sweep reaches the stage-2 walkers; the regression survives as
   `lang/tests/stage2/test_drop_classifier_recursive_type_guard.py` (the name in the history,
   `test_string_arc_recursive_type_guard.py`, is gone, which is why I had written "no longer in the tree"). Row 3053
   is now credited to that test, it is listed in the coverage of class 10, and T7(c) proposes the same direct test
   for every type-graph walker as a second net.
2. *Package tests against the two labelled failures.* Confirmed: `pkg_consumer_runner.py` packages the standard
   library, compiles the fixture as a consumer and never emits it; it passes `alloc_track_enabled=False`, adds no
   allocator wrappers and reads no statistics. Row 2680 (0.33.70) is now credited to
   `lang/tests/packages/test_package_emit_projected_capture_rejected.py`, with the reason a same-verdict comparison
   is wrong for emission. Row 12556 (0.31.11) stays with T3, and T3 now contains the work that makes it true: the
   port of allocation tracking into the package runner and its run cost. The archive statements are qualified by
   runner in the summary and in sections 2 and 3.1.
3. *Scheduler workload and pass conditions.* Confirmed: the stall hooks reach the directory walk and the four
   pooled file operations only; name resolution has none. T6 is scoped to those 5 operations today and 12 after
   one new hook and two harnesses, with a pass condition that requires proof of the stall and of progress, and it
   says the watchdog is in the debug archive. T5's workload is split into 4 compile-error fixtures (not repeated),
   6 fixed executor configurations (repeated as configured), and 126 default-executor fixtures, for which a
   four-carrier run needs a new control and a triage. Estimates are recalculated on 132 binaries.

Smaller corrections: 14 driver files build and run a sanitized program and one builds only (was "15 run"); the
gate duration range is now 60 to 77 s; the statement that no other test was run is replaced by an exact list
(section "Verification"), and the handoff ledger uses the same list.

Found by me while checking finding 2, not raised by the review: eight more rows assigned to the build-mode
differential need a *user* package boundary (a producer package and a consumer), which that test type never
creates. I read the history text of all 15 rows. Rows 2312, 2324, 3283, 3673, 5318, 5408, 5852 and 9652 moved to
T2, whose package-split rewrite is the only proposed test that creates such a boundary; six rows stay with T3
(491, 5609, 6792, 12541, 12556, 13655). The headline changed with it: three types lead (T2 68, T1 40, T9 19),
T3 has 6 rows, and the package-split Job moved ahead of the typed rewrites in section 6.

Rows whose "first catch" changed in the third revision, by line in `doc/history.md`: 3053 (T7 to existing test);
2680 (T3 to none, hand-written regression named); 2312, 2324, 3283, 3673, 5318, 5408, 5852, 9652 (T3 to T2).
Appendix B is unchanged.

One correction to my own second-revision notes: M1 said a third fixture "is not a single-file program". That was
wrong. Its module is `m`, and I had compiled it with `--entry main::main`; the failure was "missing entry point".
With `--entry m::main` it compiles and runs (see M1).

## Review response (second revision, kept for the record)

The review is correct on all five findings; nothing is disputed. I checked each claim in the tree before changing
the plan.

1. *Sanitizer coverage and matrix runs.* Confirmed: 15 files under `lang/tests/driver` pass
   `--sanitize=address,undefined`; 21 driver files gate on `shutil.which("valgrind")`; `runtime_archive_variant`
   returns `alloc_track` before any sanitizer archive. Plan sections 1, 2, 3 (classes 3 and 19), 3.1 and 5.5
   corrected; section 5.1 now lists four passes and which archive each one links. While checking this I found
   that ASAN does not instrument Drift-generated code at all (probe P6); that is new in sections 1, 3.1, 7 and is
   Job 5.
2. *FFI contract.* Confirmed against the specification sections 17.5.1, 17.5.2 and 21.7 and
   `lang/driftc/type_resolver.py`. Section 5.8 is rewritten into supported calls, `std.ffi` wrappers, rejection
   tests, feature dependencies (not budgeted), errno (user FFI against runtime error mapping) and compiler-to-runtime
   helpers. The Job is split in two (17, 18) and no longer contains callbacks or structs by value.
3. *Scheduler regressions and counts.* Confirmed: the targeted timing tests exist; the prefixes give 136 distinct
   fixtures (I had summed overlapping globs to 211); 264 fixtures expect a compile failure (271 carry the key, 7
   with an empty list and exit 0); 9 names match the bounds substrings (I had 11). Class 12 is now "partly";
   class 11 lists the FIFO, regular-file and directory tests; `Send`/`Sync` are stated as defined and unenforced
   (my sentence "the language has no thread-safety trait" was wrong). T5 is recalculated with 136 fixtures and
   builds on the four existing `DRIFT_TEST_*` hooks.
4. *First-catch assignments.* 13 rows of Appendix A and 1 of Appendix B changed (list below). Section 4.4 names the
   lane and cases for each of the 10 rows an existing lane caught, the regression for each of the 3 labelled rows
   that had a dash, and the regression family for the 9 rows no proposed type catches. Three oracles were extended
   instead of moving the row: T3 reads artifact metadata in every build mode (0.36.0), T9 has an idle-CPU invariant
   (0.33.68 and the 0.37.0 FIFO spin), T2 gained breaking rewrites (T2-). Totals in sections 1, 4.4, 5 and 6 follow
   the new table: T2 60, T1 40, T9 19, T3 15.
5. *Large frames and run estimates.* Large frames have their own Job (11) with an explicit expected outcome
   (section 5.6). Every test type now has a run estimate or a bounded budget with its assumptions (section 5 and
   the table in 5.12). T7's compiler-depth cases are budgeted per compile. T4 states the two driver invocations
   that make the phase boundary; the `--test-build-only` claim is withdrawn.

Rows whose "first catch" changed, by history line. `doc/history.md`: 107 and 108 (T1+ to T1-: the fix is a
rejection); 272 (T6 to T9: a reactor spin, seen by the idle-CPU invariant, not by a carrier watchdog); 710 (T4 to
T2-: two independent faults, one was suppressed); 1285 (none to T2-); 2769 and 4111 (T1+ to T1-: the fix rejects
the capture form or requires an explicit `move`); 3035 (T3 to T7) and 3053 (existing lane to T7): recursive type
shapes on the package path; 5316 (none to T2-: an undeclared throw must be rejected); 9545 (none to T2: visibility
toggle); 10668 (T4 to T2: needs a well-typed generic method, not a syntax mutation); 11892 (none to T2-). Root
`history.md`: 357 (T1+ to T1-: the fix rejects the payload).

One thing I could not resolve: the history names `test_compiler_provenance_survives_link` as the test that caught
the 0.31.84 defect; no test of that name exists on the source commit (`grep`). The plan says so in the table.

## How the history was classified

- Five read-only helper agents each read one contiguous range in full (lines 1-2020, 2021-5153, 5154-9193,
  9194-13760 of `doc/history.md`, and the root `history.md` 1-464) and returned one row per defect: version, line,
  label, class, how it showed, who found it, trigger shape, regression path. They changed nothing and ran nothing.
- I merged the rows into one table (176 + 27), normalised the class and "seen as" codes, and computed every total in
  `PLAN.md` section 4 from that table with a script, not by hand. The script with the table is attached to the
  handoff as `history-classification.py` (`python3 history-classification.py stats`); after the rewrite I also
  recounted the two appendix tables from the final `PLAN.md` text and got the same totals.
- I checked ten rows against the text myself (lines 5, 928, 1620, 2864, 3113, 4823, 7712, 8643, 11280, 12351); all
  ten agreed with the table. The other rows rest on the helpers' reading.
- The "first catch" column is my judgement (Inferred), assigned per row from the trigger shape and the symptom.
- Choices a reviewer may want to change: unlabelled defect fixes are included (92 of 176 rows carry no
  LANGUAGE_BUG / CORE_BUG / RUNTIME_BUG label); defects introduced and fixed inside one entry are left out;
  diagnostics-text defects are class OTHER; the eight 0.33.1 `VirtualThread` rows count R2 to R8 as found by audit.

## Measurement commands

Run from the repository root. `E=lang/tests/codegen/e2e`.

| Fact in PLAN.md | Command |
|---|---|
| e2e directories / `expected.json` | `find $E -mindepth 1 -maxdepth 1 -type d \| wc -l`; `ls $E/*/expected.json \| wc -l` |
| exit-code spread, `diagnostics` (271 with the key, 264 non-empty with exit 1), `skip_memcheck`, `alloc_track_leak`, `c_sources` | a Python loop over `$E/*/expected.json` counting the keys and values |
| `om_*`, `pkgb_*` | `ls -d $E/om_* \| wc -l`; `ls -d $E/pkgb_* \| wc -l` |
| test files and tests per directory | `find lang/tests/<dir> -name 'test_*.py' \| wc -l`; `grep -rhE '^\s*def test_' ... \| wc -l` |
| concurrency fixtures (136) | `ls $E \| grep -cE '^(conc\|vt_\|condvar\|lockfree\|chan\|std_sync)'`, one regular expression so a name is counted once |
| stress (14 in the corpus, 5 within those prefixes), ffi, unsafe, rejected fixture names; bounds names (9) | `ls $E \| grep -c <pattern>`; `ls $E \| grep -cE 'oob\|bounds\|index_error'` |
| driver files using sanitizers (15) and Valgrind (30 mention it, 21 gate on it) | `grep -rlE 'address,undefined' lang/tests/driver \| wc -l`; `grep -rlE 'valgrind' ...`; `grep -rlE 'shutil\.which\(.valgrind.\)' ...` |
| runtime archive order, alloc-track selection | read `lang/language_runtime/__init__.py:86-109, 225-239`, `$E/runner.py:280-320, 856-870`, `lang/driftc/driftc.py:14540-14563` |
| `om_*` fixtures carry no alloc-track key | `grep -l alloc_track $E/om_*/expected.json \| wc -l` (0) |
| FFI contract | read `doc/design/drift-lang-spec.md:3823-3852, 4474-4484`, `lang/driftc/type_resolver.py:287-324, 359-375`; `grep -n errno stdlib/std/ffi/ffi.drift` (no hit) |
| no stack probing | `grep -rnE 'probe-stack\|stack-probe\|fstack-clash' lang/codegen lang/driftc lang/language_runtime justfile` (no hit); `grep -c probe-stack` on the IR of P6 (0) |
| e2e runner parallelism | read `$E/runner.py:1132-1150`; `lscpu` (16 cores, 2 threads each) |
| tests in directories no recipe runs (280) | `grep -rhE '^\s*def test_' <dir> \| wc -l` for each of the five directories |
| no fuzzing, TSAN, MSan | `grep -rIlE 'hypothesis\|atheris\|libfuzzer\|csmith'`; `grep -rInE 'fsanitize=thread\|helgrind\|--tool=drd\|fsanitize=memory' lang tools justfile` |
| ASAN leak detection | `grep -rnE 'detect_leaks' lang tools justfile` |
| recipes nobody calls | `grep -rnE 'test-memcheck\|lang-memcheck-stdlib-pkg\|ownership-matrix-(asan\|memcheck)\|ext-consumer-test-nightly\|lang-codegen-test-pex'` outside `work/` and the history files |
| test directories in no recipe | `grep -nE 'lang/tests/(checker\|modules\|tools\|runtime)' justfile tools/emit_test_plan.py`; `grep -rnE 'tests/checker\|driftc/checker/tests\|driftc/core/tests'` |
| stack allocation, no signal handler | `grep -nE 'mprotect\|PROT_NONE\|262144\|8388608' lang/language_runtime/posix/thread_runtime.c`; `grep -rnE 'sigaltstack\|SA_ONSTACK' lang/language_runtime` |
| integer codegen | `grep -nE '"(add\|sub\|mul\|sdiv\|udiv\|srem\|urem\|shl\|lshr)"' lang/codegen/llvm/llvm_codegen.py`; `grep -nE 'with\.overflow\|nsw\|nuw'` (no hit) |
| no LLVM verify in the driver | `grep -rnE '\.verify\(\)\|parse_assembly' lang/driftc lang/codegen tools` |
| spec silent on division by zero and shifts | `grep -nE 'division by zero\|divide by zero\|div.*zero' doc/design/drift-lang-spec.md`; `grep -niE 'shift (count\|amount)'` (no hit) |
| compile time | five timed `driftc` compiles that succeeded: 36.1 s and 31.3 s (probes), 26.6 s, 26.6 s and 29.4 s (three concurrency fixtures). Compiles that ended in a diagnostic: 6.2 s and 10.0 s (`E/lockfree_atomic_ref_store_type_mismatch`, `E/lockfree_atomic_ref_store_uint_rejected`, with `--emit-ir`); 14.4 s and 18.2 s when the failure was the entry-point check |
| concurrency fixtures by kind (4 compile-error, 6 with their own executor, 126 on the default executor; 59 with a `stdout` expectation) | a Python loop over the 136 fixture directories: non-empty `diagnostics` in `expected.json`; `max_threads(`, `min_threads(`, `set_default_executor`, `executor_policy_builder` or `build_executor` in the `.drift` sources |
| no environment control for carriers; which operations the stall hooks reach | `grep -rnoE 'getenv\("[A-Z_0-9]+"\)' lang/language_runtime`; read `lang/language_runtime/posix/fs_runtime.c:227-237, 346, 517-539, 680-686, 751` and `posix/thread_runtime.c:4619-4638`; `grep -nE 'static void [a-z_0-9]+\(DriftBlockingJob \*' lang/language_runtime/posix/*.c` |
| allocation tracking and Valgrind by runner | `grep -c` for `alloc_track`, `DRIFT_MEMCHECK`, `valgrind` in `$E/runner.py`, `$E/pkg_consumer_runner.py`, `$E/__ownership_matrix__/pkgb_runner.py`, `$E/pex_e2e_runner.py`; read `pkg_consumer_runner.py:177-208, 324-338, 403-410, 441-459, 502-557` |
| fixtures with more than one module (68, 49 of them run a binary) | a Python loop collecting the `module` declarations of every `.drift` file per fixture |
| package tests | `ls lang/tests/packages/test_*.py \| wc -l` (44); `grep -rhE '^\s*def test_' lang/tests/packages \| wc -l` (471); `grep -c 'def test_' lang/tests/driver/test_external_consumer.py` (27) |

Two read-only survey agents collected file paths for the runtime side and the compiler side; every count and line
reference that `PLAN.md` states as Observed or Confirmed was re-checked with the commands above or by reading the
cited lines. Three survey claims did not survive the re-check and were corrected in the plan: the number of
`ffi*` fixtures (8, not 16), files that set `max_threads` above 1 (4), and which runtime files abort silently on
allocation failure (only the String allocator is cited now).

## Probes

Built under `$TMPDIR/probes`, nothing in the checkout. Runtime archives came from the gate's
`just RUNTIME_LIBS_PYTHON=/opt/drift-venv/bin/python3 runtime-libs`. Command for each:

```sh
export DRIFT_TMP_ROOT="$TMPDIR/drift-tmp" PYTHONPATH=.
/opt/drift-venv/bin/python3 -m lang.driftc.driftc --dev --stdlib-root stdlib P.drift --entry main::main -o "$TMPDIR/probes/bin/P"
timeout 60 "$TMPDIR/probes/bin/P"; echo "rc=$?"
```

All five compiled with exit 0. Normal build, `-O2` (the driver's default link line).

| Probe | Run result |
|---|---|
| P1 division by zero | rc=10, empty stderr |
| P2 `Int` overflow | rc=7, empty stderr |
| P3 shift by 70 | rc=42, empty stderr |
| P4 deep recursion | rc=139 (SIGSEGV), empty stderr |
| P5 `repeat` size overflow | rc=134 (SIGABRT), empty stderr |

P1:

```drift
module main;

fn zero(n: Int) nothrow -> Int { if n > 1000 { return 1; } return 0; }

pub fn main() nothrow -> Int {
	val a = 10;
	val b = zero(3);
	return a / b;
}
```

P2:

```drift
module main;

fn one(n: Int) nothrow -> Int { if n > 1000 { return 0; } return 1; }

pub fn main() nothrow -> Int {
	val m = 9223372036854775807;
	val s = m + one(3);
	if s < 0 { return 7; }
	return 42;
}
```

P3:

```drift
module main;

fn amount(n: Int) nothrow -> Uint64 { if n > 1000 { return 1u64; } return 70u64; }

pub fn main() nothrow -> Int {
	var one: Uint64 = 1u64;
	var r: Uint64 = one << amount(3);
	if r == 0u64 { return 40; }
	if r == 64u64 { return 41; }
	return 42;
}
```

P4:

```drift
module main;

fn rec(n: Int, acc: &mut Int) nothrow -> Int {
	if n == 0 { return 0; }
	var local = n;
	val r = rec(n - 1, local);
	*acc = *acc + local;
	return r + 1;
}

pub fn main() nothrow -> Int {
	var acc = 0;
	val d = rec(50000000, acc);
	if d == 50000000 { return 42; }
	return 1;
}
```

P5:

```drift
module main;

import std.text as text;

fn count(n: Int) nothrow -> Int { if n > 1000 { return 1; } return 1152921504606846977; }

pub fn main() nothrow -> Int {
	val r = text.repeat("0123456789abcdef", count(3));
	return r.byte_length();
}
```

P6 (second revision; ASAN instrumentation of generated code). Built from an export of the base commit under
`$TMPDIR` so nothing is written into the checkout:

```drift
module main;

fn fill(n: Int) nothrow -> Int {
	var xs: Array<Int> = [];
	var i = 0;
	while i < n { xs.push(i); i = i + 1; }
	var s = 0;
	i = 0;
	while i < n { s = s + xs[i]; i = i + 1; }
	return s;
}

pub fn main() nothrow -> Int {
	if fill(10) == 45 { return 42; }
	return 1;
}
```

```sh
/opt/drift-venv/bin/python3 -m lang.driftc.driftc --dev --stdlib-root stdlib p6_asan_ir.drift --entry main::main --sanitize=address --emit-ir "$TMPDIR/probes/bin/p6.ll" -o "$TMPDIR/probes/bin/p6"
grep -c '^define' p6.ll; grep -c sanitize_address p6.ll; grep -c probe-stack p6.ll
clang -fsanitize=address -O2 -x ir -c p6.ll -o p6.o; nm p6.o | grep -i asan
```

Results: compile rc=0, run rc=42. `p6.ll` is 7.4 MB with 1490 `define`s; `sanitize_address` occurs once, as the
`no_sanitize_address` on the build-info global; `probe-stack` occurs 0 times. `p6.o` references only
`__asan_init`, `__asan_register_elf_globals`, `__asan_unregister_elf_globals`, `__asan_version_mismatch_check_v8`
and the module constructor and destructor: no `__asan_report_*`, `__asan_load*` or `__asan_store*`. `clang -O2 -c`
on that module takes 2.7 s (used as an upper bound in section 5.10). Run twice with this command, same counts
both times. The driver prints its own link line, `clang -fuse-ld=gold -fsanitize=address -g -O2 -x ir p6.ll ...
build/runtime_libs/asan/libdrift_rt_abi23.a`, so the standalone `clang` line above compiles the module the way
the driver does.

M1 (run time of compiled concurrency fixtures, for the T5 estimate). Second revision: `main.drift` of
`E/concurrent_cancel_before_start_race_stress` and `E/conc_sleep_in_spawned_vt` compiled with the probe command
above (26.6 s each), then run three times: 16, 1 and 2 ms; 552, 550 and 550 ms; all rc=0. A third fixture,
`E/concurrent_channel_multi_producer_arc`, failed to compile after 14.4 s; I wrote then that it was not a
single-file program, which was wrong. Third revision: repeated with `--entry main::main` it fails after 18.2 s
with "missing entry point 'main' for code generation" (its module is `m`); with `--entry m::main` it compiles in
29.4 s and runs in 1, 0 and 0 ms with rc=10, which is the exit code its `expected.json` asks for. In the second
revision I also ran the e2e runner once on a single fixture
(`runner.py --summarize concurrent_cancel_before_start_race_stress`, 1 test, 1 successful, 21.68 s) to see how it
selects cases; that is the only e2e runner invocation made for this Job.

Limits of the probes: one build mode, one optimisation level, one run each. P1 and P3 show that the result is not
defined by anything in the tree; they do not show what other optimisation levels produce. P5's explanation in the
plan is Inferred. The debug lane, ASAN and memcheck were not run on them.

These are possible LANGUAGE_BUGs or specification gaps. Per the repository rule I stopped at the repro and report
them (`PLAN.md` section 7); no regression test was added because the Job is plan-only and scoped to this folder.

## Verification

Gate `sh tools/baton/verify.sh`, worker image, 8 pytest workers, run with no extra paths:

| Tree | Result | Duration |
|---|---|---|
| first revision: base `860e6b9e`, before any edit | 57 collected, 57 passed, 0 failed, 0 skipped | 72 s |
| first revision: candidate `1447ca39` | 57 collected, 57 passed, 0 failed, 0 skipped | 77 s |
| second revision: base `860e6b9e`, re-run from a `git archive` export under `$TMPDIR` | 57 collected, 57 passed, 0 failed, 0 skipped | 69 s |
| second revision: candidate `6d8de684` | 57 collected, 57 passed, 0 failed, 0 skipped | 60 s |
| third revision: base `860e6b9e`, re-run from a `git archive` export under `$TMPDIR` | 57 collected, 57 passed, 0 failed, 0 skipped | 65 s |
| third revision: candidate (this folder's two files, final bytes) | 57 collected, 57 passed, 0 failed, 0 skipped | in the ledger |

The base was run again for the second and for the third revision because the earlier logs lived in a temporary
directory that is emptied between attempts. The candidate run of the third revision was made after the last edit
of both files; its log, the exact duration and the SHA-256 of both files are in the JSON ledger attached to the
handoff.

What else was executed, exactly. No pytest test outside the gate's default set was run in any revision. Besides
the gate: direct `driftc` compiles of the six probe programs and of five e2e fixture sources, with runs of the
resulting binaries (sections "Probes" and M1); one `clang -c` on emitted IR (P6); and one invocation of the e2e
runner on a single fixture (M1). None of these is a lane. The lanes a worker may not run (full suite, `just
test`, memcheck, ASAN, UBSAN, `just certify`) were not run; `PLAN.md` section 8 lists the commands whose results
the plan would benefit from.

## Not done, and why

- No timing of `just test-memcheck`, the full package-consumer pass, or the debug-lane corpus: owner lanes.
- `just certify` not run (full corpus compile), so the stale-looking baseline version in section 2 is an
  observation about a file, not a failed gate.
- Run-cost figures in section 5 are estimates from five compile timings, four timings of rejected compiles,
  three fixture run timings and fixture counts, not measured lane runs. Valgrind start-up cost and the
  package-mode compile time are assumptions the owner commands in section 8 can replace.
- The large-frame guard skip (class 8b) is Inferred from the code and from the Job 005 finding text; I did not
  try to reproduce it. A reproduction would be a suspected LANGUAGE_BUG repro and belongs to Job 11.
- P6 was run with ASAN only, on one program. I did not try adding the attribute.
- Which of the 126 default-executor fixtures keep their expectation on four carriers is not known: no control
  exists to run them that way, and adding one is Job 16.
- Whether the whole corpus is clean under `DRIFT_ALLOC_TRACK=1` in source mode was not measured (a corpus pass);
  the command is in `PLAN.md` section 8.
- Whether `drift_console_write` blocks the carrier on a full pipe is Inferred from the `fwrite` call; not run.
- Root `history.md` is classified in Appendix B but kept out of the totals, because the brief names
  `doc/history.md`.
