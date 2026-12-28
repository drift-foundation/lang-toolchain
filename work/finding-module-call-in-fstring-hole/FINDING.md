# Finding: a call through a module inside an f-string hole is an internal compiler error

LANGUAGE_BUG, open. Met while testing `finding-leading-dot-argument-not-lowered`; independent of it.

- **Observed** on 7354285e (`main.drift` with `lib.drift`, `-M <this folder>`): `f"{lib.twice(3)}"` stops with `internal: MIR lowering contract
  failure (missing method signature/self_mode for 'lib::twice' (typecheck bug))`. With a constructor (`lib.Pair(a = 1, b = 2)` inside a hole):
  `keyword arguments are not supported for method calls in MIR lowering (checker bug)`. Bound to a `val` first, both work.
- **Confirmed (code path):** `_rewrite_calls_in_block` in `parser/__init__.py` turns `lib.f(..)` into a function call. Its generic recursion (`walk_expr`)
  handles expressions, blocks, arms, map entries and named arguments in lists, but not `HFStringHole`.
- **Proposed:** a branch for `HFStringHole` there.
