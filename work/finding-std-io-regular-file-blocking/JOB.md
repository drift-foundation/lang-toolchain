# Job brief: std.io regular-file IO blocks the carrier (repro + design)

This is the brief for the Baton Job that pins this defect and proposes its fix. The fix itself is a later Job,
with its own brief in this folder (`JOB-fix.md`, written after this Job is integrated).

## Background

Public stdlib IO must never block a virtual-thread carrier (`doc/design/drift-stdlib-spec.md`, "Stdlib IO
contract", clause 1; mechanism in `doc/design/drift-concurrency.md`, "Internal blocking boundary"). The stdlib spec
already lists the `std.io` regular-file APIs (open/read/write) as non-conforming, with a tracked follow-up: route
them through the shared bounded blocking pool, or document a justified exception.

Observed on e6a465a5 (revalidate, don't take on trust):

- `lang/language_runtime/posix/io_runtime.c`: `drift_io_open`, `drift_io_read`, `drift_io_write` call
  open/read/write directly on the calling carrier. `std.io` `_file_open` (`stdlib/std/io/io.drift`) and
  `ConfiguredFile.read`/`write` reach them through `thread.io_open` and siblings.
- `std.fs` `read_dir` already offloads to the shared pool (`fs_runtime.c`, `drift_blocking_submit`; pool in
  `lang/language_runtime/posix/blocking_pool.h`, 4 workers, 64-deep queue). It is the worked example.
- `std.fs.read_to_bytes` / `read_to_string` say in their doc comments that each chunk read parks the calling
  virtual thread on the shared blocking pool, but they open and read through `std.io` (`file_builder(...).build()`,
  `ConfiguredFile.read`), so that claim looks false today.

Repro idea (Proposed; choose another if better): a named FIFO with no writer makes open() block, and with a silent
writer makes read() block, the way a stalled NFS/FUSE file blocks the carrier. With that IO on a single-carrier
executor, a second virtual thread that should keep ticking makes no progress. The FIFO only stands in for a stalled
filesystem; the fix must not rely on FIFOs being pollable. `DRIFT_FS_TEST_STALL_MS` is std.fs's existing stall hook
and may be a better proxy for the fix Job.

## Deliverables

1. `lang/tests/driver/test_std_io_carrier_blocking.py`: shows a blocked std.io regular-file operation (at least
   open and read; write if it can be made to block portably) stopping another virtual thread on the same carrier.
   Each case is `pytest.mark.xfail(strict=True)` with a reason naming the defect (not this folder), so it reports
   XFAIL on base and the gate stays green; the fix Job removes the marks.
   - Evidence that each case fails on e6a465a5 for the stated reason (the other thread stalls), not for another
     one (compile error, wrong executor setup, the harness's own timeout).
   - Timeouts use `sanitizer_timeout()`. The test leaves no blocked process or FIFO behind.
2. `FINDING.md` in this folder: repro, observed baseline, code paths, root-cause evidence, labelled Observed /
   Confirmed / Inferred / Proposed / Open where it matters.
3. `PLAN.md` in this folder: the proposed design, routing std.io regular-file IO through the shared bounded
   blocking pool, or, if that proves wrong, a justified documented exception. It covers:
   - which operations move (open, read, write, close, other blocking file syscalls) and how a non-regular fd
     (pipe, socket, tty, stdin from `file_from_fd`) is told apart and kept on the reactor path;
   - the runtime boundary, following the read_dir pattern: one submit-and-park intrinsic, the job owns its
     buffers, refcount 2, abandon-safe on timeout/cancel; no per-syscall intrinsics;
   - timeout, cancellation and saturation behaviour, and the IoError kinds callers will see;
   - cost (a pool hop per call, 4 workers shared with read_dir and DNS) and batching or chunking of reads;
   - the effect on std.fs read_to_bytes/read_to_string and their doc comments;
   - the version and ABI consequence (expected: minor DRIFTC bump and DRIFT_RT_ABI_VERSION bump with the mismatch
     regression, per AGENTS.md) and what downstream must rebuild;
   - the `doc/refactor_triggers.md` scan result;
   - the fix Job's test plan: these XFAIL cases passing, plus positive, negative, timeout, cancellation,
     saturation and memcheck/ASAN cases.
4. `tools/baton/verify.sh` takes optional pytest paths as arguments and runs them in the same pytest invocation as
   its default set; with no arguments it behaves exactly as now. This Job's gate runs it with the new test file plus
   `lang/tests/driver/test_std_fs_read_dir.py` and `lang/tests/driver/test_std_fs_read_to.py`.

## Rules for this Job

- Change nothing else: no runtime, stdlib, compiler or existing-test change; nothing under `doc/` added or changed.
- Out of scope: the fix itself; `doc/design/drift-lang-spec.md`, `doc/design/drift-stdlib-spec.md`,
  `doc/design/drift-concurrency.md` and spec-change requests; std.net and std.fs read_dir (they conform); the team
  image; the full suite (the owner runs it); deploying or cutting a snapshot.
- Version (owner ruling): no DRIFTC bump and no `doc/history.md` entry; nothing shipped changes.
- Nothing in the tree may reference this folder.
- Gate: collected = executed, no skips; the new cases report XFAIL.
