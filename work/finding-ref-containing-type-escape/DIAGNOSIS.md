# Diagnosis: a value whose type contains a reference can outlive its referent

Source commit `9f5ba89a242d4b0a9bc8868929fd5c590dbd54a6` (compiler 0.40.0, ABI 23). Research only: no code changed.
Labels: **Observed** (ran it here), **Confirmed** (read in the code), **Inferred**, **Proposed**, **Open**.

## Summary

- Both FINDING.md cases still reproduce. LANGUAGE_BUG: yes.
- **The type test is only half of the cause.** The return check also accepts every value whose source it cannot trace
  (`None` means "no constraint"), and it looks at only some `return` statements. Plain `&T` escapes too (o05-o09, o14).
  There is no store check at all, not even for plain `&T` (s05, s14, s16).
- **JOB.md's plan as written (one transitive predicate in place of the shallow ones) does not fix N1.** I tried it in a
  scratch copy: N1 stays accepted and six valid stdlib functions are rejected. It does fix 1b, in
  `lambda_validate.py` alone, with no new stdlib rejection.
- Proposed: the transitive predicate, plus one origin analysis with per-function summaries that replaces the origin
  walkers in `type_checker.py`. A scratch prototype of it caught every return and local-store escape below except those
  in lambda bodies and the registry store, and flagged no `return` or assignment in the stdlib, the examples, or the
  existing tests it was run on.
- Refactor trigger: "Consolidate borrow-checker walkers" **fires** for the return/store part, not for 1b (section 5).

## 1. Reproduction

Setup, from the repository root (`TMPDIR` set):

```sh
just RUNTIME_LIBS_PYTHON=/opt/drift-venv/bin/python3 runtime-libs
R=work/finding-open-bug-recheck/repros
sh $R/run.sh $R/1-boxed-callback-captures/<case>.drift                  # normal lane
DRIFT_DEBUG=1 sh $R/run.sh $R/1-boxed-callback-captures/<case>.drift    # debug lane
```

| Case | Normal | Debug | Expected | Still reproduces |
|---|---|---|---|---|
| `b_general_variant_ref_return` (N1) | compile rc=0, run rc=48 | compile rc=0, run rc=42 | rejected | yes |
| `b_general_optional_ref_return` (N1) | compile rc=0, run rc=48 | compile rc=0, run rc=42 | rejected | yes |
| `b_escape_via_variant_ref` (1b) | compile rc=0, run rc=42 | compile rc=0, run rc=7 | rejected | yes |
| `b_escape_ref_direct` (control) | compile rc=1, `9:37 ... E_ESCAPE_REF_CAPTURE` | not run | rejected | correct |
| `b_control_direct` (control) | compile rc=0, run rc=42 | not run | runs 42 | correct |

The defect is the acceptance. The run value is a read of a dead slot, so it depends on the lane and the build: FINDING.md
recorded 112, here it is 48, and 42 only means the slot had not been overwritten.

Smallest repro (**Observed**: compiles, runs 48 normal, 42 debug; expected: rejected). Save it as `min.drift` anywhere
and pass it to `run.sh`:

```drift
module main;
fn make() nothrow -> Optional<&Int> { val n = 42; return Optional::Some(&n); }
pub fn main() nothrow -> Int { match make() { Some(p) => { return *p; }, None => { return 1; } } }
```

## 2. Code paths (Confirmed)

All line numbers are on the source commit. `tc` = `lang/driftc/type_checker.py`, inside `check_function`.

**Four different tests for "holds a reference", none transitive**

| Where | Recognises |
|---|---|
| `stage1/lambda_validate.py:76` `_is_ref_valued_type` | `&T`, `Optional<&T>` |
| `borrow_checker_pass.py:792` `_is_optional_ref_type`, `:810` `_is_ref_binding_id`, `:452` `_has_ref_valued_move_or_copy_capture` | the same two |
| `tc:14613` `_is_borrowed_aggregate_type` | a struct with a *direct* `&T` field |
| `tc:14758` `_return_type_carries_borrowed_aggregate` | that struct, or a variant with a *one-field* arm holding that struct (not a `&T` arm) |

`core/types_core.py:2540` `_contains_kind` is a transitive walk with no caller; it returns False for a struct that has no
`StructInstance` (non-generic structs), so it is not usable as it stands.

**Return check (N1)**

1. `tc:15493` runs `_return_origin` (`tc:14568`) only when the return type itself is `&T`.
2. `tc:15549` runs `_return_borrowed_aggregate_origins` (`tc:14721`) only when `_return_type_carries_borrowed_aggregate`
   says so. `Optional<&Handle>` and `MaybeRef<&Handle>` answer False there, so **N1 is never examined**.
3. When it is examined, an unknown origin passes: `if origins is None: continue` (`tc:15575`). `None` is returned for
   anything that is not a call (`tc:14696`, `14738`: ternary, `match`, field read) and for an argument that cannot be
   traced (`tc:14712-14718`). The `&T` check is the other way round: `None` is an error there.
4. `_return_origin` takes the receiver's origin for every method call (`tc:14573-14576`), whatever the method returns.
   `_borrowed_aggregate_origins` pairs a free function's arguments with the returned struct's *fields* by position
   (`tc:14700-14711`), which only makes sense for a constructor.
5. `_walk_returns` (`tc:15495`) and `_walk_returns_borrowed` (`tc:15553`) descend into `if`, loop and `try` only. A
   `return` in a `match` arm, a bare block, an `unsafe` block, or a `for` body (lowered to a nested block) is never seen.
6. Re-assignment is not tracked. `tc:13286` and `tc:14816` require `stmt.target` to be an `HVar`, but
   `stage1/place_canonicalize.py:85-91` has already turned assignment targets into `HPlaceExpr`. So `r = q` keeps the
   origin of `r`'s initializer, and a field write (`v.h = &h`) was never handled.

**Store check: there is none.** `tc:13286` only records an origin. `borrow_checker_pass.py` handles `HAssign` at 2800-2863
by checking loans *on the target*; no code there or in `tc` compares the lifetime of the referent with that of the
target, and no loan is tested when the referent's scope ends. What exists by type:
`_check_borrowed_arg_boundary` (`tc:14896`) rejects a direct-field struct passed by value to a parameter declared as a
bare type variable (`retaining_default`, `tc:15090`, `15119`, `15273`, `15302`), and `tc:13058-13077` rejects an
`Array` of such structs in a `let`. Both use the shallow struct test; neither looks at origins.

**Capture check (1b).** `lambda_validate.py:144` calls the shallow test inside `_unsafe_boxed_capture`; the rest of
`_check_boxed_capture_escapes` is only reached if it answers True. For `MaybeRef<&Handle>` it answers False, so the
returned callback is accepted. The same pass runs on hidden lambda bodies from `driftc.py:7386`. A second owner of the
same rule is `_lambda_captures_borrowed_aggregate` (`tc:14636`), for direct-field structs only; it rejects *every* such
capture, also when the callback stays local (p16).

**Where whole-program facts are available.** `driftc.py:12989` (CLI) and `driftc.py:5966` (`compile_stubbed_funcs`) run
`analyze_non_retaining_params` over all typed bodies between type checking and borrow checking. Functions from packages are
type-checked from their HIR into the same `typed_fns` (`driftc.py:12956`; the comment at 13065 says so), so their bodies
are there too.

## 3. Root cause

Facts, from sections 2 and 4:

- **R1, type test.** Every check is gated by a type test that sees one level. Accounts for r03-r06, r08, r09, r11-r13,
  r15, r17, c03, c05-c07, c09, s10 (o11 too).
- **R2, the origin tracer fails open and is incomplete.** Points 3 to 6 above. Accounts for o01-o10, o14, o15, where the
  type *is* recognised (a direct-field struct or a plain `&T`).
- **R3, no store rule.** Accounts for s02-s07, s09, s12-s17.
- **R4, erasure.** An interface value hides the reference from any type test. Accounts for r14, r16, c08.

R1 alone explains the two FINDING.md cases, but removing only R1 does not close N1. **Observed**, two scratch copies of
the source commit, each with one test made transitive and nothing else changed:

| Changed | Result |
|---|---|
| `tc:14613` `_is_borrowed_aggregate_type` | r06, r11, r12, r15, o11, s10, c03, c05-c07, c09 become rejected. **No error for r03, r04 (N1), r05, r08, r09, r13, r14, r16, c08, or any other accepted `o` or `s`**: `_struct_field_layout` has no layout for a variant, so the origin is `None`, which passes. (r17 is checked later and was not reached.) Newly rejected but valid: p05, p17, and in the stdlib `HashSet.iter`, `TreeSet.iter` (`array.drift:1496`, `2583`), `JsonNode.select`, `JsonHandle.get`, `.as_array`, `.as_object` (`json.drift:1263`, `3024`, `3044`, `3049`) |
| `lambda_validate.py:76` `_is_ref_valued_type` | c03, c05, c06, c07, c09 become rejected with `E_ESCAPE_REF_CAPTURE`; p05 stays accepted; a program importing every stdlib module still compiles. c08 stays accepted (erased) |

**Inferred:** the checks grew one reported shape at a time (`&T`, then direct-field structs, then `Optional<&T>` captures,
then method receivers in 0.31.41), each with its own type test, and `None` was used both for "not applicable" and
"cannot tell".

## 4. Variants

Programs and runner are in the appendix; the last column is the exit code in the normal / debug lane. Every `r`, `o`, `s`
and `c` program should be rejected. An accepted one reads dead storage, so its exit code only illustrates; 42 means the
slot happened to survive, -6 is an abort. `l` programs should be rejected too; `p` programs are valid and should run 42.

**Returned value holds a reference to a local**

| Probe | Shape | Result |
|---|---|---|
| r01, r02, r07, r10 | `&T`; `struct{&T}`; `Optional<struct{&T}>`; `Box<&T>` | rejected (correct) |
| r03 / r13 | `Optional<&T>`, direct / through a local | **accepted**, 240 / 20 |
| r04, r05 | user variant, `Result<&T, E>` | **accepted**, 240 / 20 |
| r06, r11, r12 | struct in struct, `Box<struct{&T}>`, struct with an `Optional<&T>` field | **accepted**, 240, 48, 48 / 20 |
| r08 | variant arm with two fields | **accepted**, 240 / 4 |
| r09 | `Array<&T>` | **accepted**, 4 / 20 |
| r14, r16 | reference hidden in an interface value, made here / by a callee | **accepted**, 240, 48 / 4 |
| r15 | `Arc<Optional<&T>>` | **accepted**, 42 / 1 |
| r17 | a lambda body returning `Optional<&T>` | **accepted**, 48 / 190 |
| r18 | a lambda body returning `&T` | rejected (correct) |
| r19 | `&T` in an error payload | rejected: an error field must be projectable |

**Recognised type, origin missed**

| Probe | Shape | Result |
|---|---|---|
| o01, o02 | struct from a ternary / `match` value | **accepted**, 240 / 20 |
| o03 | free function whose reference is not its first parameter | **accepted**, 48 / 20 |
| o04, o05 | method that returns its argument, struct / **plain `&T`** | **accepted**, 240 / 20 |
| o06, o14 | **plain `&T`** local re-assigned to `&h` / to another local reference | **accepted**, 240, 48 / 20 |
| o07, o08, o09 | **plain `&T`** `return &h` in a `match` arm / `for` / bare block | **accepted**, 48, 210, 240 / 20 |
| o10, o15 | struct field / whole struct re-assigned | **accepted**, 48, 240 / 20 |
| o11 | `Optional<&T>` through a generic identity function | **accepted**, 48 / 20 |
| o12, o13 | `return &h` in an `if`; `struct{&mut T}` | rejected (correct) |

**Stored in a longer-lived place**

| Probe | Shape | Result |
|---|---|---|
| s02, s03, s04 | through `&mut` to `Optional<&T>`, a `&T` field, an `Optional<&T>` field | **accepted**, 240, 48, 48 / 20, 42, 20 |
| s05, s06, s12, s13 | outer local set in an inner scope: **plain `&T`**, `Optional<&T>`, struct field, whole struct | **accepted**, 42 / 42 |
| s14, s15, s16 | the same with a heap referent freed at the inner scope's end: **plain `&T`**, `Optional<&T>`, bare block | **accepted, aborts** (-6) in both lanes |
| s07, s09 | `Array.push`, `mem.replace` through `&mut` | **accepted**, 4, 240 / 20, 0 |
| s10 | global registry, `Optional<&T>` | **accepted**, 42 / 1 |
| s11 | global registry, `struct{&T}` | rejected (correct) |
| s17 | the store is in a callee (`stash(v, h)`) | **accepted**, 42 / 42 |
| s01 | through `&mut &T` | rejected, but for a wrong reason: "cannot assign through *p unless p is a mutable reference" |
| s08 | `HashMap<Int, &T>.insert` | rejected by accident, with an error inside `array.drift:1021` (A3) |

**Captured by an escaping callback**

| Probe | Captured value | Result |
|---|---|---|
| c01, c02, c04, c10 | `&T`, `Optional<&T>`, `struct{&T}`, `&T` into `conc.spawn` | rejected (correct) |
| c03, c09 | user variant, returned / into `conc.spawn` | **accepted**, 42 / 0 |
| c05, c06, c07 | nested struct, `Optional<struct{&T}>`, `Array<&T>` | **accepted**, 4, 42, 42 / 4, 0, 48 |
| c08 | interface value hiding a `&T` | **accepted**, 0 / 0 |

**Referent moved or written while the holder lives** (adjacent, see A1)

| Probe | Shape | Result |
|---|---|---|
| l01, l04 | plain `&T`: move / overwrite the referent, then read | rejected (correct) |
| l02, l03 | the same move with `Optional<&T>` / `struct{&T}` | **accepted**, 1 (2 if the referent were intact) |
| l05, l06 | the same overwrite | **accepted**, 7 |

**Valid programs.** p01-p07, p09-p15 and p17 run 42 in both lanes and must stay accepted. p16 and p18 are rejected today
although nothing escapes; p08 is rejected by the single-origin rule (Q2).

### Adjacent defects met on the way (not this finding; each needs its own)

- **A1.** A loan is recorded only for a binding initialised by a bare `&x` (`borrow_checker_pass.py:2766`), so a reference
  inside an aggregate does not freeze its referent (l02, l03, l05, l06). LANGUAGE_BUG, as serious as this one. The origin
  analysis below yields the missing fact (binding to borrowed places), so do it next. Widening
  `_is_ref_binding_id` alone would not help, because no loan exists to copy.
- **A2.** `match` through `&Optional<&T>` and then a field read crashes the compiler: `NotImplementedError: field access
  is only supported on structs in v1`, `hir_to_mir.py:4198` (n01).
- **A3.** `HashMap<Int, &T>.insert` (s08): the re-checked instance of `replace_value` does `return move old`, and
  `_return_origin` does not look through `HMove`. The user gets an error located in the stdlib.
- **A4.** Two internal errors reach the user: `xs.push(&h)` on `Array<&T>` ("unclassified source-written borrow argument
  ... (W0 checker bug)", n02), and returning a Copy struct as an interface by a bare read ("MoveOut of uninitialized
  iface local", n03).
- **A5.** `doc/effective-drift.md:2421` shows `shorter(a: &String, b: &String) -> &String` as valid; the compiler rejects
  that shape (p08; pinned by e2e `return_ref_param_ambiguous_rejected`).

## 5. Refactor trigger

`doc/refactor_triggers.md` was read in full. **"Consolidate borrow-checker walkers": fires for the return/store part.**

- Its third trigger is "any new escape rule beyond the current direct-store + call shapes (e.g., ... escape via closure
  capture into a field)". A rule for storing into a longer-lived place is a new escape rule and needs taint
  propagation (its first trigger, there for arm binders).
- It does **not** fire for 1b: same rule, same walker, a corrected type test.
- Consequence under the process rule: the deliverable is the shared walker and escape utility, not another walker.
  The origin analysis should therefore *be* that utility and carry span and path (`VarHit`), which also discharges
  "Add span / provenance to existing borrow-checker walkers" for this user. `stage1/node_ids.py::iter_hir_walk` already
  gives the read-only traversal of the entry's Patch 1. The entry keeps `_build_regions` and capture analysis out.
- **Open (owner):** whether the entry's Patch 2 (moving `_arm_binder_escapes` onto the utility) must land in the same Job.

Other entries do not fire. "String ownership-authoring conformance matrix" covers a use after free rooted in drop or cleanup
authoring; here the drops are right and the reference is stale. "Promote DMIR discriminators" would only if the package format changed, which this does not
need. "Carry implicit-move classification" and "Creation-site lifetime" concern ownership transfer and drops, not borrows.

## 6. Proposed patch

**P1. One predicate.** `TypeTable.contains_ref(ty)`, cached, with a cycle guard: true for `REF`; recurse into struct
fields (instance, else `param_types`), variant arm fields, **type arguments** (needed for `Arc<Optional<&T>>`, whose
payload sits behind a raw pointer), array elements and `FORWARD_NOMINAL` targets; false for `RAW_PTR` and `FUNCTION`.
Type variables and interfaces answer "unknown", as a separate result. This is the structural part of `Unborrowed` (spec
§5.14.1, "not compiler-enforced in v1"). Replace all four tests of section 2 with it and remove `_contains_kind`.

**P2. Captures (1b).** Use P1 in `lambda_validate.py:76` and in `borrow_checker_pass.py:452`. Keep the existing "stays
local" logic: it already accepts p05. Do not widen `_lambda_captures_borrowed_aggregate` in `type_checker.py`, which
ignores local use. Whether to retire it is Q3.

**P3. One origin analysis for return and store (N1).** A new module, run after type checking next to
`analyze_non_retaining_params`, on the CLI path, the `compile_stubbed_funcs` path **and** the hidden-lambda worklist (r17).
Delete `_return_origin`, the `*_borrowed_aggregate_*origins` family, both `_walk_returns*` and `ref_origin_param`.

- The origin of an expression is a set of: *borrow of local x*, *parameter i*, *contents of what parameter i points to*,
  *unknown through a raw pointer*. An expression whose type cannot hold a reference has none. **Fail closed:** a form
  the analysis does not know is an error, never "no constraint".
- A binding's origins are the union over its initializer, every assignment to it or its fields, and its match or catch
  position. Flow-insensitive is enough (see Risks).
- Per-function summary: which parameters the result derives from, and which `&mut` parameters may receive which
  others. Iterate to a fixed point (three rounds covered the stdlib). A result built from a raw pointer in `unsafe` code
  is taken to derive from the receiver, or from all parameters that can hold a reference if there is no receiver.
- The borrow / contents distinction is needed (**Observed**): with one level, the prototype flagged `JsonDoc.at_pointer`
  and `_canon_next_member`, although they copy references *out of* a local cursor.
- The summary is needed too (**Inferred**): with "union of the arguments" instead, `JsonNode.get_path(&String)` would be
  rejected, because it passes a local `segments` that is not returned (`json.drift:1051`).
- **Return rule:** no origin is a local or a temporary. **Store rule:** the origin's scope encloses the target's scope;
  a target reached through a parameter outlives everything local. Calls count through the summary (s07, s09, s17).
- Interface values take their origins from the flow (`val s: Speaker = move v`), which closes r14 and r16. For captures
  (c08) the origins of the captured binding must be used, because rejecting all interface captures by type would reject every
  callback that captures another callback.
- Registry `set` needs its value parameter marked STATIC (`driftc.py:2843` has the table); the raw write hides the store.

**Files:** new `lang/driftc/stage1/<origin analysis>.py`; `core/types_core.py`, `type_checker.py` (mostly deletions),
`stage1/lambda_validate.py`, `borrow_checker_pass.py` (P1 use), `driftc.py` (three call sites), `history.md`, version.

**Must not change:** the spec text; the messages pinned by existing tests ("reference return must be derived from a
reference parameter", "borrowed aggregate return must derive from ...", `E_ESCAPE_REF_CAPTURE`); acceptance of p01-p07,
p09-p15, p17; the rejections by type in `_check_borrowed_arg_boundary` for direct-field structs (pinned by
`test_struct_ref_field_return_rules.py` and the `struct_ref_field_*_rejected` e2e cases). MIR, codegen, ABI 23 and the
package format are not touched. No lowering-visible coercion is added (Checker/Lowering Rule 1 is not engaged).

### Risks and interactions

- *Flow-insensitive store rule* also rejects `r = &inner; use(r); r = &outer;`. A sound restriction, no in-tree case
  found. The alternative is to put aggregate loans and a scope-end test into `BorrowChecker` (also closes A1, more
  precise, larger change).
- *`_check_borrowed_arg_boundary`* should **not** simply take P1: that would reject valid `Optional<&T>` through generics
  (p17), as it already does for structs (p18). The summaries make it unnecessary for the new shapes.
- *00P, lambda bodies in the borrow checker* (`finding-borrowcheck-lambda-bodies`): touches the same worklist in `driftc.py`
  and `borrow_checker_pass.py`. Land one before the other; r17 needs the origin pass on those bodies either way.
- *Array mutator loans* (`finding-array-mutator-element-borrow`): if built-in methods start to carry a `&mut` receiver,
  the store rule gets s07 without a special case. Better first.
- *Copy by declaration* (0.42) makes structs such as `View` move-only: test programs should use `move`, which is why the
  analysis must look through `HMove`, `HCopy` and `share`.
- *Generic instances* are re-checked with concrete types, so a rejection can land on a stdlib span (as in s08). Report at
  the call site.

### Open questions for the owner

- **Q1.** One Job or two? 1b (P1 + P2) is a small, safe change. N1 with the store rule (P1 + P3) is the refactor.
  I recommend two steps, 1b first. JOB.md's estimate describes only the first.
- **Q2.** Must the single-origin rule ("cannot return from different params") extend to the new shapes? p06 and p07 are
  accepted today, and so are the e2e fixtures `result_ok_noncopy_binder_drop_ordering` and
  `result_ok_mixed_payload_arms_drop_ordering`. It is not needed for soundness here if callers take the union. I recommend no.
- **Q3.** May a direct-field struct be captured by a callback that stays local (p16)? This would relax a pinned rejection.
- **Q4.** Do borrowed views that hold a raw pointer instead of a `&T` (§5.14.1 names `ByteSlice`) belong here? No
  structural test can see them. I recommend out of scope.

## 7. Regression plan (Proposed)

First commit the negatives and see them fail, then fix.

- **Unit**, `lang/tests/core/`: `contains_ref` for `&T`, nested struct, multi-field arm, type argument behind a raw
  pointer, array, recursive type, type variable, interface.
- **Negative, driver**, new `lang/tests/driver/test_ref_containing_escape.py`, `--test-build-only`, one parametrized case per
  accepted `r`, `o`, `s` and `c` probe, each checking the message and the span. Keep the controls r01, r02, r07, r10, o12,
  c01, c02, c04. Two more: s17 across a module, and one with the callee in a package.
- **Positive, compile and run** (Rule 3 companions), expecting 42: p01-p07, p09-p15, p17, plus `HashSet.iter`,
  `JsonNode.select`, `JsonHandle.get`, `JsonNode.get_path`, `JsonDoc.at_pointer`, which a wrong design rejects.
- **e2e**: `variant_ref_return_local_rejected`, `callback_variant_ref_capture_rejected`, `ref_inner_scope_store_rejected`.
- **Existing tests to run by name**: `test_struct_ref_field_return_rules.py`, `test_struct_ref_field_boundary_contract.py`,
  `test_struct_ref_field_borrow_alias_conflicts.py`, `test_borrow_origin_method_call_escape.py`,
  `test_boundary_matrix_result_variant_contract.py`, `test_nested_boxed_callback_captures.py`,
  `test_callback_arg_nonretaining_param.py`, `test_match_by_ref_variant.py`, `test_generic_move_ref_instantiation.py` (all in
  `lang/tests/driver/`), `lang/tests/borrow_checker/test_escape_level_model.py`.
- **Memory lanes, for the owner.** The negatives do not compile after the fix, so only the positives have a memory result:
  `sh work/finding-open-bug-recheck/repros/run.sh <positive>.drift --sanitize address`. Before the fix the same command on
  s14 or s16 should show the use after free (not run here). Memcheck is not needed: no drop or allocation changes.

### Estimate of in-tree code that becomes rejected

**Observed** with a scratch prototype of P3 (reporting only, about 300 lines, not in the tree; attached to the handoff as
`escape_proto.py`), run on the CLI path before the borrow check:

| Corpus | Analysed | Returns or stores to reject |
|---|---|---|
| stdlib, all 38 modules imported | 1,502 functions, 140 returning a type that contains a reference | 0 |
| `examples/` | 25 of 26 programs; `maybe_uninit_local.drift` already fails type checking | 0 |
| e2e fixtures picked by `grep` for references in type arguments, fields, return types or assignments | 48 of 58; the other 10 are existing `*_rejected` cases that stop earlier | 0 |
| programs cut from driver, stage2 and parser tests that name such types | 39 of 63; the rest are negatives or incomplete once cut out | 0 |

The prototype printed two stdlib lines about `HashMapCore.ensure_capacity` (`mem.replace` of a new buffer). They are its
own imprecision: a generic buffer marked as referring to itself. With P2 no stdlib program is newly rejected.

Limits: the prototype did not analyse lambda bodies and saw generic functions as templates; of the tests, only the
`grep`-selected ones were examined; the owner's full suite decides. Downstream repositories are not in this checkout:
they need a build with the new compiler. The shape most likely to break there is an outer `var` of reference type set
inside a loop or block (s05).

## Appendix: probes

Save the script as `batch.py` outside the checkout and run it from the repository root (about 80 seconds a lane):

```sh
export DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"
/opt/drift-venv/bin/python3 batch.py . work/finding-ref-containing-type-escape/DIAGNOSIS.md "$TMPDIR/probes"
DRIFT_DEBUG=1 /opt/drift-venv/bin/python3 batch.py . work/finding-ref-containing-type-escape/DIAGNOSIS.md "$TMPDIR/probes-debug"
/opt/drift-venv/bin/python3 batch.py . work/finding-ref-containing-type-escape/DIAGNOSIS.md "$TMPDIR/probes-one" s08   # and n01, n02, n03
```

```python
"""Usage: batch.py REPO_ROOT DIAGNOSIS.md OUT_DIR [NAME_PREFIX...]   (DRIFT_TMP_ROOT set; DRIFT_DEBUG=1 for the debug lane)
All probes go into one program, with their functions renamed. A probe that gets a diagnostic is recorded as rejected and
dropped; the rest are recompiled until the program builds, then each runs by itself. A name marked `!` is left out of the
default set, because its failure cannot be tied to its own lines; ask for it by name."""
import os, re, subprocess, sys
root, src, out, want = os.path.realpath(sys.argv[1]), sys.argv[2], os.path.realpath(sys.argv[3]), sys.argv[4:]
os.makedirs(out, exist_ok=True)
parts = re.findall(r"^=== (!?)(\S+)\n(.*?)(?=^=== |^```)", open(src).read(), re.S | re.M)
pre = parts[0][2]
probes = [(n, b) for solo, n, b in parts[1:] if (any(n.startswith(w) for w in want) if want else not solo)]
f, b = f"{out}/batch.drift", f"{out}/batch"
env = {**os.environ, "PYTHONPATH": root}
res = {}
live = list(probes)
while live:
	lines, owner = pre.splitlines(), {}
	for name, body in live:
		for fn in set(re.findall(r"\bfn (\w+)", body)) - {"speak"}:
			body = re.sub(rf"\b{fn}\b", f"{name}_{fn}", body)
		for l in body.strip().splitlines():
			lines.append(l); owner[len(lines)] = name
	sel = " ".join(f'if argv[1] == "{n}" {{ return {n}_main(); }}' for n, _ in live)
	lines.append(f"pub fn main(argv: Array<String>) nothrow -> Int {{ {sel} return 99; }}")
	open(f, "w").write("\n".join(lines) + "\n")
	c = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", "stdlib", f, "--entry", "main::main", "-o", b], cwd=root, env=env, capture_output=True, text=True)
	if c.returncode == 0: break
	bad = {}
	for l in c.stderr.splitlines():
		m = re.search(r":(\d+):\d+: error: (.*)", l)
		if m and int(m[1]) in owner: bad.setdefault(owner[int(m[1])], m[2])
	if not bad:
		print("NOT ATTRIBUTED TO A PROBE\n" + c.stderr[-600:]); sys.exit(1)
	for n, m in bad.items(): res[n] = "rejected: " + m
	live = [p for p in live if p[0] not in bad]
	print(f"-- pass: dropped {sorted(bad)}", flush=True)
for n, _ in live:
	r = subprocess.run([b, n], capture_output=True, text=True, timeout=60)
	res[n] = f"ACCEPTED, runs {r.returncode}"
for n, _ in probes: print(f"{n}: {res[n]}")
```

```text
=== prelude
module main;
import std.core as core;
import std.mem as mem;
import std.containers as containers;
import std.concurrent as conc;
import std.runtime as rt;
pub struct Handle { pub tag: Int }
pub struct View { pub h: &Handle }
pub struct Nest { pub v: View }
pub struct Box<T> { pub v: T }
pub struct OptField { pub o: Optional<&Handle> }
pub variant MaybeRef<T> { Yes(value: T), No }
pub variant Two { Both(h: &Handle, n: Int), Neither }
interface Speaker { fn speak(self: &Self) nothrow -> Int; }
implement Speaker for View { pub fn speak(self: &View) nothrow -> Int { return self.h.tag; } }
fn clobber(n: Int) nothrow -> Int { var a = [n, n, n, n]; if n > 0 { return clobber(n - 1) + a[0]; } return 0; }
fn opt(o: Optional<&Handle>) nothrow -> Int { match o { Some(p) => { return p.tag; }, None => { return 1; } } }
=== r01_ref
fn make() nothrow -> &Handle { val h = Handle(tag = 42); return &h; }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return r.tag; }
=== r02_struct_ref_field
fn make() nothrow -> View { val h = Handle(tag = 42); return View(h = &h); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return r.h.tag; }
=== r03_optional
fn make() nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return Optional::Some(&h); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return opt(r); }
=== r04_user_variant
fn make() nothrow -> MaybeRef<&Handle> { val h = Handle(tag = 42); return MaybeRef::Yes(&h); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); match r { Yes(p) => { return p.tag; }, No => { return 1; } } }
=== r05_result
fn make() nothrow -> core.Result<&Handle, Int> { val h = Handle(tag = 42); return core.Result::Ok(&h); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); match r { core.Result::Ok(p) => { return p.tag; }, core.Result::Err(_) => { return 1; } } }
=== r06_nested_struct
fn make() nothrow -> Nest { val h = Handle(tag = 42); return Nest(v = View(h = &h)); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return r.v.h.tag; }
=== r07_optional_of_struct
fn make() nothrow -> Optional<View> { val h = Handle(tag = 42); return Optional::Some(View(h = &h)); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); match r { Some(v) => { return v.h.tag; }, None => { return 1; } } }
=== r08_two_field_arm
fn make() nothrow -> Two { val h = Handle(tag = 42); return Two::Both(&h, 0); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); match r { Both(p, n) => { return p.tag + n; }, Neither => { return 1; } } }
=== r09_array_of_ref
fn make() nothrow -> Array<&Handle> { val h = Handle(tag = 42); return [&h]; }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); val p = r[0]; return p.tag; }
=== r10_generic_struct_of_ref
fn make() nothrow -> Box<&Handle> { val h = Handle(tag = 42); return Box<type &Handle>(v = &h); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return r.v.tag; }
=== r11_generic_struct_of_struct
fn make() nothrow -> Box<View> { val h = Handle(tag = 42); return Box<type View>(v = View(h = &h)); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return r.v.h.tag; }
=== r12_struct_with_optional_field
fn make() nothrow -> OptField { val h = Handle(tag = 42); return OptField(o = Optional::Some(&h)); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return opt(r.o); }
=== r13_optional_via_local
fn make() nothrow -> Optional<&Handle> { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); return o; }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return opt(r); }
=== r14_interface_erased
fn make() nothrow -> Speaker { val h = Handle(tag = 42); val v = View(h = &h); return move v; }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return r.speak(); }
=== r15_arc
fn make() nothrow -> conc.Arc<Optional<&Handle>> { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); return conc.arc(o); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return opt(*r.get()); }
=== r16_interface_via_callee
fn make(p: &Handle) nothrow -> Speaker { val v = View(h = p); return move v; }
fn outer() nothrow -> Speaker { val h = Handle(tag = 42); return make(h); }
pub fn main() nothrow -> Int { val r = outer(); val _ = clobber(20); return r.speak(); }
=== r17_lambda_result_optional
pub fn main() nothrow -> Int { val f: core.Callback0<Optional<&Handle>> = core.callback0(| | nothrow -> Optional<&Handle> => { val h = Handle(tag = 42); return Optional::Some(&h); }); val r = f.call(); val _ = clobber(20); return opt(r); }
=== r18_lambda_result_ref
pub fn main() nothrow -> Int { val f: core.Callback0<&Handle> = core.callback0(| | nothrow -> &Handle => { val h = Handle(tag = 42); return &h; }); val r = f.call(); val _ = clobber(20); return r.tag; }
=== r19_error_payload
pub error Bad { h: &Handle }
fn make() -> Int { val h = Handle(tag = 42); throw Bad(h = &h); }
pub fn main() nothrow -> Int { return try make() catch Bad(e) { e.h.tag } catch { 3 }; }
=== o01_struct_ternary
fn make(y: Bool) nothrow -> View { val h = Handle(tag = 42); return y ? View(h = &h) : View(h = &h); }
pub fn main() nothrow -> Int { val r = make(true); val _ = clobber(20); return r.h.tag; }
=== o02_struct_match_value
fn make(k: Int) nothrow -> View { val h = Handle(tag = 42); val v = match k { 1 => { View(h = &h) }, default => { View(h = &h) } }; return v; }
pub fn main() nothrow -> Int { val r = make(1); val _ = clobber(20); return r.h.tag; }
=== o03_struct_free_fn_second_param
fn mk(n: Int, h: &Handle) nothrow -> View { return View(h = h); }
fn make() nothrow -> View { val h = Handle(tag = 42); return mk(1, h); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return r.h.tag; }
=== o04_struct_method_arg
implement Handle { pub fn other(self: &Handle, o: &Handle) nothrow -> View { return View(h = o); } }
fn make(p: &Handle) nothrow -> View { val h = Handle(tag = 42); return p.other(h); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); val _ = clobber(20); return r.h.tag; }
=== o05_ref_method_arg
implement Handle { pub fn pick(self: &Handle, o: &Handle) nothrow -> &Handle { return o; } }
fn make(p: &Handle) nothrow -> &Handle { val h = Handle(tag = 42); return p.pick(h); }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); val _ = clobber(20); return r.tag; }
=== o06_ref_reassigned
fn make(p: &Handle) nothrow -> &Handle { val h = Handle(tag = 42); var r = p; r = &h; return r; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); val _ = clobber(20); return r.tag; }
=== o07_ref_return_in_match_arm
fn make(p: &Handle, k: Int) nothrow -> &Handle { val h = Handle(tag = 42); match k { 1 => { return &h; }, default => { return p; } } }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a, 1); val _ = clobber(20); return r.tag; }
=== o08_ref_return_in_for
fn make(p: &Handle) nothrow -> &Handle { val h = Handle(tag = 42); val xs = [1, 2]; for x in xs { return &h; } return p; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); val _ = clobber(20); return r.tag; }
=== o09_ref_return_in_block
fn make(p: &Handle) nothrow -> &Handle { val h = Handle(tag = 42); { return &h; } }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); val _ = clobber(20); return r.tag; }
=== o10_struct_reassigned_field
fn make(p: &Handle) nothrow -> View { val h = Handle(tag = 42); var v = View(h = p); v.h = &h; return v; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); val _ = clobber(20); return r.h.tag; }
=== o11_optional_generic_passthrough
fn id<T>(x: T) nothrow -> T { return move x; }
fn make() nothrow -> Optional<&Handle> { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); return id<type Optional<&Handle>>(o); }
pub fn main() nothrow -> Int { val r = make(); val _ = clobber(20); return opt(r); }
=== o12_ref_return_in_if
fn make(p: &Handle, y: Bool) nothrow -> &Handle { val h = Handle(tag = 42); if y { return &h; } return p; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a, true); return r.tag; }
=== o13_mut_struct
pub struct MV { pub h: &mut Handle }
fn make(p: &mut Handle) nothrow -> MV { var h = Handle(tag = 42); return MV(h = &mut h); }
pub fn main() nothrow -> Int { var a = Handle(tag = 9); val r = make(a); return r.h.tag; }
=== o14_ref_assigned_from_local_ref
fn make(p: &Handle) nothrow -> &Handle { val h = Handle(tag = 42); val q = &h; var r = p; r = q; return r; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); val _ = clobber(20); return r.tag; }
=== o15_struct_reassigned
fn make(p: &Handle) nothrow -> View { val h = Handle(tag = 42); var v = View(h = p); v = View(h = &h); return v; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); val r = make(a); val _ = clobber(20); return r.h.tag; }
=== s01_store_ref_out
fn fill(o: &mut &Handle) nothrow -> Void { val h = Handle(tag = 42); *o = &h; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var r = &a; fill(r); val _ = clobber(20); return r.tag; }
=== s02_store_optional_out
fn fill(o: &mut Optional<&Handle>) nothrow -> Void { val h = Handle(tag = 42); *o = Optional::Some(&h); }
pub fn main() nothrow -> Int { var r: Optional<&Handle> = Optional<&Handle>::None(); fill(r); val _ = clobber(20); return opt(r); }
=== s03_store_struct_ref_field
fn fill(v: &mut View) nothrow -> Void { val h = Handle(tag = 42); v.h = &h; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); fill(v); val _ = clobber(20); return v.h.tag; }
=== s04_store_optional_field
fn fill(v: &mut OptField) nothrow -> Void { val h = Handle(tag = 42); v.o = Optional::Some(&h); }
pub fn main() nothrow -> Int { var v = OptField(o = Optional<&Handle>::None()); fill(v); val _ = clobber(20); return opt(v.o); }
=== s05_ref_inner_scope
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var r = &a; if a.tag == 9 { val h = Handle(tag = 42); r = &h; } val _ = clobber(20); return r.tag; }
=== s06_optional_inner_scope
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var r: Optional<&Handle> = Optional<&Handle>::None(); if a.tag == 9 { val h = Handle(tag = 42); r = Optional::Some(&h); } val _ = clobber(20); return opt(r); }
=== s07_array_push
fn fill(xs: &mut Array<&Handle>) nothrow -> Void { val h = Handle(tag = 42); val p = &h; xs.push(p); }
pub fn main() nothrow -> Int { var xs: Array<&Handle> = []; fill(xs); val _ = clobber(20); val p = xs[0]; return p.tag; }
=== !s08_hashmap_insert
fn fill(m: &mut containers.HashMap<Int, &Handle>) nothrow -> Void { val h = Handle(tag = 42); val p = &h; m.insert(1, p); }
pub fn main() nothrow -> Int { var m = containers.hash_map<type Int, &Handle>(); fill(m); val _ = clobber(20); match m.get(1) { Some(p) => { return p.tag; }, None => { return 1; } } }
=== s09_mem_replace
fn fill(o: &mut Optional<&Handle>) nothrow -> Void { val h = Handle(tag = 42); val _ = mem.replace(o, Optional::Some(&h)); }
pub fn main() nothrow -> Int { var r: Optional<&Handle> = Optional<&Handle>::None(); fill(r); val _ = clobber(20); return opt(r); }
=== s10_registry_optional
fn fill() nothrow -> Void { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); val reg = rt.global_registry(); val _ = reg.set<type Optional<&Handle>>(o); }
pub fn main() nothrow -> Int { fill(); val _ = clobber(20); val reg = rt.global_registry(); match rt.get<type Optional<&Handle>>(reg) { Some(o) => { return opt(*o); }, None => { return 1; } } }
=== s11_registry_struct
fn fill() nothrow -> Void { val h = Handle(tag = 42); val v = View(h = &h); val reg = rt.global_registry(); val _ = reg.set<type View>(v); }
pub fn main() nothrow -> Int { fill(); return 42; }
=== s12_struct_inner_scope
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); if a.tag == 9 { val h = Handle(tag = 42); v.h = &h; } val _ = clobber(20); return v.h.tag; }
=== s13_struct_inner_scope_rebind
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); if a.tag == 9 { val h = Handle(tag = 42); v = View(h = &h); } val _ = clobber(20); return v.h.tag; }
=== s14_ref_inner_scope_heap
pub fn main() nothrow -> Int { val a = [9]; var r = &a; if a.len == 1 { val b = [42, 1, 2]; r = &b; } val c = [7, 7, 7]; val _ = clobber(20); return r[0] + c[0] - 7; }
=== s15_optional_inner_scope_heap
pub fn main() nothrow -> Int { val a = [9]; var r: Optional<&Array<Int>> = Optional::Some(&a); if a.len == 1 { val b = [42, 1, 2]; r = Optional::Some(&b); } val c = [7, 7, 7]; val _ = clobber(20); match r { Some(p) => { return p[0] + c[0] - 7; }, None => { return 1; } } }
=== s16_ref_bare_block_heap
pub fn main() nothrow -> Int { val a = [9]; var r = &a; { val b = [42, 1, 2]; r = &b; } val c = [7, 7, 7]; return r[0] + c[0] - 7; }
=== s17_store_via_callee
fn stash(v: &mut View, h: &Handle) nothrow -> Void { v.h = h; }
pub fn main() nothrow -> Int { val a = Handle(tag = 9); var v = View(h = &a); if a.tag == 9 { val h = Handle(tag = 42); stash(v, h); } val _ = clobber(20); return v.h.tag; }
=== c01_ref
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val r = &h; return core.callback0(| | captures(copy r) nothrow => { return r.tag; }); }
pub fn main() nothrow -> Int { val cb = make(); val _ = clobber(20); return cb.call(); }
=== c02_optional_ref
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); return core.callback0(| | captures(copy o) nothrow => { return opt(o); }); }
pub fn main() nothrow -> Int { val cb = make(); val _ = clobber(20); return cb.call(); }
=== c03_user_variant
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val m: MaybeRef<&Handle> = MaybeRef::Yes(&h); return core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } }); }
pub fn main() nothrow -> Int { val cb = make(); val _ = clobber(20); return cb.call(); }
=== c04_struct
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val v = View(h = &h); return core.callback0(| | captures(copy v) nothrow => { return v.h.tag; }); }
pub fn main() nothrow -> Int { val cb = make(); val _ = clobber(20); return cb.call(); }
=== c05_nested_struct
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val v = Nest(v = View(h = &h)); return core.callback0(| | captures(copy v) nothrow => { return v.v.h.tag; }); }
pub fn main() nothrow -> Int { val cb = make(); val _ = clobber(20); return cb.call(); }
=== c06_optional_of_struct
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val v: Optional<View> = Optional::Some(View(h = &h)); return core.callback0(| | captures(move v) nothrow => { match v { Some(w) => { return w.h.tag; }, None => { return 1; } } }); }
pub fn main() nothrow -> Int { val cb = make(); val _ = clobber(20); return cb.call(); }
=== c07_array_moved
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val xs: Array<&Handle> = [&h]; return core.callback0(| | captures(move xs) nothrow => { val p = xs[0]; return p.tag; }); }
pub fn main() nothrow -> Int { val cb = make(); val _ = clobber(20); return cb.call(); }
=== c08_interface_moved
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val v = View(h = &h); val s: Speaker = move v; return core.callback0(| | captures(move s) nothrow => { return s.speak(); }); }
pub fn main() nothrow -> Int { val cb = make(); val _ = clobber(20); return cb.call(); }
=== c09_spawn_variant
fn make() nothrow -> conc.VirtualThread<Int> { val h = Handle(tag = 42); val m: MaybeRef<&Handle> = MaybeRef::Yes(&h); return conc.spawn(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } }); }
pub fn main() nothrow -> Int { var t = make(); val _ = clobber(20); match t.join() { core.Result::Ok(n) => { return n; }, core.Result::Err(_) => { return 2; } } }
=== c10_spawn_ref
fn make() nothrow -> conc.VirtualThread<Int> { val h = Handle(tag = 42); val r = &h; return conc.spawn(| | captures(copy r) nothrow => { return r.tag; }); }
pub fn main() nothrow -> Int { var t = make(); val _ = clobber(20); match t.join() { core.Result::Ok(n) => { return n; }, core.Result::Err(_) => { return 2; } } }
=== l01_ref_then_move
pub fn main() nothrow -> Int { val s = ["a" + "b"]; val r = &s; val t = move s; return r.len + t.len; }
=== l02_optional_then_move
pub fn main() nothrow -> Int { val s = ["a" + "b"]; val r: Optional<&Array<String>> = Optional::Some(&s); val t = move s; match r { Some(p) => { return p.len + t.len; }, None => { return 1; } } }
=== l03_struct_then_move
pub struct AV { pub a: &Array<String> }
pub fn main() nothrow -> Int { val s = ["a" + "b"]; val r = AV(a = &s); val t = move s; return r.a.len + t.len; }
=== l04_ref_then_write
pub fn main() nothrow -> Int { var h = Handle(tag = 42); val r = &h; h = Handle(tag = 7); return r.tag; }
=== l05_optional_then_write
pub fn main() nothrow -> Int { var h = Handle(tag = 42); val r: Optional<&Handle> = Optional::Some(&h); h = Handle(tag = 7); return opt(r); }
=== l06_struct_then_write
pub fn main() nothrow -> Int { var h = Handle(tag = 42); val r = View(h = &h); h = Handle(tag = 7); return r.h.tag; }
=== p01_optional_from_param
fn first(xs: &Array<Handle>) nothrow -> Optional<&Handle> { return xs.get(0); }
pub fn main() nothrow -> Int { val xs = [Handle(tag = 42)]; val r = first(xs); return opt(r); }
=== p02_optional_projection_of_param
fn wrap(v: &Nest) nothrow -> Optional<&Handle> { if v.v.h.tag == 0 { return Optional::None(); } return Optional::Some(v.v.h); }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val n = Nest(v = View(h = &h)); val r = wrap(n); return opt(r); }
=== p03_by_value_param_returned
fn same(o: Optional<&Handle>) nothrow -> Optional<&Handle> { return o; }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); val r = same(o); return opt(r); }
=== p04_local_use
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); val m: MaybeRef<Optional<&Handle>> = MaybeRef::Yes(o); match m { Yes(p) => { return opt(p); }, No => { return 1; } } }
=== p05_callback_local_variant
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val m: MaybeRef<&Handle> = MaybeRef::Yes(&h); val cb = core.callback0(| | captures(copy m) nothrow => { match m { Yes(p) => { return p.tag; }, No => { return 1; } } }); return cb.call(); }
=== p06_two_ref_params
fn longer(a: &Handle, b: &Handle, y: Bool) nothrow -> Optional<&Handle> { if y { return Optional::Some(a); } return Optional::Some(b); }
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val b = Handle(tag = 9); val r = longer(a, b, true); return opt(r); }
=== p07_struct_two_ref_params
fn longer(a: &Handle, b: &Handle, y: Bool) nothrow -> View { if y { return View(h = a); } return View(h = b); }
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val b = Handle(tag = 9); val r = longer(a, b, true); return r.h.tag; }
=== p08_ref_two_ref_params
fn longer(a: &Handle, b: &Handle, y: Bool) nothrow -> &Handle { if y { return a; } return b; }
pub fn main() nothrow -> Int { val a = Handle(tag = 42); val b = Handle(tag = 9); val r = longer(a, b, true); return r.tag; }
=== p09_owned_optional
fn make() nothrow -> Optional<Handle> { val h = Handle(tag = 42); return Optional::Some(move h); }
pub fn main() nothrow -> Int { match make() { Some(h) => { return h.tag; }, None => { return 1; } } }
=== p10_lookup_with_local_key
fn find(m: &containers.HashMap<Int, Handle>) nothrow -> Optional<&Handle> { val k = 1; return m.get(k); }
pub fn main() nothrow -> Int { var m = containers.hash_map<type Int, Handle>(); m.insert(1, Handle(tag = 42)); val r = find(m); return opt(r); }
=== p11_view_param_returned
fn same(v: View) nothrow -> View { return v; }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val r = same(View(h = &h)); return r.h.tag; }
=== p12_arm_binder_of_param
fn pick(o: &MaybeRef<Handle>) nothrow -> Optional<&Handle> { match o { Yes(p) => { return Optional::Some(p); }, No => { return Optional<&Handle>::None(); } } }
pub fn main() nothrow -> Int { val o: MaybeRef<Handle> = MaybeRef::Yes(Handle(tag = 42)); val r = pick(o); return opt(r); }
=== p13_local_array_of_refs
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val xs: Array<&Handle> = [&h]; val p = xs[0]; return p.tag; }
=== p14_interface_local
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val v = View(h = &h); val s: Speaker = move v; return s.speak(); }
=== p15_owned_interface_returned
pub struct Own { pub h: Handle }
implement Speaker for Own { pub fn speak(self: &Own) nothrow -> Int { return self.h.tag; } }
fn make() nothrow -> Speaker { val o = Own(h = Handle(tag = 42)); return move o; }
pub fn main() nothrow -> Int { val s = make(); return s.speak(); }
=== p16_callback_local_struct
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val v = View(h = &h); val cb = core.callback0(| | captures(copy v) nothrow => { return v.h.tag; }); return cb.call(); }
=== p17_optional_through_generic
fn id<T>(x: T) nothrow -> T { return move x; }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); val r = id<type Optional<&Handle>>(o); return opt(r); }
=== p18_struct_through_generic
fn id<T>(x: T) nothrow -> T { return move x; }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val r = id<type View>(View(h = &h)); return r.h.tag; }
=== !n01_match_ref_to_optional_ref
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val o: Optional<&Handle> = Optional::Some(&h); val q = &o; match q { Some(p) => { return p.tag; }, None => { return 1; } } }
=== !n02_push_written_borrow
pub fn main() nothrow -> Int { val h = Handle(tag = 42); var xs: Array<&Handle> = []; xs.push(&h); val p = xs[0]; return p.tag; }
=== !n03_copy_struct_to_interface
fn make(h: &Handle) nothrow -> Speaker { val v = View(h = h); return v; }
pub fn main() nothrow -> Int { val h = Handle(tag = 42); val s = make(h); return s.speak(); }
```
