# Finding: std streams redirected to a regular file block the carrier

Parent context: the 0.37.0 std.io pool change (`doc/history.md`, entry 0.37.0; it fixes `ConfiguredFile`/`FileBuilder` only;
owner ruling 2026-12-22 keeps the std streams out of it).

- **Confirmed (from that finding):** `stdin()/stdout()/stderr()` and their builders set the std fds `O_NONBLOCK` and
  use the `InputStream`/`OutputStream` reactor path. `O_NONBLOCK` has no effect on a regular file, and `epoll_ctl`
  rejects regular-file fds (`EPERM`).
- **Inferred:** a program run as `prog > /nfs/out.log` or `prog < /slow/in` blocks its carrier on every std stream
  write/read when the filesystem stalls; also open question how the reactor registration failure is handled today.
- **Open:** detect the fd type at stream creation (`fstat`) and route regular-file targets through the blocking pool
  (same file-op job as Job 004), or document an exception. Write ordering/flush semantics of stdout under the pool.

Repro, design and fix: to be written as JOB.md when this Job is scheduled (after Job 004 lands).
