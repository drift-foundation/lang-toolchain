# Progress

State: fixed, awaiting review. Base 7354285e, version 0.41.0, ABI 23. LANGUAGE_BUG: yes (accepted syntax with a specified meaning crashed the compiler).

## Re-verification on 7354285e

Every claim still held. The open question is answered: no placeholder form reached HIR, `R[.len]` included. The parser also failed on
any form with a suffix (`.a()`, `.a.b`), because the tree builder did not unwrap `leading_suffix`.

## Change

- `parser/parser.py`: `leading_suffix` is unwrapped like `postfix_suffix`. `copy .x` (with the space) is the operator applied to a leading-dot
  expression; `copy.x` keeps its `E_KEYWORD_BEFORE_DOT`.
- `stage1/ast_to_hir.py`: the desugaring of spec §2.x. The arguments are lowered with a hole for the receiver, then the holes are filled:
  - a receiver that is a place (`xs`, `h.items`, `gs[f()].items`, `*r`) is repeated as that place, since binding it to a variable would copy or move it. Indexes in it
    that are not literals are evaluated once into temporaries;
  - any other receiver is bound to a temporary.
  - A variable of the argument with the receiver's name (`p.apply(|p| => p + .n)`) is renamed, because later passes look variables up by name.
- `HUnsafeExpr.is_unsafe=False` carries the temporaries. It was reused because every pass knows its shape. It gives no unsafe permission and is no
  scope: the temporaries belong to the surrounding scope (`val __recv = R;` in the spec), so `val r = make().text(.n);` may return a borrow of the receiver.
- A misplaced leading dot is `E_LEADING_DOT_NO_RECEIVER`.

## Readings of the spec, for the reviewer

- `R.m(xs[.len - 1])` is rejected. §2.x allows a leading dot in `R[expr]` only as the whole index; binding it to the outer `R` would surprise.
- A module is no receiver: in `xs.push(lib.f(.len))` the dot means `xs`.
- What is rejected with the receiver written out stays rejected: `b.add(.size())` for a declared `&mut self` method (conflicting borrows),
  `b.eat(.n)` for a `self: B` method (use after move).

## Limits

- `c ? make().add(.n) : 0`: the receiver temporary is not dropped, exactly like the one of `make().add(3)` there (`work/finding-branch-only-temp-leak`).
- The receiver is a place, not a value: if an argument block reassigns the reference variable `r` of `r.m({..}, .n)`, `.n` reads through the new `r`.
- `a[f()].ys[.i()] = g()` evaluates `f` before `g`; without a leading dot the value of an assignment is evaluated first. The spec does not order them.

## Refactor-trigger scan (`doc/refactor_triggers.md`)

No entry matches: no borrow-checker walker, ownership authoring, DMIR discriminator or `RawBuffer` write is involved. The nearest,
"Creation-site lifetime registration", is about temporaries that nobody registers; the receiver temporary is an ordinary `let`.

## Found on the way, not fixed (own folders)

`finding-constructor-keyword-order-as-argument` (silent miscompile), `finding-module-call-in-fstring-hole`,
`finding-lambda-field-and-variable-captures`, `finding-nested-array-index-read`.
