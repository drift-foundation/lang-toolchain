# PROGRESS: reactor-class std.io files report "timeout" / "cancelled" per spec

Implementer-owned.  Source commit 283cc108.  Status: **awaiting review** (proposal).  The finding-request
(items A and B below) was answered by the owner on 2026-12-22 (Baton main thread seq 206, superseding the
reviewer's reply seq 205 for A); both decisions are applied — see "Owner decisions applied".

## Revalidation of FINDING.md (source commit 283cc108)

1. Timeout kind — **Confirmed** (code) and **Observed** (base run of the new tests): reactor-class reads and
   writes returned `errno:-4095` (`IO_ERR_WOULD_BLOCK`) at the deadline.
2. Non-positive timeout — **Confirmed/Observed**: `deadline <= 0` returned `IO_ERR_WOULD_BLOCK` at once
   (base: `test_pipe_read_timeout_zero_waits_for_late_data` / FIFO variant saw `waiting:0`).
3. Cancellation spin — **Observed** (was Inferred): on base a cancelled VT parked in a FIFO read with a 10 s
   deadline returned `IO_ERR_WOULD_BLOCK` after `latency:9795` ms, i.e. it retried the read on its carrier until
   the deadline (`_block_on_io` returns on cancel, the caller retries, gets EAGAIN, calls `_block_on_io` again).
   With timeout 0 it returned `IO_ERR_WOULD_BLOCK` at once (`code:4095`, latency 0).

No disagreement with the finding.

## Change

- `stdlib/std/io/io.drift`: new `_file_wait_io(fd, interest, deadline_ms) -> Int` — same one-entry wait-set loop
  as `_block_on_io` (register, collect pending, park), but it reports RETRY / TIMEOUT / CANCELLED / -errno, checks
  cancellation and the deadline before registering, and treats `deadline_ms <= 0` as no deadline
  (`reactor_wait_park` arms no timer then).  A failed registration is returned as `"errno"` (ECANCELED from
  registration maps to `"cancelled"`) instead of being retried.  `_file_wait_error` maps the outcome to
  `IoError` (`timeout`/ETIMEDOUT, `cancelled`/ECANCELED, `errno`).
- `_file_read` / `_file_write` reactor-class paths (EAGAIN and the FIFO no-writer-yet wait) use it.  The I/O is
  attempted first, so a ready fd completes even on a cancelled VT (same priority as the pool path, where a
  completed job wins over cancellation).
- `_block_on_io`, `input_read`, `output_write` are unchanged (stream contract kept; regression test 5).
- Doc comments: `ConfiguredFile` (error kinds for every class, no reactor exception, non-positive timeout = no
  deadline for every class), `FileBuilder.timeout` (non-positive = no deadline).
- `lang/language_runtime/posix/thread_runtime.c` (item B, owner-approved): FIFO hangup/error revalidation at
  wait-set registration (see below).  Internal; no export, layout or ABI change.
- `doc/history.md`: 0.37.0 entry amended (user-visible changes, reactor fix, tests, e2e migration).  No version
  or ABI change.

## Tests

New `lang/tests/driver/test_std_io_reactor_file_kinds.py` (12 cases, single carrier, `--test-build-only` for
`io.file_from_fd`; cases 1-5 from the brief, case 6 added for item B):
1. `test_fifo_read_no_writer_times_out`, `test_pipe_read_silent_writer_times_out`
2. `test_fifo_write_full_times_out`, `test_pipe_write_full_times_out`
3. `test_reactor_read_cancel_is_prompt[fifo]` (10 s deadline), `[pipe-no-deadline]` (timeout 0)
4. `test_fifo_read_timeout_zero_waits_for_late_writer`, `test_pipe_read_timeout_zero_waits_for_late_data`
5. `test_stream_read_on_pipe_keeps_would_block`
6. `test_fifo_reopened_after_hangup_read_parks[deadline|timeout0-late-data|timeout0-cancel]` (item B)

First candidate: 9 passed.  Base 283cc108 (exported with `git archive` to `$TMPDIR`, new test file copied in): all 9
fail (kinds `errno:-4095`, `waiting:0` for timeout 0, cancel `code:4095` with latency 9795 ms for the FIFO).

## Items raised in the finding-request (history; resolved below)

### A. Existing codegen e2e fixtures encode the replaced contract (outside the test-change scope)

`lang/tests/codegen/e2e/` cases that wrap an eventfd with `io.file_from_fd` (reactor class) and assert the old
reactor-file contract:

| case | asserts | on the candidate |
|---|---|---|
| `std_io_block_on_read_timeout` | 1 ms read timeout → `errno` + would-block | FAIL exit 4 (`timeout`) |
| `std_io_nonblocking_wouldblock` | timeout 0 → immediate would-block | FAIL: hangs (no deadline, no writer) |
| `std_io_read_wouldblock_then_success` | three 1 ms reads → `is_would_block_error` | FAIL exit 3 |
| `std_io_block_on_write_timeout` | write timeout → `errno` | passes only because a 1-byte eventfd write is EINVAL |

All four pass on base 283cc108.  Command (build root under `$TMPDIR`):
`DRIFT_E2E_BUILD_ROOT=$TMPDIR/e2e PYTHONPATH=. python3 lang/tests/codegen/e2e/runner.py --timeout 90 --ordered --summarize -j 4 std_io_block_on_read_timeout std_io_nonblocking_wouldblock std_io_read_wouldblock_then_success std_io_block_on_write_timeout`

The brief says "existing tests unchanged" and the bounded test-change scope is `lang/tests/driver`, so I have
not touched them.  Proposed (pre-1.0 one-contract rule): migrate the four fixtures to the ruled contract
(`timeout`/110 for the 1 ms read/write cases; the timeout-0 case becomes "timeout 0 waits", e.g. eventfd
written by a second VT, or is deleted as covered by `test_pipe_read_timeout_zero_waits_for_late_data`; the
write case asserts `timeout` with an 8-byte write to a saturated eventfd).

### B. Stale sticky reactor HUP on a reopened FIFO pins the carrier (pre-existing; now unbounded with timeout 0)

**Observed** with `repro_fifo_sticky_hup.py` (this folder): FIFO read end; writer 1 writes and leaves; the
reader reads the data and EOF; writer 2 opens and stays silent; the next read gets EAGAIN.  Writer 1's
departure latched `pending_hup` on the reactor watch, which `drift_reactor_wait_collect_pending` reports
non-consumingly and `drift_wait_any_ready` treats as ready "until the fd is closed" (thread_runtime.c, F3 I1).
So every wait returns at once, the read gets EAGAIN again and the loop never parks:
- candidate, 2000 ms timeout: `carrier-blocked`, `timeout:110:2000` (busy until the deadline);
- candidate, timeout 0: hangs (carrier pinned forever) — new reachability, because timeout 0 now means no
  deadline;
- base, 2000 ms: the same busy spin until the deadline (then `IO_ERR_WOULD_BLOCK`); base timeout 0: immediate
  `IO_ERR_WOULD_BLOCK`.

Suspected subsystem: runtime reactor (durable HUP/ERR invariant does not fit FIFOs, whose hangup ends when a
new peer opens).  Options offered: (1) runtime revalidation at registration; (2) stdlib paced timed parks;
(3) separate finding.  The owner chose (1), FIFO-only.

## Owner decisions applied (2026-12-22)

### A. e2e fixtures migrated (bounded scope exception for exactly these four cases)

`lang/tests/codegen/e2e/{std_io_block_on_read_timeout,std_io_nonblocking_wouldblock,
std_io_read_wouldblock_then_success,std_io_block_on_write_timeout}/main.drift`:
- read timeout (1 ms, eventfd counter 0): expects `"timeout"` / 110 (exit 3 on a wrong code, 4 on a wrong kind);
- write timeout: the eventfd is preloaded with `0 - 2` (0xfffffffffffffffe as u64, the largest value an
  eventfd holds) and the file does a real 8-byte write (value 1), which gets EAGAIN, waits, and must report
  `"timeout"` / 110.  The old 1-byte write was EINVAL and passed through the `"errno"` branch;
- three 1 ms reads each `"timeout"` / 110, then a write and a 1000 ms read succeeds;
- timeout 0: a second VT sleeps 100 ms and writes 5 to the eventfd; the timeout-0 read waits for it, returns 8
  bytes with value 5, and must have waited ≥ 50 ms.  Not deleted.
No case deleted or skipped, no eventfd special case, file would-block not restored.

**Judgment call (please confirm or revert):** each fixture's `expected.json` keeps `exit_code`/`stdout`/
`stderr` unchanged; only the `"description"` string was updated, because the old ones ("returns WouldBlock")
state the replaced contract (AGENTS.md: no contradictory tests/docs).  If the owner's "expected.json only if a
case needs it" excludes descriptions, revert those four one-line hunks.

Result (candidate, build root under `$TMPDIR`): 4/4 ok —
`DRIFT_RUNTIME_LIB_CACHE_DIR=$TMPDIR/rtlibs DRIFT_E2E_BUILD_ROOT=$TMPDIR/e2e PYTHONPATH=. /opt/drift-venv/bin/python3 lang/tests/codegen/e2e/runner.py --timeout 90 --ordered --summarize -j 4 std_io_block_on_read_timeout std_io_nonblocking_wouldblock std_io_read_wouldblock_then_success std_io_block_on_write_timeout`.

### B. Stale FIFO hangup: regression first, then the runtime fix

**Regression** (`test_std_io_reactor_file_kinds.py::test_fifo_reopened_after_hangup_read_parks`, 3 modes), one
carrier, one open FIFO read fd, harness-synchronised protocol: the worker reads writer 1's `one`; its second
read registers and parks — main waits until `thread.reactor_park_blocks()` moves past the value the worker
recorded just before that read (only the worker uses `reactor_wait_park` in the program) and prints `parked`;
only then the harness closes writer 1; the worker reads `eof`; the harness opens writer 2 (silent) and creates
a marker file the program waits for; the worker's third read is the subject.  A compute VT spawned during it
records `computed`, which the worker reports right after the read returns.
- `deadline` (1500 ms): `live`, `waiting:1`, `timeout:110` within [1500, 1500 + prompt) ms, `computed:1`;
- `timeout0-late-data`: `live`, `waiting:1`, then the harness writes `late` via writer 2 → `data:late`;
- `timeout0-cancel`: `live`, `waiting:1`, main cancels → `cancelled`/125 (code 2), latency < prompt bound.
The harness is bounded (`sanitizer_timeout(20)`): a carrier spin with timeout 0 fails instead of hanging.

**Observed before the fix** (previous candidate a47ab65e, runtime unchanged; `$TMPDIR` log
`hup-before.log`): all 3 failed — `deadline`: `['opened','parked','eof-step','live','waiting:0',
'worker:data:one|eof|timeout:110:1500|computed:0']` (the read spun until its deadline and the compute VT ran
only after it; the first failing assertion was then an index bug in my harness, `lines[3]`, fixed before the
runtime change — the recorded output itself shows `waiting:0`/`computed:0`, which the corrected assertions
reject); both timeout-0 modes: no `live` line before the harness deadline (carrier pinned).

**Fix** (`thread_runtime.c`, `drift_reactor_revalidate_fifo_terminal`, called from
`drift_reactor_wait_register` under `r->mu` for an existing watch): if the watch has `pending_hup` or
`pending_err` latched and `fstat` says the fd is a FIFO (`S_ISFIFO`: named or anonymous pipe), `poll()` it with
timeout 0 and no requested events (POLLHUP/POLLERR are always reported) and clear only a latched condition the
kernel reports absent; on poll failure or POLLNVAL keep the latch.  Rationale and invariants:
- a FIFO's hangup is not terminal: the read end reports POLLHUP only while no writer has it open (write end:
  POLLERR while no reader); a new peer ends it on the same fd.  Sockets (and every non-FIFO fd) keep I1 (durable,
  non-consuming HUP/RDHUP/ERR until close) unchanged — the function returns before polling;
- nothing is consumed by `collect_pending`; a genuine FIFO hangup stays visible to every waiter (the poll reports
  it, so the latch stays); `pending_read`/`pending_write` are untouched;
- if the condition recurs after clearing, the pipe release wakes the epoll entry and a fresh HUP/ERR edge
  latches it again; a HUP edge being dispatched concurrently is serialised by `r->mu` and at worst causes one
  extra wake, after which the next registration revalidates again;
- close/fd reuse: the watch is per fd incarnation (`forget_fd` frees it, generation guard unchanged), and the
  registering VT holds the live fd; `n->closed` handling in `collect_pending` is unchanged;
- no std.io timed-retry workaround; `_file_wait_io` is unchanged by item B.
Stale comment updated in `drift_reactor_wait_collect_pending`.  `stdlib/lang/thread.drift` (out of scope)
describes HUP/ERR as sticky/non-consuming for `collect_pending`, which remains true.

**After the fix:** `test_std_io_reactor_file_kinds.py` 12/12 passed (`$TMPDIR` log `kinds-after.log`).

Focused non-sanitizer reactor regressions on the candidate, 6/6 passed:
`DRIFT_RUNTIME_LIB_CACHE_DIR=$TMPDIR/rtlibs PYTHONPATH=. /opt/drift-venv/bin/python3 -m pytest -n6 -p no:cacheprovider
lang/tests/driver/test_poll_many.py::test_poll_many_peer_close_hangup
lang/tests/driver/test_poll_many.py::test_poll_many_hup_non_consuming
lang/tests/driver/test_poll_many.py::test_block_on_io_no_stale_pending_spin
lang/tests/driver/test_poll_many.py::test_poll_many_exact_length_read_no_stale_readable
lang/tests/driver/test_poll_many.py::test_poll_many_cancel_no_hang
lang/tests/driver/test_reactor_stale_fd_event.py::test_reactor_stale_fd_event_generation_guard`.

**Declared gate on the final tree:** `sh tools/baton/verify.sh lang/tests/driver/test_std_io_reactor_file_kinds.py
lang/tests/driver/test_std_io_fifo.py lang/tests/driver/test_std_io_file_pool.py
lang/tests/driver/test_std_io_carrier_blocking.py` (pytest `-n8`; env additions `DRIFT_TMP_ROOT=$TMPDIR/...` and
`PYTEST_ADDOPTS="-p no:cacheprovider -v --junitxml=$TMPDIR/..."`): 72 collected, 72 passed, 0 skipped, 0 failed,
677 s.  The gate's `just runtime-libs` writes `build/runtime_libs/` in the checkout; it was deleted after the run.
Two earlier attempts that redirected the runtime archives (`DRIFT_RUNTIME_LIB_CACHE_DIR`, then
`DRIFT_RUNTIME_BUILD_ROOT`, to keep them under `$TMPDIR`) failed only
`test_deploy_pex_scie.py::test_pex_deployed_readonly_install_tree` (no `dist/lib/runtime`): the deploy bundler
reads archives from the hard-coded `<repo>/build/runtime_libs` (`tools/deploy/steps/bundle.py`), and the PEX
entry treats `DRIFT_RUNTIME_LIB_CACHE_DIR` as an operator override.  Environment-induced, not this change; the
unredirected run above passes it.

**Refactor triggers:** `doc/refactor_triggers.md` rescanned; no entry concerns the reactor, epoll readiness or
std.io waits, so none fires.

`repro_fifo_sticky_hup.py` (this folder) is the pre-classification research repro; the suite test supersedes it.

## Commands not run here (for Slawomir)

- Full suite: `run_all_tests.sh`.
- The codegen e2e sweep (the four migrated fixtures were run here, see A).
- No memcheck/ASAN/UBSAN variants were added; the existing valgrind cases in `test_std_io_file_pool.py` and
  `test_std_fs_read_dir.py` (`test_reactor_fd_event_vs_cancel_direct_resume`, which reads an eventfd through
  `ConfiguredFile.read`) are worth one lane run:
  `DRIFT_MEMCHECK=1 PYTHONPATH=. python3 -m pytest lang/tests/driver/test_std_io_file_pool.py lang/tests/driver/test_std_fs_read_dir.py`
  and `DRIFT_ASAN=1 PYTHONPATH=. python3 -m pytest lang/tests/driver/test_std_io_reactor_file_kinds.py lang/tests/driver/test_std_io_fifo.py`.
- Reactor change (item B): the poll_many memcheck cases
  `DRIFT_MEMCHECK=1 PYTHONPATH=. python3 -m pytest lang/tests/driver/test_poll_many.py::test_poll_many_fd_reuse_churn_stress_memcheck lang/tests/driver/test_poll_many.py::test_poll_many_readiness_memcheck`
  and the net/poll_many driver files `lang/tests/driver/test_poll_many.py lang/tests/driver/test_reactor_stale_fd_event.py`
  in full.
