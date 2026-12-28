# Finding: a bare name of a Copy type with a destructor is moved by a consuming intrinsic, and crashes in a boxed lambda

LANGUAGE_BUG (wrong value in an accepted program; compiler crash), open. Met while fixing bare non-Copy operands of the
consuming intrinsics (0.41.0), which leaves it alone. Predates that fix (same results on 7354285e).

**Contract.** Spec §4.1: for a `Copy` type a bare `x` duplicates, `move x` transfers. So `core.drop_value(a)` destroys a
duplicate, `a` stays usable, and `a` itself is destroyed at the end of its owner's life: two destructions.

**Observed.** `Token { n: Int }` implements `core.Copy` and `core.Destructible`; its destructor prints `token <n>`; `a.n` is 1.

| Program | Now | Expected |
|---|---|---|
| `local_drop.drift` | `token 1`, `after 0` | `token 1`, `after 1`, `token 1` |
| `local_replace.drift` | `after 0 1 2`, then 2 destructions | `after 1 1 2`, then 3 destructions |
| `boxed_drop.drift` (`captures(move a)`, body uses bare `a`) | compiler crash `SSA: load before store for local 'a'` | `token 1`, `after 1`, `token 1` |
| `boxed_replace.drift` | the same crash | `after 1 1 2`, then 3 destructions |
| `boxed_return.drift` (`return a`, called twice) | the same crash | `after 1 1`, then 3 destructions |

`move a` in the boxed lambda is right: one destruction.

Reproduce: `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Confirmed (code path).** `HIRToMIR._lower_owning_consume` (`lang/driftc/stage2/hir_to_mir.py`), with the default
`destructible_moves=True`, emits `MoveOut` for a bare name whose type has a destructor even when it is Copy. The borrow checker
(`_consume_place_value`) treats the same use as a copy, so the later read is accepted. A `move` capture has no body local, so
the `MoveOut` names a local nobody stored.

**Not a fix.** Taking the capture out of its environment slot in that branch stops the crash, but it moves the value: `a.n`
then reads 0 and the original is never destroyed.

Same rule, other site: `work/finding-match-arm-value-moves-copy-destructor`. Consider closing both together.
