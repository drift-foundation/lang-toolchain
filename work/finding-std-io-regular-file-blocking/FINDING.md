# Finding: std.io regular-file open/read/write block the VT carrier

Label: LANGUAGE_BUG (runtime/stdlib boundary: `std.io` file IO vs. the stdlib IO contract).

Status labels used below: **Observed** (reproduced), **Confirmed** (code-path fact read on the tree),
**Inferred** (best explanation), **Proposed** (design), **Open** (unresolved).

Base revalidated: `0e9c6f45` (HEAD at Job start). `git diff --stat e6a465a5 0e9c6f45` touches only `AGENTS.md`,
`TODO.md` and this folder's `JOB.md`, so every code-path fact below holds on `e6a465a5` too.

## Contract

`doc/design/drift-stdlib-spec.md`, "Stdlib IO contract", clause 1: public IO must never block a virtual-thread
carrier; a wait is either a nonblocking syscall plus reactor park (pollable fds) or one job on the bounded blocking
pool while the VT parks (non-pollable syscalls). The same section already lists the `std.io` regular-file APIs as
non-conforming with a tracked follow-up. `doc/design/drift-concurrency.md`, "Internal blocking boundary" §2, names
`open`/`read`/`write` on regular files as non-pollable operations that must be offloaded.

## Repro

`lang/tests/driver/test_std_io_carrier_blocking.py` (three cases, each `xfail(strict=True, raises=CarrierBlocked)`):

- A named FIFO stands in for a stalled NFS/FUSE file: it is only a portable way to make the syscall wait inside the
  kernel. The fix must not rely on FIFOs being pollable.
- Program: single-carrier default executor (`executor_policy_builder()` defaults, min = max = 1). A worker VT stores
  `ready = 1` and, with no yield point in between, enters the std.io call under test. Main (an OS thread, not a VT
  on that carrier) waits for `ready`, spawns a compute VT that returns 7 and joins it with a 500 ms deadline. It
  prints `live` (compute ran) or `carrier-blocked` (join timed out with kind `timeout`), then joins the worker and
  prints `worker:<result>`.
- Harness: reads the verdict line, then releases the FIFO (open: opens and closes a writer; read: writes one byte;
  write: drains the FIFO to EOF), waits for exit. Every wait is bounded by `sanitizer_timeout(...)`; the `finally`
  block kills a still-running program, closes held fds and unlinks the FIFO (it lives in `tmp_path`).

| case  | stall                                       | call blocked                                  |
|-------|---------------------------------------------|-----------------------------------------------|
| open  | FIFO with no writer                         | `io.file_builder(p).build()` → `open(O_RDONLY)` |
| read  | FIFO with a silent writer                   | `ConfiguredFile.read` → `read(2)`             |
| write | FIFO with a non-draining reader, 1 MiB write | `ConfiguredFile.write` → `write(2)`           |

A case XFAILs only when the verdict is `carrier-blocked` **and** the program exited 0 **and** the worker then
completed the call successfully (`worker:1` for open/read; for write `worker:<n>` with `n` equal to the bytes the
harness drained). Anything else (compile error, IO error from the call, wrong verdict, harness deadline) raises
`AssertionError`/`TimeoutExpired`, which `raises=CarrierBlocked` does not accept, so it fails the gate.

## Observed baseline (0e9c6f45)

- **Observed:** all three cases report XFAIL. With `--runxfail` each fails with
  `CarrierBlocked: compute VT stalled while std.io <op> was blocked; rc=0 stdout=['carrier-blocked', 'worker:<n>']`
  with `worker:1` for open and read and `worker:1048576` for write (the whole 1 MiB written once drained).
- **Observed (controls, scratch only):** the same harness with the worker parking in `conc.sleep(1500ms)` after
  `ready` and before the blocking open prints `live` and passes. This shows main is independent of the carrier and
  the harness's positive path is reachable: the verdict depends only on whether the worker parks.
  A second control points the open at a missing path: the harness raises `AssertionError` (`worker:-2`), not
  `CarrierBlocked`, so a wrong-reason failure cannot pass as XFAIL.
- **Observed:** no leftover process or FIFO after the runs.

## Code paths (Confirmed)

- `lang/language_runtime/posix/io_runtime.c`: `drift_io_open` calls `open()`, `drift_io_read` calls `read()`,
  `drift_io_write` calls `write()`, `drift_io_close` calls `close()`, all directly on the calling thread. None of
  them checks whether it is on a VT or submits to the pool.
- `stdlib/std/io/io.drift`:
  - `_file_open` (reached from `FileBuilder.build`) loops on `thread.io_open(path, flags, mode)`. `flags` is built
    from `FILE_READ_ONLY`/`FILE_WRITE_ONLY`/`FILE_READ_WRITE` + `FILE_CREATE`/`FILE_TRUNCATE`/`FILE_APPEND`; no
    `O_NONBLOCK`. Its `EAGAIN` branch parks with `_park_main_thread_io` (a timed `vt_park_until` slice), not on the pool.
  - `_file_read` / `_file_write` (from `ConfiguredFile.read`/`write`) require a VT (`IO_ERROR_KIND_REQUIRES_VTHREAD`
    otherwise), call `thread.io_read`/`io_write` inline, and on `EAGAIN` park on the reactor (`_block_on_io`). The
    fd is never set nonblocking, so for a regular file (and for the FIFO stand-in) the syscall simply blocks the
    carrier; the `EAGAIN` path is unreachable for these fds.
  - `_file_close` calls `thread.io_close` inline (close can block on NFS flush).
  - `file_from_fd` (`@test_build_only`) wraps an arbitrary fd in a `File`; `stdin()/stdout()/stderr()` and their
    builders set the std fds nonblocking and use the `InputStream`/`OutputStream` reactor path, not `ConfiguredFile`.
- Pool: `lang/language_runtime/posix/blocking_pool.h` (job/refcount protocol), `thread_runtime.c`
  (`DRIFT_BLOCKING_POOL_WORKERS 4`, `DRIFT_BLOCKING_POOL_QUEUE_LIMIT 64`, `drift_blocking_submit`). Consumers today:
  DNS `getaddrinfo` (`drift_net_connect`) and `drift_fs_read_dir` (`fs_runtime.c`).
- `std.fs.read_to_bytes` / `read_to_string` (`stdlib/std/fs/fs.drift`) open with `io.file_builder(...).build()`
  and read with `ConfiguredFile.read` in `_read_all_capped`, then `f.close()`. Their doc comments say "each chunk
  read parks the calling virtual thread on the shared blocking pool" and timeout/cancel/saturation surface "where
  the runtime distinguishes them". **Confirmed false today:** nothing on that path reaches the pool; it inherits
  this defect for open, every chunk read and close.

## Root cause

- **Confirmed:** the regular-file syscalls run inline on the carrier (above). A regular-file fd cannot use the
  reactor path: `O_NONBLOCK` has no effect on regular files and `epoll_ctl` rejects them (`EPERM`), so they never
  return `EAGAIN` and readiness is meaningless. Only the blocking-pool mechanism can satisfy clause 1 for them.
- **Inferred:** the reactor `EAGAIN` branches in `_file_read`/`_file_write` were written for fds a caller made
  nonblocking (e.g. via `file_from_fd`); for anything `FileBuilder` opens they are dead code.
- **Confirmed:** the FIFO cases block in exactly the same functions a stalled NFS/FUSE regular file would
  (`drift_io_open` → `open`, `drift_io_read` → `read`, `drift_io_write` → `write`); the FIFO only supplies the wait.

## Scope notes

- **Confirmed:** `std.net` and `std.fs.read_dir` conform (out of scope).
- **Open:** whether `ConfiguredFile` on a non-regular path (FIFO, char device, socket path) should go to the reactor
  after the fix or stay on the pool; `PLAN.md` proposes keeping `ConfiguredFile` on the pool for everything it opens
  and reserving the reactor for fds that are already nonblocking. The repro passes under either choice: a parked
  VT, wherever it parks, prints `live`; the write case accepts a partial write.
- Refactor-trigger scan: see `PLAN.md`.

## Evidence files (Job attachments, not in the tree)

`runxfail-base.log`, `control-positive-path.py`, `control-positive-path.log`, gate logs on base and candidate.
