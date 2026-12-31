#ifndef DRIFT_FS_RUNTIME_H
#define DRIFT_FS_RUNTIME_H

#include <stdint.h>

#include "string_runtime.h"

/* Directory-walk backing `std.fs.read_dir` (POSIX), VT-safe by offload.
 * (The `std.io` file operations further down share the result-handle table.)
 *
 * The ENTIRE walk — opendir, the readdir enumeration, per-entry UTF-8
 * validation, fstatat(..., AT_SYMLINK_NOFOLLOW) classification, and closedir —
 * runs on ONE job on the shared blocking-syscall pool (posix/blocking_pool.h)
 * while the calling VT is parked, so a stalling NFS/FUSE/autofs directory can
 * never block a carrier thread.  Only drift_fs_read_dir touches the filesystem;
 * every drift_fs_result_* accessor is a pure in-memory read of the already
 * materialized snapshot and is safe to call on a carrier.
 *
 * drift_fs_read_dir returns a result handle >= 1 (a snapshot OR a resolved
 * error, query via the accessors), or a frozen negative sentinel.  The sentinels
 * are distinct so callers can tell runtime conditions apart from a filesystem
 * errno:
 *   -1  ENOMEM (allocation failed; no handle)
 *   -2  saturation (blocking-pool queue full -> backpressure; no handle)
 *   -4  timed out (deadline fired before completion; abandoned; no handle)
 *   -5  cancelled (the VT was cancelled; abandoned; no handle)
 * On -4/-5 the worker keeps the snapshot and frees it when its syscall finally
 * returns.  Negative sentinels carry no handle and need no free.
 *
 * deadline_ms is an ABSOLUTE monotonic-millisecond deadline (thread.now_ms() +
 * timeout), or 0 for no deadline. */

int64_t drift_fs_read_dir(DriftString path, int64_t deadline_ms);

/* Result status: 0 ok (snapshot present) / 1 errno error / 2 invalid-utf8. */
int64_t drift_fs_result_status(int64_t handle);

/* errno (status 1) or EILSEQ (status 2). */
int64_t drift_fs_result_errno(int64_t handle);

/* Entry count (status 0). */
int64_t drift_fs_result_count(int64_t handle);

/* UTF-8-validated name of entry `idx` (fresh DriftString, owned by Drift). */
DriftString drift_fs_result_name(int64_t handle, int64_t idx);

/* FileKind code of entry `idx`: 0 File / 1 Dir / 2 Symlink / 3 Other / 4 Unknown. */
int64_t drift_fs_result_kind(int64_t handle, int64_t idx);

/* Release the VT's stake on the result; frees the snapshot when the last
 * stake drops.  Returns 0. */
int64_t drift_fs_result_free(int64_t handle);

/* Test-only: count of directory walks that have entered a pool worker.  Used as
 * a worker-entry barrier in the saturation regression. */
int64_t drift_fs_test_walk_entries(void);

/* ---- std.io file operations (POSIX) ----------------------------------------
 *
 * drift_fs_file_op is the single submit-and-park entry for `std.io` files
 * (`FileBuilder.build`, `ConfiguredFile.read`/`write`/`close`).  `op`:
 *   1 OPEN        path, flags, mode.  Pool job.  On Linux it stat()s the path
 *                 first; a FIFO is NOT opened (value -1, class FIFO) so a
 *                 worker never waits for a FIFO peer.  Otherwise open() then
 *                 classify the fd (see class below).
 *   2 READ        fd, len.  Pool job reading up to len bytes into a job-owned
 *                 buffer; copy out with drift_fs_result_copy_into.
 *   3 WRITE       fd, buf, len.  The len bytes at buf are copied into the job
 *                 at submit; one write() of them.  Value = bytes written.
 *   4 CLOSE       fd.  Pool job closing fd (EINTR counts as closed); inline
 *                 for an fd of class 1 or 2, whose close does not wait.  The
 *                 reactor watch, if any, is dropped first, on the caller.
 *                 Uses the fd's close reservation (below).
 *   5 FIFO_OPEN   path, flags, mode.  Inline (never pooled): open() with
 *                 O_NONBLOCK added.  A FIFO write end with no reader fails with
 *                 ENXIO; the caller retries with timed parks.
 *   6 FIFO_PROBE  fd.  Inline poll(POLLIN) with zero timeout; value = mask
 *                 1 IN, 2 HUP, 4 ERR (tells a FIFO's real end of file from
 *                 "no writer has come yet" after read() returned 0).
 *   7 CLASSIFY    fd.  Inline classification of an fd the caller already
 *                 holds (value = fd).
 *   8 RELEASE     fd.  Closes fd for a caller that wants no result: the
 *                 runtime takes over the descriptor and the caller must not
 *                 use the number again.  Never parks, allocates or waits, and
 *                 is never refused for a full pool, so it may be called from a
 *                 destructor on any thread, a carrier included.  Uses the fd's
 *                 close reservation.  The error of the close is lost.  Returns
 *                 0 (taken over) or -6 (no reservation: nothing was done).
 *                 Only when the process exits and no carrier is left does it
 *                 close inline.
 *
 * Close reservation.  A successful OPEN, FIFO_OPEN or CLASSIFY that returns an
 * fd has already allocated the job that will close it, and keeps it until CLOSE
 * or RELEASE takes it; and it has made sure that the pool has a worker to run it.
 * So a lack of memory or threads fails the open (-1; CLASSIFY then leaves the fd
 * to the caller, its flags included) and never the close.
 * There is one reservation per fd number; a refused CLOSE (-2) puts it back.
 *
 * READ and WRITE run on a dup of fd taken at submit (the job owns its fd and
 * its buffers), so an operation that runs after its caller abandoned it can
 * never touch the caller's memory or a file that later reuses the number.
 * Pool ops called off a VT run inline (refcount 1).
 *
 * Returns a result handle >= 1 (query with drift_fs_result_status / _errno /
 * _value / _class / _copy_into, release with drift_fs_result_free) or the same
 * negative sentinels as drift_fs_read_dir (-1 ENOMEM, -2 saturated, -4 timed
 * out, -5 cancelled).  deadline_ms is absolute monotonic ms, 0 = none.
 * CLOSE differs in two ways.  It returns 0, without a handle, if it closed the fd
 * but no result slot was free.  And for a reserved fd it is certain whether the
 * number is still the caller's: only after -2; after any other result it must not
 * be closed again.  (Without a reservation -1 can also mean that no job could be
 * allocated and nothing was closed.)
 *
 * File class (OPEN, FIFO_OPEN, CLASSIFY): 0 pool (regular files, block
 * devices, directories, character devices epoll refuses; every fd off Linux),
 * 1 reactor (made nonblocking; epoll can watch it), 2 FIFO (made nonblocking;
 * reactor path with the FIFO end-of-file probe). */
int64_t drift_fs_file_op(int64_t op, int64_t fd, DriftString path, void *buf, int64_t len,
                         int64_t flags, int64_t mode, int64_t deadline_ms);

/* fd (OPEN/FIFO_OPEN/CLASSIFY), byte count (READ/WRITE), 0 (CLOSE) or probe
 * mask (FIFO_PROBE); -1 for a handle that is not a file-op result. */
int64_t drift_fs_result_value(int64_t handle);

/* File class of an OPEN/FIFO_OPEN/CLASSIFY result. */
int64_t drift_fs_result_class(int64_t handle);

/* Copy min(value, cap) bytes of a successful READ into dst; returns the count
 * copied (0 for any other result). */
int64_t drift_fs_result_copy_into(int64_t handle, void *dst, int64_t cap);

/* Test-only: count of pooled file operations that have entered job_fn (a
 * worker-entry barrier for the saturation regression). */
int64_t drift_fs_test_file_op_entries(void);

#endif  // DRIFT_FS_RUNTIME_H
