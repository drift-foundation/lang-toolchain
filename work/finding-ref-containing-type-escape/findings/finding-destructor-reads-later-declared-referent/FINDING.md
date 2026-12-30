# A destructor reads a reference to a local that was declared later in the same scope

Parent: `work/finding-ref-containing-type-escape` (N1, store rule). Found by the review of Job 01W
(probe `r10_destructor_same_scope`), 2026-12-28. LANGUAGE_BUG: yes (read after free in safe code).

## Observed

Compiler 0.41.0, ABI 23, normal lane; the base `7354285e` and the 01W candidate both accept the program
(reviewer's run: compiles, `run rc=134`, `fatal error: std.err:IndexError`).

```drift
module main;
import std.core as core;

pub struct Guard { pub a: &Array<Int> }
implement core.Destructible for Guard { pub fn destroy(var self: Guard) nothrow -> Void { val n = self.a[0]; if n == 12345 { return; } } }
pub fn main() nothrow -> Int {
	val a = [9]; var g = Guard(a = &a);
	val b = [42, 1, 2]; g.a = &b;
	return 42;
}
```

Locals of one scope are destroyed in reverse order of declaration: `b` first, then `g`. `Guard.destroy` then
reads `g.a`, which points at the freed `b`.

## Confirmed

- The store rule of `lang/driftc/stage1/ref_origins.py` (`_FnPass._store`, `_outlives`) compares scopes only:
  a referent in the scope of the holder, or in an enclosing one, is taken to live long enough.
- Without a destructor on the holder the same program is valid: nothing reads `g.a` after `b` is gone.
  `var r = &a; val b = ..; r = &b;` must stay accepted.

## Inferred

- Only a holder whose destruction runs user code can observe the dead reference: a type with a
  `core.Destructible` implementation, by value at any depth (struct field, variant arm, array element), or an
  interface value, which may own such a type.

## Open

- Whether an interface-typed holder counts (it hides what it owns). Counting it rejects
  `var s: Speaker = ..; val later = ..; s = make(&later);`.
- Whether the same applies to a holder moved out before the scope ends (no destructor runs here).

## Added 2026-12-30 (seventh review of Job 01W, non-blocking observation `z04`): a temporary with a destructor

**Observed** (by the reviewer, on candidate `48aaccb4`; the base `7354285e` behaves the same): the same defect
class reached through a temporary instead of a re-pointed field.

```drift
pub struct Guard { pub t: &Tag, pub n: Int }
implement core.Destructible for Guard { pub fn destroy(self: Guard) nothrow -> Void { console.println(f"unguard {self.t.text}"); } }
fn guard(t: &Tag) nothrow -> Guard { return Guard(t = t, n = 4); }
fn pickh(o: &H, g: &Guard) nothrow -> &H { return o; }
// in main, with `val o = ..;` declared before:
val g = unsafe { val a = mk("a"); pickh(o, guard(a)) };
```

The value of the block is `pickh(o, ..)`, which holds `o` only, so the block rule has nothing to report. The
temporary `guard(a)` is made by the value of the block and therefore lives on in the surrounding scope
(existing behaviour, pinned by `lang/tests/driver/test_block_value_ownership.py`); it holds `&a`, and `a` ends
with the block. Its destructor runs at the end of the surrounding scope and reads `a.text` after `a` is gone:
exit 134.

**Inferred:** the rule that is missing is the one this finding asks for, a referent must outlive every value
with a destructor that reads it, here for a temporary whose scope (`_value_scope` in
`lang/driftc/stage1/ref_origins.py`) is wider than the scope of what it refers to. The analysis knows both
scopes at `_temp`; it does not compare them, because a temporary without a destructor that is never read again
is harmless and is the common, valid case (`val g = unsafe { first([42, 1, 2]) };`).

**Proposed** (one design, to be decided with the two open questions above): at `_temp`, when the type of the
temporary has a destructor and its origin holds a local whose scope ends before the scope recorded for the
temporary, report at the expression that makes the temporary.
