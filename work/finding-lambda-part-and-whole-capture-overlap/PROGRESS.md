# Progress

**Closed: resolved** by the merge of overlapping uses in `stage1/capture_discovery.py` (0.41.0, ABI 23, no boundary change). The folder can be deleted after the merge.

## Claims re-verified on 72635a84

- Both reported programs are rejected with the overlap message and no position. Confirmed cause: one capture per place, merged only when both are borrows without a plain write or `&mut` borrow.
- **Also observed, the same cause:** one place used in two ways is rejected by two sister checks of `discover_captures`: `c = 3; return get(c);` ("uses both shared and mutable access"), `val q = look(g); return q + eat(move g);` ("mixes move and borrow/write uses"). An argument that is borrowed
  automatically counts as an explicit borrow there, so these are ordinary programs. The checks ignored the order in the body.

## Fix

- `_merge_overlapping_uses`: the uses of a part count as uses of the widest place used around it, and `_implicit_capture_kind` chooses one mode for all of them: move, else `&mut`, else `&`. It replaces `_covered_by_wider_capture`, the merge of borrows at the end, and the overlap check.
- The three conflict checks are gone. The body of a lambda is borrow-checked like a named function since 0.40.0, and that check knows the order. No lowering change was needed: a capture of the whole with uses of its parts in the body was already lowered (03F).
- Positions: `HVar` was asked for `span`, which it does not have (`loc`), and `HField` has no position; `_use_span` takes the position from the root. Only the errors of discovery use it (`first_use`). The position of the capture itself is as before: a plain read gives none, and existing tests pin that an escaping reference capture is then reported at the lambda.
- The merge comes before the mode is chosen for a nested lambda as well (review finding): the lambda around a boxed one with `s.n = 2; val q = s;` classified the read of `s` alone and moved `s`, so a later use of a Copy `s` was `use after move`.
- One rule for every caller, with or without types (review finding), so `--emit-package`, which validates lambdas before type checking, accepts the same programs.
- **Owner decision, 2026-12-30:** approved. The existing case in `lang/tests/stage1/test_lambda_capture_discovery.py` that expected the removed message for `&mut s` next to `&s.f` is now `test_capture_discovery_merges_overlapping_mutable_captures`: no error, one `&mut` capture of `s`.

## Checks

- About 60 lambda bodies compared with the same body in a named function: same value or same error for every one. The accepted ones with boxed and nested lambdas and references were clean in a Valgrind scratch probe.
- Still rejected, as before and for other reasons: with `--emit-package`, a lambda that captures only a field (a documented limit); a boxed lambda that reads two parts and never the whole (`g.items.push(3); return g.items.len + g.n;`, move captures of projections), and a lambda that borrows and is passed to an `Fn0`-bounded parameter.

## Refactor triggers

`doc/refactor_triggers.md` scanned: no entry matches. The borrow-checker walker entries are about `borrow_checker_pass.py` and exclude capture analysis; "Carry implicit-move classification" and "Creation-site lifetime registration" need a wrong drop or a mis-routed capture slot, and this defect rejects programs. The file is unchanged.
