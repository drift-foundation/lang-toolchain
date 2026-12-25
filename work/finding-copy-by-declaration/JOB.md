# Job brief: Copy only by declaration; no Copy + Destructible; ReleasedCBytes move-only

Read `FINDING.md` and `work/finding-copy-contract/PROPOSAL.md` (decision record). Log in `PROGRESS.md`
(implementer-owned). AGENTS.md applies (regression first, no semantic masking, Checker/Lowering Rules 1-3,
refactor-trigger scan, Boundary Contract Guardrails).

## Deliverable

1. **Count first.** Before changing behaviour, record in `PROGRESS.md` every type in `stdlib/`, `examples/` and
   `lang/tests/` that is `Copy` today only through field-shape derivation (method stated), and which of them are
   actually duplicated implicitly somewhere (the sites that will break).
2. **Regressions first** (fail on the source commit): `struct Conn { id: Int }` with `val b = conn;` is rejected
   with the move hint; `implement core.Copy` on a `Destructible` type is rejected with a diagnostic naming both
   traits; `ReleasedCBytes` copied then freed twice is rejected.
3. **Compiler:** `copy_status` no longer derives `Copy` from fields for structs or variants; a variant whose
   alternatives carry no fields stays `Copy` automatically; everything else is `Copy` only through an
   `implement ... Copy` (including conditional generic impls). Reject `implement Copy` on a type that implements
   `Destructible` (declared or derived). Keep the existing check that every field of a declared `Copy` type is
   `Copy`. `BitCopy` fast paths unchanged. One central decision, no per-site guards.
4. **stdlib, per type, by the decision-5 test** ("can any operation release, close, free or consume what it
   names?"):
   - plain data (dates, times, ids, options, results of finds, codecs' state records, `Uuid`, `PollEntry`,
     `FileKind`, ...): add `implement core.Copy for T {}`;
   - handles and owning tokens stay move-only: `TcpStream`, `TcpListener`, `UdpSocket`, the `Atomic*` cells,
     `ReleasedCBytes` (remove its `Copy` impl; doc comment: "an owning token, freed exactly once with
     `cbytes_free`");
   - declared views stay `Copy` (stdio/configured streams, `Executor`, `BlockingExecutor`, `CArgv`,
     `Handle<T>`, `RefToken<T>`, `mem.Ptr<T>`).
   List every stdlib type and its verdict in `PROGRESS.md`; migrate stdlib and `examples/` call sites (`move`,
   borrow, or the opt-in), never by weakening the rule.
5. **Tests:** the owner approved (2026-12-24) editing existing tests to align them with the approved spec
   (Copy only by declaration, no Copy + Destructible, `ReleasedCBytes` move-only): typically
   `implement core.Copy for T {}` on a fixture's plain-data type, or `move` / a borrow at a site that relied on
   a field-derived copy. List every edited test file and why in `PROGRESS.md`; an edit for any other reason
   needs the owner. New tests: positive and
   negative driver tests for each rule above; compile-and-run companions (Rule 3) for a fieldless variant copied
   by value, a declared `Copy` struct, and a moved handle destroyed once.
6. **Spec:** apply exactly the four edits below (owner-approved 2026-12-24); change nothing else.
7. **Version:** 0.42.0 (set it if main is below; extend its `doc/history.md` entry if another 0.42 Job opened
   it). Migration notes: what now needs `implement core.Copy`, which stdlib types became move-only
   (`TcpStream`, `TcpListener`, `UdpSocket`, `Atomic*`, `ReleasedCBytes`) and what to write instead (`move`, `&T`,
   `Arc<T>`). `DRIFT_RT_ABI_VERSION` stays 23 unless a boundary changes (say why either way).

## Approved spec edits (apply verbatim, on top of 00T's §4.3 text)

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

## Verification

`sh tools/baton/verify.sh` plus the specific new and touched test files. No directory sweeps; list the e2e cases,
the full-suite command and the sanitizer commands for the owner in the handoff (this change touches many
fixtures: the owner runs the full suite).

## Out of scope

Downstream repos (not in the checkout): `FINDING.md` lists their types for the owner. `ConstShare` in Copy places
(Job 00T). User-defined copy hooks.
