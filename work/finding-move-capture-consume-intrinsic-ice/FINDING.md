# Finding: a move-captured non-Copy name given to `mem.replace` or `core.drop_value` in a boxed lambda crashes the compiler

LANGUAGE_BUG (compiler crash on an accepted program), open. Met while probing by-value reads of Copy values (`work/finding-copy-aggregate-branch-value-double-free/DIAGNOSIS.md` section 7); not caused by that defect and not fixed with it.

**Observed** (0.40.0, the candidate of the bare-read fix; the same on its source commit f45bc04a).

| Program | Result |
|---|---|
| `boxed_replace.drift`: `captures(move a)` in a `core.callback0` lambda, body `mem.replace(g, a)` with a bare non-Copy `a` | compiler stops: `RuntimeError: SSA: load before store for local 'a'` |
| `boxed_drop.drift`: the same capture, body `core.drop_value(a)` | the same crash |
| the same bodies with `move a` | compile and run |

Reproduce (any file below): `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib --allow-unsafe <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Confirmed (code path).** Both intrinsics lower their operand through `HIRToMIR._lower_owning_consume`
(`lang/driftc/stage2/hir_to_mir.py`). For a bare name that is not Copy it emits `MoveOut(local=a)`. Inside a callback
lambda a move-captured `a` has no local storage: its storage is the environment slot. `_visit_expr_HMove` and the match
scrutinee path route such a consume through `_move_from_callback_capture_slot`; `_lower_owning_consume` does not.

**Inferred.** The `MoveOut` of the never-stored local is what the SSA pass rejects.

**Refactor trigger.** This is the shape named by condition (b) of "Carry implicit-move classification structurally from
borrow-check to MIR lowering" in `doc/refactor_triggers.md` (a capture-slot mis-route at a consuming site that is not an
explicit `move`). The Job that takes this finding must rule on that trigger.

**Open.** Whether a bare non-Copy name is accepted at all as the operand of these intrinsics (spec 1.3: a bare named
non-Copy owner is never silently moved) or must be written `move a`. Both checkers accept it today outside a lambda.
