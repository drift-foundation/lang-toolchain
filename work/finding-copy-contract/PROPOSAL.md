# What "is Copy" guarantees — proposal for the owner (not a spec edit)

Status: **Open — owner decision.** Nothing here changes `doc/design/drift-lang-spec.md` until approved.
Trigger: the array-literal crash (`val c = core.const_arc(5); val xs = [c];` → `AssertionError: implicit
ConstShare wrap discipline violated`; same for `{ "a": c }`). Its fix depends on whether `ConstShare` counts
where the spec says "requires Copy".

## 1. What the spec says today (Confirmed, quoted)

- §1.3 rules: "`copy x` — for `Copy` types only — creates a value duplicate. `x` remains usable; the duplicate
  is an independent owner of a fresh value."
- §1.3.1 table, `copy x`: "New value-identity; no shared state", "where the new owner is conceptually
  independent". `share x`: "Same identity; **second** owner of the same resource" — "Aliasing becomes real
  and visible."
- §4.3: "A type is `Copy` when the compiler may duplicate it implicitly at duplication points; this must be
  **O(1)**. `Copy` does **not** imply 'no drop': some `Copy` types (e.g., `String`) require semantic copying
  with retain/release under the hood."
- §4.2: every type is move-only by default; `struct File { fd: Int }` is the move-only example.
- §12: "non-empty array literals require `T` to be `Copy`"; "Direct indexing (`arr[i]`) is **Copy-only**".
- `ConstShare` is not defined in the spec. It is defined in `stdlib/std/core/shareable.drift`: "another owner
  of the same underlying immutable data … aliasing is not observable", O(1) refcount, `&mut` of a
  `ConstShare` value rejected, a bare read becomes a synthesized `const_share()` call. User types get it only
  by composition (every field `ConstArc<U: Frozen>`, another `ConstShare`, or a `Frozen + Copy` scalar).

## 2. Where the tree already disagrees with "no shared state" (Observed, stdlib at 716268a8)

- `String`: `Copy` **and** `ConstShare` (`core.drift:588`, `shareable.drift:224`). It shares bytes; nobody can
  mutate them, so the sharing is unobservable. §4.3 blesses this.
- Handle types that are `Copy` and share **observable mutable state** with every duplicate:
  - fd handles: `InputStream`, `OutputStream`, `Process{Stdin,Stdout,Stderr}Capability` (`{ fd: Int }`):
    every copy names the same fd, so a read through one moves the file position the others see (Inferred
    from the field shape; not run).
  - `Executor { policy, handle: Int }`, `BlockingExecutor`: every copy drives the same executor.
  - raw pointers: `ReleasedCBytes { ptr, len }`, `CArgv { argv, argc }`.
  - `JsonCursor { node: Optional<&JsonNode> }` holds a borrow; borrows are freely duplicable, so this one is
    fine under any reading.
- Compiler: a struct whose fields are all scalars and that has no destructor is treated as `Copy` without an
  impl, contradicting §4.2's `File` (00M noted this).

## 3. Proposed guarantee (Proposed)

> A type `T` is `Copy` iff duplicating a `T` value is **O(1)** and **observationally independent**: after
> `val b = a` (or any implicit duplication), no operation on `b` — including its drop — is visible through `a`,
> and vice versa. Duplication may retain/release shared storage only when that storage is immutable.
> A `Copy` type has no user destructor (`Destructible`): a destructor that runs once per duplicate cannot
> manage a resource the duplicates share, and one that manages nothing needs no destructor.

Consequences:
- `ConstShare` meets this guarantee by construction (immutable shared data, refcount drop). Proposed: the
  spec defines `ConstShare` and states that its values are **implicitly duplicable** exactly like `Copy`; every
  "requires `Copy`" place (array literal elements, `arr[i]`, `copy x`, implicit duplication at bare reads)
  reads "requires `Copy` or `ConstShare`", with the duplicate made by `const_share()`.
- `Arc<T>` does **not** fit and should not: it is the `Share` type (§1.3.1) — aliasing is real and observable
  through `get_mut`/`BorrowMut`. It stays behind the explicit `share x` keyword. `ConstArc<T>` fits (that is
  the point of `ConstArc`: the `T: Frozen` bound makes the sharing unobservable).
- The `Copy` + `Destructible` combination is rejected (today: allowed if declared, silently destroyed per
  copy).
- Handle types in §2 violate the guarantee. Options per type: (a) drop `Copy`, making them move-only (callers
  write `move`, or borrow); (b) make them `Share` (explicit `share x`); (c) keep them `Copy` and narrow the
  guarantee to "the *value* is independent; the external resource it names is not" — which makes `Copy` mean
  "bitwise duplicable", weaker than §1.3.1's "no shared state".

## 4. Decisions needed (Open)

Owner's tiebreak (2026-12-24): **if in doubt, prefer safe over convenience.**
Status so far: 1 = **agreed (option C)**: "`Copy` means duplication is O(1) — the cost is fixed by the type,
never by lengths, counts or contents known only at runtime (not a promise of cheapness) — and observationally
independent: nothing done to one duplicate, including its drop, is visible through another. Duplicates may
share storage only if that storage is `Frozen` (deeply immutable, no interior mutability) and owned by every
duplicate (refcounted). `Arc` stays behind `share a`." Immutability alone is not enough (`Box`, `Array`, `Conn`
counterexamples). Borrows are governed by the borrow checker, not this rule. 3 = **agreed, reject** (no legitimate case: Drift's `Copy` has no copy hook, so a destructor
is never balanced; refcounted shapes are `ConstShare`/`ConstArc` or `Share`/`Arc`). 4 = **agreed**: `Copy` only
by declaration (`implement core.Copy for T {}`, checked: every field Copy, no destructor; conditional generic
impls allowed); fieldless variants are `Copy` automatically (they cannot name a resource). Evidence: `std.net`
`TcpStream`/`TcpListener`/`UdpSocket { fd }`, drift-query `WriteTxn`/`ReadTxn`, `lang.atomic.AtomicInt` & co are
implicitly Copy today. Static count of undeclared auto-Copy types: stdlib ~39, downstream ~70 (half tests/archive),
lang/tests ~210. 5 = **agreed**: test = "can any
operation on the type release, close, free or consume what it names?" No -> non-owning view, `Copy` is fine
(stdio/configured streams, Executor, BlockingExecutor, CArgv, Handle<T>, RefToken<T>, mem.Ptr<T>). Yes -> owning
token, move-only: `ReleasedCBytes` (freed by `cbytes_free(b: ReleasedCBytes)`; copy + free twice = double free).
Decision 1 gains the sentence "a `Copy` type owns nothing that any of its duplicates could release".

1. Adopt "O(1) and observationally independent" as the `Copy` guarantee (§1.3 / §4.3 wording)?
2. Make `ConstShare` a spec-defined second route to implicit duplication, so the "requires Copy" places accept
   it? (Decides the array-literal fix: share each element, vs a clean rejection.)
3. Reject `Copy` + `Destructible`?
4. Scalar-only structs without an impl: implicitly `Copy` (compiler today) or move-only (§4.2 today)?
5. fd / executor / pointer handles (§2): (a) move-only, (b) `Share`, or (c) narrow the guarantee?

Each "yes" is a spec change plus a compiler/stdlib migration and a minor version bump; 5(a)/5(b) touch
stdlib APIs and the four downstream repos.

## 5. Draft spec wording for decisions 1 + 2 (Proposed; needs the owner's explicit approval)

**§4.3, replacing its first paragraph after the heading:**

> `Copy` is a marker trait defined in `std.core` (not auto-preluded). Use a qualified trait name
> (`std.core.Copy`) or import the module when writing trait requirements. A type is `Copy` when the compiler
> may duplicate its values implicitly at duplication points. Duplication must be:
>
> - **O(1):** its cost is fixed by the type (a fixed-size copy plus a fixed number of reference-count
>   retains) and never depends on lengths, counts or contents known only at run time. O(1) promises
>   predictability, not cheapness.
> - **Observationally independent:** nothing done to one duplicate, including dropping it, is visible through
>   another. Duplicates may share storage only if that storage is `Frozen` (deeply immutable) and every
>   duplicate owns it through a reference count. `String` is `Copy` on these terms: its retain/release runs
>   under the hood. `Arc<T>` is not: its owners observe each other's writes, so a second owner is made with
>   `share x` (§1.3.1).
>
> The internal `BitCopy` predicate still controls memcpy fast paths.
>
> **`ConstShare` values are duplicated the same way.** A `ConstShare` type (`std.core.shareable`) has only
> fields that are `ConstArc<U>` with `U: Frozen`, other `ConstShare` types, or `Frozen` `Copy` scalars; the
> compiler derives the trait and it is never written by hand. Such a type meets the guarantee above, so
> wherever this specification requires `Copy` for an implicit duplicate, an element, an index read or a
> `copy x`, a `ConstShare` value is accepted as well and is duplicated with `const_share()`.

**§1.3 rules, `copy x` bullet:** "for `Copy` types only" → "for `Copy` and `ConstShare` types only (§4.3)".

**§4.4:** "It fails at compile time if the operand is not `Copy`." → "It fails at compile time if the operand
is neither `Copy` nor `ConstShare` (§4.3)."

**§12 restriction bullet:** "non-empty array literals require `T` to be `Copy`." → "non-empty array literals
require `T` to be `Copy` or `ConstShare` (§4.3); a bare named element is duplicated, not moved."

**§12 indexing bullet:** "Direct indexing (`arr[i]`) is **Copy-only**; for non-`Copy` elements, use `get` or
borrow the indexed place." → "Direct indexing (`arr[i]`) requires `Copy` or `ConstShare` elements (§4.3); for
other elements, use `get` or borrow the indexed place."

## 6. Draft spec wording for decisions 3, 4, 5 (Proposed; needs the owner's explicit approval)

Written against the spec **after** Job 00T applies the §4.3 text of section 5. Target: label 0.42.

**§4.2, append after its first paragraph:**

> `Copy` is never inferred from a type's fields. A struct or variant is `Copy` only if it declares
> `implement std.core.Copy for T {}` (§4.3), even when every field is a scalar: `struct File { fd: Int }` names a
> resource, and only its author can say whether duplicating it is safe. The one exception is a variant none of
> whose alternatives carries a field (`variant Color { Red, Green, Blue }`): it names nothing and is `Copy`
> automatically.

**§4.3, add a third bullet to the duplication list (after "Observationally independent"):**

> - **Owns nothing a duplicate could release:** no operation on a `Copy` value may release, close, free or
>   consume what it names. A non-owning view (a borrow, a raw pointer, a name for a process-wide object such as
>   standard output) may be `Copy`; an owning token, which its holder must release exactly once, may not.

**§4.3, add after the `Job` example:**

> Declaring `Copy` is checked: `implement std.core.Copy for T` is rejected if a field of `T` is not `Copy`, or if
> `T` implements `Destructible` (§5.11). A generic type may declare `Copy` conditionally:
> `implement<T> std.core.Copy for Pair<T> require T is std.core.Copy {}`.

**§5.11, add after the trait definition:**

> A `Destructible` type is never `Copy`: declaring both is a compile-time error, because the destructor would run
> once per duplicate (§4.3). To give a value with a destructor several owners, wrap it in `Arc<T>`, or in
> `ConstArc<T>` when it is `Frozen`.

Decision 5 needs no spec text (`ReleasedCBytes` is a stdlib type): its doc comment changes from "a Copy VIEW" to
"an owning token, freed exactly once with `cbytes_free`", and its `Copy` impl is removed.
