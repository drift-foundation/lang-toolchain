# Integer division by zero is undefined behaviour in safe code

## Observed

From the security test plan (work/finding-language-security-test-plan/PLAN.md section 7, probe P1; source 860e6b9e, driftc 0.40.0):
`10 / b` with `b == 0` at run time exits with status 10 and no message. The IR is a bare `sdiv`. Division by zero, and
`MIN / -1`, are LLVM undefined behaviour: the optimiser may assume they never happen, so the result can be any value,
or checks around the division can be removed. `%` (`srem`/`urem`) is the same.

Lowering site: `_map_binop` in `lang/codegen/llvm/llvm_codegen.py` maps `BinaryOp.DIV` to `sdiv`/`udiv` and
`BinaryOp.MOD` to `srem`/`urem` with no check.

The specification (§3.1.1, "Overflow:") does not say what division by zero does.

## Ruling (owner, 2026-12-25)

Options considered: abort with a message (A), throw `DivisionError` (B), leave it undefined (C). The comparison
covered C/C++ (undefined), Rust (panics in every build, `checked_div`), Go (run-time panic, constant zero is a compile
error), Swift (traps) and Java/C# (exception). B was rejected: Drift has a lot of cheap `nothrow` code that divides,
and making `/` can-throw would change it all. A was chosen, plus nothrow checked helpers, so code whose divisor comes
from data (the financial engine written in Drift) handles zero explicitly, and a missed case stops with a message
instead of producing a wrong number.

### Approved specification wording (verbatim)

Insert in `doc/design/drift-lang-spec.md` §3.1.1, directly after the "Overflow:" bullets:

> Division:
> - Integer division and remainder (`/`, `%`) with a zero divisor abort the process with a diagnostic message that names the source location. So does a signed `/` or `%` whose dividend is the type's minimum value and whose divisor is `-1`. This holds in every build. It is deterministic and non-recoverable: it is not a `throw`, and `/` and `%` stay `nothrow`. Code that must recover checks the divisor first.
> - A divisor written as the integer literal `0` is a compile-time error.

No other specification text changes. `/=` and `%=` follow from §5 augmented assignment ("exactly that of the
corresponding binary op composed with assignment"); do not add words for them.

### Approved stdlib addition

Nothrow checked helpers, returning `Optional`, `None` when the divisor is zero or for signed `MIN / -1`:

```drift
fn checked_div(a: Int, b: Int) -> Optional<Int>
fn checked_rem(a: Int, b: Int) -> Optional<Int>
```

with the same pair for `Uint` and `Uint64` (and `Int32`/`Uint32` if they support `/`). Proposed home: a new
`std.num` module; the Job may choose another module if a contract-based classification fits better, and records why.
