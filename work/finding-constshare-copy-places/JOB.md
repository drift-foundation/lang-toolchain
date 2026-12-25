# Job brief: ConstShare is accepted wherever Copy is required (array/map literals, index reads, `copy x`)

Read `FINDING.md`. Log in `PROGRESS.md` (implementer-owned). AGENTS.md applies (regression first, no semantic
masking, Checker/Lowering Rules 1-3, refactor-trigger scan).

## Deliverable

1. **Regression first:** the crash repros from `FINDING.md` (array literal of a bare `ConstArc` local and of a bare
   derived-ConstShare struct; map-literal value) fail on the source commit.
2. **Crash fix:** a bare ConstShare binding read as an array-literal element or a map-literal value is duplicated
   with `const_share()`, like every other value-flow slot. Fix it where the wraps are installed
   (`_walk_implicit_cs`), recorded in HIR (Rule 1). Check the walker for any other container slot with the same gap
   (tuple-like constructors, nested literals, literal inside a call argument) and list what you found.
3. **ConstShare accepted where Copy is required** (spec below): array-literal element type (`[c, c]`,
   `[move c]`, `[core.const_arc(5)]`), index read `val a = xs[0]` (duplicate via `const_share()`), and `copy c`.
   The source binding stays usable after `[c]`, `xs[0]` and `copy c`. `Arc<T>` and other non-Copy, non-ConstShare
   types keep today's errors.
4. **Wrong diagnostic:** `[move c]` / `[core.const_arc(5)]` must not report "zero-sized element types". Confirm or
   disprove the `_is_zero_sized_type` hypothesis in `FINDING.md` and fix the predicate at its root.
5. **Spec:** apply exactly the five edits below (owner-approved 2026-12-24); change nothing else in the spec.
6. **Tests:** driver negatives and positives for each place; compile-and-run companions (Rule 3) proving each
   duplicate is an independent owner: the source stays usable, each owner drops once, the shared value is freed
   when the last owner drops (count it, e.g. a `ConstArc` of a frozen struct observed through a drop-counting
   path or the existing ConstArc test helpers). Negatives: `[a]` with `a: Arc<Int>` and with a Destructible
   struct still rejected with "use move".
7. **Version:** 0.40.0 (soundness batch; extend its existing `doc/history.md` entry, do not open a second one).
   `DRIFT_RT_ABI_VERSION` stays 23 unless you find a boundary change. Migration note: none required; code that
   was rejected or crashed now compiles.

## Approved spec edits (apply verbatim)

**§4.3, replace the first paragraph after the heading with:**

> `Copy` is a marker trait defined in `std.core` (not auto-preluded). Use a qualified trait name
> (`std.core.Copy`) or import the module when writing trait requirements. A type is `Copy` when the compiler
> may duplicate its values implicitly at duplication points. Duplication must be:
>
> - **O(1):** its cost is fixed by the type (a fixed-size copy plus a fixed number of reference-count
>   retains) and never depends on lengths, counts or contents known only at run time. O(1) promises
>   predictability, not cheapness.
> - **Observationally independent:** nothing done to one duplicate, including dropping it, is visible through
>   another. Duplicates may share storage only if that storage is `Frozen` (deeply immutable) and every
>   duplicate owns it through a reference count. `String` is `Copy` on these terms: its retain/release runs
>   under the hood. `Arc<T>` is not: its owners observe each other's writes, so a second owner is made with
>   `share x` (§1.3.1).
>
> The internal `BitCopy` predicate still controls memcpy fast paths.
>
> **`ConstShare` values are duplicated the same way.** A `ConstShare` type (`std.core.shareable`) has only
> fields that are `ConstArc<U>` with `U: Frozen`, other `ConstShare` types, or `Frozen` `Copy` scalars; the
> compiler derives the trait and it is never written by hand. Such a type meets the guarantee above, so
> wherever this specification requires `Copy` for an implicit duplicate, an element, an index read or a
> `copy x`, a `ConstShare` value is accepted as well and is duplicated with `const_share()`.

**§1.3 rules, `copy x` bullet:** "for `Copy` types only" → "for `Copy` and `ConstShare` types only (§4.3)".

**§4.4:** "It fails at compile time if the operand is not `Copy`." → "It fails at compile time if the operand
is neither `Copy` nor `ConstShare` (§4.3)."

**§12 restriction bullet:** "non-empty array literals require `T` to be `Copy`." → "non-empty array literals
require `T` to be `Copy` or `ConstShare` (§4.3); a bare named element is duplicated, not moved."

**§12 indexing bullet:** "Direct indexing (`arr[i]`) is **Copy-only**; for non-`Copy` elements, use `get` or
borrow the indexed place." → "Direct indexing (`arr[i]`) requires `Copy` or `ConstShare` elements (§4.3); for
other elements, use `get` or borrow the indexed place."

## Verification

`sh tools/baton/verify.sh` plus the specific new/changed test files. No directory sweeps; list the e2e cases and
sanitizer commands for the owner in the handoff.

## Out of scope

Copy + Destructible (decision 3), scalar-only structs move-only by default (decision 4), stdlib handle types
(decision 5), `xs.push(h)` moving a bare non-Copy name (separate observation from 00M).
