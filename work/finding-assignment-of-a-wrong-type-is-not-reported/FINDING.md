# Finding: an assignment of a value of the wrong type is not reported

LANGUAGE_BUG (internal error instead of a diagnostic), open. Met while fixing `work/finding-assignment-to-an-immutable-binding-is-accepted`; older than that work (same result on `53308a6b`) and independent of it.

- **Observed:** `repro.drift` fails with `typecheck contract failure: SSA return type does not match declared signature`, without a location.
- **Observed:** with `struct W { pub r: &mut S }`, `var w = W(r = &mut s); w.r = 8;` ends in `NotImplementedError: LLVM codegen v1: StoreRef value type mismatch`. `w.r = S(..)`, a write to the referent by the name of a field, ends the same way, while `r = S(..)` for a local `r: &mut S` works.
- **Confirmed (code path):** the `HAssign` branch of `lang/driftc/type_checker.py` compares the type of the value with the type of the target only for a reference that is assigned to a value slot.
- **Open:** which conversions the assignment slot allows besides the identity (interface values, `Ptr` to reference, function values), and whether `r = v` for `r: &mut T` stays; the specification does not describe it.
