# Progress: a by-value operand read through a reference

Implementer-owned. Source commit `bb20e10a` (0.41.0, ABI 23; both kept). Status: **review round 3 answered, awaiting review**. The
owner answered both open questions on 2026-12-30 (see "Owner answers").

## Checked on the source commit

`repro.drift` still compiles and destroys two values twice; `log_builder.drift` prints `destroy 9` twice. With a heap `String` in the sink the
program aborts (`String flags: reserved bit set`). Accepted there, besides the rows of the finding: `h: &mut Holder`, `o.h.res`, `b.h.res` with a
`&Holder` field, `get(h).res`, a generic function (each instance), `xs.push(h.res)`, `mem.replace(x, h.res)`, an interface method, a function
value, an immediate lambda body, `Array` / `Arc` / `Optional` fields. Rejected already: `*r`, `h.items[0]` (but an internal error inside a lambda
body), `h.res.consume()`.

## Fix

- `_check_owned_field_call_operands` (`lang/driftc/type_checker.py`) judges operands read through a reference too: `E_FIELD_COPY_THROUGH_REF`,
  one error per read. ConstShare is judged first and still duplicates; a type with an unresolved type parameter is checked per instance.
- An array element through a reference gets the general "cannot copy value" error here, which replaces the internal error in a lambda body.
- **Review round 1: `&mut T` fields.** `_by_value_operands` skipped every slot of a reference type, so `Link(r = h.r)` gave two holders of one
  exclusive reference (confirmed: the review's program exits 2 on `bb20e10a`). A slot of a reference type is by value now when it is a constructor
  field, the element of `push` / `insert` / `set`, or a parameter that is a bare type variable (spec §3.6). The last comes from the declared-reference
  mask that the redundant-borrow rule already uses (`_apply_autoborrow_args`). A parameter declared `&mut T` / `&T`, a receiver and a function value
  still reborrow. The same reads from an owned value and `*rr` with `rr: &mut &mut T` are rejected too. The hint names the reborrow (`&mut *h.r`).
- **Review round 2: dereferenced operands.** `eat(*same(h.res))` was accepted (confirmed), and so were `eat(*h.r)` with `h: &Refs` and `eat(*xs[0])` with
  `xs: &Array<&Res>`, which the review did not name: the borrow checker has a place there but no type for it.
- **Review round 3: no operand is left to the borrow checker.** Round 2 still left it `*r`, and it looks at that operand in an ordinary call only.
  Confirmed on `bb20e10a`: `mem.replace(x, *r)` and `(|v: Res| ..)(*r)` compile, and one value is destroyed three times. An interface method and
  `Array.push` / `insert` / `set` had the same gap. The type checker judges every dereferenced operand now. Where the operand names a place it uses
  the borrow checker's own code and message, so `eat(*r)` reads as before. `test_every_call_judges_its_operands` crosses 18 ways to call with 5 operands.
  The reborrow hint for `(*h).r` with `h: &mut Link` is `&mut *(*h).r` now, not `&*(*h).r`.
- **Review round 2: receivers.** What a slot declares comes from the signature (`declared_ref_slots`), not from the name `self`. For a trait-impl method it
  comes from the trait, in the method spelling as in the qualified one. The redundant-borrow rule uses the same source, because
  `t.take(&mut *h.r)`, the way to write the reborrow, was an error in both spellings. A trait's `self: Self` implemented for `&mut T` is by value too.
- `LoggerConfigBuilder.build` and `ExecutorPolicyBuilder.build` take `self` by value (owner ruling 2026-12-29). A field cannot be moved out
  (spec 4.13.1), so they use `mem.replace` on the sink and on the saturation policy; the resolver `Arc` is cloned as before.
- `ExecutorPolicyBuilder.build_executor` keeps `self: &`: the ruling names `build` only. It reads the policy with a borrowing `match`.

**In-tree callers of the two `build` methods:** all 69 in Drift text (stdlib, tests, examples, docs) call it once on an owned local, and
`b.build()` consumes that (spec 3.7). None had to change; the 20 e2e cases and examples among them that compile were type-checked again.

## Owner answers (2026-12-30, both approved)

1. **`std.io.configure_file`** (`stdlib/std/io/io.drift:1546`): one line changed, `closed = core.cell(self.closed.get())`. `closed = self.closed` was
   the same rejected read and stopped every program that imports `std.io`. Behavior and doc comment are unchanged. **The two still disagree:** the
   doc comment says that the `ConfiguredFile` shares "`self`'s file descriptor and `closed` cell", the code gives it a cell of its own.
   `configured_file_cells.drift` prints `c1 err 9`, `c2 read 8 same_fd=true` before and after the change: after `c1.close()`, a second
   `ConfiguredFile` of the same `File` still counts as open and reads another file that got the same descriptor number. Users cannot reach it today: a `File`
   comes only from `file_from_fd`, which test builds alone export. The shared cell is a separate 0.41 Job.
2. **Four existing e2e programs** used the rejected read (`Config(self.items, n)` in a `self: &Config` method): `array_deep_nested_struct_borrow_copy`,
   `array_recursive_struct_borrow_copy`, `array_string_move_into_struct_field`, `variant_recursive_borrow_copy`. Their `main.drift` now writes
   the copy out (`.dup()`, `Copy` impls for the four nested structs, a recursive copy function for the two recursive types). No `expected.json` changed.
   Coverage note: the two recursive cases now run a copy function in Drift instead of the compiler's own copy of a recursive type.

How the four were found: every Drift text in `lang/tests`, `examples` and `doc` was searched for a call operand that is a bare field with a non-Copy declared
type, and the hits were read or compiled. A test that is written in a way the search does not see can still turn up in the full suite.

## Refactor triggers

`doc/refactor_triggers.md` scanned: no match. The cause is one check that skipped an operand; no borrow-checker walker, drop policy, string
classification or cleanup registration is involved.

## Related findings

`work/finding-exclusive-reference-held-twice/` (new, not fixed here): a bare `&mut` variable stored twice, and two explicit `&mut` borrows of one
place in two constructor calls, still compile. The borrow checker binds no loan to a struct result.

`work/finding-qualified-call-of-impl-for-reference-type/` (new, not fixed here): `Go::go(r)` with `implement Go for &mut Cell` fails in clang.

`work/finding-constructor-keyword-order-as-argument/`: variant constructors with named fields out of order added (`variant.drift`).

## Tests

New: `lang/tests/driver/test_operand_through_reference_not_copied.py` (12), e2e `operand_through_reference_destroyed_once`,
`lang/tests/memcheck/test_operand_through_reference_memcheck.py` (1, **not run**: owner's lane).

Runs with the final `lang/` and `stdlib/` (2 CPUs); the first row is the source commit:

| Run | Collected | Passed | Failed | Time |
|---|---|---|---|---|
| new driver file on `bb20e10a` + the new tests | 12 | 2 | 10 | 91 s |
| gate `sh tools/baton/verify.sh` with the new driver file | 102 (90 + 12) | 102 | 0 | 133 s |
| `e2e/runner.py`: the new case and the four edited ones | 5 | 5 | 0 | 65 s |

Round 3 ran the gate and the new or edited tests only, as the review asked. Rounds 1 and 2 ran more existing files on the state of that round
(134 of 134 in round 2, on the redundant-borrow rule and by-value reads).
