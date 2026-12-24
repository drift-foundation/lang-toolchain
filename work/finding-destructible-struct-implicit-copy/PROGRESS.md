# Progress: a Destructible value is never implicitly copied (0.40.0)

Implementer-owned. Source commit `92044d14` (0.39.0, ABI 23). Status: **ready for review**.
Every command ran in the drift-lang worker image, artifacts under `$TMPDIR`. Logs and counts are in the handoff.

## Root cause

The FINDING's hypothesis is right, and there is a second, independent hole.

1. **ConstShare synthesis (Confirmed).** `const_share_synth.py` derived `ConstShare` for a struct or variant from its
   fields alone. `Int` and `String` fields qualify, so `Res` got a `const_share()` that rebuilds it field by field.
   `_require_copy_value` / `_walk_implicit_cs` in `type_checker.py` then accept a bare read of a ConstShare type and
   wrap it in that call: two values, two `destroy`. `copy_status(Res)` was already False, which is why `copy h`,
   `xs[0]` and `w.r` through a reference were rejected before. Fix: a type with a `Destructible` impl is not a
   candidate (struct, generic struct, variant). One exclusion at the source covers every consumer of the proof: bare
   reads, `&T -> T` slots, `require T is ConstShare`, `const_share()` calls, package metadata, and any type that
   contains such a type.
2. **Structural Copy walk (Confirmed, found while probing).** `TypeTable.copy_status` refused structs with a
   destructor but not variants, so `struct W { v: V }` with a Destructible variant `V { A(n: Int), B(m: Int) }` was
   Copy: `val a = w` destroyed `V` twice. Fixing only (1) would have left it. Both kinds now use one check.

Comments in `type_checker.py` and `hir_to_mir.py` that recorded the ConstShare gap as open now describe the current state. The
guards they explain stay: a consume intrinsic must still move a ConstShare argument, and a type declaring both `Copy`
and `Destructible` must still move at a consume.

`val a: T = r` / `return r` with `r: &T` used to reach "cannot copy value of type 'T'" (at `<unknown location>`) only
because the wrong ConstShare proof let the coercion start. After the fix they reported "return type 'Ref' does not
match declared type 'T'", which fails `test_return_negative_destructible_still_rejected`. The slot now reports
the copy message itself, with the source location, for every `T` that may not be duplicated. The test is unchanged.

Refactor triggers: scanned `doc/refactor_triggers.md`. None matches. This is a type-level capability derived where it
must not be, not an implicit-consume position, a String/Arc ownership path or an FFI-handle leak.

## `Copy` together with `Destructible` (for the owner)

The brief asks whether the spec allows it. **It does not say.** §4.3 says `Copy` does not imply "no drop"
and gives `String` as the example; §5.11 says `destroy` runs exactly once at scope exit; nothing allows or forbids
a user type declaring both. Observed, before and after: it compiles, a bare read copies, `destroy` runs once per copy.
Left as it is. If it should be an error, that is a spec decision and a separate Job.

## Regression first

| Shape | Source commit | Candidate |
|---|---|---|
| let, assignment, call argument, return of a local / parameter, struct field init, variant payload, ternary, match-arm binder | compiles, `destroy` twice | rejected, `cannot copy 'h': ... (use move h)` |
| struct or variant containing it; Destructible variant; struct containing that variant | compiles, `destroy` twice | rejected, same hint |
| array literal `[h]` | compiler `AssertionError` | rejected, same hint |
| generic struct `require T is ConstShare` | unrelated errors at the declaration | rejected, same hint |
| `xs[0]`, `w.r` with `w: &Holder`, `copy h` | rejected | rejected |
| `move h`, borrow, by-value `self` method, `for x in xs`, `xs.push(h)` | `destroy` once | `destroy` once |
| `val a = w.r` with owned `w` | `destroy` twice | **still twice**, see below |
| Copy struct, String struct without a destructor, `ConstArc<Res>` | duplicates | duplicates |

Tests:
- `lang/tests/driver/test_destructible_never_implicitly_copied.py`: all negative sites, plus compile-and-run of the
  positive fixture. On the source commit: 2 failed, 2 passed (`xs[0]` and the positive are controls).
- `lang/tests/codegen/e2e/destructible_scalar_fields_bare_read_rejected`: on the source commit it exits 0, expected 1.
- `lang/tests/codegen/e2e/destructible_scalar_fields_destroyed_once`: counts every `destroy`; passes on both.

## Newly rejected code

- **stdlib**: none. Synthesis never ran for `std.*`; every stdlib type with a destructor is a struct with a raw
  buffer, pointer, handle, `Arc` or reference field.
- **examples**: none. `maybe_uninit_local.drift` has the only such type and its use is a consume intrinsic, which moves. That
  example does not compile on the source commit either (`E_REDUNDANT_ARG_BORROW` on `&mut slot`, unrelated, left).
- **lang/tests**: none. `find_affected_types.py` lists the types with a destructor and only scalar / String fields;
  the driver and stage2 files and the e2e cases it lists were run (of `test_driftc_package_v0.py` only the three
  Destructible tests; `lang/tests/memcheck/test_variant_flag_retirement.py` is in the owner's list below). No existing
  test or fixture was edited.
- **Downstream: not enumerated.** drift-mariadb-client, drift-net-tls, drift-web and drift-workflows are not in the
  worker's input. For the owner: `python3 work/finding-destructible-struct-implicit-copy/find_affected_types.py REPO...`
  lists the candidate types, and building with 0.40.0 reports each site. Rebuild their packages: one built
  before 0.40.0 carries the wrong derived impl.

## Found on the way, not fixed here

- `val a = w.r` on an owned `w` still copies the field: `work/finding-owned-field-read-implicit-copy` (its own Job).
- **New, LANGUAGE_BUG, needs its own finding:** an array literal of a bare ConstShare value aborts the compiler:
  `pub struct L { pub text: String }`, `val a = L(text = "x"); val xs = [a];` gives `AssertionError: implicit
  ConstShare wrap discipline violated`. Same on the source commit. `_walk_implicit_cs` has no case for array literals.
- `xs.push(h)` moves a bare non-Copy `h` without `move` (also `core.Box`; pinned by e2e
  `array_push_move_non_copy_implicit`). Not a copy, but §1.3 says a call never moves a bare name silently.
- §4.2's `struct File { fd: Int }` has no destructor and no `Copy` impl and is described as move-only. The compiler
  treats a scalar-only struct without a destructor as Copy. The brief asks to keep that; the mismatch is the owner's.

## Version

`DRIFTC_VERSION` 0.39.0 -> 0.40.0 (language acceptance changes); this Job opens the 0.40.0 history entry.
`DRIFT_RT_ABI_VERSION` stays 23: no runtime signature, layout or calling convention changed.

## For the owner to run (sanitizer lanes, not run here)

```sh
C="destructible_scalar_fields_destroyed_once for_in_byvalue_constshare_local destructible_nested_field_destroy_side_effect"
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $C
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $C
PYTHONPATH=. ./.venv/bin/python3 -m pytest lang/tests/memcheck/test_const_share_memcheck.py \
  lang/tests/memcheck/test_const_share_phase1_synthesis_memcheck.py \
  lang/tests/memcheck/test_const_share_phase4_variants_memcheck.py \
  lang/tests/memcheck/test_const_share_phase5_implicit_duplication_memcheck.py \
  lang/tests/memcheck/test_ref_to_value_arg_coercion_memcheck.py \
  lang/tests/memcheck/test_consume_intrinsic_uaf_carrier.py lang/tests/memcheck/test_maybe_uninit_local_uaf.py \
  lang/tests/memcheck/test_variant_flag_retirement.py
```

The two new e2e cases join the ownership-corpus universe, so the next `just ownership-corpus-verify` / promote (already
due for 3.15) will include them.
