# Finding: an immediate lambda that reads a captured `Bool` as a condition, or a field of a `captures(&t)` capture, fails in code generation

LANGUAGE_BUG (compiler crash / invalid IR on an accepted program), open. Met while probing by-value reads of Copy values (`work/finding-copy-aggregate-branch-value-double-free/DIAGNOSIS.md` section 7); not caused by that defect and not fixed with it.

**Observed** (0.40.0, the candidate of the bare-read fix; the same on its source commit f45bc04a).

| Program | Result |
|---|---|
| `imm_bool.drift`: `val g = (| | nothrow => { return yes ? 0 : 1; })();`, `yes` a `Bool` local captured implicitly | invalid IR, clang: `'%field_byte2' defined with type 'ptr' but expected 'i8'` |
| `imm_borrow.drift`: `val g = (| | captures(&t) nothrow => { return t.text.byte_length(); })();` | `NotImplementedError: LLVM codegen v1: AddrOfField base pointer type mismatch (have %Struct_main_Tag_..., expected ptr)` |
| the same bodies in a `core.callback0` lambda | not tested |

Reproduce (any file below): `python3 -m lang.driftc.driftc --dev --stdlib-root stdlib --allow-unsafe <file> --entry main::main -o $TMPDIR/out && $TMPDIR/out`.

**Inferred.** In both, a capture held by reference in the environment of an immediate lambda is used as if the
environment held the value: the condition reads the slot's pointer as the `Bool`, and the field projection takes the
loaded struct where it needs the address.
