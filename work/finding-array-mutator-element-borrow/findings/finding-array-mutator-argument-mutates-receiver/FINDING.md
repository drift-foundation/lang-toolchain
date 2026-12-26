# Finding: `xs.push(f(xs))` writes back a stale array when the argument mutates `xs`

LANGUAGE_BUG. Found while working on `work/finding-array-mutator-element-borrow` (its parent). Observed on 860e6b9e; the parent's change does not affect it. Repro: `repro.drift` next to this file.

- **Observed:** `xs.push(xs.remove(0))` on `[1, 2, 3]` gives `2 3 3 1` (expected `2 3 1`); `xs.push(grow(xs))`, where `grow` pushes until the
  array is reallocated, aborts with `free(): double free detected`. No borrow is involved, so the borrow checker accepts it.
- **Confirmed:** `stage2/hir_to_mir.py::_lower_array_intrinsic_method` loads the array header (`LoadRef` into `array_val`) before it lowers
  the arguments, then computes the new header from that copy and stores it over whatever the argument left. A method declared
  `self: &mut T` receives a pointer and is not affected.
- **Open:** a declared `&mut self` method rejects the same shape in the type checker (`conflicting borrows in the same statement`), but so it
  rejects `d.push_back(keep(d))`, which is sound. Decide: lower the arguments first, or reject an argument that borrows the receiver `&mut`.
