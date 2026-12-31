# Progress

- **2026-12-30, Job 05C successor, implementation stage.** Research and design done: `DESIGN.md`. State: **waiting for
  the opposite-model review of `DESIGN.md`, then owner approval of the new syntax and spec text** (section 8, Q1 to Q3).
- No file in `lang/`, `stdlib/` or `doc/` is changed. `prototype.patch` applies to `e671ceba`; it is evidence and has the
  two holes listed in section 3 of the design.
- An earlier container of this attempt was killed when the host ran out of memory. Its scratch was lost; the prototype
  and probes were rebuilt from its session log. The base column, alternative B and the package probe were run in that
  first session. So were the prototype results of `return_local`, `return_optional`, `return_struct`, `return_box`,
  `store_array`, `store_registry`, `same_scope_order` and `ref_moved_owner`, with the same patch.
- Next after approval: section 7 of the design.
- **2026-12-31, implementation.** The owner declined new syntax (`@borrowed`, sections 2, 6 and 7 of the design) and chose an
  API change: `ScopeGuard<T>` holds `&mut ScopedStack<T>` and has `push`, `peek`, `peek_mut` and `depth`. Done in
  `stdlib/std/runtime/runtime.drift`; no compiler, spec or grammar change, and no in-tree caller had to change.
  `prototype.patch` is obsolete.
- Every escape of section 3 is rejected and the valid programs run: `lang/tests/driver/test_scope_guard_borrows_stack.py`
  and the e2e case `scope_guard_nested_push`.
- Still open, as recorded in section 5: a reference inside a struct takes no loan. So the stack can be moved away under a
  live guard (accepted; the probe exits 0), and a reference from `st.peek()` or `g.peek()` can be read after the guard has
  popped the entry (accepted; the probe with a `String` aborts, signal 6). The owner filed the second as its own Job.
- State: awaiting review.
