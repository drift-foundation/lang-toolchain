# Progress: open-defect re-check

Source commit: `7e5ac403` (compiler 0.39.0, ABI 23). Verdicts only; nothing outside this folder changed.

How to rerun, from the repository root: `sh work/finding-open-bug-recheck/repros/run.sh <path to repro.drift>` builds one repro through the full
pipeline (`python -m lang.driftc.driftc --dev --stdlib-root stdlib ... --entry <module>::main -o ...`) and runs it.
It needs `TMPDIR` and puts everything it builds under it, with `DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"`. The runtime
archives must exist first (`just RUNTIME_LIBS_PYTHON=/opt/drift-venv/bin/python3 runtime-libs`). `repros/run-all.sh`
does all of items 1-4; its output on the source commit is `repros/results.txt`, where each `###` header is the exact
command, to be run from the repository root. Item 5: `repros/5-fiber-stack/measure.sh`,
output in `repros/5-fiber-stack/results.txt`. In the tables below "rejected" means compile exit 1 and "runs N" means
the program compiled and exited N. A correct run exits 42 unless a row says otherwise.

Labels: **Observed** = reproduced here. **Confirmed** = read in the code. **Inferred** = my explanation, not proven.

## 1. Boxed-callback capture gaps: STILL OPEN (LANGUAGE_BUG: yes)

All three recorded gaps are present, and two reach further than the note says.

### 1a. The borrow checker never enters a lambda body: STILL OPEN

| Repro (`repros/1-boxed-callback-captures/`) | Observed | Expected |
|---|---|---|
| `a1_use_after_move_in_body` | compiles; one `destroy`, then `String tombstone observed`, abort (134) | rejected (spec §1.3, §4.13: touching a moved-out place is a compile-time error) |
| `a1_control_named_fn` (same body, named fn) | rejected, `cannot borrow from moved or uninitialized 'd'` | rejected |
| `a2_write_while_borrowed_in_body` | compiles, reads freed memory, runs 1 | rejected (§1.3: `&` forbids mutation while borrowed) |
| `a2_control_named_fn` | rejected, `cannot write to 'xs' while it is borrowed` | rejected |
| `a3_use_after_move_immediate_lambda` | compiles, runs 50 | rejected; so the gap covers immediate lambdas too, not only boxed ones |

Confirmed: `borrow_checker_pass.py::_visit_expr` handles `HLambda` by applying capture moves and returning. The two
loops that run `BorrowChecker` (`driftc.py`, labels `borrow_check` and `borrow_check_cli`) iterate only the typed
source functions. The hidden-lambda worklist in `driftc.py` re-typechecks each lambda body as its own function
(`hidden_typed_fn`) and re-runs only `validate_lambdas_non_retaining`, never `BorrowChecker`.

### 1b. No binding-level escape dataflow: STILL OPEN

| Repro | Observed | Expected |
|---|---|---|
| `b_control_direct` | runs 42 | runs 42 |
| `b_escape_ref_direct` (`&T` capture returned) | rejected, `E_ESCAPE_REF_CAPTURE` | rejected |
| `b_local_alias_rejected` (`val cb2 = move cb; cb2.call()`) | rejected, `E_ESCAPE_REF_CAPTURE` | sound; the spec does not promise acceptance |
| `b_escape_via_variant_ref` (captured value is a user variant holding `&Handle`; callback returned) | compiles; `DRIFT_DEBUG=1` build reads a dead frame and runs 7 | rejected, for the same reason as `b_escape_ref_direct` (§4.12: references are invalid at scope exit) |

The false rejection is a precision limit, not a LANGUAGE_BUG. The false acceptance is one. Confirmed:
`lambda_validate.py::_is_ref_valued_type` recognises only `&T` and `Optional<&T>`, and `_check_boxed_capture_escapes`
classifies each use of the binding by syntactic position. A `move cb` that initialises another binding, the case in
`b_local_alias_rejected`, is recorded as an escaping use, and the alias is not followed. This is not true of every
`move cb`: `_scan_call_arg` unwraps the move when it is an argument to a parameter proven non-retaining and records a
local use, so `with_handle(h, move cb)` is accepted (in-tree test:
`test_let_bound_callback_arg_to_proven_local_param_compiles_and_runs` in `test_callback_arg_nonretaining_param.py`;
read, not run here). The precision finding is limited to the alias assignment. At `-O2` the variant repro happens to
print the right value (42), which is why it needs the debug lane to be visible.

The acceptance hole is not specific to lambdas: see finding N1.

### 1c. Implicit deep copy of non-Copy fields: STILL OPEN, and not specific to captures

| Repro | Observed | Expected |
|---|---|---|
| `c_double_destroy_in_boxed` (`val a = h.res`, `Res` has a destructor) | one `Res` constructed, `destroy` runs twice | rejected (§1.3, §4.1, and §4.13.1: use `mem.replace`) |
| `c_double_destroy_local` (same read, plain function) | `destroy` runs twice | rejected |
| `c_control_whole_local` (`val a = h` for the same type) | rejected, `cannot copy 'h': type 'Res' is not Copy` | rejected |
| `c_noncopy_field_in_boxed` (`Array<String>` field) | silently deep-copied; both arrays usable, runs 23 | rejected |
| `c_noncopy_field_local` (then reads `h` again) | rejected, but as `use after move of 'h'` | rejected as a copy at the first read |
| `c_noncopy_field_implicit_capture` | rejected, `lambda move captures of projections are not supported yet` | rejected; message has no location |
| `c_noncopy_copy_capture` (`captures(copy h)`) | rejected, `cannot copy 'h': type is not Copy` | rejected (§22.2.2) |

So the capture step itself no longer copies non-Copy fields: the last two rows are rejected. What is left is the
by-value field read. Confirmed: in the `HField` branch of `type_checker.py`, `_require_copy_value` is called only when
the read goes through a reference. An owned subject skips it and is checked only for interface content
(`E_IFACE_FIELD_COPY`), with a comment that lowering makes a "semantic deep copy"; the 0.33.74 entry in `doc/history.md` records
that such copies were left unchanged. The borrow checker then marks the
subject moved, which disagrees with the lowering, which copies and leaves the subject to be destroyed. For a type
with a destructor this runs the destructor twice on the same resource (a double close, for a file handle).

### Follow-up Jobs proposed for item 1

- **1a.** Run `BorrowChecker` on every hidden-lambda body. Scope: `lang/driftc/driftc.py` (hidden-lambda worklist),
  `lang/driftc/borrow_checker_pass.py` (capture roots as initialised places with the right borrow or ownership kind),
  negative and compile-and-run tests for boxed, immediate and nested lambdas. Expect the stdlib and downstream code to
  contain newly rejected bodies, so the Job should list them before changing them. Tier: high (soundness, wide
  acceptance effect). Version: compiler minor; no ABI bump.
- **1b and N1.** One Job for "a value whose type contains a reference may not outlive the referent": a transitive
  contains-a-reference type test used by both `lambda_validate.py` and the return and store escape checks. Tier: high.
  Version: compiler minor; no ABI bump. Accepting the local alias (`cb2 = move cb`) is a separate, optional precision
  change; it should wait for the walker consolidation.
- **1c.** Reject by-value reads of non-Copy fields from owned subjects. Scope: the `HField` branch in
  `type_checker.py`, then migrating stdlib and in-tree callers to a borrow or `mem.replace`. Needs a corpus count
  first. Tier: high. Version: compiler minor; no ABI bump.
- Refactor-trigger check (`doc/refactor_triggers.md`): 1a and 1b touch "Consolidate borrow-checker walkers", whose
  triggers name escape through a closure capture. 1c looks like the "SECOND implicit-consume position" in the
  sharpened trigger of "Carry implicit-move classification structurally". Both should be ruled on when a Job starts.

## 2. Dispatch through a require-bound `&T`: BY DESIGN; one deferred neighbour is STILL OPEN

| Repro (`repros/2-require-bound-dispatch/`) | Observed | Verdict |
|---|---|---|
| `a_iface_bound_ref_method` (`x: &T`, `require T is Speaker`, `x.speak()`) | rejected, `no matching method 'speak' for receiver Ref<T>` | BY DESIGN |
| `b_iface_bound_value_method` (`x: T`) | rejected, same message for `T` | BY DESIGN |
| `c_iface_bound_ref_widens` (`&T` passed to `&Speaker`) | rejected; note says `'T' does not implement interface 'Speaker'` | BY DESIGN; the note is misleading, since the bound says it does |
| `h_iface_bound_ufcs` (`Speaker::speak(x)`) | rejected, `UFCS interface dispatch is not supported yet` | BY DESIGN |
| `d_trait_bound_ref_control` (a trait, with `use trait`) | runs 42 | works, as §5.6.1 requires |
| `e_let_position_widening` (`val s: &Speaker = &d`) | rejected, `initializer type 'Ref' does not match declared type 'Ref'` | BY DESIGN: §3.6 grants the coercion borrow in argument position only. The message is useless |
| `f_generic_impl_target` (`implement<T> Speaker for Box2<T>`, `&Box2<String>` to `&Speaker`) | rejected, `'Box2<String>' does not implement interface 'Speaker'` | STILL OPEN |
| `g_generic_impl_owned` (owned upcast of the same type) | compiler traceback, `NotImplementedError: interface impl not found for interface value` | STILL OPEN, LANGUAGE_BUG: yes |

Spec basis for BY DESIGN: the §6.7 table says use in generics is "invalid (`T is Interface`)" for interfaces.
Static dispatch on a bound is what traits are for.

**Spec conflict to rule on.** §6.16.1 item 2 defines `Arc.as_interface` through "the `require T is I` clause", and the
compiler accepts and proves such bounds (`traits/solver.py`; pinned by `test_require_interface_impl.py`). §6.7 calls
the same form invalid. If the owner reads §6.7 as "a bound is allowed but grants no dispatch", the verdict holds and
only the text needs an edit. If the bound is meant to grant dispatch, this becomes a feature request. I changed nothing.

The generic-target case is a crash. `implement<T> Interface for X<T>` compiles, and the first upcast raises in
`llvm_codegen.py::_ensure_interface_vtable`, because the vtable index has no entry for the instantiated type. The
checker knows it cannot decide: it defers for bases in `_iface_generic_impl_bases`. AGENTS.md's Checker/Lowering
Rule 2 forbids an internal failure reaching the user like this. The spec text does not say whether an interface
implementation may have a generic target.

**Follow-up Job.** Owner first rules whether generic interface targets are in the language. If yes: instantiate the
implementation per concrete target in the vtable index and in `_iface_impl_pairs` (`llvm_codegen.py`,
`type_checker.py`, the solver's interface path), for owned and borrowed upcasts and across packages. Tier: medium to
high. If no: reject the `implement<T>` header with a clear diagnostic. Tier: low. Either way: compiler minor, no ABI
bump. The two bad messages (rows c and e) can ride along.

## 3. Throw-only lambda with an explicit return type: FIXED (0.34.2)

| Repro (`repros/3-throw-only-lambda/`) | Observed, normal and `DRIFT_DEBUG=1` |
|---|---|
| `control_named_fn` | runs 42 |
| `a_throw_only`, `a_throw_only_statement` (the recorded form) | runs 42 |
| `b_nested_block` (was `rc=134`) | runs 42 |
| `c_if_prelude` (was invalid IR) | runs 42 |
| `d_if_both_throw` | runs 42 |
| `e_arm_binder_capture` (was `unknown name 'e'`) | runs 42 |

**FIXED** here means that the recorded defect, rejecting or miscompiling a lambda whose every exit throws, no longer
occurs. That rests on the runs above, on commit `53c9f385` and on the code; it does not depend on the spec reading
below. Fixed by `53c9f385` (0.34.2): `type_checker.py` now skips the "must return a value" error
only when `hir_flow.block_exits` says every exit throws. Lowering seals the unreachable end of the body. The deferral
`// NOTE:` is gone. Capturing an arm's binder was fixed separately by `fbebc574` (0.33.4). LANGUAGE_BUG: no longer.
In-tree tests: `test_stored_capturing_lambda_diagnostic.py`, `test_match_arm_lambda_capture.py`.

**Spec reading, to be clarified by the owner.** §22.1.1 says: "If `-> Ty` is present, the body must produce a value."
It states no exception for a body that only throws, so taken literally it would reject these lambdas. The compiler
applies a narrower rule: only exits that complete normally must yield a value. My reading in support of that rule is
an inference from other sections:

- §22.1 says block-bodied closures "follow normal function rules". The named function with the same all-throw body
  compiles and runs (`control_named_fn`).
- §14.6 says every function behaves as if returning `Result<T, Error>`, and §14.6.1 says can-throw "is an effect, not
  a type": the signature stays `-> T`, and an exception propagates to an enclosing `try/catch` or to the caller. A
  throwing exit therefore delivers an error in place of a `T`; there is no normal result to check against `Ty`.

Neither section says this about §22.1.1 directly. The wording should be clarified, for example to say that every
normally completing exit must produce a value. I did not edit the spec. If the owner instead wants the literal rule,
the present acceptance would be the defect.

## 4. maria-client v1 blockers: FIXED (both)

- **Issue 1**, `arc.get().field.method()`: `issue1_ref_projection_method` runs 42. It calls `load` and `store` on an
  `AtomicBool` field through the chain and checks that the store reached the shared value. §3.6 auto-borrows the
  receiver. Fixed in 0.31.88 (`92e553a8`); the related defect where the store went to a temporary was fixed in 0.31.90
  (`2c4cbd63`).
- **Issue 3**, `conc.sleep` returning at once: `issue3_sleep_after_connect` runs 42 in both lanes. Main opens a
  loopback TCP connection, does five write/read exchanges, and after each one sleeps 300 ms with the connection still
  open. Every sleep measured 300 ms. The spec does not state a tolerance; the program accepts 290 ms or more. Fixed in
  three steps: 0.31.83 (`c2839ebe`, timer registered twice), 0.31.86 (`72de3006`, the same in timed I/O) and 0.31.89
  (`4b14dc8c`, stale wake token after a direct resume, which `doc/history.md` identifies as this report). 0.33.32 made
  `sleep` re-check the clock after an early wake.
- **Limit:** no MariaDB server or driver was used. The loopback program reproduces the shape described in
  `doc/history.md`, and I did not run it against the pre-fix compiler, so I have not shown that it would have failed
  there. The in-tree `conc_sleep_after_fast_io_direct_resume` fixtures are recorded as failing 5/5 before that fix.

LANGUAGE_BUG: no longer. No follow-up.

## 5. Default fiber stack size: sizing data; 256 KiB held every normal-lane sample, not every debug-lane sample

**Method.** `stackpaint.c` is an `LD_PRELOAD` shim. It recognises the runtime's stack mappings by size, fills the
usable range with `0xA5` before the fiber first runs, and at `munmap` or process exit scans from the low end for the
first changed byte. The number is bytes written: a reserved but untouched tail of the deepest frame is not counted.
`measure.sh` also searches, without the shim, for the deepest JSON document each operation survives. Compiler and
stdlib are the source commit; "debug" means built with `DRIFT_DEBUG=1`.

**What the samples cover.** `json_ops` generates one document shape: a single chain of alternating arrays and objects
around one number, with no siblings, long strings or wide containers. The peak is for the whole spawned task, which
builds the text, sets up the parser configuration, parses, runs the named operation and drops the values. It is not
the cost of the named operation alone. The figures are observed peaks for these inputs, not bounds on all inputs.

The 256 KiB default (262144 bytes) applies to spawned fibers. The root fiber that runs `main` has 8 MiB
(`thread_runtime.c`), so for programs that do their work in `main` the figure is the root fiber's use.

| Workload | Fiber | Normal, bytes (% of 256 KiB) | Debug, bytes (% of 256 KiB) |
|---|---|---|---|
| `service_handler`: TCP, JSON, regex, log, JSON encode | spawned | 6,952 (3%) | 119,408 (46%) |
| `json_ops` parse, depth 1 | spawned | 5,352 (2%) | 118,523 (45%) |
| `json_ops` parse, depth 128 | spawned | 18,736 (7%) | 118,523 (45%) |
| `json_ops` encode, depth 128 | spawned | 28,088 (11%) | 118,523 (45%) |
| `json_ops` `encode_canonical`, depth 64 | spawned | 52,912 (20%) | 235,019 (90%) |
| `json_ops` `encode_canonical`, depth 128 | spawned | 104,112 (40%) | **overflow, exit 139** |
| `json_ops` `clone_deep`, depth 64 | spawned | 53,328 (20%) | 184,752 (70%) |
| `json_ops` `clone_deep`, depth 128 | spawned | 104,528 (40%) | **overflow, exit 139** |
| `std_net_tcp_stress_connections` (501 fibers) | spawned | 4,360 (2%) | 5,576 (2%) |
| `std_regex_stress_compile_growth` | root | 13,312 (5%) | 139,060 (53%) |
| `std_regex_stress_adversarial` | root | 4,936 (2%) | 70,248 (27%) |
| `std_json_canonical` | root | 8,328 (3%) | 117,408 (45%) |
| `std_log_context_nested_scopes` | root | 6,088 (2%) | 9,608 (4%) |
| `std_crypto_chacha20_poly1305_vectors` | root | 4,744 (2%) | 13,208 (5%) |
| `codec_gzip_round_trip` | root | 4,168 (2%) | 5,320 (2%) |
| `treemap_remove_cases` | root | 4,872 (2%) | 9,160 (3%) |

Deepest `json_ops` chain document that survives on a default fiber (`max_depth = None`; every overflow is a bare exit 139):

| Operation (each includes the parse and the drop) | Normal | Debug |
|---|---|---|
| parse | 1917 | 340 |
| encode | 1253 | 340 |
| `encode_canonical` | 325 | 71 |
| `clone_deep` | 325 | 92 |

**Reading it.**
- Normal lane: the service handler sample used about 7 KB. The highest peak observed in the `json_ops` cases within the
  default depth limit (depths 1, 32, 64 and 128) was 104,528 bytes, 40% of the stack, for `clone_deep` at depth 128;
  `encode_canonical` was close behind at 104,112. Both recurse per level. Other accepted shapes were not measured
  and could use more.
- Debug lane: all four sampled parse runs (depths 1, 32, 64 and 128) peaked at 118,523 bytes for the whole task. The
  equal figures show that, for this shape, something other than nesting depth set the peak; I did not isolate which
  step. Unbounded parsing does fail at depth 341, so depth matters further out.
- Debug lane: `encode_canonical` and `clone_deep` overflow on the depth-128 chain, which the default `max_depth = 128`
  accepts. This is a crash on accepted input, seen in the debug lane only. It is the same class of defect as the
  recursive-parser overflow fixed in 0.33.90, whose regression test covers parsing only.
- User recursion on top of these figures is not covered, and code called through FFI gets whatever is left.

**Verdict: STILL OPEN as a sizing decision; LANGUAGE_BUG: no for the default itself, yes for the debug-lane JSON
overflow** (a crash in stdlib code: `stdlib/std/json/json.drift`, `_clone_deep_impl` and the canonical encoder; frame
sizes from `lang/codegen/llvm/llvm_codegen.py`). The spec sets no stack size.

**Follow-up Job.** (1) Make `encode_canonical` and `clone_deep` iterative, as the parser already is, and extend
`test_std_json_deep_input_fiber_no_signal.py` to them in both lanes. Tier: medium; compiler minor; no ABI bump.
(2) Owner decision: raise the default for `DRIFT_DEBUG=1` builds only, or leave it and document it. From the
per-level cost at depths 64 and up (about 3.5 KB for `encode_canonical`), a depth-128 chain would need roughly
460 KB in the debug lane, so 512 KiB would hold it with little to spare; that is an extrapolation, not a measurement, and only for this shape.
I would do (1) and leave the normal default at 256 KiB. The queued `finding-fiber-stack-overflow-diagnostics` would make such a
crash name its cause.

## New findings met on the way (not in the brief; not fixed)

All observed on the source commit; repros are in `repros/1-boxed-callback-captures/`. Each needs its own finding.

- **N1. A function can return a variant holding a reference to its own local.** `b_general_variant_ref_return` and
  `b_general_optional_ref_return` (`fn make() -> Optional<&Handle> { val h = ...; return Optional::Some(&h); }`)
  compile and return garbage instead of 42. LANGUAGE_BUG: yes. Suspected: the return-escape checks in
  `type_checker.py`. Best fixed with 1b.
- **N2. `Array.push` is not checked against live element borrows.** `x_array_push_while_borrowed` compiles and returns
  0 instead of 42 after the array reallocates. `x_control_push_via_fn`, the same mutation through a `&mut Array<Int>`
  parameter, is rejected. LANGUAGE_BUG: yes. Inferred: the built-in Array methods in `checker/call_resolver.py` record
  the receiver by value with no `&mut` mode, so `borrow_checker_pass.py` takes no loan for it. The other mutating
  built-ins on that list (`insert`, `clear`, `reserve`, ...) probably share it; I tested only `push`.
- **N3. A struct with a destructor is copied by a bare read when its fields are scalars or `String`.**
  `x_destructible_scalar_struct_copied`: one value constructed, `destroy` runs twice. §4.2 uses `struct File { fd: Int }`
  as its example of a type that must not be copied this way. LANGUAGE_BUG: yes. Observed: the type satisfies
  `require T is shareable.ConstShare` and not `require T is core.Copy`. Inferred: `const_share_synth.py` derives
  `ConstShare` from the fields without excluding types that implement `Destructible`, and the checker then duplicates
  the value implicitly. This is the most dangerous of the three: a file-descriptor wrapper has exactly this shape.

## Verification

- Repros: every program was built and run on the source commit; full output in the two `results.txt` files.
- After the first review `run-all.sh` was changed to run and print root-relative commands, and all 48 runs of items 1-4
  (38 normal, 10 debug) were repeated with it. Apart from the headers, the output is identical to the first recording.
  Item 5 was not re-measured; only its interpretation changed.
- `lang/tests` files were not run; the verdicts rest on the repros. Fixtures named in item 5 were built and run only to
  measure stack use, without comparing their expected output.
- No sanitizer or valgrind lane was run and none is needed for these verdicts. To see the memory errors directly, the
  owner can append `--sanitize address` to a repro command, for example
  `sh work/finding-open-bug-recheck/repros/run.sh work/finding-open-bug-recheck/repros/1-boxed-callback-captures/a2_write_while_borrowed_in_body.drift --sanitize address`.
- Gate: `sh tools/baton/verify.sh`; the log and counts are attached to the handoff.

## Summary

| Item | Verdict | Repro path (`repros/`) | LANGUAGE_BUG | Proposed follow-up |
|---|---|---|---|---|
| 1. Boxed-callback capture gaps | STILL OPEN (1a, 1b, 1c) | `1-boxed-callback-captures/` | yes | Three Jobs: borrow-check lambda bodies; reference-containing types in escape checks (with N1); reject by-value reads of non-Copy fields. Each a compiler minor, no ABI bump |
| 2. Require-bound `&T` dispatch | BY DESIGN (§6.7) for dispatch and let-position widening; STILL OPEN for generic impl targets | `2-require-bound-dispatch/` | no; yes for the generic-target crash | Owner rules on §6.7 vs §6.16.1 and on generic targets; then one Job: support them or reject the header |
| 3. Throw-only lambda with return type | FIXED in 0.34.2 (`53c9f385`), with the §22.1.1 wording flagged for clarification; arm-binder capture in 0.33.4 (`fbebc574`) | `3-throw-only-lambda/` | no longer | no code Job; owner clarifies §22.1.1 |
| 4. maria-client v1 blockers | FIXED: Issue 1 in 0.31.88 and 0.31.90, Issue 3 in 0.31.83, 0.31.86 and 0.31.89 (checked on loopback, not MariaDB) | `4-maria-v1-blockers/` | no longer | none |
| 5. Default fiber stack size | STILL OPEN as a sizing decision: highest normal-lane peak observed in the samples is 104,528 bytes (40% of 256 KiB); in the debug lane `encode_canonical` and `clone_deep` overflow on the depth-128 sample | `5-fiber-stack/` | no for the default; yes for the debug-lane overflow | Make both operations iterative; keep 256 KiB in the normal lane; owner decides on a larger debug default |
