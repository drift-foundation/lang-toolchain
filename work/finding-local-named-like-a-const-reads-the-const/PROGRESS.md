# Progress

**State:** changes requested twice, answered, awaiting review.

**Revalidated on `45b43eb4`:** `repro.drift` exits 33; 77 now.

**Cause.** The diagnosis holds: the lowering of `HVar` in `hir_to_mir.py` looked the name up among the constants although the checker had recorded a binding. It does so only for a name without a binding now.

**What that order had hidden,** fixed in the same change because `other.N` would have read the local `N`:
- `stage1/normalize.py` gave the binding of a local `N` to the qualified name `other.N`.
- `driftc.py` (names of a lambda body, two passes) gave it the binding of a capture `N`.
- `type_checker.py`: `move other.N` moved the local `N` and was reported as a use after move of it.

**A block constant captured by a lambda** read the module constant of the same name, or crashed (`load before store`) when the capture is a move. A captured constant is a constant in the lambda body now: its type and value travel with the lambda (`HiddenLambdaSpec.captured_consts`), every use makes a new value, and the borrow check of the body exempts it as it does in the function that declares it.

**First review.** The first version put the constant into the environment as an ordinary value. A nested callback then moved it out, and the second call of the outer callback read 0. Fixed as described above, with cases that call the outer callback twice.

**Second review.** That fix made every use of a captured constant the literal, also where `captures(&K)` binds a reference and the checker typed the use as one (`*K`, `val r: &Int = K`): an error of clang. Such a use reads the reference from the environment again. Compared with the base and with the same code over a `val`, one by one: nested `&`, `copy`, `move` and implicit captures inside `captures(&K)`, `move K`, `&K` and a `String` constant. All agree; an `Array` constant captured by reference still aborts, as on the base (`finding-constant-array-lent-to-a-function-is-freed`).

**Audit of the other lookups by name in `hir_to_mir.py`:**

| Lookup | Result |
|---|---|
| `_infer_array_elem_type`: type of a local by its bare name | same bug: `xs[i]` had the element type of the array that `xs` shadows; fixed |
| `HCall` through a function value: a struct or variant arm of that name first | same bug, an internal error, never a wrong value; fixed |
| type lookup and address-of of a constant | ask for a missing binding first; correct |
| `_lambda_capture_name_to_slot` | only for a name without a binding; correct |
| `_canonical_local` | by binding id, except for the invented names of match binders; correct |
| `_infer_expr_type` of a call without call info, constructor fallbacks | reached only without type information (unit tests); left |

**Refactor triggers:** `doc/refactor_triggers.md` scanned; no entry matches (none is about name resolution in lowering).

**Found and not fixed** (own folders): `finding-constant-array-lent-to-a-function-is-freed` (an abort in safe code), `finding-nothrow-function-value-used-twice-fails`, `finding-lowercase-constant-is-an-unknown-name`, `finding-assignment-to-an-immutable-binding-is-accepted`, and under `finding-callback-call-once`: `finding-nested-callback-empties-the-outer-capture` (a silent wrong value).
