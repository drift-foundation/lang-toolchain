# Finding: ConstShare values crash or are refused where the spec requires Copy

LANGUAGE_BUG (compiler crash on valid source) plus an owner-approved spec change (2026-12-24).
Found while reviewing Job 00M; the semantics were settled in a design discussion with the owner (decisions 1 and 2
of the Copy contract, recorded below; the full discussion is in `work/finding-copy-contract/`).

## Observed (main 716268a8, 0.40.0, 2026-12-24)

```drift
module main;
import std.core as core;

pub struct Config { pub retries: Int, pub name: String }
pub struct Worker { pub cfg: core.ConstArc<Config>, pub n: Int }
pub struct CS { data: core.ConstArc<Int>, n: Int }   // derives ConstShare, not Copy
```

| Source | Today |
|---|---|
| `val c = core.const_arc(5); val xs = [c];` | **compiler crash**: `AssertionError: implicit ConstShare wrap discipline violated: _require_copy_value suppressed a non-Copy ConstShare binding-read at value position but _walk_implicit_cs did not install a wrap ... leftover mark: name='c'` |
| `val v = CS(...); val xs = [v];` | same crash |
| `val m = { "a": c };` (map literal value) | same crash |
| `val xs = [move c];`, `val xs = [core.const_arc(5)];` | `arrays of zero-sized element types are not supported in v1 [E_ARRAY_ZST_UNSUPPORTED]` (wrong: `ConstArc` holds an `Arc`) |
| `val xs = [move v];` (CS) | `array literals require Copy element type in v1` |
| `xs.push(...); val a = xs[0];` with `xs: Array<ConstArc<Int>>` | `cannot copy value of type 'ConstArc' (use move <expr>)` |
| `val d = copy c;` | `cannot copy value of type 'std.core.const_arc.ConstArc<Int>': type is not Copy` |
| controls: `val d = c;`, `Worker(cfg = c, n = 1)`, `xs.push(c)`, `Optional::Some(c)`, `{ "a": move v }` | compile and run |

The crash is the realistic config fan-out: `Worker(cfg = cfg, n = 1)` works, `[cfg, cfg]` crashes.

## Code paths (Confirmed, line numbers at 716268a8)

- `lang/driftc/type_checker.py:4371` `_require_copy_value`: suppresses the not-Copy error for a bare ConstShare
  binding read and leaves a mark for the walker.
- `lang/driftc/type_checker.py:14000` `_walk_implicit_cs`: installs `const_share()` wraps per parent HIR container;
  it has no case for array-literal elements or map-literal values, so the mark is left over and the discipline
  assertion at `:14205` fires.
- `lang/driftc/type_checker.py:12197` array literal: element type must be `copy_status` true.
- `lang/driftc/type_checker.py:10230` `copy x`: "type is not Copy".
- Index read: `lang/driftc/type_checker.py:4445` / `lang/driftc/checker/__init__.py:2553` ("cannot copy value of
  type ... (use move <expr>)").
- `lang/driftc/type_checker.py:4215` `_is_zero_sized_type` (Inferred): walks a struct's type arguments
  (`param_types`), not its fields, and treats a struct with no type arguments as zero-sized, so `ConstArc<Int>` (or
  its instance) is reported zero-sized. Confirm before relying on it.

## Owner decisions (2026-12-24)

- **Decision 1 (Copy guarantee):** duplication is O(1), meaning the cost is fixed by the type (not "cheap"), and
  observationally independent; duplicates may share storage only if it is `Frozen` and refcounted by every
  duplicate. `Arc` stays behind `share x`.
- **Decision 2:** `ConstShare` meets that guarantee by construction, so it is accepted wherever the spec requires
  `Copy` for an implicit duplicate, an array element, an index read or `copy x`, duplicated with `const_share()`.
- Spec wording approved by the owner: in `JOB.md`.
- Not part of this finding (later Jobs): Copy + Destructible rejected (decision 3), scalar-only structs move-only by
  default (decision 4, pending a migration count), stdlib handle types (decision 5).
