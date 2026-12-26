# Finding: a ternary with a `&T` branch and a `T` branch crashes the compiler

LANGUAGE_BUG (compiler crash; Checker / Lowering Rule 1), open. Met while probing by-value reads of Copy values (`work/finding-copy-aggregate-branch-value-double-free/DIAGNOSIS.md` section 7); not caused by that defect and not fixed with it.

**Observed** (0.40.0, the candidate of the bare-read fix; the same on its source commit f45bc04a).
`ternary_ref.drift`: `val r = &t; val g: Tag = yes ? r : mk("u");` with `Tag` a Copy struct. The compiler stops with
`NotImplementedError: LLVM codegen v1: phi with mixed incoming types {'%Struct_main_Tag_...', 'ptr'}`.

Reproduce (any file below): `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib --allow-unsafe <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Inferred.** The type checker accepts the branch `r` (type `&Tag`) where `Tag` is expected, as an implicit
dereference-and-copy, but leaves no `HUnary(DEREF)` node or coercion mark in the HIR, so lowering stores a pointer in
one branch and a struct in the other. That is the shape Checker / Lowering Rule 1 in `AGENTS.md` forbids.

**Open.** Whether the program is valid (auto-deref of a Copy value in a ternary branch, as the G3 rewrite does for
operands and conditions) or must be rejected with a `*r` hint.
