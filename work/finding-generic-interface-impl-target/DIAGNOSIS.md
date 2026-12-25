# Generic interface implementation headers · diagnosis for Job 00R

**Observed** on `9f5ba89a242d4b0a9bc8868929fd5c590dbd54a6` (Drift 0.40.0, runtime ABI 23, worker CPython 3.15.3). All four reported cases still reproduce. This is research on that revision. Recheck against the implementation base.

**Confirmed · LANGUAGE_BUG.** The checker can authorize an owned conversion with no implementation for its source type. LLVM cannot emit the required vtable. A borrowed conversion fails earlier with a misleading overload error. The common defect is admission of the header. A check only in `validate_interface_impls` misses the first CLI pass, including the failing borrowed call. Reject once per header, before any function body can use it, in both source and package paths.

**Confirmed · decision.** The owner’s 2026-12-24 ruling in `FINDING.md` and the scope in `JOB.md` select header rejection. `doc/design/drift-lang-spec.md` §6.4 describes concrete implementers and permits implementations in any module. It gives no rule for applying a parameterized implementation to a family of targets. §6.5 covers interface values, §3.6 permits coercion borrows at calls and §6.7 addresses interface bounds. The ruling concerns the binder on `implement`. A closed `implement I<Int> for X<Int>` remains valid. No spec change is needed here.

## Observed · reproduction

From the repository root in the worker image, with a fresh writable `TMPDIR`, run the following in Bash without `errexit`. The appendix contains the complete combined output, including the traceback. The checkout here was `/output`.

```sh
export DRIFT_TMP_ROOT="$TMPDIR/drift-tmp" DRIFT_RUNTIME_BUILD_ROOT="$TMPDIR/build" PYTHONPATH=.
p=/opt/drift-venv/bin/python3
r=work/finding-open-bug-recheck/repros/2-require-bound-dispatch
t="$TMPDIR/gi"
mkdir -p "$DRIFT_TMP_ROOT" "$t/empty"
for name in f_generic_impl_target g_generic_impl_owned c_iface_bound_ref_widens e_let_position_widening; do
    echo "$name"
    "$p" -m lang.driftc.driftc --dev --stdlib-root stdlib "$r/$name.drift" --entry main::main -o "$t/$name"
    echo "rc=$?"
done
```

| Case | Header or use | Actual failure, all compiler exits 1 |
|---|---|---|
| f | `implement<T> Speaker for Box2<T>` at 8:1, `use_ref(&d)` | 16:16, `E-AUTO-6f199ea3`, no overload, note denies `Box2<String>` implements `Speaker` |
| g | Same header at 8:1, `val s: Speaker = move d` | Uncaught `NotImplementedError: interface impl not found for interface value` at `llvm_codegen.py:7601` |
| c | Concrete `Dog` impl, `require T is Speaker`, `use_ref(x)` | 13:70, `E-AUTO-75ac2a33`, note denies `T` implements `Speaker` |
| e | Concrete `Dog` impl, `val s: &Speaker = &d` | 14:2, `E-AUTO-8f971a82`, `initializer type 'Ref' does not match declared type 'Ref'` |

### Minimal failure

The first input keeps the target form `X<T>`. The second reduces even the target to a type parameter. Neither needs methods, a dispatch, a string, a named move, or a standard library.

```sh
cat > "$t/empty.drift" <<'DRIFT'
module main;
interface I {}
struct X<T> {}
implement<T> I for X<T> {}
pub fn main() nothrow -> Int { val i: I = X<type Int>(); return 0; }
DRIFT
cat > "$t/min_boundless.drift" <<'DRIFT'
module main;
interface I {}
implement<T> I for T {}
pub fn main() nothrow -> Int { val i: I = 7; return 0; }
DRIFT
"$p" -m lang.driftc.driftc --dev --stdlib-root "$t/empty" "$t/empty.drift" --entry main::main --json
for name in empty min_boundless; do
    "$p" -m lang.driftc.driftc --dev --stdlib-root "$t/empty" "$t/$name.drift" --entry main::main -o "$t/$name"
    echo "rc=$?"
done
```

The first compiler invocation exits 0 and prints `{"exit_code": 0, "diagnostics": []}`. Each `-o` invocation emits the exact traceback under g below and `rc=1`. Replacing `-o "$t/empty"` with `--emit-ir "$t/empty.ll"` also gives that traceback. Replacing the body with `return 0;` allows the program to link and exit 0. The empty root isolates the small cases. The four original inputs above use the real stdlib.

## Observed · extent and controls

These are independent programs. For the method-bearing cases use this common source, substituting the declarations and body in the tables. In the tables `x` denotes the value constructed below and `take` is declared only for the call cases. Use the same empty-root `-o` command as above and run each successfully linked binary. “Vtable crash” means the exact exception in g. “Runs” gives the **program** exit after compiler exit 0. Errors and crashes have compiler exit 1.

```drift
module main;
interface I { fn f(self: &Self) nothrow -> Int; }
struct X<T> { pub v: T }
implement<T> I for X<T> { pub fn f(self: &X<T>) nothrow -> Int { return 42; } }
fn take(i: &I) nothrow -> Int { return i.f(); }
pub fn main() nothrow -> Int { val x = X<type Int>(v = 1); return take(&x); }
```

| Header variation | Observed result |
|---|---|
| Ordinary header unused, two different generic headers for `I` and `J`, or `implement<T,U> I for X<T,U>` | Each runs 0 with `return 0;` |
| `X<T>` a variant, target `T`, or target `&X<T>` | Each runs 0 unused. For the reference target `self: &X<T>` works, `self: &&X<T>` gets a receiver error |
| `implement<T> I for X<Int>` with unused binder, or `implement<T> I<T> for X<Int>` | Both run 0 unused. Testing only whether the target contains a type variable misses both |
| `implement<T> I<T> for X<T>`, including an empty implementation of a methodless interface | Empty unused form runs 0. Owned `I<Int>` crashes, borrowed `&I<Int>` fails overload resolution. Owned also crashes with a fixed `I<Int>` in the header |
| `interface I<A>` with missing or excess arguments in `implement<T> I` or `implement<T> I<T,T>` | Both run 0 unused |
| `require T is A` on the header, empty trait `A`, no `A` impl for `Int` | Runs 0 unused, vtable crash for owned conversion. Also crashes with `require T is core.Copy` and `Int` using `import std.core as core;` and `--stdlib-root stdlib` |
| Missing required method | Check only succeeds. Full compile gives `E_INTERFACE_METHOD_MISSING` on the header |
| Two source modules, `import api as a; implement<T> a.I for X<T>` | Runs 0 unused. A local `type J = I; implement<T> J for X<T>` instead gets “unknown trait” for `J` |
| Omit the binder, `implement I for X<T>` with no declaration of `T` | Runs 0 unused, owned `X<Int>` reports no implementation. Bare `X` with `self: &X` gives a receiver error. These spellings have no impl parameters |

| Use with the original generic header unless specified | Observed result |
|---|---|
| `x.f()` directly, or a separate concrete `Y` implementing `I` converted to `I` | Each runs 42 |
| `val i: I = X<type Int>(v = 1)`, mutable `var i`, or `fn make() nothrow -> I { return X<type Int>(v = 1); }` called by main | Vtable crash. Check only accepts the `val` |
| Method `a.take(move x)` where `implement A` defines `take(self: &A, i: I)` | Vtable crash. Removing the generic header gives a clean missing-impl error |
| Free `take(move x)` for `take(i: I)`, or `take(x)` for `take(i: &I)` | No matching overload, args `[X<Int>]`. The free owned call stops before argument coercion |
| `take(&x)`, existing `val r = &x; take(r)`, `&mut x` to shared or mutable parameter | No matching overload plus missing-impl note. The shared case has the same message with the header removed |
| `val i: &I = &x` | `Ref` vs `Ref`. A reference return from `&X<Int>` to `&I` with a **concrete** impl produces the analogous return message |
| `struct K { pub i: I }`, positional `K(x)` or named `K(i = x)` with fresh constructor expressions | Both vtable crash |
| Generic `take<A>(x: &A) ... require A is I` or `conc.arc(X<type Int>(v = 1)).as_interface<type I>()` with `std.concurrent as conc` and real stdlib | Both `E_REQUIREMENT_NOT_SATISFIED` at the call |
| **Unrelated** `val i: I = 7` | Vtable crash. Deleting only the generic header restores `'Int' does not implement interface 'I'`. With the header present, converting 7 to a different `J` also gives a normal error |
| Replace with `implement I for X<Int>` or `implement I<Int> for X<Int>` | Borrow, then move into the matching interface and dispatch both ways. Both programs run 42. `X<String>` to `I` with only the first impl fails cleanly |
| Generic trait with `use trait I;`, generic inherent block, both together | All run 42, including a program summing trait method 40 and inherent method 2 |

### Controls that limit the diagnosis

**Observed.** These separate failure paths survive removal of the generic header. They matter when changing the LLVM guard.

| Control without any `implement<T>` | Result |
|---|---|
| Only `implement I<Int> for X<Int>`, request `I<String>` | Borrowed call rejects cleanly. Owned local still vtable crashes. `val i: I<Int> = 7` with no impl also crashes |
| `K(i = 7)` with an `I` field and no impl | Same vtable crash |
| `var i: I = Y(); i = X<type Int>(v = 1);` with a concrete impl only for `Y` | Clang rejects the generated IR, struct where `ptr` expected |
| `variant V { Wrap(i: I) }`, `val v: V = Wrap(X<type Int>(v = 1));` | `NotImplementedError` reporting `ConstructVariant field 0 type mismatch`, struct vs `%DriftIface` |
| `val a: Array<I> = [X<type Int>(v = 1)];` | `E_ARRAY_ZST_UNSUPPORTED` |

**Open.** The last three failure modes persist with the generic header restored. The escaping internal failures are additional LANGUAGE_BUG evidence. They do not establish a missing generic vtable. Assignment, variant payloads and array element typing need independent investigation. No change to their acceptance is implied by 00R.

### Package boundary

**Observed.** I used the local `publish_v1_pkg` fixture helper in `lang/tests/driver/pkg_test_helpers.py:190–321` and the A/B/C layout of `test_ref_to_interface_pkg_topology.py`. These are real local package builds with test trust material. A declares `I`, B imports A and implements it, C imports both. The following reproduces the package setup in a fresh directory using the shell variables above.

```sh
d=$(mktemp -d "$TMPDIR/pkg.XXXXXXXX")
"$p" - "$d" <<'PY'
import json, sys
from pathlib import Path
from lang.driftc.packages.cert_claim_v1 import DepGraphEntry
from lang.tests.driver.pkg_test_helpers import publish_v1_pkg
d = Path(sys.argv[1])
root, store, trust = d/'pkgs', d/'trust.json', {}
def build(name, text, **opts):
    folder = d/name
    folder.mkdir()
    src = folder/(name+'.drift')
    src.write_text(text)
    info = publish_v1_pkg(lib_dir=folder, src_files=[src], package_id=name, package_version='0.0.1', dest_pkg_root=root, merge_into_trust=trust, **opts)
    store.write_text(json.dumps(trust))
    return info
a = build('api', '''module api;
export { I, take };
pub interface I { fn f(self: &Self) nothrow -> Int; }
pub fn take(i: &I) nothrow -> Int { return i.f(); }
''')
dep = DepGraphEntry(package_id='api', version='0.0.1', artifact_sha256=a['artifact_sha256'], source_content_id=a['sci'], author_kid=a['kid'], cert_kid=a['kid'], dep_kind='direct')
build('boxes', '''module boxes;
import api;
export { X, make };
pub struct X<T> { pub v: T }
implement<T> api.I for X<T> { pub fn f(self: &X<T>) nothrow -> Int { return 42; } }
pub fn make() nothrow -> X<Int> { return X<type Int>(v = 1); }
''', package_deps=(('api','0.0'),), dep_pins=(('api','0.0.1'),), package_root_overrides=[root], trust_store_for_build=store, cert_dep_graph=(dep,))
prefix = 'module main;\nimport api;\nimport boxes;\npub fn main() nothrow -> Int { val x = boxes.make(); '
for name, body in [('unused','return 0;'), ('borrow','return api.take(&x);'), ('owned','val i: api.I = move x; return i.f();')]:
    (d/('cross_'+name+'.drift')).write_text(prefix+body+' }\n')
PY
for name in cross_unused cross_borrow cross_owned; do
    "$p" -m lang.driftc.driftc --package-root "$d/pkgs" --trust-store "$d/trust.json" --dep api@0.0.1 --dep boxes@0.0.1 "$d/$name.drift" --entry main::main -o "$d/$name"
    echo "rc=$?"
done
"$d/cross_unused"
echo "program rc=$?"
```

| Position | Observed result |
|---|---|
| A and B package emission | Both succeed. B ships the unused invalid header at 5:1 |
| Source consumer of just A declares `implement<T> a.I for X<T>` using `import api as a;` and performs owned upcast | Vtable crash through the package codegen branch |
| C constructs `boxes.X<Int>` without conversion | Compiles and runs 0 |
| C borrows | Exit 1, `E-AUTO-e31f2fd0`, `'boxes.X<Int>' does not implement interface 'api.I'` at `<unknown location>:?:?` |
| C takes ownership | Exit 1, same exception at `llvm_codegen.py:7601` through `driftc.py:14363` |

## Confirmed · producer and consumer

All line numbers below refer to the source commit. Paths are relative to `lang/driftc/` except for LLVM.

1. **Header representation.** `parser/grammar.lark:208` shares the production across inherent, trait and interface blocks. `parser/parser.py::_build_implement_def:1856–1876,1923–1931` stores the binder names, optional left type, target, requirement and location. `parser/__init__.py::_lower_parsed_program_to_hir:6211–6266,6332,6533` produces `ImplMeta` (`impl_index.py:34–45`), including `impl_type_params`, `trait_expr`, `target_type_id` and `loc`, even with zero methods. `parse_drift_workspace_to_hir:4616–4624,4664–4666` puts the list in `module_exports[mid]["impls"]`. A known interface can have `trait_key=None`, just like an inherent block. Imported metadata can give the same interface a real trait key.
2. **Two checking paths.** `driftc.py::_run_compile_cli:12333–12375,12500–12507,12808–12824` initializes the checker, validates schemas and trait implementations and attaches external metadata. It never calls `validate_interface_impls` directly. `check_function` runs at 12935, with the error exit at 12966–12980. Check-only success returns at 14067–14070. Full source builds reach `compile_to_llvm_ir_for_tests` at 14392, then `compile_stubbed_funcs` at 8971. Package emission and consumption call the latter at 13368 and 14132, respectively. It collects exported impls and calls `validate_interface_impls` at 4220–4232. A consumer can reuse already typed bodies at 4313–4317. Adding a diagnostic only at 4228 would come too late for f and check-only builds.
3. **The faulty relation.** `type_checker.py::TypeChecker.validate_interface_impls:1895–1937` resolves the left side with available impl parameter IDs and records the relation before schema/method validation. It never rejects an impl binder on an interface. Separately, `_ensure_iface_impl_relation:1868–1893` lazily seeds from both source exports and `external_impl_metas`. Both invoke `_record_iface_impl_relation:1832–1866`. A concrete impl contributes canonical interface and target keys, retaining exact generic interface instances. A parameterized impl contributes **only the interface base** to `_iface_generic_impl_bases` (initialized at 848–863). No target, substitution, applicability result or proof of its `require` accompanies that entry.
4. **Owned sites.** Within `TypeChecker.check_function`, `type_stmt` for `HLet` at 12923–12952, `_type_return_value` at 12691–12721 and `_apply_autoborrow_args` at 3660–3694 all bypass the missing-pair error for that base. The method resolver calls the latter at `checker/call_resolver.py::resolve_method_call:4135–4151`. Free calls first filter candidates via `_args_match_params` (`type_checker.py:3311–3346`), which explains the different free-call result. Direct method lookup can use the method registry or `GlobalImplIndex` (`call_resolver.py:3107–3135`, `impl_index.py:84–115`) without constructing an interface value.
5. **Borrowed sites.** `_args_match_params:3343` calls `_borrowed_iface_view_target:3215–3257`. It needs a matching pair and compatible mutability. A deferred base cannot supply either pair lookup at 3253–3254. The resolver never reaches the success mark at 3700–3708 for f. `checker/call_resolver.py::resolve_call_expr` uses `_resolve_free_call_with_require_local:7181,7389–7401,7508–7525`. Its `_iface_ref_widen_hint:115–160` infers a missing implementation from the reference shapes alone. It also makes that claim about the type variable in c. A second hint exists in `type_checker.py::_overload_mismatch_hint:6405–6446` with callers at 6632 and 6883.
6. **Recorded coercion to LLVM.** `record_iface_coercion` and `record_borrowed_iface_coercion` store node IDs at `type_checker.py:6970–6974`, copied into `TypedFn` at 14455–14456. `driftc.py:6381–6388` passes them to `stage2/hir_to_mir.py::HIRToMIR.lower_expr:2742–2809`. A concrete owned source emits `ConstructIfaceValue`. Interface-to-interface uses `IfaceUpcast` and a successful borrowed call uses `ConstructIfaceBorrowed`. `lang/codegen/llvm/llvm_codegen.py::lower_module_to_llvm:489` installs `_build_interface_impl_index:373–405`, which explicitly skips every impl with parameters at 391–392. `_iface_impl_index_key:354–370` requires the exact canonical instance and value. `_FuncBuilder._lower_instr:3564` calls `_lower_construct_iface_value:7786–7789` then `_ensure_interface_vtable:7582–7601`. A missing method map raises before slot iteration, even for the empty interface. Borrowed views (7752–7763) and Arc views (7995 via 7709–7715) share this lookup.
7. **Packages.** `driftc.py::_encode_impl_headers_for_module:2403–2463,2478–2509` and its caller at 13645 preserve the type parameters, left identity, target, constraint, methods and span. `_collect_external_trait_and_impl_metadata:2665–2737,2824–2838` reconstructs them at the call at 11642. External impls reach the checker at 12505 and are added to combined codegen exports at 14345–14365, after checking. The same index skip still applies. A raw header rejection in the parser would miss these external records. The package branch handles `AssertionError` at 14383 and the source branch handles `BuildInfoError` at 14412. Neither handles this `NotImplementedError`.

### Evidence for the causal split

**Observed.** A read-only Python line trace of the small programs gave the following states. The trace used `--emit-ir` with an empty stdlib root, also for the signed package consumer.

| Case | Checker state and next event |
|---|---|
| Owned `X<Int>` | At `type_stmt:12952` the pair set was empty and the deferred set was `{'__local__::main.I'}`. Node 3 was marked in both checks. LLVM skipped the impl at 392, then requested `(__local__::main.I, __local__::main.X<Int>)` from an empty index |
| `take(&x)` | Identical sets at 3256, followed by `call_resolver.py:7525` and `_iface_ref_widen_hint`. No `validate_interface_impls` call |
| Concrete `implement I for X<Int>` | That exact pair was present and the deferred set empty |
| Consumer C | Decoded B's `['T']`, `TraitKey(package_id='api', module='api', name='I')` and line 5, column 1, file absent. Deferred `api::api.I`, then requested `(api::api.I, boxes::boxes.X<Int>)` from an empty index |

**Inferred.** The loss of the target when recording a base explains the unrelated-`Int` result. Deferral acts as unconditional permission to record the conversion. No later stage specializes the missing implementation. The package trace rules out dropped binder metadata as the cause of this crash.

**Confirmed · neighboring paths.**

- `traits/world.py::build_trait_world:714–725,839–859` indexes local interface impls separately. `traits/linked_world.py::merge_trait_worlds:342–376` also classifies imported interfaces. `traits/solver.py::prove_is:380–424` skips generic and conditional impls and requires an exact target. This is a separate proof for requirements. It cannot repair an owned coercion. `stdlib/std/core/arc.drift:317` still uses `require T is I` on this commit.
- e reaches `type_stmt:12953–12979` and `_slot_type_mismatch_message:4326–4335`. The fallback prints `.name` twice. The lookalike diagnostic at 12905 is in the interface-to-interface branch, unreachable for two references. The return site at 12735 shares the helper.
- Three owned checks independently bypass verification for **instantiated interfaces** at 3672, 12702 and 12934. `checker/call_resolver.py::resolve_struct_ctor:1971–1982,2026–2037` can record concrete-to-interface conversions without a pair check. These explain the first two controls above. `type_checker.py:13135–13207` handles reference-to-value assignment, `12193–12243` checks array elements, and LLVM checks variant payload shape at `llvm_codegen.py:3712`. Those are separate from the three deferred-base checks.

## Confirmed · refactor trigger ruling

**None fires** in `doc/refactor_triggers.md`. The failed proof concerns header eligibility and a missing method map. No new escape rule, loan analysis or borrow-conflict provenance is involved (27, 559). No serialized discriminator collision, field loss or format change was found (156, 221). There is no raw write, additional implicit consume, capture misroute, String/Arc cleanup failure, FFI leak or unregistered-local lifetime issue (271, 335, 582, 914, 954). The String/Arc unification entry at 758 is closed. The integer and empty-interface cases isolate the failure before execution. No broader refactor or ownership conformance matrix follows.

## Proposed · implementation boundary

1. **One checker policy with two entry points.** In `type_checker.py` classify a header as prohibited when `impl.impl_type_params` is nonempty, `impl.trait_expr` is present and its resolved nominal head is an interface. Use the declaring module on the expression (otherwise `impl.def_module`) and `TypeTable.get_interface_base` (`core/types_core.py:1197–1202`), with resolved alias/instance identity where appropriate. Keep actual traits and inherent impls out. Do not infer the kind from `trait_key`, the presence of type arguments, receiver shape, or the first method. `core/type_resolve_common.py::resolve_opaque_type:125–147,149–187` can yield Unknown for missing/wrong arity, so look up the declared interface head even for malformed applications. Keep unknown names on their existing diagnostic path.
2. **Reject before checking uses.** In `driftc.py::_run_compile_cli`, once nominal identities and external metadata are available (e.g. after 12507, before 12723), run that checker on source `module_exports` impls and `external_impl_metas`. Collect one error per offending header and return through the normal text/JSON diagnostic path before body checking. Appending to `type_diags` and proceeding to 12935 allows cascades. Reuse the check for direct `compile_stubbed_funcs` callers before 4220 and before any function checks. Respect its checked/SSA return shapes (5987–5992, early `CheckedProgramById` example 8950–8959). Avoid double reporting across passes or merged module lists. Package-local impl IDs alone are not globally unique (2820–2823).
3. **Diagnostic.** Use `_tc_diag` with phase `typecheck`, stable code such as `E_GENERIC_INTERFACE_IMPL` and `impl.loc`. Suggested wording is “Interface 'Speaker' requires a concrete implementation. Implement it for a specific type such as `Box2<String>`, or use a trait for a generic implementation.” Prefer omitting the example if a valid concrete type cannot be inferred. For an already built dependency, identify its package/module and the header position available in metadata. Both `_diag_to_json` and `_diag_label` (9232–9250, 9268–9293) otherwise attribute a line without a file to the consumer. Reject new invalid producers before writing a package.
4. **Remove the deferral.** Delete `_iface_generic_impl_bases`, its insertion, all three membership conditions and the stale comments. Keep generic headers out of the exact pair set even if an internal caller bypasses validation. Retain lazy seeding of concrete source and external pairs and preserve exact generic instance keys. Do not widen borrowed locals, synthesize generic vtables or change trait applicability, callback handling, MIR shape, ownership or ABI.
5. **LLVM invariant.** Keep the exact index and legitimate skips for generic traits. Replace the raw missing-map exception in `lang/codegen/llvm/llvm_codegen.py:7599–7601` with a contextual internal invariant only behind checker rejection. Do not delete the lookup or substitute a dummy impl. A bare assertion alone would still escape on the source path. Cover both driver branches under Rule 2 with a contextual internal compiler error for an actual broken invariant. Include source span, expression, both canonical keys and issue reporting guidance. The independent controls show why global unreachability cannot be assumed. Track missing proof for instantiated interfaces and constructor slots separately if outside 00R. A future shared exact-pair check must preserve valid closed instances and callback special cases.
6. **Diagnostics and interaction.** Recheck c after the traits-only `require` job. §6.7 calls interface bounds invalid while §6.16.1 item 2 still describes the Arc intrinsic using such a bound. That job owns the distinction and the solver/Arc migration. If c already stops at the bound, retain that single error. Otherwise suppress the unsupported negative claim for type-variable sources in both hints, explain the concrete proof needed for widening and retire the “cannot prove ... yet” text. For e use `_pretty_type_name` (1071–1119) on both full types in the shared mismatch fallback, or render references as `&Dog` and `&Speaker` with mutability. Preserve the special non-Copy advice and test the return case too. Coordinate with 0.40 ConstShare changes to this helper and with reference escape checks. The 0.41 ownership-keyword job touches bindings, so keep parser syntax and keyword rules unchanged.
7. **Version.** The eventual rejection is user-visible. Follow the owner's 0.40.0 minor batch and extend `doc/history.md` with migration to closed implementations or generic traits. Recheck the release base before landing. `lang/versions.py` already says 0.40.0 / ABI 23. This research changes neither. No runtime boundary or package representation change is proposed.

## Observed · estimated migration

A line-anchored scan used `(?m)^[ \t]*implement\s*<[^>{}]+>\s*([^{};]+?)\s*\{` on Drift and Python files, split the captured header before `require`, then checked `for` heads against declarations. This is a textual estimate. It can include docstrings or miss generated source.

| Corpus | Matched headers | Interface headers |
|---|---:|---:|
| `stdlib` (40 Drift files) | 68 = 28 inherent + 40 trait | 0 |
| `examples`, `tests`, `tools`, remaining `lang` outside `lang/tests` | 0 | 0 |
| `lang/tests` Drift (1,508 files) | 12 = 6 inherent + 6 iterator trait | 0 |
| `lang/tests` Python (861 files) | 56 text matches | 2 |
| `work` Drift | 2 | 2, f and g |

**Inferred.** Expect zero shipping source migrations. The two `Carrier` fixtures in `lang/tests/driver/test_require_interface_impl.py:375–434,442–499` already expect rejection but pin `E_REQUIREMENT_NOT_SATISFIED`. The traits-only job owns their rewrite. Check its replacement generic/conditional Arc tests for diagnostic precedence. The comment in `test_ref_to_interface_coercion.py:354` also assumes future deferral. Preserve existing positive coverage and coordinate any edits under the test-change rule. The downstream count in `FINDING.md` was not independently verified here.

## Proposed · regression plan for 00R

Add a new `lang/tests/driver/test_generic_interface_impl_target.py`. Pin the failures first on the implementation base. Embed small sources in the tests so they survive removal of the finding folders.

| Test | Required result after the fix |
|---|---|
| Header alone, empty interface, missing method, valid direct call, two distinct invalid headers | Check only and full driver both fail. One stable typecheck diagnostic per invalid header at `implement`, with the concrete-type rule and trait alternative |
| f and g, including `String`, plus integer temporary, method argument, owned return, constructor field, existing and mutable reference, unrelated `Int` | Run CLI subprocess in JSON and text modes with `-o` or `--emit-ir`. Assert nonzero, correct file and 8:1 for f/g, no use-site cascade, traceback, internal error, LLVM output or executable |
| Blanket, multi-parameter, constrained with real trait, reference/variant target, `I<T>`, `I<Int>`, unused binder and imported qualified interface | Same header error independent of use, target shape or method count. Exercise `compile_stubbed_funcs` directly too |
| Package boundary | Build A, invoke the underlying emit command for invalid B and assert its header error before any `.dmp` is written. Test source-owned and borrowed uses with A imported. Feed a decoded generic external `ImplMeta` through the shared checker with no source impl, including the no-file span. Test real A/B/C success using a concrete B |
| c and e | c has the traits-only clause error if landed, otherwise no false assertion about `T`. e stays rejected and names both full types. Also pin analogous reference-return wording and a real missing concrete implementation |
| Positive, linked and executed | Generic trait plus generic inherent method returns 42. Concrete `Dog` and `X<Int>` dispatch via both owned and borrowed values. Verify each result individually. Preserve two different closed interface instances, cross-module and cross-package dispatch, and the normal Arc positive |
| Negative controls | A plain missing concrete implementation, `X<String>` with only `X<Int>` implemented, and borrowing as the wrong interface instance still fail cleanly. Do not count an unrelated failure or nonzero exit alone as a passing negative |

Focused commands after those tests exist, in a disposable worker copy with the default runtime layout. The gate builds runtime archives beneath its own root, and the deploy tests read them there.

```sh
unset DRIFT_RUNTIME_BUILD_ROOT
export DRIFT_TMP_ROOT="$TMPDIR/drift-tmp" PYTHONPATH=.
sh tools/baton/verify.sh
/opt/drift-venv/bin/python3 -m pytest -q lang/tests/driver/test_generic_interface_impl_target.py lang/tests/driver/test_ref_to_interface_pkg_topology.py lang/tests/driver/test_ref_to_interface_coercion.py::test_generic_interface_cross_instance_rejected lang/tests/driver/test_ref_to_interface_coercion.py::test_generic_interface_owned_upcast_still_compiles lang/tests/driver/test_ref_to_interface_coercion.py::test_non_implementing_owned_upcast_clean_diagnostic lang/tests/driver/test_ref_to_interface_coercion.py::test_non_implementing_ref_arg_pretty_diagnostic lang/tests/driver/test_fat_arc_interface_views.py::test_happy_path_two_interfaces_dispatch
```

**Inferred.** The proposed fix rejects declarations before lowering and changes diagnostics. It has no memory-management component, so no additional memcheck or ASAN lane is indicated. If implementation starts changing interface storage or drop behavior, revisit that scope and the ABI ruling first.

## Observed · original output

Combined stdout/stderr and loop status for the first recipe, verbatim.

> ```text
> f_generic_impl_target
> /output/work/finding-open-bug-recheck/repros/2-require-bound-dispatch/f_generic_impl_target.drift:16:16: error: no matching overload for function 'use_ref' with args [Ref<Box2<String>>]; note: 'Box2<String>' does not implement interface 'Speaker', so 'Ref<Box2<String>>' cannot widen to 'Ref<Speaker>' (reference widening needs a concrete `implement` of that exact interface instance; `implement<T>` forms cannot prove a specific instance yet) [E-AUTO-6f199ea3]
> rc=1
> g_generic_impl_owned
> Traceback (most recent call last):
>   File "<frozen runpy>", line 201, in _run_module_as_main
>   File "<frozen runpy>", line 87, in _run_code
>   File "/output/lang/driftc/driftc.py", line 14683, in <module>
>     sys.exit(main())
>              ~~~~^^
>   File "/output/lang/driftc/driftc.py", line 9407, in main
>     return _run_compile_cli(argv)
>   File "/output/lang/driftc/driftc.py", line 3051, in wrapper
>     return fn(*args, **kwargs)
>   File "/output/lang/driftc/driftc.py", line 14392, in _run_compile_cli
>     ir, _checked = compile_to_llvm_ir_for_tests(
>                    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~^
>     	func_hirs=func_hirs_by_id,
>      ^^^^^^^^^^^^^^^^^^^^^^^^^^
>     ...<16 lines>...
>     	},
>      ^^
>     )
>     ^
>   File "/output/lang/driftc/driftc.py", line 3051, in wrapper
>     return fn(*args, **kwargs)
>   File "/output/lang/driftc/driftc.py", line 9118, in compile_to_llvm_ir_for_tests
>     module = lower_module_to_llvm(
>     	mir_funcs,
>     ...<16 lines>...
>     	provenance_build_info=provenance_build_info,
>     )
>   File "/output/lang/codegen/llvm/llvm_codegen.py", line 569, in lower_module_to_llvm
>     mod.emit_func(builder.lower())
>                   ~~~~~~~~~~~~~^^
>   File "/output/lang/codegen/llvm/llvm_codegen.py", line 2083, in lower
>     self._emit_block(block_name)
>     ~~~~~~~~~~~~~~~~^^^^^^^^^^^^
>   File "/output/lang/codegen/llvm/llvm_codegen.py", line 2809, in _emit_block
>     self._lower_instr(instr, instr_index=idx)
>     ~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^
>   File "/output/lang/codegen/llvm/llvm_codegen.py", line 3564, in _lower_instr
>     self._lower_construct_iface_value(instr)
>     ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^
>   File "/output/lang/codegen/llvm/llvm_codegen.py", line 7789, in _lower_construct_iface_value
>     vtable_name, slot_count = self._ensure_interface_vtable(instr.iface_ty, instr.value_ty)
>                               ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
>   File "/output/lang/codegen/llvm/llvm_codegen.py", line 7601, in _ensure_interface_vtable
>     raise NotImplementedError("interface impl not found for interface value")
> NotImplementedError: interface impl not found for interface value
> rc=1
> c_iface_bound_ref_widens
> /output/work/finding-open-bug-recheck/repros/2-require-bound-dispatch/c_iface_bound_ref_widens.drift:13:70: error: no matching overload for function 'use_ref' with args [Ref<T>]; note: 'T' does not implement interface 'Speaker', so 'Ref<T>' cannot widen to 'Ref<Speaker>' (reference widening needs a concrete `implement` of that exact interface instance; `implement<T>` forms cannot prove a specific instance yet) [E-AUTO-75ac2a33]
> rc=1
> e_let_position_widening
> /output/work/finding-open-bug-recheck/repros/2-require-bound-dispatch/e_let_position_widening.drift:14:2: error: initializer type 'Ref' does not match declared type 'Ref' [E-AUTO-8f971a82]
> rc=1
> ```
