# Progress

State: findings of the second review answered, awaiting review. Base 860e6b9e, version kept at 0.40.0, ABI 23.

## Refactor-trigger scan

No entry in `doc/refactor_triggers.md` matches: a receiver recorded as a read, control flow that was skipped, and borrows lost on
the way through a value are not a new escape rule or a lifetime extension for `&mut`. "Consolidate borrow-checker walkers" stays
valid: its walkers are the escape and reference-use collectors. Two of the hand-written ones (`_collect_ref_uses_in_expr`,
`_scan_for_local_consts`) were replaced by `iter_hir_walk`; the new `_carried_loans` works out what a value borrows, on loans.
Its second trigger (owner-borrow lifetime extension for `&mut`) is the closest: that extension is not made here, but the reviewer
may judge differently.

## Method matrix

Borrow checker verdict on a mutation while the borrow is live. "accepted" is the bug. With no borrow, or with one that has
ended, every method was and is accepted.

| Borrow state | 14 Array mutators, base | 14 Array mutators, now |
| --- | --- | --- |
| `val r = &xs[0]`, `val r = &xs` | **accepted** | rejected |
| `val r = &mut xs[0]`, `val r = &mut xs` | rejected | rejected |
| `val p = &mut xs; val r = &p[0]`, call on `xs` | **accepted** | rejected |
| `val o = xs.get(0)`, read after the call | **accepted** | rejected |
| `match xs.get(0) { Some(p) => { call; *p } }` | **accepted** | rejected |
| `for x in xs { call; *x }` | **accepted** | rejected |
| `f(xs[0], call)`, `f(xs.get(0), call)` | **accepted** | rejected |
| `&xs[0]` live, call in an `if` in a match arm | **accepted** | rejected |
| `&xs[0]` assigned to an outer reference in a match arm | **accepted** | rejected |

- The 14: `push` `pop` `insert` `remove` `swap_remove` `swap` `set` `clear` `reserve` `shrink_to_fit` `extend` `truncate`
  `remove_range` `range_mut`. The readers `get` `range` `len()` `cap()` `capacity()` `gen()` `dup` stay accepted while the
  array is borrowed `&`.
- Library containers, with `val r = &m` or `val r = &mut m` live: all 23 methods rejected, on the base and now. On the base the
  message for the seven that return Void (`push_back`, `push_front`, `Deque.swap`, the four `clear`) had no line.
  Deque `push_back` `push_front` `pop_back` `pop_front` `swap` `range_mut` `at_mut`; HashMap `insert` `insert_if_absent` `remove`
  `clear` `get_mut`; TreeMap `insert` `remove` `clear` `get_mut` `entry_mut`; HashSet and TreeSet `insert` `remove` `clear`.
- String has no mutating method. The containers other than Array are ordinary Drift types whose methods declare
  `self: &mut ..`; only Array has compiler-built-in methods. Their element references come from calls (`d.at(0)`, `m.get(k)`),
  which take no loan for any kind of change: `work/finding-call-result-reference-takes-no-loan`.
- In lambdas: `(| | => { xs.push(9); })()` with a live `&xs[0]` was accepted, the same body with `grow(xs)` was rejected.

## Change

The receiver loan:

- `call_contract.py`: `ARRAY_MUTATING_METHODS`, the one list. `call_resolver.py` uses it for the mutable-receiver check and
  marks the call (`HMethodCall.mutates_receiver`); `get` is marked `borrows_receiver`. The marks are left out of package payloads:
  the consumer type-checks the body again.
- `borrow_checker_pass.py::_method_call_param_layout` turns the mark into the receiver mode a declared `&mut self` method
  has. The loan is taken after the arguments, so `xs.push(xs.len)` and `xs.push(read(xs))` stay accepted.
- `capture_discovery.py`: a marked call captures its receiver `&mut`.
- Rejected alternative: wrapping the receiver in `HBorrow(is_mut)` as for declared methods. It triggers the type checker's
  "conflicting borrows in the same statement" on `xs.push(read(xs))` and `xs.remove(0) + xs.remove(0)`.

The borrows it is checked against (`borrow_checker_pass.py`), after the review:

- Control flow nested in an expression (match arms, arms of `try` expressions, `unsafe`) is a CFG of its own, checked by
  `_run_flow` with the same code as a function body. Its exits (next, break, continue, catch) join into the enclosing state.
  Before, an arm was a statement list in which `if`, loops, `try` and `assert` were ignored, and its loans were dropped at the end.
- Loans belong to reference values. `_carried_loans(expr)` gives the borrows a value carries (`&place`, an alias, a reborrow, a
  match or ternary, `Some(..)`, `xs.get(..)`), `_bind_loans` gives them to the binding. A place reached through a reference
  also carries what that reference borrows (`_loans_through_ref`), so `&p[0]` keeps `xs` borrowed without `p`.
- The iterator of a `for` loop holds the loans of what the loop runs over, marked `by_iterator`: they conflict with nothing, because
  spec 8.3 leaves a change during iteration to the run-time check. The item that `next` returns carries them without the mark
  (`_iterated_loans`, `_carried_loans`). `ast_to_hir.py` lost `HCall.origin` when it renamed a match arm's variables, so loops in arms were
  not recognized, by the type checker either; it keeps it now.
- `_hold_operand` keeps the loans that an operand's value carries until the call, constructor or literal is complete. `_hold_place` does it
  for a place located before the rest of the expression: an element receiver, the place of `mem.replace` / `mem.swap`, the array of an index.
  `xs[unsafe { xs.push(1); 0 }] = 8` and `mem.replace(xs[0], unsafe { xs.push(9); 5 })` wrote to freed memory (valgrind).
- Liveness (`_build_regions`) is computed per statement and follows `break`, `continue` and `catch`.
- Every expression node is visited: assert, cast, f-string, index, error constructor, map literal, `try` attempt.
- `TypedFn.copy_type_params`: `*r` with `T is core.Copy` in an `unsafe` block is a copy. Needed because the stdlib does this in
  code that the checker had skipped.
- A payload passed to a call keeps the matched value borrowed only if the signature can hold on to it
  (`_call_may_keep_reference`). Needed for `std/json`, for the same reason.
- `xs.push(*r)` with the last use of `r` in the argument is accepted (`_end_loans_of_read_arguments`).

Known limits:

- A diagnostic in an f-string hole has a line counted from the hole, for every phase, before this change too.
- Checking the borrows of a program that uses the stdlib takes about 1.2 s; it took 0.45 s.

## Newly rejected code

- In tree: none, and no Drift source was edited. How it was checked is in the table below.
- Downstream: **not enumerated; open until the owner runs it.** `drift-mariadb-client`, `drift-net-tls`, `drift-web` and
  `drift-workflows` are not in the worker container, so there is neither a site list nor a zero-site result here.
  `find_sites.py TREE... -- DRIFTC_ARGS` next to this file prints `file:line:column` for every conflict in a source tree and says
  when a tree could not be checked. `history.md` gives the edit per kind of site.

## Children (promote the open ones to `work/` before this folder is deleted)

| Finding | Status |
| --- | --- |
| `finding-borrow-checker-skips-nodes`: `if` / loops in match arms, operands of casts, f-strings, asserts | closed by this change |
| `finding-call-result-reference-takes-no-loan`: `d.at(0)`, `m.get(k)`, `f(p: &Int) -> &Int`, a struct holding a reference | promoted to `work/finding-call-result-reference-takes-no-loan`, diagnosed there, open; `xs.get(0)` fixed here |
| `finding-move-in-try-not-seen-by-catch` | open, new |
| `finding-array-mutator-argument-mutates-receiver`: `xs.push(grow(xs))` double free | promoted to `work/finding-array-mutator-argument-mutates-receiver` |
| `finding-lambda-destroys-borrowed-capture`: an immediate lambda destroys what it borrows | promoted to `work/`, fixed there |
| `finding-lambda-captured-array-reference`: a captured `&mut Array` is read as the array | promoted to `work/`, fixed there |
| `finding-interface-mut-method-takes-no-loan` | open |

## Verification

In the worker container (2 CPUs), CPython 3.15.3, normal lane. Logs, junit files and a ledger with the source identity are in the
Job's attachments. All rows are of the current state, after the second review.

| What | Collected / passed / failed / skipped | Time |
| --- | --- | --- |
| Gate: `sh tools/baton/verify.sh lang/tests/driver/test_array_mutator_receiver_loan.py` | 75 / 75 / 0 / 0 | 161 s |
| Gate on the base, default set | 57 / 57 / 0 / 0 | 64 s |
| The new test file on the base | 18 / 2 / 16 / 0 | 88 s |
| 89 test files on borrowing, moves, captures, `for`, match, arrays, packages | 477 / 477 / 0 / 0 | 2804 s |
| `lang/tests/codegen/e2e/runner.py` on 187 named cases, compiled and run | 187 / 187 / 0 / 0 | 1664 s |
| `assert_expr_text`, `assert_expr_msg_text` with `DRIFT_DEBUG=1` | 2 / 2 / 0 / 0 | 41 s |

- `test_map_literal_move_canonicalization.py` starts `./.venv/bin/python3`, which does not exist in the container; the 89 files ran in a
  copy of the tree with `.venv` linked.
- For the base, the test file needs the constant `ARRAY_MUTATING_METHODS`, which was added to a scratch copy.

New rejections were searched for with `driftc --test-build-only`:

| Sources | Result |
| --- | --- |
| 1075 single-file e2e cases that must compile | all accepted |
| 56 multi-file e2e cases | no borrow error; 2 do not parse |
| 31 `examples/` directories and files, `--allow-unsafe`, on base and now | same result on both |
| 63 programs in `issues/`, `tools/` and `work/` | one new rejection: the repro of this bug in `finding-open-bug-recheck` |
| 1541 Drift programs embedded in Python tests | 865 accepted, 31 borrow errors, the same on the base; 645 stop before the borrow checker |

- `examples/maybe_uninit_local.drift` does not type-check, on the base either, so the borrow checker does not reach it.

Not run here, for the owner:

```
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize array_mutate_after_borrow_ends array_mutate_across_control_flow array_push_while_element_borrowed_rejected
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize array_mutate_after_borrow_ends array_mutate_across_control_flow array_push_while_element_borrowed_rejected
./run-all-tests.sh
```
