# Design: creation-site drop authority for catch errors and immediate-lambda captures, then delete the site-3 sweep

Source commit: `7e5ac403` (driftc 0.39.0, ABI 23). Labels follow AGENTS.md: **Observed** (reproduced), **Confirmed** (code path
read), **Inferred**, **Proposed**, **Open**. `F` below is `lang/driftc/stage2/hir_to_mir.py`. Repro ids (R1–R85) are in `REPROS.md`.

## Summary

- Over the 969 compiled corpus fixtures the sweep authors 1,133 drops, all in the three recorded classes (section 1.3).
- **Observed:** outside the corpus it serves a **fourth shape**: the owned parameters of a lambda with an empty body, `{}`. Such a
  body returns before any cleanup hook exists. Its captures are never dropped at all (sections 1.2, 1.4). And a **fifth**: an
  ordinary local or parameter that is discarded (`core.drop_value(move x)`) on some paths only. The sweep drops it once on the paths
  without the discard (R73), and a second time on the path with it (R72).
- It is not the safety net the registry describes. **Observed:** 65 small programs leak, read a wrong value, crash, destroy a value
  at the wrong time or fail to compile today (section 1.4), most of them because of how these locals are registered and named. The
  memory errors are R2 (SIGSEGV), R11 (heap corruption) and R68, R69 and R72 (a value destroyed twice).
- Class 3 is not only a missing registration. An immediate lambda keeps each by-value capture in **two places**, the env
  field and a body local, and different expressions use different copies. Registering the local alone would not fix that.
- **Proposed:** give each value one owner slot, registered in the scope that ends its life. The other slots (`__try_err*`, the
  immediate env) only carry it, and are emptied with `MoveOut` before the next owner is written. An owner slot that can be live on
  only some paths has a drop flag, or a type whose zeroed storage is safe to drop (section 3.2). Every move out of an owner slot
  counts for that, a discard too (2.2). A value that is overwritten is dropped first (2.3). A value that is live on only some paths
  is dropped at the end of its scope and not before (3.3). What a slot is decides all this, not how its name is spelled, and no two
  slots share a name (2.2). The inline binder cleanup and the single-candidate throw hook then have no job, and the sweep plans
  nothing.
- A scratch prototype of this model fixes all 65 programs and leaves **zero** site-3 drops over the 836 corpus fixtures it was run
  on. It passes the 525 focused tests listed in 2.7. No sanitizer or valgrind lane was run.
- Slices 1–4 are minor bumps (they change what programs do). Slice 5 deletes the sweep, and only after slices 1–4 and two child
  findings have landed and the whole unwind and capture lifetime matrix is green. It may be a patch if the IR is proven identical.

## 1. Current state

### 1.1 Where the sweep lives and how it decides (Confirmed)

| step | where | what it does |
|---|---|---|
| classify | `destructible_authority.py` `classify_destructible_locals` | params and locals whose type needs a drop, except String and Array locals; `__` names are excluded unless they are `__match_binder_*`, `__borrow_tmp*` or have type Error |
| decide | `site3_return_decision`, called per `Return` from `destructible_planner.py:269` | skip = moved out ∪ explicitly dropped ∪ ledger `MUST_NOT_DROP` ∪ flag-managed; keep only locals definitely assigned at the Return, plus path-dependent ones of a zero-storage-safe type (variant, array) |
| freeze | plan site `"site3"`, `Site3ReturnPayload` | drops in `sorted(name)` order |
| emit | `return_cleanup_emitter.py`, band (b) | Load, Zero, Store, Drop per local, last before the `Return`, after the String release band |

It runs after `cleanup_authoring`, so anything a `CleanupHook` already dropped is `MOVED_OUT` and skipped. So a local can reach the
sweep in two ways only: no hook lists it (1.2), or a hook lists it and `cleanup_authoring` skipped it silently, because it is
path-dependent, of a zero-storage-unsafe type and without a flag (the fifth shape, 1.2). The sweep has three blind spots, all
Confirmed in this code and all hit by class-1/2/3 locals:

1. **Path-dependent errors.** Error is not zero-storage-safe, so an Error live on only some paths is not widened in (R3, R4,
   R7, R8).
2. **Flag-managed locals.** The sweep skips them because "the hook owns them". A class-1 or class-3 local with a
   conditional move gets a drop flag but is in no hook, so nobody drops it (R5, R6, R13, R14).
3. **Types outside its classifier.** Array locals are excluded, and `DropClassifier.type_needs_drop` has no interface case,
   so a captured `Array` or `Callback0<Int>` is never dropped (R15, R18).

### 1.2 Sites that leave a class-1/2/3 value unregistered (Confirmed)

| class | site | what happens |
|---|---|---|
| 1 and 2, statement form | `F:10218-10233` (`_visit_stmt_HTry`) | `MoveOut(__try_err)`, store in the binder slot, `# materialize-audit: allow consumed` (`F:10226`). `catch _` gets `__discard*` from `_canonical_local(None, "_")` (`F:1368`) |
| 1 and 2, expression form | `F:8810-8826` (`_visit_expr_HTryExpr`) | same, marker at `F:8818` |
| inline cleanup | `F:10243-10252`, `F:8836-8845` | `MoveOut` + `DropValue` on arm fall-through only; the first `if` covers binderless arms, the second named and `_` binders |
| throw hook | `F:9960-9967` (`_visit_stmt_HThrow`) | one-candidate `CleanupHook` for `_current_catch_error`, for an explicit `throw` only; a can-throw **call** (`_lower_can_throw_call_value` `F:11650`, `_lower_can_throw_call_stmt` `F:11764`) has nothing equivalent |
| 3, callee | `F:6063-6081` (`_emit_lambda_capture_prologue`) | loads the env field into the body local, registers it for COPY and REF but not for MOVE and SHARE |
| 3, caller | `F:5489`, `F:5588-5593` (`_lower_lambda_immediate_call`) | `__imm_env_N` holds the captured values, unregistered, while the call arguments are still being evaluated |
| 3, and owned parameters | `F:5948-5949` (`_lower_lambda_block`) | `if not block.statements: return None`, before the scope is pushed and the prologue runs. The driver then emits the `Return` (`driftc.py:7521`, `8008`). No hook lists the parameters, and the captures never leave the env |

**The fifth shape is registered, but its hook does nothing (Confirmed, R72, R73).** `core.drop_value(move x)`, and the statement
`(move x);`, lower to a `MoveOut` directly followed by a `DropValue` of the result (`F:9041-9061`, `F:9147-9155`). `drop_flags`
gives a flag only to a local that passes `_has_user_moveout` (`drop_flags.py:457-498`), and that test ignores exactly this pair,
because the inline arm cleanup of the table above has the same form. A local whose only move is a discard on some paths thus has no
flag, and its hook skips it. If its type is a struct, the sweep then drops it without a check: once where the discard did not run,
though at the function's `Return` and not where the scope ends (R84, R85), and a second time where it did.

The last row of the table is the only exit of that kind. Every other `M.Return` built in `hir_to_mir.py` has a cleanup hook before
it, and the driver's own wrappers pass their parameters on to a call. A body `{ return; }` is not empty and takes the normal way.

Binderless `catch { … }` arms are not in the registry's list because `__try_err*` is registered (`F:8704`, `F:10103`). They
share the throw hook and its bug (R2).

### 1.3 Fresh count

**Observed:** 1,133 site-3 drops over the 969 compiled fixtures. All are unregistered locals, live on every path.

| class | drops | functions |
|---|---|---|
| 1, named binder | 1,121 | `std.concurrent::_check_duration` 969 (once per fixture), `VirtualThread<T>::join` 88, `join_timeout` 28, `spawn_on` 6, user code 30 (14 fixtures) |
| 2, `catch _` | 11 | user code (10 fixtures) |
| 3, immediate-lambda by-value capture | 1 | `closures_share_capture_arc_generic::__lambda_main_0_0::app` (`Arc`, SHARE) |
| any other local | 0 | – |

The corpus has no lambda with an empty body and an owned parameter, and no local that is discarded on some paths only, so the fourth
and the fifth shape do not show in this count. The same probe on small programs shows them: one drop of `z` in R72 on the base, and
for the fourth shape one site-3 drop of the parameter each, in `__lambda_go_0_0` for an immediate lambda (R34) and in
`__lambda_cb_go_0_0` for a callback (R35).

No String capture reached the neighboring String release band either: the corpus has none in an immediate lambda.

How it was counted:

- Universe: the 969 fixtures in `compiled_ok` of the reviewed corpus baseline (`manifest.json`). The fixture universe is
  unchanged since that baseline (1,338 included, 49 excluded).
- Probe: a scratch wrapper around `lang.driftc.driftc.main` that wraps `build_destructible_plan` and records every
  `Site3Drop` of every `Return`, with the function, the local, its ledger state, and whether `_register_drop_local` ever saw
  the name. The compile stops right after the plan slot, which is the last point that decides site-3 drops.
- Class: 1 or 2 if the local is stored from a `MoveOut` of a `__try_err*` slot (2 if the slot is `__discard*`); 3 if the
  capture prologue bound it as a by-value capture; otherwise "other".
- 298 fixtures were compiled one by one. The other 671 have no `std.concurrent` import and were compiled in groups of up to
  20 with each `module` name replaced by a unique one, so user functions stay attributable. Each group showed one stdlib
  drop, `std.concurrent::_check_duration`, which counts once per fixture.
- To save time the one-by-one runs reused the recorded decision for a non-`main` function whose lowered MIR was identical in
  an earlier fixture. On the three fixtures compared, results with and without this were equal.
- The count was then repeated from scratch over all 969 fixtures, without that reuse and with groups of up to 30 (795 grouped,
  174 one by one). Every row and the total came out the same. The per-drop records went with the Job handoff of that
  attempt.

The corpus is thin here. The drops come from few functions, it has one by-value capture in an immediate lambda, and it misses the
fourth and the fifth shape. The matrix in section 4 carries the proof; the corpus is only a regression check.

### 1.4 Defects live today (Observed)

All are LANGUAGE_BUGs, and all but R48, R72, R74, R75 and R82–R85 concern classes 1–3. They meet the registry entry's first trigger
("semantic leak … in EITHER known class").

| cause | repros | effect | fixed by slice |
|---|---|---|---|
| The throw hook drops the arm's own error even when an inner `try` in the arm catches the throw | R1, R2 | wrong value; SIGSEGV on `rethrow` | 2 |
| The binder is in no scope, so edges out of the arm miss it: `break`, a can-throw call to an outer `try`, a conditional `rethrow`/`move e` | R3–R8 | one error envelope leaked each | 2 |
| The binder's identity is found by scanning the arm body for the name; the scan has no case for `throw` and returns nothing for an unused binder, so the slot is just called `e` | R9, R10 | `e.n` reads 0; ICE | 1 |
| `_canonical_local` gives the **parameter's** slot to any binding that has a parameter's name and is not yet in `_local_binding_ids`. The constructor asks for every binding while that set is still empty | R43–R48 | ICE for a binder, or a `val` in a nested block, that shadows an owned parameter, even if the binder is used | 1 |
| Invented names that a program can also write: every `__match_binder_*` name skips the identity check, and `__imm_env_<N>`, `__env_<N>` and the collision suffix `__b<id>` are plain identifiers | R57–R62 | two values in one slot; today the compile fails in the lowering or in clang | 1 |
| Two storage places per by-value capture | R11, R12, R16, R17 | heap corruption; stale read; leaked String | 3 |
| Capture local in no scope | R13–R15, R18 | `destroy` never runs; leaks | 3 |
| An empty body returns before the prologue and the exit hook | R29, R31–R33 | the capture is never dropped: MOVE, SHARE and COPY | 3 (the throwing argument of R33: 4) |
| Drop flags, the sweep and its Array list go by spelling and skip source names that begin with `__` | R38–R42, R63 | such a capture leaks on the live path; an unconditional one leaks always | 3 |
| The overwrite cleanup goes by spelling too (`destructible_authority.py:223`, `string_ownership_analysis.py:994`) | R51–R56 | the value that a `__` capture held before an assignment is never dropped | 3 |
| A discard does not count as a move, so a value that is discarded on some paths gets no flag | R68–R71 (captures); R72, R74 (ordinary locals) | `destroy` runs twice, abort; leaked String; an assignment after it does not compile | 3; ordinary locals: child finding |
| The sweep drops the fifth shape at the `Return`, after every hook, and not where its scope ends | R84, R85 | `destroy` runs too late and in the wrong order | child finding `finding-conditional-discard-no-flag` |
| `cleanup_authoring` moves the drop of a flagged value to the edges into the hook's block, although statements of the scope come before the hook in that block | R75, R82, R83 | `destroy` runs too early | `work/finding-edge-drop-before-scope-end` |
| Env values have no owner while arguments are evaluated | R19, R25, R27, R28 | `destroy` never runs; leaked `Arc` stake and String | 4 |

Ten further defects were found on the way and filed as child findings; the first is a top-level finding now. The first two **must be closed before the sweep goes**
(section 5). The others are not needed for that:

- `work/finding-edge-drop-before-scope-end`: a value that is moved on some paths only is destroyed before the statements that
  follow the `if` (R75, R82, R83).
- `findings/finding-conditional-discard-no-flag`: the fifth shape, for ordinary locals, parameters and match binders (R72–R74).
- `findings/finding-typed-catch-view-scope`: borrowing `e.field` first in a nested block, then outside it, aborts.
- `findings/finding-arm-result-temporaries`: temporaries in an arm's result expression leak (`catch`) or dangle (`match`).
- `findings/finding-iife-return-only-in-try`: ICE, unrelated to cleanup.
- `findings/finding-tryexpr-nested-control-flow`: the checker accepts a nested `break`, `return` or `rethrow` in an
  expression-form catch arm, which spec 8.5 forbids.
- `findings/finding-rethrow-consumes-caught-error`: a second `rethrow`, or a read of the binder, after a `rethrow` that was
  caught inside the arm uses an empty error (SIGSEGV, or fields read as 0).
- `findings/finding-argument-values-on-throw`: an owned argument is never destroyed when a later argument throws, in any call.
- `findings/finding-double-underscore-locals`: an ordinary `val __x` that is moved on only some paths is never dropped on the others.
- `findings/finding-interface-overwrite`: assigning to an ordinary `var` of a callback type loses the old callback.

### 1.5 Registry statements that are no longer true, or never were

| registry says | now |
|---|---|
| 1,088 drops over 924 fixtures | 1,133 over 969 |
| `hir_to_mir.py:5768-5777`, `:5776` | `F:6063-6081` |
| site-3's Return drop "IS the live release authority" for class 3 | only for an unconditionally live struct or variant; not for String (its body local is a retained copy, so the env's stake is lost), Array, interface or conditionally moved captures |
| a binder has "inline drops on only some exit edges" and site-3 catches the rest | site-3 catches only edges that reach a `Return` with the binder live on **every** path |
| the forcing shapes "remain" to appear | the first one has appeared (1.4) |
| the two known classes, then three, are all the sweep serves | also owned parameters of empty lambda bodies, and ordinary locals discarded on some paths only (1.2, 1.3) |

## 2. Target model (Proposed)

### 2.1 Rule

One value, one **owner slot**, registered at creation in the scope that ends its life. Every other slot is a **carrier**:
it is emptied by `MoveOut` before the value is stored in the owner slot, and is never read afterwards. All release goes

`owner slot in _scope_stack` → `_emit_scope_cleanup_hook` → `CleanupHook` candidates → `cleanup_authoring` (`verdict_at`).

Lowering records the role of each owner slot in a new set, `MirFunc.owner_slots`: catch-arm slots, by-value capture locals and the
caller's env owner. After HIR→MIR five small things change, and all read that set:

| where | change | section |
|---|---|---|
| `drop_flags.py:122` | admits members, whatever their name is | 2.2 |
| `drop_flags.py:192` | for a member every `MoveOut` counts as a move, also one directly followed by `DropValue` | 2.2 |
| `destructible_authority.py:223` (`classify_destructible_locals`) | the same, so an overwrite of a member is planned like that of any local | 2.3 |
| `string_ownership_analysis.py:994` (`classify_string_array_locals`) | the same for Array members; this also gives them the zeroed header at function entry | 2.3 |
| `cleanup_authoring.py` | assertion | 3.2 |

No new instruction, no new pass, no runtime change, no ABI change.

### 2.2 Classes 1 and 2, and binderless arms: a catch-arm owner scope

Both `try` forms lower an arm through one pair of helpers:

```
open_catch_arm(arm, error_local):
    push an owner-only scope
    slot = canonical_local(arm.binder_id, arm.binder)     if the binder is named
         = "__caught_err" + fresh temp                    if it is "_" or absent
    append slot to the arm scope                           # creation-site registration
    add slot to func.owner_slots                           # its role, see "Drop flag" below
    v = MoveOut(error_local);  StoreLocal(slot, v)
    _current_catch_error = slot                            # restored on close
close_catch_arm():
    if the block is open: _emit_scope_cleanup_hook(scope_index = arm scope)
    pop the arm scope
```

- **Identity.** The slot name comes from the binding id the checker gave the arm. `HCatchArm.binder_id` already exists for
  the statement form; `HTryExprArm` needs the same field. `_find_binder_binding_id` is deleted.
- **A distinct id is not enough.** `_canonical_local` (`F:1380`) returns the parameter's own name when the binding has that name
  and is not in `_local_binding_ids`. The constructor (`F:604`) asks for every typed binding while the set is still empty, and the
  wrong answer is cached. So `catch A(e)` in a function with a parameter `e` stores the error into the parameter's slot (R43–R47).
  The new rule: **a parameter's raw name belongs to that parameter's binding id only.** The checker already has these ids
  (`TypedFn.param_bindings`, `type_checker.py:717`). All four driver constructions of `HIRToMIR` (`driftc.py:6381`, `7423`, `7721`,
  `7982`) pass them, and they are stored before the constructor's loop. Any other binding falls to the existing collision branch
  and gets `e.b<id>` before anything is cached; `_reserved_names` already starts with all parameter names (`F:575`). The order of
  the loop then no longer matters. The rule also fixes a plain `val` that shadows a parameter (R48).
- **Invented names must be names a program cannot write.** The rule above is not reached by every binding, and the suffix itself was a
  plain identifier. Four places are changed. All use the dot that `new_temp()` relies on already (`F:122-127`: the grammar has no
  dot in a name, and LLVM accepts it):

  | name today | made by | clash today | new form |
  |---|---|---|---|
  | `__match_binder_<N>_<src>` | `ast_to_hir.py:1314`, `const_share_synth.py:1108` | `_canonical_local` (`F:1371`) returns any name with this prefix before it looks at ids. A catch binder that the program calls `__match_binder_e` shares the slot of a parameter or local of that name (R57, R58) | `__match_binder_.<N>_<src>`; the shortcut asks for this form only. A name from the source takes the normal way, with parameter ids and collision check |
  | `__imm_env_<N>` | `F:5489` | a live `catch __imm_env_0`, or a local of that name, shares the slot of the caller's env (R59, R60) | `__imm_env_.<N>` |
  | `__env_<N>` | `F:5605`, `F:5903` | the lambda's hidden env parameter against a parameter of the same name (R61) | `__env_.<N>` |
  | `<name>__b<id>` | `F:1382` | a local that the program calls `e__b8` (R62) | `<name>.b<id>` |

  `__caught_err*`, `__imm_env_own*`, `__cap_in_*`, `__try_err*` and `__try_expr_tmp*` end in a `new_temp()` name and are safe
  already. One small helper makes and recognizes the match-binder name. `user_facing_binding_name` (`checker/__init__.py:62`) and
  the shortcut in `borrow_checker_pass.py:897` use it, so no diagnostic shows the new form. The three stage-2 name filters keep the
  old prefix test: it only admits more names, and an ordinary local called `__match_binder_x` would lose its cleanup without it.
  Package payloads carry HIR with these names and with the new `binder_id` field, so slice 1 raises `payload_version` from 2 to 3.
  The number stands in three places: the manifest writer (`driftc.py:14022`), the payload writer
  (`packages/provisional_dmir_v0.py:1827`) and the reader's check (`driftc.py:12193-12198`), whose message also says "this compiler
  requires payload_version 2". One constant in `provisional_dmir_v0.py` replaces all of them, the text included. The reader refuses
  any other version, as today; the pre-1.0 policy allows no second reader. Two existing tests pin the 2 (4.4, Q3).
- **Binderless arms use it too.** `__try_err*` becomes a pure carrier. This is what lets the throw hook go: every caught error
  is then in the scope stack.
- **`_` binders** need no name in the program, so `_canonical_local(None, "_")` and `__discard*` go away.
- **Drop flag by role.** A `rethrow` inside an inner `try` can be caught there, and the arm then goes on. The slot is moved out on
  that path and live on the other, so it is path-dependent at the arm end (R22–R24). `drop_flags` (`:122`) skips every `__` name
  except `__match_binder_*`. That would skip `__caught_err*`, and also a binder that the program itself calls `__e`: the grammar
  accepts such names (R37). So the exception is not one more prefix but the role: a `__` name is skipped unless it is a
  `__match_binder_*` **or in `func.owner_slots`**. All other compiler temporaries stay excluded as today. `cleanup_authoring` then
  drops the slot where its scope ends, on the paths where it is live (3.2, 3.3).
- **Which slots get a flag.** The name filter is only the first gate. The full rule for a member of `owner_slots`:

  1. its type needs a drop and is not zero-storage-safe (Array and variant get no flag, 3.2);
  2. the function has a `MoveOut` of it, **whatever is done with the result**;
  3. it may be live at a function exit, or it is path-dependent at a `CleanupHook` or at a `StoreLocal` that overwrites it (criteria
     2a, 2b and 2c, unchanged).

  Point 2 is new. Today `_has_user_moveout` ignores a `MoveOut` that a `DropValue` of the same value follows directly, to leave out
  cleanup that the compiler emitted itself. For an owner slot the pair can only come from the program. **Confirmed:** when
  `drop_flags` runs, scope cleanup is still a `CleanupHook`; lowering emits the pair in the places below, and none can name an owner
  slot once this slice has deleted the inline arm cleanup:

  | pair in `F` | local | owner slot? |
  |---|---|---|
  | 9041–9061 | the operand of `core.drop_value(move x)` | yes, written by the program |
  | 9147–9155 | the operand of a statement `(move x);` | yes, written by the program |
  | 8836–8845, 10243–10252 | inline arm cleanup | deleted here |
  | 2425–2429 | `__match_scrut_tmp*` | no |
  | 9519–9523 | `__assign_old_*` | no |

  With the old test `catch e { if k { core.drop_value(move e); } … }` has a path-dependent slot without a flag, and the assertion of
  3.2 stops the compile. The base runs that program right, so it would be a regression (R64–R67). Point 2 also cannot be dropped
  altogether (**Inferred**): seen from this pass a hook consumes nothing, so in a loop every arm entry looks like an overwrite of a
  live slot, and point 3 alone would give flags to binders that nobody moves.
- **Owner-only scope.** The arm scope holds the owner slot and nothing else. `_register_drop_local` skips it and registers in the
  scope below. A value that must live exactly as long as the caught error is added like the slot itself: appended to the arm scope
  directly and put in `owner_slots`. The typed-view child finding needs that. In the statement form the arm body has its own
  `lower_block` scope, so this changes nothing. In the expression form `arm.result` is lowered outside that block, and its
  temporaries must stay where they are today: the first prototype let the arm scope own them, and a program that runs today aborted
  on a dangling borrow (see `findings/finding-arm-result-temporaries`).
- **Expression form order.** Lower the block, lower `arm.result` with `_lower_owning_consume` (as `_lower_match` does), store
  it in `__try_expr_tmp*`, then close the arm. A result that is the binder itself is then moved, not copied and dropped.

### 2.3 Class 3: the immediate env is a carrier, the body local is the owner

**Callee** (`_emit_lambda_capture_prologue`, immediate lambdas, whole-local MOVE, SHARE and COPY captures):

```
p  = AddrOfField(env_param, slot)
MoveFromRef(local = "__cap_in_" + temp, ptr = p)    # takes the stake; no retain
v  = MoveOut("__cap_in_" …);  StoreLocal(capture_local, v)
register capture_local at the FRONT of the function scope, and add it to func.owner_slots
remove this capture from _lambda_capture_slots and _lambda_capture_name_to_slot (on a copy of the maps)
```

- Removing the capture from the slot maps is the important line. Reads, borrows, field access and type lookup
  (`F:1503`, `F:3292`, `F:4040`, `F:11935`, `F:12112`, `F:12548`) consult those maps; `move x` and whole-name assignment
  already use the body local. After the prologue they all use the body local, and the capture is an ordinary local.
- `MoveFromRef` rather than `LoadRef` + `StoreLocal`: with the latter the pipeline retains a String and loses the env's
  stake (R16). The hop through `__cap_in_*` uses an existing shape (`_move_from_callback_capture_slot`, `F:3922`). Storing
  directly with `MoveFromRef(capture_local)` would need a `drop_flags` change, because that pass sets a flag only on
  `StoreLocal`.
- The driver keeps using its own capture map after lowering (`driftc.py`, the loop over `remapped_capture_map`), so the
  prologue must not mutate the shared dict.
- **Role: flag.** A capture called `__z` gets the same treatment on a conditional move as one called `z`: a flag for a struct, a
  String or an interface (R38, R39, R42), the unguarded drop of zeroed storage for an Array or a variant (R41, R63; see 3.2). A
  discard is such a move, by the rule of 2.2: `if k { core.drop_value(move z); }` and `if k { (move z); }` give `z` its flag (R68,
  R69, R71). The same flag guards the drop before a later `z = new` (R70), which the base refuses to compile.
- **Role: overwrite.** `z = new` in the body is a plain `StoreLocal(z)` (`F:9442-9454`). The drop of the old value is planned
  afterwards, for the locals that two classifiers name, and both leave out `__` names. A capture `__z` would lose its old value
  (R51–R56), against spec 16.1.1 ("destroyed exactly once when it leaves scope or is overwritten"). Neither the exit hook nor the
  assertion of 3.2 nor a site-3 count can see that. So both classifiers admit `func.owner_slots`:

  | type of the capture | classifier | drop before the store |
  |---|---|---|
  | struct, `Arc`, variant | `classify_destructible_locals` | site-4 plan entry; flag-guarded if a struct is live on only some paths (R55). A struct without a user `destroy` inside gets the null-safe entry in its place: an unguarded drop, with the slot zeroed at function entry from the same set |
  | Array | `classify_string_array_locals` | `ArrayDrop` in `overwrite_cleanup.py:114`. The same set gives the slot a zeroed header at function entry (`ownership_normalization.py:190-204`), so the drop before the prologue's own store is a no-op. Drop and zeroing must come from one set, or that first drop reads an uninitialized header |
  | String | `classify_string_array_locals` | no change: strings are not filtered by name |
  | interface | none, for any local | not covered here: `DropClassifier.type_needs_drop` has no interface case, so an ordinary `var` loses the old value too. Filed as `findings/finding-interface-overwrite` |

  The prologue's store and the store into `__imm_env_own*` are first stores of an uninitialized or moved-out slot. For site-4
  types the ledger answers `MUST_NOT_DROP`, in a loop too (R26); for the others the drop meets zeroed storage. Slice 3
  adds a check to the planner: a member of `owner_slots` whose type `DropClassifier.type_needs_drop` calls droppable must be in one of
  the sets above, or the compile stops with an internal error. It asks that function and not `compute_drop_policy`, because the two
  disagree on interface types and on structs whose only droppable field is one, such as the env of R18.
- **Empty body.** `_lower_lambda_block` drops its early return for `{}`. It pushes the scope, runs the prologue, and for a block
  without statements emits the function-scope hook, pops the scope and returns no value, as the fall-through of any other body does.
  The driver then emits the `Return` as before. An immediate `{}` thus takes the captures from the env and drops each once at its
  exit (R29, R31–R33); the outer binding of a SHARE stays live and usable. A callback `{}` goes the same way, but its prologue still
  leaves MOVE and SHARE captures in the heap env (R36), so only its parameters, and its own copy of a COPY capture, are dropped
  there. Owned parameters of both lambda kinds are now dropped by the hook and not by the sweep (R34, R35).
- COPY is included because it has the same two copies and the same leak (R17). REF captures and projected captures stay in
  the env.

**Caller** (`_lower_lambda_immediate_call`):

```
env_val = ConstructStruct(...)                    # moves, copies or shares each captured value, as today
push an owner-only scope                          # the same kind of scope as in 2.2
own = "__imm_env_own" + fresh temp;  append own to that scope and to func.owner_slots;  StoreLocal(own, env_val)
evaluate the call arguments
v = MoveOut(own);  StoreLocal(__imm_env_.N, v)
pop the scope                                     # own is MOVED_OUT here, so no hook is needed
call(AddrOfLocal(__imm_env_.N), args)
```

- **Why a scope of its own.** An Err edge cleans up the scopes from `scope_index_at_entry` up. A statement-form `try` lowers its
  body in a new scope, but an expression-form attempt is lowered with none (`F:8726-8743`). An env registered in the current
  scope is then below that range: `try (| | captures(move z) => …)(fa(n)) catch { 0 }` would miss it (R25). The new scope is
  always above the index of every `try` that encloses the call, in both forms, and above 0 for the function-exit hook.
- **It ends before any join.** The scope is popped in the block that did the `MoveOut`. Every edge that leaves while it is open
  sees `own` LIVE; no hook after it lists `own`. So `own` is never path-dependent at a hook and needs no flag.
- **Argument temporaries keep their lifetime.** `_register_drop_local` skips owner-only scopes, so a temporary borrowed by an
  argument is registered where it is today and outlives the call.
- Building `env_val` cannot throw: `move` and `copy` are not calls, and `Share::share` is declared `nothrow`
  (`stdlib/std/core/shareable.drift:160`). No captured value is without an owner at an unwinding edge.

Capture effects still happen before argument evaluation, as spec 22.2 requires.

### 2.4 What replaces each piece of current code

| today | replaced by |
|---|---|
| inline `MoveOut` + `DropValue` for binderless arms (`F:8836`, `F:10243`) | arm-end hook |
| inline `MoveOut` + `DropValue` for binders (`F:8841`, `F:10248`) | arm-end hook |
| single-candidate throw hook (`F:9960`) | nothing new: the existing hook after the store into the outer `error_local`, or the function-exit hook. The arm scope is listed when the throw leaves the arm and not listed when an inner `try` catches it |
| `MoveOut` in `_visit_stmt_HRethrow` | unchanged; it now moves out of a registered slot. If an inner `try` catches the rethrow, the arm-end hook drops the slot on the other path only (3.2) |
| missing cleanup for `break`, `continue`, `return` and can-throw calls in arms | their existing scope hooks now list the slot |
| the site-3 drop of an empty lambda body's parameters | the function-scope hook, which an empty body now gets (2.3) |
| the site-3 band | nothing |

### 2.5 Immediate and callback lambdas

| | immediate | callback (capture ownership unchanged) |
|---|---|---|
| env storage | caller's stack, one call | heap, many calls |
| owner of a MOVE or SHARE capture | body local, for the one call | env field, until the callback is dropped |
| body reads | the local | the env field |
| empty body `{}` | prologue and exit hook run; captures and parameters dropped at the exit | exit hook drops the parameters; captures stay in the env |
| release | `CleanupHook` in the callee; caller's hook if the call is never reached | env drop thunk, guarded by `__live{slot}` for captures that can reach a user `destroy` |
| why it differs | the body runs once, so it can take the values | the body may run again, so it must not empty the env |

The guard is the existing `_lambda_is_callback`. The early `continue` for callback MOVE/SHARE captures (`F:6054`) stays.

### 2.6 Alternatives rejected

- **Register the class-3 local and change nothing else.** Fixes R13, R14 and R18; leaves R11, R12, R16 and R17.
- **Make the env field the owner, as for callbacks.** Then the caller must drop the env after the call, a moved capture needs
  live flags on the stack env, and every body access stays a special case. More code for the same result.
- **Keep the throw hook but skip it for inner tries.** Fixes R1 and R2 only.
- **Register the binder in the scope around the `try`.** The slot is then live on only some paths at that scope's exit. That
  is the path-dependent Error case nobody drops, and a nested expression-form `try` would still miss its outer edge.
- **Fix the spelling cases with more prefixes, or by renaming user names.** A list of prefixes is wrong again for the next
  name. The lowering knows the role when it makes the slot.
- **Reserve every `__` name in the grammar.** It would hide the spelling cases, but it rejects programs that compile today and needs
  a language decision. The role set is right with or without it.
- **Widen the sweep to path-dependent errors and flag-managed locals.** Keeps a second drop authority, and cannot fix R1, R2,
  R9–R12 or R16–R19.

### 2.7 Prototype evidence (Observed)

A throwaway patch (246 changed lines in ten files, 42 of them the deleted `_has_user_moveout`: `ast_to_hir.py`,
`checker/__init__.py`, `const_share_synth.py`, `driftc.py`, and in stage 2 `hir_to_mir.py`, `mir_nodes.py`, `drop_flags.py`,
`cleanup_authoring.py`, `destructible_authority.py`, `string_ownership_analysis.py`; scratch only, not proposed as the
implementation) does 2.2, 2.3 and the assertion of 3.2. Its binder identity uses `HCatchArm.binder_id` when present and the old scan
otherwise. It does not raise `payload_version`. The planner check of 2.3 and the change in the borrow checker were tried in a copy
only: R18, R51, R52, R55 and R59 give the same results with them, and with the two classifiers put back to their old form the check
stops R51 and R52.

This is the sixth version. The five reviews of this design showed the earlier ones to be wrong, and programs confirm it:

| version | what it missed | seen in |
|---|---|---|
| first | no drop flag for `__caught_err*`; `__imm_env_own` in the current scope | R22 and R23 leaked, which are clean on the base; R25 and R27 not fixed |
| second | flag by prefix; empty bodies; parameter names | R37 leaked one error (net 6), which is clean on the base; R29, R31, R38 and R43 as on the base, R34 still dropped by the sweep |
| third | overwrite by prefix; invented names that a program can write | R51–R56 lost the old value; R57–R61 did not compile, as on the base |
| fourth | a discard did not count as a move | R64, R65, R68 and R71 stopped at the assertion of 3.2. R64 and R65 run right on the base |
| fifth | a flagged drop could run before the statements that follow the `if` | R76, R77 and R81 destroyed the value too early; the base runs them right |

The sixth version has the end state of section 5 before slice 5. It includes the fixes of `finding-edge-drop-before-scope-end` (one
condition in `cleanup_authoring`) and of `finding-conditional-discard-no-flag` (every `MoveOut` counts for **all** locals, not only
for owner slots). Its assertion is the one of 3.2. All results below are for this version unless a line says otherwise.

- R1–R85 behave as `REPROS.md` lists; every one ends at the clean allocation baseline. The assertion never fired in them or in the
  corpus.
- Destruction order: in R75–R85 every `destroy` comes where spec 4.12 puts it. On the base only R76, R77 and R81 have that.
- With the rule of 2.2 for owner slots only (fifth version), R64–R71 give the same results, and R72–R74 are as on the base.
- Deleting the sweep on top of that owner-slot-only version turns R73, which runs right on the base, into a leak (net 3, no
  `destroy`). On the full fifth version R72 and R73 stay right without the sweep. This is why that child finding comes before slice
  5.
- Final MIR of R64 and R79: a flag; the statements after the `if`; then one `DropValue` behind the flag. Nothing on the edges.
- The condition of `finding-edge-drop-before-scope-end` alone, on the base: R75, R82 and R83 get the right order, R76 stays right,
  and 133 tests in 24 files pass.
- The probe of 1.3 finds zero site-3 drops over 836 of the 969 fixtures: all 795 without `std.concurrent`, and 41 of the 174
  with it (every one with `catch` in its own code, every twelfth, and the only class-3 fixture,
  `closures_share_capture_arc_generic`). The other 133 were not run. On the base, the same
  run over the same 836 finds 30 named-binder, 11 `catch _` and 1 capture drop in user code, all rows of the 1.3 table.
- The probe also finds none in R29, R34 and R35.
- 19 stage-2 files (the first two rows of 4.4, the site-3 and destructible files, `test_cleanup_authoring*`, `test_drop_flag*`),
  `stage2/test_cleanup_plan.py`, `driver/test_match_arm_move_local_result_scope.py`,
  `stage2/test_hir_to_mir_path_insensitive_moved_locals.py` and `stage2/test_match_arm_end_binder_authoring.py`: 196 passed.
- 32 driver files (the other driver files of 4.4 and 3.4, related lambda, throw and match files,
  `test_temp_user_name_collision_codegen.py` and `test_array_remove_conditional_move_path_dependent_blocker.py`): 186 passed.
- 27 more files for the other code that the prototype touches: match binders, `const_share` synthesis, overwrite cleanup,
  normalization and arrays, 6 driver and 21 stage-2 files: 143 passed.

A zero site-3 count does not prove that every value is released: R25 has no site-3 drop on the base either. The programs and the
matrix of section 4 are the evidence for that.

An earlier trial with a wider assertion, for every candidate without a `__` name, broke one test,
`test_authoring_skips_path_dependent_non_variant`: it pins the silent skip for a local outside `owner_slots`. The design keeps the
assertion to `owner_slots`, and that test needs no change.

It does not cover the other child findings, and no valgrind or ASAN lane was run on it.

## 3. Proof obligations

### 3.1 Every edge out of the owner slot

`B` is the caught-error slot, `T` the current outer try's `error_local`. "Skip" is `MUST_NOT_DROP` from state `MOVED_OUT`.

| edge | required MIR order | state of `B` at the hook | result |
|---|---|---|---|
| dispatch → arm | `MoveOut(__try_err)` before `StoreLocal(B)` | `__try_err` MOVED_OUT, `B` LIVE | one owner |
| arm falls through | arm-end hook, then `Goto` | LIVE | dropped once |
| `return` in the arm | value evaluated, then function-exit hook | LIVE | dropped once |
| `break` / `continue` out of the arm | loop hook | LIVE if the loop encloses the arm; not a candidate if the loop is inside it | right in both cases |
| new `throw` or Err call edge, outer `try` | `StoreLocal(T, new)`, then hook from `scope_index_at_entry` | LIVE | dropped once |
| same, caught by a `try` inside the arm | same hook, whose index is above the arm scope | not a candidate | `B` survives (R1, R2) |
| new `throw` or Err call edge, no outer `try` | function-exit hook, then `ConstructResultErr` | LIVE | dropped once |
| `rethrow`, `throw e`, leaving the arm | `MoveOut(B)` **before** `StoreLocal(T)` or `ConstructResultErr`, and before the hook | MOVED_OUT | skip |
| `rethrow` or `throw e` on some paths, caught by a `try` inside the arm (R22–R24) | `MoveOut(B)` before the store into the inner `error_local`; the inner arm owns the value from then on | not a candidate on that edge; path-dependent where the arm goes on | inner arm drops it once; arm end drops `B` on the path without the rethrow only |
| `move e` on some paths | `MoveOut(B)` at the move | path-dependent at arm end | one drop at the end of the arm on the other paths, after the statements that follow the `if` (3.3) |
| `core.drop_value(move e)` or `(move e);`, always | `MoveOut(B)`, `DropValue` of the result | MOVED_OUT | dropped once, at the discard; hooks skip |
| the same on some paths (R64–R67) | the same; the flag is cleared at the `MoveOut` | path-dependent at arm end, and at every hook that lists `B` after the paths meet | dropped at the discard on that path; as in the row above on the others |
| error in a `nothrow` function with no handler | `ErrorRaise`, `Unreachable` | not applicable | process aborts, no release needed |

After a `rethrow` caught inside the arm, `B` is MOVED_OUT or path-dependent, not LIVE, at every later edge of this table (fall
through, `return`, `continue`, new `throw`). The hook is the same; the flag, or the path that was taken into the hook's block,
decides.

For a capture local `C` and its env:

| edge | required MIR order | result |
|---|---|---|
| source → env, `move` | `MoveOut(src)` before `ConstructStruct` | source MOVED_OUT, skipped at its scope exit |
| source → env, `share`, `copy` | `Share::share(&src)` or the copy, before `ConstructStruct`; **no** `MoveOut(src)` | only the new value goes into the env. The source stays LIVE, stays usable, and is dropped at its own scope exit (spec 22.2.2, 22.2.4), whether the call returns or an argument throws (R27, R28) |
| argument throws: caught by a `try` of this function, either form, or leaving the function | hook lists `__imm_env_own`, LIVE, because its scope is above `scope_index_at_entry` | every captured value dropped once, before the handler runs (R19, R25) |
| env → callee | `MoveOut(__imm_env_own)` before the store and the call | skipped in the caller on normal and Err return |
| callee entry | `MoveFromRef` empties the env field; `MoveOut(__cap_in)` before `StoreLocal(C)` | `C` LIVE, the env is never read or dropped again |
| `return move x`, `eat(move x)`, nested `captures(move x)` | `MoveOut(C)` | skip; if conditional, by type as in 3.2, and on the live path at the exit, after everything the body still runs (R78) |
| discard: `core.drop_value(move x)` or `(move x);`, always or on some paths | `MoveOut(C)`, flag cleared, `DropValue` of the result | dropped once, at the discard; on the other paths once at the exit, after everything the body still runs (R68, R69, R71, R79–R81); an Array or variant by its zeroed storage |
| `x = new`, on a live, a moved-out or a sometimes moved-out `C`, moved or discarded | new value evaluated, then load and zero `C`, drop the old value, `StoreLocal(C, new)` | the old value is dropped once, before anything reads the new one; the new one once at exit. A moved-out `C` is not dropped again (R51–R56, R70) |
| normal or throwing exit of the body | function-scope hook lists `C` | dropped once |
| exit of an empty body `{}` | same prologue as above, then the function-scope hook, then the driver's `Return` | `C` and every owned parameter dropped once (R29, R31–R35) |

For a binder or local `B` that shadows an owned parameter `P` of the same name:

| edge | required MIR order | result |
|---|---|---|
| any store into `B` | `B` is `e.b<id>`, `P` is `e`: two names, two entries in `local_types` | `P` keeps its value and type |
| exit of the arm or block | hook lists `B` only | `B` dropped once |
| exit of the function | function-scope hook lists `P` | `P` dropped once (R43–R48) |

The same holds if the common name is `__match_binder_e`, and if `P` is a local (R57, R58). An invented slot (`__imm_env_.<N>`,
`__env_.<N>`, `__caught_err*`) never has the name of a source binding (R59–R61), nor does a suffixed one (R62).

### 3.2 Path dependence cannot be silent

`cleanup_authoring` skips a path-dependent candidate of a zero-storage-unsafe type that has no drop flag, without a word
(`_KIND_SKIP`). Error and the env struct are such types. So every slot of this design needs one of three things: it is never
path-dependent at a hook, or it has a flag, or its type is zero-storage-safe. The type decides between the last two:

| type | conditional move | release | evidence |
|---|---|---|---|
| struct, String, interface, Error | the slot gets a drop flag (`drop_flags.py`), by the full rule of 2.2: any name, any `MoveOut`, a discard included | one drop at the hook, behind the flag. If the hook is the first instruction of its block, one drop on each incoming edge where the value is live instead: nothing can run between the two places (3.3) | **Observed** for R64 (Error) and R79 (struct): a flag, and one `DropValue` behind it after the statements that follow the `if` |
| Array, variant | **no flag**: `zero_storage_drop_safe` types are left out on purpose (`drop_flags.py:133-143`) | one unguarded drop at the hook (`cleanup_authoring.py:376-392`). `MoveOut` loads the value and zeroes the slot (`ownership_normalization.py:253-281`), so on the moved path the drop sees a zeroed header or tag 0 and does nothing | **Observed** for R41 and R63: no flag, `ZeroValue` and a store right after the moving load, one `DropValue` after the join |

A clean allocation count proves one release in both cases. It does not show which of the two ways was taken; the pins of 4.3 do.

| slot | path-dependent at a hook? | handling |
|---|---|---|
| named binder, by-value capture local | yes: conditional `move`, conditional discard, conditional `rethrow` or `throw e` | in `owner_slots`, so the table above holds whatever the name is and whatever is done with the moved value: flag for R5, R6, R13, R14, for R64–R71, and for R37–R39, R42, R49 with `__` names; zeroed storage for R41 and R63 |
| `__caught_err*` | yes: conditional `rethrow` caught inside the arm. Its only `MoveOut` is `rethrow`, but that ends the block, not the arm | in `owner_slots` (2.2); R22–R24 |
| `__imm_env_own*` | no: its scope is closed in the block of its `MoveOut` (2.3) | assertion |
| `__try_err*` | yes, at hooks of the scope around the `try` | the skip is right: the slot holds zero except between the store and dispatch, and every way out of dispatch starts with `MoveOut` |
| `__cap_in_*`, `__imm_env_.<N>` | in no scope | emptied before the next use; never a candidate |

**The place of the drop is part of the obligation.** `cleanup_authoring` has two ways to release a flagged candidate. If every
candidate of a hook is path-dependent and flagged, it prefers to drop on the incoming edges of the hook's **block**
(`_try_per_arm_elaboration`, `cleanup_authoring.py:622-769`). It does not look whether the hook comes first in that block. In `if k
{ eat(move z); } work(); }` the call and the hook share the block after the `if`, so on the path that keeps `z` its `destroy` runs
before `work()`. If the hook has any other kind of candidate, one that is live or moved for certain on all paths, the drop stays at
the hook, and the time is right. The base does this for ordinary locals today (R75, R82, R83). Slice 3 would send captures the same
way (R78–R81), and the rule for ordinary locals would send R76 and R77 there, which are right today.

`finding-edge-drop-before-scope-end` closes it: **the edge form only if the hook is the first instruction of its block; otherwise
the flag-guarded drop at the hook, which exists already.** An edge drop is then at the end of a predecessor with nothing after it
but the jump. Two scopes that end together keep their order: the drops of the inner hook stand before the outer hook, which then is
not the first instruction any more, or they are on the edges already, and the outer ones are appended after them. It must be closed
before slice 3 and before `finding-conditional-discard-no-flag` (section 5). For Error slots nothing can be seen (3.3), so slice 2
does not wait for it.

**One release over the two arms of R22.** On the `rethrow` path: `MoveOut(B)`, flag cleared, store into the inner `error_local`,
`MoveOut` into the inner arm's slot, one drop at the inner arm's end. `B` is moved out and its flag is off, so the outer arm-end
hook does nothing. On the other path: the inner `error_local` is zero and its arm does not run, `B` is live with its flag on, and
the outer hook drops it once. In a loop, the store at arm entry sets the flag again for each new error (R24).

**No program reaches the assertion.** The store into an owner slot dominates every hook that lists it, and only a `MoveOut` can
empty the slot (`ownership_ledger.py:749`; a `LoadLocal` that feeds a `Return` also counts as one, but it ends the path). So a slot
that is path-dependent at a hook or at an overwrite has a `MoveOut`: points 2 and 3 of the rule in 2.2 both hold, and it has a flag
unless its type needs none. Before the fifth version this step was missing, because the pair of a discard was not counted.

**Fail closed.** Slice 2 adds an assertion to `cleanup_authoring`: a candidate in `func.owner_slots` must never reach the silent
skip while path-dependent. The test is membership in the set, never the spelling, so it covers a binder `__e` and a capture `__z`
too. A path-dependent member of a zero-storage-safe type never reaches the skip, so the assertion asks for no flag there. Slices 3
and 4 add their slots to the set and are covered from then on. A new shape then stops the compile as an internal error and does
not leak. Temporaries that are not in the set (`__borrow_tmp*`, `__try_err*`, result temporaries) keep today's skip.

### 3.3 Destruction order

| values | today | target | visible? |
|---|---|---|---|
| caught error, fall-through | after the arm body's locals | same | no |
| caught error, `return` or propagation | at the Return, after every hook | with the arm scope, before outer locals (spec 4.12) | no: `drift_error_release` frees three strings and the envelope and runs no user code (**Confirmed**, `error_dummy.c:71`) |
| captures against body locals and parameters | after both | after both (registered at the front of the function scope) | no change |
| a capture moved or discarded on some paths, on the other paths | never (R78), or by the sweep at the Return, after every statement (R81) | at the exit of the body, after every statement and every body local (R78–R81). Needs `finding-edge-drop-before-scope-end` first | R81 no change; R78 **yes**, a fix |
| an ordinary local or parameter discarded on some paths, on the other paths | by the sweep at the Return, after every hook: right for R76 and R77, too late or in the wrong order for R84 and R85 | at the end of its own scope, in reverse declaration order (spec 4.12). Child finding `finding-conditional-discard-no-flag`, after the edge finding | R76, R77 no change; R84, R85 **yes**, a fix |
| an ordinary local moved on some paths, on the other paths | before the statements that follow the `if` when every candidate of the hook is moved on some paths only (R75, R82, R83), otherwise at the end of the scope | at the end of its scope, always (spec 4.12). `work/finding-edge-drop-before-scope-end` | **yes**, a fix |
| several captures among themselves | by local **name** (R20) | env field order, the same as callbacks (R21) | **yes** |
| several owned parameters of an empty lambda body | by local **name**, from the sweep (R50) | last declared first, the same as in the body `{ return; }` and in any other function | **yes** |
| captures the sweep missed | never | with the others | **yes**, a fix |
| captures, when an argument throws | never | on the unwinding edge, before the handler and before the temporaries of earlier arguments | **yes**, a fix |

The third row is why captures go at the front of the scope and not after the parameters. The two rows about names ("by local
**name**") are the only deliberate changes of an order that no rule calls wrong. The rows marked "a fix" bring the order that spec
4.12 asks for: locals are destroyed "in reverse declaration order when a block closes". A lock or a lease that a program gives away
on some paths only must hold until the scope ends on the others. No early destruction is kept, so there is no conflict with the spec
to decide. Name order means renaming a variable changes destruction order. The spec says a captured value "is dropped with the
closure environment" (22.2.4) and gives no order among captures; env order makes both lambda kinds agree. For the parameters, `{}`
then agrees with `{ return; }`. See 6.2, Q1.

### 3.4 Historical bugs stay fixed

| bug | why it cannot return | pin |
|---|---|---|
| throw-unwind Destructible drop | the hook after the store into `error_local` is unchanged; it only gains candidates | `memcheck/test_throw_unwind_destructible_drop.py`, `…_call_err.py`, `…_cross_pkg_…` |
| unmatched typed catch, double free | the `MoveOut(error_local)` in both dispatch fall-throughs is unchanged and still precedes `_propagate_error` | `memcheck/test_unmatched_typed_catch_propagate_no_uaf.py` |
| typed-catch binder into a constructor field, double free | fixed in the checker (`E_TYPED_CATCH_BINDER_NOT_VALUE`); the binder's type stays `Error` | `driver/test_typed_catch_binder_native_ctor_field.py` |
| match-arm `move` yields a zeroed variant | caused by a hook placed before the result was consumed; 2.2 fixes the order as consume result, store it, then hook | `driver/test_match_arm_move_local_result_scope.py`, plus new `try_expr_arm_result_moves_binder` |
| VT-capture atexit UAF | callback path, untouched | `driver/test_vt_capture_implicit_move_atexit_uaf.py` |
| cb_drop phantom destroy of moved-out captures | callback path, untouched. The same hazard exists for the immediate env only if somebody drops it after the callee emptied it; `MoveOut(__imm_env_own)` before the call prevents that | `driver/test_cb_env_destructible_capture_flags.py`, plus new `imm_capture_env_dropped_once` |

## 4. Test plan

### 4.1 New e2e fixtures (`lang/tests/codegen/e2e/`)

They check exit code and output, so they run in the normal lane, in ASAN with `DRIFT_ASAN=1`, and join the ownership corpus.

| fixture | shapes | slice |
|---|---|---|
| `catch_binder_sibling_throw_use` | R9, both `try` forms | 1 |
| `catch_binder_unused_shadows_owned_local` | R10, typed and catch-all | 1 |
| `catch_binder_shadows_owned_param` | R43–R47: the outer owner is a **parameter**, of a function and of a lambda; statement and expression form; binder unused, used, conditionally rethrown. Each run reads the parameter after the `try` and prints its `destroy` once. R48: a `val` in a nested block | 1 |
| `source_names_like_invented_names` | the R43, R44 and R46 programs with every `e` called `__match_binder_e` and `__match_binder_1_e` (R57); the outer owner a local (R58); a live `catch __imm_env_0`, read after an immediate call with a capture (R59), and a local of that name (R60); a lambda parameter and a capture called `__env_0` (R61); a local called like today's collision suffix (R62) | 1 |
| `catch_arm_inner_try_keeps_error` | R1 with named binder, `_`, none; explicit throw and call; three nesting levels | 2 |
| `catch_arm_inner_try_then_rethrow` | R2, same variants, with and without an outer `try` | 2 |
| `catch_arm_rethrow_caught_inside` | R22–R24: conditional `rethrow` caught by an inner `try`; `catch _`, none, named; condition true and false; then fall through, `continue`, new `throw`; in a loop. The named rows run with `e` and with `__e` (R37), and so does the conditional `rethrow` out of the arm (R49) | 2 |
| `catch_binder_conditional_discard` | R64–R67: `core.drop_value(move e)` and `(move e);`, always and on some paths, both branches; `catch e`, `catch A(e)`, `catch __e`; then fall through, `return`, `continue`, a new can-throw call; in a loop; expression form | 2 |
| `try_expr_arm_throwing_call` | R8: a can-throw call in an expression-form arm, caught by an outer `try` of the same function; named, `_`, none | 2 |
| `try_expr_arm_result_moves_binder` | arm result is the binder, a value from it, a call that throws | 2 |
| `try_expr_arm_result_temporary` | the shape that aborted in the first prototype; pins today's behavior | 2 |
| `imm_capture_mutate_and_assign` | R11, R12, `&mut` method call, field write, nested immediate and callback re-capture | 3 |
| `imm_capture_overwrite` | assignment to a MOVE capture, each with the names `z` and `__z`, payloads built at run time (heap): D (R51), Array (R52), String, a struct holding an Array (R53), `Optional<D>` (R54), `Arc`; after a conditional move (R55) and after a conditional discard (R70), both branches; three times in a loop (R56). The output must show the old value's `destroy` **before** the first read of the new one, and the new one's once at exit | 3 |
| `imm_capture_conditional_move` | R13, R14, both branches, with and without `return` in the branch; each also with the capture named `__z` (R38, R39), and as Array, String and `Optional<D>` (R41, R42, R63); `__z` never moved (R40). All of it again with the move as a discard, `core.drop_value(move z)` and `(move z);` (R68, R69, R71), also for `Callback0<Int>` and `Arc` | 3 |
| `imm_capture_drop_at_scope_end` | R78–R81: a MOVE and a SHARE capture, moved into a call and discarded on some paths, both branches; **output after the `if`**, then a nested block with a droppable local; the same with a second live capture. `destroy` must come after all of it. For SHARE the outer `Arc` is consumed by an argument, so that the capture holds the last stake | 3 |
| `lambda_empty_body_owners` | immediate `{}` with MOVE, SHARE, COPY (R29, R31, R32), each next to its `{ return; }` twin (R30); the outer `Arc` is read after the call; the argument throws or succeeds (R33); owned parameter, immediate and callback (R34, R35), and two of them in order (R50); callback `{}` with MOVE and SHARE, called twice, captures dropped once with the callback (R36) | 3; the throwing argument of R33: 4 |
| `imm_capture_destruction_order` | R20 with parameters and body locals, compared with the callback form | 3 |
| `imm_capture_env_dropped_once` | R19 (handler in the caller); R25 (handler around the call, expression form) and the same in statement form; R26 (loop, both outcomes); a body that throws; a nested immediate call as argument. Checks that a failed argument destroys the capture once **before** the handler prints, and that a successful one transfers it once to the callee | 4 |
| `imm_capture_source_after_share_copy` | R27, R28: the outer `Arc` or String is read after the call, after success and after a locally caught argument error; both owners released once | 4 |

### 4.2 New memcheck files (`lang/tests/memcheck/`), parametrized

Each case asserts exit code, zero definite or indirect leaks, and zero errors. Payloads must be heap strings. Valgrind and
allocation counts cannot see **when** a value is destroyed. So every row with a value that is moved or discarded on some paths also
prints after the `if` and after a nested block, and compares the whole output.

`test_catch_arm_error_lifetime.py` (slice 2). Rows are how control leaves the arm, columns how the error is bound.

| exit | `catch A(e)` | `catch e` | `catch _` | `catch` |
|---|---|---|---|---|
| falls through | ✓ | ✓ | ✓ | ✓ |
| `return` | ✓ | ✓ | ✓ | ✓ |
| `break`, `continue` (R3) | ✓ | ✓ | ✓ | ✓ |
| `rethrow` out of the arm: always, conditional (R5) | ✓ | ✓ | ✓ | ✓ |
| conditional `rethrow` caught inside the arm (R22–R24): condition true, condition false | ✓ | ✓ | ✓ | ✓ |
| new `throw`: outer `try` / none | ✓ | ✓ | ✓ | ✓ |
| can-throw call: outer `try` (R4) / none / inner `try` | ✓ | ✓ | ✓ | ✓ |
| `throw e`, `move e` conditional (R6) | ✓ | ✓ | – | – |
| discard of `e`, always; on some paths, taken and not taken: `core.drop_value(move e)` (R64), `(move e);` (R65) | ✓ | ✓ | – | – |

The two conditional `rethrow` rows, the `move e` row and the discard row run a second time with the binder called `__e` (R37, R49),
both branches. Three more cases have the binder shadow an owned parameter (R43, R46 with both branches, R47).

Every cell runs in statement form; R3–R7, R22–R24, R64, R65 and R67 are the seeds. `break`, `continue`, `return` and `rethrow` are
tested **only** there: spec 8.5 forbids them in an expression-form catch block. Expression form runs four rows: falls through; new
`throw`; can-throw call (outer `try`: R8 is the seed / none / inner `try`); discard (R66).

One negative driver case goes with them, for the forbidden shape: a `break` inside an `if` in an expression-form arm must be
rejected with `E-TRYEXPR-CONTROLFLOW`. Today the checker accepts it and the program leaks the error. That is a checker defect,
filed as `findings/finding-tryexpr-nested-control-flow`; the case belongs to that finding, not to slice 2.

`test_immediate_capture_lifetime.py` (slices 3 and 4). Types: String, `Array<String>`, a Destructible struct, a struct holding
an Array, `Optional<D>`, `Callback0<Int>`, `Arc<App>`.

| exit | `move` | `share` (Arc) | `copy` (String) |
|---|---|---|---|
| empty body `{}` (R29, R31, R32) | ✓ | ✓ | ✓ |
| empty body `{}`, argument throws / succeeds (R33, slice 4) | ✓ | ✓ | ✓ |
| `{ return; }`, capture unused (R30) | ✓ | ✓ | ✓ |
| body with other statements, capture unused | ✓ | ✓ | ✓ |
| normal, capture read / mutated | ✓ | ✓ read | ✓ |
| body throws | ✓ | ✓ | ✓ |
| `return move x`; conditional `move x`, both branches | ✓ | ✓ | – |
| discard on some paths, both branches: `core.drop_value(move x)`, `(move x);` (R68, R69, R71) | ✓ | ✓ | ✓ |
| the two rows above with the capture called `__z`, both branches (R38, R39, R41, R42, R63) | ✓ | ✓ | ✓ discard |
| `x = new` on a live capture; after a conditional move and after a conditional discard, both branches; in a loop; each as `z` and `__z` (R51–R56, R70) | ✓ | ✓ | ✓ |
| re-captured by a nested immediate lambda or callback | ✓ | ✓ | ✓ |
| argument throws, error leaves the function (R19, slice 4) | ✓ | ✓ | ✓ |
| argument throws, caught in the same function: expression form (R25), statement form (slice 4) | ✓ | ✓ (R27) | ✓ (R28) |
| the same two handlers, argument succeeds (slice 4) | ✓ | ✓ | ✓ |

In every `share` and `copy` case the outer binding is read after the call. `{}` and `{ return; }` are separate rows because they
take different ways through `_lower_lambda_block` today. Next to the table, the file has the owned parameter of an empty body,
immediate and callback (R34, R35), and a callback `{}` with a MOVE and a SHARE capture (R36). The `x = new` row leaves out
`Callback0<Int>`: that case belongs to `findings/finding-interface-overwrite`, because it leaks for every local.

Each file also has an ASAN case for the shapes that corrupt memory today (R2, R11, R68), compiled with `--sanitize
address,undefined` as `test_nested_boxed_callback_captures.py` does.

### 4.3 New stage-2 pins (`lang/tests/stage2/test_creation_site_owner_slots.py`)

- Every arm of both forms: the owner slot is a candidate of the arm-end hook, and `MoveOut(__try_err)` precedes its store.
- No `CleanupHook` is built outside `_emit_scope_cleanup_hook` for a caught error.
- A throw in an inner `try` inside an arm: no hook on that edge lists the outer owner slot.
- Conditional `rethrow` caught inside a `catch _`, a binderless, a `catch e` and a `catch __e` arm: the slot is in `owner_slots` and
  has a drop flag; after `cleanup_authoring` there is one drop for the path without the rethrow, behind the flag or, with the hook
  first in its block, on the edge, and none for the other. A `__` temporary that is not in the set still gets no flag.
- Conditional `move` of a capture, named `z` and named `__z`, in two groups:
  - D, String, `Callback0<Int>`: a flag, and one drop. With a statement after the `if`: behind the flag, after that statement, and
    no drop on an edge. With the hook first in its block: on the live edge.
  - `Array<String>` (R41), `Optional<D>` (R63): **no** flag. In the final MIR the moving load is followed by a zero store to the slot, and
    there is exactly one drop of it, unguarded, after the join.
- Conditional discard as the **only** move, `core.drop_value(move x)` and `(move x);`, of a `catch e`, a `catch __e`, a capture `z`
  and a capture `__z` (D and String; an Array or variant has no flag, as above): the slot has a drop flag; after `cleanup_authoring`
  there is one drop for the path without the discard, at the place given above, and on the other only the discard's own. The same
  body with an unconditional discard has no second drop. With `z = new` after it, the drop before the store is guarded by the same
  flag.
- `z = new` on a capture, named `z` and named `__z`: one drop of the old value directly before the store, for D, a struct with an
  Array, `Optional<D>` and `Array<String>`; after a conditional move, guarded for D and unguarded for the last two. For the Array
  the slot is also zeroed at function entry, before the prologue's store. The store of the prologue drops nothing that is live.
- The planner check of 2.3 fires on hand-built MIR with an owner slot that no classifier names.
- A binder, typed and catch-all, that shadows an owned parameter: two distinct MIR names, the parameter's `local_types` entry is
  unchanged, no `StoreLocal` to the parameter's slot, one hook that lists the binder and one that lists the parameter. The
  same for a `val`, and for binding ids given to the constructor in any order. The same again with both called `__match_binder_e`, and
  with a local as the outer owner.
- A caught error bound as `__imm_env_0` around the first immediate call with a capture: the binder's slot and the env carrier are two
  names in `func.locals`, with two types, and no store to the env carrier goes to the binder's slot. The same for a local
  `__imm_env_0`, a lambda parameter `__env_0`, and a local `e__b<id>` next to a shadowing `e` with that id.
- Real `match` binders still get one slot each, by the shortcut, also in the synthesized `const_share` functions.
- Immediate lambda `{}` with a MOVE and with a SHARE capture: `MoveFromRef` from the env field, one store into the capture local, one
  hook that lists it and every owned parameter, then `Return`. Callback `{}` with the same
  captures: no `MoveFromRef`, the hook lists the parameters only.
- Immediate call as an expression-form attempt: the hook on the argument's Err edge lists `__imm_env_own*`, and no hook
  reachable after the `MoveOut` lists it. A temporary borrowed by an argument is not in the env's scope.
- `share` and `copy`: no `MoveOut` of the source before the call, and the source is a candidate of its own scope's hook.
- The assertion of 3.2 fires on hand-built MIR with an unflagged path-dependent owner slot, once named `__caught_err1`, once `__e`.
- After the prologue of an immediate lambda, no instruction reads the env parameter for a by-value capture.
- `site3` drops are empty for all of these (removed with the site in slice 5).

### 4.4 Existing coverage to keep green

| area | tests |
|---|---|
| catch lowering | `stage2/test_hir_to_mir_try*.py`, `stage2/test_caught_error_propagation_pins.py`, `driver/test_driftc_catch_arms.py`, `driver/test_catch_binder_sibling_name_reuse.py`, `driver/test_typed_catch_binder_field_borrow.py`, `driver/test_throws_typed_catch_phase4d.py` |
| captures | `stage2/test_share_capture_ownership.py`, `stage2/test_lambda_lowering_shape.py`, `driver/test_hidden_lambda_*.py`, `driver/test_projected_lambda_capture_lowering.py`, `driver/test_nested_boxed_callback_captures.py`, `driver/test_try_expr_immediate_lambda.py`, e2e `closures_share_capture_arc_generic` |
| registration discipline | `driver/test_owned_temp_materialization_audit.py` (two `allow consumed` markers go, one is added for `__cap_in_*`; the owner slot registers in the arm scope directly, so it needs an `allow registered` marker, as does `__imm_env_own`; the prototype passes the audit with them) |
| package format | `packages/test_package_v0_determinism.py:70` and `driver/test_driftc_package_v0.py:731` pin `payload_version == 2`: slice 1 changes both to 3 (Q3). The other package tests write their own manifests with version 0 and do not change |
| flag insertion and authoring | `stage2/test_drop_flags.py`, `stage2/test_drop_flag_guard.py`, `stage2/test_cleanup_authoring*.py`: unchanged |
| the sweep itself | `stage2/test_site3_return_emitter.py`, `test_site3_return_swap.py`, `test_destructible_planner.py`, `test_destructible_authority.py`, `test_cleanup_plan.py`: change or go in slice 5 |

`test_catch_binder_sibling_name_reuse.py` says expression-form arms deliberately carry no `binder_id`. Slice 1 changes that
statement. This edit and the two package pins need the owner's approval (Q3).

### 4.5 Commands for the owner

```
just test-memcheck                                   # includes the two new files
DRIFT_ASAN=1 just test                               # or the ASAN half of run-all-tests.sh
just ownership-matrix-asan && just ownership-matrix-memcheck
just ownership-corpus-verify                         # then promote after review
```

### 4.6 Expected ownership-corpus diff

**Observed** on two fixtures, base against the second prototype (not repeated with later versions): only `events`,
`c3_moveout_owned` and `site_class:moveout_expansion` move, by the same amount: +8 for `algo_binary_search_basic`, +10 for
`closures_share_capture_arc_generic`. In the second, the user code accounts for +3: `__imm_env_own`, `__cap_in_*` and the hook's
`MoveOut` that replaces the site-3 drop. The rest is stdlib.

Rules for reviewing the diff of slices 2–4:

- The three counters rise together, in every fixture, because every fixture compiles stdlib catch arms.
- Functions with a lambda `{}` that has a droppable capture or parameter may move the same counters.
- `c3_moveout_flag_guarded` may rise where a binder or capture is conditionally moved, or a caught error conditionally rethrown, a
  discard included.
- `finding-edge-drop-before-scope-end` has a diff of its own, before slice 3. Over the 836 fixtures only five different hooks have
  flagged candidates alone, and in two of them something comes before the hook: `std.fs::read_to_string`, which every fixture
  compiles, and one in `cfrv_match_generic_result`. All candidates of these two are Strings, whose release no program can see.
  **Observed**, base against the base with only the new condition: in `algo_binary_search_basic` `c3_moveout_flag_guarded`,
  `c1_path_dependent`, `site_class:scope_exit_release` and `events` rise by 1, and `c3_moveout_owned` and `c1_agree` fall by 1; in
  `cfrv_match_generic_result` the same counters move by 3. The IR of the two functions changes with them.
- Overwrite counters may rise in fixtures that assign to a capture with a `__` name; the corpus has none known.
- `overwrite_release` and `scope_exit_release` may change only in fixtures with a by-value String capture.
- Hard gates stay at zero. New fixtures appear as new names.
- Slice 5 changes no counter.

The site-3 count is not a corpus counter. Slices 2 and 3 should report it with a probe like the one in 1.3: after slice 2 only the
class-3 drop is left, after slice 3 none. The probe must also run on R34, R35 and R72, since the corpus lacks those shapes until
their fixtures join it. R72 keeps its one drop until its child finding is closed.

## 5. Slices

Each is one Job. The regressions come first and must fail on the base (AGENTS.md). ABI stays 23 throughout: no runtime
signature, layout or calling convention changes, and the immediate env is private to one caller and one callee.

| # | slice | version | acceptance |
|---|---|---|---|
| 1 | **Slot identity.** `HTryExprArm.binder_id`, set by the checker and carried through every HIR rewrite; stage 2 names the slot from the arm's id in both forms; delete `_find_binder_binding_id`; pass the parameter binding ids to `HIRToMIR` and give a parameter's raw name to them only; the four invented names of 2.2 in a form that no program can write, with the `payload_version` raised to 3 (2.2) | **minor**: a wrong value and several failing compiles become correct; the package format changes, so packages must be rebuilt | R9, R10, R43–R48 and R57–R62 fixtures fail before, pass after; both writers and the reader use one constant with the value 3; a package with payload version 2 is refused with a message that names the version found and version 3, pinned by a test; the two version pins of 4.4 changed; the naming pins of 4.3; no body scan is left in stage 2 |
| 2 | **Catch-arm owner scope.** 2.2 for both forms and all binder kinds, with `MirFunc.owner_slots`, the drop flag by role **with every `MoveOut` counted (2.2)**, and the assertion of 3.2; delete the inline cleanup and the single-candidate throw hook; delete the `__discard*` branch if nothing else uses it | **minor**: fixes R1–R8 | slice-2 fixtures and `test_catch_arm_error_lifetime.py`; section 3.1 and 3.2 pins, both branches of R22, R23 and of R37 (`__e`); `catch_binder_conditional_discard`, the discard row of 4.2 and the discard pin of 4.3 for binders, both branches (R64–R67); probe shows no class-1/2 site-3 drops; corpus diff follows 4.6 |
| 3 | **One storage place per immediate by-value capture.** Not before `finding-edge-drop-before-scope-end` is closed. 2.3 callee: the prologue, the captures in `owner_slots`, both overwrite classifiers and the planner check reading that set, and the empty body for both lambda kinds | **minor**: fixes R11–R18, R29, R31, R32, R38–R42, R51–R56, R63, R68–R71, R78–R80, changes order among several captures (R20) and among the parameters of an empty body (R50) | slice-3 fixtures and rows of `test_immediate_capture_lifetime.py`, among them the overwrite rows with both names and the discard rows (R68–R71), alone and followed by an assignment; `imm_capture_drop_at_scope_end`, with R81 unchanged from the base; the two groups of conditional-move pins and the discard pin for captures (4.3); callback MIR unchanged except for the exit hook of an empty body; probe shows zero site-3 drops over the corpus and in R34 and R35 |
| 4 | **Env owner in the caller.** 2.3 caller, in its own owner-only scope | **minor**: fixes R19, R25, R27, R28, R33 | `imm_capture_env_dropped_once`, `imm_capture_source_after_share_copy` and the argument rows of 4.2, for both handler forms; caller MIR has `MoveOut(__imm_env_own)` before the call on every path; `__imm_env_own*` is in `owner_slots` |
| 5 | **Delete the sweep.** See below | **patch** if the emitted LLVM IR of every corpus fixture is byte-identical before and after; otherwise minor | **before the deletion:** slices 1–4 have landed, and `finding-edge-drop-before-scope-end` and `finding-conditional-discard-no-flag` are closed, with their regressions; on that tree every case of 4.2 (both files) is green under memcheck, and its ASAN cases and every fixture of 4.1 are green under ASAN/UBSAN, with the logs attached. **After it:** the same runs green again; no `site3` plan site, payload or emitter band left; the replacement gate is zero; IR comparison attached; registry entry struck through with the version |

**What can be developed independently.** 1 comes before 2, which uses the identity. 4 uses the owner-only scope and `owner_slots`
from 2; 3 uses `owner_slots` as well. Whichever of them goes first adds these small parts. If 3 goes before 2, it also brings the
rule that every `MoveOut` of an owner slot counts (2.2). Otherwise 3 and 4 do not depend on 1 and 2 or on each other: the caller
never drops the env after the call, with or without slice 4.

**The finding for the edge drop.** `work/finding-edge-drop-before-scope-end` is a Job of its own: one condition in
`cleanup_authoring`, a **minor** bump, because ordinary programs destroy a value later than before (R75, R82, R83). It depends on
nothing here and can be the first of all. It must land **before slice 3 and before the finding for ordinary locals**, or R76, R77
and R81, which run right today, would destroy a value too early (**Observed** with the fifth prototype).

**The child finding for ordinary locals.** `finding-conditional-discard-no-flag` is a Job of its own, **after slices 2 and 3 and the
edge finding, and before 5**. It lets every `MoveOut` count for all locals, not only for owner slots; the exception in
`_has_user_moveout` then has no user and is deleted. It cannot come earlier. While the inline arm cleanup exists, the pair is also
the compiler's own. And a capture that is in no hook, once it has a flag, is skipped by the sweep too: `if k { core.drop_value(move
z); }` would then leak where `k` is false. It cannot come later either: without the sweep R73 leaks, which runs right today
(**Observed**, 2.7).

**What must be there before the sweep goes.** All of 1–4 and those two findings, and the full matrix green. No subset is enough,
although the probe already shows zero site-3 drops after slice 3. That zero says only that the sweep has nothing left to do. It does
not say that every value is released (2.7), and slice 4's shapes leak without ever showing in it. The registry asks for the same:
removal "only after ALL of the above are green" (`doc/refactor_triggers.md:1029-1030`), which names the proofs on every propagation
edge and memcheck coverage of all unwind and capture shapes. The owner runs those lanes (4.5). A skipped or missing case counts as
not green.

If only one Job runs at a time, take the edge finding first, then the slices in table order, with the finding for ordinary locals
before 5; if the memory errors come first, take the edge finding and 1, 2 and 3 (see Q4).

**Slice 5 in detail.** Remove `Site3Drop`, `Site3ReturnPayload`, the planner's site-3 arm and census keys, band (b) and its
check in `return_cleanup_emitter.py`, `Site3Decision`, `site3_return_decision`, `flag_managed_at_return`, `compute_store_defs`,
`compute_assigned_in` (site-3 is their only production reader), and the `string_arc_return` observe records. Keep the String
release band, `compute_return_move_state` (that band reads it) and the `return_retain_site3` hard gate.

A new kind of unregistered owned local would then leak silently, where today the sweep hides it. So slice 5 adds an **audit-only**
corpus hard gate, for example `return_unowned_live`: at each `Return`, count locals the old classifier would select, plus Array and
interface locals, whose ledger state is live or path-dependent and which no `CleanupHook` candidate list ever named. It says nothing
about overwrites; the planner check of slice 3 does. It counts parameters too (R34, R35), and it does not skip a slot in
`owner_slots` for its `__` name. It also counts every candidate without a `__` name that a hook lists and `cleanup_authoring` skips
while path-dependent, because the sweep serves those today (R73). It must be zero to land. It decides nothing in normal compiles.

Work that follows but is not part of this plan: the typed-view child after slice 2; the arm-result child after an owner
decision.

## 6. Risks and open questions

### 6.1 Risks

| label | risk | handling |
|---|---|---|
| Observed | An arm scope that owns result temporaries makes a running program abort | owner-only scope (2.2) and fixture `try_expr_arm_result_temporary` |
| Observed | An unflagged owner slot that is path-dependent leaks silently. The first prototype did this for R22 and R23, which are clean today | drop flag for owner slots, assertion (3.2), fixture `catch_arm_rethrow_caught_inside` |
| Observed | A rule keyed on spelling meets a source name. The second prototype leaked in R37 (`catch __e`), which is clean today | `owner_slots`; every conditional row also runs with a `__` name |
| Observed | A test that guesses from the instruction shape who wrote a `MoveOut` is wrong for a discard. The fourth prototype refused R64 and R65, which run right today | every `MoveOut` of an owner slot counts (2.2); discard rows in 4.1–4.3 |
| Observed | A flagged drop on an edge runs before the statements that follow the `if`. The fifth prototype did this to R76, R77 and R81, which are right today. No leak check sees it | edge form only if the hook is first in its block (3.2); the edge finding before slice 3; programs that print after the `if` in 4.1 and 4.2 |
| Confirmed | More drops go behind a runtime flag, and after such a drop the ledger still calls the slot path-dependent. In a loop the next store into it then gets a guarded drop too, which does nothing because the flag is off | R83 and R67 run right; 4.6 counts it |
| Observed | Deleting the sweep while ordinary locals have the same gap turns R73 into a leak | the child finding is a condition of slice 5; the audit gate counts silent skips |
| Observed | An overwrite that drops nothing is invisible to the exit hook, the 3.2 assertion and the site-3 count. The third prototype lost the old value in R51–R56 | both classifiers read `owner_slots`; the planner check; overwrite rows in 4.1–4.3 |
| Observed | An invented name that a program can write makes two values share a slot (R57–R62) | names with a dot; pins on `func.locals` |
| Confirmed | Packages carry HIR with match-binder names. An old package read by the new compiler would send them down the normal way, which is the load-before-store defect described at `const_share_synth.py:1085` | `payload_version` 3 in slice 1 |
| Observed | Two bindings share one slot because the parameter's spelling wins. Once the binder is registered, that would drop the wrong value | parameter ids in slice 1, before anything is registered; `catch_binder_shadows_owned_param` |
| Observed | The sweep serves a shape that the corpus does not have (R34, R35), so a zero over the corpus is not proof that it can go | empty bodies in slice 3, the audit of all `Return` sites (1.2), the audit gate of slice 5, and the full matrix as a condition |
| Confirmed | A new MIR pass that renames or splits locals must keep `owner_slots` in step, or a slot loses its flag and the assertion does not see it | none found today; the field's comment says so, and the pins of 4.3 look at the final plan, not only at lowering |
| Observed | An env owner in the current scope is below the unwind range of an expression-form `try`. The first prototype fixed R19 and missed R25 | own scope (2.3), handler in the same function in every argument row of 4.2 |
| Observed | String and COPY captures change from leaking to balanced; a missed second owner would become a double release | memcheck column for `copy` and String; ASAN case |
| Confirmed | HIR has many arm walkers and rewriters (capture discovery, normalize, match-arm renaming, monomorphization); one that drops `binder_id` brings R9 back | slice 1 greps for every construction of both arm nodes; stage 2 asserts that a named binder has an id |
| Confirmed | Registering names changes `drop_flags` input, so functions with a conditional binder or capture move now split blocks at hooks | intended (R6, R13); the flag-guarded shape already has tests |
| Inferred | Immediate lambdas gain an address-taken temp and a caller-side copy per call. LLVM should remove both, not measured | slice 3 compares the IR of one hot immediate lambda after optimization |
| Inferred | Capturing a caught error in a lambda (`captures(move e)`) crosses both changes | one case in each memcheck file |
| Observed | The generic checks in `cleanup_authoring` still skip other unflagged path-dependent `__` temporaries silently. The arm-result child has three cases; there may be more | not needed here; `return_unowned_live` leaves them out because of their name |

### 6.2 Questions for the owner

| # | question | recommendation |
|---|---|---|
| Q1 | Order among several immediate-lambda captures changes from name order to env order (R20), and among the owned parameters of an empty lambda body from name order to last declared first (R50). Accept both as visible changes in slice 3? | Yes. The first matches callbacks, the second matches every other body, and neither depends on variable names any more. No spec text changes; writing the rule into the spec would need separate approval |
| Q2 | Include COPY captures in slice 3, although the brief names MOVE and SHARE? | Yes. Same prologue line, same two copies, R17 leaks today |
| Q3 | May slices 1 and 5 edit existing tests: slice 1 the no-`binder_id` statement in `test_catch_binder_sibling_name_reuse.py` and the pins `payload_version == 2` in `packages/test_package_v0_determinism.py:70` and `driver/test_driftc_package_v0.py:731`; slice 5 the site-3 tests in 4.4? | Yes. The pinned design or format is what is being replaced; behavior assertions stay |
| Q4 | R2 (SIGSEGV on `rethrow` after a handled inner throw), R11 (heap corruption) and R68, R72 (a conditional discard destroys twice) are live in 0.39.0. Schedule slices 1–3 as bug fixes now, ahead of self-hosting? | Yes. All are short, ordinary programs. The edge finding comes before slice 3, the child finding for R72 after slices 2 and 3 |
| Q5 | Is an audit-only gate enough after slice 5, or should an unowned live local stop a normal compile? | Audit-only first; promote it once it has been zero for a release |
