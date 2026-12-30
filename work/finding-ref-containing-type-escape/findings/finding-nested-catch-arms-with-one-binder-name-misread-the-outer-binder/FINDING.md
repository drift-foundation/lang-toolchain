# Nested expression-form `catch` arms with the same binder name: the outer binder is misread after the inner arm

Parent: `work/finding-ref-containing-type-escape` (Job 01W). Found on 2026-12-30 in the seventh correction
turn, while writing a valid companion for the binder fix of that turn. Independent of the origin analysis: the
program is valid and is accepted; what is wrong is the built program. Not fixed in that turn (the owner's
scope note of the turn: anything else found goes to a child finding).

Classification: **LANGUAGE_BUG** (suspected subsystem: lowering of `try` expressions,
`lang/driftc/stage2/hir_to_mir.py`).

## Observed

```drift
module main;
pub error Failed { note: String }
fn boomi(b: Bool) -> Int { if b { throw Failed(note = "x"); } return 3; }
fn code(e: &Error) nothrow -> Int { val p = e.params; return p.encode_compact().byte_length(); }
pub fn main() nothrow -> Int {
	val g = try boomi(true) catch e {
		val a = code(e);
		val k = try boomi(true) catch e { code(e) };
		val b = code(e);
		a * 100 + b
	};
	return g;
}
```

Both errors are `Failed(note = "x")`, so `a == b` whatever the encoding is, and the exit code must be
`(a * 101) % 256`. Built with `--dev` on the base `7354285e`: exit 188, which no `a == b` gives for a
plausible `a` (with `a == 17`, the length the seventh review measured for this error, `a * 100 + b == 188
(mod 256)` needs `b == 24`). A second program, the same shape with a helper that returns 42 when the encoded
parameters are not empty and 1 otherwise, returns 1 for the outer binder after the inner arm, on the base and
on the candidate of the turn alike.

With different binder names (`catch e { .. catch f { .. } .. }`) the program is right: the valid companion
`arm_with_a_binder_inside_an_arm_with_a_binder` in `lang/tests/driver/test_ref_containing_escape.py` runs and
returns 42.

## Confirmed (code-path facts)

- `HTryExprArm` (`lang/driftc/stage1/hir_nodes.py`) carries the binder's name and no binding id.
- The lowering finds the binding of a binder by name (`_find_binder_binding_id` in
  `lang/driftc/stage2/hir_to_mir.py`) and drops the binder at the end of the arm.

## Inferred (not verified)

The search by name inside the outer arm finds a use that belongs to the inner arm's binder, or the other way
round, so that one arm stores the caught error into, or drops, the other arm's binding. The outer binder is
then read after it was dropped or overwritten.

## Open

- Which of the two (store into the wrong binding, or drop of the wrong binding) happens, and whether the
  statement form `try { } catch e { }` (which has `HCatchArm.binder_id`) is free of it.
- Whether the type checker allocates two bindings for the two binders in this nesting.
