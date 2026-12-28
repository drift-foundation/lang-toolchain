# Progress

- Filed 2026-12-25 with a repro, from the Copy-aggregate bare-read fix (0.40.0).
- 2026-12-28: fixed for 0.41.0 (ABI 23). Source commit `7354285e`. **Status: ready for review.**

## Claims checked on the source commit

- LANGUAGE_BUG: yes. Spec §3.6: a materialized temporary is "dropped at scope end, exactly once".
- The three programs and the `catch` arm still leaked. The inference in `FINDING.md` is right, but the cause is one pass
  earlier: `drop_flags` refused a flag to every `__` local except match binders, and also asked for a user `move`, which a
  temporary never has. `cleanup_authoring` then has nothing to decide by and skips.
- More shapes have the same cause: the right operand of `and` / `or`; a temporary made after a call that throws into the
  surrounding `try`, on the path where nothing is thrown.
- Worse than a leak: `while i < 3 and len(make()) == 2 {...}` stopped the compiler ("destructible plan contract failure
  (drop_before_overwrite ...)"), because the next round overwrites a temporary that may exist.

## Fix

- `lang/driftc/stage2/drop_flags.py`: a compiler-internal local gets a flag if, and only if, it is path-dependent at a
  `CleanupHook` that lists it. Being listed is the registration for that scope. `cleanup_authoring` needed no change.
- `lang/codegen/llvm/llvm_codegen.py`: a load from an address-taken local takes the slot's type from `local_types` if no store has
  been emitted yet. The guarded drop after a loop comes before the block with the store in emission order. This was the reason
  the old comment gave for the refusal.

Chosen from `PLAN.md` step 2: the drop flag. A drop at the end of the branch would leave
`val r: &String = k ? name_of(make()) : &o.name;` dangling, and §3.6 says scope end. `finding-site3-creation-site-cleanup` does not
cover these temporaries; they are registered already.

## Effects to know

- Destructors of such temporaries now run, at the end of the scope. In the probe program no stdlib function got a new flag.
- A reference assigned to a variable of an outer scope, `var r = &o.name; if k { r = k ? name_of(make()) : &o.name; } use(r);`,
  compiles and now dangles, as `r = name_of(make());` and `r = &local.name;` always did: assignments are not checked
  (`work/finding-ref-containing-type-escape/DIAGNOSIS.md` s05, s14). Before, the leak hid it for the ternary and `catch` forms.
- Inferred, not tried: the same holds for the limit noted in `work/finding-unsafe-block-value-ownership`: a temporary of a `catch` arm that refers to
  a local of the arm, with a value that can refer to the temporary, is now destroyed after that local, as in `unsafe` blocks.
- `finding-site3-creation-site-cleanup/findings/finding-arm-result-temporaries`: (a) and (c) are fixed by this, with today's
  scope kept; (b), the `match` arm, is not touched.
- A source local called `__x` that is moved on some paths gets a flag now too (`finding-double-underscore-locals`).

## Refactor triggers

`doc/refactor_triggers.md` scanned. "String ownership-authoring conformance matrix" fires (Strings leaked, cause in cleanup
authoring): hence the root-cause fix and a bounded matrix, `branch_only_temporary_matrix`. "Creation-site lifetime registration"
does not: the temporaries are registered. The others do not match.

## Tests (new; no existing test edited)

- e2e `branch_only_temporary_destroyed`, `branch_only_temporary_in_loop_condition` (order of `destroy`), `branch_only_temporary_matrix`
  (6 temporaries × 8 positions × 3 ways out × both conditions). All three count allocations.
- `lang/tests/driver/test_branch_only_temporary.py` runs them; `lang/tests/stage2/test_drop_flags_branch_only_temporary.py` pins the rule.

Gate plus the two new files: source commit 99 collected, 93 passed, 6 failed (the three fixtures and the three flag cases of the stage-2 file);
now 99 passed.

## Filed, not fixed

- `work/finding-unmade-variant-temporary-dropped`: the opposite case for variants, a crash on the path that did not make the temporary.
- `work/finding-array-len-of-temporary-leak`: `make_array().len` leaks, no branch involved.
