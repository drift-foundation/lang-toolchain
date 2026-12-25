# Job: shifts with a count at or above the width yield 0; literal over-shift rejected

Read FINDING.md first: it holds the owner's ruling and the approved specification wording, verbatim.

## Deliverables

1. Specification: insert exactly the approved "Shifts:" text from FINDING.md into §3.1.1 at the place FINDING.md
   names. No other specification edit.
2. Code generation: every `<<` and `>>` (and `<<=`, `>>=`) on every integer type that supports shifts (Uint, Uint64,
   and any other the checker accepts: enumerate them from the checker, not from memory) yields 0 when the count is
   greater than or equal to the bit width of the left operand's type. Implement it in ONE central place in lowering
   (for example a compare plus select around the `shl`/`lshr`), not scattered guards. Counts that are constants below
   the width emit the bare instruction (no check); say how you detect them. If the count's type differs from the
   left operand's type, state how the comparison is done (widen or narrow) and test it.
3. Compile-time error: a count written as an integer literal (typed or untyped) greater than or equal to the width of
   the left operand's type on the target is rejected by the checker with a clear diagnostic code and message; this
   includes `<<=` and `>>=`. A literal below the width and a variable count are accepted.
4. doc/history.md entry under 0.41.0 naming the behaviour change for users (over-wide shift counts used to be
   undefined; they now yield 0; literal over-shifts are rejected) as a migration note.

No runtime change is expected; ABI stays 23. If you find a runtime change is needed, stop and report.

## Version

0.41.0 (user-visible: language behaviour and a new diagnostic). If lang/versions.py already says 0.41.0, keep it and
extend the 0.41.0 doc/history.md entry; else set 0.41.0 and open it. This lands after the 0.40.0 tag. The
integer-division Job (work/finding-integer-division-trap/) also edits §3.1.1 and the 0.41.0 history entry: keep your
edits self-contained so the two merge cleanly.

## Tests (regression first)

- Compile-and-run (subprocess, like `_compile_and_run` in lang/tests/driver/test_match_by_ref_variant.py) with
  counts held in variables so the optimiser cannot fold them: `1u64 << 70`, `x >> 64` and `x >> 200` on Uint64, the
  same on Uint (and every other shiftable type), and `<<=` / `>>=`: all yield 0. Record that the over-shift tests
  fail on the source commit and pass after. Build them at the optimisation level the e2e lanes use and also at -O2
  if the driver offers it, since poison shows differently under optimisation.
- Boundary: count = width - 1 gives the ordinary result; count = width gives 0.
- Negative controls: ordinary shifts (count 0, 1, 31, 63 as variables and as constants) still give the right values.
- Checker: literal counts at and above the width (each shiftable type, untyped and typed literals, and in `<<=` /
  `>>=`) are rejected with the new diagnostic; literal counts below the width and variable counts are accepted.
- IR pin: a shift by a constant count below the width emits no compare/select.
- Existing tests: if any existing test now fails, do NOT edit it: list it in the handoff for the owner.

## Out of scope

Integer division (separate Job), overflow trapping for `+ - *`, rotate helpers, masking-shift operators, signed
shifts (shifts take Uint operands only).

## Workers

Run the declared gate plus the named new and touched test files only; build under $TMPDIR
(DRIFT_TMP_ROOT=$TMPDIR/drift-tmp). List the memcheck/ASAN commands for the owner in the handoff. Record progress
in PROGRESS.md in this folder.
