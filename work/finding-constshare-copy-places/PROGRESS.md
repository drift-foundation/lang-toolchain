# Progress: ConstShare is accepted wherever Copy is required (0.40.0)

Implementer-owned. Source commit `eaaa51be` (0.41.0, ABI 23). Status: **revised after the second review, awaiting review**.

## Version: 0.40.0, as the brief says; the owner should confirm

`lang/versions.py` says 0.40.0 and the history section is in the existing 0.40.0 entry. ABI stays 23. The source commit said **0.41.0**, with
an open 0.41.0 entry that some thirty Jobs have extended, so this takes the version of the tree back. The first candidate kept 0.41.0 for that
reason; the review asked for the literal requirement. If the owner wants 0.41.0, it is one line in `lang/versions.py` and moving the
section up.

## First review

| # | Finding | Now |
|---|---|---|
| 1 | `xs[pos([a])].k` stored `a` without a share | the exemption by element *type* is gone; only the base of the projection is exempt, through `defer_value_use` |
| 2 | the rewrite resolved a name again after its scope was closed | `type_expr` answers for the nodes of the wrapped read from their recorded types (`_settled_expr_ids`) |
| 3 | replacing `copy v` lost the interface conversion | conversions keyed by the replaced node move to the call, for bare names and reads too |
| 4 | a later throw leaked the elements before it | the array waits in an owner slot whose length counts the stored elements; map literals likewise |
| 5 | `xs[0];` was rejected | duplicated and dropped, like `w.cfg;` |
| 6 | version | see above |

Found while testing these: `xs[i]` of a ConstShare element out of range aborted (the address of an element aborts), where a Copy element throws
`IndexError`. It throws now.

## Second review

Finding: `xs[0].consume()` with `xs: &Array<Cfg>`, and `r.cfg.consume()`, were still refused (`E_CONSUME_THROUGH_BORROWED_PROJECTION`): the gate asked for
Copy only. It lets a ConstShare receiver pass now; the call takes the duplicate that the walk already made for owned receivers.

To find gates of the same kind, 94 by-value forms were written once and compiled with a Copy struct and with a ConstShare struct (receivers, UFCS and
trait calls, arguments, constructors, containers, branches, matches, loops, lambdas and captures, interfaces, generics, `Arc`, `Optional`, maps; owned,
`&` and `&mut` sources). One more difference turned up and is fixed: `xs[0]` on an array that a lambda captures was "lambda captures support field
projections only in v0" (`stage1/capture_discovery.py`); the duplicated element now counts as the read of `xs` that it replaces. After that the results of all 94
forms are the same for both types, and the ConstShare program runs under valgrind with no error and no leak.

## `FINDING.md` checked against the tree

- The crash is confirmed for an array element, a map value and also a map key, `c == c` and an f-string hole (the last three
  are errors anyway and now report one, see the table; `==` excepted).
- **Zero-sized predicate: the hypothesis is half right.** `param_types` of a *non-generic* struct are its field types, so
  those were judged correctly (hence the different message for `CS`). The definition of an *instance of a generic struct* has
  an empty `param_types`; its fields are in `TypeTable.get_struct_instance`. So every such instance was "zero-sized", also a
  Copy one (`[Gen<Int>(n = 1), ..]`). `_is_zero_sized_type` now walks `StructInstance.field_types` (`MaybeUninit<T>`: `T`).
- Refactor triggers (`doc/refactor_triggers.md`): none matches (no borrow-checker walker, no DMIR format).

## What changed

- `lang/driftc/type_checker.py`
  - `_walk_implicit_cs` had a hand-written list of slots; the marks came from everywhere. That list missed the literals now and
    `Result::Ok` and the ternary before. It is replaced by one rule: a marked expression is replaced by its `const_share()` call in
    whatever slot it stands. Places (`&x`, `move x`, assignment target, base of a place) are excluded and still trip the assertion.
  - Marks: `_require_copy_value` marks fields, `*r`, elements and place expressions too, not only names. `copy x` of a ConstShare
    value is marked and replaced. Call operands are marked from the resolved call (`_by_value_operands`, used so far for the
    non-Copy field check); this includes a by-value receiver.
  - Literal element check accepts ConstShare. `captures(copy x)` of a ConstShare value becomes a capture with a `share_value`, the form
    that `captures(share x)` has.
  - The walk runs after the pending lambdas are typed, so the body of a stored lambda that is never called is covered.
- `lang/driftc/checker/__init__.py`: the second array-literal check accepts ConstShare. It has no trait world, so
  `TypeTable.is_const_share` was added, with a hook installed next to the one for `Share` (`driftc.py`).
- `lang/driftc/stage2/hir_to_mir.py`
  - Array literal: if an element can leave early (a throwing call, a bounds check, `return` / `break` in an `unsafe` block), the array is kept
    in an owner slot between the elements. Otherwise the MIR is unchanged.
  - Map literal: the map always has an owner slot; the key too, while a value that can leave early is evaluated.
  - The bounds check of a duplicated element throws `IndexError`.
- Spec: the five approved edits, nothing else. §1.3.1 (`T: Copy` column, "requires T: Copy"), §4.1 and §22 (`copy x` "requires `T: Copy`") still
  name only `Copy`; the new §4.3 paragraph covers them. Not edited: not approved.

## Slots looked at (deliverable 2)

| Slot | Source commit | Now |
|---|---|---|
| array-literal element, map value | crash | duplicated |
| map key | crash | duplicated (or the normal "not Hash / Equatable" error) |
| literal as a call argument, literal inside a branch or `try` value | crash | duplicated |
| nested literal `[[c]]` | crash | "array literals require Copy element type": `Array<T>` is neither |
| f-string hole | crash | `E-FSTR-UNSUPPORTED-TYPE` |
| `c == c` | crash (assertion) | still a crash, in codegen: `==` on any struct without `Equatable`, Copy ones included, on the source commit too |
| struct / variant constructor (positional, named), `Optional::Some`, call, method, callback arguments | worked | unchanged |
| by-value read of a field, element, `*r`, `&T` for `T` in `val` / `return`; the statement `xs[0];` | rejected | duplicated |
| by-value receiver `c.consume()` | moved silently | duplicated |
| by-value receiver read through a reference: `xs[0].consume()`, `r.cfg.consume()`, `r.get().cfg.consume()` | rejected | duplicated |
| `xs[0]` on an array captured by a lambda | rejected | duplicated |
| `match` on an element, a field, `*r` | rejected; double free behind a reference | duplicated |
| `copy r`, `r: &ConstArc<T>` | double free | duplicated |

There are no tuples. `match c` on a bare name still consumes it (spec §10.4, §11.5).

Field reads, `*r` and receivers are beyond the three places the acceptance names. They follow from the approved §4.3 sentence ("wherever this
specification requires `Copy` for an implicit duplicate"); `doc/effective-drift.md` already described the field and `&T` forms as working.

## Left alone

- `Array.extend()` / `Array.dup()` require Copy elements; the spec does not mention ConstShare for them.
- In a generic function that is not instantiated, `[x]` and `copy x` with `x: T` are still "Copy is unknown", also for `T is Copy`.
- ConstShare is proven in the trait world visible to the module. A module that never imports `std.core` (possible with a type from a
  package) gets "not Copy" for `val b = a` and for every new place alike. As before.
- An owned *argument* is still not destroyed when a later argument throws: `finding-argument-values-on-throw`
  (`work/finding-site3-creation-site-cleanup/findings/`). Its array-literal row is fixed here.
- `&xs[i]` and `xs[i].k` out of range still abort instead of throwing.
- Seen in the comparison, on Copy types and on the source commit too, not touched: `copy w.c` with `w: &W` is refused for a Copy field ("cannot copy 'w'") and
  works for ConstShare; indexing a temporary array of Copy elements (`eat([c, c][1])`) leaks the array; `val g = eat;` in two functions emits
  `__nothrow_wrap_eat` twice and clang refuses it; an array captured by a lambda inside a lambda is an unknown name.

## Child findings

- `work/finding-by-value-read-through-reference/` (promoted, independent, closed: both reads are rejected now): `copy r` and `match *r` / `match h.slot` on a type that is
  neither Copy nor ConstShare duplicated the value and destroyed it twice. Same on the source commit.
- `findings/finding-interface-temporary-receiver-leak/` (open, independent): `mk().id()` on a returned interface value leaks it. Same on
  the source commit.

## Tests

New: `lang/tests/driver/test_const_share_copy_places.py` (14 tests), the e2e cases `constshare_copy_places`, `constshare_by_value_reads` and
`literal_element_leaves_early`, `lang/tests/memcheck/test_const_share_copy_places_memcheck.py` (3 tests, **not run**: owner's lane). No
test that existed on the source commit was edited. The e2e programs count drops with a `Res` that prints in `destroy`.

| Run | Tree | Collected | Passed | Failed | Skipped | Time |
|---|---|---|---|---|---|---|
| new driver file | source commit + the new tests | 14 | 3 | 11 | 0 | 68 s |
| new driver file | second reviewed candidate + the new tests | 14 | 12 | 2 | 0 | 126 s |
| gate: `sh tools/baton/verify.sh lang/tests/driver/test_const_share_copy_places.py lang/tests/driver/test_autoborrow_receiver_place.py lang/tests/driver/test_owned_temp_materialization_audit.py lang/tests/stage1/test_lambda_capture_discovery.py lang/tests/stage2/test_array_literal_forward_nominal.py` | candidate | 134 | 134 | 0 | 0 | 204 s |
| 75 related files (ConstShare, ConstArc, receivers, captures, lambdas) | candidate | 646 | 646 | 0 | 0 | 76 min |
| `e2e/runner.py`, 17 named cases | candidate | 17 | 17 | 0 | 0 | 3 min |

Before the second review, on the candidate it judged: 520 related driver tests, 236 literal / index / ownership unit tests and 34 e2e cases, all passed. The
MIR lowering has not changed since. The gate's default set passes on the source commit (90 of 90).

For the owner (not run here):

```
PYTHONPATH=. ./.venv/bin/python3 -m pytest -v lang/tests/memcheck/test_const_share_copy_places_memcheck.py lang/tests/memcheck/test_const_share_phase5_implicit_duplication_memcheck.py lang/tests/memcheck/test_const_share_memcheck.py lang/tests/memcheck/test_const_arc_memcheck.py lang/tests/memcheck/test_ref_to_value_arg_coercion_memcheck.py lang/tests/memcheck/test_pkg_map_literal_string_leak.py lang/tests/memcheck/test_string_arc_container_transfer_matrix.py
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize constshare_copy_places constshare_by_value_reads literal_element_leaves_early for_in_byvalue_constshare_local for_in_field_borrows_in_place copy_aggregate_bare_read copy_aggregate_branch_value array_literal_heap_hvar_no_uaf map_literal_non_empty_hashmap
```

and the full suite: the rewrite pass runs on every function, and every map literal is lowered with an owner slot.
