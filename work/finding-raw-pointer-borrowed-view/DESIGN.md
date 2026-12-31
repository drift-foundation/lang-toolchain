# Design: declaring that a raw pointer in a struct is a borrow

Source commit `e671ceba` (0.41.0, ABI 23). Status: **proposed; needs owner approval of new syntax and spec text.** Nothing
in `lang/`, `stdlib/` or `doc/` is changed. `prototype.patch` is evidence, not the implementation.

## 1. The bug (Observed)

`std.runtime.ScopedStack.push` is a safe call. The `ScopeGuard<T>` it returns keeps a `mem.Ptr` to the stack, and its
destructor pops through that pointer. The origin analysis (`stage1/ref_origins.py`) treats a raw pointer as an alias,
not a borrow, and `TypeTable.contains_ref` answers NO for it. So this safe program compiles, and its guard
writes to a dead stack frame:

```drift
fn mk() nothrow -> rt.ScopeGuard<Int> { var st = rt.scoped_stack<type Int>(); return st.push(1); }
```

Accepted on the source commit as well: the guard returned through a local, an `Optional`, a struct, a `Box` or a helper
function; stored in an outer variable, an outer array or through a `&mut` parameter; stored in the thread registry
(that program crashes, signal 11); ending a block as its value; moved into an escaping callback.

LANGUAGE_BUG: yes. No entry of `doc/refactor_triggers.md` matches. The nearest, "FFI-handle lifecycle lint", is about
owned handles that are never freed.

## 2. Proposal: `@borrowed` on a raw-pointer field

```drift
pub struct ScopeGuard<T> {
	@borrowed stack_ptr: mem.Ptr<ScopedStack<T>>,
	active: Bool
}
```

- **Meaning.** The struct borrows what this pointer points at. A value of the struct obeys the return, store, block and
  capture rules of a struct with a `&` field pointing there.
- **What it borrows from is computed, not written.** The analysis already follows a raw pointer back to the reference it
  was made from (atoms `H(b)` and `HA(i)`). When a pointer goes into a marked field, `H(b)` becomes `L(b)` and `HA(i)`
  becomes `A(i)`. `push` therefore gets the summary "the result borrows from `self`" with no annotation on `push`.
  Wrappers and generic functions follow, and packages do through the existing `origin_summaries`.
- **It takes no loan.** The owner can be used while the view lives. Nested guards need this: `st.push(2)` borrows the
  stack mutably while the first guard is alive.
- **Where it is allowed.** Only on a struct field of type `Ptr<T>` / `RawPtr<T>`; anything else is a compile error.
- **What does not change.** Layout, field type, `Copy`, destruction, calling convention. ABI stays 23.

### Alternatives

| | Verdict |
|---|---|
| **A. `@borrowed` on the field** | **Recommended.** Says which pointer borrows, so a struct can hold one borrowed and one owned pointer. One line per type. |
| B. No new syntax: `ScopeGuard` holds `&ScopedStack<T>` instead of the pointer | Works today (section 3) and needs no approval, but fixes one type and leaves the language gap: any `unsafe` author has the same problem. It writes through a shared `&`, and works with nested guards only because a reference inside a struct takes no loan yet. When that known gap is closed, the second `push` would be rejected. |
| C. Marker on the type (`@borrowed struct ..`) or a trait implemented by the author | Does not say which pointer borrows. The analysis would have to treat every pointer in the struct as one. |
| D. Marker on the function (`push` returns something borrowed from `self`) | A new constructor function without the marker is silently unchecked, and `contains_ref` still cannot see the type. |
| E. Treat every raw pointer in a struct as a borrow | Rejects correct owners: `OwnedCStr`, `RawBuffer`, `Box`, `Arc`. |

## 3. Evidence (Observed)

The prototype is `prototype.patch`; the programs are in `probes.py`. Each program was checked, then compiled and run if
accepted. "Base" is the source commit.

| Probe | Base | Prototype |
|---|---|---|
| `return`, `return_local`, `return_optional`, `return_struct`, `return_box`, `helper` | accepted | rejected: `returned value holds a reference to 'st', which does not outlive the function` |
| `store_outer`, `store_array`, `store_param` | accepted | rejected: `cannot store a reference to 'st' ..` |
| `store_registry` | accepted, crashes (signal 11) | rejected |
| `block_value`, `capture` | accepted | rejected |
| `ok_scoped`, `ok_param`, `ok_ret_registry` (valid) | run, 0 | run, 0 |
| `u_local`, `u_ptr_local`, `u_ptr_helper`, `u_assign`, `u_assign_callee` (a user type, pointer set in several ways) | syntax does not exist | rejected |
| `u_ok` (valid) | syntax does not exist | runs, 0 |

- A generic type with a marked field in a package: the consumer's escape is rejected and its valid use runs.
- These e2e programs compile, exit 0, and match their expected log lines where they have any: `optional_scopeguard_ssa`,
  `std_runtime_scoped_stack_basic`, `std_log_context_scoped`, `std_log_context_nested_scopes`,
  `macro_log_app_logging_context`. No in-tree Drift source had to change apart from the marker.
- Existing tests on the prototype: 377 passed, none failed or skipped, in 2958 s with `-n4`: `lang/tests/driver/test_ref_containing_escape.py`,
  `lang/tests/driver/test_ref_origins_fail_closed.py`, `lang/tests/driver/test_std_log_resolver_scoped_stack.py`,
  `lang/tests/stage1/test_ref_origins_package_summaries.py`, `lang/tests/core/test_type_table_contains_ref.py`.
- Alternative B was built too: `return` and `store_outer` are rejected; `ok_scoped`, `ok_param`, `ok_ret_registry` run.

**The prototype has two holes** the implementation must close:

1. `u_replace`: `mem.replace(g.p, new_ptr)` into a marked field is accepted. The prototype converts only in constructors
   and assignments. The conversion belongs in the common store routine, so that intrinsic writes and stores made by
   a callee go through it.
2. `u_on_int`: the marker on a field that is not a raw pointer is accepted silently.

## 4. Which stdlib types get it

Test used: can **safe** code reach freed memory through the value, by a method or the destructor?

| Type | Pointer | Marker |
|---|---|---|
| `std.runtime.ScopeGuard<T>` | into the caller's `ScopedStack`; the destructor uses it | **yes** |
| `std.concurrent.MutexGuard<T>` | `value_ptr`, next to `mtx: &Mutex<T>` | not needed, already seen through `mtx` |
| `std.ffi.CArgv` | argv vector owned by `CStringScope` | **no**, see below |
| `std.ffi.ReleasedCBytes` | owned block after `release()`; from `OwnedCBytes.get()` it is a view | no: one type for both cases, and safe code only gets a `Ptr` back |
| `std.ffi.OwnedCStr`, `OwnedCBytes`, `CStringScope`; `RawBuffer` and everything built on it (`Box`, `Arc`, `StringBuilder`, `Deque`, `HashMapCore`, `TreeMap`, `ResultState`, `io.Buffer`, `TypeBox`) | owned | no |
| `std.sync.Handle`, `RefToken` | an integer | no: no safe dereference |

`CArgv` is a borrowed view, but safe code can only read its count and get the `Ptr` back; reading through that needs
`unsafe`. `CStringScope.cstr` hands out a bare `Ptr` under the same contract. Marking it would also fail today. `argv`
points into a buffer held by a local and then moves that buffer into the scope, so the analysis names the local as the
owner and rejects correct code (`u_heap` reproduces this pattern). That needs the analysis to follow heap blocks through moves.

## 5. What stays open (Observed)

- `val g = st.push(1); eat(move st);` is accepted: the stack is moved away while a guard is alive. A struct with a real
  `&T` field has the same gap (`ref_moved_owner` crashes on base). It is recorded in `doc/history.md` under 01W: "A
  reference inside an aggregate still takes no loan". **So this Job closes return, store, block and capture
  escapes, but not every use after free through a guard.**
- A guard stored in a variable declared before the stack in the same scope is accepted (`same_scope_order`): the known
  declaration-order gap of the store rule, also shared with `&T`.
- A pointer of unknown origin (an `extern` result, an integer cast) in a marked field is not checked.

## 6. Proposed spec text (not applied)

**§5.14.1**, replace "Borrowed view types (for example `ByteSlice`, `MutByteSlice`) are never `Unborrowed`.":

> - Borrowed view types are never `Unborrowed`: `ByteSlice`, `MutByteSlice`, and any struct with a field marked
>   `@borrowed` (§15.6.1).

The wording approved with Job 07Y says a raw pointer is `Unborrowed` whatever `T` is. That stays true of the pointer. The
rule above is about the struct that holds it, and takes precedence over the field-by-field rule.

**§9.3**: `` Decorator markers: `@tombstone`, `@test_build_only`, `@intrinsic`, `@borrowed`. ``

**§15.6**, new subsection:

> #### 15.6.1. Borrowed raw-pointer fields (`@borrowed`)
>
> A struct field of type `Ptr<T>` / `RawPtr<T>` may be marked `@borrowed`. The mark states that the struct does not own
> what the pointer points at, and that a value of the struct is valid only while that storage is.
>
> ```drift
> pub struct ScopeGuard<T> {
>     @borrowed stack_ptr: mem.Ptr<ScopedStack<T>>,
>     active: Bool
> }
> ```
>
> - A value of the struct is a borrowed view of the storage the pointer was made from. It may not be returned, stored,
>   captured or handed out of a block beyond that storage, as if the field were a reference to it.
> - The storage is found by following the pointer back to the reference it was made from, through locals, casts, offsets
>   and calls. A pointer that was not made from a reference the compiler can see is not checked; the unsafe code that
>   made it is responsible.
> - The mark takes no loan: the owner may be read, written and borrowed while the view exists.
> - The mark does not change the field's type, the layout of the struct, or whether it is `Copy`.
> - `@borrowed` on any other field is a compile-time error.

**`drift-lang-grammar.md`**: `StructField ::= "@borrowed"? "pub"? NAME ":" TypeExpr`.

## 7. Implementation after approval

1. Grammar, AST, `StructFieldSchema.is_borrowed`; error for a field that is not a raw pointer, also for a type parameter.
2. `contains_ref`: YES for a struct with a marked field.
3. `ref_origins.py`: the conversion in the constructor and in the common store routine (closes `u_replace`).
4. Packages: `is_borrowed` is required in each struct field entry. An older package is refused with the existing "rebuild
   the package with this compiler" kind of message, not a `KeyError`. There is no fallback reader.
5. `ScopeGuard`: the marker and its doc comment. Spec and grammar text as approved. A `###` section in `doc/history.md`
   with the migration: declare the stack before, and in a scope at least as long as, whatever keeps the guard.
6. New tests, no existing test edited:
   - `lang/tests/driver/test_borrowed_pointer_field.py`: every row of section 3, check-only and compile; valid ones run;
     a package producer and consumer; an old package refused; `mem.replace`; the misplaced marker.
   - `lang/tests/core/test_type_table_borrowed_field.py`: `contains_ref` for a marked, unmarked, nested and generic struct.
   - e2e cases `scope_guard_escape_rejected` and `scope_guard_nested_scopes`.

Version 0.41.0 and ABI 23 are kept.

## 8. Questions for the owner

- **Q1.** Approve `@borrowed` on a raw-pointer struct field (A) with the text of section 6? Recommended: yes. The fallback
  that needs no new syntax is B; it fixes `ScopeGuard` only.
- **Q2.** Leave `CArgv` unmarked (section 4)? Recommended: yes, and keep its doc comment as the contract.
- **Q3.** Accept that moving the stack away under a live guard stays open here, as it is for `&T` in a struct? Recommended:
  yes. It is a loan problem and needs its own Job, which would cover both.
