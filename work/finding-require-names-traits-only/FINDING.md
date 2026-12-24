# Finding: `require` accepts interfaces; the spec allows only traits

LANGUAGE_BUG (conformance: the compiler accepts a form the spec calls invalid). Found by Job 00K, item 2 (the
re-check of require-bound `&T` dispatch). 00K called dispatch BY DESIGN; the owner ruled (2026-12-24) that the bound
itself is invalid.

## Spec (authoritative)

- §5.5 "Type-level trait requirements (`require`)", §5.6 "Function-level trait requirements", §5.6.1 "`require T is
  Trait` controls which instantiations are allowed".
- §6.7 table, "Use in generics": trait "required (`T is Trait`)", interface "invalid (`T is Interface`)"; "The two
  systems are orthogonal by design."
- Outlier: §6.16.1 item 2 says `Arc.as_interface<type I>()` is enforced "through the `require T is I` clause on the
  method". Owner ruling: that check is compile-time validation of the intrinsic, not a `require` clause.

## Implementation (Confirmed on 7e5ac403)

- `lang/driftc/traits/solver.py` ~370-421: an interface-aware path proves `require T is I` from an
  `implement I for T` entry (also a "callback interface impl" case above it). Added on purpose by an earlier fix.
- `lang/tests/driver/test_require_interface_impl.py` pins that user-level `fn f<T>(x: T) require T is Speaker`
  compiles (8 tests, positive and negative).
- `stdlib/std/core/arc.drift:317`:
  `@intrinsic pub fn as_interface<I>(self: &Arc<T>) nothrow -> Arc<I> require T is I;`
- Intrinsic plumbing: `IntrinsicKind.ARC_AS_INTERFACE` (`stage1/call_info.py`, `call_contract.py`), lowering in
  `stage2/hir_to_mir.py::_lower_arc_as_interface_op`.

## Usage count (Observed, 2026-12-24)

Over `*.drift` in stdlib, examples, lang/tests and the four downstream repos (drift-mariadb-client, drift-net-tls,
drift-web, drift-workflows): 145 `require ... is X` atoms, 29 interfaces declared; the only one naming an interface is
`arc.drift:317`. Python-embedded Drift sources under `lang/tests` were not counted: the Job must.

## Repros (00K, `work/finding-open-bug-recheck/repros/2-require-bound-dispatch/`)

`a_iface_bound_ref_method`, `b_iface_bound_value_method`, `c_iface_bound_ref_widens` (note wrongly says 'T' does not
implement), `h_iface_bound_ufcs`: all compile the bound today and fail later at the use. After the fix each must be
rejected at the `require` clause itself.
