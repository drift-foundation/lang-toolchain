# Finding: a lambda that changes a part of a value and also uses the whole is rejected

LANGUAGE_BUG (valid program rejected), **resolved** in 0.41.0 by one capture per place and its parts (`_merge_overlapping_uses` in `stage1/capture_discovery.py`), see `PROGRESS.md`. Found by the review of `work/finding-nested-lambda-use-not-captured`. Repro: `repro.drift` next to this file.

- **Observed** on 23f45471 and on the 0.41.0 candidate: `(| | nothrow => { g.items = [1, 2]; return look(g); })()` gives `overlapping lambda captures are not supported with mutable or move captures`, without a file or line. It should exit 2. `val q = d.n; return q + eat(move d);` in one lambda is rejected the same way.
- **Observed**, with `look(g)` in a nested lambda: 23f45471 compiles it and returns 0, a wrong value; the candidate rejects it like the single lambda.
- **Confirmed:** `discover_captures` (`stage1/capture_discovery.py`) makes one capture per place and merges overlapping ones only when they are borrows without a plain write or `&mut` borrow.
- **Proposed:** merge every overlapping capture into the widest place, by move if any part of the body moves it, else `&mut`; and give the diagnostic a position.
