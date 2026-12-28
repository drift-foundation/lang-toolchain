# Progress

Filed 2026-12-25 with a repro, from the Copy-aggregate bare-read fix (0.40.0). **Status: open; not diagnosed beyond the notes in `FINDING.md`, no fix started.**

**2026-12-27, implementation Job: awaiting review.** Source commit `a65feec0`; version 0.41.0, ABI 23.

- Re-verified on `a65feec0`: all three programs still failed exactly as `FINDING.md` says. LANGUAGE_BUG: yes.
- Row 1, cause as filed. A `catch` arm had it too (`_visit_expr_HTryExpr` lowered the arm's block, with its drops, before
  the result); `FINDING.md` lists only its unknown-name symptom.
- Rows 2 and 3, contrary to the inference in `FINDING.md`: the type checker (`type_checker.py`) types the result in the
  block's scope. The errors come from the second pass, `Checker._TypingContext` in `checker/__init__.py`, which inferred the
  result in the surrounding scope. Three more places had the block and its result apart: `ast_to_hir.py` resolved the
  result's names before the block's; `_walk_implicit_cs` did not know the two result positions (internal error for a
  shareable struct); and `hir_to_mir.py` gave a bare `String` read as the block's value to a consumer that takes it for
  an owned one (`xs.push(unsafe { s })`, double free).
- Now that locals can be named, `unsafe { val a = mk("a"); &a }` would have compiled into a use after free. It is rejected
  (`E_BORROW_OUTLIVES_BLOCK`), also in `catch` arms, for the loans the borrow checker knows.
- **Limit.** A reference returned by an ordinary call is not tracked: `{ val a = mk("a"); same(a) }` is still accepted
  and dangles, in these blocks as in match arms and plain blocks (observed). Closing it needs the per-function summary of
  `work/finding-ref-containing-type-escape/DIAGNOSIS.md` section 6 P3; guessing from the arguments would reject valid
  `unsafe` code that gets a reference out of a local holding a raw pointer.
- Refactor triggers: "String ownership-authoring conformance matrix" matches (a double free / use after free around a
  control-flow result). Deliverable is therefore the root-cause fix through the shared authorities
  (`_lower_owning_consume`, `_emit_cfg_result_extract`) and a bounded matrix, `test_block_value_ownership.py`: source ×
  consumer × exit, with the source read again. "Consolidate borrow-checker walkers" does not fire: no walker is added,
  the check reads loans that exist. `doc/refactor_triggers.md` is outside this Job's paths; a "fired again" note is proposed
  in the handoff.
- Filed, not fixed (match arms): `finding-match-arm-value-refers-to-arm-local`,
  `finding-match-arm-value-moves-copy-destructor`, `finding-match-arm-shadowed-name-type`.

**2026-12-27, revised after the first review: awaiting review.**

- Review finding 1 confirmed: the first candidate dropped `mk_cstr()` in `val p = unsafe { mk_cstr().get() };` at the end of
  the block, because only a value for which `contains_ref` is not NO kept its temporaries. Testing the value for pointers
  as well would still miss a handle or an address held as a number, so the rule is turned round: temporaries of the value
  go to the surrounding scope, where they were on `a65feec0` (`_hand_over_result_temps`). The exception is a temporary that
  holds a reference while the value can hold neither reference nor pointer: it may refer to a local of the block, so it
  must be dropped before it. This covers a value that is not used as well.
- Consequence for `catch` arms: such a temporary exists on one path only, and those are never dropped
  (`work/finding-branch-only-temp-leak`), as on `a65feec0`. The first candidate dropped some of them; a leak is preferred
  to a dangling pointer until that finding is fixed.
- Left open: a temporary that refers to a block local **and** a value that can refer to the temporary
  (`{ val a = ...; guard(&a).outer_ref }`). Both orders are wrong for some program; the temporary lives on, as before.
- Review finding 2 confirmed (a safe program was rejected) and fixed: the check is skipped if the value cannot hold a
  reference.
