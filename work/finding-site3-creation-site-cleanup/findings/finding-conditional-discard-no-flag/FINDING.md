# Finding: a local that is discarded on some paths only is destroyed twice, or never

Parent: `work/finding-site3-creation-site-cleanup`. Found 2026-12-25 while working on finding 1 of the fourth review of the parent.
LANGUAGE_BUG, stage 2 (drop flags). It concerns ordinary locals, parameters and `match` binders. **It must be closed before parent
slice 5**, which deletes the site-3 sweep.

## Observed (source commit `7e5ac403`, driftc 0.39.0)

Header as in the parent's `REPROS.md`; there the programs are R72–R74. The first call prints `drop loc_z`, then runs `destroy` a
second time on the emptied value and aborts: `[drift:contract] retain of String tombstone`, exit 134.

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("loc_" + "z"); if k { core.drop_value(move z); } return 1; }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

- With a parameter `z: D` in place of the local: the same abort.
- With only `go(false)` in `main` (R73) the program is right: `drop loc_z` once, net 2. That drop comes from the site-3 sweep.
- With `z = mk("new_" + "z");` after the `if` and `var z` (R74) the compile stops: `destructible plan contract failure
  (drop_before_overwrite: PathDependent zero-storage-UNSAFE local without a drop flag …)`.
- A `match` binder leaks instead: `match move h { Case(r) => { if k { core.drop_value(move r); } }, Nil => { } }` never drops `r`
  where `k` is false (net 3).
- The sweep drops at the function's `Return`, after every hook. For a local of a nested block that is too late (R84), and with a
  second local the order is not the reverse of the declarations (R85).
- With `eat(move z)` in place of the discard every value is dropped once. When that happens is another matter:
  `finding-edge-drop-before-scope-end`.

## Confirmed (code path)

- `core.drop_value(move z)` lowers to `MoveOut` directly followed by `DropValue` (`hir_to_mir.py:9041-9061`), and so does the
  statement `(move z);` (`:9147-9155`).
- `drop_flags.py:457-498` (`_has_user_moveout`) ignores exactly this pair, to leave out cleanup that the compiler emitted itself. So
  `z` has no flag.
- `z` is path-dependent at its hook. `cleanup_authoring` skips such a candidate silently.
- `site3_return_decision` then finds `z` not moved out for certain and assigned on every path, and drops it without a check.
  **Observed** with the parent's probe: one site-3 drop of `z` in `go`.

## Relation to the parent

The parent counts every `MoveOut` for its own slots (parent `DESIGN.md` 2.2). It does not change the rule for ordinary locals. With
the sweep deleted and this finding open, R73 leaks (**Observed** on a scratch copy: net 3, no `destroy`).
