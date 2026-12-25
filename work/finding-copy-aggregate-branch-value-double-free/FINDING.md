# Finding: a Copy struct or variant holding a String is freed twice when read as a branch value

LANGUAGE_BUG, open. Found by Job 00N (by-value reads of non-Copy fields) while probing which field reads crash;
not fixed there. Independent of field reads: a bare local does it too.

**Observed** (source commit 716268a8, normal build). The type is accepted as Copy, so the program is valid, and it aborts
with `[drift:contract] String flags: reserved bit set` (a use after free). `Tag { text: String }` is declared Copy,
`Optional<String>` is Copy by the stdlib rule, `t` is an owned local, `h` an owned struct with such fields.

| Read | Result |
|---|---|
| `yes ? t : Tag(...)`, `yes ? h.tag : Tag(...)`, `yes ? h.opt : ...` | aborts |
| `yes ? r.tag : Tag(...)` with `r: &H` | aborts |
| `match k { 1 => { h.tag }, default => { ... } }`, same with `h.opt` | aborts |
| the statement `h.tag;` or `h.opt;` | aborts |
| `mem.replace(slot, t)`, `mem.replace(slot, h.tag)`, `mem.replace(slot, h.opt)` | aborts |
| the statement `h;` for a local `h` that is not Copy and has a destructor | `destroy` runs twice, aborts |
| `match o { ... }` twice on a local `o: Optional<String>` | crashes at the second match |
| the same reads of a plain `String` | correct |
| `val`, argument, `[h.tag, h.tag]`, `xs.push(h.tag)`, catch arm value | correct |

`repro.drift` is the smallest case.

**Inferred.** `hir_to_mir.py` copies a shared view when it is bound, passed or stored (`_copy_if_ref_alias`, `CopyValue`),
but the branch-result store, the discarded statement and the new value of `mem.replace` take the loaded value as owned.

**Refactor trigger.** Matches "String ownership-authoring conformance matrix" in `doc/refactor_triggers.md`
(control-flow-result transfer, field projection lowering): the Job that takes it must rule on it.
