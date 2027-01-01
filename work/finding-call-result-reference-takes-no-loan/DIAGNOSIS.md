# Diagnosis: a reference that a call returns, or that a value holds, takes no loan

Source commit `5353365a` (compiler 0.41.0, ABI 24). Research only: no compiler, stdlib, test or specification file changed.
Labels: **Observed** (run here), **Confirmed** (read in the code), **Inferred**, **Proposed**, **Open**.

## Summary

- The finding still holds. LANGUAGE_BUG: safe code reads freed memory. Only the callback over a plain `&xs[0]` was fixed since.
- **One cause:** the borrow checker records a loan only for a few expression forms and only for bindings of type `&T`, `&mut T`
  or `Optional` of these. Everything else has no loan, so nothing can conflict with it.
- **Job 095 has the same cause.** `h.first()`, `h.view()`, `b.get()` are this finding with the receiver as the argument.
- **The missing fact exists since 01W.** The origin analysis computes, per function, which parameters the result derives from, and
  it runs before the borrow checker. The open question "which argument does the result borrow from" is answered by it.
- A prototype that uses it rejects every unsafe form of the finding and of 095, rejects nothing in the stdlib, and
  rejects 25 of 1159 e2e programs that must compile. 18 of them change a container while an iterator or range over it is kept.
- The analysis was made for escapes and is too weak for loans in two places: a reference reached through a `&mut` or a raw pointer inside
  the argument (section 4). Used as it is, it would leave a use after free open.

## 1. Repros

Programs: `repros/probes.py`, run with `repros/run_probes.py TREE OUT`; `repro.drift` also on its own.

- **main**: `5353365a`. **0.38**: commit `536088a8`, whose title records 0.38.0 as certified. Both were built from source here (CPython
  3.15.3, stdlib from source). The deployed 0.38.0 toolchain is not in the worker container and was not run.
- Each program borrows a 42, changes the owner, then reads. `NN` is the exit code; **freed** means valgrind reported an invalid
  read. An exit code after a freed read is arbitrary, also when it is 42.
- Changes: *assign* `xs = [1]`; *method* `xs.reserve(500)`, `d.pop_front(); d.push_back(5)`, `m.remove(k)`; *`&mut` call* `grow(xs)`; *move*
  `eat(move xs)`.

### The forms of the finding

| Form | Tree | assign | method | `&mut` call | move |
|---|---|---|---|---|---|
| `repro.drift`: `same(xs[0])` | main | 0 freed | | | |
| | 0.38 | 0 freed | | | |
| `val r = same(xs[0])` -> `&Int` | main | 0 freed | 0 freed | 0 freed | 0 freed |
| | 0.38 | 0 freed | 0 freed | 0 freed | 0 freed |
| the same -> `Optional<&Int>` | main | 0 freed | 0 freed | 0 freed | 0 freed |
| | 0.38 | 0 freed | 0 freed | 0 freed | 0 freed |
| `View(r = &xs[0])` | main | 0 freed | 0 freed | 0 freed | 0 freed |
| | 0.38 | 0 freed | 0 freed | 0 freed | 0 freed |
| `[xs.get(0)]` | main | 0 freed | 0 freed | 0 freed | 0 freed |
| | 0.38 | 0 freed | 1 freed | 1 freed | 1 freed |
| callback, `captures(copy r)`, `r = &xs[0]` | main | rejected | rejected | rejected | rejected |
| | 0.38 | rejected | 1 freed | rejected | rejected |
| callback, `captures(copy r)`, `r = same(xs[0])` | main | 0 freed | | | |
| | 0.38 | 0 freed | | | |
| `xs.range()`, then `v.len()` | main | 1 | throws | throws | 0 |
| | 0.38 | 1 | throws | throws | 0 |
| `it.next()` by hand on an array | main | 0 freed | 0 freed | 1 freed | 1 freed |
| | 0.38 | 1 freed | 1 freed | 1 freed | 1 freed |
| `d.at(0)` on `Deque` | main | 1 freed | 5 (new value) | 1 freed | 1 freed |
| | 0.38 | 1 freed | 5 (new value) | 1 freed | 1 freed |
| `d.get(0)` on `Deque` | main | 1 freed | 5 (new value) | 1 freed | 1 freed |
| | 0.38 | 1 freed | 5 (new value) | 1 freed | 1 freed |
| `m.get(k)` on `HashMap` | main | 129 freed | 0 (removed) | 124 freed | 155 freed |
| | 0.38 | 105 freed | 0 (removed) | 180 freed | 248 freed |
| `m.get(k)` on `TreeMap` | main | 42 freed | 42 (removed) | 42 freed | 42 freed |
| | 0.38 | 42 freed | 42 (removed) | 42 freed | 42 freed |
| `it.next()` on `HashMap`: a `HashMapItemRef` | main | 116 freed | 0 (removed) | 213 freed | 87 freed |
| | 0.38 | 44 freed | 0 (removed) | 47 freed | 34 freed |
| `for e in n.entries()` (`HashMapItemRef`), `e.value` | main | 97 freed | | 97 freed | |
| | 0.38 | 97 freed | | 97 freed | |

- `xs.range()` reads no freed memory: it keeps `&xs`, and its methods compare generations. But the check misses an assignment: the new array has
  the same generation, so the range goes on over the new array (exit code 1 is its length). After a move it sees an empty array.
- Controls: `val r = &xs[0]` and `xs.get(0)`. Main rejects all eight. 0.38 accepts `&xs[0]` with the method, and `xs.get(0)` with all
  four (fixed in 0.40). `Optional::Some(&xs[0])` and `[&xs[0]]` are rejected on main; 0.38 accepts the first in all four, the second with the method.
- A callback that captures a `View` by `move` is rejected on both, by the type checker and for another reason (it may not escape).

### The shape of Job 095

The brief of 095 is not in the source tree. This uses its title, "a method result that borrows its receiver keeps no loan".

| Form | Tree | assign | `&mut` call | move |
|---|---|---|---|---|
| `s.first()` -> `&Int`, `s.opt()` -> `Optional<&Int>`, `s.view()` -> `View`, `s.first_mut()` -> `&mut Int` | both | 1 freed (all four) | 1 freed (all four) | 1 freed (all four) |
| `b.get()` on `Box` | both | 1 freed | | 1 freed |
| `a.get()` on `Arc` | both | 42 freed | | 42 freed |
| `val g = st.push(42)` (`ScopeGuard`), then `st` moved away | main | | | accepted |
| `r = st.peek()`, read after the guard has popped the entry | both | aborts (SIGABRT) | | |

0.38 has no `ScopeGuard.depth`, so the third row has no result there.

### Which argument

| Program | Must be | main and 0.38 |
|---|---|---|
| `r = second(a[0], b[0])` (returns `b`), change `b` | rejected | 1 freed |
| the same, change `a` | accepted | 42 |
| `r = either(a[0], b[0], c)` (may return both), change `b` | rejected | 1 freed |
| `r = s.pick(k)`, `r = m.get(k)`, change the key `k` | accepted | 42 |

## 2. Cause (Confirmed)

`lang/driftc/borrow_checker_pass.py`:

- `_carried_loans` says what the value of an expression borrows. For a call it knows a constructor, a boxed lambda, the `iter` / `next` calls of a
  `for` loop, a built-in method marked `borrows_receiver` (`Array.get` only) and a result of type `Optional<&mut T>`. Any other call gives the
  empty set; its docstring says so.
- `_is_ref_binding_id` / `_is_ref_value_type` decide which binding can hold loans: `&T`, `&mut T`, `Optional` of these, and a binding made by a
  boxed lambda. For `val v = View(r = &xs[0])` the loans are computed and then dropped in `_check_bound_value`.
- Both are needed: `s.first()` fails on the first, `View(..)` on the second, `s.view()` on both.
- A store through a call (`ys.push(p)`, `keep(w, p)`) or into a field (`v.r = &ys[0]`) adds no loan to the variable that receives it.

## 3. Relation to 095, 01W (N1) and 010

- **095: same root.** Receiver or argument makes no difference in `_carried_loans`; both are a call it does not know. The prototype has one
  code path and rejects all forms of 095 with those of the finding. Two neighbours are *not* solved by loans on call results alone: a reference
  reached through a `&mut` or a raw pointer inside the receiver, and a guard whose destructor still uses the receiver (sections 4 and 5).
- **01W / N1: other rule, same fact.** N1 is a value that *leaves* the scope of its referent; 01W judges returns, stores and block values. Here the
  value stays, and the *referent* is changed, moved or freed first. 01W is not flow-sensitive and has no notion of "used
  later", so it cannot report this. `doc/history.md` lists it as not covered. But 01W computes the fact that is missing here.
- **010** (`work/finding-ref-containing-type-escape/DIAGNOSIS.md`, section 4, A1) foresaw it: "The origin analysis below yields the missing fact
  (binding to borrowed places), so do it next", and "widening `_is_ref_binding_id` alone would not help". Both confirmed here. One
  correction: the analysis yields it for calls, except for section 4.
- **Ruling Q2 for 01W** (a result that may borrow from several parameters borrows from all of them) already decides `either(..)`.
- **Order of passes (Confirmed):** `analyze_ref_origins` runs before the borrow checker in both flows of `driftc.py` (`main`, and
  `compile_stubbed_funcs`), and packages carry the summaries (`origin_summaries`).

## 4. Where the origin summary is too weak for loans

A summary names the result by `A(i)`, "points where argument `i` points", or `B(i)`, "holds references copied out of what argument `i`
points at". For `B(i)` a loan on the argument itself is not needed when a shared reference was copied out (`LocatedCursor.child`). It is
needed in two cases, which `B` does not tell apart:

| Program (accepted today; `x_` probes) | Result on both trees | Why `B` is not enough |
|---|---|---|
| `W { m: &mut Array<Int> }`; `r = w.cur()` returns `&self.m[0]`; `w.reset()` sets `*self.m = [1]`; read `*r` | 1, freed | the array is reached through the `&mut` in `w`, so `w` can change it |
| `r = rt.downcast(b)`; `b = rt.type_box(1)`; read `r` | 1, freed | the value is behind a raw pointer that `b` owns |
| `r = g.get_mut()` on a `MutexGuard`; the guard is moved away and unlocks; `*r = 41` | writes without the lock | the pointer is valid only while the guard lives |
| `r = g.peek()` on a `ScopeGuard`, stored outside the guard's block; read after the pop | aborts (main only; 0.38 has no such method) | reached through the `&mut` in `g` |

- **Inferred:** the last one is also an escape that 01W misses. With `A(0)` in the summary its store rule would reject `r = g.peek()`.
- **Observed:** of the 137 stdlib functions that return a value with a reference, the public ones with several reference parameters derive the result
  from the receiver only. None borrows from a key or a path. `MutexGuard.get_mut`, `mutex_guard_get_mut`, `downcast`, `expect_downcast`,
  `ScopeGuard.peek` / `peek_mut` / `push` and the `next` methods have `B` without `A`. The registry functions (`get`, `expect`, ..) have
  only "a raw pointer of unknown origin": no rule about arguments can cover them.

## 5. Prototype: what each rule rejects

`repros/prototype.diff`, applied to a scratch copy (about 200 lines, not meant for the tree). A binding whose type can hold a reference holds loans;
a call result takes the loans of the arguments that the rule names; a store through a call or into a field adds loans to the variable.

- **Summary:** the arguments named by the origin summary.
- **Summary + tie:** also the argument itself when the reference came through a `&mut` or a raw pointer in it (section 4).
- **Signature:** the receiver if it is a reference, else every argument that can hold a reference.
- **Union:** every argument that can hold a reference.
- **+ destructor:** a variable whose destructor can read a reference holds its loans until it is destroyed or moved.

| Observed (check only) | Base | Summary | Summary + tie | Signature | Union | Summary + destructor |
|---|---|---|---|---|---|---|
| Forms of section 1 that must be rejected and are not | all open ones | 0 | 0 | `range` only, see below | `range` only, see below | 0 (run with the tie) |
| The valid "which argument" programs rejected | 0 | 0 | 0 | 1 (`second`) | 3 | 0 |
| The four programs of section 4 still accepted | 4 | 4 | 1 (`g.peek()` stored) | 1 | 1 | not run |
| Stdlib places rejected (they are valid) | 0 | 0 | 0 | 16, and more without a line | the same | 1 |
| e2e programs that must compile, rejected (of 1159) | 0 | 25 | 34 | 31, see below | 31, see below | 28 |
| of these, iterator or range kept while the container changes | | 18 | 18 | 15 | 15 | 18 |
| of these, a value with a `&mut` field kept while its target is read | | 7 | 7 | 7 | 7 | 10 |
| of these, condition variables | | 0 | 9 | 9 | 9 | 0 |

- *Signature* and *Union* reject the stdlib, so their probes were checked and not built. The prototype does not see `Array.range()` under these two
  rules, because its recorded receiver type is not a reference; their corpus numbers are low by 3 programs for that reason.
- *Signature* gives a wrong answer for a method that returns something borrowed from another argument (`fn pick(self: &S, x: &Int) -> &Int { return x; }`). It is
  sound only if such a method is rejected where it is declared.
- **The 18** (`array_range_*`, `deque_range_*`, `hashmap_iter_*`, `hashset_iter_invalidate`, `treemap_iter_*`, `treemap_entry_invalidate`, `treeset_iter_*`,
  `iterator_invalidated_payload`) test the run-time check: `var r = arr.range(); arr.push(3); r.len()`. `for` loops are not affected (spec 8.3).
- **The 7** (`om_local_assign_token`, `om_match_bind_token`, `om_return_value_token`, `om_struct_ctor_token`, `result_ok_mixed_payload_arms_drop_ordering`,
  `result_ok_move_conn_source_drop_regression`, `result_ok_noncopy_binder_drop_ordering`) hold a value with a `&mut` field and read the counter behind it. Spec 1.3
  forbids that ("`&mut` forbids any other use while borrowed"). The first four are generated.
- **The 9** `condvar_*` keep `val v = g.get_mut();` across `cv.wait(g)`. The form `while not *g.get_mut() { cv.wait(g) .. }` is accepted (probe
  `ok_condvar_reborrowed`, compiled and run).
- **The destructor rule.** Without it: `val d = Reader(r = &xs[0], ..)`, last use of `d`, `xs = [1]`, and the destructor of `d` reads the freed
  array (probe `x_destructor_reads_freed`: freed on both trees, and accepted by *Summary + tie*). Its one stdlib place is
  `concurrent.drift:2377`: a lock guard in an inner bare block that has ended. **Inferred:** the prototype takes the scope of a bare block too wide.
- The programs in `examples/` and the 47 e2e cases of several files: under *Summary* no borrow conflict (two of these cases and one example,
  `maybe_uninit_local.drift`, fail before the borrow checker).
- Cost of *Summary*, checking a program that imports every std module: 12.5 and 12.6 s against 11.2 and 11.4 s.

**Not enumerated:** the Drift programs inside the Python tests, the e2e cases that expect an error, and downstream code.

## 6. Spec

- Section 1.3 forbids the change "while borrowed"; section 3.5 to 3.7 and 4.8 to 4.12 do not say what a returned reference, or a value that holds
  one, borrows. So the fix needs approved wording, not only code.
- Section 8.3 makes a change during iteration a run-time failure. The stdlib docs already promise more: `JsonNode.entries` says "the borrow
  checker rejects mutating the source while an iterator is live". It does not.
- `doc/effective-drift.md` still shows `shorter(a, b)`, which returns either argument, as valid. The compiler rejects it (010, A5).

## 7. Refactor triggers

`doc/refactor_triggers.md` was scanned. "Consolidate borrow-checker walkers": its second trigger, proper liveness in place of "conservative loan
retention" for a `&mut` owner, **fires (Inferred)**: when a match binder and a call result hold loans,
`_arm_binder_escapes`, `_expr_passes_binder_to_call` and the loan-keeping at the end of a match have nothing left to do. The fixing Job should remove them
or show why not. No other entry fits.

## 8. Limits of this research

- The prototype finds the facts of a call by the identity of the expression node. In one check of all probes, 11 look-ups found nothing and
  were taken as "no loan". A real fix must look up by call target and treat a missing fact as an error.
- 12 of its 44 conflicts under *Summary* have no source line (a value with `&mut` read inside an argument).
- It judges whole variables: a loan of a field of a value with references covers the whole value. No false rejection from that was seen.
