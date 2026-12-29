# Progress

**Fixed** (0.41.0, ABI 23), together with `finding-nested-lambda-use-not-captured`, whose fix made the defect reachable from more programs. The patch is the one in `PLAN.md`.
Regression: the sites `push_and_move_in_one_lambda`, `push_and_move_with_list`, `field_push_then_move`, `assign_then_move`, `assign_to_a_copy`, `kept_*`, `moved_on_one_path*` of `lang/tests/driver/test_nested_lambda_captures.py` (the leaks show only in the Valgrind lane over it).

## Refactor trigger: matched, ruled by the owner (2026-12-29)

The defect matches "Creation-site lifetime registration for all site-3-only owned locals" in `doc/refactor_triggers.md` (its first trigger, class 3). The match was noticed only after the fix was written. The owner ruled:

- The class-3 fix stays here: one storage for a by-value capture of an immediate lambda, registered through `_register_drop_local`.
- The rest (catch binders, removal of the site-3 sweep) is not started here. It is the 00J series, `work/finding-site3-creation-site-cleanup/`; its Job 01D, one storage place per immediate-lambda capture, covers the same ground and is rebased onto this fix.
- `doc/refactor_triggers.md` is not edited here; the owner updates the entry when the 00J series completes. Until then it still describes class 3 as unregistered.
- The owner runs the memcheck lane over the new regressions before integration: `lang/tests/memcheck/test_nested_lambda_captures.py`. It has not been run; only scratch probes were run under Valgrind.

## Rework on main f3fcb416 (after 06E and 03E)

- **Order (real defect of the first patch).** The captures were registered after the parameters, so scope exit destroyed them first: 06E's `test_catch_binder_slot_identity.py` failed on two fixtures. `_lower_lambda_block` now runs the prologue in an empty
  function scope and adds the parameters behind the captures. The registration by the prologue is the only one; the order holds for a fall-through, a `return`, a throw out of the lambda and a tail expression.
- **Order among the captures (review finding, fixed).** `_lower_lambda_immediate_call` sorted a `captures(..)` list by the binding ids, so by the order of the declarations, before it gave out slots, evaluated the items and, through the slots, registered the locals.
  `captures(move z, move a, move m)` with `m, z, a` declared in that order destroyed `a, z, m`; the owner's Q1 asks for `m, a, z`. The items were also evaluated in that order (a user `Share::share` shows it), against spec 22.2.2 "left-to-right". An explicit list is no longer sorted there. The sort in
  `driftc.py::_drain_hidden_lambda_specs` only gives new binding ids; slots and kinds come from the lowering by key. The first version of the fixture declared and listed in the same order and could not show this; the `permuted_*` functions do, and fail before the fix.
- **A double free that the first patch added (found here, fixed).** `captures(copy w)` of a Copy struct or variant with drop work (`struct Tag { s: String }`, `Optional<String>`) aborts on 1b86f69f and is clean on f3fcb416. For these types a local of the enclosing function owns the copy and the
  environment holds a view of it; the prologue took the value over with `MoveFromRef` as if the environment owned it. The prologue now copies such a view, as on f3fcb416, and the local owns its copy. Regression: `lang/tests/driver/test_immediate_lambda_copy_struct_capture.py` with the e2e fixture `imm_capture_copy_with_string`, failing before the fix, and the Valgrind test of the same name in `lang/tests/memcheck/` (owner lane, not run). `test_nested_lambda_captures.py` is as on 1ae48521.
  As on f3fcb416, the intermediate copy lives until the scope of the enclosing function ends (visible for a Copy type with a destructor).
- Scratch probe, not a lane run: 305 functions, each capture kind (move, copy, share, no list) with 12 types and up to 11 uses in the body, both paths of each condition: right values, no error or leak under Valgrind. The two regression programs were clean too.
- **A leak that the first patch left (found here).** A capture that the body moves on one path only, with the paths joining again (`if k { eat(move z); } .. return 0;`), was destroyed on neither path when its type needs a drop flag (struct, `String`). The base f3fcb416
  leaks it too (R78 of the 00J series); there the capture was not registered at all. With the registration the local gets a flag, but `drop_flags.py` set it only at a `StoreLocal` and the prologue fills the local with a `MoveFromRef`: the flag stayed false. Fixed there. `moved_on_one_path` did
  not show it: an Array has no flag.
- **Not fixed here, the same on f3fcb416:** an empty body `{}` returns before the prologue and leaks its captures (R29, R31 to R33 of the 00J series, planned for its slice 3); callbacks evaluate their captures, and destroy them, in the order of the declarations, whatever the list says (R21, slice 3; the evaluation is against spec 22.2.2, `captures(share z, share m)` with `m` declared first shares `m` first); a discard on one path only
  (`if k { (move z); }`) destroys a capture twice, as it does an ordinary local (named `finding-conditional-discard-no-flag` in `finding-site3-creation-site-cleanup/DECISIONS.md`, planned for 0.41; it has no folder in `work/`).
- Regression: `lang/tests/driver/test_immediate_lambda_capture_order.py` with the e2e fixture `imm_capture_destruction_order`. It fails on 1ae48521 (order, and the missing `destroy`). `lang/tests/memcheck/test_immediate_lambda_capture_order.py` runs the fixture under Valgrind (owner lane, not run;
  the same program was clean in a scratch probe).
- Refactor triggers, scanned again: the match is the one already ruled on, no other entry.
