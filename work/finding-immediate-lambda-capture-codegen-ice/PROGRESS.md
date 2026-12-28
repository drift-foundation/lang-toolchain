# Progress

Filed 2026-12-25 with a repro, from the Copy-aggregate bare-read fix (0.40.0).

**Status: resolved by commit 88d852b0 (Job 02B, "a borrowed capture of a lambda is a reference to the value", 0.40.0); regression pinned 2026-12-28. No further
compiler change was needed. Awaiting review; the folder can be deleted when that closes.**

## Re-check (source commit 7354285e, 0.41.0)

| Program | parent of 88d852b0 | 88d852b0 | 7354285e |
|---|---|---|---|
| `imm_bool.drift` | clang: `'%field_byte2' defined with type 'ptr' but expected 'i8'` | passes as a body of the e2e case | builds, exit 0 |
| `imm_borrow.drift` | `NotImplementedError: .. AddrOfField base pointer type mismatch (have %Struct_main_Tag_..., expected ptr)` | passes as a body of the e2e case | builds, exit 0 |
| e2e case `immediate_lambda_borrowed_condition_and_field` (both programs and 18 more bodies) | does not build | passes | passes |

Function by function on the parent of 88d852b0, 16 of the 20 bodies of the e2e case fail to build, with the errors above (one, `*p` on a captured
reference, with an internal MIR contract failure); `field_condition` and the three by-value controls build there.

## Diagnosis

The "Inferred" cause in `FINDING.md` was half right. The environment slot did hold a reference, but its type was taken from the binding (`Bool`, `Tag`), and the lambda's
prologue loaded the value behind it into a local of its own. 88d852b0 types the slot as a reference to the binding
(`driftc.py`), keeps the reference in the local, and sends every read, write and borrow of the name through the slot
(`stage2/hir_to_mir.py`: `_emit_lambda_capture_prologue`, `_visit_expr_HVar`, `_lower_addr_of_place`, `_is_borrowed_capture`).

## `core.callback0` (FINDING.md: "not tested")

Implicit capture and `captures(copy ..)` / `captures(move ..)` of the same bodies work on 7354285e; the implicit and the `copy` form also worked before 88d852b0. `captures(&t)` in an escaping callback is rejected, as it should be:
`closures with borrowed captures are non-escaping in v0`.

## Wider probe on 7354285e

About 1000 generated bodies: a Bool that is a local, a field, a nested field, behind a reference or an array element, in 13 condition and value positions, and 13 field reads;
implicit, `&`, `&mut`, `copy` and `move` captures; immediate and `callback0`. No code-generation failure and no wrong result in the bodies that compiled. The valid bodies that are rejected belong to other findings:

- a body whose `return`s are all inside `if`/`else`: `work/finding-site3-creation-site-cleanup/findings/finding-iife-return-only-in-try`;
- `*y` or a method on a field through `captures(&y)` where `y` is itself a reference: `work/finding-explicit-borrow-capture-deref`;
- a name used only inside an f-string hole (also a match arm, a `try` arm, a thrown error, an `assert`): new, `work/finding-lambda-use-in-nested-node-not-captured`;
- a field of a captured reference in a boxed callback: `lambda move captures of projections are not supported yet`, a known limit (`work/finding-open-bug-recheck`).
