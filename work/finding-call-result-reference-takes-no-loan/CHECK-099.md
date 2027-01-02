# Check of REVIEW-095.md

Labels: **Observed** (run here), **Confirmed** (read in code, git or spec), **Inferred**.
Repros: `probes/probes.py`, `probes/p2`, `probes/p3` (run with `run_probes.py TREE OUT`), `probes/t/*.drift` (programs of the failing tests). "freed" = valgrind "Invalid read".

## Verdict table

| Claim | Finding | Label |
|---|---|---|
| B1: programs main rejects compile under 095 and read freed memory | **Confirmed.** 4 of 5 repros freed (`peek_mut`: signal 11), the fifth has two live `&mut` to one element | Observed |
| B1 cause: early return before `_call_returns_optional_mut_ref` | **Confirmed.** Skipping the new branch for that result type makes 095 reject all five again | Confirmed by experiment |
| B2: a call of a callable parameter borrows nothing | **Confirmed.** Freed on main and 095 (`Fn -> &Int`, `Fn -> View`, `Callback1`); not a regression | Observed |
| B2 cause: `KL(b)` never matches `L(b)` in `_note_sources` | **Confirmed.** Mapping it there rejects all three; copying the value out first stays accepted | Confirmed by experiment |
| B3: a `&mut` into a container is usable under a live iterator | **Confirmed.** Both repros freed on both trees; the same program with `xs.get(0)` is rejected on both | Observed |
| "No rejection was found that is simply wrong" | **Refuted.** `router_spawned` is valid, safe, and rejected | Observed |
| "4A, now ... There is no reason left to wait"; freed reads in destructors are rejected | **Overstated.** Only for named values. An unnamed temporary with a destructor still reads freed memory (B4 below). Not a regression | Observed |
| The `&mut` half of 2A newly rejects "exactly the 9 `condvar_*` programs" | True only for the e2e corpus. **A tenth exists**: `_PARKED_STATES_SOURCE` in `test_liveness_interrogator.py` | Observed |
| One correction round on 095: B1, B2, B3, 2A | **Right direction, incomplete.** Add the share-capture fix, a decision on B4, a rebase, and the Python tests | see end |

**The tree `c095` is not main cb1a6bcd + 095.** It is byte for byte `53308a6b` + 095 in `lang`, `stdlib` and `doc`, apart from the 095 changes (Confirmed, `git archive` + `diff -rq`).
It lacks 093 (`65aa6289`), 08N (`593f414f`) and `c9513f21`. The ryzen1 log shows the same placeholder error, so that stack test very likely had the same old base (Inferred), not the one
`stack-ryzen1.txt` names. None of the missing commits touches B1, B2 or B3.

## The 8 failing tests

All 8 pass on main and fail on c095 (Observed; the ASan ones after building the `asan_ubsan` archive).

| Test | Class | main accepts | Memory-safe |
|---|---|---|---|
| `test_mut_iter_next_while_borrowed_is_error` | **none of a/b/c: a MISSING rejection, B1 itself** | no | yes, as it happens |
| `test_placeholder_is_the_receiver` | **(c)** old base, not 095 | yes | yes |
| `test_rvalue_arg_temp_drop_ab`, 4 tests | **(a)**, but 095 applies the rule to only one of two equal spellings | yes | yes |
| `test_sound_share_captures...[router_spawned]` | **(b)** too broad | yes | yes |
| `test_scoped_stack_resolver_via_thread_registry` | **(a)** | yes | yes |

### test_for_iterable_diagnostics
`val a: Optional<&mut Int> = next(&mut it); val b = next(&mut it);` must be an error ("cannot take mutable borrow"). 095 reports nothing. Spec 1.3: "`&mut` forbids any other use while borrowed".
The two items differ, so this program is harmless, but the same gap gives the crashes of B1. The report lists the shape (`x_two_mut_items`) as harmless and did not know that an existing test pins the rejection.
With the B1 fix the test passes (Observed). Do not edit the test.

### test_receiver_placeholder
The case `val r = make(3).text(.n)` gives "the value of this block holds a reference to a temporary". That is the origin analysis, not the borrow rule.
- `53308a6b` **without** 095: the same error. `65aa6289` (093 added): compiles. (Observed)
- c095 with 093's two hunks added for a trial: the test passes, so 095's own block-value check does not reject it either (Observed).

### test_rvalue_arg_temp_drop_ab (`sess` group)
`{ val a = probe(&mk(sess)); mid = sess.drops; }`. `mk` returns a `Token` with `&mut sess` and a destructor that writes `sess.drops`. The temporary lives to the end of the block; the read of `sess` is rejected.
- Required: 3.6 "the temporary is materialized and dropped at scope end, exactly once"; 1.3 "`&mut` forbids any other use while borrowed"; 4.9 "Borrow lifetimes are scoped to braces". The spec does not say in
  so many words that a destructor is a use; that is decision 4A.
- The rejected form cannot be written in source: `probe(&mk(sess))` is a redundant-borrow error (3.6, Observed). The test clears a flag to get past it. The source forms `val t = mk(sess)` and `val t = &mk(sess)` are rejected by 095 in the same way.
- **The normal spelling `probe(mk(sess))` is accepted by 095**, with the same lifetime of the temporary. This is B4. When B4 is closed, the "bare" half of these tests is rejected too.
- No compiler change is right here. The tests must observe the drop without reading `sess` under the guard (a shared atomic counter, or a print). That edit needs the owner's agreement.

### test_share_capture_escape[router_spawned]
`app: Arc<Router<&Request>>` is captured by `share` into `conc.spawn`. The router stores only callbacks that *take* a `&Request`; it stores no reference.
- Rule: `_capture_holds_reference` (c095 `borrow_checker_pass.py:720`) answers yes at once when `_is_ref_binding_id(app)`. 095 widened that to `contains_ref(type) is YES`, which counts type arguments.
  The next lines would have asked `capture_holds_reference(SHARE, ..)`, which uses `stores_ref` and says no; its docstring names exactly `Arc<Router<&Request>>` as shareable (Confirmed).
- Not required by the spec: no reference is captured. `stores_ref` is documented as the test of `Unborrowed` (5.14.1).
- **Narrowest change:** in that line test `int(cap.key.root_local) in self._synthetic_ref_binding_ids` instead of `_is_ref_binding_id(..)`; the type test that follows decides the rest. Tried: the test passes (Observed).
- **Unsafe cases stay rejected.** `move`/`copy` use `contains_ref`, which covers all that main's shortcut covered; `share` uses `stores_ref` (Confirmed). Spawning with a captured `&T`, `Optional<&T>`, `View` or
  `Arc<Keep<&Int>>` is still an error (Observed), but those errors come from the type-check phase, so they do not exercise the changed line.

### test_std_log_resolver_scoped_stack
**Not a reference return.** The error is at line 78: "cannot take shared borrow while mutable borrow active on 'mutst'": `val guard = mutst.ctx.push(..); if mutst.ctx.depth() != 1`. The guard holds `&mut` to the stack and is used
later (`move guard`). Required by 1.3, as quoted; same cause as the `sess` group and as the e2e guard programs 095 already edited. Migration: `guard.depth()` (that form is accepted and returns 42, Observed). Test edit: owner's agreement.
(The "reference return" errors in `pytest.log` belong to the two known 08P failures.)

## New finding B4: an unnamed temporary whose destructor reads a borrow

Freed on main and on 095; the named form is rejected by 095.

```drift
// Rd { p: &Int } has a destructor that reads *p
val a = prd(mkr(xs[0])); xs = [1]; return a;      // accepted, 1 invalid read
val a = mkr(xs[0]).get(); xs = [1]; return a;     // accepted, 1 invalid read
val t = mkr(xs[0]); val a = prd(t); xs = [1];     // 095: cannot write to 'xs' while it is borrowed
// public stdlib calls only; sts: Array<rt.ScopedStack<Int>>
val n = sts[0].push(1).depth(); sts = mks(); return 41 + n;   // accepted, 4 invalid reads, abort
```

Cause (Inferred): `_read_when_destroyed` holds bindings only, and the temporary of a bare argument or receiver has no binding when the borrow checker runs; its loans end with the call.
`doc/history.md` of 095 says "the end of the scope is its last use" without this limit. Either close it (keep such loans to the end of the enclosing block) or name it under "Not covered". The cost of closing it was not measured.

## Evidence for B1 to B3

| Probe | main | c095 | c095 + trial fixes |
|---|---|---|---|
| `b1_match`, `b1_val`, `b1_free` (`opt_mut`, then `reset`) | rejected | exit 0, 1 invalid read | rejected |
| `b1_two` (two `&mut`) | rejected | accepted, exit 1 | rejected |
| `b1_guard` (`peek_mut`, then `push`) | rejected | **signal 11**, invalid read | rejected |
| `it_two` | rejected | accepted, 42 | rejected |
| `b1_plainmut` (`w.cur_mut()`) | freed | freed | rejected only by the `&mut` half of 2A |
| `b1_shared` (`w.cur()`) | freed | freed | still freed with the `&mut` half |
| `b2_use1`, `b2_view`, `b2_cb` | freed | freed | rejected |
| `b2_local_fn` | freed | rejected | rejected |
| `b3_hand`, `b3_for` | freed | freed | not tried |
| `b3_control` (`xs.get(0)`) | rejected | rejected | rejected |
| valid: `b1_ok`, `v_loop`, `v_guard` | 42 | 42 | 42 |

Code: c095 `borrow_checker_pass.py:1820` returns; the old rule is at 1826. `ref_origins.py:2556` is `if args[idx] & result`.
The `&mut B` parameter form of B2, and the report's proposed fix for B3, were not tried.

## The recommendation

- **Base and direction: sound.** B1 blocks. The quickest safe repair is to keep main's `Optional<&mut T>` rule; the `&mut` half of 2A covers it and `w.cur_mut()` as well.
- **2A, the number 9.** The corpus is single-file e2e cases only. It missed every one of the real failures above, since Python tests embed their programs. `probes/t/parked.drift` is the same condition-variable loop
  (`val v = g.get_mut(); while not *v { cv.wait(g) .. }`): accepted by 095, rejected with the `&mut` half added (Observed). So 9 is a lower bound. The loop is safe, so this is a real migration cost, also downstream.
  Also, the 9 was measured on 095 for the `&mut` half only; for full 2A the only figure is 02E's on the prototype.
- **Add to the round:** (1) the share-capture fix; (2) B4, closed or named; (3) rebase onto current main before any further stack test; (4) owner's agreement for the resolver test, the 4 `sess` tests, and with 2A the
  condvar programs plus `test_liveness_interrogator.py`; (5) a run of `lang/tests/driver` on the corrected candidate.

## Side finding, not from 095

Passing one named function twice as a function value (`use1(same)` in two functions) fails on main: clang reports "invalid redefinition of function '__nothrow_wrap_same'" (Observed, `probes/t/wrapdup.drift`). It was not searched for among known findings.

## What was changed and what was not checked

- Trial edits were made in `c095` (`borrow_checker_pass.py`, `ref_origins.py`) from saved copies, and restored; checksums match (`tmp/orig.sha`). Runtime archives were built in `main/build` and `c095/build`.
- A command that would have made a full merged tree (main + 095) was denied by the permission system. The merge was therefore **not tested as a whole**; base comparisons and the 093 trial stand in for it.
- Not checked: the 1159-program corpus, the spread of B4 or of 2A over the driver tests, downstream code, packages, the report's other tables.
