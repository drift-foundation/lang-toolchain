# Job: integer division and remainder by zero stop with a message; nothrow checked helpers

Read FINDING.md first: it holds the owner's ruling and the approved specification wording, verbatim.

## Deliverables

1. Specification: insert exactly the approved "Division:" text from FINDING.md into §3.1.1 after the "Overflow:"
   bullets. No other specification edit.
2. Run-time check: every integer `/` and `%` (all integer types that support them: Int, Uint, Uint64, Int32, Uint32,
   Byte if applicable, and `/=` / `%=`) checks the divisor before the `sdiv`/`udiv`/`srem`/`urem`: zero always, and
   `MIN` with `-1` for signed types. On failure it prints a message naming the source file and line (and the
   operation) to stderr and aborts, like `assert` does (`drift_assert_loc` in
   lang/language_runtime/posix/assert_runtime.c prints "at file:line", a stack trace, and calls `abort()`).
   Put the check in ONE central place in lowering (one helper used by every division site), not scattered guards.
   Divisions whose divisor is a non-zero constant (and not `-1` for signed) need no check; say whether you elide them.
3. Compile-time error: a divisor written as the integer literal `0` (including typed literals like `0u`, `0u64`, and
   in `/=` / `%=`) is rejected by the checker with a clear diagnostic code and message.
4. Stdlib: nothrow `checked_div` / `checked_rem` for Int, Uint, Uint64 (and Int32/Uint32 if they support `/`),
   returning `Optional`, per FINDING.md. Doc comments per the stdlib doc convention.
5. doc/history.md entry under 0.41.0, naming the behaviour change for users (division by zero used to be undefined;
   it now stops with a message; literal zero is rejected; use checked_div to recover) as a migration note.

## Runtime/ABI ruling

Prefer reusing an existing runtime entry point (for example `drift_assert_loc`) so no new runtime-exported symbol is
needed: then ABI stays 23. If you conclude a new runtime-exported helper is required, that is an ABI boundary change:
bump DRIFT_RT_ABI_VERSION in lang/versions.py and update lang/tests/driver/test_abi_version_stamp.py in
the same patch, as AGENTS.md requires, and say so prominently in the handoff.

## Version

0.41.0 (user-visible: language behaviour, new diagnostic, new stdlib API). If lang/versions.py already
says 0.41.0, keep it and extend the 0.41.0 doc/history.md entry; else set 0.41.0 and open it. This lands after the
0.40.0 tag.

## Tests (regression first)

- Compile-and-run (subprocess, like `_compile_and_run` in lang/tests/driver/test_match_by_ref_variant.py): for `/` and
  `%` on Int, Uint, Uint64 with a run-time zero divisor, and for Int `MIN / -1` and `MIN % -1`: the process aborts
  (non-zero, SIGABRT), stderr names the source file and line. Record that these tests fail on the source commit
  (today: silent exit / wrong value) and pass after.
- Same for `/=` and `%=`.
- Negative control: ordinary divisions (non-zero divisors, negative divisors, Uint by 1) still produce the right values.
- Checker: literal `0` divisor (each integer type, and in `/=`) is rejected with the new diagnostic; a literal non-zero
  divisor and a variable divisor are accepted.
- checked_div / checked_rem: zero divisor -> None; MIN / -1 -> None; normal cases -> Some(correct value), each type.
  Callable from a `nothrow` function (pinned by a test).
- Existing tests: if any existing test divides by a run-time zero or a literal 0 and now fails, do NOT edit it: list
  it in the handoff for the owner.

## Out of scope

Shift-count rules (00B probe P3), overflow trapping for `+ - *` (§3.1.1 "should trap" in debug), float division,
deep-recursion and text.repeat probes (P4, P5), any `checked_add` family beyond div/rem.

## Workers

Run the declared gate plus the named new and touched test files only; build under $TMPDIR
(DRIFT_TMP_ROOT=$TMPDIR/drift-tmp). List the memcheck/ASAN commands for the owner in the handoff. Record progress
in PROGRESS.md in this folder.
