# Job brief: std.io file IO off the carrier (fix)

Baton Job 004. Read the whole folder first: `FINDING.md` (defect, code paths), `PLAN.md` (design), `fifo-probe/`
(Linux FIFO evidence). Revalidate everything against the source commit; you may disprove or narrow any claim here,
recording the evidence in `PROGRESS.md`.

## Owner rulings (2026-12-22)

1. **Design:** implement `PLAN.md` (one submit-and-park intrinsic, job owns its buffers and a `dup` of the fd,
   refcount 2, read_dir result-handle pattern, `"timeout"`/`"cancelled"`/`"saturated"`/`"errno"` kinds), except
   where this brief overrides it.
2. **FIFOs (overrides PLAN.md "Telling a non-regular fd apart", the blocking FIFO open and its "known limitation"):**
   opening a FIFO never occupies a pool worker. Linux-only, behind `__linux__`:
   - the pool open job `stat()`s the path first; for a FIFO it returns without opening, and the VT opens it with
     `O_NONBLOCK`;
   - **read end:** when `read()` returns 0 on a FIFO, poll the fd once with zero timeout. `POLLHUP` or `POLLIN`
     means a real end of file (read again if `POLLIN`); no event means no writer has come yet, so park on the
     reactor (it already wakes readers on IN/ERR/HUP) and read again when woken;
   - **write end:** `open(O_WRONLY|O_NONBLOCK)` fails with `ENXIO` while no reader exists; retry with timed parks
     (about 10 ms growing to 100 ms) until it opens or the deadline passes (`"timeout"`);
   - the program-visible behaviour stays as today's blocking open/read (waits for the peer), within the deadline.
   Evidence: `fifo-probe/probe.py` and its result (kernel 6.17; 20/20 checks). If Drift-level tests contradict it,
   stop and report with evidence; the owner decides again (no fallback is pre-approved).
3. **Non-Linux:** out of scope. Do not regress non-Linux builds; do not claim conformance there.
4. **Not in this Job** (separate parked Jobs): std streams redirected to a regular file; a whole-file `READ_ALL`
   pool op for `std.fs.read_to_*` (they keep using `ConfiguredFile`, one hop per chunk).
5. **Spec text:** the two `doc/design/` edits below are approved exactly as written. Any other change under
   `doc/design/` needs a new owner approval: stop and ask.
6. **Existing tests** you may change: `lang/tests/driver/test_std_io_carrier_blocking.py` (remove the three xfail
   marks; scale its 500 ms compute-join deadline for sanitizer/valgrind lanes) and
   `lang/tests/driver/test_abi_version_stamp.py` (mismatch regression for the new ABI). No other existing test.

## Deliverables

- Runtime (`lang/language_runtime/posix/`): the file-op job and intrinsic, FIFO handling per ruling 2,
  `drift_io_open` deleted (pre-1.0: one contract, no shim). `io_read`/`io_write`/`io_close` stay for reactor paths.
- Stdlib: `stdlib/std/io/io.drift` (`_file_open`, `_file_read`, `_file_write`, `_file_close`, `File` class field),
  `stdlib/lang/thread.drift` (intrinsic), `stdlib/std/fs/fs.drift` doc comments (open and close are pooled too;
  file position after an abandoned chunk read is unspecified). `std.io` doc comments state the kinds, the pooling,
  the FIFO behaviour and that the file offset after an abandoned read/write is unspecified.
- Compiler: whatever the intrinsic needs in `lang/codegen/llvm/llvm_codegen.py` (follow `fs_read_dir`).
- Version: `DRIFTC_VERSION` minor bump (0.36.x → 0.37.0) and `DRIFT_RT_ABI_VERSION` 22 → 23 in `lang/versions.py`;
  `doc/history.md` entry with what changed for users and the rebuild note (new ABI: rebuild everything).
- Re-scan `doc/refactor_triggers.md` at start (PLAN.md found none); record the result in `PROGRESS.md`.
- `PROGRESS.md` in this folder (implementer-owned).

## Tests (new file(s) under `lang/tests/driver/`, plus the two edits in ruling 6)

1. The three carrier-blocking cases pass (marks removed), in the normal lane and under the sanitizer timeout scale.
2. FIFO cases from the probe, at Drift level, on a single carrier: read end with no writer yet waits (no fake EOF)
   and the compute VT runs meanwhile; late writer's data is read; writer came and left without data → EOF; writer
   wrote and left → data then EOF; write end with no reader waits, then succeeds when a reader opens; write end with
   no reader times out with `"timeout"` and holds no pool worker (a following `read_dir` is not saturated).
3. Positive regular-file round trips (VT; open/close also from main): create, write, read, append, truncate, EOF,
   reads larger than one chunk.
4. Negative: ENOENT, EACCES, EISDIR, read after close; read/write from main → `"requires_vthread"`.
5. Timeout, cancellation and saturation with a stall hook (extend `DRIFT_FS_TEST_STALL_MS` or add
   `DRIFT_IO_TEST_STALL_MS`): prompt `"timeout"`, `"cancelled"`, `"saturated"` (fill 4 workers + 64 queue with the
   worker-entry barrier, as the read_dir test does), recovery after the stall.
6. Abandon safety: time out a read and a write, drop/reuse the caller buffer, close, reopen another file onto the
   same fd number; no cross-file IO, no memory error.
7. `std.fs.read_to_bytes`/`read_to_string` carrier safety (stall hook, single carrier); existing
   `test_std_fs_read_to.py` stays green.
8. memcheck and ASAN variants for 5 and 6, following `test_std_fs_read_dir.py`'s conventions.
9. ABI mismatch regression for 23.

## Approved spec text

**`doc/design/drift-stdlib-spec.md`**, "Conformance status": replace the bullet that starts
"`std.io` **regular-file** APIs (`open`/`read`/`write`) — **non-conforming today**" (through "...for
slow/networked filesystems.") with:

```
- `std.io` files (`FileBuilder.build`, `ConfiguredFile.read`/`write`/`close`) —
  **conforms** on Linux: regular files, block devices and character devices the
  reactor cannot watch go through the bounded blocking pool, one job per
  operation; an abandoned operation never touches the caller's buffer or another
  file. Pipes, sockets and character devices the reactor can watch use the
  nonblocking reactor path. Opening a FIFO never occupies a pool worker: a read end
  with no writer yet parks the virtual thread until a writer arrives, and a write
  end with no reader waits until one opens or the deadline passes. Timeout,
  cancellation and saturation surface as `"timeout"`, `"cancelled"` and
  `"saturated"`; syscall failures as `"errno"`. The file position after an
  abandoned read or write is unspecified. On other targets these APIs do not meet
  clause 1.
- Standard streams (`stdin`/`stdout`/`stderr`) redirected to a regular file —
  **non-conforming today**: the stream path sets `O_NONBLOCK`, which has no effect
  on a regular file, so a stalling filesystem can block the carrier.
  **Follow-up (tracked).**
```

**`doc/design/drift-concurrency.md`**, "Internal blocking boundary":

- In "1. Pollable descriptors", replace "Used by `std.net` (TCP/UDP) and the socket paths of `std.io`." with:

```
Used by `std.net` (TCP/UDP), the socket paths of `std.io`, and `std.io` files that
are pipes, sockets or character devices the reactor can watch. On Linux a FIFO is opened nonblocking: a
read end with no writer yet parks on the reactor until a writer arrives, and a
write end with no reader retries with timed parks until one opens.
```

- In "2. Non-pollable operations", replace the paragraph starting "The two consumers of this pool today are" with:

```
The consumers of this pool today are `getaddrinfo` (DNS resolve, behind
`std.net` connect-by-hostname), `std.fs.read_dir`, and `std.io` file operations on
regular files, block devices and character devices the reactor cannot watch (open,
read, write and close, one job each). They share one pool; per-category fairness is a known limitation (a file or
directory stall can delay DNS and vice versa) tracked for a future slice. User code
calls the synchronous-looking API with an explicit deadline; the boundary keeps it
VT-safe.
```

## Rules

- AGENTS.md applies in full (LANGUAGE_BUG regression-first, boundary guardrails, ABI/version rules, no compat
  shims). Nothing in the tree references this folder; tests and doc comments stand alone.
- Gate: `sh tools/baton/verify.sh` plus the new and touched test files, plus `test_std_fs_read_dir.py`,
  `test_std_fs_read_to.py`, `test_abi_version_stamp.py`; collected = executed, no skips. The owner runs the full
  suite.
