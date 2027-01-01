# Plan (proposed, not started)

1. Regression first: `main.drift`, also with a second upcast to `I`, with a parent from another module and with an `Arc` view.
2. Owner decision: the vtable layout. One way: the vtable of `C` is `Segment(C)` followed by the complete vtable of each parent, so ancestors are
   repeated in a diamond and every upcast lands on a complete vtable. It changes §4.2-4.5 of the ABI document and needs an ABI bump (`DRIFT_RT_ABI_VERSION`).
3. Codegen (`_ensure_interface_vtable`), `interface_segment_offsets` and its two users in `hir_to_mir.py` follow the layout.
