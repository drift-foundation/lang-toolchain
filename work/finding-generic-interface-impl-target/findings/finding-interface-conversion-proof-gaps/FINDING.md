# Finding: owned conversions to an interface that no implementation backs still reach codegen

LANGUAGE_BUG, queued. Parent: `work/finding-generic-interface-impl-target` (its DIAGNOSIS.md, "Controls that limit
the diagnosis"). Independent of generic headers: none of these programs has an `implement<T>`. Promote to a
top-level finding if it outlives the parent.

**Observed** on the parent's candidate, `--dev`, empty stdlib root:

1. `interface I<A> {...}` + `val i: I<Int> = 7;` with no implementation -> internal compiler error at codegen
   (before the parent fix: Python traceback). Expected: `'Int' does not implement interface 'I<Int>'`.
2. `struct K { pub i: I }` + `K(i = 7)` with no implementation -> the same internal error.
3. `fn g(i: I<Int>) nothrow -> I<Bool> { return move i; }` -> "typecheck contract failure: SSA return type does not
   match declared signature", no location. Expected: a return type mismatch naming both types.
4. `fn t(i: &mut I)`, `D` implements `I`, `t(d)` with `d: &D` -> correctly rejected, but the note says "'D' does not
   implement interface 'I'"; the real reason is shared versus mutable.

**Confirmed** code paths (`lang/driftc`): the three owned checks in `type_checker.py` (`_apply_autoborrow_args`,
`_type_return_value`, the `HLet` initializer) skip verification when the target is an instantiated interface
(`not (... type_args)`); `checker/call_resolver.py::resolve_struct_ctor` records the coercion without checking the
pair; `_iface_ref_widen_hint` ignores mutability. For 3, the iface-to-iface branch accepts on `iface_assignable`.

**Proposed**: one shared "does this exact type implement this exact interface instance" check for every owned site,
keeping the `Callback*` wrapping that the `type_args` exemption protects.
