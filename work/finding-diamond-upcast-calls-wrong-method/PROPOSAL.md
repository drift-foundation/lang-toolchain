# Proposal: a vtable contains the complete vtable of each parent (OWNER APPROVAL NEEDED)

Nothing in `lang` or `doc` is changed yet. The layout below was tried in a scratch copy of 09c58783.

## Diagnosis, checked on 09c58783

- **Confirmed.** The brief is right. `J` has the segments `[J, M, L, I]`; an upcast to `M` points at `M`, and a call through `M` takes `I` from `[M, I]`.
- **Observed.** `main.drift` exits 3 instead of 42, and so does the second upcast to `I`. A `J` converted to `L` (the last parent) or directly to `I` is right.
- **Observed, worse than reported.** `destructor.drift`: where `L` has no methods, the slot holds the drop function of the segment after it. `m.i()` runs
  the destructor of the value, which is then destroyed again at scope end.
- **Observed.** `every_parent.drift` (several methods, other signatures, nested diamond) exits 1.
- **Observed.** `Arc` is not affected: `as_interface<type M>()` is accepted neither on an `Arc<J>` nor on an `Arc<W>` where `W` implements `J` only. A `&J` is not
  converted to `&M`.
- No entry of `doc/refactor_triggers.md` matches.

## Layout

`VTable(C) = Segment(C) | VTable(P1) | VTable(P2) | ...`, parents in declared order. In the scratch copy it takes one new function in `types_core.py`, its use in
`interface_segment_offsets`, and one line in `_ensure_interface_vtable`. `main.drift`, the second upcast, `destructor.drift` and `every_parent.drift` are
right there, and `test_iface_call_slot_local.py` and `test_interface_parent_from_another_module.py` pass.

- A hierarchy where every ancestor has one path keeps its present layout.
- Cost: an ancestor is repeated once per path. A chain of n stacked diamonds repeats the top one 2^n times.
- Calls and upcasts cost what they cost today (one constant offset).

Alternative, not recommended: keep one copy per ancestor and store in each segment pointers to the vtables of the parents. The size is linear, but an upcast
needs a load per level, and so does a call of an inherited method.

## Replacement text for `doc/design/drift-lang-abi.md`

§4.1 and §4.6 stay. The text from the heading of §4.2 up to, not including, the heading of §4.6 becomes:

<!-- BEGIN TEXT -->
## 4.2 Vtable layout: complete parent vtables

Each interface `I` has a **segment**:

```
Segment(I) = [ drop_ptr, I.method0, I.method1, ... ]
```

* **Slot 0** is the drop function pointer (`void (i8*)*`) for the boxed value.
* Method slots follow in **declared method order**.

The vtable for a boxed value of static interface type `C`, which extends the parents `P1, P2, ...`, is the segment of `C` followed by the **complete vtable of each parent**, in **declared parent order**:

```
VTable(C) = Segment(C) | VTable(P1) | VTable(P2) | ...
```

All segments of one vtable are for the same concrete type and hold the same `drop_ptr`.

An ancestor that `C` reaches by several paths (a diamond) has **one copy of its vtable per path**. With `M : I`, `L : I` and `J : M, L`:

```
VTable(M) = Segment(M) | Segment(I)
VTable(L) = Segment(L) | Segment(I)
VTable(J) = Segment(J) | Segment(M) | Segment(I) | Segment(L) | Segment(I)
```

The copies must not be merged. Code that holds an `M` knows only `VTable(M)`, so the ancestors of `M` must be at the same offsets from `Segment(M)` in every vtable that contains it.

## 4.3 Method dispatch

* The call site computes the slot index for the **static interface type** `C` and the interface `A` that declares the method (`C` itself or an ancestor):

```
slot = offset(A in VTable(C)) + 1 + method_index
```

* `vtable_ptr` points at the start of a complete `VTable(C)`, so `slot=1` is the first method of `C`.

## 4.4 Ancestor offsets

`offset(A in VTable(C))` is the slot index at which the **first** copy of `VTable(A)` starts in `VTable(C)`; `offset(C in VTable(C)) = 0`.

All copies of `VTable(A)` in one vtable have the same content, so the choice is not observable. It is fixed to keep the emitted code deterministic.

## 4.5 Upcast rule

Upcasting `C -> A` **retargets** the vtable pointer:

```
vtable_ptr = vtable_ptr + offset(A in VTable(C))
```

The result points at a complete `VTable(A)`, so calls and further upcasts through `A` need nothing from `C`. `data_ptr` is unchanged.

<!-- END TEXT -->

## Versions

- **`DRIFT_RT_ABI_VERSION`: recommended to stay 24.** §7.1 lists vtable changes as a reason to bump, under the condition that artifacts must be rebuilt.
  - **Confirmed.** None must be: a package payload holds HIR (`hir_funcs`), no vtable, slot or upcast offset. The consuming compiler computes all three.
  - **Confirmed.** The C runtime reads one kind of vtable, a callback's `{ drop, call }` (`DriftCallbackVTable`, `thread_runtime.c`). Callbacks have no
    parents, so theirs does not change.
  - **Confirmed.** ABI 24 is new in the unreleased 0.41.0.
  - A bump to 25 would also need an edit of the existing test `test_abi_mismatch_bidirectional_23_24`, which asserts 24.
- `PAYLOAD_VERSION` stays 5: the format does not change. `DRIFTC_VERSION` stays 0.41.0.

## Questions

1. Is the layout approved, with the text between the markers, verbatim?
2. Does `DRIFT_RT_ABI_VERSION` stay 24 (recommended), or go to 25 with permission to change the 23/24 test?
