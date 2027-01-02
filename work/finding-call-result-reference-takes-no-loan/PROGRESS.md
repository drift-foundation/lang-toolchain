# Progress

**Status: implemented, awaiting review.** Brief: `JOB.md`. Base of this candidate: `3667d221` (current main).

## 1. Port of Job 095

Ported with the three known conflicts (both sides kept). One more adaptation: main already walks the lambdas that became functions (`lambda_specs`), so 095's `stored_lambdas` parameter is not needed.
Its own tests, `test_scope_guard_borrows_stack.py` and `test_array_mutator_receiver_loan.py`: 105 passed before anything else was changed.

## 2. Measurement, made before any test was rewritten

Compiler: the port plus decisions 2A, 3A, 4. Programs of main `3667d221` (before 095's own edits).

- stdlib: a program that imports all 39 modules. **0 rejected.** Examples: 26 programs, **0 newly rejected** (`maybe_uninit_local.drift` fails on main too, in the type checker).
- e2e corpus (`repros/corpus.py`): 1159 programs, 38 rejected, listed below.
- Drift programs inside the Python tests: 3726 program texts found (string constants, folded concatenations and f-strings, parameter tables); the 1676 that contain a reference, a loop,
  an iterator, a lock or a guard were checked one by one; 83 gave an error of the borrow or escape rules; those were checked on main as well: **3 programs differ**. Programs that a test puts together from
  fragments are not covered by that; the test files that do so and use such constructs were run instead (section 5).

| Rule | Newly rejected | Simple rewrite |
|---|---|---|
| Decision 2 (through a `&mut`): 9 e2e, 1 Python | `condvar_close_after_signal_all_clean_shutdown:39,53`, `condvar_close_during_active_producer_wakes_consumers_with_closed:37,67`, `condvar_predicate_loop_high_contention_producer_consumer:62`, `condvar_signal_all_wakes_all_waiters:27,45,63,81`, `condvar_signal_one_empty_list_is_noop:32`, `condvar_signal_one_wakes_exactly_n_of_m_waiters:40`, `condvar_signal_one_wakes_one_waiter:31`, `condvar_wait_timeout_signaled_before_deadline:23`, `condvar_wait_until_signaled_before_deadline:34`; `lang/tests/driver/test_liveness_interrogator.py:36` (program line 31) | `while not *g.get_mut() { cv.wait(g) .. }` |
| Decision 3 (iterator or range kept in a variable): 18 e2e | `array_range_compare_at_invalidated:9`, `array_range_len_invalidated:9`, `array_range_reserve_noop_invalidates:12,25`, `deque_range_compare_at_invalidated:12`, `deque_range_pop_back_noop_no_invalidate:10`, `deque_range_pop_front_noop_no_invalidate:10`, `deque_range_realloc_invalidates:11,12`, `hashmap_iter_clear_invalidate:12`, `hashmap_iter_getmut_no_invalidate:13`, `hashmap_iter_invalidate:11`, `hashset_iter_invalidate:12`, `iterator_invalidated_payload:9`, `treemap_entry_invalidate:12`, `treemap_iter_clear_invalidate:12`, `treemap_iter_getmut_no_invalidate:13`, `treemap_iter_invalidate:11`, `treeset_iter_clear_invalidate:12`, `treeset_iter_invalidate:11` | these test the run-time check itself: now compile-error cases; the check is reached through a registry |
| Decision 3, never-used range: 1 Python (put together from fragments, so found only by running the test) | `test_array_mutator_receiver_loan.py`, `test_mutation_is_accepted_without_a_live_borrow`, `val o = xs.range_mut(); return xs.len;` | `val _o = ..` |
| Decision 4 (`for` loops, element writes included) | **0** | |
| 095 itself (a value with an `&mut`, decision 4A): 11 e2e, 2 Python | `om_local_assign_token:46,59`, `om_match_bind_token:123,131,186,188`, `om_return_value_token:52,63`, `om_struct_ctor_token:47,58`, `result_ok_mixed_payload_arms_drop_ordering:45,46,56,57`, `result_ok_move_conn_source_drop_regression:42`, `result_ok_noncopy_binder_drop_ordering:46,47`, `scope_guard_nested_push:48`, `std_log_context_nested_scopes:13,29,37,41`, `std_log_context_scoped:12,15`, `std_runtime_scoped_stack_basic:7..71`; `test_operand_through_reference_not_copied.py:341`, `test_std_log_resolver_scoped_stack.py` (program line 78) | read the value through the guard or token |

Stop rule: decision 4 rejects 0 programs (limit about 30), and every rejection of valid code has a one-line rewrite. Work went on.

## 3. What was changed

- **Decision 1, B2** (`stage1/ref_origins.py`, `_note_sources`): the result of a callable that came in through a parameter borrows every argument that a reference of the result's type can come
  out of (`may_lead_to`, by types).
- **Decision 2, B1**: a new mark `M(i)` in the origin summaries, next to `B(i)`: the result leads through a `&mut` or a raw pointer stored in what argument `i` points at. It is set where such a reference is loaded (`_load`), so a shared
  reference that is copied out does not get it. `CallSource.through` hands it to the borrow checker, which then borrows the operand itself. This replaces main's rule for `Optional<&mut T>`
  (`test_mut_iter_next_while_borrowed_is_error` passes unedited); main's rule stays for unit tests that run the pass without the analysis.
  For callables and lambdas the types decide (`leads_through_exclusive`).
- The same mark at a call on a *local* with a destructor becomes `G(b)`: the escape rules then treat the result as a reference to that local. This closes `x_guard_peek_after_pop`, which the review listed as covered by no option, and a
  reference out of a `MutexGuard` that outlives the lock.
- **Decisions 3 and 4, B3**: 095's exemption for container methods and its list of iterator types are gone; a `for` loop uses the same facts as any other call. B3 needs no rule of its own: the iterator holds a shared loan of the container.
- **`router_spawned`**: `_capture_holds_reference` asks the type test for the capture kind (`stores_ref` for `share`).
- **Order of the checks of generic instances** (`driftc.py`, `compile_stubbed_funcs`): the borrow check of the instances now runs after their capture and shared-storage checks, the order that the
  driver's Pass 1 already has for source functions. Found by the one failure of the earlier broad run, `test_shared_storage_holds_no_reference.py::test_generic_functions_are_checked_in_each_instance[channel_only_inside]`:
  an `Arc` of a value that holds a reference, made inside `std.concurrent.channel<T>`, was reported as `cannot move 'arc_inner' while borrowed` in the standard library instead of `E_SHARED_HOLDS_REFERENCE` at the program's
  call. Rejected both ways; only the message was wrong. The test is unedited.
- **No fact is an internal error** (`_CheckerDefect`). The lambda bodies that are checked again after specialization get facts of their own (`BorrowFacts.note_body`, `Pass1State.borrow_facts`).
- **`PAYLOAD_VERSION` 6 -> 7**: the meaning of `origin_summaries` changed. A version-6 package has no mark where one belongs, and a call into it would borrow too little.
- `doc/refactor_triggers.md` was scanned. "Consolidate borrow-checker walkers": considered, not fired; the reason is recorded there. No other entry fits.

## 4. Existing tests that were edited

Every old program is invalid under the section named. Spec 3.10 (a value with an `&mut` borrows exclusively; through a `&mut`), 8.3 (iterators).

| Test | Section | Edit |
|---|---|---|
| 9 e2e `condvar_*` (section 2), `driver/test_liveness_interrogator.py` | 3.10, "the argument itself is borrowed too" | `while not *g.get_mut()` |
| 17 e2e range and iterator cases (section 2) | 8.3 | program unchanged, now a compile-error case |
| `iterator_invalidated_payload` | 8.3 | still reaches the run-time check, through a registry |
| `om_local_assign_token`, `om_match_bind_token`, `om_return_value_token`, `om_struct_ctor_token` (through `_gen.py`), `result_ok_mixed_payload_arms_drop_ordering`, `result_ok_move_conn_source_drop_regression`, `result_ok_noncopy_binder_drop_ordering` | 3.10, "borrowed exclusively" | the counter is read through the token |
| `scope_guard_nested_push`, `std_log_context_scoped`, `std_log_context_nested_scopes`, `std_runtime_scoped_stack_basic`, `driver/test_scope_guard_borrows_stack.py` (3 programs), `driver/test_store_declaration_order.py` (2), `driver/test_std_log_resolver_scoped_stack.py` (1) | 3.10, the same | the stack is used through its guard |
| `driver/test_operand_through_reference_not_copied.py` (1 program) | 3.10, the same | two variables instead of `&c` and `&mut c` |
| `driver/test_array_mutator_receiver_loan.py` (1 generated program, `unborrowed_range_mut`) | 3.10, "A binding that is never used borrows to the end of its scope, unless its name starts with `_`", and 8.3 (a range borrows its container) | `val _o = xs.range_mut();` |
| `driver/test_package_payload_version.py`, `driver/test_driftc_package_v0.py`, `driver/test_package_struct_requires.py`, `packages/test_package_v0_determinism.py` | none: the number 6 became 7 | the format version, allowed by `JOB.md` |

No check was lost: everything the 18 iterator cases checked at run time is checked by the new `driver/test_iterator_changed_out_of_sight.py` (21 cases, each container, aborting, throwing and harmless changes).

New tests: `driver/test_call_result_holds_borrow.py`, `driver/test_iterator_changed_out_of_sight.py`, `driver/test_package_result_keeps_argument_borrowed.py`, `borrow_checker/test_call_without_borrow_fact.py`.

## 5. Open, and for the owner

- The four `sess` tests of `driver/test_rvalue_arg_temp_drop_ab.py` **fail** with this change and were left as they are (`JOB.md`, out of scope): `test_r2_programmatic_baseline_full_pipeline_plain_and_memcheck`,
  `.._asan`, `test_ab_ownership_parity_asan[cf_field]`, `test_ab_ownership_parity_base_and_memcheck[cf_field]`. All four stop with `cannot read 'sess' while it is mutably borrowed`: they read `sess.drops` while a temporary that holds `&mut sess`,
  and has a destructor, still lives to the end of the block. Job 056 ends that temporary with its statement.
- `driver/test_driftc_codegen_e2e.py::test_driftc_codegen_callback_arc_mutex_stub` fails on main `3667d221` in the same way; not touched.
- Not covered, named in `doc/history.md`: stores by a callee (`work/finding-stored-borrow-not-held`), references behind an interface value or a type variable, B4, references from the registries.
- Side findings, both on main as well: `work/finding-shared-reborrow-of-mut-field-return`, `work/finding-fnresult-type-defined-twice`.

## 6. Verification of the final candidate

Worker container, 4 CPUs, Python of `/opt/drift-venv`, no sanitizer lane. Logs and a JSON ledger are in the handoff.

- `tools/baton/verify.sh`: 90 collected, 90 passed.
- New and edited Python test files (374 tests) and the earlier broad list from `test_shared_storage_holds_no_reference.py` on (854 tests together): 849 passed, 5 failed. Four are the `sess` tests of section 5. The fifth,
  `test_mutation_is_accepted_without_a_live_borrow`, was the program in section 4 that spec 3.10 makes invalid; after its edit the file passes (18 of 18).
- e2e, the 38 edited cases and every case that expects a borrow, capture or escape error: 130 of 130. `_gen.py --check`: up to date.
- Files that enter at `compile_stubbed_funcs`, whose order of checks changed (8 test files, `neighbours.log`): 106 of 106.
- Not run, for the owner: all of `lang/tests/driver`, all e2e (`lang/tests/codegen/e2e/runner.py --summarize`), pushcoin's programs, and the memcheck and ASAN lanes of
  `test_call_result_holds_borrow.py` and `test_iterator_changed_out_of_sight.py` (`DRIFT_MEMCHECK=1`, `DRIFT_ASAN=1`).
