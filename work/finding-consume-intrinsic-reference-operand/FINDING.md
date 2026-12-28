# Finding: `core.drop_value(p)` with a `&mut T` name empties the reference; the next use of `p` crashes

LANGUAGE_BUG (crash of an accepted program), open. Met while fixing bare operands of the consuming intrinsics (0.41.0).
Predates that fix (same result on 7354285e).

**Observed.** `repro.drift` compiles and dies with a segmentation fault at `p.n = 0`. With a `&T` name (Copy), or with an
ordinary generic callee `fn t<T>(x: T)`, the reference stays usable: a `&mut T` name given by value is reborrowed.
`core.drop_value(move p)` is not a way out: `cannot move from a reference type; move requires owned storage`.

Reproduce: `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib repro.drift --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Confirmed (code path).** `HIRToMIR._lower_owning_consume` (`lang/driftc/stage2/hir_to_mir.py`) emits `MoveOut` for a bare
name whose type is not Copy, and `&mut T` is not. `_lower_call_arg` never gets that far for a reference parameter. The type
checker's gate (`_check_explicit_move_required_at_call_arg`) leaves references alone, so nothing rejects the call.

**Open.** Whether a reference is a legal operand of these intrinsics at all (dropping a reference does nothing) or is
reborrowed as in any other call. `mem.replace`, `mem.write`, `mem.ptr_write` and `mem.maybe_write` share the lowering
(**Inferred**, not reproduced: they need a place of type `&mut T`).
