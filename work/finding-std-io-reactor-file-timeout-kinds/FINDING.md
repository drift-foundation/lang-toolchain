# Finding: reactor-class `std.io` files do not report `"timeout"` / `"cancelled"` as the spec requires

Found in review of the Job 009 candidate (0.37.0, std.io file IO off the carrier), 2026-12-22. Parent work:
`work/finding-std-io-regular-file-blocking/`.

## Spec (authoritative)

`doc/design/drift-stdlib-spec.md`, "Conformance status", `std.io` files bullet (owner-approved text, landed with
0.37.0): "Timeout, cancellation and saturation surface as `"timeout"`, `"cancelled"` and `"saturated"`; syscall
failures as `"errno"`." No exception for files on the reactor path.

## Observed (code reading, Job 009 candidate)

`stdlib/std/io/io.drift`, `_file_read` / `_file_write`, reactor and FIFO class (`io_class != _FILE_CLASS_POOL`:
FIFOs, pipes, sockets, character devices epoll accepts):

1. **Timeout kind.** On `EAGAIN` past the deadline they return `IoError(kind = "errno", code = IO_ERR_WOULD_BLOCK)`,
   not `"timeout"`. Pool-class files return `"timeout"` (ETIMEDOUT).
2. **Non-positive timeout.** `deadline <= 0` returns `"errno"`/`IO_ERR_WOULD_BLOCK` at once ("do not wait"); for
   pool-class files and for opens a non-positive timeout means "no deadline". The `ConfiguredFile` doc comment
   and the 0.37.0 history entry document this split.
3. **Cancellation (Inferred, unverified).** `_block_on_io` returns as soon as `thread.vt_is_cancelled() != 0`; the
   callers then retry the syscall, get `EAGAIN` again and call `_block_on_io` again. A cancelled VT therefore
   appears to spin until the deadline instead of returning `"cancelled"`. Needs a Drift-level repro.

## Confirmed facts for the fix

- `thread.reactor_wait_park(vt, deadline_ms)` accepts `deadline_ms <= 0` as "no deadline" (thread_runtime.c,
  `drift_reactor_wait_park`: the timer is only armed when `deadline_ms > 0`) and returns 2 when the VT is cancelled.
- `_block_on_io` itself returns immediately for `deadline_ms <= 0`; it is shared with the stream paths
  (`input_read`, `output_write`, ...), whose `"errno"`/`IO_ERR_WOULD_BLOCK` contract is not in scope.
