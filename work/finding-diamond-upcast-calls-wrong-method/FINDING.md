# After an upcast in an interface diamond, a call runs the wrong method

LANGUAGE_BUG (miscompile: another method is called, without a diagnostic), open. Compiler 0.41.0, on 45b43eb4. Found while fixing parents from
another module; it needs one module only and is independent of that fix. Repro: `main.drift`.

- **Observed:** with `M : I`, `L : I` and `J : M, L`, a `J` converted to `M` runs `L.l` for `m.i()` (exit 3, expected 42). Converting that `M` to
  `I` and calling `i()` runs `l` as well. Converted to `L`, the last parent, the call is right.
- **Confirmed:** a vtable is the concatenation of the segments of `interface_linearization(J)` = `[J, M, L, I]`, and an upcast moves the vtable
  pointer to the segment of the target (`IfaceUpcast`, `lang/driftc/stage2/hir_to_mir.py`). A call through `M` then takes the offset of `I` from
  `interface_linearization(M)` = `[M, I]`, that is the segment after `M`. In the vtable of `J` that segment is `L`.
- **Inferred:** when the signatures of the two methods differ, the call has undefined behavior.
- **Conflict in the ABI document:** `doc/design/drift-lang-abi.md` §4.2-4.5 specify exactly this (deduplicated ancestors, an upcast that only
  retargets the pointer), and that cannot work: an interface needs its ancestors at the same offsets in every vtable it is part of.
- The e2e case `interface_diamond_upcast` does not upcast (`val a = move d;` stays a `D`).
