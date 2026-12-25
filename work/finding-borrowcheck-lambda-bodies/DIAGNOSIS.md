# Diagnosis: the borrow checker never checks lambda bodies

Source commit `9f5ba89a242d4b0a9bc8868929fd5c590dbd54a6` (0.40.0, ABI 23). Line numbers are from that commit.
Labels: **Observed** (I ran it), **Confirmed** (read in the code), **Inferred**, **Proposed**, **Open**.

## Summary

- All three cases in `FINDING.md` still reproduce. Of these, a1 also reproduces when the stdlib is loaded as a package,
  as a deployed toolchain does; so does the smaller repro below. I did not run a2 or a3 that way.
- Every kind of lambda is affected: boxed, immediate, nested, `Fn`-bounded, throwing, spawned, and captureless lambdas
  stored as function pointers. The last kind goes through a second worklist that `FINDING.md` does not mention.
- Cause: each lambda body is re-typed as its own function during lowering, after both borrow-check loops have run, and
  nothing checks it.
- Running `BorrowChecker` on those re-typed bodies finds every bad body in section 4, except the two that are wrong only
  because they are called twice, and bodies in generic functions that nobody instantiates. A prototype rejected no
  in-tree lambda body I compiled.
- Three things must come with it: captures must be initialised on entry (otherwise valid code is rejected), a by-value
  `match` must capture by move (today it captures by borrow and the value is destroyed twice), and the build path that
  loads packages must pass `semantic_world`.
- Two holes stay open for a decision: a body that moves its capture can be called twice, and bad lambda bodies in
  uninstantiated generic functions are not reported.
- Separate, more serious defect met on the way: **an immediate lambda that only borrows a value with a destructor
  destroys it, and the owner destroys it again** (section 8, A1). The program is valid.

## 1. Reproduction

Everything needed is in this file; the programs are in the appendix. Run from the repository root with `TMPDIR` set.

```sh
D=$PWD/work/finding-borrowcheck-lambda-bodies/DIAGNOSIS.md; W=$TMPDIR/lambda-bodies; ROOT=${ROOT:-$PWD}
mkdir -p "$W" "$TMPDIR/drift-tmp"; export DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"; PY=/opt/drift-venv/bin/python3
# Copy a program out of the appendix: program minimal.drift
program() { awk -v h="### $1" '$0==h{f=1;next} f&&/^```/{if(o)exit;o=1;next} o' "$D" > "$W/$1"; }
# Compile, then run cases 1..N; case n is selected by passing n-1 arguments: try file.drift N
try() { ( f=$(realpath "$1"); b="$W/$(basename "$f" .drift)"; rm -f "$b"; cd "$ROOT" || exit
  PYTHONPATH=. "$PY" -m lang.driftc.driftc --dev --stdlib-root stdlib "$f" --entry main::main -o "$b"; echo "compile rc=$?"
  last=${2:-1}; i=1; set --; [ -x "$b" ] && while [ $i -le "$last" ]; do "$b" "$@"; echo "case $i: rc=$?"; i=$((i+1)); set -- "$@" x; done ) }

for f in work/finding-open-bug-recheck/repros/1-boxed-callback-captures/a*.drift; do try "$f"; done
for x in "minimal 1" "variants 22" "accepted 19" "adjacent 6" "match_capture_more 3" "captured_ref_liveness 2"; do
  set -- $x; program $1.drift; try "$W/$1.drift" $2; done
for x in match_moves_capture match_then_owner_use fn_pointer share_moved_twice captured_ref_only_use generic_boxed_only \
  generic_named_only generic_called_from_lambda nested_nonretaining explicit_mut_capture_assign \
  explicit_mut_capture_deref explicit_ref_move generic_two_instances \
  capture_array_len match_tail_unannotated; do program $x.drift; try "$W/$x.drift"; done
```

`ROOT` selects another tree, for example an export of the source commit with a patch applied.

Observed on the source commit:

| Case | Result |
|---|---|
| `a1_use_after_move_in_body` | compile rc=0; `destroy`, then `[drift:contract] String tombstone observed (byte access)`, rc=134 |
| `a1_control_named_fn` | rejected 15:2 `cannot borrow from moved or uninitialized 'd'` [E-AUTO-8d6b7cfb] |
| `a2_write_while_borrowed_in_body` | compile rc=0; run rc=1 (42 if the element were alive): reads freed memory |
| `a2_control_named_fn` | rejected 7:2 `cannot write to 'xs' while it is borrowed` [E-AUTO-b65981bd] |
| `a3_use_after_move_immediate_lambda` | compile rc=0; run rc=50 |
| `minimal` (new, smallest) | compile rc=0; run rc=50 |

The smallest repro, `minimal.drift`:

```drift
module main;
struct H { pub n: Int }
pub fn main() nothrow -> Int { return (| | nothrow => { val a = H(n = 5); val b = move a; return b.n * 10 + a.n; })(); }
```

With the stdlib as a signed package:

```sh
program run_pkg.py; ROOT=$ROOT $PY "$W/run_pkg.py" "$W/minimal.drift"
```

Observed: `minimal` compiles and runs 50; a1 compiles, prints `destroy`, then aborts on the same tombstone check.

## 2. Code paths (Confirmed)

**The checker skips the body.** `lang/driftc/borrow_checker_pass.py`:

- `_visit_expr`, 2241-2243: for `HLambda` it applies the capture moves and returns.
- `_visit_expr`, 2284-2295: for an immediate call it applies capture moves and loans and visits the arguments, not
  the body.
- `check_block`, 2928-2931: only `PlaceKind.PARAM` places (and `self`) start as `VALID`.

**The loops see source functions only.**

| Loop in `lang/driftc/driftc.py` | Runs over | When |
|---|---|---|
| 13285-13297 (`borrow_check_cli`) | `typed_fns`: source functions, generic templates included | before lowering, always |
| 5974-5984 (`borrow_check`) | `typed_fns_by_id`: the same plus instantiations | before lowering, only with `run_borrow_check=True`, which only `compile_to_llvm_ir_for_tests` passes (8988) |

**Lambda bodies become functions later.** During MIR lowering, inside `compile_stubbed_funcs`:

| Worklist | Lambdas | Re-typed at | Checks after re-typing |
|---|---|---|---|
| `_drain_hidden_lambda_specs`, 6500-7635 | capturing, boxed, immediate, nested (`HiddenLambdaSpec`, created at `hir_to_mir.py` 5639 and 5905) | 7284 | 7386: `validate_lambdas_non_retaining`, and only if the body contains another lambda |
| captureless drain, 7846-8075 | captureless, stored as a fn pointer (`LambdaFnSpec`, created at `type_checker.py` 8439 and 8469) | 7924 | none |

The result is stored in `typed_fns_by_id` (7315 and 7956), but neither borrow-check loop runs again.

**Captures already have a place kind.** 7241-7244 gives each capture root its own binding id, the owner's type and
mutability, and `PlaceKind.CAPTURE`. `BorrowChecker` has no rule for that kind.

**The main build path hides escape levels.** `compile_stubbed_funcs` is called at 14132 (builds that load packages)
without `semantic_world`; the `--emit-package` call at 13368 passes it. With a world, the escape levels are written
only to the world (`non_retaining_analysis.py` 479-484, `_apply_stdlib_escape_annotations` 2871-2874), so at 14132
every parameter looks unannotated and counts as `THREAD`.

## 3. Root cause

**Confirmed.** Borrow checking is a per-function pass that treats a lambda as opaque, on the assumption that its body
is checked as a function of its own. That second check was never added when bodies moved to the lowering worklists.
Type checking and the capture-escape check are repeated there; borrow checking is not.

**Observed.** Adding the call at both worklists reports the bad bodies of section 4 at the right line, with the same
codes as named functions. So the re-typed bodies carry everything the checker needs.

**A second, smaller cause** (rows 21 and 23). Confirmed: `capture_discovery.py` 491-498 has no kind for a by-value
`match`, so the scrutinee counts as a read and an immediate lambda captures it by `&`. But the `match` consumes it
(spec §10.4 "`match` is used to consume a variant", §11.5 "moves the bound value by default"), and §22.2.1 says a
consuming use captures by move. Observed: one `D`, two `destroy`; with a move capture, one. Defect A1 (section 8) also
drops borrowed captures, but fixing A1 alone would not help here: the arm would still destroy the payload (Inferred).

**Not the cause** (Observed): a generic *named* function instantiated only from a lambda is checked, because its
template is checked by the CLI loop (`generic_called_from_lambda`).

## 4. Affected variants

Rows 1-20 and 22 are cases of `variants.drift`; rows 21 and 23 are `match_moves_capture` and `match_then_owner_use`.
"Patched" is the prototype of section 6 applied to an export of the source commit. In rows 1, 2, 14, 17, 18, 20, 21 and
23 one `D` is constructed and `destroy` runs twice.

| Case | Shape | Today | Patched |
|---|---|---|---|
| 1 | boxed, `captures(move d)`, `move d` twice | rc=10, 2 destroys | rejected |
| 2 | boxed, `move d` once, called **twice** | rc=10, 2 destroys | **still accepted** (Open 1) |
| 3 | control: once, called once | rc=1, 1 destroy | accepted, correct |
| 4 | boxed in boxed | rc=10 (reads a moved value) | rejected |
| 5 | immediate in boxed | rc=10 | rejected |
| 6 | lambda parameter | rc=10 | rejected |
| 7 | captureless, stored as `Fn(Int) nothrow -> Int` | rc=10 | rejected (see note) |
| 8 | passed to `F is core.Fn1<..>` | rc=13 | rejected |
| 9 | `callback_throw0` | rc=10 | rejected |
| 10 | `conc.spawn` | rc=10 | rejected |
| 11 | two live `&mut` of one local | rc=2 | rejected |
| 12 | by-value `match o` twice | rc=38 (second match sees `None`) | rejected |
| 13 | moved on one branch, then used | rc=10 | rejected |
| 14 | expression body | rc=10, 2 destroys | rejected |
| 15 | captured array overwritten while borrowed | rc=42, wrongly accepted | rejected |
| 16 | lambda in an instantiated generic function | rc=10 | rejected |
| 17 | `move` in a loop | rc=10, 2 destroys | rejected |
| 18 | two nested lambdas `captures(move d)` | rc=10, 2 destroys | rejected |
| 19 | lambda in a method | rc=10 | rejected |
| 20 | immediate, `captures(move d)`, moved twice | rc=10, 2 destroys | rejected |
| 21 | immediate, implicit capture, by-value `match o`; **valid** | rc=3, 2 destroys | accepted, rc=3, **1 destroy** |
| 22 | boxed, by-value `match o`, called **twice** | rc=39 (second call sees `None`) | **still accepted** (Open 1) |
| 23 | as 21, and the owner uses `o` afterwards | rc=33, 2 destroys | rejected 14:8 `use after move of 'o'` |

Other programs:

| Row | Program | Shape | Today | Patched |
|---|---|---|---|---|
| S | `share_moved_twice` | `captures(share d)`, `move d` twice | **compiler crash**: `RuntimeError: SSA: load before store for local 'd'` (`stage4/ssa.py` 163) | rejected 11:102 `use after move of 'd'` |
| P | `fn_pointer` | row 7 alone | rc=50 | rejected |
| L | `captured_ref_liveness` 1, 2 | `val r = &xs[0]; val t = *r; xs = [7];` then a lambda with `captures(copy r)` reads `*r` | both read freed memory (rc=42; the second varies) | rejected |
| C | `captured_ref_only_use` | control for L: the capture is the only use | rejected | rejected |
| G | `generic_boxed_only` | a bad lambda body in a generic function nobody instantiates, alone in the program | accepted, rc=0 | **still accepted**, rc=0 (Open 2) |
| G control | `generic_named_only` | the same body in a named generic function nobody instantiates | rejected | rejected |
| M | `match_capture_more` 1-3 | valid: borrow then `match` in one body; row 21 in an instantiated generic; a Copy scrutinee | rc=33, 3, 44; **2, 2**, 0 destroys | rc=33, 3, 44; 1, 1, 0 destroys: correct |

- Note on row 7: hidden-lambda errors return before the captureless worklist starts, so a program with both kinds
  shows the function-pointer errors only once the others are fixed.
- Row L is in the *enclosing* function: `_collect_ref_uses_in_expr` (2100) and `_ref_binding_ids_in_expr` (1546) have
  no `HLambda` case, so a borrow looks dead when only a lambda still needs it.
- Row G, Confirmed: lowering skips every function with type parameters (`driftc.py` 6313-6322), so its lambdas never
  reach a worklist.
- An explicit `captures(&d)` with `move d` in the body is already rejected by the type checker (`explicit_ref_move`:
  `cannot move from a reference type`).

## 5. Refactor triggers

I read the whole registry. No entry fires for this fix; the implementation Job should record the ruling again.

| Entry | Ruling | Why |
|---|---|---|
| Consolidate borrow-checker walkers | does not fire | Its third trigger is a new *escape rule*, for example escape through a closure capture. This fix runs the existing checker on more bodies: no new walker, no new escape rule. Row L adds one case to one existing walker, and the entry itself says to leave capture analysis and `_build_regions` out |
| Carry implicit-move classification structurally | does not fire; the closest call | Its sharpened condition (b) is another capture-slot mis-route at a consume site. Rows 21 and 23 are close: a by-value `match` consumes a value captured by borrow. But the wrong decision is the capture *kind*, made in `capture_discovery.py` before lowering. The registered rewrite runs after borrow checking, so it would not change the kind. By-value `match` is the one implicit consume the language keeps on purpose (registry 461-474); this fix makes capture inference agree with it and adds no new one |
| Creation-site lifetime registration | does not fire | It covers `move`/`share` captures and catch binders. Defect A1 below is about *borrowed* captures; the Job that takes A1 must rule on this entry and the next one |
| String ownership-authoring conformance matrix | does not fire | No cleanup or lowering change here |

If the implementation adds another tree walker for captures instead of using the checker as it is, the first entry
fires.

## 6. Proposed patch shape

I ran this shape as a prototype on an export of the source commit; the patch text is attached to the proposal as
evidence, not as a finished change. Nothing below depends on it.

1. **One helper in `compile_stubbed_funcs`**, `_borrow_check_lambda_body(typed_fn, captures)`. It builds the checker
   from the re-typed function, appends diagnostics to `type_diags`, and tells the caller to skip lowering on error.
   Call it from both worklists: after the nested `validate_lambdas_non_retaining` block (ends at 7403), and after
   `_typevar_callinfo_diags` in the captureless drain (7959). Checking exactly the body that is lowered satisfies
   Rule 1 of the Checker/Lowering contract, and stopping before lowering removes the crash in row S (Observed).
2. **`check_block` starts `CAPTURE` roots as `VALID`.** Observed without it: 15 false errors in `accepted`,
   such as `use of uninitialized 'p'`.
3. **A by-value `match` captures by move** (rows 21, 23). In `discover_captures`, record a bare variable that is a
   `match` scrutinee, and make its capture `MOVE` when its type is neither a reference nor `Copy`. Discovery has no
   types, so the caller passes a test, like the existing `is_copy_projected_field`. *Every* caller that has types must
   pass it, because the first one to set `lam.captures` wins: `type_checker.py` 7882, `lambda_validate.py` 371,
   `borrow_checker_pass.py` 676 and `non_retaining_analysis.py` 239. Observed: without the last one, row 21 inside an
   instantiated generic function still captured by borrow. The enclosing function then rejects row 23 with no new rule.
   As a backstop, consuming a root captured by `&`/`&mut` in a lambda body is an error; the capture kinds are in
   `lam.captures` with the ids already remapped. With the capture kind right, no program I have reaches it.
4. **Pass `semantic_world` at 14132.** This also fixes a wrong rejection that exists today: `nested_nonretaining`
   runs 22 with the stdlib as source, but is rejected with `E_ESCAPE_REF_CAPTURE` when the stdlib is a package
   (Observed with `run_pkg.py`; accepted and runs 22 with the patch). Without it the new check would add
   `E_ESCAPE_THREAD` errors of the same kind (Inferred).
5. **Row L:** keep the loan of a reference captured by any lambda for its whole scope. Do *not* simply count the
   capture as a use. I tried that first: it made the control C compile, which is a new use after free, because the
   loan then ended where the callback was built.

Files: `driftc.py`, `borrow_checker_pass.py`, `type_checker.py`, `stage1/capture_discovery.py`,
`stage1/lambda_validate.py` and `stage1/non_retaining_analysis.py` under `lang/driftc/`; tests; `doc/history.md`.
Item 3 and row L may be separate commits, but they belong to the same promise.

**Must not change:** stdlib sources (none needs migration), the capture-escape rules, MIR lowering, ABI (23), the spec.
0.40.0 is the unreleased soundness batch, so extend its history entry, as `JOB.md` says.

**Alternative tried: check bodies inside the enclosing function**, before lowering. It found the same errors as the
prototype except row 7, and it also reports row G. I do not recommend it now. `normalize_hir` does not rewrite lambda
bodies in place, so the checker sees raw forms: it wrongly rejected `accepted` case 13 (`*r = 6; val q = &mut x;`).
It also misses captureless lambdas, which are no longer in the tree. It fits better after normalisation covers lambda
bodies.

**Risks and interactions**

- A generic function instantiated N times reports its lambda errors N times (Observed: `generic_two_instances`).
  Deduplicate by code, span and message. By-value `match` also reports twice, as in named functions.
- Errors from a dependency's generic code would appear in the consumer's build (Inferred). The stdlib is clean
  (section 7).
- Item 3 rejects an owner that is used after an immediate lambda matched it by value (row 23). That code destroys the
  value twice today.
- `finding-array-mutator-element-borrow`: independent; its new `&mut` loans will reach lambda bodies only with this
  fix. Whichever lands second should rerun the corpus check.
- `finding-ref-containing-type-escape`: shares `_is_ref_binding_id` and `lambda_validate.py`. Row C, a callback that
  holds a reference while the owner changes, is rejected only by a conservative default. That Job owns the full rule.
- `finding-copy-by-declaration` (0.42) makes more types move-only, so more bodies will need `move`. Land this first.
- Adjacent defect A1 breaks valid tests of borrowed captures with destructors. See section 7.

**Open, for the owner or reviewer**

1. Rows 2 and 22: a boxed body that moves out of its own capture may be called again; the second call gets an emptied
   value and runs its destructor. Spec §22.4 says such closures implement only `FnOnceN`, so `core.callbackN` should
   refuse them. But in-tree code relies on the shape for callbacks that run once
   (`examples/sync_mpsc_queue/main.drift:24`). I propose keeping it out of this Job and filing it separately.
2. Row G: check lambda bodies in uninstantiated generic functions now, or after normalisation covers them? Until then a
   library could ship a bad generic body and its consumer would get the error (Inferred).

## 7. Regression plan and corpus estimate

**Driver tests**, new `lang/tests/driver/test_borrowcheck_lambda_bodies.py`. "Fails today" means on the source commit.

- Negative, asserting code and line; each fails today: a1, a2 and a3; rows 1, 4-20 and 23; `share_moved_twice` (a
  diagnostic, not a crash); `fn_pointer` alone; `captured_ref_liveness` 1 and 2. Group several bodies in one source
  file: a compile costs about 20 s of CPU. Keep row 23 and `captured_ref_liveness` apart from the others, because an
  error in the enclosing function ends the build before lambda bodies are checked.
- Positive, compile and run, fails today: row 21 returns 3 and destroys its one `D` exactly once; `match_capture_more`
  returns 33, 3 and 44 and destroys 1, 1 and 0.
- Not to be pinned while Open 1 and 2 are open: rows 2, 22 and G.
- Control, passes today: `captured_ref_only_use` stays rejected.
- Controls, pass today: `accepted.drift`, 19 cases, compile and run. Exit codes, identical with the prototype:
  3, 32, 50, 12, 13, 16, 33, 4, 41, 2, 22, 7, 7, 8, 6, 4, 7, 8, 3.
- Package path, with `pkg_test_helpers._build_signed_stdlib`; both fail today: `minimal` rejected,
  `nested_nonretaining` runs 22.
- Unit tests in `lang/tests/borrow_checker/`: a `CAPTURE` root starts valid; a borrowed root cannot be moved;
  a by-value `match` captures by move, and by borrow when the scrutinee is `Copy` or a reference.
- Until A1 is fixed, do not use a value with a destructor (or an array changed through `&mut`) as a *borrowed* capture
  of an immediate lambda in a run test. It crashes for another reason.

**Existing tests to run** in `lang/tests/driver/`, next to the gate: `test_nested_boxed_callback_captures.py`,
`test_nested_callback_move_invariant_regression.py`, `test_boxed_callback_projected_move_capture_rejected.py`,
`test_callback_arg_nonretaining_param.py`, `test_hidden_lambda_arm_binder_collision.py`,
`test_vt_capture_implicit_move_atexit_uaf.py`, `test_share_capture_diagnostics.py`, `test_pkg_generic_wrapper_lambda.py`,
`test_uninvoked_stored_lambda.py`; plus `lang/tests/borrow_checker/`.

**Sanitizer runs for the owner** (positives only, since negatives must not compile). Put the positive programs in a
new `lang/tests/memcheck/test_lambda_body_moves.py` as well:

```sh
PYTHONPATH=. .venv/bin/python3 -m pytest -v lang/tests/memcheck/test_lambda_body_moves.py lang/tests/memcheck/test_spawn_cb_move_capture_zero_back.py
DRIFT_ASAN=1 PYTHONPATH=. .venv/bin/python3 -m pytest -v lang/tests/driver/test_borrowcheck_lambda_bodies.py
```

**In-tree code the change will reject: I expect none.**

| Corpus | Lambdas | Evidence |
|---|---|---|
| stdlib | 6 | Observed: all 6 bodies checked by the prototype, no diagnostic |
| `examples/` | 11 in 6 files | Observed: all 6 programs compiled up to the end of lowering, no diagnostic |
| `lang/tests/**/*.drift` | 253 in 176 files | Observed for the 45 e2e programs whose bodies move, borrow, match or nest: no diagnostic. Inferred for the rest, which are simpler |
| `tools/**/*.drift` | 3 | Inferred from the text scan |
| sources inside `lang/tests/**/*.py` | 566 in 109 files | Not compiled, except 2 programs that reach the stdlib text lambdas. Inferred from a text scan |

The text scan covered every lambda above. It looked for a name used after `move name`, and for an owner written, moved
or mutated after `val r = &owner`. It found 8 hits, all of them a nested `captures(move x)` whose later `x` is the
nested lambda's own. It cannot see conflicts between method-receiver borrows, so the implementation should still
compile the full e2e corpus once; the owner runs that. Downstream repositories are not visible from here: build each
one with the patched compiler and list the errors.

## 8. Separate defects found while probing

Not caused by this finding and not fixed by the prototype. Each needs its own finding; I filed none, because the brief
limits this Job to `DIAGNOSIS.md` and `PROGRESS.md`.

| | Defect | Evidence |
|---|---|---|
| A1 | **Valid program, double destroy.** An immediate lambda drops values it captured by `&` or `&mut` | Observed: `adjacent` case 1, one `D`, two `destroy`; case 2 (`xs = [7]`) and case 3 (`grow(xs)`) abort with `free(): double free`. Confirmed: `_emit_lambda_capture_prologue` (`hir_to_mir.py` 6061-6062) registers a drop for every capture that is not `MOVE` or `SHARE`, so for borrowed ones too |
| A2 | An explicit `captures(&mut xs)` with `xs = [7]` produces LLVM IR that clang rejects. `*xs = [7]`, the form §22.2.2 implies (`x: &mut T`), fails with `deref requires a reference value` | Observed: `explicit_mut_capture_assign`, `explicit_mut_capture_deref`. Inferred cause: the body is re-typed with `xs: T` (`driftc.py` 7241), while the first pass uses `&mut T` (`type_checker.py` 7966) |
| A3 | In **named functions** too, a move inside a `try` expression, an f-string hole or a map literal is not seen, so use after move compiles | Observed: `adjacent` cases 4-6. Confirmed: `_visit_expr` has no case for `HTryExpr`, `HFString` or `HMapLiteral`; also none for `HUnsafeExpr`, `HExceptionInit` or `HCast`, and `_transfer_block` has none for `HUnsafeBlock`. Lambda bodies inherit this gap after the fix |
| A4 | Two internal errors on valid lambdas: reading `p.xs.len` through an implicit capture (`field place base is not a struct`), and an unannotated immediate lambda ending in a `match` whose arms return (`Void function must not have a return value`) | Observed: `capture_array_len`, `match_tail_unannotated`; adding `-> Int` avoids the second |

A1 is the most serious item in this document: no unusual code is needed, only a borrowed capture of a value with a
destructor.

## Appendix: programs

The heading is the file name that `program` in section 1 extracts.

### minimal.drift

Section 1.

```drift
module main;
struct H { pub n: Int }
pub fn main() nothrow -> Int { return (| | nothrow => { val a = H(n = 5); val b = move a; return b.n * 10 + a.n; })(); }
```

### variants.drift

Rows 1-20 and 22.

```drift
module main;

// Rows 1-20 and 22 of the table. Every case must be rejected, except 3 (valid) and 2 and 22 (Open 1).
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn apg<F>(f: F) nothrow -> Int require F is core.Fn1<Int, Int> { return f.call(1); }
fn two(a: &mut Int, b: &mut Int) nothrow -> Int { *a = 1; *b = 2; return *a; }
fn mko() nothrow -> Optional<D> { return Optional::Some(mk(3)); }
fn yes(n: Int) nothrow -> Bool { return n > 0; }
fn both(a: Int, b: D) nothrow -> Int { return a * 10 + b.n; }
fn g<T>(t: T) nothrow -> Int { val cb = core.callback0(| | nothrow => { val d = mk(1); val a = eat(move d); return a * 10 + d.n; }); return cb.call(); }
struct S { n: Int }
implement S { pub fn go(self: &S) nothrow -> Int { val cb = core.callback0(| | nothrow => { val d = mk(1); val a = eat(move d); return a * 10 + d.n; }); return cb.call(); } }

// 1. a captured value moved twice in the body.
fn case1() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { val a = eat(move d); val b = eat(move d); return a * 10 + b; }); return cb.call(); }
// 2. moved once, but the callback is called twice.
fn case2() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); return cb.call() * 10 + cb.call(); }
// 3. control: moved once, called once (valid).
fn case3() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); return cb.call(); }
// 4. boxed inside boxed.
fn case4() nothrow -> Int { val cb = core.callback0(| | nothrow => { val inner = core.callback0(| | nothrow => { val d = mk(1); val a = eat(move d); return a * 10 + d.n; }); return inner.call(); }); return cb.call(); }
// 5. immediate inside boxed.
fn case5() nothrow -> Int { val cb = core.callback0(| | nothrow => { return (| | nothrow => { val d = mk(1); val a = eat(move d); return a * 10 + d.n; })(); }); return cb.call(); }
// 6. lambda parameter.
fn case6() nothrow -> Int { val cb = core.callback1(|d: D| nothrow => { val a = eat(move d); return a * 10 + d.n; }); return cb.call(mk(1)); }
// 7. captureless lambda stored as a function pointer.
fn case7() nothrow -> Int { val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => { val d = mk(k); val a = eat(move d); return a * 10 + d.n; }; return f(1); }
// 8. lambda passed to an Fn-bounded parameter.
fn case8() nothrow -> Int { val z = 3; return apg(|k: Int| captures(copy z) nothrow => { val d = mk(k); val a = eat(move d); return a * 10 + d.n + z; }); }
// 9. throwing callback.
fn case9() nothrow -> Int { val cb = core.callback_throw0(| | => { val d = mk(1); val a = eat(move d); return a * 10 + d.n; }); return try cb.call() catch { 9 }; }
// 10. conc.spawn.
fn case10() nothrow -> Int { var vt = conc.spawn(| | nothrow => { val d = mk(1); val a = eat(move d); return a * 10 + d.n; }); match vt.join() { Ok(v) => { return v; }, Err(e) => { return 1; } } }
// 11. two live `&mut` borrows of one local.
fn case11() nothrow -> Int { val cb = core.callback0(| | nothrow => { var x = 5; val r = &mut x; val q = &mut x; return two(r, q); }); return cb.call(); }
// 12. by-value `match` of one place twice.
fn case12() nothrow -> Int { val cb = core.callback0(| | nothrow => { val o = mko(); var t = 0;
	match o { Some(d) => { t = d.n; }, None => { t = 7; } }
	match o { Some(d) => { t = t * 10 + d.n; }, None => { t = t * 10 + 8; } }
	return t; }); return cb.call(); }
// 13. moved on one branch, then used.
fn case13() nothrow -> Int { val cb = core.callback1(|k: Int| nothrow => { val d = mk(k); var t = 0; if yes(k) { t = eat(move d); } return t * 10 + d.n; }); return cb.call(1); }
// 14. expression body.
fn case14() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => both(eat(move d), move d)); return cb.call(); }
// 15. captured array overwritten while borrowed.
fn case15() nothrow -> Int { var xs: Array<Int> = [41, 2, 3]; val cb = core.callback0(| | captures(move xs) nothrow => { val r = &xs[0]; xs = [7]; return *r + 1; }); return cb.call(); }
// 16. lambda inside an instantiated generic function.
fn case16() nothrow -> Int { return g(1); }
// 17. moved in a loop.
fn case17() nothrow -> Int { val cb = core.callback0(| | nothrow => { val d = mk(1); var t = 0; var i = 0; while i < 2 { t = t * 10 + eat(move d); i = i + 1; } return t; }); return cb.call(); }
// 18. nested lambdas both capture by move.
fn case18() nothrow -> Int { val cb = core.callback0(| | nothrow => { val d = mk(1);
	val c1 = core.callback0(| | captures(move d) nothrow => { return d.n; });
	val c2 = core.callback0(| | captures(move d) nothrow => { return d.n; });
	return c1.call() * 10 + c2.call(); }); return cb.call(); }
// 19. lambda inside a method.
fn case19() nothrow -> Int { val s = S(n = 1); return s.go(); }
// 20. immediate lambda, captured value moved twice.
fn case20() nothrow -> Int { val d = mk(1); return (| | captures(move d) nothrow => { val a = eat(move d); return a * 10 + eat(move d); })(); }
// 22. by-value `match` of a moved-in capture, called twice.
fn case22() nothrow -> Int { val o = mko(); val cb = core.callback0(| | captures(move o) nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } }); return cb.call() * 10 + cb.call(); }

fn pick(n: Int) nothrow -> Int {
	if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } if n == 4 { return case4(); } if n == 5 { return case5(); }
	if n == 6 { return case6(); } if n == 7 { return case7(); } if n == 8 { return case8(); } if n == 9 { return case9(); } if n == 10 { return case10(); }
	if n == 11 { return case11(); } if n == 12 { return case12(); } if n == 13 { return case13(); } if n == 14 { return case14(); } if n == 15 { return case15(); }
	if n == 16 { return case16(); } if n == 17 { return case17(); } if n == 18 { return case18(); } if n == 19 { return case19(); } if n == 20 { return case20(); }
	if n == 22 { return case22(); }
	return 99;
}

pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### accepted.drift

Valid bodies that must stay accepted.

```drift
module main;

// Lambda bodies that must stay accepted when bodies are borrow-checked.
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
error Boom { n: Int }
struct P { pub a: Int, pub b: String, pub xs: Array<Int> }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn peek(d: &D) nothrow -> Int { return d.n; }
fn bump(x: &mut Int) nothrow -> Void { *x = *x + 1; }
fn grow(xs: &mut Array<Int>) nothrow -> Void { xs.push(9); }
fn apg<F>(f: F) nothrow -> Int require F is core.Fn1<Int, Int> { return f.call(1); }
fn run_local(cb: &core.Callback0<Int>) nothrow -> Int { return cb.call(); }
fn mko() nothrow -> Optional<D> { return Optional::Some(mk(3)); }
fn thr(n: Int) throws -> Int { if n > 5 { throw Boom(n = n); } return n; }
fn with_d(d: &D, body: core.Callback1<&D, Int>) nothrow -> Int { return body.call(d); }

fn case1() nothrow -> Int { var x = 1; (| | nothrow => { x = 2; bump(x); })(); return x; }
fn case2() nothrow -> Int { val p = P(a = 3, b = "q" + "r", xs = [1, 2]); return (| | nothrow => { return p.a * 10 + p.b.byte_length(); })(); }
fn case3() nothrow -> Int { val p = P(a = 3, b = "q" + "r", xs = [1, 2]); val cb = core.callback0(| | captures(move p) nothrow => { val r = &p.xs; val s = &p.b; return r.len * 10 + s.byte_length() + p.a; }); return cb.call() + cb.call(); }
fn case4() nothrow -> Int { val a = conc.arc(4); val cb = core.callback0(| | captures(share a) nothrow => { val r = a.get(); return *r + *a.get(); }); return cb.call() + *a.get(); }
fn case5() nothrow -> Int { val k = 7; val cb = core.callback1(|y: Int| captures(copy k) nothrow => { var t = k; var i = 0; while i < 3 { val d = mk(i); t = t + eat(move d) + y; i = i + 1; } return t; }); return cb.call(1); }
fn case6() nothrow -> Int { val cb = core.callback1(|y: Int| nothrow => { var d = mk(1); val a = eat(move d); d = mk(5); return a * 10 + d.n + y; }); return cb.call(1); }
fn case7() nothrow -> Int { val o = mko(); val cb = core.callback0(| | captures(move o) nothrow => { match &o { Some(d) => { return d.n; }, None => { return 0; } } }); return cb.call() * 10 + cb.call(); }
fn case8() nothrow -> Int { val cb = core.callback1(|y: Int| nothrow => { val o = mko(); match o { Some(d) => { val e = d.n; return e + y; }, None => { return 0; } } }); return cb.call(1); }
fn case9() nothrow -> Int { val cb = core.callback1(|y: Int| nothrow => { var t = 0; try { t = thr(y); } catch e { t = 40; } return t + 1; }); return cb.call(9); }
fn case10() nothrow -> Int { val d = mk(2); val cb = core.callback0(| | captures(move d) nothrow => { val inner = core.callback0(| | captures(move d) nothrow => { return d.n; }); return inner.call(); }); return cb.call(); }
fn case11() nothrow -> Int { val cb = core.callback1(|r: &D| nothrow => { return with_d(r, core.callback1(|x: &D| captures(copy r) nothrow => { return x.n * 10 + r.n; })); }); val d = mk(2); return cb.call(&d); }
fn case12() nothrow -> Int { val cb = core.callback0(| | nothrow => { val xs: Array<Int> = [3, 4]; var t = 0; for x in &xs { t = t + *x; } return t; }); return cb.call(); }
fn case13() nothrow -> Int { val cb = core.callback0(| | nothrow => { var x = 5; val r = &mut x; *r = 6; val q = &mut x; *q = *q + 1; return x; }); return cb.call(); }
fn case14() nothrow -> Int { val cb = core.callback1(|y: Int| nothrow => { val d = mk(8); if y > 0 { return eat(move d); } return d.n; }); return cb.call(1); }
fn case15() nothrow -> Int { val d = mk(6); return (| | captures(move d) nothrow => { return eat(move d); })(); }
fn case16() nothrow -> Int { val cb = core.callback1(|r: &D| nothrow => { return r.n + peek(r); }); val d = mk(2); return cb.call(&d); }
fn case17() nothrow -> Int { val cb = core.callback0(| | nothrow => { val x = 3; val w = 4; return (| | captures(&x, copy w) nothrow => { return x + w; })(); }); return cb.call(); }
fn case18() nothrow -> Int { var x = 3; return (| | captures(&mut x) nothrow => { x = x + 1; return 4; })() + x; }
fn case19() nothrow -> Int { val d = mk(3); val cb = core.callback0(| | nothrow => { return d.n; }); return cb.call(); }

fn pick(n: Int) nothrow -> Int {
	if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } if n == 4 { return case4(); } if n == 5 { return case5(); }
	if n == 6 { return case6(); } if n == 7 { return case7(); } if n == 8 { return case8(); } if n == 9 { return case9(); } if n == 10 { return case10(); }
	if n == 11 { return case11(); } if n == 12 { return case12(); } if n == 13 { return case13(); } if n == 14 { return case14(); } if n == 15 { return case15(); }
	if n == 16 { return case16(); } if n == 17 { return case17(); } if n == 18 { return case18(); } if n == 19 { return case19(); }
	return 99;
}

pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### match_moves_capture.drift

Row 21.

```drift
module main;

// Row 21. Valid: the by-value `match` consumes `o`, so `o` moves into the lambda and one `D` is destroyed once.
import std.core as core;
import std.console as console;

struct D { pub n: Int }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mko() nothrow -> Optional<D> { return Optional::Some(D(n = 3)); }

pub fn main() nothrow -> Int {
	val o = mko();
	return (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })();
}
```

### match_then_owner_use.drift

Row 23.

```drift
module main;

// Row 23. As row 21, but `o` is used after it moved into the lambda. Must be rejected.
import std.core as core;
import std.console as console;

struct D { pub n: Int }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mko() nothrow -> Optional<D> { return Optional::Some(D(n = 3)); }

pub fn main() nothrow -> Int {
	val o = mko();
	val x = (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })();
	match o { Some(d) => { return x * 10 + d.n; }, None => { return x * 10 + 8; } }
}
```

### match_capture_more.drift

Row M.

```drift
module main;

// More by-value `match` captures. 1: borrowed first, then consumed, in one body. 2: the same row-21 shape in an
// instantiated generic function. 3: a Copy scrutinee still captures by borrow, and the owner stays usable.
import std.core as core;
import std.console as console;

struct D { pub n: Int }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mko() nothrow -> Optional<D> { return Optional::Some(D(n = 3)); }
fn mki() nothrow -> Optional<Int> { return Optional::Some(4); }
fn peek(o: &Optional<D>) nothrow -> Int { match o { Some(d) => { return d.n; }, None => { return 0; } } }
fn g<T>(t: T) nothrow -> Int { val o = mko(); return (| | nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } })(); }

fn case1() nothrow -> Int { val o = mko(); return (| | nothrow -> Int => { val k = peek(o); match o { Some(d) => { return k * 10 + d.n; }, None => { return 9; } } })(); }
fn case2() nothrow -> Int { return g(1); }
fn case3() nothrow -> Int { val o = mki(); val x = (| | nothrow -> Int => { match o { Some(d) => { return d; }, None => { return 9; } } })(); match o { Some(d) => { return x * 10 + d; }, None => { return 8; } } }

pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return case1(); } if argv.len == 2 { return case2(); } return case3(); }
```

### share_moved_twice.drift

Row S.

```drift
module main;

// A `share` capture moved twice in a boxed body: the compiler crashes instead of reporting use after move.
import std.core as core;
import std.concurrent as conc;

fn eat(a: conc.Arc<Int>) nothrow -> Int { return *a.get(); }

pub fn main() nothrow -> Int {
	val d = conc.arc(4);
	val cb = core.callback0(| | captures(share d) nothrow => { val a = eat(move d); return a * 10 + eat(move d); });
	return cb.call();
}
```

### fn_pointer.drift

Row P.

```drift
module main;

// A captureless lambda stored as a function pointer (second worklist). Compiles and runs 50; must be rejected.
struct H { pub n: Int }

pub fn main() nothrow -> Int {
	val f: Fn(Int) nothrow -> Int = |k: Int| nothrow => { val a = H(n = k); val b = move a; return b.n * 10 + a.n; };
	return f(5);
}
```

### captured_ref_liveness.drift

Row L.

```drift
module main;

// The enclosing function forgets a borrow whose only later use is inside a lambda. Both cases read freed memory
// (the exact value varies) and must be rejected: `xs` is written while `r` is still needed.
import std.core as core;

// 1. reference whose only later use is in an immediate lambda.
fn case1() nothrow -> Int { var xs: Array<Int> = [41, 2, 3]; val r = &xs[0]; val t = *r; xs = [7]; return (| | captures(copy r) nothrow => { return *r + 1; })() + t; }
// 2. the same, boxed.
fn case2() nothrow -> Int { var xs: Array<Int> = [41, 2, 3]; val r = &xs[0]; val t = *r; xs = [7]; val cb = core.callback0(| | captures(copy r) nothrow => { return *r + 1; }); return cb.call() + t; }

pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return case1(); } return case2(); }
```

### captured_ref_only_use.drift

Row C.

```drift
module main;

// Control: as captured_ref_liveness, but the capture is the reference's only use. Rejected today and must stay so.
import std.core as core;

pub fn main() nothrow -> Int {
	var xs: Array<Int> = [41, 2, 3];
	val r = &xs[0];
	val cb = core.callback0(| | captures(copy r) nothrow => { return *r + 1; });
	xs = [7];
	return cb.call();
}
```

### generic_boxed_only.drift

Row G.

```drift
module main;

// Row G. A bad lambda body in a generic function nobody instantiates.
import std.core as core;

struct D { pub n: Int }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { } }
fn eat(d: D) nothrow -> Int { return d.n; }

fn boxed<T>(t: T) nothrow -> Int { val cb = core.callback0(| | nothrow => { val d = D(n = 1); val a = eat(move d); return a * 10 + d.n; }); return cb.call(); }

pub fn main() nothrow -> Int { return 0; }
```

### generic_named_only.drift

Row G control.

```drift
module main;

// Control for row G: the same body in a named generic function nobody instantiates.
import std.core as core;

struct D { pub n: Int }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { } }
fn eat(d: D) nothrow -> Int { return d.n; }

fn named<T>(t: T) nothrow -> Int { val d = D(n = 1); val a = eat(move d); return a * 10 + d.n; }

pub fn main() nothrow -> Int { return 0; }
```

### generic_called_from_lambda.drift

Section 3.

```drift
module main;

// A generic named function instantiated only from a lambda: already checked.
import std.core as core;
struct D { pub n: Int, pub s: String }
fn eat(d: D) nothrow -> Int { return d.n; }
fn bad<T>(t: T, d: D) nothrow -> Int { val a = eat(move d); return a * 10 + d.n; }
pub fn main() nothrow -> Int { val cb = core.callback0(| | nothrow => { return bad(1, D(n = 4, s = "a" + "b")); }); return cb.call(); }
```

### nested_nonretaining.drift

Section 6, item 4.

```drift
module main;

// Valid. Accepted (runs 22) with the stdlib as source; rejected with E_ESCAPE_REF_CAPTURE when the stdlib is a package.
import std.core as core;
import std.console as console;
struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn with_d(d: &D, body: core.Callback1<&D, Int>) nothrow -> Int { return body.call(d); }
fn run_nested() nothrow -> Int { val cb = core.callback1(|r: &D| nothrow => { return with_d(r, core.callback1(|x: &D| captures(copy r) nothrow => { return x.n * 10 + r.n; })); }); val d = mk(2); return cb.call(&d); }
pub fn main() nothrow -> Int { return run_nested(); }
```

### explicit_ref_move.drift

Section 4, notes.

```drift
module main;

// `captures(&d)` with `move d` in the body: rejected by the type checker already.
struct D { pub n: Int, pub s: String }
fn eat(d: D) nothrow -> Int { return d.n; }
pub fn main() nothrow -> Int { val d = D(n = 1, s = "a" + "b"); return (| | captures(&d) nothrow => { return eat(move d); })(); }
```

### adjacent.drift

A1 and A3.

```drift
module main;

// Separate defects met while probing (DIAGNOSIS.md section 8). Cases 1-3 are valid programs: one owner, one drop.
// Cases 4-6 are plain functions and must be rejected: the walker does not visit these expressions.
import std.console as console;
import std.core as core;

struct D { pub n: Int }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn peek(d: &D) nothrow -> Int { return d.n; }
fn eat(d: D) nothrow -> Int { return d.n; }
fn eat_throws(d: D) throws -> Int { return d.n; }
fn grow(xs: &mut Array<Int>) nothrow -> Void { xs.push(9); }

// 1. Immediate lambda, implicit shared capture of a value with a destructor.
fn case1() nothrow -> Int { val d = D(n = 4); return (| | nothrow => { return peek(d); })() * 10 + d.n; }
// 2. Immediate lambda assigns a captured array.
fn case2() nothrow -> Int { var xs: Array<Int> = [41, 2, 3]; (| | nothrow => { xs = [7]; })(); return xs.len; }
// 3. Immediate lambda passes a captured array by `&mut`.
fn case3() nothrow -> Int { var xs: Array<Int> = [1]; (| | nothrow => { grow(xs); })(); return xs.len; }
// 4. Moved inside a `try` expression, then used.
fn case4() nothrow -> Int { val d = D(n = 4); val a = try eat_throws(move d) catch { 0 }; return a * 10 + d.n; }
// 5. Moved inside an f-string hole, then used.
fn case5() nothrow -> Int { val d = D(n = 4); val s = f"x{eat(move d)}"; return s.byte_length() * 10 + d.n; }
// 6. Moved inside a map literal, then used.
fn case6() nothrow -> Int { val d = D(n = 4); val m = { "a": eat(move d) }; return m.len() * 10 + d.n; }

fn pick(n: Int) nothrow -> Int {
	if n == 1 { return case1(); }
	if n == 2 { return case2(); }
	if n == 3 { return case3(); }
	if n == 4 { return case4(); }
	if n == 5 { return case5(); }
	return case6();
}

pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### explicit_mut_capture_assign.drift

A2.

```drift
module main;

// Valid by today's rules (an explicit `&mut` capture is assigned by its bare name); clang rejects the generated IR.
pub fn main() nothrow -> Int {
	var xs: Array<Int> = [41, 2, 3];
	val a = (| | captures(&mut xs) nothrow => { xs = [7]; return 1; })();
	return a + xs.len;
}
```

### explicit_mut_capture_deref.drift

A2.

```drift
module main;

// The form spec 22.2.2 implies for an explicit `&mut` capture. Rejected today.
pub fn main() nothrow -> Int {
	var xs: Array<Int> = [41, 2, 3];
	val a = (| | captures(&mut xs) nothrow => { *xs = [7]; return 1; })();
	return a + xs.len;
}
```

### generic_two_instances.drift

Section 6, risks.

```drift
module main;

// One bad lambda body in a generic function that is instantiated twice.
import std.core as core;
struct D { pub n: Int, pub s: String }
fn eat(d: D) nothrow -> Int { return d.n; }
fn g<T>(t: T) nothrow -> Int { val cb = core.callback0(| | nothrow => { val d = D(n = 1, s = "a" + "b"); val a = eat(move d); return a * 10 + d.n; }); return cb.call(); }
pub fn main() nothrow -> Int { return g(1) + g(true); }
```

### capture_array_len.drift

A4.

```drift
module main;

// A4, first case: valid, internal error.
struct P { pub a: Int, pub xs: Array<Int> }
pub fn main() nothrow -> Int { val p = P(a = 3, xs = [1, 2]); return (| | nothrow => { return p.a * 10 + p.xs.len; })(); }
```

### match_tail_unannotated.drift

A4.

```drift
module main;

// A4, second case: valid, internal error. Annotating the lambda `-> Int` avoids it.
fn mk() nothrow -> Optional<Int> { return Optional::Some(3); }
pub fn main() nothrow -> Int { val o = mk(); return (| | nothrow => { match o { Some(d) => { return d; }, None => { return 9; } } })(); }
```

### run_pkg.py

Compiles and runs one program against the stdlib as a signed package. The package is built once per `ROOT`.

```python
import json, os, subprocess, sys
from pathlib import Path

root, tmp, source = Path(os.environ["ROOT"]).resolve(), Path(os.environ["TMPDIR"]), Path(sys.argv[1]).resolve()
os.environ.update(PYTHONPATH=str(root), DRIFT_TMP_ROOT=str(tmp / "drift-tmp"))
os.chdir(root)
sys.path.insert(0, str(root))
from lang.tests.driver.pkg_test_helpers import STD_VERSION, _build_signed_stdlib

work = tmp / ("lambda-bodies-pkg" + str(root).replace("/", "_")[-40:])
paths = work / "paths.json"
if not paths.exists():
	work.mkdir()
	paths.write_text(json.dumps([str(p) for p in _build_signed_stdlib(work)]))
pkg_root, trust, core_trust, empty_stdlib = json.loads(paths.read_text())
binary = work / source.stem
binary.unlink(missing_ok=True)
args = ["--stdlib-root", empty_stdlib, "--package-root", pkg_root, "--dep", f"std@{STD_VERSION}", "--trust-store", trust, "--dev-core-trust-store", core_trust]
print("compile rc=%d" % subprocess.call([sys.executable, "-m", "lang.driftc.driftc", "--dev", str(source), *args, "--target-word-bits", "64", "--entry", "main::main", "-o", str(binary)]))
if binary.exists():
	print("run rc=%d" % subprocess.call([str(binary)]))
```
