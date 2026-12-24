# Finding: `implement<T> I for X<T>` (interface) compiles, then the compiler crashes or misreports

LANGUAGE_BUG (Checker/Lowering Rule 2: an internal failure reaches the user). Job 00K item 2 (`work/finding-open-bug-recheck/PROGRESS.md`).

- `work/finding-open-bug-recheck/repros/2-require-bound-dispatch/g_generic_impl_owned.drift`: owned upcast -> traceback
  `NotImplementedError: interface impl not found for interface value` in `llvm_codegen.py::_ensure_interface_vtable`.
- `f_generic_impl_target.drift`: `&Box2<String>` to `&Speaker` -> "'Box2<String>' does not implement interface".
- The spec does not say whether an interface implementation may have a generic target.
- **Owner ruling 2026-12-24: not in the language for now. Reject the header.** No in-tree or downstream code uses it
  (all 68 generic `implement<...>` in stdlib are inherent or trait impls).
