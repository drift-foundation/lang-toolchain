# Integer division and remainder

## Baseline

On source 7354285ec7c02edeefd06044423760f744cd721b (0.41.0, ABI 23), the first regression run compiled each case separately. All 97 existing gate and compound-assignment tests passed. All 22 new cases failed. In particular, `var x = 10; val y = 0; x = x / y;` lowered to bare `sdiv` and exited 32 with empty stderr. The same missing guard affected remainder and signed minimum with divisor -1. Main rejected unsigned `/=` and `Uint64 %=` and did not supply the target type for an unsuffixed compound divisor.

The final regression fixture shares a compilation across the 16 trap cases, derives the divisor from argc and runs each case in its own subprocess. It also exercises a multiline f-string, mismatched operands and a loop. Rechecked on source before implementation. The unsigned forms blocked shared fixture compilation for all 16 cases, seven other new cases failed, and 228 existing parser cases passed. No existing test changed.

## Implementation

LANGUAGE_BUG in integer lowering. No registered refactor trigger matches. Section 3.1.1 receives only the approved text. The compound assignment type rule is in §8.6 on this base. Int, Uint and Uint64 support division and remainder. Byte, Int32 and Uint32 do not.

- The checker diagnoses literal zero as `E-INT-DIV-ZERO` and passes the target type to unsuffixed compound divisors. MIR mirrors the literal context on main's existing single-evaluation path, including projected places and borrowed captures.
- The parser uses 00V's `_parse_hole_expr` and `_source_pos` for successful trees as well as binding errors. MIR keeps the binary expression's own location even inside a larger statement.
- LLVM guards all four integer opcodes in one place. Known nonzero divisors other than signed -1 elide the check after target-width truncation. The failing branch uses `drift_assert_loc` and ends in `unreachable`. The successful branch is registered for PHI predecessor repair. No runtime contract change. Version remains 0.41.0, ABI 23.
- `std.num` groups six nothrow overloads by numeric contract. The signed check derives MIN from the natural word width. No floating-point changes.

## Candidate verification

- 251 passed in 167.68 s in the normal lane. The new driver file contributed 23 cases. Existing keyword-name, f-string-error and lambda parser files contributed 228.
- `sh tools/baton/verify.sh lang/tests/driver/test_compound_assign_single_eval.py` passed all 97 cases in 169.10 s.
- The 16 trap cases and multiline f-string test passed again with `DRIFT_DEBUG=1`, 17 passed in 65.03 s.
- No skips or unrun cases on the candidate. The full suite, memcheck and sanitizer lanes remain with the owner. Ready for review.
