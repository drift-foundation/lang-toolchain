# Progress: integer shift over-count

Implementer-owned. State: both findings of the second review fixed, awaiting review again. Source commit `8a0fe1da`; version 0.41.0 and ABI 23 were
already set and are unchanged.

## What was done

1. **Specification.** The approved "Shifts:" text is in §3.1.1, verbatim, after the "Overflow:" bullets. The
   integer-division Job has not landed, so there is no "Division:" block yet. When it lands, "Shifts:" belongs after
   it; both Jobs insert at the same place, so expect a small textual conflict there.
2. **Code generation.** `_FuncBuilder._emit_shift` in `lang/codegen/llvm/llvm_codegen.py` is the only place that
   emits `shl`/`lshr`; `<<`, `>>`, `<<=` and `>>=` all reach it through `_lower_binary`. It emits the shift,
   `icmp uge count, width`, and `select over, 0, shifted`. The two temporaries are named `%.shifted<N>` and
   `%.shift_over<N>`: a parameter keeps its source name in the IR, and no source name contains a dot.
   - Shiftable types, from the checker (`type_checker.py`, `HBinary` and `HAugAssign`): `Uint` and `Uint64` only.
     `Int`, `Int32`, `Uint32` and `Byte` are rejected.
   - Count type: the checker requires the count to have the type of the left operand, and codegen asserts it. The
     compare is done in that type, so there is no widening or narrowing. `test_operand_types_unchanged` pins that
     mixed types stay rejected.
   - Constant counts: found with the existing `const_values` map (SSA value to integer constant), which literals and
     named constants already fill. An integer cast now also carries a constant through when both types represent it,
     because the stdlib writes `x >> cast<Uint>(24)`. A known count below the width emits the bare instruction.
3. **Checker.** `_check_shift_literal_count` in `lang/driftc/type_checker.py` rejects a literal count at or above the
   width with `E-SHIFT-COUNT-RANGE`. The width of `Uint` is the target's (`type_table.word_bits`).
4. **Target width.** A source-only build (no packages) now lowers for `--target-word-bits`. Before, code generation
   always used the host's width.
   - One width: the CLI resolves the option once. In `compile_to_llvm_ir_for_tests` (`lang/driftc/driftc.py`) the type
     table holds the width for checking, module filtering and lowering. The `word_bits` argument sets it on a table made
     there; a value that contradicts a passed table raises `ValueError`.
   - A build for a target that is not 64-bit leaves out `std.time` and the modules that import it, directly or not
     (today `std.log`). A source build lowers every stdlib module, imported or not, and those stop at the `now_us
     requires a 64-bit target` assertion. A program that needs them is already rejected earlier.
   - The 32-bit module is valid LLVM IR. Two older faults in `lang/codegen/llvm/llvm_codegen.py` are fixed: the entry
     wrappers emitted `trunc i32 to i32` (now `_exit_code_lines`), and `AtomicUint64` operations passed their values at
     pointer width (now `i64`, as in the C runtime). For a 64-bit target the emitted IR is unchanged: the IR of a probe
     program differs from the previous candidate's only in the build stamp. ABI stays 23.
   - `-o` for a pointer width other than the host's is an error, `E_LINK_TARGET_WIDTH`. The runtime archives are built
     for the host, so a valid 32-bit module would otherwise link and run with wrong layouts.
5. **History.** Own `###` section under 0.41.0, with the migration note. The release heading is not edited.

## Decision to check: untyped literal counts

JOB.md wants untyped literals rejected at or above the width and accepted below it. On the source commit every
untyped literal count was a type error, whatever its value: `x << 3` gave "bitwise operators require Uint or Uint64
operands" and `x <<= 3` gave "augmented assignment requires matching operand types". So accepting the small ones is a
change. An untyped literal count now takes the type of the shifted value:

- `x << 3`: `type_checker.py` already typed the literal as `Uint`/`Uint64`; only the older validator in
  `lang/driftc/checker/__init__.py` rejected it. It now agrees, through `_is_untyped_shift_count`.
- `x << 3` where `x` is a payload that a match on a reference bound by reference: the count is typed again after `x`
  is rewritten to the loaded value. Only these match binders are read through; `r << 3` with `r: &Uint64` is still an
  error.
- `x <<= 3`: the target's type is passed as the expected type of the literal.

This covers shift counts only. `x & 3` and `x %= 3` on `Uint` are still rejected as before. If the owner did not want
this, remove those three pieces; the run-time rule and the typed-literal rule do not depend on them.

## Tests

New file `lang/tests/driver/test_integer_shift_overcount.py`, 30 tests; no existing test edited.

| Run | Collected | Passed | Failed | Skipped | pytest time |
|---|---|---|---|---|---|
| New file on the source commit `8a0fe1da` | 30 | 6 | 24 | 0 | 154 s |
| New file on the last reviewed candidate `7acbbfee` | 30 | 24 | 6 | 0 | 221 s |
| Gate on the candidate, new file plus eight related test files | 184 | 184 | 0 | 0 | 742 s |
| 22 existing e2e cases (bitwise, uint64, crypto vectors, atomics) on the candidate | 22 | 22 | 0 | 0 | 253 s |

The first two runs used `git archive` copies plus the candidate's test file. All runs used 2 workers. On the source
commit the over-shift programs built and ran, and 53 of their rows printed a non-zero value, in both lanes: the default
`-O2` lane, which the e2e lanes use, and `DRIFT_DEBUG=1`, which links without optimisation. The six tests that also pass
there are the controls: in-range variable and typed-literal counts, small typed literals, non-literal counts, and
unsupported operand types.

The IR tests compile the whole emitted module with `clang -c`, for the default, 64-bit and 32-bit targets; nothing is
linked for another width.

No existing test that was run fails. The full suite was not run.

## For the owner to run

```
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 -m pytest lang/tests/driver/test_integer_shift_overcount.py
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize bitwise_uint_ops uint64_bitwise_ops uint64_bitwise_high_bits std_crypto_sha2_family_vectors std_crypto_chacha20_poly1305_vectors
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize bitwise_uint_ops uint64_bitwise_ops uint64_bitwise_high_bits std_crypto_sha2_family_vectors std_crypto_chacha20_poly1305_vectors
```

No memcheck test was added: the change touches no heap memory or ownership.

## Seen on the way, not changed

- An untyped literal next to a payload bound by reference is still rejected for the other operators, for example
  `n + 3` with a `Uint` payload `n`. The cause is the one fixed here for shifts. Worth its own finding.
- An error in the argument of a built-in array method is reported twice (`xs.push(x << 66)`). The existing
  `E-UINT-OVERFLOW` does the same.

`doc/refactor_triggers.md` was scanned: no entry matches this bug.
