# Should `Arc<T>` be allowed to hold a reference?

Research only: no compiler, stdlib, spec or test change. Source commit `2ab4d157` (compiler 0.41.0, ABI 23). Job 01W's code is not in this tree, so claims about it come from the brief.
Labels: **Observed** (ran it here), **Confirmed** (read in the code or spec), **Inferred**, **Proposed**, **Open**.
Spec = `doc/design/drift-lang-spec.md`. Probe names such as `h1_channel` refer to section 8.

## Recommendation

**Adopt, with four changes.**

1. **Say it with the trait the spec already has.** Spec §5.14.1 defines `Unborrowed` ("values contain no borrowed references or borrowed views") for "APIs [that] must store values indefinitely". The rule is "the value in an `Arc` is `Unborrowed`". The concept is not new; enforcing it is.
2. **Check it where a concrete `Arc<X>` appears, not with a written `require`.** Generic code needs no edits, and the package format does not change.
3. **Also cover the places where the type is erased.** The Arc check alone closes H1, but not the same bug through an interface value, `TypeBox` or the global/thread registry (all **Observed**, rc 134). Each needs its own check, listed in section 3.
4. **Fix the callback capture guard: it ignores `captures(share x)`.** Safe code can put a reference into a stored or spawned callback this way today (**Observed**, rc 134 and 139). A callback's type shows nothing of its captures, so the Arc check cannot catch it.

- **In-tree cost:** no working program is rejected (section 5).
- **Downstream cost:** none in the copilot's scan of `Arc` payloads. drift-web's `Arc<App>` **stays allowed**. That scan did not cover the registry, `type_box`, interface conversions or `share` captures; it should before adoption.
- **What users lose:** references in shared storage, also where the program would have been sound. Section 6 has the replacements.
- **Tried:** a scratch prototype of the share guard and the declaration check (section 4) rejects the bad probes and accepts the valid ones. The function-body, instance and other erasure checks were not prototyped.

Decisions for the owner are at the end of section 7.

## 1. Does the rule fit the language?

Yes. The spec supports it in four places. No section contradicts it, but one sentence of §5.14.1 is too strict for callbacks and needs rewording (section 2).

| Spec | What it says | Bearing |
|---|---|---|
| §1.3, §1.3.1 | `&x` is "temporary access only", no new owner. `share` creates a second owner; "drop runs when the last owner goes out of scope" | A borrow is tied to a scope. Shared ownership is not. |
| §4.12 | "Borrowed references are automatically invalidated at scope exit" | A reference in an `Arc` can still be read after that point |
| §4.3 | Duplicates may share storage only if it is `Frozen` and reference-counted; `Arc` owners "observe each other's writes" | This is what makes H1 possible: a write through one handle is seen by the other |
| §5.14.1 | `Unborrowed`: such values "may be stored indefinitely without capturing a borrow to shorter-lived data" | The proposed rule, almost word for word, but "not compiler-enforced in v1" |

- `drift-stdlib-spec.md:313-329` already declares registry `set`/`get` with `T: Unborrowed`. The code has no such bound (`runtime.drift:240`, `:292`).
- §22.2.3 already refuses to let a closure with borrowed captures be stored or returned.
- `ConstArc<T>` already follows the rule: it requires `T is Frozen`, and `&T` is never `Frozen` (`shareable.drift:36-41`). **Observed**: `f_constarc_view` is rejected.
- §5.10.1, §6.16 and §19 say nothing about references inside an `Arc`. **Nothing in the spec promises that `Arc<&T>` works.** None of their examples uses one.

**"Arc shares ownership past any one scope, so a borrowed reference inside contradicts its purpose": a fair reading**, with one limit. The spec states the premise (joint lifetime) but not the conclusion, so this is a new restriction, not a bug fix in the spec. An `Arc` that never leaves the borrowed value's scope is sound, and the rule rejects it too.

The compiler already leans this way. **Observed**: `core.arc(view)`, where `view` is a struct with a direct `&` field, is rejected today ("borrowed aggregate argument cannot flow through retaining parameter 'value' of 'arc'", probe `d_direct_view`). `Optional<&T>`, nested structs and generic helpers get through because that test looks one level deep (`type_checker.py:14613`).

## 2. What "holds a reference value" means

**Proposed definition.** A type holds a reference value if a value of that type can contain a `&U` or `&mut U`, found by following the type through everything it stores:

| Part of the type | Holds a reference? |
|---|---|
| `&U`, `&mut U` | Yes, whatever `U` is |
| Struct | If any field does, private fields included |
| Variant, `Optional`, `Result` | If any payload does |
| `Array<U>` and containers (`HashMap`, `Deque`, ...) | If an element, key or value type does |
| `Box<U>`, `Mutex<U>`, `Cell<U>`, `Arc<U>`, `ConstArc<U>` | If `U` does |
| `std.mem.RawBuffer<U>`, `std.mem.MaybeUninit<U>` | If `U` does. These two are the only types whose argument counts without a field showing it |
| Raw pointer `Ptr<U>` / `RawPtr<U>` | **No, whatever `U` is**, and a struct does not count for having one. Not a borrow (§15.6); reading or writing through it needs `unsafe` |
| Function type, `Callback2<&A, &mut B, R>` and other interface types | **No.** The types name what a call receives, not what is stored |
| Interface value whose concrete type holds a reference | The type cannot show it. Checked at the conversion (section 3) |
| Closure | If it captures by reference, or captures a value that holds one, by `move`, `copy` **or `share`**. Enforced at boxing for `move` and `copy` only (`E_ESCAPE_REF_CAPTURE`); `share` is a gap (section 3) |
| Type parameter that nothing stores (`Router<&Request>` with only callbacks) | **No** |
| `Handle<T>`, `RefToken<T>`, `AtomicHandle<T>`, `AtomicRef<T>`, `MpscQueue<T>` | No. They store a `Uint`; `T` is only a label (`sync.drift:98-150`) |
| Borrowed view made from a raw pointer (`ScopeGuard<T>`) | Yes, once it can be marked (01W ruling Q4). Until then nothing can see it |

`MutexGuard<T>`, `JsonCursor`, and the array, map and set iterators all have a `&` field, so they count.

**drift-web's `Arc<App>` is allowed.** `App` holds only `Callback2`/`CallbackThrow2`/`Callback3` values whose *parameters* are references. **Observed**: `p_webapp`, a model of it, compiles and runs, and the predicate answers "no reference visible".

**One difference from the spec text.** §5.14.1 calls a generic container `Unborrowed` only if "all type arguments are `Unborrowed`". Read literally, that rejects `Router<&Request>` and `MpscQueue<&T>`, which store no reference, and it says nothing about interface types. The definition above is narrower, so the spec sentence has to change (section 7).

**One difference from today's helper.** `TypeTable.contains_ref` (`types_core.py:2573`) is this definition except that it counts *every* type argument. It answers YES for `Arc<Router<&Request>>` where `Router<A>` has only a `Callback1<A, Int>` (**Observed**, `p_phantom`; the program is valid and runs). Used unchanged, it would reject the generic form of drift-web's design. The new check should count a type argument only for `RawBuffer` and `MaybeUninit`. So `Router<A>` with a `Ptr<Byte>` field next to its callbacks is also allowed (**Observed** with the prototype, `d_decl_ok`). `contains_ref` must keep its behaviour for its present callers: `test_type_table_contains_ref.py:159` and `test_ref_containing_capture_escape.py:159` pin it.

**What the raw-pointer row gives up.** A user container that keeps its `U` behind a `Ptr<U>` passes the check even when `U` is a reference. It can only be written with `--allow-unsafe`, and its author owns the duty. In this tree the only generic types with a `Ptr` field that mentions their parameter are `MutexGuard` (caught by its `&` field) and `ScopeGuard` (ruling Q4), so nothing here depends on the choice.

**Generics.** The test applies to the concrete type: `Arc<Slot<&T>>` and `shared<type &T>(..)` are judged after substitution. Inside a generic body `T` is unknown and nothing is reported.

**References that live forever.** Module constants have no storage (§3.9), so there is no `&` to one. The one exception is a reference obtained from the global registry, whose entries are never removed. **Observed**: `l_static_in_arc` puts one in an `Arc`, runs correctly, and would be rejected. Drift has no `'static` to express the difference. Workaround: register an `Arc<Cfg>` and share that.

## 3. Does an Arc check close the hole?

**It closes H1**, for `Arc` and for everything built on it. In the stdlib that is `Sender`, `Receiver`, `ChannelHalves` (`concurrent.drift:1059-1092`), `VirtualThread`, `Future` (`:416-446`) and `Condvar` (`:710`).

**It does not close the same bug elsewhere.** The other routes to the same storage through two handles that this research found (**Inferred** complete for safe code, from reading `stdlib/`):

| Route | Observed today | Closed by |
|---|---|---|
| `Arc<T>`, channel, user struct around `Arc` | `h1_channel` 134, `h1_user` 134, `w_same_clone` 134 | The Arc check |
| Interface value built from a struct holding a reference, stored in an `Arc` | `e_iface` 134; also without any `Arc`: `e_iface_noarc` 134 | **Needs a check at the conversion** |
| `TypeBox`: `type_box<T>` hides `T` behind bytes | `e_typebox` 134 | **Needs a check on `type_box`'s `T`** |
| `global_registry().set(..)`, `thread_registry().set(..)` | `g_registry` 134 (global; the thread registry has the same code) | **Needs a check on `set`'s `T`** |
| Callback capturing a reference by `move` or `copy` | Rejected (`e_callback`, `k_move_slot`) | Exists |
| Callback capturing it by **`share`** | `k_share_slot` 134; returned: `k_share_return` 139; spawned: `k_share_spawn` 134, `k_share_arc_spawn` 134 | **Needs the capture guard to include `share`** |
| `&Cell<T>` or `&Mutex<T>` held twice, no `Arc` | `s_cell_noarc` 134, `r_cell_alias` 134 | 01W's analysis, not this rule. **Open**: `r_cell_alias` makes the second `&Cell` inside a callee, so 01W should be tested on it |
| `Box<T>` | One owner, no second handle | Not needed |
| User type with raw memory and its own `Share` | `u_rawbuffer_user` 134, but only with `--allow-unsafe` | The author's duty; see below |

**The share gap.** `Pair` holds an `Arc<Int>` and an `Optional<&Array<Int>>`, and its `share` clones the one and copies the other. That is valid. `captures(share x)` then puts a `Pair` into the callback's environment, where only `Callback0<Int>` is visible.

- **Confirmed:** `share` is its own capture kind (`capture_discovery.py:466`). Both guards test only `MOVE` and `COPY` (`lambda_validate.py:131`, `borrow_checker_pass.py:597`). Lowering stores the result of `share` in the environment (`hir_to_mir.py:5986`), as §22.2.4 says.
- **Observed:** the same program with `captures(move x)` is rejected (`k_move_slot`), and no other check stops the `share` form.
- `k_share_arc_spawn` needs no user type: it shares an `Arc<Optional<&T>>` into a spawned thread. The Arc check closes that one. `Pair` needs the guard.
- **Proposed fix:** both guards also test `SHARE`, using the section 2 predicate rather than `contains_ref`. With `contains_ref`, sharing an `Arc<Router<&Request>>` into a callback, which works today (`k_share_router`), would become an error.
- **Observed** with that change in a scratch copy: the four `share` probes above are rejected with `E_ESCAPE_REF_CAPTURE`. The owned companion (`k_share_owned`), a callback that stays local (`k_share_local`) and `k_share_router` still run 42.
- This is a LANGUAGE_BUG today, with or without the Arc rule, and needs its own finding.

The registry already rejects a struct with a direct `&` field (e2e `struct_ref_field_registry_store_rejected`), so the intent is there; only the depth is missing.

**Why not put the rule on `Share`?** It would miss the bug and hit valid code:

- H1 never calls `share`. `channel` makes its second handle with `arc_inner.clone()` (`concurrent.drift:1186`), and `Sender` and `Receiver` are not `Share`.
- A type holding both an `Arc` and a `&T` may safely implement `Share`: the copy of the reference is an ordinary copy.
- Without `unsafe`, a user `Share` type can only share storage through an `Arc` field, so the Arc check covers its storage. A reference it carries *beside* the `Arc` is a matter for the capture guard, as above.

Unsafe container authors carry the duty, as they do for the rest of the safety contract. A usable `require T is Unborrowed` would help them later; it is not needed for this fix.

## 4. Where it goes in the compiler

**Proposed: a structural check on concrete types, at three points that exist already.**

1. **Function bodies as written**, at the end of `check_function`. For each type in the signature, bindings and expressions, look for a reachable `Arc<X>` where `X` holds a reference. `Sender<Optional<&T>>` reaches one through its private field, so the error lands on the user's `conc.channel<..>()` line. Recognise `Arc` as `is_arc_interface_view` does (`types_core.py:1271`: module `std.core.arc`, name `Arc`).
2. **Declarations**, beside `validate_no_recursive_value_types` (`driftc.py:12631`). Function bodies never mention an unused `struct Unused { a: core.Arc<Optional<&Int>> }`, so step 1 misses it (**Observed**: `d_decl_only` compiles today). The parser resolves the fields of non-generic structs and the arms of variants (`parser/__init__.py:6210-6232`); this pass runs once after that, over the finished type table.
   - It checks every struct field and variant arm field, and interface method signatures, which `validate_interface_schemas` already walks one line earlier. Trait method signatures and type aliases need the same test and have no such walk yet (**Open**: where).
   - In a generic declaration the parameters stay type variables, so only a reference written in the declaration counts: `Arc<Pr<T, &Int>>` is an error, `Arc<Optional<T>>` is not.
   - **Package producers:** the pass runs before the `--emit-package` branches (`driftc.py:12993`, `:13583`), so the producer gets the error and no package is written. In a consumer, declarations from packages have no source location (`StructSchema.decl_loc`) and are skipped. Step 1 or 3 still reports one the consumer uses.
   - The error points at the declaration and names the field, because the type table keeps no field positions (as for `E_RECURSIVE_VALUE_TYPE`).
   - **Observed** with a prototype: all four bad declarations in `d_decl_only` are reported, `d_decl_ok` runs 42, and the package producer `dlib` is rejected while the same package without the bad struct builds.
   - `ConstArc`'s `Frozen` bound has the same gap: an unused `struct Unused { a: core.ConstArc<conc.Mutex<Int>> }` is accepted (**Observed**, `d_decl_frozen`).
3. **Generic instances**, next to `_validate_instance_captures` (`driftc.py:6136`), which already re-checks instance bodies and adds "'f' is instantiated here with <..>" notes. This catches an `Arc` used only inside a helper, and templates from packages.

`type_box<T>` and the two `set<T>` methods are checked by type argument at points 1 and 3. The interface conversion follows the rule callbacks have: the value may be used where it is made or passed to a parameter proven not to keep it, not returned or stored. The natural home is beside `_check_boxed_capture_escapes` (`lambda_validate.py:149`), whose capture test also gets the `share` fix.

Not in `ensure_struct_instantiated` (`types_core.py:1334`): it has no source position, and it also builds types nobody wrote.

**Why not `require T is Unborrowed` on `Arc`?** All **Observed** with `Frozen`, the existing bound of this kind:

| Problem | Evidence |
|---|---|
| Every generic function that makes an `Arc` needs the bound, here and downstream | `f_frozen_generic`: rejected without it |
| The bound does not carry to wrapped types: with `T is Frozen`, `Wrap<T> is Frozen` is still unproven in the generic body. `channel<T>` builds `Arc<ChannelInner<T>>`, so it would hit this | `f_frozen_wrap`: rejected although the bound is written |
| The bound on a **struct** is lost across packages | `c_struct` below |

**Package boundary.**

- Function and impl requirements are recorded (`provisional_dmir_v0.py:1708`, `driftc.py:2522`). **Observed**: `c_fn` is rejected in the consumer.
- **Struct requirements are not.** **Observed**: a package's `struct W<T> require T is Frozen` accepts `W<Array<Int>>` in the consumer (`c_struct`, runs 42). The same struct in the same program is rejected (`c_struct_local`). **Confirmed**: `requires_by_struct` appears nowhere in `lang/driftc/packages/`. This is a separate LANGUAGE_BUG (suspected) and needs its own finding.
- The proposed check needs no recorded bound. The consumer has the package's struct layouts, private fields included, and re-checks its generic templates. **No package-format or ABI change.**

**Diagnostic (Proposed).** Three forms, one error per distinct type in a function:

```text
main.drift:4:16: error: 'Sender<Optional<&Array<Int>>>' keeps its value in shared storage (Arc), and that value
holds a reference: Optional<&Array<Int>> -> &Array<Int>. Shared storage can outlive the scope the reference points
into. Share or send the owned value (Array<Int>, or Arc<Array<Int>>), or an index or key. [E_SHARED_HOLDS_REFERENCE]

main.drift:2:1: error: field 'a' of 'Unused': 'Arc<Optional<&Int>>' cannot hold a reference: Optional<&Int> -> &Int. ...

main.drift:9:10: error: 'Arc<Slot>' cannot hold a reference: Slot -> field 'v' -> Optional<&Array<Int>> -> &Array<Int>. ...
  note: 'shared' is instantiated here with <Slot>
```

The direct-struct message ("borrowed aggregate argument ...") fires first for `arc(view)` today. Keep one of the two. The registry tests pin the old text, so replacing it there needs approval to edit them.

## 5. What breaks

### In this tree

**No working program has an `Arc`, `ConstArc`, channel, `Share` type, registry entry or `TypeBox` whose value holds a reference.** The full list of places that name one:

| Place | What it is | Effect |
|---|---|---|
| `lang/tests/driver/test_const_arc_substrate.py:197` | `const_arc<type &Int>` | None: a test that it is rejected |
| `lang/tests/driver/test_const_arc_substrate.py:212` | `const_arc<type &mut Int>` | None: same |
| `lang/tests/driver/test_struct_ref_field_return_rules.py:292` | registry `set` of a struct with `&mut Session` | None: same |
| `lang/tests/codegen/e2e/struct_ref_field_registry_store_rejected/main.drift:12` | same | None: same |
| `lang/tests/core/test_type_table_contains_ref.py:160` | `Arc<Optional<&T>>` in a docstring | None: text |

Nor does any declaration form such an `Arc`, and no callback captures a reference-holding value with `share`.

Interface conversion: no reference-holding type in the tree implements an interface. The stdlib iterators implement traits (`iter.drift:33-73`), not interfaces.

**Method.**

1. *Compiler.* A script ran the compiler's own front end over every source that names shared storage, and tested what each shared-storage type in the type table holds (`Arc`, `ConstArc`, channel halves, `VirtualThread`, `Mutex`, `Cell`, `Box` and others), with `contains_ref` and with the definition in section 2 (type arguments counted for `RawBuffer` and `MaybeUninit` only). It knew these types by name, so it did **not** examine user types that implement `Share` by hand; item 3 does. It covered 512 programs: one importing the whole stdlib, 6 examples, 193 test `.drift` files, and 312 programs embedded in Python tests.
   - 194 distinct such types were seen. The only ones holding a reference are the two `const_arc` rejection tests above (their `Arc<&Int>` and `Arc<&mut Int>`).
   - Every "cannot tell" answer was an interface value or an `Arc` interface view, such as `Arc<ContextResolver>`.
   - 371 programs checked clean. The other 141 stopped with errors: tests of rejected code, templates with placeholders, fragments, and multi-file cases. 44 of those produced no `Arc` type at all. 10 were re-run with the flags they need, which cleared 9.
   - 17 programs with generic functions were also run through code generation, so that instances exist: 6 completed, no new hit.
2. *Text.* This covers what the compiler run missed. Every `.drift` and `.py` file under `stdlib/`, `examples/`, `lang/tests/` and `tests/` was searched for shared-storage names with a `&` in the type arguments, for `arc(&..)`-style calls, and for reference-holding types in the same file. All hits were read; the table above is the result.
3. *Cross-check of user `Share` types and raw storage*, with the prototype compiler from section 4.
   - *`Share` written by hand.* A text search for `implement .. Share for ..` finds the stdlib's `Arc` (`core.drift:772`) and five test types: `Tracker` (`closures_share_capture_eval_order/main.drift:58` and `test_share_expr_diagnostics.py:470`), `S` (`imm_capture_destruction_order/main.drift:26`), `Sh` (`test_consume_intrinsic_bare_operand.py:33`) and `Owner` (`test_qualified_implement_header_resolution.py:95`). The compiler's type table shows no reference in any of the five.
   - *Raw storage.* A text search for generic types with a `RawBuffer`, `MaybeUninit` or `Ptr` field finds the stdlib types already listed in sections 2 and 3, the stdlib containers, and test-only copies in `test_box.py:356` and `test_driftc_codegen_e2e.py:333-374`. None is given a reference argument.
   - *`share` captures and expressions.* All 41 test programs that use `share`, implement `Share`, or declare such a raw-storage type were compiled with the prototype. It adds no error: 26 are clean, and 15 stop for other reasons (rejection tests, stand-in stdlib modules, one multi-file case, text in docstrings).

**Limit:** a program assembled at test run time from pieces is covered by the text search only.

### Downstream

From the copilot's host scan (this worker cannot read those repositories): no `Arc`-family payload with a reference in drift-mariadb-client, drift-net-tls, drift-query, drift-workflows, pushcoin-v4 or pushcoin-v5; drift-web's `Arc<App>` is allowed (section 2).

What a downstream user could still hit:

- `Arc`, channel or `spawn` result over `Optional<&T>`, a view struct, an iterator, a `MutexGuard` or a `JsonCursor` (share a `JsonHandle` instead);
- `type_box` or registry `set` of such a value;
- returning or storing an interface value made from a struct that holds a reference;
- `captures(share x)` in an escaping callback, where `x` holds a reference;
- an `Arc` holding a reference to a registry entry (section 2).

**Open**: the host scan covered the first item only. Extend it to the next three before adoption.

## 6. Other languages

| Language | Reference inside shared storage | How it stays safe |
|---|---|---|
| Rust | `Arc<&T>` and channels of `&T` allowed | Lifetimes in the type: every handle carries the borrow's lifetime, so H1 does not compile. `thread::spawn` needs `Send + 'static` [1]; `thread::scope` lifts the `'static` part |
| Swift | Not allowed for non-escapable types | "Nonescapable values cannot be stored as class properties, since classes are always inherently escaping"; also not in globals, existential boxes or escaping closures [2] |
| C# | Not allowed for `ref struct` | No class field, no boxing, no conversion to an interface; a type argument only where it says `allows ref struct` [3] |
| Kotlin | No borrowed references | Garbage collector keeps the target alive |
| C++ | `shared_ptr` to a struct with a reference or `string_view` compiles | Not safe: dangling use is undefined behaviour |

Rust, Kotlin and C++ entries without a citation are general knowledge, not checked here.

Drift has no lifetime parameters, so it cannot do what Rust does. Swift and C# are in Drift's position, borrowed values without written lifetimes, and both chose this rule. **Both also close the interface/boxing route**, which is the third change in the recommendation.

**What Drift loses**, and what to write instead:

| Lost | Write instead |
|---|---|
| A channel of references within one thread | Send owned values with `move`, or `Arc<T>` |
| `Arc<Mutex<Array<&T>>>` as a lookup table (`p_scoped_table` runs 42 today) | `Arc<T>` elements, or indices/keys into an owned array; `ConstArc<T>` for immutable data |
| Shared struct with a `&Config` field | An `Arc<Config>` or `ConstArc<Config>` field |

A plain `Array<&T>` or `HashMap<K, &T>` that is not shared stays allowed.

**Across threads, little that is sound is lost.** Moving or copying such a value into a spawned callback is already rejected (**Observed**, `x_spawn_rx`). `captures(share x)` does get through today, and it is unsafe: the thread can outlive the borrowed value (`k_share_spawn`, `k_share_arc_spawn`). Only a program that always joins in time would be sound, and nothing checks that. `conc.scope` does not help; it has no scoped spawn yet (`concurrent.drift:2393`). If the scoped `spawn` of §19.8 is added with borrowed captures, a scoped channel could be considered with it, as its own type.

## 7. Choice, wording, tests, migration

### The alternatives

| | (b) This rule | (a) Track shared regions through calls | (c) Leave as a known gap |
|---|---|---|---|
| Closes H1 | Yes | Yes, if summaries are complete | No: safe code reads freed memory |
| Interface, `TypeBox`, registry, `share` capture | With the small checks above | Hard: the type is erased, and an interface call has no known body | No |
| Cost | One type walk at three existing check points, plus the erasure checks | Summaries that say which parameters and results share storage, through recursion, generics and packages; dynamic calls assumed worst case | None now |
| User sees | An error at the type, with the path to the reference | An error that depends on code in a callee | A crash |
| Keeps | Nothing for references in an `Arc` | Mostly same-thread uses (section 6) | Everything |

(a) spends the most to keep the least. (c) leaves a use-after-free that needs no `unsafe`, while the same bug written in one function is an error under 01W.

**Effect on 01W (Inferred).** With the rule **and** the erasure and `share` checks, 01W need not link `Arc` handles at all: no value stored through one can carry a borrow. With the Arc rule alone that is not true, because an interface value, `TypeBox` or callback inside the `Arc` may still carry one. The rest of 01W, references in locals, fields, returns and `&Cell`, is still needed.

### Proposed spec wording (not applied)

§5.14.1, replace the "Generic containers" rule and add three:

> - A generic type is `Unborrowed` iff everything it stores is `Unborrowed`. A type argument that no part of the type stores does not matter.
> - A raw pointer (`Ptr<T>`, `RawPtr<T>`) is `Unborrowed` whatever `T` is. Unsafe code that keeps values of `T` behind one must itself ensure that they do not outlive what they borrow from.
> - `RawBuffer<T>` and `MaybeUninit<T>` store a `T`: they are `Unborrowed` iff `T` is.
> - A function type or interface type is `Unborrowed` whatever its parameter and result types are: they name what a call receives, not what the value holds. `Callback1<&Request, Int>` is `Unborrowed`. §6.9 governs an interface value made from a value that is not `Unborrowed`.

§5.14.1, replace the "v1 status" note:

> **Status:** the compiler enforces `Unborrowed` for the value in an `Arc<T>` (§5.10.1), for a value given to `std.runtime`'s registries, and for a value given to `type_box`. It cannot yet be written in a `require` clause.

§5.10.1, under **`Arc<T>`**:

> `T` must be `Unborrowed` (§5.14.1). An `Arc` can outlive any one scope and its owners observe each other's writes, so a reference inside could be read after its referent is gone. The rule applies wherever `Arc<T>` is formed, also inside another type such as `Sender<T>`. To share data that is now borrowed, share its owner: `Arc<Config>`, not a struct with a `&Config` in an `Arc`.

§6.9, add:

> An interface value made from a value that is not `Unborrowed` is non-escaping, like a closure with borrowed captures (§22.2.3): it may be used where it is made or passed to a parameter that does not keep it, but not returned or stored.

§22.2.3, add (the closure rule of §5.14.1 already implies it):

> A closure that captures a value that is not `Unborrowed`, by `move`, `copy` or `share`, is non-escaping in the same way.

§19.9, add:

> A channel's element type and a virtual thread's result type must be `Unborrowed`: both are kept in an `Arc`.

### Test plan

Every accepted case is compiled **and run**; every rejected case is a full build (`-o`), because errors in instances do not appear without one.

- **Rejected:** `channel` of `&T`, `Optional<&T>` and a view struct; `arc` and `mutex` inside `arc` over a struct field, nested struct, variant payload, array, `HashMap` value, `Box`; `Arc<Arc<Optional<&T>>>`; `Arc<MutexGuard<T>>`; `VirtualThread<&T>`; the H1 program and the out-parameter form.
- **Declarations only, rejected:** an unused struct field, variant arm, interface method signature and generic struct that write the reference themselves; the same in a package producer, where no package is written. Accepted: `Arc<Optional<T>>` in an unused generic struct.
- **`share` captures, rejected:** the user `Share` type of `k_share_slot`, stored in an `Arc`, returned, spawned, in a generic instance (`T` = that type), and in a package template. **Accepted and run:** its owned companion, a local-only callback, one passed to a non-keeping parameter, `Arc<Router<&Request>>` shared into a callback. `move` and `copy` keep their current results.
- **Erasure, rejected:** interface value from a view struct returned, stored in a field, stored in an `Arc`; `type_box` and both registries with `Optional<&T>`.
- **Accepted and run:** the drift-web shape; `Arc<Router<&Request>>` with only callbacks; `Arc` of owned data, of `Fn(&T)`, of an interface view; `Array<&T>` and `Optional<&T>` without `Arc`; interface value from a view struct used locally or passed to a non-keeping parameter; `MpscQueue<&T>`; a generic type with an unrelated `Ptr<Byte>` field.
- **Generics:** `shared<T>(x) -> Arc<T>` accepted for owned `T`, rejected for `&T` with a note at the call; the same with an `Arc` used only inside the helper; inferred type arguments.
- **Package boundary:** a package's generic helper called with a reference type, a package struct with a private `Arc<T>` field, and the stdlib used as a package, all rejected in the consumer; the owned forms run.
- **Diagnostics:** the path to the reference, the name of the library type, one error rather than several, one message for `ConstArc` (its `Frozen` error).
- **Unit:** each row of the table in section 2 against the new predicate; `contains_ref` unchanged.

Boundary contract: no layout, ABI or MIR change, so no lowering expectation moves.

### Version and migration note

Compiler minor release (0.41.0 is already one); ABI 23 unchanged. Draft for the release mail:

> **An `Arc` can no longer hold a reference.** `Arc<T>` and types built on it (`Sender`, `Receiver`, `VirtualThread`, `Future`), `type_box` and the global and thread registries reject a `T` that contains a `&` anywhere inside. Such a program could read freed memory. Callbacks that *take* references, such as `Callback2<&Request, &mut Context, R>`, are not affected. An interface value made from a struct that holds a reference can no longer be returned or stored, and an escaping callback can no longer take such a value with `captures(share x)`.
> **What to do:** if you get `E_SHARED_HOLDS_REFERENCE`, share the owned value (`Arc<Config>` or `ConstArc<Config>` instead of a `&Config` field), send it with `move`, or keep an index or key. Our scan of your repository found nothing to change. *(Only once the wider scan confirms it.)*

### Decisions for the owner

1. **Adopt the Arc rule in 0.41?** Recommended: yes. It closes H1.
2. **Ship the interface, `TypeBox`, registry and `share`-capture checks with it, or as following Jobs?** Recommended: the same release. The `share` fix is the smallest (two tests) and worth doing first, whatever is decided about `Arc`. They are the same bug and the spec text is one change. If split, the release note must say the gap remains.
3. **Allow generic code to write `require T is Unborrowed`?** Recommended: later. It needs the struct-requirement package bug fixed first.
4. **File two findings**: the `share`-capture gap (section 3) and the struct-requirement package bug (section 4). Not filed here: this Job may only add this file's folder.

## 8. Probes

Observed on `2ab4d157`, normal lane. 134 is the abort, and 139 the segmentation fault, when the program reads the dead array; 42 is the intended result. Files were built under `$TMPDIR` with:

```sh
python -m lang.driftc.driftc --dev --stdlib-root stdlib NAME.drift --entry main::main -o NAME.bin
```

| Probe | Program | Result |
|---|---|---|
| `h1_channel` | The brief's H1: channel of `Optional<&Array<Int>>` | 134 |
| `h1_user` | Two `Arc<Slot>` handles, the second returned through a parameter | 134 |
| `w_same_clone` | Same, `clone` in the same function | 134 |
| `n_generic` | Generic helper makes `Arc<Slot>`; referent still alive | 42 |
| `d_direct_view` | `arc` of a struct with a direct `&` field | rejected, "borrowed aggregate argument" |
| `e_iface` | Interface value from a reference-holding struct, in an `Arc` | 134 |
| `e_iface_noarc` | Same, returned from a function, no `Arc` | 134 |
| `e_typebox` | `TypeBox` over `Optional<&T>` in an `Arc` | 134 |
| `e_callback` | Callback capturing `&T` in an `Arc` | rejected, `E_ESCAPE_REF_CAPTURE` |
| `g_registry` | Global registry entry `Optional<&T>` | 134 |
| `s_cell_noarc` | `Cell<Optional<&T>>` set by a callee | 134 |
| `r_cell_alias` | Second `&Cell` made in a callee | 134 |
| `u_rawbuffer_user` | User `Share` type over raw memory (`--allow-unsafe`) | 134 |
| `p_webapp` | Model of drift-web `Arc<App>` | 42 |
| `p_phantom` | `Arc<Router<&Request>>`, only callbacks inside | 42 |
| `p_scoped_table` | `Arc<Mutex<Array<&T>>>` in one scope | 42 |
| `l_static_in_arc` | Reference to a registry entry in an `Arc` | 42 |
| `x_spawn_rx` | `Receiver<Optional<&T>>` moved into a spawned thread | rejected, `E_ESCAPE_REF_CAPTURE` |
| `f_constarc_view` | `const_arc` of a view struct | rejected, not `Frozen` |
| `f_frozen_generic` | Generic helper over `const_arc`, no bound | rejected, `T` is `Frozen` unproven |
| `f_frozen_wrap` | Same with the bound, payload `Wrap<T>` | rejected, `Wrap<T>` is `Frozen` unproven |
| `c_struct` | Package struct's `require` broken by the consumer | **accepted**, 42 |
| `c_struct_local` | Same struct in the same program | rejected |
| `c_fn` | Package function's `require` broken by the consumer | rejected |

Added in the second round. "Prototype" is a scratch copy of the source commit with the `share` fix and the declaration check, not part of this change; its patch is a handoff attachment. In it `p_webapp`, `p_phantom` and `e_callback` keep their results.

| Probe | Program | Source commit | Prototype |
|---|---|---|---|
| `k_share_slot` | User `Share` type holding `Optional<&T>`, `captures(share x)`, stored in an `Arc` | 134 | rejected |
| `k_move_slot` | Same with `captures(move x)` | rejected, `E_ESCAPE_REF_CAPTURE` | rejected |
| `k_share_owned` | Same as `k_share_slot`, owned data | 42 | 42 |
| `k_share_return` | `share` callback returned | 139 | rejected |
| `k_share_spawn` | `share` callback spawned | 134 | rejected |
| `k_share_arc_spawn` | `Arc<Optional<&T>>` shared into a spawned thread | 134 | rejected |
| `k_share_local` | `share` callback only called locally | 42 | 42 |
| `k_share_router` | `Arc<Router<&Request>>` shared into a returned callback | 42 | 42 |
| `d_decl_only` | Unused declarations that form a bad `Arc` | **accepted**, 42 | rejected, 4 errors |
| `d_decl_ok` | Unused declarations that are fine, one with a `Ptr<Byte>` field | 42 | 42 |
| `d_decl_frozen` | Unused declaration of `ConstArc<Mutex<Int>>` | **accepted**, 42 | not run |

`c_fn` and `c_struct` use the package `klib`, built with `--emit-package klib.dmp --package-id klib --package-version 0.1.0 --package-target drift-dev` and consumed with `--package-root DIR --dep klib@0.1.0 --allow-unsigned-from DIR`. `u_rawbuffer_user` adds `--allow-unsafe`.

### Sources

All programs except `c_*`, `u_rawbuffer_user`, `dlib` and `klib` start with this prelude, shown once:

```drift
module main;
import std.core as core;
import std.concurrent as conc;
import std.runtime as rt;
import std.mem as mem;
fn head(o: Optional<&Array<Int>>) nothrow -> Int { match o { Some(a) => { return a[0]; }, None => { return 2; } } }
fn clobber(n: Int) nothrow -> Int { val x = [n, n + 1, n + 2, n + 3]; return x[1]; }
```

`h1_channel`

```drift
pub fn main() nothrow -> Int {
	var halves = conc.channel<type Optional<&Array<Int>>>();
	var rx = halves.take_receiver();
	{ val tx = halves.take_sender(); val b = [42, 1, 2]; val _ = tx.send(Optional::Some(&b)); }
	val _c = clobber(7);
	match rx.recv() { Ok(o) => { return head(o); }, Err(_) => { return 1; } }
}
```

`h1_user`

```drift
struct Slot { v: Optional<&Array<Int>> }
fn two(out: &mut Optional<core.Arc<Slot>>) nothrow -> core.Arc<Slot> {
	val a = core.arc(Slot(v = Optional<&Array<Int>>::None()));
	*out = Optional::Some(a.clone());
	return move a;
}
pub fn main() nothrow -> Int {
	var second: Optional<core.Arc<Slot>> = Optional::None();
	val outer = two(second);
	{
		val b = [42, 1, 2];
		var inner = core.arc(Slot(v = Optional<&Array<Int>>::None()));
		match mem.replace(second, Optional<core.Arc<Slot>>::None()) { Some(m) => { inner = move m; }, None => {} }
		val s = inner.get_mut();
		s.v = Optional::Some(&b);
	}
	val _c = clobber(7);
	val o = outer.get();
	return head(o.v);
}
```

`w_same_clone`

```drift
struct Slot { v: Optional<&Array<Int>> }
pub fn main() nothrow -> Int {
	val outer = core.arc(Slot(v = Optional<&Array<Int>>::None()));
	{ val b = [42, 1, 2]; var inner = outer.clone(); val s = inner.get_mut(); s.v = Optional::Some(&b); }
	val _c = clobber(7);
	val o = outer.get(); return head(o.v);
}
```

`n_generic`

```drift
struct Slot { v: Optional<&Array<Int>> }
fn shared<T>(var x: T) nothrow -> core.Arc<T> { return core.arc(move x); }
pub fn main() nothrow -> Int {
	val b = [42, 1, 2];
	val a = shared(Slot(v = Optional::Some(&b)));
	return head(a.get().v);
}
```

`d_direct_view`

```drift
struct View { r: &Array<Int> }
pub fn main() nothrow -> Int { val b = [42, 1]; val v = View(r = &b); val a = core.arc(v); return a.get().r[0]; }
```

`e_iface`

```drift
interface Src { fn first(self: &Self) nothrow -> Int; }
struct Borrowed { v: Optional<&Array<Int>> }
implement Src for Borrowed { pub fn first(self: &Borrowed) nothrow -> Int { return head(self.v); } }
struct Slot { v: Optional<Src> }
pub fn main() nothrow -> Int {
	val a = core.arc(conc.mutex(Slot(v = Optional<Src>::None())));
	val c = a.clone();
	{
		val b = [42, 1, 2];
		val s: Src = Borrowed(v = Optional::Some(&b));
		var g = c.get().lock();
		val sl = g.get_mut(); sl.v = Optional::Some(move s);
	}
	val _c = clobber(7);
	var g2 = a.get().lock();
	match &g2.get_mut().v { Some(s) => { return s.first(); }, None => { return 3; } }
}
```

`e_iface_noarc`

```drift
interface Src { fn first(self: &Self) nothrow -> Int; }
struct Borrowed { v: Optional<&Array<Int>> }
implement Src for Borrowed { pub fn first(self: &Borrowed) nothrow -> Int { return head(self.v); } }
fn mk() nothrow -> Src { val b = [42, 1, 2]; return Borrowed(v = Optional::Some(&b)); }
pub fn main() nothrow -> Int { val s = mk(); val _c = clobber(7); return s.first(); }
```

`e_typebox`

```drift
struct Slot { v: Optional<rt.TypeBox> }
pub fn main() nothrow -> Int {
	val a = core.arc(conc.mutex(Slot(v = Optional<rt.TypeBox>::None())));
	val c = a.clone();
	{
		val b = [42, 1, 2];
		val o: Optional<&Array<Int>> = Optional::Some(&b);
		var g = c.get().lock();
		val sl = g.get_mut(); sl.v = Optional::Some(rt.type_box(o));
	}
	val _c = clobber(7);
	var g2 = a.get().lock();
	match &g2.get_mut().v { Some(t) => { match rt.downcast<type Optional<&Array<Int>>>(t) { Some(o) => { return head(*o); }, None => { return 4; } } }, None => { return 3; } }
}
```

`e_callback`

```drift
struct Slot { v: Optional<core.Callback0<Int>> }
pub fn main() nothrow -> Int {
	val a = core.arc(conc.mutex(Slot(v = Optional<core.Callback0<Int>>::None())));
	val c = a.clone();
	{
		val b = [42, 1, 2];
		val r = &b;
		var g = c.get().lock();
		val sl = g.get_mut(); sl.v = Optional::Some(core.callback0(| | captures(copy r) nothrow => { return r[0]; }));
	}
	var g2 = a.get().lock();
	match &g2.get_mut().v { Some(s) => { return s.call(); }, None => { return 3; } }
}
```

`g_registry`

```drift
pub fn main() nothrow -> Int {
	val reg = rt.global_registry();
	{ val b = [42, 1, 2]; val _ = reg.set<type Optional<&Array<Int>>>(Optional::Some(&b)); }
	val _c = clobber(7);
	match rt.get<type Optional<&Array<Int>>>(reg) { Some(o) => { return head(*o); }, None => { return 3; } }
}
```

`s_cell_noarc`

```drift
fn leak(c: &core.Cell<Optional<&Array<Int>>>, v: &Array<Int>) nothrow -> Void { c.set(Optional::Some(v)); return; }
pub fn main() nothrow -> Int {
	val c = core.cell<type Optional<&Array<Int>>>(Optional<&Array<Int>>::None());
	{ val b = [42, 1, 2]; leak(c, b); }
	val _c = clobber(7);
	return head(c.get());
}
```

`r_cell_alias`

```drift
struct Keep { hs: Array<&core.Cell<Optional<&Array<Int>>>> }
fn other(c: &core.Cell<Optional<&Array<Int>>>, out: &mut Keep) nothrow -> Void { out.hs.push(c); return; }
pub fn main() nothrow -> Int {
	val c = core.cell<type Optional<&Array<Int>>>(Optional<&Array<Int>>::None());
	var e: Array<&core.Cell<Optional<&Array<Int>>>> = []; var k = Keep(hs = move e);
	other(c, k);
	{ val b = [42, 1, 2]; val h = k.hs[0]; h.set(Optional::Some(&b)); }
	val _c = clobber(7);
	return head(c.get());
}
```

`u_rawbuffer_user`

```drift
module main;
import std.core as core;
import std.core.shareable as shareable;
import std.mem as mem;
fn clobber(n: Int) nothrow -> Int { val x = [n, n + 1, n + 2, n + 3]; return x[1]; }
struct My { p: mem.Ptr<Optional<&Array<Int>>> }
implement shareable.Share for My { pub fn share(self: &My) nothrow -> My { return My(p = self.p); } }
fn mk() nothrow -> My { unsafe { var raw = mem.alloc_uninit<type Optional<&Array<Int>>>(1); mem.write<type Optional<&Array<Int>>>(raw, 0, Optional<&Array<Int>>::None()); val p = mem.ptr_from_ref<type Optional<&Array<Int>>>(mem.ptr_at_ref<type Optional<&Array<Int>>>(raw, 0)); return My(p); } }
fn put(m: &My, v: &Array<Int>) nothrow -> Void { unsafe { mem.ptr_write<type Optional<&Array<Int>>>(m.p, Optional::Some(v)); } return; }
fn first(m: &My) nothrow -> Int { unsafe { match mem.ptr_read<type Optional<&Array<Int>>>(m.p) { Some(a) => { return a[0]; }, None => { return 2; } } } }
pub fn main() nothrow -> Int {
	val m = mk();
	val n = share m;
	{ val b = [42, 1, 2]; put(n, b); }
	val _c = clobber(7);
	return first(m);
}
```

`p_webapp`

```drift
struct Request { path: String }
struct Context { n: Int }
struct App { h: Array<core.Callback2<&Request, &mut Context, Int>>, filt: Optional<core.Callback1<&Request, Bool>> }
pub fn main() nothrow -> Int {
	var hs: Array<core.Callback2<&Request, &mut Context, Int>> = [];
	hs.push(core.callback2(|r: &Request, c: &mut Context| nothrow => { return r.path.byte_length() + c.n; }));
	val app = core.arc(App(h = move hs, filt = Optional<core.Callback1<&Request, Bool>>::None()));
	val second = app.clone();
	val rq = Request(path = "ab");
	var cx = Context(n = 40);
	val hr = &second.get().h; val h = &hr[0]; return h.call(&rq, &mut cx);
}
```

`p_phantom`

```drift
struct Request { path: String }
struct Router<A> { h: Array<core.Callback1<A, Int>> }
pub fn main() nothrow -> Int {
	var hs: Array<core.Callback1<&Request, Int>> = [];
	hs.push(core.callback1(|r: &Request| nothrow => { return r.path.byte_length() + 40; }));
	val app = core.arc(Router<type &Request>(h = move hs));
	val rq = Request(path = "ab");
	val hr = &app.get().h; val h = &hr[0]; return h.call(&rq);
}
```

`p_scoped_table`

```drift
pub fn main() nothrow -> Int {
	val b = [42, 1, 2];
	val a = core.arc(conc.mutex<type Array<&Array<Int>>>([]));
	val c = a.clone();
	{ val r = &b; var g = c.get().lock(); g.get_mut().push(r); }
	var g2 = a.get().lock();
	return g2.get_mut()[0][0];
}
```

`l_static_in_arc`

```drift
struct Cfg { n: Int }
struct Svc { cfg: &Cfg }
pub fn main() nothrow -> Int {
	val reg = rt.global_registry();
	val _ = reg.set(Cfg(n = 42));
	match rt.get<type Cfg>(reg) { Some(c) => { val s = core.arc(conc.mutex<type Optional<&Cfg>>(Optional::Some(c))); var g = s.get().lock(); val q = g.get_mut(); match *q { Some(z) => { return z.n; }, None => { return 3; } } }, None => { return 4; } }
}
```

`x_spawn_rx`

```drift
pub fn main() nothrow -> Int {
	val b = [42, 1, 2];
	var halves = conc.channel<type Optional<&Array<Int>>>();
	var rx = halves.take_receiver();
	{ val tx = halves.take_sender(); val _ = tx.send(Optional::Some(&b)); }
	var vt = conc.spawn<type Int>(core.callback0(| | captures(move rx) nothrow => { match rx.recv() { Ok(o) => { return head(o); }, Err(_) => { return 1; } } }));
	match vt.join() { Ok(v) => { return v; }, Err(_) => { return 9; } }
}
```

`f_constarc_view`

```drift
struct V { r: &Array<Int> }
pub fn main() nothrow -> Int {
	val b = [42, 1, 2];
	val a = core.const_arc(V(r = &b));
	return a.get().r[0];
}
```

`f_frozen_generic`

```drift
fn g<T>(var x: T) nothrow -> core.ConstArc<T> { return core.const_arc(move x); }
pub fn main() nothrow -> Int { val a = g(42); return *a.get(); }
```

`f_frozen_wrap`

```drift
import std.core.shareable as shareable;
struct Wrap<T> { v: T, n: Int }
fn g<T>(var x: T) nothrow -> core.ConstArc<Wrap<T>> require T is shareable.Frozen { return core.const_arc(Wrap<type T>(v = move x, n = 1)); }
pub fn main() nothrow -> Int { val a = g(42); return a.get().v; }
```

`c_struct`

```drift
module main;
import klib as klib;
pub fn main() nothrow -> Int { val w = klib.W<type Array<Int>>(v = 42); return w.v; }
```

`c_struct_local`

```drift
module main;
import std.core.shareable as shareable;
pub struct W<T> require T is shareable.Frozen { pub v: Int }
pub fn main() nothrow -> Int { val w = W<type Array<Int>>(v = 42); return w.v; }
```

`c_fn`

```drift
module main;
import klib as klib;
pub fn main() nothrow -> Int { val a: Array<Int> = [1]; return klib.f(move a); }
```

`k_share_slot`

```drift
import std.core.shareable as shareable;
struct Pair { owner: core.Arc<Int>, v: Optional<&Array<Int>> }
implement shareable.Share for Pair { pub fn share(self: &Pair) nothrow -> Pair { return Pair(owner = self.owner.clone(), v = self.v); } }
struct Slot { v: Optional<core.Callback0<Int>> }
pub fn main() nothrow -> Int {
	val a = core.arc(conc.mutex(Slot(v = Optional<core.Callback0<Int>>::None())));
	val c = a.clone();
	{
		val b = [42, 1, 2];
		val x = Pair(owner = core.arc(1), v = Optional::Some(&b));
		var g = c.get().lock();
		val sl = g.get_mut();
		sl.v = Optional::Some(core.callback0(| | captures(share x) nothrow => { return head(x.v); }));
	}
	val _c = clobber(7);
	var g2 = a.get().lock();
	match &g2.get_mut().v { Some(s) => { return s.call(); }, None => { return 3; } }
}
```

`k_move_slot`: `k_share_slot` with `captures(move x)` for `captures(share x)`.

`k_share_owned`

```drift
import std.core.shareable as shareable;
struct Pair { owner: core.Arc<Int>, v: Optional<Int> }
implement shareable.Share for Pair { pub fn share(self: &Pair) nothrow -> Pair { return Pair(owner = self.owner.clone(), v = self.v); } }
struct Slot { v: Optional<core.Callback0<Int>> }
fn num(o: Optional<Int>) nothrow -> Int { match o { Some(n) => { return n; }, None => { return 2; } } }
pub fn main() nothrow -> Int {
	val a = core.arc(conc.mutex(Slot(v = Optional<core.Callback0<Int>>::None())));
	val c = a.clone();
	{
		val b = [42, 1, 2];
		val x = Pair(owner = core.arc(1), v = Optional::Some(b[0]));
		var g = c.get().lock();
		val sl = g.get_mut();
		sl.v = Optional::Some(core.callback0(| | captures(share x) nothrow => { return num(x.v); }));
	}
	val _c = clobber(7);
	var g2 = a.get().lock();
	match &g2.get_mut().v { Some(s) => { return s.call(); }, None => { return 3; } }
}
```

`k_share_return`

```drift
import std.core.shareable as shareable;
struct Pair { owner: core.Arc<Int>, v: Optional<&Array<Int>> }
implement shareable.Share for Pair { pub fn share(self: &Pair) nothrow -> Pair { return Pair(owner = self.owner.clone(), v = self.v); } }
struct Slot { v: Optional<core.Callback0<Int>> }
fn mk() nothrow -> core.Callback0<Int> {
	val b = [42, 1, 2];
	val x = Pair(owner = core.arc(1), v = Optional::Some(&b));
	return core.callback0(| | captures(share x) nothrow => { return head(x.v); });
}
pub fn main() nothrow -> Int { val cb = mk(); val _c = clobber(7); return cb.call(); }
```

`k_share_spawn`

```drift
import std.core.shareable as shareable;
struct Pair { owner: core.Arc<Int>, v: Optional<&Array<Int>> }
implement shareable.Share for Pair { pub fn share(self: &Pair) nothrow -> Pair { return Pair(owner = self.owner.clone(), v = self.v); } }
struct Slot { v: Optional<core.Callback0<Int>> }
fn start() nothrow -> conc.VirtualThread<Int> {
	val b = [42, 1, 2];
	val x = Pair(owner = core.arc(1), v = Optional::Some(&b));
	return conc.spawn<type Int>(core.callback0(| | captures(share x) nothrow => { val _ = conc.sleep(conc.Duration(millis = 50)); return head(x.v); }));
}
pub fn main() nothrow -> Int { var vt = start(); val _c = clobber(7); match vt.join() { Ok(v) => { return v; }, Err(_) => { return 9; } } }
```

`k_share_arc_spawn`

```drift
fn start() nothrow -> conc.VirtualThread<Int> {
	val b = [42, 1, 2];
	val x = core.arc<type Optional<&Array<Int>>>(Optional::Some(&b));
	return conc.spawn<type Int>(core.callback0(| | captures(share x) nothrow => { val _ = conc.sleep(conc.Duration(millis = 50)); return head(*x.get()); }));
}
pub fn main() nothrow -> Int { var vt = start(); val _c = clobber(7); match vt.join() { Ok(v) => { return v; }, Err(_) => { return 9; } } }
```

`k_share_local`

```drift
import std.core.shareable as shareable;
struct Pair { owner: core.Arc<Int>, v: Optional<&Array<Int>> }
implement shareable.Share for Pair { pub fn share(self: &Pair) nothrow -> Pair { return Pair(owner = self.owner.clone(), v = self.v); } }
struct Slot { v: Optional<core.Callback0<Int>> }
pub fn main() nothrow -> Int {
	val b = [42, 1, 2];
	val x = Pair(owner = core.arc(1), v = Optional::Some(&b));
	val cb = core.callback0(| | captures(share x) nothrow => { return head(x.v); });
	return cb.call();
}
```

`k_share_router`

```drift
struct Request { path: String }
struct Router<A> { h: Array<core.Callback1<A, Int>> }
fn mk() nothrow -> core.Callback0<Int> {
	var hs: Array<core.Callback1<&Request, Int>> = [];
	hs.push(core.callback1(|r: &Request| nothrow => { return r.path.byte_length() + 40; }));
	val app = core.arc(Router<type &Request>(h = move hs));
	return core.callback0(| | captures(share app) nothrow => { val rq = Request(path = "ab"); val hr = &app.get().h; val h = &hr[0]; return h.call(&rq); });
}
pub fn main() nothrow -> Int { val cb = mk(); return cb.call(); }
```

`d_decl_only`

```drift
struct Unused { a: core.Arc<Optional<&Int>> }
variant UnusedV { One(a: core.Arc<Optional<&Int>>), Two }
struct UnusedG<T> { a: core.Arc<Optional<&Int>>, b: T }
pub fn main() nothrow -> Int { return 42; }
struct Pr<A, B> { x: A, y: B }
struct UnusedM<T> { a: core.Arc<Pr<T, &Int>> }
```

`d_decl_ok`

```drift
struct Req { n: Int }
struct Router<A> { p: mem.Ptr<Byte>, h: Array<core.Callback1<A, Int>> }
struct App<T> { r: core.Arc<Router<&Req>>, t: core.Arc<Optional<T>>, f: core.Arc<Fn(&Req) nothrow -> Int> }
struct View { r: Array<&Int> }
pub fn main() nothrow -> Int { return 42; }
```

`d_decl_frozen`

```drift
struct Unused { a: core.ConstArc<conc.Mutex<Int>> }
pub fn main() nothrow -> Int { return 42; }
```

`dlib` (package producer; `Unused` is removed for the accepted build)

```drift
module dlib;
import std.core as core;
export { nothing };
struct Unused { a: core.Arc<Optional<&Int>> }
pub fn nothing(n: Int) nothrow -> Int { return n; }
```

`klib`

```drift
module klib;
import std.core as core;
import std.core.shareable as shareable;
export { W, nothing, f, share_it };
pub struct W<T> require T is shareable.Frozen { pub v: Int }
pub fn nothing(n: Int) nothrow -> Int { return n; }
pub fn f<T>(var x: T) nothrow -> Int require T is shareable.Frozen { return 1; }
pub fn share_it<T>(var x: T) nothrow -> core.Arc<T> { return core.arc(move x); }
```

[1]: https://doc.rust-lang.org/std/thread/fn.spawn.html
[2]: https://github.com/swiftlang/swift-evolution/blob/main/proposals/0446-non-escapable.md
[3]: https://learn.microsoft.com/en-us/dotnet/csharp/language-reference/builtin-types/ref-struct
