# Job brief: reactor-class std.io files report "timeout" / "cancelled" per spec

Read `FINDING.md` first and revalidate it against the source commit; record evidence and any disagreement in
`PROGRESS.md` (implementer-owned, in this folder).

## Owner ruling (2026-12-22)

Align with the approved spec text: every `std.io` file operation (`FileBuilder.build`, `ConfiguredFile.read` /
`write` / `close`) reports a passed deadline as `"timeout"` (code ETIMEDOUT) and a cancelled virtual thread as
`"cancelled"` (code ECANCELED), whatever the file's class. A non-positive timeout means "no deadline" for every
file class. No change to `doc/design/`.

## Scope

- `stdlib/std/io/io.drift`: the reactor/FIFO-class paths of `_file_read` and `_file_write` (and the FIFO read's
  no-writer-yet wait). Use a file-specific wait (or a parameter) so the stream paths (`input_read`,
  `output_write`, `_block_on_io` callers) keep their current `"errno"`/`IO_ERR_WOULD_BLOCK` contract unchanged.
- Doc comments: `ConfiguredFile` (drop the reactor-class exception and the "do not wait" meaning) and any other
  file doc comment that states it.
- `doc/history.md`: amend the unreleased 0.37.0 entry (no new version: 0.37.0 is not released; ABI stays 23).
- Runtime C changes only if the revalidation shows they are needed; say why in `PROGRESS.md`.

## Tests (new file `lang/tests/driver/test_std_io_reactor_file_kinds.py`; existing tests unchanged)

Use a FIFO (reactor class) and, where simple, a pipe via `file_from_fd`, on a single carrier:
1. Read with no writer data past a short timeout → `"timeout"`, returned promptly (bounded by
   `sanitizer_timeout`), and a compute VT kept running meanwhile.
2. Write to a full pipe/FIFO past the timeout → `"timeout"`.
3. Cancelling a VT blocked in a reactor-class read → `"cancelled"` promptly, no spin until the deadline (assert
   elapsed time well below the deadline).
4. Timeout 0: a read waits for a late writer and returns its data (no immediate `IO_ERR_WOULD_BLOCK`).
5. Stream paths unchanged: one regression that `input_read` (or `ConfiguredInputStream.read`) on a pipe still
   reports `"errno"`/`IO_ERR_WOULD_BLOCK` on timeout.
6. Pool-class behaviour unchanged (existing `test_std_io_file_pool.py` stays green).

If test 3 shows no spin today, say so in `PROGRESS.md` and keep the test as a regression.

## Rules

- AGENTS.md applies (spec authority, no compat shims, Baton Job text rule).
- Build all test artifacts and e2e fixtures under `$TMPDIR`, never inside the checkout (Baton counts every file
  in the checkout against its size ceiling).
- Gate: `sh tools/baton/verify.sh` plus the new test file, `test_std_io_fifo.py`, `test_std_io_file_pool.py`,
  `test_std_io_carrier_blocking.py`. Do not run valgrind/ASAN/UBSAN lanes or the full suite; list their exact
  commands in the handoff.
