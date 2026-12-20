# TODO

## Open defects (to confirm, then fix)
- `&Concrete` -> `&Interface` coercion gap: a borrowed concrete value is not accepted where a borrowed interface is expected; the accompanying `[2133]` diagnostic is misleading. Reported downstream (DriftQuery). Needs a minimal repro against the current tree before any fix.
- `std.io` regular-file APIs block the carrier thread: they still run their syscalls inline instead of on the shared bounded blocking pool, contrary to the stdlib contract that all public IO is safe to call from virtual threads.

## MVP
[FFI / ABI]
- `doc/design/drift-lang-abi.md` documents the v1 ABI; still to do before freezing:
  - Variant layout intent (tag width rules, payload alignment, field order) and what is stable vs internal.
  - Current string/array/buffer representations at ABI boundaries.
  - An explicit NOT YET STABLE banner + checklist for freezing.

[Operators]
- Pin operator overloading MVP: define operator->trait desugar rules (e.g., `a + b` -> `Add::add(...)`), scope/prelude policy, and by-ref/by-value signature contract; add tests. Keep this aligned with the "free function vs receiver" resolution decision.

## Post MVP
[Macros]
- User-defined macro system (currently built-in only: log.info!/debug!/error!).

[String]
- `char_length()` for grapheme-cluster counting (`byte_length()` only today).
- String slice/span view types.

[Interfaces]
- Consuming receiver (`move self`) for interface methods.

[Optional]
- `Optional<T>` combinators beyond `unwrap_or` (`is_some`, `map`, `filter`).

[Containers]
- Trait-based collection literal desugaring (`CollectionLiteral`/`MapLiteral`).
- Start migrating Array into stdlib (define `struct Array<T>` and move compiler lowering to that ABI).

[FFI / ABI]
- Fixed-width primitive FFI type mappings documentation.

[Loops]
- Range syntax (`for i in start..end { }`) for counting-form for loops.

[Types]
- Tuple types (`(T1, T2, ..., Tn)`) with destructuring, componentwise Copy, and pattern matching.
- `Size` type for collection lengths/indices (reserved in the spec, unused in v1).

[Const]
- Composite const values: support aggregate constants such as `const Array<Int>` / `const Array<String>` with explicit const-eval and immutability/ownership rules (separate from local-const MVP literal-only support).

[Concurrency]
- Add ReentrantMutex (distinct from Mutex); define semantics and API surface.

[Traits]
- Compiler enforcement for `Send`/`Sync` trait bounds at spawn/thread-sharing boundaries (the marker traits are specified in spec §5.14; the checker does not enforce them yet).
  - Auto-impl: `Send` if all fields are `Send`; `Sync` if all fields are `Sync` (structural derivation like `Copy`).
  - Negative impls: types with interior mutability (`Cell`, raw pointers) must opt out explicitly.
  - Enforcement points: `vt_spawn`, `scope`, and any API that transfers ownership cross-thread must require `T: Send`; shared-ref cross-thread access (`&T` across threads) must require `T: Sync`.
  - `Arc<T>` is `Send + Sync` only when `T: Send + Sync`; `Mutex<T>` is `Sync` when `T: Send`.
  - Likely approach: extend the checker's trait-bound resolution to propagate `Send`/`Sync` constraints at call sites that cross thread boundaries, reject at typecheck time if unsatisfied.
- Compiler enforcement for `Unborrowed` marker trait (structural auto-impl checking).
- Dynamic dispatch and trait bounds: pin surface syntax and type rules for trait bounds / trait objects.
- `Array<String>.dup()` should require `String.dup()` and then lift `Array<T>.dup()` to `T: Dup`.

[Variants]
- Module-qualified constructor syntax: consider `Optional.Some(...)` ergonomics once namespacing rules are pinned (keep current `TypeRef::Ctor(...)`).
- Variant pattern ergonomics: consider rest/wildcard patterns and richer exhaustiveness diagnostics (named-field construction + named binders are implemented).
- Variant external ABI: freeze and document a stable ABI in `doc/design/drift-lang-abi.md` once FFI/packages demand it (currently compiler-private).

[Tooling / Packages]
- Multi-source deterministic selection rules (stable source ordering + tie-break + precedence) so identical inputs resolve identically.
- Sharper index/identity mismatch errors (print claimed vs observed identity, signer, source id, mismatch axis).
- `drift doctor` (sources, index sanity, trust graph, lock/cache consistency, toolchain compatibility).
- `drift fetch --json` (machine-readable resolution/verification report for CI/IDE).
