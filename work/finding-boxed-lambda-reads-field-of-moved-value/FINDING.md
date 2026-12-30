# Finding: a boxed lambda may read a field of a value that was moved

LANGUAGE_BUG (use after move accepted), resolved in 0.41.0 (see `PROGRESS.md`). Met while fixing `work/finding-nested-lambda-use-not-captured`; independent of it. Repro: `repro.drift` next to this file.

- **Observed** on 23f45471 and unchanged by that fix: after `take(move g)`, `run(| | => g.n)` compiles and reads the emptied value (0). The immediate lambda `(| | nothrow => g.n)()` is rejected, `cannot borrow from moved or uninitialized 'g'`.
- **Inferred:** the capture of a bitcopy field is turned from a move into a copy of the field (`capture_discovery.py`, `is_copy_projected_field`), and the borrow checker does not check a copy of a part as a read of the root.
