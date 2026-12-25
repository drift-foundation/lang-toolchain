# Finding: a variable named `move`, `copy` or `share` crashes the compiler when it is used

LANGUAGE_BUG (internal Python errors reach the user; Checker/Lowering Rule 2). Reported from the PushCoin team
(2026-12-25, driftc 0.38.0, `share.len()` on a parameter named `share`); reproduced on main 0a98c4c8 (0.40.0).

## Observed

```drift
module main;
fn f(share: String) nothrow -> Int { return share.byte_length(); }
pub fn main() nothrow -> Int { return f("abc"); }
```

- `share.byte_length()` → `ValueError: Unexpected postfix child: leading_suffix` (`parser.py`
  `_apply_postfix_suffixes`, from `_build_leading_dot`).
- `share.len` with `share: Array<Int>` → `NotImplementedError: No HIR lowering for expr type Placeholder`
  (`stage1/ast_to_hir.py` `lower_expr`).
- Same crash with a parameter named `move` or `copy`.

## Cause (Confirmed, `lang/driftc/parser/grammar.lark` at 0a98c4c8)

- `ident: NAME | MOVE | COPY | SHARE | ERROR` lets the three keywords name a binding.
- In an expression, `MOVE factor` / `COPY factor` / `SHARE factor` (`move_op`, `copy_op`, `share_op`) win, so
  `share.byte_length()` is the `share` operator applied to the leading-dot expression `.byte_length()`, a shape
  nothing downstream handles. The binding can be declared but never read.
- Spec §9.1 lists `move` and `copy` as reserved but says they are "also accepted as identifiers in binding
  positions (e.g., parameter names)"; `share` is not listed in §9 at all although `share x` is an expression
  keyword (§1.3.1, §4.4a).

## Uses that must keep working (Confirmed)

- Module-path segments: `std.core.copy` (`grammar.lark` `module_path` via `__PATH_SEG__`).
- Member names after `.`: `attr_suffix: DOT (NAME | CAPTURES | SHARE | ERROR)`; `x.share()`.
- Function names: the `Share` trait's `fn share(self: &Self)` (`stdlib/std/core/shareable.drift:160`), its impls
  (`stdlib/std/core/core.drift:773`), and the free `pub fn share(node: JsonNode)` in `std.json`
  (`stdlib/std/json/json.drift:3004`, called as `json.share(...)`).
- Lambda capture items `captures(copy x, move y, share z)`.

## Migration size

No variable named `move`, `copy` or `share` in `stdlib/`, `lang/`, `examples/` or the five downstream Drift
repositories (grep of parameter, `val`/`var`, `for` binders, 2026-12-25). PushCoin's own code has a few; that team
is renaming.

## Owner decision (2026-12-25)

Option 1, the safe one: the three keywords cannot name a variable; a clear error replaces the crash. Approved
spec wording in `JOB.md`.
