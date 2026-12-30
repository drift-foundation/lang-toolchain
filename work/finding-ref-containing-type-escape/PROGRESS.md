# Progress

**2026-12-25, research Job: `DIAGNOSIS.md` written; no code changed.** Source commit `9f5ba89a` (0.40.0, ABI 23).

- All cases in `FINDING.md` still reproduce. LANGUAGE_BUG: yes. Commands and results: `DIAGNOSIS.md` section 1.
- 88 probe programs (four only on request) map the affected shapes; programs and runner are in the appendix of
  `DIAGNOSIS.md`. The class is wider than filed: plain `&T` can escape as well, through a return the check does not visit,
  a re-assignment, a method argument, or a store into an outer variable.
- `JOB.md` needs a decision before it starts: its single step, one transitive type predicate, fixes 1b but not N1. N1 also
  needs an origin analysis that fails closed, and a store rule that does not exist today (sections 3 and 6).
- Refactor trigger "Consolidate borrow-checker walkers": fires for the return/store part, not for 1b (section 5).
- Questions for the owner: `DIAGNOSIS.md` section 6, Q1 to Q4, and the scope question in section 5.
- Five adjacent defects were met and not fixed: section 4, A1 to A5. Each needs its own finding; A1 (references inside
  aggregates take no loan) is the serious one.

Estimates come from a scratch prototype and two scratch copies of the source commit with one test changed. They were built
under `$TMPDIR` from `git archive HEAD`, never in the checkout, and only the prototype source is kept, as a handoff
attachment. The implementation Job must revalidate everything on its own base.

## Verification

- `sh tools/baton/verify.sh`: 57 collected, 57 passed, none skipped (67 s, 8 workers); log in the handoff.
- Not run: the full suite, sanitizer and memcheck lanes, and the existing tests named in section 7.

**2026-12-26, implementation Job, 1b only (owner ruling 2026-12-25, option A on Q1): awaiting review.** Source commit
`81ce1225` (0.40.0, ABI 23). N1 (returned or stored values) is not touched; Q2 and Q4 are postponed; p16 stays rejected.

- Revalidated on `81ce1225`: c03, c05, c06, c07, c09 and `b_escape_via_variant_ref` still compiled; c01, c02, c04, c10
  were rejected; p05 ran 42. The line numbers in `DIAGNOSIS.md` section 2 had moved (00P); the code paths had not.
- Regression first: the new negatives failed on the source commit (11 driver cases, 5 borrow-checker cases, the e2e
  case), then the fix.
- P1: `TypeTable.contains_ref` with the three-valued `ContainsRef`, in `core/types_core.py`. `_contains_kind` had no
  caller and is removed.
- P2: used in `stage1/lambda_validate.py::_unsafe_boxed_capture` (its `_is_ref_valued_type` is removed) and in the
  borrow checker's capture test (`_capture_holds_reference`, behind `_has_ref_valued_move_or_copy_capture`).
  `_is_optional_ref_type` and `_is_ref_binding_id` stay: the loan tracking uses them. The return and store checks in
  `type_checker.py` and `_lambda_captures_borrowed_aggregate` are unchanged.
- UNKNOWN (interface value, type variable) is not rejected by the capture checks. c08 stays accepted.
- Refactor trigger scan (`doc/refactor_triggers.md`, all entries): none fires. "Consolidate borrow-checker walkers"
  asks for a new escape rule, taint propagation or a liveness walker; this is the existing capture rule with a
  corrected type test, and no walker is added or changed.
- Contrary to `DIAGNOSIS.md` section 6 P1 ("replace all four tests"): only the two capture tests are replaced, as the
  Job objective says; section 3 of the diagnosis shows why the return tests cannot simply take the predicate.
- New finding filed: `work/finding-generic-capture-not-rechecked-per-instance` (a generic function's escaping
  callback capturing `T`; also affects a plain `&T`; predates this Job).
- In-tree code newly rejected: none found; the comparison and its limits are in the handoff.

**2026-12-28, implementation Job 01W, N1 (P3, the origin analysis): awaiting review.** Source commit `dfbcff4c`
(0.41.0, ABI 23; the compiler sources are those of `7354285e`, the commit adds this Job's test file from a stopped turn).
Owner rulings Q2 A and Q4 A (`DECISIONS.md`) are followed.

- Revalidated on the source commit with the probe runner of `DIAGNOSIS.md`: every accepted `r`, `o`, `s`, `c` probe
  still compiled; the new test file had 48 failing and 25 passing cases there.
- New module `lang/driftc/stage1/ref_origins.py`: one origin analysis with a return rule and a store rule, per-function
  summaries to a global fixed point, tables for the intrinsics, the built-in array methods and the two registry setters.
  Called from the CLI after the capture checks (`validate_lambdas_non_retaining`), and from `compile_stubbed_funcs`
  when no Pass 1 state is handed in (the test entry point and `--dev`). On a program with type errors it runs too, so
  that the return rules are reported next to the type errors, as the type checker did; in that case a form it cannot
  follow is not reported and a body it cannot walk is skipped (`lenient`).
- Deleted from `type_checker.py`: `ref_origin_param` and its three update sites, `_return_origin`,
  `_borrowed_aggregate_requires_mut_origin`, `_ctor_name`, `_arg_for_field`, `_borrowed_aggregate_origins`,
  `_return_borrowed_aggregate_origins`, `_return_type_carries_borrowed_aggregate`, `_merge_borrowed_origin_maps`,
  `_infer_borrowed_return_origins`, `borrowed_return_origins_by_binding`, `_walk_returns`, `_walk_returns_borrowed` and
  the two return checks around them (410 lines). Kept: `_is_borrowed_aggregate_type`, `_check_borrowed_arg_boundary`,
  `_lambda_captures_borrowed_aggregate` (rejections by type, pinned).
- Result on the probes (probe runner of `DIAGNOSIS.md`, normal lane, final tree): r01-r19, o01-o15, s01-s17, c01-c10
  rejected (r19 and s01 by the older rules that already stopped them; s11, c04 by the checks by type; c09, c10 by the
  capture checks of 1b); p01-p07, p09-p15, p17 compile and run 42; p08 rejected (single parameter rule, Q2), p16 and p18
  rejected as before (by type); s08 is now reported at the user's call. l03 and l06 (A1) still compile: not this Job.
  In the CLI the capture checks of 1b run before the analysis, so c01-c03 and c05-c07 keep `E_ESCAPE_REF_CAPTURE`
  there; the probe runner goes through the test entry point, where the analysis reports first.
- Stdlib: all 40 modules imported into one program compile without a diagnostic from the analysis. No stdlib source
  was changed.

Where the implementation differs from `DIAGNOSIS.md` section 6, P3, and why:

- *"A result built from a raw pointer in unsafe code is taken to derive from the receiver, or from all parameters."*
  Not done. The existing e2e case `return_ref_registry_logger_helper_rejected` pins the rejection of
  `val st = rt.expect<T>(reg, ..); return &st.field;`, and that mapping accepts it. Storage behind a raw pointer of
  unknown provenance stays unknown (`RAW`) in the summary; a `&T` result with no parameter behind it is accepted only
  inside `unsafe` and in stdlib modules, as the old rule did in effect (it never looked into a callee).
- *"driftc.py (three call sites)", the third being the hidden-lambda worklist.* Two call sites. Lambda bodies are
  checked by the same pass, where the lambda is written (its bindings and types are in the enclosing function's typed
  body). The worklist is not reached by a check-only run, so r17 and r18 were accepted there on the source commit too.
- *Three rounds for the stdlib.* The global fixed point runs until no summary changes; a round is cheap. The whole
  analysis takes about 0.26 s of an 8.8 s check of a one-line program (1,514 functions, all stdlib).
- Two levels (borrow / contents) were not enough for the raw-pointer code in the stdlib: a raw pointer to a local is an
  alias of that local (`H`), not a borrow, and `ptr_at_ref` on a `RawBuffer` parameter needs an atom of its own.
- The interface and callback types answer UNKNOWN to `contains_ref` and are treated as types that can hold a
  reference; this is what closes r14, r16 and c08.

Behaviour changes beyond the probes (each is in `doc/history.md`):

- `var r = a; if c { r = b; } return r;` with `a`, `b: &T` parameters is now rejected by the unchanged single
  parameter rule. The old tracking kept the last assignment only and accepted it. p08 (`return c ? a : b`-like, two
  returns) was already rejected. Owner: this is the existing rule applied to all flows; say if it should wait for the
  separate question of relaxing that rule.
- The store rule is flow-insensitive (`r = &inner; ..; r = &outer;` is rejected), as the diagnosis proposed.

Not covered, known:

- Raw-pointer borrowed views (Q4 A, Job 05C).
- A store made by a callback into what it captured is checked in the body against the captured variables only; the
  place that calls the callback does not see it.
- Only the two registry setters are retaining sinks. `conc.spawn` and the executor submit calls stay with the capture
  checks of 1b.
- A1 (no loan for a reference inside an aggregate), A2, A4, A5 are untouched. A3 (s08 reported in stdlib) is gone with
  the walker that caused it.

Refactor trigger scan (`doc/refactor_triggers.md`, all entries): "Consolidate borrow-checker walkers" fires (third
trigger: a new escape rule; first trigger: taint propagation), as `DIAGNOSIS.md` section 5 found. The deliverable is
therefore the analysis, not one more walker, and the walkers it replaces are deleted. The five walkers the entry lists
in `borrow_checker_pass.py` find uses of a binding for loans and moves; they are not origin walkers and are not touched,
and the entry's Patch 2 (`_arm_binder_escapes` onto the utility) was left open by the diagnosis and is not in this
Job's acceptance. The entry therefore stays open; `doc/refactor_triggers.md` is outside this Job's work scope and is not
edited. No other entry fires (same reasons as in section 5).

### Verification (Job 01W)

All on the final tree, 2 CPUs, normal lane; base is a `git archive` export of `dfbcff4c` under `$TMPDIR`. Logs, junit
files and the ledger are handoff attachments.

- `sh tools/baton/verify.sh`: base 90 collected, 90 passed; candidate 90 collected, 90 passed.
- `lang/tests/driver/test_ref_containing_escape.py` (73 cases): base 47 failed, 26 passed; candidate 73 passed.
- e2e, new fixtures `variant_ref_return_local_rejected`, `ref_inner_scope_store_rejected`,
  `ref_holding_values_valid_flows`: base 2 failed (the two rejections), 1 passed; candidate 3 passed.
- e2e, existing cases run by name on the candidate (22): the five `return_*_rejected` / `callback_variant_*` cases, the
  twelve `struct_ref_field_*` cases, `result_ok_noncopy_binder_drop_ordering`,
  `result_ok_mixed_payload_arms_drop_ordering`, `std_json_fn_get_path`, `std_json_located`, `hashset_iter_basic`: all pass.
- Existing test files run by name on the candidate (16 files, 287 cases, all pass): the ten of `DIAGNOSIS.md` section
  7, plus `test_ref_return_diagnostics_span.py`, `test_ref_to_interface_coercion.py`,
  `test_ref_containing_capture_escape.py`, `test_lambda_borrowed_captures.py`,
  `borrow_checker/test_ref_containing_capture_escape_level.py`, `core/test_type_table_contains_ref.py`.
- In-tree enumeration (check-only, candidate): 19 `examples/` entries and 130 e2e fixtures picked by `grep` for
  references in type arguments, fields, return types or assignments; the analysis reports only in fixtures that expect
  a rejection. Stdlib, all 40 modules in one program: clean.
- No existing test was edited. Not run: the full suite, sanitizer, memcheck and `DRIFT_DEBUG` lanes, the other e2e
  fixtures, and the named existing files on base (nothing fails on the candidate to compare).

Observed on the way, not fixed, not filed as folders (outside this Job's work scope): a check-only run never reaches the
lambda worklist, so lambda bodies are not borrow-checked there (the origin rules now are); a call through a module
alias (`helper.stash(v, h)`) has no source position on its call node; A4 again (`refs.push(&a)` on `Array<&T>`).

**2026-12-28, implementation Job 01W, correction after review: awaiting review.** Candidate reviewed: `32c85fac`;
verdict changes-requested (F1 to F4 and four requested changes). The review is the reviewer's attachment
`review-findings.md` of that verdict; it is answered finding by finding in the handoff
(`correction-answers.md`). What changed: `lang/driftc/stage1/ref_origins.py` (the analysis), and
`lang/driftc/driftc.py` with `lang/driftc/packages/provisional_dmir_v0.py` (a package carries the summaries).

- F1 (built-in array methods on a local array), fixed. Reproduced first: `r1`, `r8` aborted, `r2b` read freed storage,
  `r7` (valid) was rejected. The receiver of a built-in array method is now the array place whatever type the checker
  recorded for it; `extend` stores what its argument array holds (its summary named the argument array itself), `dup`
  has a summary. The reviewer's reading of the cause was right.
- F2 (call through a function value), fixed, not by the patch shape the review proposed. The proposed conservative
  summary for every such call was implemented first and disproved by three existing tests
  (`test_nested_boxed_callback_captures.py`): `fn make(prepare: CallbackThrow2<&String, Bool, Holder>) -> Holder` hands
  a local to `prepare.call` and returns the `Holder`, which is valid. The callable is now followed instead. The value
  of a callable expression says what it is: a lambda of this function, a named function, a callable that came in
  through a parameter, or an unknown callable. A lambda or a named function is applied where it is called. For a
  callable from a parameter the summary records which arguments it is called with and that the result holds what the
  call gives, and every caller resolves that with the callable it passes. Only an unknown callable gets the
  conservative summary. `fn outer(f: Fn(&Handle) -> Speaker) -> Speaker { val h = ..; return f(&h); }` is accepted and
  `outer(mk)` is rejected at the call.
- Interface method calls went through the same indirect path and applied no store either (the reviewer's `y09` / `r3`).
  A conservative summary here rejects `w.write(line)` for every `&mut self` interface method, so the call now takes the
  union of the summaries of the implementations of that method in the program. Whole-program assumption, stated in
  `doc/history.md`.
- F3 (lambda that stores its parameter in a captured variable), fixed instead of left for an owner decision: it is
  the s05 store with a lambda in between. The lambda body's own summary (with stores into captured variables) is applied
  where the lambda is called. That is the immediate call of the review, and also a callback handed to a function that
  calls it: `each(xs, |x| captures(&mut r) => { r = x; })` compiled and read freed storage (run rc 144) on the reviewed
  candidate; found while fixing F3, not in the review.
- Check-only against compile (requested change 4), fixed for the cases found: a generic function is analysed as a
  template, and a value typed by a type variable holds a reference to a local of the template only conditionally. It is
  not reported in the template; the summary tells callers that the result may hold a reference to a local of the
  callee, and the call that makes the type concrete is reported (new message, `call result holds a reference to a local
  of the called function ...`). `x01`, `x29`, `y08`, `r5` are rejected by a check-only run with the message and
  position the compile gives; a generic function that passes a local of its own to a callback is accepted with `R = Int`
  and rejected at the call with `R = Optional<&Handle>`, by both.
- F4 `r10` (destructor reads a reference to a local declared later in the same scope): not fixed, filed as child
  finding `findings/finding-destructor-reads-later-declared-referent` (open). It needs a rule on declaration order and
  destructors, and two owner decisions.
- Not in the review, a defect of the reviewed candidate: with the stdlib loaded as a signed package every program was
  rejected (ten diagnostics inside `std/json/json.drift` for a hello-world). Two existing tests show it
  (`test_borrowcheck_lambda_bodies.py::test_lambda_bodies_are_checked_when_the_stdlib_is_a_package`,
  `test_fat_arc_interface_views.py::test_pkg_fat_arc_as_interface_helper_body_pulled_in`); the first turn did not run
  them and the review did not either. Cause: a consumer does not type-check the bodies of a package's generic
  functions, so the analysis had no summary for them and judged their calls by the parameter types. Fixed: the module
  payload of a package has a new list `origin_summaries`, and the consumer's analysis reads it for functions it has no
  body for. `payload_version` stays 2 (an existing test pins it; the field is additive); a package built by an older
  compiler behaves conservatively and has to be rebuilt, as `doc/history.md` says. Owner may prefer a payload version
  bump; that is one line plus the pinning test.

Child findings:

- `findings/finding-destructor-reads-later-declared-referent`: open.

Observed on the way, not this Job's defect, reproduced on the base `7354285e` too; not filed as folders (a top-level
finding folder is outside this Job's work scope); repros are in the handoff:

- A `&mut self` method called on an interface value does not keep its write:
  `var s: Sink = move v; s.put(b); return s.first();` returns the old field (exit 9, expected 42). This is why the
  reviewer saw "no visible effect" in `r3`. LANGUAGE_BUG, interface dispatch or lowering.
- `match ys.get(0) { Some(e) => { return e.tag; } .. }` with `ys: Array<&Handle>` (binder of type `&&Handle`) is
  accepted by the checker and crashes lowering: `NotImplementedError: field access is only supported on structs in v1
  (have TypeKind.REF)` (`stage2/hir_to_mir.py`, `_visit_expr_HField`). LANGUAGE_BUG, checker / lowering contract.

Still not covered (also in `doc/history.md`): a closure that left the function it was written in and stores through a
`&mut` it captured by value; `r10`; raw-pointer views (Q4 A, Job 05C). A function that calls a callable parameter with
a local of its own is judged at its callers; one that nobody calls is not reported.

### Verification (Job 01W, correction)

The correction attempt that made the changes above reached the provider time limit while its test chain was running;
its logs are gone. A second attempt (fresh session, same day) changed no compiler source, added two `range` cases to
`test_ref_containing_escape.py` (`_STORE_REJECTED["local_array_range_into_outer_variable"]`,
`_CONTROLS["local_array_range"]`), and ran the verification below. 2 CPUs, `-n2`, normal lane; base is a `git archive`
export of `dfbcff4c` under `$TMPDIR` with the new test files copied in where stated. Logs, junit files and the ledger
are handoff attachments.

- `sh tools/baton/verify.sh`: base 90 collected, 90 passed; candidate 90 collected, 90 passed.
- `lang/tests/driver/test_ref_containing_escape.py`: candidate 110 collected, 110 passed, and the two `range` cases
  added afterwards: 2 collected, 2 passed.
- Base, the same file with `lang/tests/stage1/test_ref_origins_package_summaries.py` in one run:
  113 collected, 39 passed, 73 failed, 1 collection error. The collection error is the unit file, which
  imports the new module; the passing cases are the controls and the valid programs.
- `lang/tests/stage1/test_ref_origins_package_summaries.py`: candidate 18 collected, 18 passed.
- e2e by name, the 3 new fixtures and 23 existing ones: candidate 26 collected, 26 passed. The 3 new fixtures on base:
  3 collected, 1 passed, 2 failed (the two rejections).
- `test_borrowcheck_lambda_bodies.py`, `test_fat_arc_interface_views.py`, `test_nested_boxed_callback_captures.py`:
  candidate 57 collected, 57 passed.
- `packages/test_package_v0_determinism.py`, `test_driftc_package_v0.py`, `test_unpack_cli.py`,
  `test_dep_version_prefilter.py`: candidate 90 collected, 90 passed.
- 15 existing files on the return, store and capture rules (those of `DIAGNOSIS.md` section 7 and the six named in
  the first verification section): candidate 276 collected, 276 passed.
- Probe runner of `DIAGNOSIS.md` on the final tree: r01-r19, o01-o15, s01-s17, c01-c10 rejected; p01-p07, p09-p15, p17
  run 42; p08, p16, p18 rejected as before; l03 and l06 (A1) still accepted.
- The reviewer's 74 probes on the final tree: every program the review listed as wrongly accepted is rejected, except
  `r10` / `x27` (child finding) and `x08` / `r9` (no dead read shown); `r7` and `y15` (valid) are accepted, `r7` runs 42.
- No existing test was edited. Not run: the full suite, the whole e2e sweep, whole test directories, the sanitizer,
  memcheck and `DRIFT_DEBUG` lanes, `test_trust_verify_package_cli.py`, and the in-tree enumeration of the first turn
  (its result predates the correction). The commands are listed in the handoff for the owner.

**2026-12-29, implementation Job 01W, second correction after review: awaiting review.** Candidate reviewed:
`a7ade0bf`; verdict changes-requested (F1 to F5, six requested changes). The review is the reviewer's attachment
`review-findings.md` of that verdict; it is answered finding by finding in the handoff (`correction-answers.md`).
What changed: `lang/driftc/stage1/ref_origins.py`, 14 cases added to `lang/tests/driver/test_ref_containing_escape.py`,
`doc/history.md`. Not changed: `driftc.py`, the package code, the stdlib, any existing test.

- F1 (the summary iteration stopped after 40 rounds and accepted), fixed. Reproduced first with the reviewer's
  `q03`, `q03h`, `q03r`. The reviewer's reading was right. No round limit is left: the summaries are joined with
  their previous value and run until none changes; the iteration inside one body has no limit either.
- F3 (callables feeding each other resolved in three rounds), fixed the same way: until nothing changes.
- F2 (a callee keeps what a callable parameter hands back, past the local it was called with), fixed with the
  first of the two shapes the review proposed, a deferred fact resolved by the caller. The second shape (reject
  the store in the callee) was not taken: it rejects a function that is valid for every callable that gives
  nothing back, and the generic form (`t14`) cannot be decided in the template at all. New atoms inside the
  callee, `KL(b)` and `KS(b)`; new summary edge `(KX(i), LOC)`; new message at the call that names the callable
  (`the callable passed to this call hands back or stores a reference to its argument, and the called function
  keeps that reference longer than the local it points at (MVP escape rule)`).
- Found while fixing F2, not in the review, each accepted by the reviewed candidate and closed now: the callable
  stores one argument through another that is a longer-lived local of the callee; the callable returns what a
  local of the callee holds (the caller had instantiated that local as gone, and lost what it held); the
  callable stores a parameter of the callee into a local of the callee that is returned. For the last two the
  callee now assumes the worst about the callable, whatever it is.
- Contrary to what the fix first did: adding what the local holds to the result made the valid
  `fn outer(f, h) -> &Handle { val v = View(h = h); return f(&v); }` fail the single-parameter rule (two origins,
  the callable and `h`). The rule now does not count the callable next to a reference parameter.
- The depth limit of 8 on chains of reference types is removed in five loops; in `_auto_deref` reaching it meant
  a store into the wrong region.
- F4, not changed: the payload version and the reading of a package without `origin_summaries` wait for the
  owner. Refusing such a package while the version number stays 2 was considered and not done: "version 2" would
  then mean two things, and it would have to be redone whichever way the owner rules. Not measured against the
  tests. Refactor-trigger scan redone, see below.
- F5 (a summary from a package knows only the package's implementations of an interface), not fixed: child
  finding `findings/finding-package-summary-misses-consumer-implementations` (open). The cheap shapes do not work
  (reasons in its `FINDING.md`); the working shape is a new summary form.
- The two lesser observations of the review (`_outlives` on an unknown scope, an assignment to something that is
  not a place) are left as they are: no change was requested, and the effect on valid in-tree programs needs the
  full suite.

Refactor trigger scan, redone (`doc/refactor_triggers.md`, all entries). "Consolidate borrow-checker walkers":
fires, unchanged, the analysis is the deliverable. "Promote DMIR `_to_jsonable` discriminators": its third trigger
("another planned `.dmp`-format change that lets us bundle the discriminator promotion") matches in letter since the
first correction added `origin_summaries` to the module payload; the first correction's record ("no other entry
fires") was wrong. Not bundled: the promotion needs the existing package tests changed, which this Job's acceptance
forbids; the entry's plan keeps a back-compat read path, which the strict pre-1.0 rule (written later) forbids, so
the entry needs the owner's revision first; and the list holds no dataclass, so it adds no discriminator. Owner
decision wanted, together with the payload version. The other entries do not fire (drops, moves, raw writes, handle
types: none is touched). `doc/refactor_triggers.md` is outside this Job's work scope and is not edited.

Child findings:

- `findings/finding-destructor-reads-later-declared-referent`: open.
- `findings/finding-package-summary-misses-consumer-implementations`: open (filed 2026-12-29).

Still not covered (also in `doc/history.md`): the two child findings; a closure that left the function it was
written in and stores through a `&mut` it captured by value; raw-pointer views (Q4 A, Job 05C); a callee that
cannot be looked into is not assumed to call a closure with a local of its own; a function that calls a callable
parameter with a local of its own is judged at its callers, and one that nobody calls is not reported. Known
imprecision of the F2 fix (a valid program rejected, never the reverse): the facts are per callable parameter,
not per call of it.

### Verification (Job 01W, second correction)

One sequential chain on the final tree, 2 CPUs, `-n2`, normal lane; no compiler, test or stdlib file was edited
after it started. `base` is a `git archive` export of `7354285e`, `prev` one of the reviewed candidate `a7ade0bf`,
both under `$TMPDIR` with this turn's test file copied in. Logs, junit files and the ledger are handoff attachments.

- `sh tools/baton/verify.sh`: candidate 90 collected, 90 passed; base 90 collected, 90 passed.
- The 14 cases added in this turn: candidate 14 passed; reviewed candidate 10 failed (every rejection), 4 passed
  (the valid companions); base 11 failed, 3 passed (the valid `outer` that returns what a callable gives for a
  local view is rejected by the old return rule there).
- `lang/tests/driver/test_ref_containing_escape.py` with `lang/tests/stage1/test_ref_origins_package_summaries.py`:
  candidate 144 collected, 144 passed. The driver file alone on base: 126 collected, 84 failed, 42 passed.
- `test_borrowcheck_lambda_bodies.py`, `test_fat_arc_interface_views.py`, `test_nested_boxed_callback_captures.py`:
  candidate 57 collected, 57 passed.
- e2e by name, the 3 new fixtures and 22 existing ones: candidate 25 collected, 25 passed.
- 15 existing files on the return, store and capture rules: candidate 276 collected, 276 passed.
- `packages/test_package_v0_determinism.py`, `test_driftc_package_v0.py`, `test_unpack_cli.py`,
  `test_dep_version_prefilter.py`: candidate 90 collected, 90 passed.
- Probes, check-only on the final tree: the reviewer's `q01`, `q01h`, `q03`, `q03h`, `q03r`, `q04`, `t14` rejected,
  its controls unchanged, `t13` accepted; all 40 stdlib modules in one program: clean.
- No existing test was edited. Not run: the full suite, the whole e2e sweep, whole test directories, the sanitizer,
  memcheck and `DRIFT_DEBUG` lanes, `test_trust_verify_package_cli.py`, the in-tree enumeration of the first turn.

**2026-12-29, implementation Job 01W, third correction after review: awaiting review.** Candidate reviewed:
`1dd9cea2`; verdict changes-requested (R1, R2 blocking; R3 for the owner). The review is the reviewer's attachment
`review-findings.md` of that verdict; it is answered finding by finding in the handoff (`correction-answers.md`).
What changed: `lang/driftc/stage1/ref_origins.py`, 27 cases added to `lang/tests/driver/test_ref_containing_escape.py`,
1 case added to `lang/tests/stage1/test_ref_origins_package_summaries.py`, `doc/history.md`. Not changed: `driftc.py`,
the package code, the stdlib, any existing test.

- R1 (endless recursion when a call through callables reaches the depth limit), fixed. Reproduced first with the
  reviewer's `d01` (RecursionError in a check-only run). The reviewer's reading of the cause was right: at the limit
  `_call_through` called itself with the same callables. Three changes. A lambda or a named function is applied to
  one set of arguments once per walk of a body (`_apply_callable`); an application met again while it is being
  worked out gives what is known of it so far, and the body is walked again until that no longer grows. The path at
  the limit applies nothing further, reports the call and gives an unknown origin. The limit is 512, not 6.
- Contrary to the previous record ("beyond it the callable is treated as unknown, the conservative answer"): that
  was never what the code did. Also contrary to a first idea, keeping the limit at 6 and only making it end: a valid
  table of handlers that call each other through the table nests as deep as the table is long (the valid 70-handler
  program was then rejected), so the limit had to go far above any written program, and recursion had to stop
  counting. A valid program deeper than 512 is rejected with a message of its own; that is the one stated limit.
- R2 (a local behind a value of type-variable type was followed by the return rule only), fixed. Reproduced first
  with `g01`, `g05`, `g06` (accepted by a check-only run) and the reviewer's package probes (`a1` ran 210). `CL` is
  now followed by the store rule (a longer-lived local of the template, a parameter, a captured variable), by the
  edges for a callable parameter and by `_retain`. The template is still accepted, because whether the reference
  exists depends on the type argument; its summary says what happens if a type argument holds a reference (new
  summary atoms `CLOC` and `CX`), and the call whose type arguments are concrete decides. New message for a
  reference the generic function keeps in a place of its own:
  `the called generic function keeps a reference to a local of its own longer than that local when a type argument
  holds a reference, as one does at this call (MVP escape rule)`. The other cases reuse the messages for a local of
  the called function.
- Not taken: reporting in the template (it would reject `g<T>` for every `T`, also for a type that holds nothing),
  and waiting for the instance (that is what a check-only run and a package consumer do not have).
- Found while fixing R2, not in the review: the checker records the type arguments of a call only when they are all
  concrete, so a generic function that passes its own type variable on (`outer<T>` calling `g<type T>`) had no type
  arguments at that call and the valid `outer<type Plain>` was rejected by the first form of the fix. The type
  variables of the callee are now matched against the types the call gives its parameters (`_bound_type_args`),
  and the question is handed to the callers of `outer`.
- Known imprecision of the R2 fix (a valid program rejected, never the reverse): the type arguments of a call are
  not told apart. A function with two type variables that keeps a value of one of them is rejected when the other
  one holds a reference. No stdlib function has such a fact (0 of 1323 summaries of the 40 modules).
- R3 (payload version and reading of a package without `origin_summaries`): not changed, owner decision. The list
  may now also hold `CLOC` and `CX` entries; a compiler that does not know them reads no summary for that function
  (an entry that is not well formed is not taken) and judges the call by the parameter types.
- The module text of `ref_origins.py` is corrected in the two places the review named (the sentence about the
  instance, the section "Limits").

Refactor trigger scan, redone (`doc/refactor_triggers.md`, all entries): unchanged from the second correction.
"Consolidate borrow-checker walkers" fires and the analysis is the deliverable. "Promote DMIR `_to_jsonable`
discriminators" matches in letter through the package change and waits for the owner together with R3. No other
entry fires.

Child findings:

- `findings/finding-destructor-reads-later-declared-referent`: open.
- `findings/finding-package-summary-misses-consumer-implementations`: open.

### Verification (Job 01W, third correction)

One sequential chain on the final tree, 2 CPUs, `-n2`, normal lane; no compiler, test or stdlib file was edited
after it started. `base` is a `git archive` export of `7354285e`, `prev` one of the reviewed candidate `1dd9cea2`,
both under `$TMPDIR` with this turn's test files copied in. Logs, junit files and the ledger are handoff attachments.

- `sh tools/baton/verify.sh`: candidate 90 collected, 90 passed; base 90 collected, 90 passed.
- The 28 cases added in this turn: candidate 28 passed; reviewed candidate 24 failed, 4 passed (the 3 valid generic
  companions, and one compile rejection the instance already gave); base 27 collected (the driver file only),
  18 failed (every rejection), 9 passed (the valid programs, which the base compiles and runs 42).
- `lang/tests/driver/test_ref_containing_escape.py` with `lang/tests/stage1/test_ref_origins_package_summaries.py`:
  candidate 172 collected, 172 passed.
- `test_borrowcheck_lambda_bodies.py`, `test_fat_arc_interface_views.py`, `test_nested_boxed_callback_captures.py`:
  candidate 57 collected, 57 passed.
- e2e by name, the 3 fixtures of this Job and 22 existing ones: candidate 25 collected, 25 passed.
- 15 existing files on the return, store and capture rules: candidate 276 collected, 276 passed.
- `packages/test_package_v0_determinism.py`, `test_driftc_package_v0.py`, `test_unpack_cli.py`,
  `test_dep_version_prefilter.py`: candidate 90 collected, 90 passed.
- Probes on the final tree: the reviewer's `d01` to `d04` compile and run 42; its `g01`, `g01b`, `g05`, `g06` are
  rejected by a check-only run and by a compile; its controls are unchanged; its package consumers `a1`, `a5`, `a6`
  are rejected; all 40 stdlib modules in one program: clean.
- No existing test was edited. Not run: the full suite, the whole e2e sweep, whole test directories, the sanitizer,
  memcheck and `DRIFT_DEBUG` lanes, `test_trust_verify_package_cli.py`, the whole driver file on the base, the
  in-tree enumeration of the first turn.

**2026-12-29, implementation Job 01W, fourth correction after review: awaiting review.** Candidate reviewed:
`bb57fedc`; verdict changes-requested (one defect left under R2; R3 for the owner). The review is the reviewer's
attachment `review-findings.md` of that verdict; it is answered in the handoff (`correction-answers.md`). What
changed: `lang/driftc/stage1/ref_origins.py`, `lang/driftc/driftc.py` (the package loop, for the ruling on R3),
15 cases added to `lang/tests/driver/test_ref_containing_escape.py`, 14 to
`lang/tests/stage1/test_ref_origins_package_summaries.py`, `doc/history.md`. Not changed: the package code, the
stdlib, any existing test.

- R2, the open path (`g13`: a generic function passes its type variable on to the storing generic function and
  receives the store in a local of its own), fixed. Reproduced first: a check-only run accepted `g13`. The
  reviewer's diagnosis was right and its experiment is the fix: the loop in `_store` that looks at what reaches a
  local ran only in the reporting walk, or when the body had seen a callable parameter or had made a `CL` in
  `_eval`. A `CL` made by `_instantiate` from a callee's `CLOC` did not count, so the walks that make the summary
  skipped the loop and the summary of the forwarding function had no `(CX, LOC)`.
- The guard is removed, not widened: every walk now runs the loop, and the flag `_has_cl` is gone. Setting the
  flag in `_instantiate` as well would have closed this path and left the summary depending on which places
  remember to set a flag. Cost: none measurable. All 40 stdlib modules in one program check in 11.1 to
  11.7 s (11.0 to 11.6 s on the reviewed candidate), the reviewer's 120-handler table in 12.3 to 12.5 s (12.2 to
  12.7 s).
- The lambda path the review named and did not build (a lambda in a generic function stores into a variable it
  captured): built (`g19`), and it was not open. The reviewed candidate already rejects it, because the lambda's
  own pass makes the `CL` in `_eval`, ran the loop, and its summary carries `(CX, LOC)`. Kept as a test (a pin; it
  passes on the reviewed candidate).
- Audit asked for by the review: no other summary fact depends on the reporting walk or on a like flag. The
  remaining uses of `report` only emit a diagnostic or set the span for one (`_check_return`, the three messages
  in `_store` and `_retain`, the statement span, the one-time check of a lambda body, `_call_result`, the two
  messages in `_call_through` and `_apply_summary_edges`, `MSG_CALL_GENERIC_KEEPS`). `_handed` is still read by
  `_keeps`, where it is data (which callable parameters were handed the local), not a shortcut.
- Seen while building the lambda probe, not fixed, outside this Job: a lambda with a parameter of type `&T` inside
  a generic function, called where it is written, does not type-check ("no implementation for trait ... on
  receiver Ref<T>", "call target is not a function value"). The base gives the same errors, so it is not from
  this Job; whether it is a defect or a limit of lambdas in generic functions is for the owner. The probe uses a
  lambda without parameters.
- R3 (payload version, old packages): settled by the owner in this turn (Job thread, ruling of 2026-12-29) and
  applied. `origin_summaries` is required in a module payload: a package without the list, or with an entry or
  an atom this compiler does not know, is refused with a diagnostic that says to rebuild it
  (`origin_summaries_problem` in `ref_origins.py`, used by the package loop of `_run_compile_cli`). No fallback
  is left in the loader. This source commit says `payload_version` 2 and is left so; main uses 3 and the merge
  takes it. 16 cases added (2 driver cases with a positive part, 14 unit cases); existing tests unedited.

Refactor trigger scan, redone (`doc/refactor_triggers.md`, all entries): unchanged. "Consolidate borrow-checker
walkers" fires and the analysis is the deliverable. "Promote DMIR `_to_jsonable` discriminators" matches in letter
through the package change; the ruling on R3 does not mention it, so it is still put to the owner. No other
entry fires.

Child findings:

- `findings/finding-destructor-reads-later-declared-referent`: open.
- `findings/finding-package-summary-misses-consumer-implementations`: open.

### Verification (Job 01W, fourth correction)

Second chain, on the final tree (after the ruling on R3 was applied), 2 CPUs, `-n2`, normal lane:

- `sh tools/baton/verify.sh`: 90 collected, 90 passed.
- The 16 cases for the ruling: final tree 16 passed; reviewed candidate `bb57fedc` 16 failed (2 because the
  package is read, 14 because the checking function does not exist there).
- The Job's unit file in full and every case of its driver file that loads a package or is on the forwarded
  store: 50 collected, 50 passed.
- `packages/test_package_v0_determinism.py`, `test_driftc_package_v0.py`, `test_unpack_cli.py`,
  `test_dep_version_prefilter.py`: 90 collected, 90 passed.
- The Job's two test files in full: 201 collected, 201 passed.
- Not rerun on the final tree: the callback and lambda files, the 15 rule files and e2e by name. Their results
  below are for the tree before the ruling, which differs from the final tree in the package loop of `driftc.py`,
  one new function in `ref_origins.py` (no line of the analysis), the 16 added cases and `doc/history.md`.

First chain, on the tree before the ruling was applied: one sequential chain, 2 CPUs, `-n2`, normal lane; no compiler, test or stdlib file was edited
while it ran. `base` is a `git archive` export of `7354285e`, `prev` one of the reviewed candidate `bb57fedc`,
both under `$TMPDIR` with this turn's driver test file copied in. Logs, junit files and the ledger are handoff
attachments.

- `sh tools/baton/verify.sh`: candidate 90 collected, 90 passed; base 90 collected, 90 passed.
- The 13 cases added in this turn: candidate 13 passed; reviewed candidate 9 failed (the four forwarding shapes by
  check and by compile, the package case; each accepted there), 4 passed (the two valid companions and the lambda
  shape by check and by compile); base 11 failed (every rejection), 2 passed (the valid companions).
- `lang/tests/driver/test_ref_containing_escape.py` with `lang/tests/stage1/test_ref_origins_package_summaries.py`:
  candidate 185 collected, 185 passed.
- `test_borrowcheck_lambda_bodies.py`, `test_fat_arc_interface_views.py`, `test_nested_boxed_callback_captures.py`:
  candidate 57 collected, 57 passed.
- 15 existing files on the return, store and capture rules: candidate 276 collected, 276 passed.
- e2e by name, the 3 fixtures of this Job and 22 existing ones: candidate 25 collected, 25 passed.
- `packages/test_package_v0_determinism.py`, `test_driftc_package_v0.py`, `test_unpack_cli.py`,
  `test_dep_version_prefilter.py`: candidate 90 collected, 90 passed.
- Probes on the final tree: the reviewer's `g13` rejected by a check-only run and by a compile, at the call;
  `g13v` runs 42; package consumer `b13` rejected by check and by compile, `b13v` runs 42; the reviewer's other
  probes keep their answers; all 40 stdlib modules in one program: clean.
- No existing test was edited. Not run: the full suite, the whole e2e sweep, whole test directories, the sanitizer,
  memcheck and `DRIFT_DEBUG` lanes, `test_trust_verify_package_cli.py`, the whole driver file on the base, the
  in-tree enumeration of the first turn.


**2026-12-29, implementation Job 01W, fifth correction after review: awaiting review.** Candidate reviewed:
`3b2cd88a`; verdict changes-requested (F1, F2, F3; the path of the fourth review and the ruling on R3 closed).
The review is the reviewer's attachment `review-findings.md` of that verdict; it is answered in the handoff
(`correction-answers.md`). What changed: `lang/driftc/stage1/ref_origins.py`, 85 cases added to
`lang/tests/driver/test_ref_containing_escape.py`, `doc/history.md`, one child finding filed. Not changed:
`driftc.py`, the package code, the stdlib, any existing test.

- F1 (a function passes its callable parameter on and keeps the result), fixed. Reproduced first: `k10` accepted
  by a check-only run. The reviewer's diagnosis holds: in the forwarding function the result was `KR` and nothing
  said that the callable had been called with a local that is gone. The fix follows the value instead of reading
  the callee's summary as the experiment did: `_call_through` adds `KD(i)` to what a callable parameter gives
  when one of its arguments is a local of a callee that has returned. `KD(i)` reaching a call result that the
  function does not return as it is (`_call_result`), a local (`_store`) or a retaining parameter is a
  `(KX(i), LOC)` fact at once: no place outlives a local that is gone. A result returned as it is, and a store
  the callee makes through a parameter of the forwarding function, stay with the caller, which reports them with
  the one message it had (`k12`, and the callee-made store of `k13`'s kind); the experiment gave these two
  messages.
- F2 (a generic function passes its type variable on and keeps the result), fixed as the experiment did, with the
  same exception: `_call_result` records `(CX, LOC)` when the result holds a local of the callee behind a type
  variable, unless the function returns the result as it is (`h11` keeps its one message).
- F3 (valid program rejected inside the forwarding function), fixed, not documented: in
  `_callable_param_effects` a local of a returned callee among the other arguments is no longer stored into the
  local the callable takes by `&mut`; the function gets `(KX(i), LOC)` instead, so `k19` is rejected at the call
  that passes the storing callable and `k19v` is accepted and runs 42.
- The table the review asked for (three kinds of caller-decided reference, own local or local of a returned
  callee, eight places): walked with probes; the cells and their results are in the handoff
  (`handoff-notes.md`). One more open cell came out of it, for every kind and for a plain reference as well:
  the value a `match` arm ends with may hold a reference to a local of the arm, and when that value is declared
  into a local or handed straight to a call no store is made, so nothing reported it
  (`val r: Optional<&Array<Int>> = match o { Some(n) => { val b = [n, 1, 2]; Optional::Some(&b) }, .. };`
  was accepted by a check-only run on the base and on the reviewed candidate, which built it; the binary
  aborted). Fixed here: `_leave_block`, the
  block rule, with its own message. A scrutinee that is not a place is now a temporary of the scope the match is
  in, not of each arm.
- Not fixed, filed as a child finding: the same gap for the value of an `unsafe` expression and of a `catch`
  arm when a call hands the reference back. Those two forms have the borrow checker's rule
  (`E_BORROW_OUTLIVES_BLOCK`), which sees a borrow written in the block; how the two rules should share them is
  an owner question, and the test file of that rule could not be run in full within this turn.
- One escape can now get two messages at one call (a forwarded result assigned by the forwarding function to a
  place reached through its own parameter): listed under "Not covered" in `doc/history.md`.

Refactor trigger scan, redone (`doc/refactor_triggers.md`, all entries): unchanged. "Consolidate borrow-checker
walkers" fires and the analysis is the deliverable; the block rule for `match` arms is part of it. "Promote DMIR
`_to_jsonable` discriminators" stands as put to the owner in the fourth correction. No other entry fires.

Child findings:

- `findings/finding-destructor-reads-later-declared-referent`: open.
- `findings/finding-package-summary-misses-consumer-implementations`: open.
- `findings/finding-unsafe-catch-block-value-holds-block-local-through-a-call`: open (filed in this turn).

### Verification (Job 01W, fifth correction)

One sequential chain on the final tree, 2 CPUs, `-n2`, normal lane; no compiler, test or stdlib file was edited
while it ran. `base` is a `git archive` export of `7354285e`, `prev` one of the reviewed candidate `3b2cd88a`, both
under `$TMPDIR` with this turn's driver test file copied in. Logs, junit files and the ledger are handoff
attachments.

- `sh tools/baton/verify.sh` (the declared gate), final tree: 90 collected, 90 passed, 0 failed.
- the 85 cases added in this round, final tree: 85 collected, 85 passed, 0 failed.
- the Job's two test files, every case of the earlier rounds, final tree: 201 collected, 201 passed, 0 failed.
- 15 existing files on the return, store and capture rules, final tree: 276 collected, 276 passed, 0 failed.
- `test_borrowcheck_lambda_bodies.py`, `test_fat_arc_interface_views.py`, `test_nested_boxed_callback_captures.py`, final tree: 57 collected, 57 passed, 0 failed.
- e2e by name: the 3 fixtures of this Job, 22 existing ones, 4 on `unsafe` / `catch` / `match` block values, final tree: 29 collected, 29 passed, 0 failed.
- the 34 added cases that expect a rejection (check-only, the forms left to the caller, the lambda, the package), reviewed candidate `3b2cd88a`: 34 collected, 6 passed, 28 failed.
- 18 more added cases: the 13 callable shapes and 2 block values by a full build, the 3 valid programs of F3, reviewed candidate `3b2cd88a`: 18 collected, 0 passed, 18 failed.
- `sh tools/baton/verify.sh`, base `7354285e`: 90 collected, 90 passed, 0 failed.
- the same 34 added cases that expect a rejection, base `7354285e`: 34 collected, 0 passed, 34 failed.
- `packages/test_package_v0_determinism.py`, `test_driftc_package_v0.py`, `test_unpack_cli.py`, `test_dep_version_prefilter.py`, final tree: 90 collected, 90 passed, 0 failed.
- Probes on the final tree (check-only): the reviewer's 29 probes and one per cell of the table of the fifth
  review; results in the handoff.
- No existing test was edited. Not run: the full suite, the whole e2e sweep, whole test directories, the
  sanitizer, memcheck and `DRIFT_DEBUG` lanes, `lang/tests/driver/test_block_value_ownership.py`,
  `test_trust_verify_package_cli.py`, the whole driver file on the base.


**2026-12-30, implementation Job 01W, sixth correction after review: awaiting review.** Candidate reviewed:
`e65fe81e`; verdict changes-requested for one defect (F1), with one item for the owner (D1). The owner's start
note of this turn (inbox sequence 12691) scopes the round: fix F1, decide D1 here by applying the block rule to
`catch` arms and `unsafe` expressions, correct the three sentences, keep the ruling on R3. The review is the
reviewer's attachment `review-findings.md`; it is answered in the handoff (`correction-answers.md`). What
changed: `lang/driftc/stage1/ref_origins.py`, 33 cases added to
`lang/tests/driver/test_ref_containing_escape.py`, the expected messages of one existing test, `doc/history.md`,
one child finding closed. Not changed: `driftc.py`, the package code, the stdlib.

- F1 (the block rule skipped every temporary), fixed. Reproduced first: `t01` and `t04` accepted by a check-only
  run, built and aborted (134) on the reviewed candidate. `_leave_block` no longer skips temporaries: each is
  judged by the scope `_temp` recorded, as the reviewer's experiment did. A temporary made in a `match` arm,
  also by the value of the arm, ends with the arm; one of the scrutinee or of the surrounding scope does not.
- D1 (the value of a `catch` arm and of an `unsafe` expression), fixed on the owner's decision. `_leave_block`
  is called for both forms. The reviewer's two-call experiment alone would have rejected valid programs once
  temporaries are judged: the value of these two forms keeps its temporaries alive in the scope around the block
  (`val g = unsafe { same(mkh("a")) };` is an existing valid test and runs). `_eval_block_value` evaluates the
  value so that `_temp` records that outer scope; a temporary made by a statement of the block
  (`unsafe { val r = first([42, 1, 2]); r }`) keeps the block's scope and is rejected (built and aborted on the
  reviewed candidate).
- One message per local: a local that a store inside the block was reported for, or the value of a block inside
  the block, is not reported again by the block rule (`_reported_referents`). A temporary that the compiler
  bound to a hidden local (`&make()`) is named "a temporary", not `'__tmp_borrow1'`.
- **Existing test changed, with the owner's approval (start note of this turn), and only this one:**
  `test_wrong_block_values_are_rejected` in `lang/tests/driver/test_block_value_ownership.py`. Changed: the value
  of `_OUTLIVES` (the substring that marks its eight programs of the borrow checker's block rule, was
  `[E_BORROW_OUTLIVES_BLOCK]`, now `a reference to`) and the expected message of those eight programs: seven
  expect `the value of this block holds a reference to .., which does not outlive the block`, one
  (`unsafe_ref_nested_block`) expects the store rule's
  `cannot store a reference to 'z' in 'r': 'z' does not live as long as 'r'`. The programs, the test function
  and every other case are unchanged; all eight programs stay rejected.
- **Found while doing so, and not known before:** that test already failed on the reviewed candidate
  `e65fe81e` without any change of this turn (measured: 65 collected, 64 passed, 1 failed; on the base 65
  passed). The store rule of this Job reports `r = &z;` of `unsafe_ref_nested_block` before the borrow checker
  runs, so the compile stopped there and the other seven programs got no message at all. No earlier turn ran
  this file, so the earlier handoffs' statement that no existing test was affected was not checked for it. The
  approved edit covers it: the one program whose message is the store rule's is the one named above.
- The three sentences (module text, `_leave_block` docstring, `doc/history.md`) are corrected; the "Not covered"
  entry on `unsafe` / `catch` is removed and one on two messages for an assigned block value is added.
- The ruling on R3 (sequence 12478) is untouched: `driftc.py` is not changed; `payload_version` is 2 in this
  tree and the merge takes 3 from main.

Refactor trigger scan, redone (`doc/refactor_triggers.md`, all entries): unchanged. "Consolidate borrow-checker
walkers" fires and the analysis is the deliverable; the block rule now also covers the two forms the borrow
checker's own block rule covered. No other entry fires.

Child findings:

- `findings/finding-destructor-reads-later-declared-referent`: open.
- `findings/finding-package-summary-misses-consumer-implementations`: open.
- `findings/finding-unsafe-catch-block-value-holds-block-local-through-a-call`: closed, fixed directly in this
  turn (see its `PROGRESS.md`).

### Verification (Job 01W, sixth correction)

One sequential chain on the final tree, 2 CPUs, `-n2`, normal lane; no compiler or test file was edited while
it ran. `base` is a `git archive` export of `7354285e`, `prev` one of the reviewed candidate `e65fe81e`, both under
`$TMPDIR`. Logs, junit files and the ledger are handoff attachments.

- `sh tools/baton/verify.sh` (the declared gate), final tree: 90 collected, 90 passed, 0 failed.
- the 33 cases added in this round, final tree: 33 collected, 33 passed, 0 failed.
- `test_block_value_ownership.py` (existing; one test's expected messages edited), final tree: 65 collected, 65 passed, 0 failed.
- the Job's two test files, every case of the earlier rounds, final tree: 286 collected, 286 passed, 0 failed.
- 52 e2e cases by name, the runner's 40 s limit per case, final tree: 52 collected, 51 passed, 1 failed.
  The failure is `om_catch_arm_int`, `FAIL (timeout after 40s)`: the runner's limit for compile, link and run of
  one case, on this 2-CPU container. The case passes alone (25 s) and in the second run of all 52 below.
- the 20 added cases that expect a rejection, reviewed candidate `e65fe81e`: 20 collected, 1 passed, 19 failed.
- `test_block_value_ownership.py`, its own unchanged file, reviewed candidate `e65fe81e`: 65 collected, 64 passed, 1 failed.
- `test_block_value_ownership.py`, its own unchanged file, base `7354285e`: 65 collected, 65 passed, 0 failed.
- the same 20 added cases that expect a rejection, base `7354285e`: 20 collected, 0 passed, 20 failed.
- `test_borrowcheck_lambda_bodies.py`, `test_fat_arc_interface_views.py`, `test_nested_boxed_callback_captures.py`, final tree: 57 collected, 57 passed, 0 failed.
- 15 existing files on the return, store and capture rules, final tree: 276 collected, 276 passed, 0 failed.
- `packages/test_package_v0_determinism.py`, `test_driftc_package_v0.py`, `test_unpack_cli.py`, `test_dep_version_prefilter.py`, final tree: 90 collected, 90 passed, 0 failed.
- the same 52 e2e cases again after the chain, 120 s limit per case, final tree: 52 collected, 52 passed, 0 failed.
- Probes on the final tree: the reviewer's `t01`, `t04`, `u02` rejected; `t02` and 14 more valid programs run 42;
  the programs now rejected abort with 134 when built by the reviewed candidate; results in the handoff.
- One existing test edited with the owner's approval (above). Not run: the full suite, the whole e2e sweep,
  whole test directories, the sanitizer, memcheck and `DRIFT_DEBUG` lanes, `test_trust_verify_package_cli.py`.


**2026-12-30, implementation Job 01W, seventh correction after review (the final correction round): awaiting
review.** Candidate reviewed: `48aaccb4`; verdict changes-requested for one defect (F1). The owner's start note
of this turn (inbox sequence 13420) scopes the round to F1 of the review, the copilot's findings M1, L1, L2,
L3, and the handling of H1 (not fixed here; research Job 07Y decides). The review is the reviewer's attachment
`review-findings.md`; every item is answered in the handoff (`correction-answers.md`). What changed:
`lang/driftc/stage1/ref_origins.py`, `lang/driftc/driftc.py` (two call sites and the refusal message),
`lang/driftc/packages/provisional_dmir_v0.py` (one parameter), tests (below), `doc/history.md`, child findings.
Not changed: the stdlib, the borrow checker, the versions.

- F1 (the binder of an expression-form `catch` arm was not a local of the arm), fixed. Reproduced first on
  `48aaccb4` (the reviewer's `z14`: accepted, built, exit 0 after reading the freed error). `HTryExprArm` has
  the binder's name and no binding id, so nothing declared the binder, and a binding that is not declared is
  taken for a variable of an enclosing function. `_FnPass.__init__` now finds the binding of each binder
  (`_find_try_arm_binder`) and adds it to `declared`; the `HTryExpr` case declares it in the scope of the arm.
  A lambda body has a pass of its own and gets the same. The block rule and the store rule then see it:
  `z14`, `z15`, `z17` are rejected by the block rule, `z20` and `z18` by the store rule, `z19` by both (the
  two-message case already listed under "Not covered"), `z21` by the block rule and the return rule.
  `z14v` (`catch e { show(e) }`) and `catch Failed(e) { e.note }` stay valid and run.
- Owner ruling of the start note: `catch Failed(e) { sames(e.note) }` is rejected. It is, by the block rule,
  and it is pinned (`field_of_a_typed_binder_handed_back_by_a_call`); one line in the history section.
- Side effect, stated for the reviewer: a direct borrow of the binder (`catch e { Optional::Some(&e) }`, the
  reviewer's `z16` and `z02`) is now rejected by the block rule first, as the other direct borrows have been
  since the sixth turn; before this turn it was the one shape that still reached the borrow checker's rule
  through the driver.
- L2: the borrow checker's `E_BORROW_OUTLIVES_BLOCK` rule is untouched. New test
  `lang/tests/driver/test_borrow_block_value_rule.py` runs the driver in process with the origin analysis
  replaced by one that reports nothing, and pins the borrow checker's own message for the binder of a `catch`
  arm, a local of a `catch` arm and of an `unsafe` expression, plus a valid program (the value of a `match`
  arm is not covered by that rule; the origin analysis alone judges it). No
  existing test is edited for it. The earlier 0.41 paragraph of the section "The value of an `unsafe` block
  or a `catch` arm is part of the block" in `doc/history.md` is corrected in place (owner's approval in the
  start note): it named `E_BORROW_OUTLIVES_BLOCK` as the error a user gets and said
  `unsafe { val a = mk("a"); same(a) }` compiles and dangles.
- L1: made true instead of narrowed. `UNK` reaching `_store`, `_retain` or `_leave_block` is an error
  (`MSG_STORE_UNTRACED`, `MSG_RETAIN_UNTRACED`, `MSG_BLOCK_UNTRACED`); an `HAssign` whose target `_place`
  cannot resolve is an error when the value holds anything (`MSG_STORE_NO_PLACE`); a local without a recorded
  scope is an error at the store or the block value that needs it (`MSG_SCOPE_UNKNOWN`), and `_outlives`
  answers False for it. As for the return rule, these are diagnostics, and they are not reported on a program
  that already has type errors. No program is known that reaches them (three attempts through a field of a
  call result are traced and rejected by the ordinary rules), so
  `lang/tests/driver/test_ref_origins_fail_closed.py` forces each state by replacing one method of the pass,
  and shows first that the same programs are valid when nothing is forced.
- M1: `HFnPtrConst` without a function id evaluates to `UKF` (one line, pinned by a unit test in the same
  file). That alone does not change the answer for the copilot's channel program: a check-only run still
  accepts it (measured), a build from source rejects it (measured, on `48aaccb4` too). The rejection by the
  source build comes from summaries of instances, as the copilot inferred; a rejection in all three modes
  needs the analysis to know that the sender and the halves reach one storage, which is H1. Listed under
  "Not covered" with the program; no three-mode test is added, because it would pin the disagreement.
- L3: `encode_module_payload_v0` requires `origin_summaries`. `_summary_from_obj` no longer documents a
  fallback, and an entry it cannot decode raises in `RefOriginAnalysis.__init__` (the driver refuses such a
  package before that). A call of a generic function of a package that the list has no entry for is an error
  at the call (`MSG_PACKAGE_NO_SUMMARY`); the driver passes the package's generic functions
  (`external_template_keys_by_fn_id`) as `package_functions`. The refusal message guards `pkg.manifest` with
  `isinstance(dict)` and prints `<unknown>` for a missing id, as the neighbouring loader code does.
  For the merge onto main (not possible in this tree, which has no `payload_refusal` and has
  `payload_version` 2): give the refusal the shape of main's `payload_refusal` message and take
  `payload_version` 3 from main (ruling 12478).
  - Own test changed (added by this Job in an earlier turn): `test_entry_that_is_not_well_formed_is_not_taken`
    in `lang/tests/stage1/test_ref_origins_package_summaries.py` is now
    `test_entry_that_is_not_well_formed_is_an_error` and expects the `ValueError`; it pinned the silent
    fallback that L3 removes. Same 15 entries.
- H1 (shared ownership), not fixed here on the owner's decision. Listed under "Not covered" with two programs
  that this tree accepts (check-only; the channel one also built: it runs and reads the local after its scope
  ended): the channel halves, and an `Arc` clone that a callee made and handed out through a struct
  (`pair()` / `take_spare`). The copilot's own repros `h06` / `h07` were not delivered to this turn; four
  simpler `Arc` shapes (`val b = dup(a)`, a generic `dup`, a method that returns `self.a.clone()`, a callee
  that clones and stores) are all rejected by the store rule, which the entry says. The sentence that listed
  "a container method" among the checked stores is replaced by what is true (a store into the receiver is
  seen as a store through that parameter; shared storage is not).
- `z04` of the review (non-blocking): added to the open child finding
  `findings/finding-destructor-reads-later-declared-referent`.
- Found and not fixed (new child finding
  `findings/finding-nested-catch-arms-with-one-binder-name-misread-the-outer-binder`, LANGUAGE_BUG, base
  behaves the same): `try f() catch e { .. try g() catch e { .. } .. e .. }` is accepted, correctly, and the
  built program misreads the outer `e` after the inner arm. The valid companion of this turn uses two binder
  names.

Refactor trigger scan, redone (`doc/refactor_triggers.md`, all entries): unchanged. "Consolidate borrow-checker
walkers" fires and the analysis is the deliverable; no other entry fires. The new child finding has its own
scan as step 2 of its plan.

Child findings:

- `findings/finding-destructor-reads-later-declared-referent`: open (the `z04` shape added).
- `findings/finding-package-summary-misses-consumer-implementations`: open.
- `findings/finding-unsafe-catch-block-value-holds-block-local-through-a-call`: closed; its closing entry is
  corrected in this turn (the binder case was not closed by the sixth turn, and is now).
- `findings/finding-nested-catch-arms-with-one-binder-name-misread-the-outer-binder`: open, filed in this turn.


### Verification (Job 01W, seventh correction)

One sequential chain on the final tree, 2 CPUs, `-n2`, normal lane; no compiler or test file was edited while
it ran. `base` is a `git archive` export of `7354285e`, `prev` one of the reviewed candidate `48aaccb4`, both under
`$TMPDIR`. Logs, junit files and the ledger are handoff attachments.

- `sh tools/baton/verify.sh` (the declared gate), final tree: 90 collected, 90 passed, 0 failed.
- the 22 cases added to `test_ref_containing_escape.py` in this round, final tree: 22 collected, 22 passed, 0 failed.
- `test_ref_origins_fail_closed.py` (new), `test_borrow_block_value_rule.py` (new), `stage1/test_ref_origins_package_summaries.py` (one own test changed), final tree: 52 collected, 52 passed, 0 failed.
- `test_block_value_ownership.py` (existing, not edited in this round), final tree: 65 collected, 65 passed, 0 failed.
- the 21 e2e fixtures with a binder in an expression-form `catch`, by name, 120 s per case, final tree: 21 collected, 21 passed, 0 failed.
- the other 48 e2e cases of the earlier rounds, by name, 120 s per case, final tree: 48 collected, 48 passed, 0 failed.
- the 17 added cases that expect a rejection (final tree's test file), reviewed candidate `48aaccb4`: 17 collected, 0 passed, 17 failed.
- the two new test files (final tree's files), reviewed candidate `48aaccb4`: 19 collected, 11 passed, 8 failed.
- the 16 added binder cases that expect a rejection (final tree's test file), base `7354285e`: 16 collected, 0 passed, 16 failed.
- `test_ref_containing_escape.py`, every case of the earlier rounds, final tree: 286 collected, 286 passed, 0 failed.
- `packages/test_package_v0_determinism.py`, `test_driftc_package_v0.py`, `test_unpack_cli.py`, `test_dep_version_prefilter.py`, final tree: 90 collected, 90 passed, 0 failed.
- 15 existing files on the return, store and capture rules, final tree: 276 collected, 276 passed, 0 failed.
- `test_borrowcheck_lambda_bodies.py`, `test_fat_arc_interface_views.py`, `test_nested_boxed_callback_captures.py`, final tree: 57 collected, 57 passed, 0 failed.
- Probes on the final tree after the chain (check-only, and builds of the key ones): the reviewer's `z14`,
  `z15`, `z17`, `z18`, `z19`, `z20`, `z21`, `z01`, `z02`, `z16` rejected, `z14v` built and run; `z04` still
  accepted (child finding); the channel program of M1 accepted by a check-only run and rejected by a build from
  source; the two H1 programs accepted and run; results in the handoff.
- Own test of an earlier round changed (L3, above). No existing test of another owner edited.
- Not run: the full suite, the whole e2e sweep, whole test directories, the sanitizer, memcheck and
  `DRIFT_DEBUG` lanes, `test_trust_verify_package_cli.py`, a build against the deployed stdlib package beyond
  `test_stdlib_loaded_as_a_package_gives_the_same_answers`.
