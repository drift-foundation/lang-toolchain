# Progress: `copy r` and `match *r` duplicate a value that is not Copy

Implementer-owned. Source commit `dcc5b8f6` (0.41.0, ABI 23; both kept). Status: **closed: resolved by the two
type checker checks below (`HCopy`, `HMatchExpr`) in 0.41.0.** Awaiting review; delete the folder after the merge.

## Checked on the source commit

`repro.drift` still prints six `destroy` lines for three values. More rows than the finding has:

| Read | Source commit |
|---|---|
| `match h.slot { Full(_) => .. }` through `h: &Holder`: no binder at all | still destroyed twice |
| `match *r { Full(x) => { move x } }` | hands out an owned second value |
| `copy r` with `r: &Array<Int>`, `&Arc<Int>`, `&Interface`, `&Optional<Res>`; `copy b.r` with a `&Res` field; `copy r` in a generic function instantiated with `Res` | accepted |
| `val x = *r`, `val x = h.slot`, `return h.slot`, `match xs[0] {..}`, also through a reference | rejected already ("cannot copy value of type") |
| `match h.slot` with `h: Holder` owned here, with or without a binder | rejected already (`E_OWNED_FIELD_COPY`, 0.40.0) |

## `copy r`: fixed

Spec §4.4: the operand must be `Copy` or `ConstShare`. The check asked `&T`; a shared reference is always Copy. It asks the `T` now
(`type_checker.py`, `HCopy`). `Array` is neither, so `copy r` with `r: &Array<Int>` was a deep copy that the spec does not allow:
`copy xs` of an owned array was rejected already. `r.dup()` is the spelled deep copy (§4.5). A type with an unresolved type
parameter (`U`, `Optional<U>`) is checked in each instantiation, as for `*r`. `captures(copy r)` copies the reference and is unchanged. In-tree uses that break: none in `stdlib/`,
`examples/` and `lang/tests` (every `copy <name>` outside a capture list was looked at).

**Review correction.** The first candidate deferred a bare `U` only. `copy r` with `r: &Optional<U>` was rejected in the template even under
`require U is core.Copy`, because the Copy query answers False there without the bound. The check now uses the condition that the `match` check
has (`_owned_field_must_copy`). `Optional<Int>`, `Optional<String>` and a generic struct compile and run; `Optional<Res>` is rejected in its instance.

**A second defect had to be fixed for this.** `type_key_from_expr` (`traits/world.py`) gave the key of a reference type the package being
built; `type_key_from_typeid` gives it none. So in a package build `implement<T> Copy for &T` matched no reference, and `Optional<&T>` was
not Copy: `val a = x; val b = x;` failed there and compiled elsewhere. With the new checks, `copy r` and (with either answer that rejects)
`std.json` itself would fail in every package build. References have no package in either key now.

**A third one, met on main after the merge** (source commit `3c33da73`; 15 package-template tests failed). See the next section.

## Redo: the Copy query in a consumer of packages

**Observed.** With a package between the consumer and the stdlib, `Optional<&T>` was not Copy: the six `match self.node` of `std.json` failed.

**Cause.** The solver matches an impl by the names of its type parameters (`ImplDef.type_params`, and the same names in `require`). For an impl
read from a package, `target` and `trait_args` were keyed from TypeIds, so a type variable got the *display name* that the type table has for
it. The table has one variable, with one name, for all who share the parameter:

| Impl in a package | Key it got | Effect |
|---|---|---|
| `implement<T> Copy for &T` (also `mem.Ptr<T>`, and `Iterable` and `Destructible` for `Array<T>`) | `Ref<T0>`: a second package brought the variable in through its type table, which does not carry the name | matches nothing |
| `implement<U> Copy for Pair<U>`, `struct Pair<T>` | `Pair<T>`: the variable is that of the struct; no second package needed | matches nothing |
| `implement<B, A> Mark for Marked<B, A> require B is Copy`, `struct Marked<A, B>` | `Marked<A, B>`: swapped | `require` asked about the wrong argument: rejects valid code, **accepts invalid code** |

**Fix.** `ImplMeta.impl_type_param_ids` keeps the id that stands for each parameter, and `external_impl_type_keys` (`traits/world.py`) makes the
keys in the names of the impl. Both places that add package impls to the trait worlds (`driftc.py`) use it. Nothing is special-cased; a source
build does not use this path. No change of the package format or of the runtime boundary.

**Checked in both builds with the same answers** (`test_copy_query_in_package_consumer.py`), as a read and as a bound: `&T`, `&mut T`, `Optional`
of each, `Optional<Optional<&T>>`, a generic struct over each, `Optional` of that and the other way round, `Array<&T>`. By hand also through
three packages (std, a library, a library on that, the program).

## `match` on a non-Copy place behind a reference: rejected (owner ruling, 2026-12-29)

The spec did not say it outright (§4.1, §10.4 and §11.5 read together), so the choice was asked. **Ruling:** reject every by-value match of a
non-Copy, non-ConstShare value reached through a reference, with or without binders; the message points at `match r` / `match &h.slot`.

`HMatchExpr` in `type_checker.py`: the check that 0.40.0 has for a field of an owned value now also covers `*r` and a field reached through a
reference (`_reject_match_through_ref`, `E_MATCH_THROUGH_REF`). A type with an unresolved type parameter is checked in each instantiation.
ConstShare is judged first and still duplicates. `match xs[0]` is rejected later, by the lowering, as before. Lowering is unchanged.

`Optional<ConstArc<T>>` is not ConstShare (the compiler derives that for non-generic variants only), so `match *r` on it is rejected, as
`val x = *r` was.

## Existing tests edited (approved by the owner, exactly these; no expectation changed)

| Test | Edit |
|---|---|
| e2e `mem_replace_named_ref_accepts_scoped_reborrow/main.drift` | `match *opt` is `match opt` |
| e2e `mem_replace_named_ref_rejects_live_reborrow/main.drift` | `match *opt` is `match opt` |
| `lang/tests/driver/test_constshare_generic_field_frontend.py`, `_TMPL` (both methods of the template) | `match *self` is `match self` |

## In-tree uses

`stdlib/`: all 39 modules type-check in one program; no `match` or `copy` had to change. `examples/` and the tests: every `.drift` file was searched
for `match *` and `match` on a field; the e2e cases that have one passed on the first candidate `a8ee0b67`.

## Refactor triggers

`doc/refactor_triggers.md` scanned. No entry matches: no borrow-checker walker, no DMIR format, no drop-policy or string classification, no
cleanup registration is involved; both causes are single checks that asked the wrong type or key.
Scanned again for the redo. The nearest entry, module-qualified DMIR discriminators, is about two dataclasses with one name in the decoder; here
nothing is decoded wrongly, the solver was given names from the wrong place. No match.

## Child or related findings

`work/finding-by-value-operand-read-through-reference/` (new, open): `eat(h.res)` and `Optional::Some(h.res)` through `h: &Holder`.

Met in the redo, all three on the source commit too, all open and top-level:

- `work/finding-package-without-function-fails/`: a package with a generic struct and no function does not build.
- `work/finding-copy-impl-with-copy-field-from-package/`: `implement Copy` for a struct with a Copy field from a package is rejected.
- `work/finding-bound-depends-on-callers-imports/`: in a source build a bound is judged with the impls that the caller imports.

## Tests

New: `lang/tests/driver/test_read_through_reference_not_copied.py` (11 tests), e2e `read_through_reference_destroyed_once` (compile and run),
`lang/tests/memcheck/test_read_through_reference_memcheck.py` (1 test, **not run**: owner's lane). New in the redo:
`lang/tests/driver/test_copy_query_in_package_consumer.py` (3 tests). The redo edited no existing test.

| Run | Tree | Collected | Passed | Failed | Skipped | Time |
|---|---|---|---|---|---|---|
| new driver file | `dcc5b8f6` + the new tests | 11 | 5 | 6 | 0 | 131 s |
| new driver file | reviewed candidate `a8ee0b67` + the new tests | 11 | 7 | 4 | 0 | 65 s |
| gate: `sh tools/baton/verify.sh` with the new and the edited driver file | candidate | 105 | 105 | 0 | 0 | 157 s |
| `e2e/runner.py`, the new and the two edited cases | candidate | 3 | 3 | 0 | 0 | 59 s |

Redo (2 CPUs):

| Run | Tree | Collected | Passed | Failed | Skipped | Time |
|---|---|---|---|---|---|---|
| new regression file, `test_generic_capture_escape.py`, `test_nested_lambda_captures.py` | `3c33da73` + the new file | 43 | 26 | 17 | 0 | 669 s |
| gate: `sh tools/baton/verify.sh` with these three, `test_read_through_reference_not_copied.py`, `test_constshare_generic_field_frontend.py` | candidate | 148 | 148 | 0 | 0 | 753 s |
| `e2e/runner.py`, the new and the two edited cases | candidate | 3 | 3 | 0 | 0 | 56 s |
| the six test files that use the touched APIs (`ImplMeta`, `type_key_from_typeid`, external impls) | candidate | 100 | 100 | 0 | 0 | 311 s |

The 17 are the 15 reported tests and the two package rows of the new file; its source row passes on both trees. The wide run of all driver
files with copy, match, borrow, ref or capture in the name was **not run** here (owner's direction after the first turn ran out of time).

First round: the six that fail on the source commit are the rejected `copy r`, the rejected `match`, the three per-instantiation rows and the package build.
The other five pin what stays accepted. The four that fail on `a8ee0b67` are the ones with `copy r` of a generic aggregate.

For the owner (not run here):

```
PYTHONPATH=. ./.venv/bin/python3 -m pytest -v lang/tests/memcheck/test_read_through_reference_memcheck.py lang/tests/memcheck/test_const_share_copy_places_memcheck.py lang/tests/memcheck/test_match_by_ref_variant_drop.py lang/tests/memcheck/test_copy_aggregate_no_leak.py
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize read_through_reference_destroyed_once mem_replace_named_ref_accepts_scoped_reborrow
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize read_through_reference_destroyed_once mem_replace_named_ref_accepts_scoped_reborrow copy_aggregate_match_twice constshare_by_value_reads owned_field_read_destroyed_once
```

and the full suite: both checks see every function.
