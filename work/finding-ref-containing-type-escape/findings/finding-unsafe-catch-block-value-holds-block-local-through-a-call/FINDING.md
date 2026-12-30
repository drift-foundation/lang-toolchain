# The value of an `unsafe` expression or a `catch` arm holds a local of the block when a call hands the reference back

Parent: `work/finding-ref-containing-type-escape` (N1). Found by the implementer of Job 01W while walking the
table the fifth review asked for (cell "declared into a local", own local), 2026-12-29. LANGUAGE_BUG: yes (read
after free; `unsafe` is needed for one of the two forms, not for the `catch` arm).

## Observed

Compiler 0.41.0, ABI 23, normal lane, `--allow-unsafe`. The base `7354285e` accepts the program by a check-only
run; the Job 01W tree of the fifth correction accepts it by a check-only run and by a full build, and the binary
aborts (`run rc=134`, `fatal error: std.err:IndexError {"container_id":"std.containers:Array","index":0}`).

```drift
module main;
fn first(a: &Array<Int>) nothrow -> Optional<&Array<Int>> { return Optional::Some(a); }
fn head(o: Optional<&Array<Int>>) nothrow -> Int { match o { Some(p) => { return p[0]; }, None => { return 1; } } }
pub fn main() nothrow -> Int { val g = unsafe { val b = [42, 1, 2]; first(b) }; val c = [7, 7, 7]; return head(g) + c[0] - 7; }
```

The same value with the borrow written in the block (`unsafe { val b = [42, 1, 2]; Optional::Some(&b) }`) is
rejected: `the value of this block borrows 'b', which is dropped at the end of the block [E_BORROW_OUTLIVES_BLOCK]`.

## Confirmed

- The rule that rejects the second form is the borrow checker's (`lang/driftc/borrow_checker_pass.py`,
  `E_BORROW_OUTLIVES_BLOCK`). It follows loans written in the block; a reference that a call returns is not a
  loan for it. The history section of that rule ("The value of an `unsafe` block or a `catch` arm is part of
  the block") names this limit.
- The origin analysis (`lang/driftc/stage1/ref_origins.py`) knows that the value holds `b`: `_eval_inner` walks
  `HUnsafeExpr` and the arms of `HTryExpr` in a scope of their own, and the call goes through the summary of
  `first`. It reports the value only when it is assigned to an outer variable (store rule). A declaration
  (`val g = ..`) and a value handed straight to a call make no store.
- For a `match` arm the same gap is closed in Job 01W, fifth correction: `_FnPass._leave_block` is called where
  the arm's value leaves the arm's scope, and reports
  `the value of this block holds a reference to 'b', which does not outlive the block (MVP escape rule)`.

## Inferred

- Calling `_leave_block` for the result of `HUnsafeExpr` and for the result of each arm of `HTryExpr` closes
  this form too. A program the borrow checker already rejects would then get two messages.

## Open

- Whether both rules should report, or the borrow checker's rule should give way to the analysis for these two
  forms (one message, one owner of the rule).
- `lang/tests/driver/test_block_value_ownership.py` (64 programs run, 14 rejected) was not run with such a
  change: whether any of its valid programs has a value the analysis would take for a reference to a local of
  the block is not known.
