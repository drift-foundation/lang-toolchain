# Finding: an immediate lambda without a capture list that tests a `Bool` parameter of the enclosing function does not compile

Parent: `work/finding-site3-creation-site-cleanup`. Raised 2026-12-27 by the implementer of slice 1, while writing the fixture
`param_unread_owner_keeps_its_slot`. LANGUAGE_BUG, lambda capture lowering or LLVM codegen (suspected). The parent does not depend on it:
the fixture passes the flag as a lambda parameter instead.

## Observed (source commit `8bdb4bbc`, driftc 0.40.0, and the slice-1 candidate: the same)

Header as in the parent's `REPROS.md`.

```drift
fn go(k: Bool) nothrow -> Int { return (|e: D| => { var s = 0; if k { s = s + 1; } return s; })(mk("outer_" + "e")); }
pub fn main() nothrow -> Int { return go(true) - 1; }
```

```
error: clang failed: X.ll:…: error: '%field_byte2' defined with type 'ptr' but expected 'i8'
```

The IR of `__lambda_go_0_0` loads the env struct, takes field 0 as `%field_byte2`, compares it with `icmp ne i8 %field_byte2, 0`, and then
loads an `i8` **through the result of that comparison** (`%bool_byte3 = load i8, ptr %.t4`). The env field is a pointer (the capture is by
reference), and it is treated once as the stored `Bool` byte and once as a pointer to it.

The same body compiles and runs when the flag is a parameter of the lambda (`|e: D, flag: Bool| => { … if flag … }`), which is what the
fixture has.

## Open

- Whether the lambda's own parameter `e` matters, or any immediate lambda with an implicit capture of a `Bool` used as a condition fails.
- Whether other one-byte types, or a `Bool` local of the enclosing function, do the same.
- Which side is wrong: the capture kind recorded for an implicit capture of a Copy scalar (by reference, read as a value:
  `lambda_capture_ref_is_value`), or the `Bool` storage conversion in the LLVM lowering of a field read from the env.

Not examined further: this was found in the last hour of the slice-1 correction and is outside its scope.
