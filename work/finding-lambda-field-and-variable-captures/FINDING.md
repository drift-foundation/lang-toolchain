# Finding: a boxed lambda that reads a field of one variable and a second variable is `unknown name`

LANGUAGE_BUG (valid program rejected), open. Met while testing `finding-leading-dot-argument-not-lowered`; independent of it.

- **Observed** on 7354285e: `repro.drift` is rejected, `unknown name 'a'`; it should exit 0. `| | => a.n` alone and `| | => b` alone compile.
- Related, **observed** on the 0.41.0 candidate only: `|q| => q + a.n + a.m()` (a field and the whole of one variable) is rejected with `overlapping
  lambda captures are not supported with mutable or move captures` although neither capture is mutable or a move.
  Resolved in 0.41.0: a value and its parts are one capture. The first item is still open.
- **Open:** the cause.
