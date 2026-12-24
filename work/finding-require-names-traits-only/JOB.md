# Job brief: `require` names traits only; `as_interface` validates "T implements I" itself

Read `FINDING.md`. Log in `PROGRESS.md` (implementer-owned). AGENTS.md applies (regression first, no semantic
masking, Checker/Lowering rules).

## Deliverable

1. **Reject `require X is I` when `I` is an interface** (any position: function, method, type-level, impl header),
   with one clear diagnostic at the clause: `require` takes traits; dynamic dispatch goes through `&I` /
   `Arc<I>` values (§6.7). Remove the solver's interface-proving path (`traits/solver.py`), including the callback
   case if nothing but `require` uses it (say what you found).
2. **`Arc.as_interface<type I>()`: compile-time validation of the intrinsic.** Drop `require T is I` from
   `stdlib/std/core/arc.drift:317`. The checker validates at each call that `T` implements `I` and rejects
   otherwise with a diagnostic naming `T` and `I`; no runtime fallback; recorded in the post-check IR per Checker/
   Lowering Rule 1. Behaviour of accepted calls is unchanged.
3. **Spec:** §6.16.1 item 2 only, with the wording below (owner-approved 2026-12-24; change nothing else in the spec).
4. **Tests:** rewrite `lang/tests/driver/test_require_interface_impl.py` (owner-approved 2026-12-24 to rewrite it) into: negatives for
   every `require ... is <Interface>` position; `as_interface` positive, missing-impl, wrong-impl, imported-impl
   and generic/conditional-impl cases moved over from the old file's intent; one compile-and-run for a positive
   `as_interface` (Rule 3). Enumerate Python-embedded Drift sources under `lang/tests` that use `require ... is
   <Interface>` and migrate them.
5. **Version:** compiler minor (0.40.0, the soundness batch; DRIFT_RT_ABI_VERSION stays 23 unless you find a
   boundary change), `doc/history.md` entry with the migration ("`require T is I` with an interface is now an
   error; use a trait bound, or take `&I`").

## Proposed §6.16.1 item 2 (replace the item)

> 2. **Conversion is permitted iff `T` implements `I`.** The expression `a.as_interface<type I>()` (where
>    `a: Arc<T>`) is well-formed if and only if `T` implements `I`. The compiler validates this at compile time
>    for each call of the intrinsic; a call where `T` does not implement `I` is rejected with a diagnostic naming
>    `T` and `I`. There is no runtime fallback. `as_interface` has no `require` clause: `require` names traits
>    only (§6.7).

## Out of scope

Generic interface targets (`implement<T> I for X<T>`): separate finding. Dispatch through trait bounds (works).
