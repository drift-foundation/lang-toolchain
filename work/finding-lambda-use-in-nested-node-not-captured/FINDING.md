# Finding: a use inside a match arm, a `try` arm, a thrown error, an `assert` or an f-string hole does not capture

LANGUAGE_BUG (valid program rejected), open. Met while re-checking `work/finding-immediate-lambda-capture-codegen-ice`; not related to it. Repro: `repro.drift` next to this file.

**Observed** (0.41.0, source commit 7354285e). An implicit-capture lambda whose only use of an outer local `y` is in one of these positions is rejected with `unknown name 'y'`
(`-> Int { val y = 3; val g = (| | nothrow => { .. })(); .. }`; the f-string case also fails in `core.callback0`):

| Body | Result |
|---|---|
| `val s = f"{y}";` | `1:1: error: unknown name 'y'` and `E-FSTR-UNSUPPORTED-TYPE .. (have Unknown)` |
| `return match 1 { 1 => { y }, default => { 0 } };` | `unknown name 'y'` and `E-MATCH-ARM-TYPE` |
| `val z = try boom() catch { y };` | `unknown name 'y'` |
| `throw Boom(n = y);` | `unknown name 'y'` |
| `assert(y == 3);` | `unknown name 'y'` |
| `S(n = y)`, `cast<Uint>(y)`, `[y, 1]` | accepted, correct |

- A second use of `y` directly in the body makes the program compile, and so does `captures(&y)`.
- With an explicit list that does not name `y` (`captures(copy z)` and `f"{y}"`), the error is the same `unknown name 'y'` instead of
  `value used in closure body is not listed in captures(...)`.

**Confirmed** (code path). `stage1/capture_discovery.py::_iter_expr_children` returns only children that are an `HExpr`, or lists of them. The hole of an f-string is
an `HFStringHole`, which is an `HNode` and not an `HExpr`, so `_walk_expr` never reaches `hole.expr`.

**Inferred.** The match and `try` arms (blocks in arm nodes), the thrown error's arguments and `assert` are missed for the same reason: the walk has no case for the node that holds them.

**Open.** A use that is missed when the same name is also used directly may give the capture too weak a kind (a write or a move only inside an arm, a read outside). Not tested.
