# Finding: std.fs.read_to_bytes / read_to_string make one pool hop per chunk

Parent context: the 0.37.0 std.io pool change (`doc/history.md`, entry 0.37.0; owner ruling 2026-12-22: follow-up Job,
not part of Job 004).

- **Confirmed:** `read_to_*` open, read in 64 KiB chunks and close through `std.io` `ConfiguredFile`
  (`_read_all_capped` in `stdlib/std/fs/fs.drift`). After Job 004 each of those is one blocking-pool job.
- **Inferred:** a 10 MiB file costs ~162 pool hops (open + 160 reads + close) on a 4-worker pool shared with DNS
  and `read_dir`, raising saturation risk under concurrent readers.
- **Proposed:** a `READ_ALL` op kind of Job 004's file-op intrinsic: open + read up to `max_bytes` + close in one job
  (like the read_dir walk), with its own cap and error-precedence tests.

Brief (JOB.md) to be written when this Job is scheduled (after Job 004 lands).
