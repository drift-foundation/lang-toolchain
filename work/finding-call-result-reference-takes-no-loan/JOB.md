# Job: what a reference borrows, and for how long (095 corrected, on current main)

Owner-approved 2027-01-01. Hot, release 0.41.0. Replaces Job 095, whose candidate was accepted by its reviewer but not integrated.

## Inputs, all in this folder

- `candidate-095.diff`: the starting point (base `5353365a`). Port it to the source commit of this Job; do not start again. Known conflicts are small: `doc/history.md`, a parameter list in `from_typed_fn`, a call in `_borrow_check_lambda_definitions`. Keep both sides.
- `REVIEW-095.md` (Job 099) and `CHECK-099.md` (an independent check of it, with corrections): the defects, causes, repro sources and trial fixes. Where they differ, `CHECK-099.md` ran the code later. Both are evidence, not authority: revalidate on this tree.
- `DIAGNOSIS.md`, `PLAN.md`, `repros/` (Job 02E): probes, runner, corpus check.

## Decisions (owner, 2027-01-01)

1. The bodies of the called functions decide which arguments a result borrows (1A).
2. A reference reached through a `&mut` or a raw pointer inside an argument keeps the argument itself borrowed (2A).
3. Changing a container while an iterator or range over it is used later is a COMPILE-TIME error (3A). 095 exempts the container's own methods; remove that exemption and its list of container types.
4. The same rule holds in `for` loops, element writes included. A change after which the loop is left (`break`, `return`) stays legal. The run-time check stays as a backstop.
5. A destructor that can read a reference is a use of it (4A).

## Work, in this order

1. Port 095 and get its own tests green.
2. MEASURE before rewriting anything: list the code that decisions 2, 3 and 4 newly reject in stdlib, examples, the e2e corpus (`repros/corpus.py`) and the Drift programs inside the Python tests under `lang/tests`. Write file:line, the rule and the rewrite into `PROGRESS.md`. If valid code has no simple rewrite, or decision 4 alone rejects more than about 30 programs, STOP and hand in with that list: the owner decides.
3. Fix the defects, regression first:
   - B1 (regression against main): a result that holds a `&mut` reached through a `&mut` operand. Main's `_call_returns_optional_mut_ref` rule must not get lost. `test_mut_iter_next_while_borrowed_is_error` must pass unedited.
   - B2: a call of a callable parameter borrows nothing.
   - B3: a `&mut` into a container stays usable while an iterator hands out its items.
   - `test_share_capture_escape[router_spawned]` is valid and must compile, unedited: a type argument that is a reference is not a stored reference (`stores_ref`, not `contains_ref`).
   - A call without a recorded fact is an internal error, never "no loan".
4. Apply the specification text below.

## Specification text, approved by the owner: apply exactly as written, change nothing else in the specification

New section 3.10, after 3.9:

### 3.10. What a reference borrows, and for how long

**The result of a call** borrows from an argument if it may hold a reference that the called function took from that argument. If it may come from several arguments, it borrows from all of them. An argument that cannot reach the result is not borrowed once the call has returned. The bodies of the called functions decide. Where the function is not known (a parameter of function or callback type, an interface method), the result borrows from every argument that a function possible there could return a reference from. If the reference was reached through a `&mut` or a raw pointer inside the argument, the argument itself is borrowed too.

**A value that holds references** (a struct, a variant, an array, a closure, an iterator) borrows what they borrow. Each place is borrowed exclusively if the value may hold a `&mut` to it, otherwise shared.

**The borrow lasts** to the last use of the value or of anything taken from it. A value whose type has a destructor that can read the reference borrows until it is destroyed, or moved away on every path. A binding that is never used borrows to the end of its scope, unless its name starts with `_`.

4.9, last sentence, replace "Borrow lifetimes are scoped to braces; once the borrow ends, moving is allowed again." with:

A borrow ends with its last use (§3.10); then moving is allowed again.

8.3, replace the bullet "Iterator invalidation" with:

- **Iterator invalidation.** An iterator or range borrows its container (§3.10), and a `for` loop uses its iterator until the loop ends. Changing the container while the iterator is used later is a compile-time error: calling a method that takes it as `&mut`, writing an element, replacing it or moving it. A change after which the loop is left (`break`, `return`) is allowed. Where the compiler cannot see a structural change, the iterator detects it and aborts the process via `assert`-style failure with a diagnostic message, not via a typed `throw` from `next()`. This is deterministic and non-recoverable.

## Tests

- Every form in `REVIEW-095.md` and `CHECK-099.md` (B1, B2, B3, the decision 2 rows) is a regression: rejected, with message and position, next to a valid variant that is compiled and run. Add for both loop forms: push and go on (rejected), push and `break` (runs), element write (rejected).
- Existing tests may be edited only where this specification text makes the old program invalid. Keep each test's purpose, and list every edited test in the handoff with the spec section. The run-time invalidation tests become compile-error tests; keep at least one test that reaches the run-time check, if a program still can.
- Generated `om_*` fixtures: change `_gen.py` and regenerate; `_gen.py --check` passes.
- `test_receiver_placeholder` failed only on 095's old base; it passes on current main and must not be edited.

## Out of scope

- An UNNAMED temporary whose destructor reads a borrow (B4 in `CHECK-099.md`): Job 056, also 0.41, releases temporaries at the end of their statement. Name it under "Not covered". The four `sess` tests in `test_rvalue_arg_temp_drop_ab.py` depend on that lifetime: report what they do with your change and leave them unedited.
- A reference stored by a callee through an argument, and references hidden in an interface value or a type-variable value: list them under "Not covered".

## Rules

- VERSION: 0.41.0 and ABI 24 stay. Raise `PAYLOAD_VERSION` only if the meaning of the serialized facts changes, with the reason in the handoff.
- `doc/history.md`: your own `###` section at the end of the 0.41.0 entry, with migration notes (condition variables: `while not *g.get_mut() { cv.wait(g); }`; containers changed in a loop; guards). Do not edit the heading.
- Scan `doc/refactor_triggers.md` ("Consolidate borrow-checker walkers") and record the result.
- Run `tools/baton/verify.sh` and the test files you add or touch, by path. No full suite, no whole directories, no sanitizer lanes: list those commands for the owner.
- Remove `candidate-095.diff` from this folder in the same change. Add no reference to this folder anywhere else in the tree.
