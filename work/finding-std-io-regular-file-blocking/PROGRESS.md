# Progress: std.io file IO off the carrier (fix, Job brief JOB-fix.md)

Implementer-owned.  Base: `880f138f`.  State: **awaiting review** (proposal handed off).  The three open
items were decided by the owner on 2026-12-22 (inbox seq 102); see "Owner decisions applied".

## Start-of-job checks

- Inbox and standing rulings read at phase start: no entries.
- `doc/refactor_triggers.md` re-scanned (entries: borrow-checker walkers; DMIR `_to_jsonable`
  discriminators; DMIR registry collision check (struck); drop-aware `RawBuffer`/`Ptr` writes; implicit-move
  carry; span/provenance for walkers; String ownership matrix; String/Arc transfer policy (completed);
  FFI-handle lifecycle lint; creation-site lifetime registration).  **No trigger fires**: this is a
  runtime/stdlib IO-boundary defect; the fix keeps job memory in C behind integer handles with explicit
  `fs_result_free` (no new `RawPtr` field), so the FFI-handle lint trigger does not apply.
- FINDING.md / PLAN.md revalidated on `880f138f`: the code paths are as described.  Two claims did not hold:
  1. PLAN: "`thread.io_open` ... its only caller is `_file_open`".  **Observed:** the codegen e2e fixture
     `lang/tests/codegen/e2e/std_io_buffer_set_len_clobbers_read_data/main.drift` calls `thread.io_open`
     directly (twice).  Resolved by owner decision A.
  2. PLAN/brief: "Off-VT callers (main thread)" and "read/write from main → requires_vthread".
     **Confirmed:** `main` always runs on the root virtual thread (`emit_entry_wrapper` →
     `drift_run_main_on_vt`), so `thread.vt_current()` is never 0 in a Drift program and
     `requires_vthread` is unreachable from Drift code.  Resolved by owner decision B.

## What was done

Runtime (`lang/language_runtime/posix/fs_runtime.{c,h}`, `io_runtime.{c,h}`):
- Result-handle table generalised to a common job head (`DriftFsJobHead`: kind, status, errno) shared by
  read_dir and file ops; read_dir behaviour unchanged.  The submit-and-park sequence is factored into
  `drift_fs_submit_and_park` (used by both); it now re-parks on a wake that is neither completion, cancel
  nor deadline (re-arming the deadline timer) instead of reporting a premature timeout.
- `drift_fs_file_op(op, fd, path, buf, len, flags, mode, deadline_ms)`: OPEN/READ/WRITE/CLOSE pooled from a
  VT (inline off-VT), FIFO_OPEN/FIFO_PROBE/CLASSIFY inline.  Job owns a C path copy, a `malloc` buffer
  (READ lands there; WRITE copies the caller's bytes at submit) and an `F_DUPFD_CLOEXEC` dup of the fd for
  READ/WRITE; the worker closes the dup.  CLOSE closes the original in the worker (reactor watch dropped
  first, on the VT) and always runs even if abandoned.  Abandoned queued jobs skip their syscall.  An
  abandoned OPEN's fd is closed (worker if it sees `expired`, else `destroy_fn` if never handed over).
  Saturated submit: nothing attempted (CLOSE leaves the fd open; Drift re-allows close).
- Classification once at open (`File.io_class`): REG/BLK/DIR → pool; Linux: FIFO → FIFO class
  (nonblocking); anything epoll accepts → reactor class (nonblocking); epoll EPERM (e.g. `/dev/null`) →
  pool; non-Linux → pool.
- Ruling 2 (Linux): OPEN job `stat()`s first and returns a FIFO unopened; Drift opens it with FIFO_OPEN
  (`O_NONBLOCK`) on the VT; ENXIO retried with `conc.sleep` 10→100 ms until the deadline (`"timeout"`,
  ETIMEDOUT) or cancel (`"cancelled"`).  Read end: `read()==0` → FIFO_PROBE (zero-timeout poll); IN bit →
  read again; HUP/ERR → EOF; no event → park on the reactor (`_block_on_io`) and read again.
- Test hooks: `DRIFT_IO_TEST_STALL_MS` (+ optional `DRIFT_IO_TEST_STALL_OPS`, letters `orwc`) stalls pooled
  file ops after the abandoned-job check; `drift_fs_test_file_op_entries` counts job_fn entries.
- `drift_io_open` deleted; `io_read`/`io_write`/`io_close` kept.

Stdlib: `stdlib/lang/thread.drift` (`fs_file_op`, `fs_result_value`, `fs_result_class`,
`fs_result_copy_into`, `fs_test_file_op_entries`; `io_open` removed), `stdlib/std/io/io.drift`
(`_file_op`, `_file_open`, `_fifo_open`, `_file_read`, `_file_write`, `_file_close`, `File.io_class`,
`file_from_fd` classification, dead `_park_main_thread_io` removed, doc comments), `stdlib/std/fs/fs.drift`
(doc comments only).  Read/write after close now return `"errno"` EBADF without a syscall (the number may
have been reused).  Reactor-class close: `closed` set first, EINTR not retried (Linux releases the fd).

Compiler: `lang/codegen/llvm/llvm_codegen.py` declarations and emitters for the new intrinsics; both
`io_open` emitters and its declaration removed.

Docs: the two approved `doc/design` edits, verbatim; `doc/history.md` 0.37.0 entry.  Versions:
`DRIFTC_VERSION` 0.37.0, `DRIFT_RT_ABI_VERSION` 23; mismatch regression renamed/updated to
`test_abi_mismatch_bidirectional_22_23`.

Tests (lang/tests/driver):
- `test_std_io_carrier_blocking.py`: three xfail marks removed, compute-join deadline
  `sanitizer_timeout(500)` ms, docstring updated (unused `pytest` import dropped).
- New `test_std_io_file_pool.py` (17 tests): round trips (VT + main), errno cases, per-op timeout +
  prompt exit, cancel, saturation 4+64 with barrier + recovery, abandon safety (read and write across fd
  reuse, dropped/reused buffer), read_to_string carrier safety, memcheck variants of timeout/cancel/
  saturation/abandon.
- New `test_std_io_fifo.py` (5 tests): late writer then EOF, writer came and left → EOF, writer wrote and
  left → data then EOF, write end waits for a reader, write end times out with 80 waiters while read_dir
  is not saturated and only 80 stat jobs entered the pool.

## Evidence (local, this container)

- New tests: 17 + 5 pass; memcheck variants pass under valgrind 3.24.
- Mutation check: FIFO_PROBE forced to report HUP (a fake EOF) → the three FIFO read tests fail
  (`waiting:0`); restored.
- Codegen e2e fixtures that use std.io files (11 cases, runner.py): 10 pass; 1 fails
  (`std_io_buffer_set_len_clobbers_read_data`, parser phase: `thread.io_open` no longer exists) — before the A1 migration; all pass now (see "Final verification").
- ASan: `--sanitize=address` cannot link in this image (`libclang_rt.asan.a` missing).  As in
  `test_std_fs_read_dir.py`, ASan coverage is the plain variants run in the ASan lane; not run here.

## Owner decisions applied (inbox seq 102, 2026-12-22)

Request (seq 69) → reviewer escalation (seq 101) → owner answer (seq 102).  The owner answer governs.

- **A — approved A1** (explicit exception to JOB-fix.md ruling 6, this one file only):
  `lang/tests/codegen/e2e/std_io_buffer_set_len_clobbers_read_data/main.drift` now opens and closes its file
  with `thread.fs_file_op` OPEN (1) / CLOSE (4) through two local helpers: a non-positive handle is a failure;
  a positive handle is always released with `fs_result_free`; OPEN takes the fd from `fs_result_value` only
  when `fs_result_status == 0`; CLOSE checks `fs_result_status == 0`.  New exit codes 5/6 report a failed
  close of the write/read fd.  The raw `io_write` / `io_read` + `buffer_commit_read` path and the four byte
  assertions are unchanged.  `drift_io_open` and `thread.io_open` stay deleted (no other in-tree caller:
  the remaining `drift_io_open` strings are a synthetic C literal in `test_drift_owned_string_audit.py`, a
  comment in the `borrow_tmp_match_loop_outer_scope_drop` fixture and the history/ABI-test notes).
  `doc/history.md` 0.37.0 entry names the fixture migration.
- **B — approved: `requires_vthread` from `_file_read` / `_file_write` is unreachable from Drift code**; no
  negative test, no linker-wrap harness.  Guards (`stdlib/std/io/io.drift` `_file_read`, `_file_write`:
  `if thread.vt_current() == 0`) and their docs are unchanged; the main read/write round trip stays
  (`test_std_io_file_pool.py::test_file_round_trips`, `main-w:9` / `main-r:from-main`).  Code-path evidence
  (**Confirmed**):
  1. `driftc` always emits the OS entry through `emit_entry_wrapper(..., root_vt=True)`
     (`lang/driftc/driftc.py` ~9164 passes `root_vt`, default `True`); with `root_vt=True`
     `lang/codegen/llvm/llvm_codegen.py` `emit_entry_wrapper` (~1278–1300; argv variant ~1318–1363) calls
     `drift_run_main_on_vt(user_main)`, and `lang/language_runtime/posix/thread_runtime.c`
     `drift_run_main_on_vt` (~3714) runs user `main` on the root VT while the OS main thread joins it.
     `root_vt=False` is only passed by codegen unit tests (`compile_to_llvm_ir_for_tests` in
     `test_driftc_codegen_e2e.py` / `test_driftc_codegen_void_e2e.py`) that do not link the C runtime.
  2. Every other Drift execution context is a VT: `spawn*` creates VTs, and
     `std.concurrent.run_blocking_on` runs its callback through `spawn_blocking_on`, which also spawns a VT
     (`stdlib/std/concurrent/concurrent.drift` ~1644).
  So `thread.vt_current()` is never 0 inside Drift code; the guard is defensive only.
- **C — accepted for this Job:** `test_abi_version_stamp.py::test_build_info_survives_asan_link` fails in this
  image for the missing `/usr/lib/llvm-19/lib/clang/19/lib/x86_64-pc-linux-gnu/libclang_rt.asan.a` (fails on
  base too).  It is the only accepted gate failure.  The owner runs the ASan lanes on the host.

## Final verification (this container, final tree)

See the handoff attachments for logs and JSON ledgers (exact commands, counts, durations, source identity).
- Migrated fixture alone: `runner.py --summarize std_io_buffer_set_len_clobbers_read_data` → ok.
- 22 `std_io_*` codegen e2e fixtures + `borrow_tmp_match_loop_outer_scope_drop`: 23/23 ok with
  `-j 2 --timeout 120`.  The container's CPU quota is 2 CPUs (`cpu.max` 200000/100000); with the default
  jobs/timeout (and with `-j 4`) the compiles exceeded the 40 s per-case budget (environment, not a defect).
- New/changed driver files without valgrind variants, and the declared gate: results in the handoff.

Owner note (inbox seq 45, read before the request): only the gate and the specific new/changed tests are run
from here on; valgrind/ASAN/UBSAN lanes and the full suite are left to the owner (the new valgrind variants
had already been run once before the note was read: 7 passed).

## Notes for the reviewer

- Pre-existing doc inaccuracy left as is: `ConfiguredFile` says the fd "is closed when the inner `File` is
  dropped"; `File` has no destructor.
- `configured_input_from_file` (`@test_build_only`) still reads through the reactor stream path whatever
  the file class.
