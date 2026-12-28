# Throwing a named error requires an explicit move to transfer ownership

**Stage 1 · proposed wording for owner approval**

Base `7354285ec7c02edeefd06044423760f744cd721b`. This proposal follows ruling B of 2026-12-28 as quoted in the job. The supplied tree contains the finding and both repros but no `DECISIONS.md`. All line numbers refer to that base.

A throw follows the same ownership rule as a return. A fresh constructor needs no `move`. A named error moves only with `throw move e;`. A bare `throw e;` copies a `Copy` error and fails with the usual move hint for any non-`Copy` error. This distinction matters for catch binders because the caught `Error` is move-only even when the original event type implements `Copy`.

## Proposed specification edits

Each **Before** block gives the exact span to replace in `doc/design/drift-lang-spec.md`. All surrounding text stays in place.

### §14.3.2 · Throwing (3279–3294)

**Before**

````markdown
#### 14.3.2. Throwing
```drift
throw InvalidOrder(order_id = order.id, code = "order.invalid");
```

Runtime builds an `Error` with:
- `event_code = hash(fqn)` (see §14.1.1)
- `params`: each declared field converted via `Diagnostic.to_json()` into a `JsonNode` and stored under its name in a JSON object; every declared field is stored — there is no special "primary payload" field; every field type must implement the `Diagnostic` trait (§5.13.7)
- empty `context` (frame objects appended during unwind, see §14.4)
- backtrace

Exception throws use constructor syntax only:
- `throw E(...)` (parentheses are required even for zero-field exceptions: `throw Timeout()`).
- The argument list must supply **exactly** the declared fields.
- Positional arguments map to declared fields in declaration order; positional arguments must precede keyword arguments.
- Unknown fields, missing fields, or duplicate fields are compile-time errors.
````

**After**

````markdown
#### 14.3.2. Throwing

`throw` is a statement. Its operand is an inline exception constructor or a named error value.

**Fresh value.** `throw E(...);` constructs and throws a new event. The constructor name may be qualified. Parentheses are required even when the event has no fields (`throw E();`).

```drift
throw InvalidOrder(order_id = order.id, code = "order.invalid");
```

The argument list must supply **exactly** the declared fields. Positional arguments map to fields in declaration order and must precede keyword arguments. Unknown, missing or duplicate fields are compile-time errors.

**Named value.** A name `e` must denote an owned value of a declared error type or an existing `Error` carrying an event. Examples include locals, parameters, catch binders, binders in by-value match arms and owned closure captures. In a closure with `captures(move e)`, `throw move e;` transfers the captured value from the closure's environment. The ownership rules of §§1.3 and 4.1 apply.

- `throw move e;` transfers ownership. The source is unusable after the move, including on a path into a handler. This also applies when the type implements `Copy`.
- `throw e;` duplicates a `Copy` value and leaves `e` usable. For a non-`Copy` value this is a compile-time error with the hint `use move e`.
- A borrow, a projected place such as `obj.field` or an arbitrary expression cannot serve as a named operand.

For example, an arm of a statement-form match can propagate an owned error with `Err(e) => { throw move e; }`. A statement-form catch can propagate the error it caught with `catch e { throw move e; }`.

**Propagation.** For an inline constructor or a value of a declared error type, the runtime builds an `Error` with the event code derived from the fully qualified name (§14.1.1), the declared fields in `params` (§14.2.2), initially empty `context` and a backtrace. Every field must implement `Diagnostic` and is converted through `Diagnostic.to_json()` to a `JsonNode` stored under its field name (§14.3.3). All fields participate equally.

Moving an existing `Error` propagates that same event with its parameters, accumulated context and backtrace intact. In either case, unwinding adds frames as specified in §14.4 and dispatches to the nearest matching handler. The operand-free `rethrow;` statement remains available inside a catch (§14.5.2).
````

### §1.3 · Rule and examples (41, 61)

**Before** (41)

````markdown
- **A bare named non-`Copy` owner is never silently moved.**  Not by a call, not by a return, not by an assignment, not by a constructor.  The source must write `move` to transfer ownership.
````

**After**

````markdown
- **A bare named non-`Copy` owner is never silently moved.**  Calls, returns, assignments, constructors and throws all require the source to write `move` to transfer ownership of a named value.
````

**Before** (61, the heading immediately after §1.3)

````markdown
#### 1.3.1. `share x` — opt-in to shared ownership
````

**After**

````markdown
The same rule predicts these independent throws (§14.3.2), where `e` owns an error of type `E`.

```drift
throw E(...);      // a fresh value
throw move e;      // transfers ownership, like return move e
throw e;           // duplicates a Copy error, otherwise an error (use move e)
```

#### 1.3.1. `share x` — opt-in to shared ownership
````

### §10.4 · Match arms (2782, 2801)

Keep the first example invalid solely because an expression arm needs a value. The second is a valid statement arm. Replace the two lines independently.

**Before** (2782)

````drift
    Err(e) => { throw e; },                    // E_EXPR_BLOCK_MISSING_VALUE
````

**After**

````drift
    Err(e) => { throw move e; },               // E_EXPR_BLOCK_MISSING_VALUE
````

**Before** (2801)

````drift
    Err(e) => { throw e; }
````

**After**

````drift
    Err(e) => { throw move e; }
````

### Chapter 14 · Opening paragraph (3184)

**Before**

````markdown
`Error` itself is a catch-all handler type: user functions do not return `Error` or throw `Error` directly; they throw concrete exception events, and catch blocks may bind either a specific exception type or `Error` as a generic binder.
````

**After**

````markdown
`Error` is the catch-all handler type. User functions do not return `Error` or construct it directly to raise a new event. They throw concrete events or propagate an existing event (§14.3.2). Both event-specific and catch-all handlers can bind the caught `Error` (§14.2).
````

### §14.1 · Move semantics (3199)

**Before**

````markdown
- Respect **move semantics**: `Error` is move-only and is always transferred with `move e`.
````

**After**

````markdown
- Respect **move semantics**. `Error` is move-only. Transferring a named `Error` requires `move e`, including in `throw move e;`. The statement `rethrow;` takes no operand (§14.5.2).
````

### §14.5.2 · Catch-all and rethrow (3356)

**Before**

````markdown
Ownership moves back to unwinder.
````

**After**

````markdown
`rethrow;` transfers the currently handled error back to the unwinder without naming it. When `e` still owns that error, `throw move e;` propagates the same error. This also applies to an event-specific catch binder. Both forms consume the caught error. A bare `throw e;` is invalid because `Error` is move-only.
````

### §21.4 · C wrapper example (4408–4412)

The current example constructs `Error` directly. Give the wrapper a concrete event so the example follows the Chapter 14 rule.

**Before**

````drift
fn operation(handle: RawPtr<Byte>, data: RawPtr<Byte>, len: Int) -> Int {
    val code: Int = unsafe { c_operation(handle, data, len) };
    if code < 0 {
        throw Error("c_operation failed", code);
    }
````

**After**

````drift
exception COperationFailed { code: Int }

fn operation(handle: RawPtr<Byte>, data: RawPtr<Byte>, len: Int) -> Int {
    val code: Int = unsafe { c_operation(handle, data, len) };
    if code < 0 {
        throw COperationFailed(code = code);
    }
````

## Grammar

Appendix B (`doc/design/drift-lang-spec.md:4830–4832`) delegates syntax to `doc/design/drift-lang-grammar.md`. The normative §3 production already admits `move e` through `Expr` (189), along with other expressions the parser does not accept. Replace that broad alternative with the specific operand forms. Keep the surrounding statement terminator (117), `rethrow` (128), `raise`, `EventFqn` (216) and argument grammar unchanged.

### `doc/design/drift-lang-grammar.md:129`

**Before**

````ebnf
RaiseStmt    ::= "raise" DomainClause? Expr | "throw" ExceptionCtor | "throw" Expr
````

**After**

````ebnf
RaiseStmt    ::= "raise" DomainClause? Expr | "throw" ThrowOperand
ThrowOperand ::= ExceptionCtor | "move" (NAME | "error") | ModulePath | "error"
````

### `doc/design/drift-lang-grammar.md:249`

**Before**

````ebnf
ExceptionCtor ::= NAME "(" CallArgs? ")"
````

**After**

````ebnf
ExceptionCtor ::= (ModulePath | EventFqn) "(" CallArgs? ")"
````

`ModulePath` covers `E` and `mod.E`, and `EventFqn` covers `mod.path:E`. Parentheses select a constructor. Without parentheses only a single binding name is valid. Parsing a dotted bare path lets the checker retain its specific projected-place diagnostic. Only a single name can follow the move operator. The literal `"error"` admits the binding name `error` in both `throw error;` and `throw move error;` without adding a module-path segment. No general expression, partial move or new form of `raise` is proposed.

### Parser counterpart for stage 2 · `lang/driftc/parser/grammar.lark:655–657`

**Before**

````lark
exception_ctor: event_fqn "(" [call_args] ")"     -> exc_ctor_event
              | module_path "(" [call_args] ")"   -> exc_ctor_path
              | module_path                        -> exc_bare_value
````

**After**

````lark
exception_ctor: event_fqn "(" [call_args] ")"     -> exc_ctor_event
              | module_path "(" [call_args] ")"   -> exc_ctor_path
              | module_path                        -> exc_bare_value
              | ERROR                              -> exc_bare_error_name
              | MOVE (NAME | ERROR)                 -> exc_moved_value
````

Keep `THROW exception_ctor` (366–367). `MOVE` already exists (99) and can also begin a module path (134–146). A following `NAME` or `ERROR` selects the move alternative. A dot, colon or opening parenthesis still belongs to the existing path or constructor syntax.

The lexer gives `error` its own token `ERROR` (112). The `var_name` rule (156) admits it for parameters (213), catch binders (306–308) and locals (355). Reads through `ident` (149) also accept it. The `module_path` rule excludes it, so the bare spelling needs a separate alternative. Keep `__PATH_SEG__` unchanged.

In `_build_raise_stmt`, build `Name("error")` from the single `ERROR` token for `exc_bare_error_name`. For `exc_moved_value`, build a `Name` from the second token (`NAME` or `ERROR`) and wrap it in `Move`. Preserve the identifier span on `Name` and the full move span on `Move`. Both aliases carry tokens directly. The existing `exc_bare_value` handler expects a `module_path` tree, and the ordinary `move_op` builder expects a child tree (`lang/driftc/parser/parser.py:2794–2803,3245–3256`).

## Stage 2 migration inventory

I searched the whole checkout for bare and dotted operands, including embedded Drift, and checked the parser and generated AST separately. A repeatable starting point for the literal sites on the base is `rg -n -uuu -g '!.git/**' -U '\bthrow\s+[a-zA-Z_][\w.]*\s*;'`. Review prose hits and inspect all `throw` tokens in `stdlib/` and `examples/` as well. Code generation has no literal statement at the construction site.

### Source and documentation

| Base location | Action |
|---|---|
| `lang/driftc/parser/__init__.py:1415` | In `_synthesize_auto_throw_impls` (1328), change the synthesized `RaiseStmt` operand from `Name("self")` to `Move(Name("self"))` with locations. The generated `throw_self` body becomes `throw move self;` for every generated impl, including `Copy` errors. Update its description at 1344 and comment at 1413–1414. Preserve terminal and narrow throws metadata. |
| `stdlib/std/core/core.drift:165–167,180,333–337,351` | **No handwritten migration.** The trait relies on the generated body. The `Err(err)` arm at 336 already calls `Throw::throw_self(move err);`. Both fallback throws are constructors. All 38 direct throws in `stdlib/` are constructors. The finding's `Err(e) => { throw e; }` pattern occurs in the guides below. |
| `examples/fail.drift:11`, `examples/order_fulfillment.drift:29` | Both throw fresh constructors. No bare-name site in `examples/`. |
| `doc/design/drift-lang-spec.md:41,61,2782,2801,3184,3199,3279–3294,3356,4408–4412` and `doc/design/drift-lang-grammar.md:129,249` | Apply the proposed replacements above once approved. Sections 4.1 and 14.2 already give the Copy rule and the catch binder's type (651–652, 3236). |
| `doc/design/drift-lang-spec.md:3170` | Keep the §13.3 cross-reference to §14.3.2. It distinguishes parentheses from braces when constructing an exception. It places no restriction on propagating an existing value. |
| `doc/effective-drift.md:1063,2520,2531` | In each statement match, use `Err(e) => { throw move e; }`. |
| `doc/effective-drift.md:1029,1047,2506` | Use `val x = throw move e;` at 1029 and `throw move e;` in both rejected expression arms. Keep the rejection and its reason about control flow. |

Historical entries in `doc/history.md:420,565,771,883,4265,4304` and prior design requests such as `doc/design/spec-change-requests/rethrow_proposal.md:8,190` describe earlier behavior or proposals. Preserve them. Any stage 2 migration note belongs in a new entry.

### Compiler contract and diagnostics

Paths in this table are relative to `lang/driftc/`.

| Base location | Stage 2 action |
|---|---|
| `parser/grammar.lark:646–657`, `parser/parser.py:2760–2765,2789–2806` | Add both alternatives above, replace the implicit-consume comment and bind-first advice, and handle `exc_bare_error_name` and `exc_moved_value` in `_build_raise_stmt`. Leave `exc_bare_value` as a name or projected path. The adapter already converts `Move` and `RaiseStmt` (`parser/__init__.py:596–597,821–825`). Check the shared `raise` route without extending its grammar. |
| `stage1/ast_to_hir.py:1815–1832` | Remove the implicit `HMove` insertion. Lower the operand as written. Only an explicit move goes through `_visit_expr_Move` (528). A bare read stays `HVar`. |
| `stage1/hir_nodes.py:605–610`, `stage1/ast_to_hir.py:1263`, `stage1/borrow_materialize.py:68`, `stage1/place_canonicalize.py:70` | Retire the synthetic-move marker `HThrow.bare_name` and its forwarding sites if the operand itself distinguishes both forms. Preserve the actual move through place canonicalization. |
| `type_checker.py:890,13804–13852` | Remove the Copy undo step. Treat a bare local as a by-value read, including the `Error` path. Use the ordinary named diagnostic (4396–4470, 7768) with the source spelling. Check that no implicit sharing exemption bypasses the non-`Copy` rejection. Distinguish a bare name from a projection even when the name is invalid for ownership. Keep explicit moves of `Copy` values intact. |
| `type_checker.py:13857–13860,13870–13872` | Change the bind-first hint to `val e = <expr>; throw move e;` for an owned value. Describe constructors, moved named errors and bare `Copy` errors in the payload diagnostic. Retain the specific wrong-type and projected-place diagnostics. |
| `checker/__init__.py:4431`, `stage2/hir_to_mir.py:8252,8485,8489,9820,10105–10108,10131–10135` | Update constructor-only, bare-value and caught-error reuse descriptions. Check the existing ownership paths at 8268–8271 and 10118–10154. A declared error is encoded once. An existing envelope moves through unchanged, and catch cleanup must skip the consumed owner. |
| `type_checker.py:13767–13798`, `stage2/hir_to_mir.py:10407–10419,12428–12566` | Verify binder identity. The checker records `arm.binder_id`. Statement catch lowering searches the body for a use, and that search has no `HThrow` or `HMove` case. Test a binder whose only use is the throw, including reused names. If identity is lost, use the recorded binding for the catch slot. This is a risk to verify in stage 2. Compare operand-free `HRethrow` at 10238–10252. |

The reported defect concerns source acceptance and a synthetic move. The registry in `doc/refactor_triggers.md:416–448` targets relaxed checks, new implicit consumption or a callback over-drop. This proposal removes implicit consumption. No cleanup failure is established here (615–635, 1039–1054). Recheck triggers if stage 2 exposes one.

### Existing tests · owner approval required before any edits

These locations encode the old contract or describe it. Preserve each test's original purpose.

| Base location | Proposed migration |
|---|---|
| `lang/tests/stage1/test_ast_to_hir_try_throw.py:15–22` | A bare `ast.Name("err")` should lower to `HVar`. Pin the `HMove` expectation separately on an explicit `ast.Move`. |
| `lang/tests/driver/test_throw_value_forms.py:10–11,102–107` | Replace the implicit-move description and use `throw move e;` for the heap-owning `MyExc`. Keep the repeated execution and leak checks. |
| `lang/tests/driver/test_throw_inline_ctor_nested_call_pkg.py:149–160` | Change the bind-first control at 158 to `throw move e;`. Keep the missing-`CallInfo` check and the independent narrow-throws caveat. A premature ownership error would make this control inconclusive. |
| `lang/tests/driver/test_use_after_move_across_try_edge.py:67` | Use `throw move p;` in `thrown_error`. Keep the moved-binding diagnostic on the catch read of `p`. |
| `lang/tests/codegen/e2e/use_after_move_thrown_error_in_catch_rejected/main.drift:8` | Use `throw move e;`. Clarify the description in `lang/tests/codegen/e2e/use_after_move_thrown_error_in_catch_rejected/expected.json:2` if approved. Preserve the borrow-check phase and message. |
| `lang/tests/driver/test_exception_catalog_integration.py:82` | Docstring only. The synthesized body becomes `throw move self;`. |
| `lang/tests/driver/test_uninvoked_stored_lambda.py:5` | Docstring only. Use the actual captureless example `throw ExcA(kind = 1);` from 65. The executable examples already throw constructors. |

**Keep unchanged.** `lang/tests/codegen/e2e/copy_aggregate_bare_read/main.drift:350,361` intentionally read `e` after `throw e;` (`CopyErr` implements `Copy` at 61). `lang/tests/driver/test_throw_value_forms.py:142,154` intentionally reject `throw x;` for an integer and `throw h.cached;` for a projection. `lang/tests/parser/test_parser_adapter.py:193` tests `raise err_val;` only.

### Research examples and repros

These are evidence, outside the shipping migration. Keep recorded baselines. When reusing a probe to exercise a **transfer**, use the explicit spelling in the new test.

- `work/finding-throw-bare-name-implicit-move/throw_noncopy.drift:20` and `work/finding-throw-bare-name-implicit-move/throw_move.drift:20` form the negative and positive pair. Keep both inputs.
- `work/finding-use-after-move-across-try-edge/try_edge_throw.drift:20` and its excerpt in `work/finding-use-after-move-across-try-edge/FINDING.md:10` need `throw move e;` to reach the later borrow error.
- `work/finding-copy-aggregate-branch-value-double-free/probes.py:291` needs `throw move e;` to stay positive. Lines 289–290 exercise bare `Copy` reads.
- `work/finding-callback-call-once/DESIGN.md:234,412,431,1209,1469,2566,2584` and `work/finding-site3-creation-site-cleanup/DESIGN.md:466,467,518,634` use `throw e` or `throw x` for a capture or binder transfer. Use `throw move e;` or `throw move x;` when turning those cases into tests.

## Stage 2 regression plan

After wording approval, add new failing cases first. Record their baseline on the unmodified compiler before changing the parser, generator or checker. The finding reports acceptance of the bare non-`Copy` case and a parse error for the explicit case. These are recorded observations from the finding. Put the new cases in permanent driver or e2e tests with self-contained sources. Keep throws in can-throw helpers and catch their failures in the test entry point.

1. **Owned local, positive and negative.** Declare `pub error TagErr { code: Int, note: String }` without `Copy`. Bind `val e = TagErr(code = 7, note = "n" + "-heap");`. Compile, link and run `throw move e;`. Have a typed handler verify both fields and return zero only on the expected event and payload. Change only the operand to `throw e;` with no later read. Require a checker error on `e` containing `cannot copy 'e'` and `is not Copy (use move e)`, with no parser, projection or internal error.
2. **Catch and propagate.** A helper throws a fresh `TagErr`. In a second function use `try { fail(); } catch e { throw move e; }`. Repeat with `catch TagErr(e)`. Make this the sole use of the binder. Compile and run through an outer typed catch, verifying the original event, payload and retained context. Exercise both same-function outer dispatch and propagation to the caller. Compare with `rethrow;` and test sibling arms with the same binder spelling. Require bare `throw e;` in either catch to fail with `use move e`. Check that the moved envelope has one owner and no second release.
3. **Owned match binder and generated receiver.** Compile and run a by-value statement match on a failing `Result<Int, TagErr>` with `Err(e) => { throw move e; }`. The bare version must name `e` in the hint. Run the same error through `or_throw()` to exercise generated `throw move self;` and verify typed dispatch. Keep expression-match exits rejected for control flow.
4. **Copy and moved-from state.** Run the two bare `CopyErr` controls above. Also throw an explicitly moved `CopyErr` and reject a later read on the exceptional edge, as for the non-`Copy` controls. Check the post-check HIR retains an explicit move and contains no invented move for a bare read.
5. **Syntax and boundaries.** Cover zero-field, unqualified, dotted and event-FQN constructors, including argument validation. Reject non-error names, borrowed binders, projections, `throw move obj.field;` and attempts to use general expressions. Verify `rethrow;` remains catch-only. Check generated `throw_self` with and without stdlib synthesis. Run accepted shapes as linked binaries and assert observable outcomes. Run the focused migrated tests only after approval.
6. **Bindings named `error`.** Repeat the local and catch tests with `val error = TagErr(...);`, `catch error` and `catch TagErr(error)`, plus a parameter `error: TagErr`. Compile and run `throw move error;` in each case and verify the payload in the outer handler. For each non-`Copy` case, require `throw error;` to reach the checker and report `cannot copy 'error'` with `use move error`. A syntax error fails the test. For a `CopyErr` local named `error`, compile and run `throw error;` and verify that the handler can still read the original local.
7. **Owned closure capture.** Invoke a throwing closure with `captures(move e)` once. Compile and run `throw move e;` in its body and check the original payload in the caller's catch. For a non-`Copy` capture require `throw e;` to give the move hint. The separate callback call-once finding covers repeat invocation and callback eligibility.
