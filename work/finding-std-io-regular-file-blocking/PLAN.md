# Plan: route std.io regular-file IO through the shared blocking pool

Status: **Proposed** design for the fix Job. Nothing here is implemented. Facts it rests on are in `FINDING.md`.
Items marked **Open** need a reviewer or owner decision before or during the fix Job.

## Decision

Route `std.io` file IO through the shared bounded blocking pool, following `std.fs.read_dir`. A documented
exception is rejected: the contract (clause 1) names filesystem syscalls as the canonical pool case, a regular-file
fd has no reactor alternative (`O_NONBLOCK` is ignored, `epoll_ctl` returns `EPERM`), and `std.fs.read_to_*`
already promise pool behaviour on top of this path.

## Which operations move

| operation | today | after the fix |
|---|---|---|
| open (`FileBuilder.build` → `_file_open`) | inline `open()` | pool job: `open()` then `fstat()` in the same job |
| read (`ConfiguredFile.read`) | inline `read()` | pool job for pool-class files; reactor path for pollable-class |
| write (`ConfiguredFile.write`) | inline `write()` | same split as read |
| close (`ConfiguredFile.close`) | inline `close()` | pool job for pool-class (NFS flushes on close); inline for pollable-class |

No other blocking file syscall is exposed by `std.io` today (no seek, sync, stat, truncate). Any later one (fsync,
fstat-based size, ftruncate) is a new op kind of the same intrinsic, never a new intrinsic.

### Telling a non-regular fd apart

- The class is decided **once, at open**, by `fstat()` in the open job, and stored in `File` (new field, e.g.
  `pooled: Bool`). `S_ISREG`, `S_ISBLK`, `S_ISDIR` → pool class. `S_ISFIFO`, `S_ISSOCK`, `S_ISCHR` → pollable
  class: the job sets `O_NONBLOCK` on the fd, and read/write use the existing nonblocking syscall + `_block_on_io`
  reactor path that `_file_read`/`_file_write` already contain. If `epoll_ctl` refuses a pollable-class fd (some
  char devices), fall back to the pool class for that file (decided on the first `EPERM` from registration).
- Rationale (Inferred): a pool worker blocked in `read()` on a pipe or tty can wait forever; an abandoned job would
  then pin one of 4 shared workers indefinitely. Pollable fds must stay on the reactor.
- `open` itself always runs in the pool: the path's type is unknown before `open()`, and `open()` on NFS/FUSE, or on
  a FIFO without a peer, can block. **Known limitation (Proposed to document):** an abandoned open of a FIFO that
  never gets a peer pins one worker until a peer appears. **Open:** whether the job should instead open with
  `O_NONBLOCK` (FIFO read side returns at once; FIFO write side gets `ENXIO`, which the VT would retry with a timed
  park until the deadline; a regular file with a lease returns `EWOULDBLOCK` likewise) to avoid that pin. This
  changes FIFO open semantics, so it needs a decision; the default proposal keeps the plain blocking open.
- `file_from_fd` (`@test_build_only`) and the std streams: a wrapped fd has no open job, so `file_from_fd` runs the
  same classification with an inline `fstat()` (does not block) and does not change the fd's flags for a pool-class
  fd. `stdin()/stdout()/stderr()` keep their `InputStream`/`OutputStream` reactor path unchanged; a std stream
  redirected to a regular file is out of scope here (**Open**, file a separate finding if wanted: today those
  streams set `O_NONBLOCK`, which is a no-op on a regular file, so a stalled redirected file still blocks).

## Runtime boundary (following read_dir)

- **One submit-and-park intrinsic** for all file ops, e.g. `thread.fs_file_op(op: Int, fd: Int, path: String,
  arg: Int, mode: Int, deadline_ms: Int) -> Int` backed by `drift_fs_file_op` in `fs_runtime.c` (or a new
  `file_runtime.c` beside it). `op` ∈ {OPEN, READ, WRITE, CLOSE}. It returns a result handle ≥ 1 or a negative
  sentinel (`RC_ENOMEM`, `RC_SATURATED`, `RC_TIMEDOUT`, `RC_CANCELLED`), like `drift_fs_read_dir`.
- Results are read with in-memory accessors on the existing generation-tagged handle table (reuse
  `fs_result_status`, `fs_result_errno`, `fs_result_free`; add one `fs_result_value(h)` for the fd / byte count and
  one `fs_result_copy_into(h, ptr, cap)` for read data). No per-syscall intrinsics; `thread.io_open` is deleted
  (its only caller is `_file_open`; pre-1.0 policy, one contract). `io_read`/`io_write`/`io_close` stay for the
  reactor paths (`InputStream`, `OutputStream`, `std.net`).
- **The job owns its buffers.** The worker never touches Drift memory:
  - OPEN owns a C copy of the path.
  - READ owns a `malloc(len)` buffer; on completion the VT copies the bytes into the caller's `Buffer` with
    `fs_result_copy_into` (then `buffer_commit_read`). An abandoned read lands in the job buffer, which the last
    release frees.
  - WRITE copies the caller's `buf.len` bytes into a job buffer at submit, so the caller's `Buffer` may be dropped
    or reused right after an abandon.
- **The job owns its fd.** READ/WRITE/CLOSE `dup()` the fd at submit (on the VT; `dup` does not block) and the
  worker closes the dup at the end of `job_fn`. Without this, an op still queued when the VT abandons it could run
  after the caller closed the fd and the number was recycled by another `open()`, reading from or writing to the
  wrong file. The worker closes the dup (not `destroy_fn`), because closing can flush on NFS and `destroy_fn` may
  run on the VT. CLOSE does not dup: it closes the original fd in the worker, and `File.closed` is set at submit,
  whatever the outcome, so the caller never reuses the number.
- **Refcount 2** (VT stake + worker stake), `vt_resumed` claim, `expired` flag, deadline timer registered before
  park and cancelled after: exactly the `blocking_pool.h` protocol. The worker checks `expired` before starting the
  syscall and skips it if already abandoned (a best-effort saving; the dup makes a late run harmless anyway).
- **Off-VT callers** (main thread): OPEN and CLOSE run inline with refcount 1, as `read_dir` does; READ/WRITE keep
  returning `requires_vthread` from the main thread (unchanged contract).
- Physical cancellation stays best-effort (clause 4): an abandoned job runs to completion and its result is freed.
  An abandoned READ/WRITE has advanced (or may still advance) the file offset; the file position after a
  timeout/cancel is unspecified, and the doc comments must say so.

## Timeout, cancellation, saturation and error kinds

- Deadline: the `ConfiguredFile` per-op timeout (default `STREAM_TIMEOUT_DEFAULT_MS` = 60 s), turned into an
  absolute deadline as today; `timeout.millis <= 0` keeps meaning "no deadline".
- Kinds callers see from open/read/write/close on a pool-class file (same kinds and codes as `read_dir`):
  - `"timeout"` / `ETIMEDOUT` — deadline expired; returned promptly; job abandoned.
  - `"cancelled"` / `ECANCELED` — the VT was cancelled while parked; job abandoned.
  - `"saturated"` / `EAGAIN` — pool queue full at submit; nothing was attempted.
  - `"errno"` / errno — the syscall failed (ENOENT, EACCES, EISDIR, EIO, ENOSPC, …).
  - `"requires_vthread"` — read/write off a VT (unchanged).
- User-visible change: a pool-class file no longer reports `errno`/`IO_ERR_WOULD_BLOCK` on deadline expiry
  (that path was unreachable for regular files anyway); pollable-class files keep their current reactor-path kinds.
- `std.fs.read_to_*` already document that these kinds pass through; after the fix that becomes true.

## Cost

- One pool hop (submit, park, worker wake, unpark) per open/read/write/close, measured in microseconds against a
  syscall that may take far longer on a slow filesystem; on a hot page cache it is pure overhead.
- The 4 workers and 64-deep queue are shared with `read_dir` and DNS. Per-chunk reads raise the chance of
  saturation under many concurrent readers, and a stalled file delays DNS and directory walks (the existing
  fairness limitation in `drift-concurrency.md`).
- Batching: `ConfiguredFile.read` keeps one syscall per call (caller chooses the buffer size). A job may loop
  `read()` until the buffer is full or EOF, but that changes short-read behaviour, so the proposal does not.
  **Open / follow-up:** a READ_ALL op kind (open + read up to `max_bytes` + close as one job, like the read_dir
  walk) would make `std.fs.read_to_*` one hop per call. Deferred: it is a separate contract with its own cap and
  error-precedence tests; the fix Job keeps `read_to_*` on `ConfiguredFile` (64 KiB chunks).

## Effect on std.fs read_to_bytes / read_to_string

- No code change needed: they open, read and close through `std.io`, so they become carrier-safe with it.
- Doc comments: "each chunk read parks the calling virtual thread on the shared blocking pool" becomes true; amend to
  say the open and close are pooled too, and that a timeout mid-read abandons that chunk (the file is still closed,
  via a pooled close whose error loses to the timeout per the existing precedence).
- Their tests (`test_std_fs_read_to.py`) must stay green; add a carrier-safety case for them (test plan below).

## Version and ABI

- New runtime exports and a new intrinsic, `drift_io_open` deleted, `File` layout changes (new field): a runtime
  boundary change. Bump `DRIFT_RT_ABI_VERSION` (22 → 23) in `lang/versions.py` (re-exported by
  `lang/driftc/driftc_versions.py`) and update the mismatch regression in `lang/tests/driver/test_abi_version_stamp.py`.
- User-visible behaviour changes (error kinds on deadline, pooled close, FIFO/char-device files become nonblocking
  under the hood): **minor** `DRIFTC_VERSION` bump (0.36.x → 0.37.0) and a `doc/history.md` entry with migration
  notes, in the fix Job (not this Job: owner ruling for this Job is no bump, no history entry).
- Spec docs: the conformance status in `drift-stdlib-spec.md` and the consumer list in `drift-concurrency.md`
  must be updated by the fix Job, which needs the owner's explicit approval since they are under `doc/design/`.
- Downstream rebuild: runtime archives (`just runtime-libs`), the deployed toolchain/PEX, and every compiled
  package or binary (the ABI stamp mismatch rejects stale ones). A release announcement is needed.

## Refactor-trigger scan (`doc/refactor_triggers.md`)

Scanned all entries: consolidate borrow-checker walkers; DMIR `_to_jsonable` discriminators; DMIR registry
collision check (struck); drop-aware `RawBuffer`/`Ptr` write variants; implicit-move classification carry; span /
provenance for borrow-checker walkers; String ownership-authoring matrix; String/Arc transfer policy (completed);
FFI-handle lifecycle lint (`RawPtr` field without `Destructible`); creation-site lifetime registration.
**Result: no trigger fires.** This is a runtime/stdlib IO-boundary defect; all entries concern checker, MIR,
ownership or DMIR shapes. Nearest: the FFI-handle lifecycle lint, whose trigger is a leaked or double-freed
`RawPtr`-backed handle; this design keeps job memory in C behind integer handles with explicit `fs_result_free`
(the read_dir pattern), so it adds no such field. Re-scan at the start of the fix Job as AGENTS.md requires.

## Fix Job test plan

1. `lang/tests/driver/test_std_io_carrier_blocking.py`: remove the three `xfail` marks; open, read and write must
   print `live`. (The harness already accepts a partial write and an open that returns without a peer.)
2. Positive (VT and, for open/close, main thread): create/write/read/close round trip on a regular file; append;
   truncate; read at EOF returns 0; large read across chunk boundaries; FIFO/pipe via the pollable class.
3. Negative: ENOENT, EACCES, EISDIR, EBADF (read after close) as `"errno"` with the right code; read/write from the
   main thread → `requires_vthread`.
4. Timeout: with a stall hook (extend `DRIFT_FS_TEST_STALL_MS` to file jobs, or a dedicated
   `DRIFT_IO_TEST_STALL_MS`), open/read/write/close with a short deadline return `"timeout"` promptly (well before
   the stall ends), and the program can exit promptly with the job still in flight.
5. Cancellation: cancel a VT parked in a stalled read → `"cancelled"` promptly.
6. Saturation: occupy the 4 workers and the 64-slot queue (with the worker-entry barrier, as the read_dir
   saturation test does) → `"saturated"` / EAGAIN, and recovery after the stall.
7. Abandon safety: time out a read and a write, drop/reuse the caller `Buffer`, close the file, open another file
   that reuses the fd number; verify no cross-file read or write and no memory error.
8. Carrier safety for `std.fs.read_to_bytes` / `read_to_string` (stall hook, single carrier).
9. memcheck (valgrind) and ASAN variants for 4–7, matching the read_dir test file's `_VALGRIND_SKIP` convention.
10. ABI: `test_abi_version_stamp.py` mismatch regression for the bumped ABI.
11. Gate: this Job's gate plus the new and touched test files; the owner runs the full suite.
