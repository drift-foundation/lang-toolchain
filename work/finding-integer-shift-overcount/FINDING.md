# Shift counts at or above the type's width are undefined behaviour in safe code

## Observed

From the security test plan (work/finding-language-security-test-plan/PLAN.md section 7, probe P3; source 860e6b9e,
driftc 0.40.0): `1u64 << 70` (count held in a variable) produces a result that is neither 0 nor 64. The IR is a bare
`shl`. In LLVM a shift count greater than or equal to the operand's bit width yields poison, so the result is
unpredictable and the optimiser may transform surrounding code on the assumption it never happens. `>>` (`lshr`)
is the same.

Lowering site: `_map_binop` in `lang/codegen/llvm/llvm_codegen.py` maps `BinaryOp.SHL` to `shl` and `BinaryOp.SHR`
to `lshr` with no check.

The specification (§3.1.1) requires `Uint` operands for shifts (so a count is never negative) but does not say what
an over-wide count does.

## Ruling (owner, 2026-12-25)

Options considered: over-shift yields 0 (A, as Go and Swift's `<<`), mask the count (B, as Java/C# and Rust
release builds), abort with a message (C). C/C++ leave it undefined; Rust panics in debug builds. A was chosen:
no undefined behaviour, never aborts or throws, the result is what the arithmetic means, and constant counts below
the width cost nothing. A literal over-shift is a compile-time error, mirroring the literal zero divisor rule
(work/finding-integer-division-trap/).

### Approved specification wording (verbatim)

Insert in `doc/design/drift-lang-spec.md` §3.1.1, directly after the "Division:" bullets (if the integer-division
Job has not landed them yet, directly after the "Overflow:" bullets):

> Shifts:
> - `x << n` and `x >> n` with a count `n` greater than or equal to the bit width of `x`'s type yield `0`. Shifts never abort or throw.
> - A count written as an integer literal greater than or equal to that width is a compile-time error.

No other specification text changes. `<<=` and `>>=` follow from the augmented-assignment rule ("exactly that of the
corresponding binary op composed with assignment"); do not add words for them. The width of `Uint` is the target's
pointer width; the literal rule applies to the target being compiled for.
