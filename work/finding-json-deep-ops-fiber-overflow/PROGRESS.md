# Progress: iterative `encode_canonical` and `clone_deep`

Status: implemented, awaiting review.

## What changed

- `stdlib/std/json/json.drift`: `encode_canonical` and `_clone_deep_impl` keep one heap frame per open container.
  The checker rejects an owning `Array` of a struct holding a reference in v1 (E-AUTO-2885956d), so the source refs
  are in a parallel `Array<&JsonNode>` and the frames hold owned data only. No unsafe code.
  - Encoder: `open` (containers) + `_CanonFrame` (members started, latest key); one output `StringBuilder`; the error
    pointer is built from the frames only on error. Member order and first-error order as before.
  - Clone: `pending` (source members of the open containers) + `_CloneFrame` (copy so far, keys, base index). Members
    are inserted in the source's iteration order, as before.
- `lang/tests/driver/test_std_json_deep_input_fiber_no_signal.py`: new
  `test_deep_value_operations_run_on_256k_fiber` (both operations, depths 128 and 2000, both lanes). The existing test
  keeps its program and assertions; its build helper became a context manager so one build serves several runs.
  At depth 2000 the document and the clone are dropped on the 8 MiB root fiber, because the drop itself recurses.
- New e2e fixture `std_json_canonical_clone_nested`: member order after nested siblings, error pointer, clone independence.
- 0.40.0, ABI 23; `doc/history.md` entry opened (`lang/versions.py` said 0.39.0).

Refactor triggers (`doc/refactor_triggers.md`): scanned, none matches this bug shape.

## Regression first

New test on the source commit 92044d14: 2 failed (debug: all four cases rc -11; release: both depth-2000 cases rc -11),
2 passed. Candidate: 4 passed.

## Audit of per-level recursion in std.json

Method: one spawned default fiber parses a chain of the given depth, runs the operation and drops the values; shapes
array-only, object-only, alternating; bisection for the deepest survivor. So each figure is capped by the drop.
Lowest of the three shapes, normal / debug:

| Operation | Recursion | Base | Candidate | At 128, debug |
|---|---|---|---|---|
| parse + drop of `JsonNode` | drop glue, per level | 1807 / 288 | 1807 / 288 | ok |
| `parse_located` + drop | drop glue of node and `_SpanTree`, per level | 1251 / 263 | 1251 / 263 | ok |
| `encode`, `encode_compact` | `_encode_node` / `_encode_array` / `_encode_object`, per level | 813 / 221 | 813 / 221 | ok |
| `encode_with_config` ordered | same, ordered object path | 707 / 178 | 707 / 178 | ok |
| `get_path` | `_get_path_at`, per path segment | 1807 / 288 | 1807 / 288 | ok |
| `encode_canonical` | was per level, now none | 325 / 65 | 1807 / 288 (the drop) | base SIGSEGV, now ok |
| `clone_deep` | was per level, now none | 324 / 90 | 1807 / 287 (the drop) | base SIGSEGV, now ok |

No equality operation exists on `JsonNode`. Cursors (`select`, `expect`, `LocatedCursor`, `at_pointer`) step or loop, they
do not recurse. `expect_array` / `expect_object` end in a self-call after a throw; it is unreachable. Nothing left overflows
at depth 128, so nothing else was changed; the ordered encoder has the least margin (178 of 128 needed, debug).

## Output identity

A scratch differential ran the same program against the base and candidate stdlib over 6704 documents: 694 string literals
from the existing JSON tests, fixtures and examples, 6000 seeded random documents, 10 chains up to depth 300. For each it
prints the canonical text or the full error (tag, path, key, offset, line, column), the canonical text of the clone and the
compact encoding of the clone. Outputs byte-identical (5360 canonical texts, 750 canonical errors, 594 parse rejections).

## For the owner to run (not run here)

```
CASES="std_json_canonical_clone_nested std_json_canonical json_clone_deep json_node_clone_deep_subtree json_handle_clone_deep_root json_handle_clone_deep_subnode scope_drop_json_leak scope_drop_nested_match_leak scope_drop_conditional_move"
DRIFT_MEMCHECK=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $CASES
DRIFT_ASAN=1 PYTHONPATH=. ./.venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize $CASES
```

The ownership-corpus baseline needs a re-observe (std.json functions changed, one new fixture): `just ownership-corpus-verify`,
then promote. 0.39.0 already required one for the Python version.

## Verification on the candidate

- Gate, `sh tools/baton/verify.sh lang/tests/driver/test_std_json_deep_input_fiber_no_signal.py`: 61 collected, 61 passed, 0 skipped.
- `std.json` driver tests and `test_abi_version_stamp.py`: 37 collected, 37 passed.
- e2e runner, normal lane, the 74 fixtures with "json" in the name plus the clone_deep ones: 74 passed, 0 skipped. The new
  fixture also passes on the source commit, so it pins unchanged behaviour.
