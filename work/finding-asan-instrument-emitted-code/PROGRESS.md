# Progress: ASAN builds instrument compiler-emitted code (0.41.0)

Implementer-owned. Source commit `9d18454f` (0.40.0, ABI 23). Status: **implemented, ready for review**.
One owner decision is open: an existing IR-shape test fails in the ASAN lane (section 6).

Labels: **Observed** (reproduced here), **Confirmed** (code-path fact), **Inferred**, **Open**.
Environment: worker image, clang 19.1.7, x86-64, 2 CPUs and 4 GiB for the container.

## 1. What changed

- `lang/codegen/llvm/llvm_codegen.py`: `LlvmModuleBuilder.sanitizers` (a token set) and, at the end of
  `LlvmModuleBuilder.render`, one pass that adds the selected sanitizers' function attributes to every `define`
  line of the module. `_SANITIZER_FN_ATTRS` maps `address` to `sanitize_address`; `undefined` has no entry.
  `lower_module_to_llvm` takes `sanitizers` and passes it on.
- `lang/driftc/link_selection.py`: `codegen_sanitizers()` returns the selected token set from the same normalized
  channel (`DRIFT_ASAN` / `DRIFT_UBSAN`, which `--sanitize` overwrites) that the clang flags and the runtime archive
  variant read.
- `lang/driftc/driftc.py`: both lowering call sites (`_emit_codegen` for the CLI, `compile_to_llvm_ir_for_tests` for
  the e2e runners) pass `link_selection.codegen_sanitizers()`. `--sanitize` help text says what each token checks.
- `lang/tests/driver/test_asan_instruments_emitted_code.py`: new, 9 tests.
- `lang/versions.py`: 0.41.0. `doc/history.md`: 0.41.0 entry opened. ABI stays 23.
- No runtime source changed. No existing test changed.

## 2. Design question 1: where the attribute is applied

**One place.** `LlvmModuleBuilder.render` is the only code that produces the module text, so every function
passes through it: lowered functions and thunks (appended to `funcs`), and the helpers `render` itself writes
(`drift_iface_alloc`, `drift_iface_free`, `drift_error_new`, `drift_error_release`, the string-observe guard,
`__drift_abi_check`, the entry wrapper). There are about 30 sites that write a `define` line; none of them knows
about sanitizers. A new emitter cannot forget the attribute, and the regression test asserts that the count of
unmarked functions is zero for a whole program.

The attribute goes right after the parameter list, where the existing emitters already put `inlinehint`,
`alwaysinline` and `noinline cold`; LLVM requires function attributes before `comdat` and `!dbg`. The scan skips
quoted names, which may contain parentheses. A `define` line that does not parse raises an `AssertionError`
instead of leaving a function unmarked.

**Observed.** `--sanitize=address` on a small program: 1491 of 1491 `define` lines carry `sanitize_address`
(0 on the source commit). `clang -fsanitize=address -O2 -S` over that IR references `__asan_report_load*` 5534
times and `__asan_report_store*` 2677 times; with the attribute stripped from the same IR it references none.

**Which functions stay unsanitized: none.**

- **Confirmed.** The compiler emits no naked function, no trampoline and no context-switch code. Those are in the
  runtime: `lang/language_runtime/posix/drift_context.S` is assembly, which ASAN never instruments, and
  `thread_runtime.c` is compiled by clang with `-fsanitize=address` in the `asan` archive, as before this change.
- **Confirmed.** `__drift_abi_check` runs as a module constructor. ASAN initializes before module constructors;
  every ASAN binary built here ran it instrumented.
- **Confirmed.** The build-info constant keeps `no_sanitize_address`. It is a global attribute, part of the
  `.drift_build_info` section contract, and is untouched. `test_build_info_survives_asan_link` still passes
  (section 7).
- **Inferred.** Marking all functions the same way also keeps optimization unchanged in kind: LLVM does not inline
  across functions whose sanitizer attributes differ, so a partial marking would change inlining as well as
  coverage.

**UBSAN needs nothing in the compiler, and the clang flag does nothing for compiled Drift code.**

- **Confirmed.** LLVM IR has no function attribute for UBSAN and no IR pass that adds its checks. Clang's C front
  end emits them while it compiles C.
- **Observed.** `clang -fsanitize=undefined -fno-sanitize-recover=undefined -O2 -S -x ir` over the emitted IR of a
  program gives an object with 0 references to `__ubsan_*`.
- So `--sanitize=undefined` checks the C runtime only, as before. Checking compiled Drift code for undefined
  behaviour would mean the compiler emitting its own checks; that is a language decision and not part of this Job.
  The new test pins that `undefined` adds no function attribute and that `address,undefined` adds only
  `sanitize_address`.

## 3. Design question 2: fiber stacks

**Measured: no false report. No annotation added. No suppression, no detector turned off.**

| Program | Builds | Options | Runs | Reports |
|---|---|---|---|---|
| 16 VirtualThreads on 4 carriers; each 50 rounds with an Array and a String live across two yields; join all (the committed test program) | `-O2` and `DRIFT_DEBUG=1` | ASAN defaults (leak detection on) | 60 + 60 | 0 |
| same | both | `detect_stack_use_after_return=0`, then `=1` | 4 x 40 | 0 |
| 25 waves of 8 VirtualThreads on 4 carriers; each recurses 40 deep with a struct on the stack passed by `&mut`, yielding at the bottom and on the way up (200 short-lived stacks) | both | `detect_stack_use_after_return=0`, then `=1` | 4 x 20 | 0 |
| `test_channel_close_race.py`, `test_vt_drop_started_running_uaf.py`, `test_std_json_deep_input_fiber_no_signal.py` under `DRIFT_ASAN=1` | as the tests build | test defaults | 8 cases | 6 passed, 2 skipped (valgrind-only) |

All results exit 0 with the expected output. 360 probe runs in total.

**Why it holds (Confirmed unless marked).**

- Each VirtualThread gets a fresh stack: `mmap` with a guard page (`thread_runtime.c:1328-1346`), released with
  `munmap` (`drift_fiber_stack_free`). There is no stack pool. **Observed** with a C probe: clang 19's ASAN clears
  the shadow of a mapping on `munmap` and again on `mmap`, so poison left by frames that never return (the fiber
  entry frame, an abandoned VirtualThread) cannot reach a later stack at the same address.
- Switches go only between a carrier's own stack and a fiber stack (2 switch-in sites, 6 switch-out sites, all
  `drift_swapcontext`), never fiber to fiber. **Inferred:** no carrier thread exits while its executor has live
  fibers (the runtime has no `pthread_exit` and no idle shrink; carriers are joined at executor teardown).
- **Observed.** ASAN's stack-safety analysis leaves most Drift frames without redzones: in the debug build of the
  recursive probe 81 functions call `__asan_stack_malloc_*`; `__drift_iface_drop_helper` is one of them.

**What stays approximate without annotations (Confirmed from ASAN's design; none produced a report).** ASAN keeps
the carrier thread's stack bounds while a fiber runs, so:

- `__asan_handle_no_return`, which clang inserts before a call that does not return (`abort`, `llvm.trap`),
  computes its unpoison range from the carrier's stack top. Every such call in the runtime and in emitted code
  precedes process termination; the runtime has no `longjmp`.
- the text of a stack report names the carrier's stack;
- fake frames for use-after-return detection come from the carrier thread's fake stack, also after the fiber moves
  to another carrier. They are released by clearing a flag, which works from any thread.

The C runtime was already instrumented and already ran on fiber stacks before this change, so these three points
are not new.

**Open.** The full ASAN corpus has not been run with instrumented code (owner's run). If it shows a
stack-buffer report on a fiber that is not a real error, the annotations belong at the 8 `drift_swapcontext`
sites in `thread_runtime.c`, compiled only when `__SANITIZE_ADDRESS__` / `__has_feature(address_sanitizer)` is
set: `__sanitizer_start_switch_fiber` before each switch, `__sanitizer_finish_switch_fiber` after it, the fake-stack
slot kept in `DriftVt`, and a null slot on the final switch out of `drift_vt_fiber_entry`. Cost to weigh: with
annotations each fiber gets its own fake stack (about 11 MiB of address space, reserved lazily).

## 4. Design question 3: genuine memory errors exposed

**None observed** in what was run here with instrumented code: the 9 new tests, the 27 existing driver tests that
build with `--sanitize=address,undefined` and run the binary (14 files), and the 6 VirtualThread / fiber-depth cases
above under `DRIFT_ASAN=1`. Not run: the e2e corpus, the ownership matrix and the package runners under ASAN.

Two defects were found while writing the probes. They are not memory errors and not caused by this change; both
reproduce on the source commit. Not fixed here.

1. **LANGUAGE_BUG (internal compiler error).** A lambda passed to a call that is itself a method-call argument
   crashes the compiler: `NotImplementedError: No MIR lowering for expr HLambda`
   (`lang/driftc/stage2/hir_to_mir.py`, `_lower_expr_raw`, reached from `_lower_indirect_call` /
   `_lower_call_arg`). Repro, `driftc --dev`:
   ```drift
   module main;
   import std.concurrent as conc;
   import std.core as core;

   pub fn main() nothrow -> Int {
   	var vts: Array<conc.VirtualThread<Int> > = [];
   	vts.push(conc.spawn(| | nothrow => {
   		return 7;
   	}));
   	match vts[0].join() {
   		core.Result::Ok(v) => { return v - 7; },
   		core.Result::Err(_) => { return 1; }
   	}
   }
   ```
   Binding the `conc.spawn(...)` result to a `var` first compiles. Suspected subsystem: HIR-to-MIR lowering of a
   lambda argument inside a nested call (the implicit callback wrap is not applied there).
2. **Documentation / behaviour mismatch, `std.mem`.** `mem.read` and `mem.write` are documented "No bounds check"
   (`stdlib/std/mem/mem.drift`), but the emitted code calls `drift_bounds_check` against the buffer capacity.
   In a `nothrow` function an index equal to the capacity ends the process with exit 134 and nothing on stderr
   (observed on an ASAN build of the source commit). Either the documentation or the lowering is wrong; the silent
   abort is a separate question. The regression test therefore reaches raw memory through `mem.ptr_offset` /
   `mem.ptr_read`, which have no check.

## 5. Regression evidence

New file `lang/tests/driver/test_asan_instruments_emitted_code.py`, 9 tests.

| Test | Source commit | Candidate |
|---|---|---|
| `test_asan_build_marks_every_emitted_function` | fails | passes |
| `test_asan_object_references_load_and_store_checks` | fails | passes |
| `test_asan_reports_out_of_bounds_read_in_compiled_code` | fails (exit 0, no report) | passes |
| `test_env_alias_instruments_like_the_flag` | fails | passes |
| `test_attribute_is_placed_after_the_parameter_list` | fails | passes |
| `test_no_selection_and_undefined_add_no_function_attribute` | fails (no `sanitizers` field) | passes |
| `test_asan_virtual_threads_spawn_yield_join_run_clean` | fails (functions unmarked) | passes |
| `test_unsanitized_build_has_no_sanitizer_function_attribute` (negative) | passes | passes |
| `test_sanitize_none_overrides_env_alias` (negative) | passes | passes |

Source commit: the test file copied into an export of `9d18454f` (`git archive`), 7 failed, 2 passed. The
out-of-bounds construct is a read through `mem.ptr_offset` / `mem.ptr_read` one element past a four-element
`RawBuffer<Int>`; ASAN reports `heap-buffer-overflow`, `READ of size 8`, `0 bytes after 32-byte region`. The same
binary reading the last element exits 0 with no report.

## 6. Open for the owner: one existing test fails in the ASAN lane

**Observed.** `lang/tests/driver/test_variant_drop_inline.py::test_variant_drop_ir_shape` fails under
`DRIFT_ASAN=1` with this change and passes without the variable. It matches the IR text
`%v\) alwaysinline \{`; an ASAN build now emits `%v) sanitize_address alwaysinline {`. It is a text expectation,
not a memory error, and no placement of a function attribute keeps that exact text. The test is unchanged, as the
Job requires. A relaxation that keeps its meaning: `%v\)[^{\n]*\balwaysinline\b[^{\n]*\{`.

A search of `lang/tests`, `lang/codegen/llvm/tests` and `tools` found no other pattern that depends on the text
between the parameter list and `{`: the others match up to the closing parenthesis or allow any attributes
(`test_codegen_inline_policy.py` passes under `DRIFT_ASAN=1`).

## 7. Verification

Code commit `cb1f41be` (this file is the only later change). Worker image, `/opt/drift-venv/bin/python3`, build
output under `$TMPDIR`. Commands, worker counts and logs are in the handoff ledger.

| Run | Source | Collected | Passed | Failed | Skipped |
|---|---|---|---|---|---|
| Gate `sh tools/baton/verify.sh` | `9d18454f` | 57 | 57 | 0 | 0 |
| Gate with `lang/tests/driver/test_asan_instruments_emitted_code.py` named | `cb1f41be` | 66 | 66 | 0 | 0 |
| New test file | `9d18454f` + the file | 9 | 2 | 7 | 0 |
| `test_build_info_survives_asan_link` + `lang/codegen/llvm/tests` | `9d18454f` | 70 | 67 | 0 | 3 |
| same | `cb1f41be` | 70 | 67 | 0 | 3 |
| 35 selected tests of the 14 existing driver files that build with `--sanitize` (27 of them build with `--sanitize=address,undefined` and run the binary) | `cb1f41be` | 35 | 35 | 0 | 0 |
| `test_channel_close_race.py`, `test_vt_drop_started_running_uaf.py`, `test_std_json_deep_input_fiber_no_signal.py`, `DRIFT_ASAN=1` | `cb1f41be` | 8 | 6 | 0 | 2 |
| `test_variant_drop_inline.py`, `test_codegen_inline_policy.py`, the new file, `DRIFT_ASAN=1` | `cb1f41be` | 17 | 16 | 1 | 0 |

- The one failure in the last row is `test_variant_drop_ir_shape` (section 6). The new file passes under
  `DRIFT_ASAN=1` too.
- The 2 skips in the VirtualThread sample are the Valgrind-only cases, which skip under ASAN by design. The 3
  skips in the codegen unit tests are the same on both sources.
- Not usable here: `test_driftc_wrapper_env_modes.py`. Its cases start `bin/driftc`, whose Python has no `lark`
  in the worker image (`ModuleNotFoundError`), before any sanitizer logic.
- Not run: the full suite, the ASAN lane, the memcheck lanes, and the e2e corpus, ownership matrix, package and
  PEX runners under ASAN.
- Refactor-trigger scan (`doc/refactor_triggers.md`): no entry matches; none concerns LLVM emission or sanitizer
  selection.

## 8. Commands for the owner

ASAN, focused:

```sh
PYTHONPATH=. ./.venv/bin/python3 -m pytest -n 8 lang/tests/driver/test_asan_instruments_emitted_code.py
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 -m pytest -n 8 lang/tests/driver/test_asan_instruments_emitted_code.py lang/tests/driver/test_variant_drop_inline.py lang/tests/driver/test_codegen_inline_policy.py
just ownership-matrix-asan
just ownership-matrix-pkgb-asan
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize
```

ASAN, whole lane (the triage of what instrumented code reports is here):

```sh
DRIFT_ASAN=1 just test
```

Memcheck (unchanged by this Job; the new test file builds its own ASAN binaries and does not use Valgrind):

```sh
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 -m pytest -n 8 lang/tests/driver/test_asan_instruments_emitted_code.py
just ownership-matrix-memcheck
DRIFT_MEMCHECK=1 just test
```

Things the ASAN lane exercises that were not run here: the 50 e2e fixtures that set an alloc-track key (they link
the alloc-track archive with `--wrap=malloc` while the IR is now instrumented), the package and PEX runners, and
the debug-style lane (`DRIFT_DEBUG=1 DRIFT_ASAN=1`).

## 9. Version

0.41.0 (minor: what `--sanitize=address` does is user-visible). `DRIFT_RT_ABI_VERSION` stays 23: no
runtime-exported signature, layout, calling convention or ownership contract changed.
