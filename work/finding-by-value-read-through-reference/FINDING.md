# Finding: `copy r` and `match *r` duplicate a value that is not Copy

LANGUAGE_BUG (double destroy, memory unsafety), **closed** (resolved in 0.41.0, see `PROGRESS.md`). Found by `work/finding-constshare-copy-places/` (closed), where the same two reads of
a `ConstShare` value freed one `ConstArc` box twice. That part is fixed there (the read becomes `const_share()`). Promoted from its
`findings/` folder, because it outlives that parent. The text below is as filed.

**Observed** (source commit `eaaa51be`, 0.41.0). `repro.drift` compiles, exits 0 and prints:

```
destroy 1
destroy 2
destroy 3
destroy 3
destroy 2
destroy 1
```

Each value is destroyed twice: once by the reader, once by its owner.

| Read | Subject | Today |
|---|---|---|
| `copy r` | `r: &Res`, `Res` has a destructor | second value, destroyed twice |
| `match *r { Full(x) => .. }` | `r: &Slot`, not Copy | payload destroyed twice |
| `match h.slot { Full(x) => .. }` | `h: &Holder` | payload destroyed twice |
| `copy r` | `r: &Array<Int>` | compiles, exit 0 (a deep copy; not examined further) |

Spec §4.4: `copy` fails if the operand is neither `Copy` nor `ConstShare`. §4.1: cannot move from a reference.

**Confirmed (code paths, `lang/driftc/type_checker.py`, `type_expr`).**
- `HCopy`: `copy_status` is asked of the operand's type. For `r: &T` that is `&T`, which is Copy, but the result is a `T`
  (`HIRToMIR._visit_expr_HCopy` loads through the reference and copies). `T` itself is never checked.
- `HMatchExpr`: the scrutinee is typed with `used_as_value=False`, and the check that rejects a non-Copy field excludes a field
  read through a reference (`_field_read_through_ref`). `*r` is not checked at all.

**Open.** Whether `match *r` / `match h.slot` behind a reference should be rejected or treated as `match r` (binders are
references). Rejecting `copy r` for `r: &Array<T>` breaks source that compiles today: count the uses first.
