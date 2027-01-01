# Plan: loans for references that calls return and values hold

Evidence and numbers: `DIAGNOSIS.md`. Nothing is started. The four decisions come first; the spec wording needs approval before any code.

## Relation to Job 095

Same root: one defect, one fix. A receiver is one of the arguments; the borrow checker knows neither. **Do them as one Job.** If 095 must go
first, it has to use the rule of decision 1 for all calls, not a rule for receivers: that would be written twice, and the receiver rule
rejects valid stdlib code. 01W (N1) is not the same rule, but supplies the fact: see `DIAGNOSIS.md`, section 3.

## Decisions for the owner

### 1. Which arguments does a call result borrow from?

| Option | Gives | Costs |
|---|---|---|
| **A. What the function does** (origin summary of 01W) | exact: `m.get(k)` borrows `m`, not `k`; no stdlib conflict; already computed and in packages | the answer is not in the signature: a changed body can break a caller (true for 01W already) |
| B. The signature: the receiver, else every reference argument | visible in the signature | 16 or more stdlib places rejected; `second(a, b)` borrows both; a method that returns another argument must be rejected where it is declared |
| C. Every reference argument | simplest and sound | as B, and the key of `m.get(k)` stays borrowed |
| D. Written by the programmer (an annotation) | visible and exact | new syntax, every such function in the stdlib and downstream is annotated; not prototyped |

**Recommended: A.** It is also consistent with ruling Q2 for 01W: a result that may come from several arguments borrows from all of them.

### 2. A reference reached through a `&mut` or a raw pointer inside the argument

Example: `g.get_mut()` on a `MutexGuard`, `w.cur()` where `w` holds a `&mut Array`.

| Option | Gives | Costs |
|---|---|---|
| **A. The result also borrows the argument itself** | closes the use after free of `w.cur()` and of `rt.downcast`, and the use of a mutex value after the unlock | `val v = g.get_mut(); while not *v { cv.wait(g) .. }` is rejected: 9 e2e programs, and that pattern downstream. Write `while not *g.get_mut()` |
| B. Only for `&mut` | no condition-variable code changes | `rt.downcast` and the mutex value stay open |
| C. Not at all | nothing newly rejected | safe code still reads freed memory |

**Recommended: A.**

### 3. An iterator or range that is kept in a variable

`for` loops do not change: spec 8.3 leaves a change in the loop to the run-time check, but an item that is used after the change is rejected. Open is
`var it = m.iter(); m.insert(..); it.next()`.

| Option | Gives | Costs |
|---|---|---|
| **A. It borrows, like any other value** | one rule, no list of types; also catches `xs = [1]` under a range, which the run-time check misses | 18 e2e programs that test the run-time check no longer compile; spec 8.3 needs a sentence |
| B. Iterators and ranges are exempt, only what they hand out borrows | those tests stay | a marker for such types; assignment and move under a live iterator stay unnoticed |

**Recommended: A.** The run-time check stays, for `for` loops. Its tests must be rewritten with `for`, or expect the new error.

### 4. Does a destructor count as a use?

| Option | Gives | Costs |
|---|---|---|
| **A. Yes: a value whose destructor can read a reference borrows until it is destroyed or moved** | closes the freed read in a destructor; using a stack directly under a live `ScopeGuard` is rejected, as the 0.41 notes announce | 3 more e2e programs; one stdlib place to clear up first |
| B. No: it ends at the last use, as for a plain reference | fewer rejections | a destructor can still read freed memory |

**Recommended: A, as a second step**, because it can be added on its own. Until then the gap is stated in `doc/history.md`.

## Proposed spec wording (needs the owner's approval)

A new section 3.8, for decisions 1A to 4A:

> **What a returned reference borrows.** The result of a call borrows from an argument if it may hold a reference that the called function took from
> that argument. If it may come from several arguments, it borrows from all of them. An argument that cannot reach the result is not borrowed once the
> call has returned. If the reference was reached through a `&mut` or a raw pointer inside the argument, the argument itself is borrowed too.
>
> A value that holds references (a struct, a variant, an array, a closure, an iterator) borrows what they borrow, as the references themselves would.
> The borrow is exclusive if the value holds a `&mut`, otherwise shared. It lasts to the last use of the value or of anything taken from it; for a value whose destructor can read
> such a reference, to its destruction or move.

Section 8.3, one added sentence:

> This concerns the body of a `for` loop. An iterator kept in a variable borrows its container, so changing the container while the iterator is used later is a compile-time error.

## Work, after the decisions

**Step 1, one Job with 095: decisions 1 to 3.**

1. Regression first. Rejected, with message and position: every form of `DIAGNOSIS.md` sections 1 and 4, each with an assignment, a method, a `&mut` call and a
   move. Accepted, compiled and run: the `ok_` probes, a changed key, `second(a, b)` with `a` changed. The same with the stdlib as a package.
2. `stage1/ref_origins.py`: the summary must say when a reference was reached through a `&mut` or a raw pointer (`A(i)` beside `B(i)`, or a new atom), and the
   analysis must answer "what does this call borrow, what does it store where" for a call. Check whether `A(i)` makes 01W reject valid code.
3. `borrow_checker_pass.py`: a binding holds loans if `contains_ref` of its type is not NO; `_carried_loans` asks the analysis for every call; reading a
   field passes the loans on; a store by a call or an assignment adds loans to the variable. Remove the special cases this replaces
   (`borrows_receiver`, `_call_returns_optional_mut_ref`) if nothing else needs them. Keep `by_iterator` for `for` loops.
4. `driftc.py`: give the analysis to all borrow-checker runs (named functions, lambda definitions, hidden and stored lambda bodies, `compile_stubbed_funcs`).
   A call without an answer is an internal error, never "no loan": the prototype missed 11. Stored function bodies depend on
   `work/finding-stored-function-body-not-origin-checked`.
5. Diagnostics: a conflict in an automatically borrowed argument has no line today; give it the line of the argument.
6. Refactor trigger "Consolidate borrow-checker walkers": scan first. It probably fires; then the match-arm escape rule is replaced, not extended.
7. Existing tests: 34 e2e programs change (18 iterator, 7 `&mut` field, 9 condition variable; the four `om_*` come from a generator).
   **Each needs the owner's agreement.** The Python tests were not enumerated.
8. Enumerate the newly rejected code again with the real change, also downstream (`find_sites.py` in the folder of the array-mutator finding prints the places).

**Step 2: decision 4.** A variable for which `destructor_reads` holds keeps its loans to the end of its scope or its move. Look first at the scope of a bare
block (`concurrent.drift:2377`).

**Version.** Language acceptance changes, so a compiler minor, or the open 0.41.0 if it is not yet certified. No runtime boundary changes: the ABI stays 24. If the
meaning of `A(i)` / `B(i)` changes, packages built before must be rebuilt, which needs a payload version change unless 0.41 is still open.

**Not covered by any option:** references from the registries (`rt.get`, `rt.expect`), whose storage has no owner in the signature; raw pointers
handled in `unsafe` code.

## Tools

With `TREE` a copy of the source outside the checkout (`git archive 5353365a`, then `patch -p1 < repros/prototype.diff`, then `just runtime-libs`):

- `DRIFT_PROTO=summary python3 repros/run_probes.py TREE OUT [PREFIX..]`, also `elision` (the signature rule) or `union`; add `DRIFT_PROTO_TIE=1` or
  `DRIFT_PROTO_DROP=1` (the destructor rule). Without `DRIFT_PROTO` the tree behaves as the base.
- `python3 repros/corpus.py TREE OUT` checks the e2e programs in batches, each program as a module of one compile; about 7 minutes on 2 CPUs.
