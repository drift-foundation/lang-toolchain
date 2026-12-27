# Design: a closure that moves out of its captures can be called only once

Source commit `81ce12252a48d06fb64b7e622b976141517dcd9d` (0.40.0, ABI 23). Line numbers are from that commit.
Labels: **Observed** (I ran it), **Confirmed** (read in the code), **Inferred**, **Proposed**, **Open**.
Owner ruling 2026-12-26: Drift follows Rust; the rule of spec §22.4 is enforced by the compiler.

Research and design only. Nothing outside this folder is changed. The prototypes mentioned below ran on exports of the
source commit under `$TMPDIR`; their patch is in the appendix as evidence, not as a finished change.

Second revision, after the first review. Changed: who releases a consumed callback (section 4), the call through an
`FnOnceN` bound (section 3), moves across a `try` edge (section 8), consumes without the word `move` (sections 2 and
6), two migration fixes and the diagnostic's advice (sections 4 and 6), the spec wording for §19 (section 7), and the
refactor-trigger ruling (section 9).

Third revision, after the second review. Changed: a consuming call no longer moves the callback out of its place, so
a task that is parked at process exit keeps a reachable owner (sections 4 and 5); a `share` capture gets a live flag
(sections 4 and 8); a capture that is moved, assigned and used again in one call (sections 2 and 8); a named callback
converts only with `move` (section 4); the existing spec conflicts that the prerequisites touch (section 7); a
complete migration for `conc.spawn_cb` (section 6); how a consuming bound call reaches a package (section 3); the
counts of section 6 and the throwing text helper (section 5).

Fourth revision, after the third review. Changed: the receiver's place is held from the receiver's evaluation until
the call returns, so that an argument cannot replace the callback before it is called (sections 4 and 8; prototyped);
the record of a consuming bound call carries its origin, both HIR rewriters keep it, and the count check counts bound
calls only (section 3); the resolver's tables get the once/many choice as a third key (section 3); the runtime
evidence of section 5 is limited to what was run, and the parked-task probe now counts destructor runs without ending
the process (sections 1 and 5). Two more existing defects, X8 and X9, and with them a third prerequisite Job, 0c
(sections 8 and 10).

## Summary

- Both cases of `FINDING.md` reproduce (exit codes 10 and 39).
- **Rule (Proposed).** A closure is *call-once* when its body moves a place rooted at a capture that its environment
  owns (a `move` or `share` capture). "Moves" means what the borrow checker already counts as a move, with or without
  the word `move` in the source. The rule ignores control flow, as Rust's does: a move on one path, or a move followed
  by a new assignment, still makes it call-once.
- **Where (Proposed).** The borrow checker records these moves while it checks the lambda body, which it does for every
  body since 00P. One place reads the result: `_borrow_check_lambda_body` in `driftc.py`. A prototype of exactly this
  flagged every expected shape and no control (section 2).
- **Static dispatch.** `FnMutN` and `FnOnceN` do not exist. A capturing lambda given to an `FnN`-bounded parameter is
  not monomorphised; it is boxed as `CallbackN`. Generics need the `FnOnceN` traits and one new rule: a call through an
  `FnOnceN` bound consumes its receiver, and that is recorded on the call in the generic function's body, so it holds
  for every type the function is instantiated with, also a repeatable callback and a function value (section 3;
  prototyped). The record names its origin, so that it is told apart from a call that is consuming by its receiver's
  type; normalization and a package must carry it; that path is specified and not yet probed.
- **Erased callbacks (Proposed).** New interfaces `core.CallbackOnce0..6` (and `CallbackOnceThrow0..6`) built by
  `core.callback_once0..6` (`callback_once_throw0..6`). A call consumes the callback, so a second call is the existing
  `use after move` error. `core.callbackN` rejects a call-once closure with `E_CLOSURE_CALL_ONCE`. A `CallbackN` value
  converts to `CallbackOnceN`, a named one only with `move`; nothing converts back (section 4).
- **Who releases a consumed callback.** The owner it had before the call. A consuming call makes the callback unusable
  for the checker and leaves it in its place: a local is released by its scope, a captured callback by the
  environment that holds it. So the stdlib's spawn thunk keeps the user's callback in the environment that the runtime
  owns, as today, and a task that is parked when the process exits does not lose it (Observed, section 1:
  `parked_at_exit`). The second revision moved the callback into a local of the calling scope; that loses it in
  exactly this case and is withdrawn. Only a temporary (`make_once().call()`) gets a compiler-made owner (section 4).
- **The place is held during the call.** Because the callback stays in its place, nothing may replace it between the
  evaluation of the receiver and the return of the call: an argument that assigns the place is rejected (Observed with
  the prototype, for a parameter, an owned capture, and the spelling `(move f).call(..)`). Today's borrowing call of a
  `CallbackN` has the same hole (X9), hidden by a second defect: an assignment to a variable of interface type never
  releases the old value (X8). Both are closed by a prerequisite Job (sections 4 and 8).
- **Two more ownership rules for call-once bodies** (sections 4 and 8). A `share` capture that the body moves out needs
  a live flag, or the environment's drop runs a user destructor on the emptied slot (Observed with a prototype). A
  capture that is moved, assigned again and used again in one call reads the emptied slot today (Observed); owned
  captures get one storage location for reads, writes and moves.
- **A second call from a `catch` block** is accepted today for any value consumed in the `try` (Observed; the open
  finding `work/finding-use-after-move-across-try-edge`). Fixing that is a prerequisite of this work (section 8).
- **Runtime.** The run-once APIs (`conc.spawn` and its seven siblings, `thread.vt_spawn`) take the call-once type. The
  C runtime already calls the callback once and then drops it. A consuming call is today's call on a place, so no
  layout, signature or drop contract changes at the boundary: **ABI stays 23** (section 5).
- **Migration.** In tree: 26 lambdas in 23 `.drift` programs and 19 Drift sources inside 11 Python test files are
  call-once closures in a call-many slot today. 11 + 9 of them need no source change, because they are passed bare to
  a spawn API. Three e2e cases pin the second call of a moved-from callback and must change meaning. If the owner
  removes the alias `conc.spawn_cb`, 94 call lines in 66 files are renamed to `conc.spawn` (section 6).
- **Version.** A minor bump (0.41.0 if 0.40.0 is released by then). Three prerequisite Jobs, two implementation Jobs
  and one optional (section 8).
- Nine defects met while probing and two open findings bear on this work (section 10). Two of them touch existing
  conflicts between spec and compiler and wait for a ruling; they do not block this work (section 7). Ten questions
  are open for the owner (section 11).

## 1. Reproduction

Everything needed is in this file; the programs are in the appendix. Run from the repository root with `TMPDIR` set.
One compile takes 35 to 60 s of CPU. The compiler builds its runtime library under the tree it runs from (`build/`),
so the helper runs it from an export of the source commit under `$TMPDIR` and never from the checkout.

```sh
D=$PWD/work/finding-callback-call-once/DESIGN.md; W=$TMPDIR/call-once; ROOT=${ROOT:-$TMPDIR/base}
[ -d "$ROOT" ] || { mkdir -p "$ROOT" && git archive 81ce12252a48d06fb64b7e622b976141517dcd9d | tar -x -C "$ROOT"; }
mkdir -p "$W" "$TMPDIR/drift-tmp"; export DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"; PY=/opt/drift-venv/bin/python3
# Copy a program out of the appendix: program called_twice.drift
program() { awk -v h="### $1" '$0==h{f=1;next} f&&/^```/{if(o)exit;o=1;next} o' "$D" > "$W/$1"; }
# Compile, then run cases 1..N; case n is selected by passing n-1 arguments: try file.drift N
try() { ( f=$(realpath "$1"); b="$W/$(basename "$f" .drift)"; rm -f "$b"; cd "$ROOT" || exit
  PYTHONPATH=. "$PY" -m lang.driftc.driftc --dev --stdlib-root stdlib $FLAGS "$f" --entry main::main -o "$b"; echo "compile rc=$?"
  last=${2:-1}; i=1; set --; [ -x "$b" ] && while [ $i -le "$last" ]; do timeout 20 "$b" "$@"; echo "case $i: rc=$?"; i=$((i+1)); set -- "$@" x; done ) }

for x in "called_twice 13" "run_once 14" "capture_write_lost 2"; do set -- $x; program $1.drift; try "$W/$1.drift" $2; done
for x in second_call_wrapper call_through_reference moved_receiver_then_use trait_by_value_self interface_by_value_self \
  fn_once_bound fn_mut_bound projected_move share_capture_moved by_value_receiver_capture user_callback_impl; do
  program $x.drift; try "$W/$x.drift"; done
```

The prototype: export the source commit (`git archive 81ce1225 | tar -x -C $TMPDIR/proto`), apply the patch of the
appendix, and run with `ROOT=$TMPDIR/proto DRIFT_CALLONCE_ENFORCE=1`.

**Observed on the source commit.** "Destroys" counts the `destroy` lines; every case constructs the values named.

`called_twice.drift`: compiles. Cases 1-9 are the defect; 10-13 are controls.

| Case | Shape | Result today | Prototype |
|---|---|---|---|
| 1 | `captures(move d)`, `eat(move d)`, called twice | rc=10, 2 destroys of 1 value | rejected |
| 2 | by-value `match o` of a moved-in capture, called twice | rc=39 (second call sees `None`) | rejected |
| 3 | `return move d`, called twice | rc=10, 2 destroys of 1 value | rejected |
| 4 | moved on one path only; called three times | rc=254 (5, 1, then 0), 2 destroys of 1 value | rejected |
| 5 | moved, then assigned again; called twice | rc=10, 4 destroys of 3 values | rejected |
| 6 | moved on into a nested callback; outer called twice | rc=10, 2 destroys of 1 value | rejected |
| 7 | implicit capture, `eat(move d)`, called twice | rc=10, 2 destroys of 1 value | rejected |
| 8 | `callback_throw0`, called twice | rc=10, 2 destroys of 1 value | rejected |
| 9 | an `Int` captured by `move`, `move k`, called twice | rc=70: the second call reads 0 | rejected |
| 10 | an `Int` captured by `copy`, `move k`, called twice | rc=77, correct | accepted |
| 11 | a `String` captured by `copy`, `move s`, called twice | rc=44, correct | accepted |
| 12 | by-value `match` of a Copy capture, called twice | rc=44, correct | accepted |
| 13 | immediate lambda, `eat(move d)` | rc=6, 1 destroy, correct | accepted |

`run_once.drift`: compiles. Cases 1-13 are valid programs; the design keeps them valid. The destroy counts below concern
the value that the body moves out. In cases 6, 7, 8 and 10 they do not show that the callback's environment was
released, and `consumed_receiver_env` further down shows that it is not.

| Case | Shape | Result today |
|---|---|---|
| 1, 2 | boxed and called once; boxed and never called | rc=1, rc=7; 1 destroy each |
| 3 | `conc.spawn` of a bare lambda | rc=4, 1 destroy |
| 4, 5 | passed to `F is core.Fn0<Int>` and to a `core.Callback0<Int>` parameter that call once | rc=1, rc=1; 1 destroy each |
| 6, 7 | rvalue receiver: `make_cb(..).call()` and `(move cb).call()` | rc=2, rc=3; 1 destroy each |
| 8, 9 | an outer callback captures an inner callback by move and runs `(move inner).call()`; called once, never called | rc=4, rc=9; 1 destroy each |
| 10 | `(move cb).call()` on a `CallbackThrow0` | rc=6, 1 destroy |
| 11, 12 | a struct wrapper with `call(self: Once0<R>)`; called once, never called | rc=1, rc=7; 1 destroy each |
| 13 | moved, then assigned again; called once | rc=1, 2 destroys of 2 values |
| 14 | the closures of 4 and 5 handed to code that calls twice | rc=218 (both second calls read 0), 4 destroys of 2 values |

Programs that are rejected, or crash the compiler, today:

| Program | Result today |
|---|---|
| `second_call_wrapper` | 14:158 `use after move of 'o'` [E_USE_AFTER_MOVE] |
| `call_through_reference` | 14:54 `no matching method 'call' for receiver Ref<..Once0<Int>>` |
| `moved_receiver_then_use` | 11:171 `use after move of 'cb'` [E_USE_AFTER_MOVE] |
| `trait_by_value_self` | 9:73 `use after move of 't'` [E_USE_AFTER_MOVE] |
| `interface_by_value_self` | `interface method 'run' must take self by reference` (no location) |
| `fn_once_bound`, `fn_mut_bound` | `module 'std.core' does not export trait 'FnOnce0'` / `'FnMut1'` |
| `projected_move` | 12:139 `move of a projected place is not supported in v1; move a local/param or use swap/replace` |
| `share_capture_moved` | **compiler crash**: `RuntimeError: SSA: load before store for local 'a'` (X1) |
| `by_value_receiver_capture` | **compiler crash**: `RuntimeError: SSA: load before store for local 'o'` (X2) |
| `capture_write_lost` | compiles; rc=11 and rc=11 where 23 is expected (X3) |
| `user_callback_impl` | compiles; rc=5 |

### The consumed receiver, the `catch` edge, bounds and implicit consumes

More programs, added to answer the first review. The same helpers run them:

```sh
for x in "consumed_receiver_env 13" "catch_edge_second_call 4" "moved_receiver_under_fn_bound 2" "throw_capture 2" \
  "same_fn_value_two_generics 2"; do set -- $x; program $1.drift; try "$W/$1.drift" $2; done
for x in bound_uninstantiated moved_receiver_twice_under_fn_bound; do program $x.drift; try "$W/$x.drift"; done
# With the prototype (Appendix C applied to an export of the source commit in $TMPDIR/proto):
#   ROOT=$TMPDIR/proto DRIFT_RECV_OWNER=1         try consumed_receiver_env.drift 13   (and moved_receiver_under_fn_bound 2)
#   ROOT=$TMPDIR/proto DRIFT_CALLONCE_ENFORCE=1   try implicit_consumes.drift 5
#   ROOT=$TMPDIR/proto DRIFT_RECV_OWNER=1         try fn_once_single_call.drift 4
#   ROOT=$TMPDIR/proto                            try fn_once_twice_fn_value.drift ; try fn_once_twice_callback.drift
```

**`consumed_receiver_env.drift`** (Observed). Every environment holds `d`, which the body moves out, and `k`, which the
body only reads. `destroy K` is printed when the environment is released. The first version of this design counted
only the value that the body moves into `eat`; that count cannot show whether the environment was released.

| Case | Shape | Source commit | Prototype, `DRIFT_RECV_OWNER=1` |
|---|---|---|---|
| 1 | control: a named callback, called once | rc=3; D, K | same |
| 2 | `(move cb).call()` | rc=3; D only: **environment leaked** | rc=3; D, K |
| 3 | `make_cb(1).call()` | rc=3; D only: leaked | rc=3; D, K |
| 4 | an outer callback runs `(move inner).call()` on its capture; the outer one is a named local | rc=3; D only: leaked | rc=3; D, K |
| 5 | control for 4: `inner.call()` in place | rc=3; D, K | same |
| 6 | spawned task runs `(move inner).call()` on its capture | rc=3; D only: leaked | rc=3; D, K |
| 7 | control for 6: `conc.spawn(move inner)` | rc=3; D, K | same |
| 8 | `(move cb).call()`, the callback throws after moving `d` | rc=8; D only: leaked | rc=8; D, K |
| 9 | control for 8: named throwing callback | rc=9; D, K | same |
| 10 | `(move cb).call(boom(true))`: a later argument throws, the callback never runs | rc=10; **neither D nor K**: leaked | rc=10; D, K |
| 11 | control for 10: `val mine = move cb; mine.call(boom(true))` | rc=11; D, K | same |
| 12 | struct wrapper with a by-value `call` | rc=3; D, K | same |
| 13 | spawned task consumes an outer callback that consumes an inner one | rc=3; D only: leaked | rc=3; D, K |

Each line printed once per value in every cell. This is destructor counting, not a memory check: it shows that the
environment's drop ran, not that the allocation was returned. The memcheck commands of section 8 are for that.

How to read this table after the third revision. Every case calls `Callback0.call`, which borrows. Cases 2, 3, 4, 6,
8, 10 and 13 call it on a temporary, a form the spec does not allow (§3.7; section 7): they show what the compiler
does today (defect X6), not valid programs. The prototype column shows that a compiler-made local releases a
temporary receiver exactly once; the design keeps that owner for true temporaries only (cases 3, 8, 10). For
`(move x).call()` on a place (cases 2, 4, 6, 13) the design no longer moves the callback at all; the next subsection
shows why. Cases 5 and 7 are the in-place call that the design relies on.

**`catch_edge_second_call.drift`** (Observed, source commit). `Once.call` takes `self` by value, like a call-once
callback. The program compiles. Expected: four `use after move of 'o'` errors.

| Case | Shape | Result today |
|---|---|---|
| 1 | `try o.call() catch { .. o.call() .. }`, the call throws | rc=0: the handler runs the body again on the emptied value; `destroy D` twice for one value |
| 2 | `try (o.call() + boom(true)) catch { .. o.call() .. }`, a later operation throws | the same |
| 3 | `try { val a = o.call(); .. } catch { .. o.call() .. }`, the call throws | the same |
| 4 | `try { val a = o.call(); val b = boom(true); .. } catch { .. o.call() .. }`, a later operation throws | the same |

**Bounds** (Observed).

| Program | Tree | Result |
|---|---|---|
| `bound_uninstantiated`: `t.run() * 10 + t.run()` with `run(self: Self)`, under `T is Tr`, never instantiated | source commit | compiles; rc=5. The bound alone does not make the call consuming |
| `trait_by_value_self` (first table): the same body instantiated with a struct | source commit | rejected, because the struct's own method takes `self` by value |
| `moved_receiver_under_fn_bound`: `(move f).call()` under `F is core.Fn0<Int>`, with a function value and with a callback | source commit | rc=7; rc=2 without `destroy K`: the callback's environment leaks (the defect of the table above) |
| the same | prototype, `DRIFT_RECV_OWNER=1` | rc=7; rc=2 with `destroy K` |
| `moved_receiver_twice_under_fn_bound`: a second `(move f).call()` | source commit | 5:94 `use after move of 'f'` |
| `same_fn_value_two_generics`: one function value given to two `Fn0`-bounded functions | source commit | rc=7, rc=77 |
| `fn_once_twice_fn_value`: `f.call() * 10 + f.call()` under only `F is core.FnOnce0<Int>`, a function value | prototype | 5:90 `use after move of 'f'` [E_USE_AFTER_MOVE] |
| `fn_once_twice_callback`: the same, a repeatable `Callback0` | prototype | 4:90 `use after move of 'f'` [E_USE_AFTER_MOVE] |
| `fn_once_single_call`: one call under `FnOnce0` (function value; callback), two calls under `Fn0` (function value; callback) | prototype, `DRIFT_RECV_OWNER=1` | rc=7; rc=2 with `destroy K`; rc=88; rc=22 with `destroy K` |

**Consumes without the word `move`** (Observed).

| Program | Tree | Result |
|---|---|---|
| `implicit_consumes` case 1: `core.drop_value(a)`, `a` a move capture | prototype, enforcing | 18:118 `E_CLOSURE_CALL_ONCE`, recorded as an implicit move |
| case 2: `mem.replace(g, a)` | prototype, enforcing | 20:142 `E_CLOSURE_CALL_ONCE`, implicit |
| case 3: `o.call()` with `call(self: Once)` | prototype, enforcing | 22:119 `E_CLOSURE_CALL_ONCE`, implicit |
| case 4: `throw e`, `e` a move capture that is not Copy | prototype, enforcing | 24:126 `E_CLOSURE_CALL_ONCE` |
| case 5: `c.get()` with `get(self: C)`, `C` Copy | prototype, enforcing | not flagged |
| `throw_capture` case 1: the closure of case 4, called twice | source commit | compiles; the second call aborts: `[drift:contract] String tombstone observed (byte access)`, rc=134 |
| `throw_capture` case 2: the closure of case 5, called twice | source commit | rc=55, correct |
| `by_value_receiver_capture` (first table), and `boxed_drop.drift` / `boxed_replace.drift` of `work/finding-move-capture-consume-intrinsic-ice` | source commit | compiler crash, `SSA: load before store` |

The classification runs (`DRIFT_CALLONCE_ENFORCE`, the corpus scan) and the `consumed_receiver_env` run used the patch
of Appendix C without its `FnOnce0` hunks; the three `fn_once_*` runs used all of it.

### A parked task, a `share` capture with a destructor, a capture assigned again

Added to answer the second review. `try` passes `$FLAGS` to the compiler.

```sh
program reinit_in_call.drift; try "$W/reinit_in_call.drift" 3
program reinit_in_loop.drift; try "$W/reinit_in_loop.drift" 2
program parked_at_exit.drift; FLAGS=--allow-unsafe try "$W/parked_at_exit.drift" 3
for x in named_callback_bare_argument named_callback_moved_then_used; do program $x.drift; try "$W/$x.drift"; done
# With the prototype:
#   ROOT=$TMPDIR/proto DRIFT_RECV_OWNER=1 FLAGS=--allow-unsafe   try parked_at_exit.drift 3
#   ROOT=$TMPDIR/proto DRIFT_SHARE_MOVE=1                        try share_capture_user_destructor.drift 4
#   ROOT=$TMPDIR/proto DRIFT_SHARE_MOVE=1 DRIFT_SHARE_FLAG=1     try share_capture_user_destructor.drift 4
#   ROOT=$TMPDIR/proto DRIFT_LOGICAL=1    try fn_once_twice_fn_value.drift ; try fn_once_twice_callback.drift
#   ROOT=$TMPDIR/proto DRIFT_LOGICAL=1    try fn_once_single_call.drift 4
```

**`parked_at_exit.drift`** (Observed). A task runs a callback that owns `k` and only reads it. The callback reports
that it has started and then sleeps for ten minutes. `main` waits for the report and returns without joining. Console
output from a destructor is not visible that late in the process (Observed: a first version that printed through
`std.console` showed nothing in any case). So the destructor of `K` writes one `K` to the C standard output with
`putchar` and returns; libc flushes that buffer after the exit handlers. The number of `K` characters is the number
of destructor runs, and the release that the destructor is part of runs to its end.

| Case | Shape | Source commit | Prototype of the second revision, `DRIFT_RECV_OWNER=1` |
|---|---|---|---|
| 1 | the callback is given to `conc.spawn`; the stdlib thunk calls it in place | one `K`, rc=0 | one `K`, rc=0 |
| 2 | a task calls the callback it captured in place: `inner.call()` | one `K`, rc=0 | one `K`, rc=0 |
| 3 | a task moves the callback out of its environment and calls it: `(move inner).call()` | no `K`, rc=0: **not released** | no `K`, rc=0: **not released** |

What this shows and what it does not: in cases 1 and 2 the destructor of the live capture ran exactly once during
process exit and the process then ended normally. The third revision's version of this probe ended the process inside
the destructor (`_exit(42)`), which showed only that the destructor was entered; that version is withdrawn. Neither
version shows that the environment's memory was returned, or returned once: that is the memcheck lane (section 8).

Case 3 with the prototype is the review's finding, reproduced. The local that the second revision proposed as the
owner of a consumed callback is on the task's stack, and process exit frees that stack without unwinding it. In cases
1 and 2 the callback stays in the environment that the runtime holds, and process exit releases it.

**`share_capture_user_destructor.drift`** (Observed with the prototype; on the source commit the program crashes the
compiler, X1). `Tok` implements `Share` and has a destructor. The original has tag 7, the second owner made by `share`
has tag 107, and the destructor reports any other tag as `ZEROED`.

| Case | `DRIFT_SHARE_MOVE=1`: the `share` capture is moved through the capture-slot helper, no live flag | plus `DRIFT_SHARE_FLAG=1`: the slot has a live flag |
|---|---|---|
| 1. the body moves the second owner out | rc=107; `second owner`, **`ZEROED`**, `original`: the environment's drop ran the destructor on the emptied slot | rc=107; `second owner`, `original` |
| 2. the move is on a path that does not run | rc=5; `second owner`, `original` | same |
| 3. the callback is never called | rc=3; `second owner`, `original` | same |
| 4. control: the second owner is only read | rc=107; `second owner`, `original` | same |

**`reinit_in_call.drift`, `reinit_in_loop.drift`** (Observed, source commit).

| Program, case | Shape | Expected | Source commit |
|---|---|---|---|
| `reinit_in_call` 1 | boxed callback, one call: `val a = eat(move d); d = mk(a + 1); return a * 10 + eat(move d);` | 12; `destroy D` twice | rc=10; `destroy D` **three** times. The second move reads the emptied slot, and a destructor runs on that zeroed value |
| `reinit_in_call` 2 | control: the same body in a function | 12; twice | rc=12; twice |
| `reinit_in_call` 3 | boxed callback: move, assign, then read `d.n` | 12; twice | rc=10; twice |
| `reinit_in_loop` 1 | boxed callback: move and assign in a loop, three times | 7; four times | the compiler stops: `error: internal: destructible plan contract failure (drop_before_overwrite: PathDependent zero-storage-UNSAFE local without a drop flag at (fn=__lambda_cb_case1_0_0, block=if_then, idx=19, local=d)..` (X7) |
| `reinit_in_loop` 2 | control: the same loop in a function. The program does not build because of case 1; run alone (case 1 deleted) it gives | 7; four times | rc=7; four times |

So a closure does not need a second call to read a moved-from capture: one call that moves, assigns and uses again is
enough.

**A consuming call that is recorded and leaves the value in place** (Observed with the prototype, `DRIFT_LOGICAL=1`:
the bound call is recorded by its source position, the borrow checker moves the receiver place, lowering is
untouched).

| Program | Result |
|---|---|
| `fn_once_twice_fn_value` | 5:90 `use after move of 'f'` [E_USE_AFTER_MOVE]. The line is printed twice (Inferred: template check and instance check; the implementation must report once) |
| `fn_once_twice_callback` | 4:90, the same |
| `fn_once_single_call` | rc=7; rc=2 with `destroy K`; rc=88; rc=22 with `destroy K`. No owner switch is set: the callback stays in the parameter `f`, and the parameter's scope releases it |

**A named callback as an argument** (Observed, source commit; both must stay as they are).

| Program | Result |
|---|---|
| `named_callback_bare_argument`: `conc.spawn(cb)` | 6:69 `cannot copy 'cb': type 'std.core.Callback0<Int>' is not Copy (use move cb)` |
| `named_callback_moved_then_used`: `conc.spawn(move cb); .. cb.call()` | 6:91 `use after move of 'cb'` [E_USE_AFTER_MOVE] |

### An argument that replaces the receiver, and an assignment to a callback variable

Added to answer the third review. The first callback owns an `Old`, its replacement a `New`; each body prints its name
when it runs, and each destructor prints.

```sh
for x in "argument_reassigns_receiver 4" "argument_reassigns_moved_receiver 2" "assign_live_callback 6"; do set -- $x; program $1.drift; try "$W/$1.drift" $2; done
# With the prototype (the recorded consuming call, without and with the hold of section 4):
#   ROOT=$TMPDIR/proto DRIFT_LOGICAL=1                try fn_once_argument_reassigns.drift 2          (also _moved, _capture)
#   ROOT=$TMPDIR/proto DRIFT_LOGICAL=1 DRIFT_HOLD=1   try fn_once_argument_reassigns.drift            (also _moved, _capture)
#   ROOT=$TMPDIR/proto DRIFT_LOGICAL=1 DRIFT_HOLD=1   try fn_once_reassign_after_call.drift ; try fn_once_argument_throws.drift 3
# The hold on every receiver of interface type (Job 0c part 1), as a measurement:
#   ROOT=$TMPDIR/proto DRIFT_HOLD_IFACE=1   try argument_reassigns_receiver.drift 0   (0: compile only)
```

**Today's borrowing call, source commit** (Observed). `cb` is a `core.Callback1<Int, Int>`.

| Program, case | Shape | Result |
|---|---|---|
| `argument_reassigns_receiver` 1 | local: `cb.call(match flag { true => { cb = make_new(); 1 }, false => { 2 } })`, `flag` true | compiles. `old body runs`, rc=11: the call ran the value read before the argument. `destroy New` once; **`Old` is never destroyed** |
| 2 | the same, `flag` false | `old body runs`, `destroy Old`, rc=12 |
| 3 | the receiver is an owned capture of an outer callback; the argument assigns the capture | compiles. `old body runs`, `destroy Old`, rc=11; **`New` is never destroyed** (the lost write of X3) |
| 4 | the same, `flag` false | `old body runs`, `destroy Old`, rc=12 |
| `argument_reassigns_moved_receiver` 1 | local: `(move cb).call(match flag { true => { cb = make_new(); 1 }, .. })` | compiles. `old body runs`, `destroy New`, rc=11; `Old` never destroyed |
| 2 | the same, `flag` false | `old body runs`, rc=12; `Old` never destroyed (X6: the moved receiver has no owner) |

So the compiler accepts an argument that assigns the receiver's place today (X9). No memory is touched after its
release only because the assignment does not release anything, which is the next table.

**An assignment to a variable that holds a callback, source commit** (Observed).

| `assign_live_callback` case | Shape | Result |
|---|---|---|
| 1 | local: `var cb = make_old(); cb = make_new(); return cb.call(1);` | `new body runs`, `destroy New`, rc=91; **`Old` is never destroyed** |
| 2 | parameter: `f = move g; return f.call(1);` | the same |
| 3 | local: call, assign, call | `old body runs`, `new body runs`, `destroy New`, rc=103; `Old` never destroyed |
| 4 | local, assigned inside a `match` arm | as case 1 |
| 5 | control: a struct local assigned again | `destroy Old` twice, rc=2: both struct values are released |
| 6 | the parameter shape in a generic function, `F is core.Fn1<Int, Int>` | as case 1 |

An assignment to a variable of interface type stores the new value and never releases the old one (X8).

**The recorded consuming call with a hold on the receiver's place** (Observed with the prototype). `run` is generic
with `F is core.FnOnce1<Int, Int>`; `f` holds the first callback, `g` the replacement.

| Program | `DRIFT_LOGICAL=1`: the third revision's rule | plus `DRIFT_HOLD=1`: the place is held while the arguments run |
|---|---|---|
| `fn_once_argument_reassigns`: `f.call(match flag { true => { f = move g; 1 }, false => { 2 } })` | compiles; case 1: `old body runs`, `destroy New`, rc=11, `Old` never destroyed | rejected: 14:129 `cannot write to 'f' while it is borrowed`, note 14:92 `borrow created here` (the statement that contains the call) |
| `fn_once_argument_reassigns_moved`: the same with `(move f).call(..)` | compiles; the same output | rejected: 13:136, note 13:92 |
| `fn_once_argument_reassigns_capture`: `f` and `g` are owned captures of a boxed closure | compiles; case 1: `old body runs`, `destroy Old`, rc=11, `New` never destroyed | rejected: 14:119, note 14:82 |
| `fn_once_reassign_after_call`: `val a = f.call(two()); f = move g; return a + f.call(1);` | not run | compiles; `old body runs`, `new body runs`, `destroy New`, rc=103. `Old` is never destroyed: X8, not the hold |
| `fn_once_argument_throws` 1: `try { val a = f.call(boom(true)); .. } catch { f = move g; return f.call(1); }` | not run | compiles: the hold does not reach the handler. `new body runs`, `destroy New`, rc=91; `Old` never destroyed (X8) |
| `fn_once_argument_throws` 2: the same, the argument does not throw | not run | `old body runs`, `destroy New`, `destroy Old`, rc=12 |
| `fn_once_argument_throws` 3: no handler in the function, the argument throws out of it | not run | `destroy Old` once, the body never runs, rc=50: the parameter's scope releases the uncalled callback |

**The same hold on every receiver of interface type** (Observed with the prototype, `DRIFT_HOLD_IFACE=1`; compile
only). This is Job 0c part 1 as a measurement: in the ordinary method-call path, a receiver that is a place of
interface type is held while the arguments are visited.

| Program | Result |
|---|---|
| `argument_reassigns_receiver` | rejected: 15:98 `cannot write to 'cb' while it is borrowed` (case 1, the local) |
| the same program without case 1 | rejected: the same error at the assignment inside the boxed closure (case 3, the owned capture) |
| `consumed_receiver_env`, `run_once`, `called_twice` | compile |
| `examples/tcp_echo/main.drift`, `examples/sync_mpsc_queue/main.drift`, `examples/logging/pluggable_formatter.drift`, `examples/order_fulfillment.drift` | compile |

Every compile checks the stdlib modules that the program imports, so the stdlib code these seven programs pull in
passes with the hold. It is a sample, not a scan of the tree, and the switch does not hold a receiver that is a field
reached through a reference (`self.cb.call(..)` with `self: &T`), because the helper it uses for the type of a place
stops at a reference.

Limits: the prototype's hold is one call of the existing `_hold_place` in the recorded-call branch. It runs for the
bound call only (`CallbackOnceN` does not exist yet). The handler of `fn_once_argument_throws` is entered with the
state from before the `try` (Job 0a is not in the prototype), so that run shows that the hold is gone in the handler
and nothing about the moved state there. The in-place lowering of `(move f).call(..)` is not prototyped: the checker
verdict is the prototype's, the lowering under it is today's physical move.

## 2. Question 1: classification

### The rule (Proposed)

A closure is **call-once** if its body moves a place rooted at one of its captures of kind `move` or `share`.
Otherwise it is call-many. A captureless lambda is always call-many.

A *move* is what the borrow checker treats as one. Confirmed, `lang/driftc/borrow_checker_pass.py`: every transition of
a place to `MOVED` goes through two functions.

| Function | Reached from | Source forms |
|---|---|---|
| `_force_move_place_use` (1112) | a move node (2248); `_apply_lambda_capture_moves` (736) | `move x`, in any position: argument, `return move x`, `val y = move x`; `throw x`; a nested lambda that captures `x` by move |
| `_force_move_place_use_implicit` (1138) | by-value `match` (2670); `_consume_place_value` (1105), for a value that is not Copy | `match x { .. }` when `x` is neither a reference nor Copy; a by-value method receiver `x.m()` (spec §3.7); the operand of a consume intrinsic |

The four forms the brief names are covered: an explicit move, a consuming call (`f(move x)`, or `x.m()` with `self` by
value), a by-value match, and a move inside a nested lambda (the nested lambda's capture item is the move; what its
own body does is judged for the nested closure).

### Consumes without the word `move`

The type checker demands `move` for a named value that is not Copy in most consuming positions (`cannot copy 'd': type
'D' is not Copy (use move d)`; Observed for `return d`). It accepts a bare name in the positions below. The first
version of this design named only the first two.

| Position | In a boxed body on the source commit | Recorded through |
|---|---|---|
| by-value `match x` | compiles; a second call sees the emptied value (`called_twice` case 2) | the second function |
| receiver of a method that takes `self` by value, `x.m()` | compiler crash (X2) | the second function (`borrow_checker_pass.py` 2492-2497) |
| operand of `core.drop_value(x)`; new value of `mem.replace(p, x)` | compiler crash (the open finding `work/finding-move-capture-consume-intrinsic-ice`) | the second function (2313, 2332: the operand is visited as consumed) |
| the other consume intrinsics that lower through `_lower_owning_consume` (`hir_to_mir.py` 9648): `mem.write`, `mem.maybe_write`, `mem.ptr_write` | not probed | Inferred: the second function |
| `throw x` | compiles; a second call aborts (`throw_capture` case 1) | the first function: the operand reaches the checker as a move node (Observed: the prototype records it as an explicit move) |
| a nested boxed lambda that uses `x` without a capture list | compiles | the first function, through `_apply_lambda_capture_moves`: an implicit capture of a boxed lambda is a move capture (Inferred from `capture_as_move`; the explicit form is `called_twice` case 6) |

- **Classification (Observed with the prototype).** Each of these reaches one of the two functions, so the rule needs
  no list of positions. `implicit_consumes` cases 1-4 (intrinsic operand twice, by-value receiver, `throw`) are
  flagged. Case 5, a Copy receiver of a by-value method, is not: `_consume_place_value` (1094-1107) moves only a value
  that is not Copy.
- **In a call-many slot** each of them is `E_CLOSURE_CALL_ONCE` at the consuming expression. The error comes from the
  body check, which runs before the body is lowered, so the forms that crash the compiler today are rejected before
  they reach the crash (Observed: the prototype reports the error and exits normally).
- **In a call-once slot** the body is valid and must lower. A by-value receiver and a moved `share` capture need
  Job 0b (section 8). An intrinsic operand needs the ruling of section 7 first: the bare form may turn out not to be
  legal at all. Until then such a call-once closure crashes the compiler exactly as today.

Why `move` and `share` captures only (Confirmed, `_emit_lambda_capture_prologue`, `hir_to_mir.py` 6053-6120):

- A boxed callback keeps its `move` and `share` captures in the heap environment. The body works on them in place, and
  a move of a `move` capture goes through `_move_from_callback_capture_slot`, which empties the slot and clears its
  `__live<slot>` flag. The next call finds the emptied slot. This is the defect. (A move of a `share` capture is not
  handled there and crashes the compiler, and its slot has no flag: X1, section 4.)
- A `copy` capture is copied into a body local on every call. Moving that local does not touch the environment
  (Observed: cases 10 and 11).
- A `&` or `&mut` capture cannot be moved: `E_MOVE_OF_BORROWED_CAPTURE` (00P).

The rule is flow-insensitive on purpose. Rust decides a closure's kind from how the body uses each capture, not from
which paths run, and the ruling says to follow Rust.

### Where the compiler decides (Proposed)

1. `BorrowChecker` gets a result field, `capture_moves`. Both functions above record `(capture, span, explicit or
   implicit)` just before they set `MOVED`, when the place's base is `PlaceKind.CAPTURE` and overlaps a capture of kind
   `MOVE` or `SHARE` in `self.lambda_captures`. No new walker: the checker's own two choke points report.
2. `_borrow_check_lambda_body` (`driftc.py` 6501) is the one reader. It is called for every lambda body from both
   lowering worklists (7438 and 7996), after 00P's capture inference and body check. It knows the lambda
   (`spec.lambda_expr`) and whether it is boxed (`spec.is_callback_lambda`).
3. The lambda's *slot* decides what a call-once body means. The call resolver already marks a boxed lambda when it types
   `core.callbackN(lambda)` (`call_resolver.py` 6004-6005, `capture_as_move`). It records there which constructor
   boxes the lambda, its span, and whether the wrap is implicit.

| Slot | Requires | A call-once body is |
|---|---|---|
| immediately invoked lambda | nothing: it runs once | accepted, as today |
| `core.callbackN`, `core.callback_throwN`, explicit or implicit (a `CallbackN`-typed parameter, field, binding or return; an `FnN`-bounded parameter) | call-many | **rejected**, `E_CLOSURE_CALL_ONCE` |
| `core.callback_onceN`, `core.callback_once_throwN`, explicit or implicit (section 4) | nothing | accepted |
| captureless lambda stored as `Fn(..)` | nothing: no captures | accepted |

The check only *rejects*. It never changes a type: the type of a boxed closure is fixed by the constructor the user (or
the implicit wrap) chose. So no type decision lives in checker locals, and nothing that lowering depends on is inferred
late (Checker/Lowering Rule 1).

**Observed with the prototype** (patch in the appendix: 40 lines in the checker and `driftc.py`, one in the resolver):
`called_twice` cases 1-9 rejected, 10-13 accepted (13 is the immediate lambda). In `run_once`, every boxed lambda that
moves a capture is reported: 16 errors, at least one in each of the 14 cases, so each valid run-once shape needs the
call-once constructor of section 4. The error is at the move: `17:113` in case 1 is the `move d` expression. Output in
Appendix B.

### Edge cases

| Case | Ruling | Evidence |
|---|---|---|
| Moved on some paths only | call-once | Observed, case 4: today the third call reads the emptied value |
| Moved in a loop | The body check already rejects the second iteration (`use after move`, 00P row 17). If the loop assigns it again each time, the body is valid and call-once | Confirmed |
| Moved, then assigned again | call-once, as in Rust. Not an exception: a body that throws between the move and the assignment leaves the slot empty. The body itself must still be right within one call, and today it is not: the assignment goes to a body local, and a later read or move in the same call gets the emptied slot (X3). Job 0b gives owned captures one storage location before a call-once slot accepts such a body | Observed: `called_twice` case 5; `reinit_in_call` returns 10 for 12 and runs a destructor on a zeroed value; `reinit_in_loop` stops the compiler (X7) |
| Field of a capture | No partial moves exist: `move w.inner` is rejected. `var own = move g; mem.replace(own.res, ..)` moves the root: call-once. `mem.replace(g.res, ..)` borrows: call-many | Observed, `projected_move`; `owned_field_read_destroyed_once/main.drift:64` |
| Copy *type*, `copy` capture | call-many: the body moves its own copy | Observed, cases 10-12 |
| Copy *type*, `move` capture, explicit `move k` | **call-once.** This differs from Rust, where moving a Copy value copies it. In Drift `move` always invalidates its source (`_force_move_place_use`, docstring), and the slot is emptied: the second call reads 0. Fix at the site: `captures(copy k)` | Observed, case 9 |
| By-value `match` of a Copy or reference capture | not a move; call-many | Observed, case 12 |
| A Copy capture used as the receiver of a by-value method, or as an intrinsic operand | copied, not moved; call-many | Observed: `implicit_consumes` case 5, `throw_capture` case 2 |
| `share` capture | The environment owns the second owner. `move a` in the body: call-once. Reading or `a.get()`: call-many. The slot needs a live flag once it can be moved out (section 4) | Confirmed; `move a` crashes the compiler today (X1). Observed with the prototype: `share_capture_user_destructor` |
| `&`, `&mut` capture | never call-once; a move is already an error | 00P |
| Implicit capture in a boxed lambda | captured by move (`capture_as_move`), so the same rule | Observed, case 7 |
| A parameter of the lambda is moved | not a capture; call-many | Confirmed: `PlaceKind.PARAM` |
| A captured call-once callback is called | `cb.call()` consumes `cb`, a capture: the enclosing closure is call-once. This is the stdlib spawn thunk. The callback stays in the environment slot (section 4) | Observed for the classification with the explicit form `(move inner).call()`: `run_once` cases 8-9. Inferred for the consuming call: it reaches the same choke point |
| The body has other borrow errors | Report those only. `E_CLOSURE_CALL_ONCE` is added when the body is otherwise clean, so one mistake gives one error | Proposed; the prototype does this |
| Lambda in a generic function nobody instantiates; a build that emits nothing | Not reported, because the body check does not run there (00P Open 2 and 3). Closing those gaps closes this one too | Confirmed |
| A move in unreachable code | Follows the checker, which visits what the body check visits | Open, minor |

## 3. Question 2: static dispatch

**Do the traits of §22.4 exist?** Partly.

- Confirmed: `stdlib/std/core/core.drift` 387-420 declares `Fn0`..`Fn6`, each `fn call(self: &Self, ..) nothrow -> R`,
  and the `FnThrow0..6` family. There is no `FnMutN` and no `FnOnceN` (Observed: `fn_once_bound`, `fn_mut_bound`).
- Confirmed: the traits are not implemented by closure types. The solver proves `F is FnN` for exactly two kinds of
  type (`traits/solver.py` 363-380): a non-throwing function type, and the interface `CallbackN`.
- Confirmed and Observed: a capturing lambda given to an `FnN`-bounded parameter is not monomorphised. The resolver
  wraps it in an implicit `core.callbackN` and instantiates `F := CallbackN<..>`. The IR of `run_once` has
  `once__inst__..(%DriftIface %f)` and the lambda is `__lambda_cb_case4_0_0`, a boxed callback.

**Is the rule enforced?** No. `twice(| | captures(move e) => { return eat(move e); })` with `F is core.Fn0<Int>`
compiles and the second `f.call()` reads the emptied value (Observed, `run_once` case 14).

**Smallest correct implementation (Proposed).** Every capturing closure reaches a generic function as a boxed callback,
so the closure side reduces to the erased case of section 4. The call inside the generic function needs its own rule.

1. Declare in `std.core`, next to `FnN`:
   `pub trait FnOnce0<R> { fn call(self: Self) nothrow -> R; }` up to `FnOnce6`, and `FnOnceThrow0..6`
   (`fn call(self: Self, ..) -> R`).
2. Solver: prove `F is FnOnceN<..>` for a non-throwing function type, for `CallbackN<..>` and for `CallbackOnceN<..>`;
   `FnOnceThrowN` likewise for what `FnThrowN` accepts today plus `CallbackOnceThrowN`. `FnN` keeps its two cases. So
   every `FnN` type is an `FnOnceN` type, and not the reverse. The complete list of pairs is in the next subsection.
3. Resolver: a lambda given to a parameter bounded by `FnOnceN` is wrapped in an implicit `core.callback_onceN` and
   `F := CallbackOnceN<..>`. A lambda given to an `FnN`-bounded parameter stays `core.callbackN`, where the check of
   section 2 rejects a call-once body. This is the existing wrap, but not "one more row in the table", as the third
   revision said: the resolver's lookups cannot tell the two families apart today. The next subsection says how they do.
4. A call through an `FnOnceN` bound consumes its receiver, whatever type the function is instantiated with. This is
   the subsection after that.

### The resolver's tables: once or many is a third key (Proposed)

**Why a row is not enough** (Confirmed, `call_resolver.py`). The resolver names a callback kind by two values,
`(arity, throws)`.

- Forward: `_CALLBACK_KIND_BY_IFACE[name]` and `_CALLBACK_KIND_BY_INTRINSIC[name]` give `(arity, throws)` (217-224).
- Reverse: `_CALLBACK_INTRINSIC_BY_KIND[(arity, throws)]` and `_CALLBACK_IFACE_BY_KIND[(arity, throws)]` give one name
  each (225-236).
- A second non-throwing row of arity 0 has the key `(0, False)` again. In the reverse tables the later row replaces
  the earlier one: every implicit wrap of that kind would build `callback_once0`, or none would, depending on the
  order of the rows. In the forward direction both interfaces would report the same kind, so a slot of type
  `CallbackOnce0` and one of type `Callback0` could not be told apart either.

**Rule.** A kind is three values, `(arity, throws, once)`.

- `_CALLBACK_ROWS` gets, per arity, the names of both families: next to today's seven keys, `callback_once_name`,
  `callback_once_throw_name`, `iface_once_name`, `iface_once_throw_name`, `fn_once_trait`, `fn_once_throw_trait`. All
  derived sets and tables are still built from it. That is 7 arities x 2 x 2 = 28 kinds.
- Both forward tables return the three values; both reverse tables are keyed by the three values.
- `_implicit_callback_wrap` (445-459) takes `once` as a required keyword argument next to `is_throw`. It has no
  default, so a call site that does not decide does not load.

**Where each site takes `once` from.**

| Site (`call_resolver.py` unless named) | What it decides | Source of `once` |
|---|---|---|
| `_callback_param_kind` 291-311, `_callback_param_kind_permissive` 314-344 | the kind of a parameter whose type is a callback interface | the interface's name, through `_CALLBACK_KIND_BY_IFACE` |
| `type_checker.py` 4835-4839 | parameter and result types that a lambda is expected to have in a callback-typed position | none needed: it uses arity and `throws` and ignores the third value |
| Implicit wrap of a lambda or a function given to a callback-typed slot: 375-436, 4170-4196, 4215-4228, 8106-8130 | which constructor wraps the argument | the slot's interface: `CallbackOnceN` gives `callback_onceN`, `CallbackN` gives `callbackN`. The three sites that compute `is_throw` from the interface name (4190, 4223, 8125) compute `once` from the same name, with a helper next to `_is_callback_throw_iface` (255) |
| Overload candidates: 7656-7664, 7810-7856 | one kind for all candidates, or no wrap | the candidates' kinds are compared as three values. Two overloads that differ only in once/many are different kinds and are handled as a throwing and a non-throwing overload are today: no wrap, and the existing `no matching overload` diagnostic (7826-7830) |
| A lambda given to a bounded type parameter: `_fn_trait_expected` 3374-3381 and 8025-8035, the wrap at 8092-8096 | the kind that the trait of the bound asks for | the trait: `FnN` gives `(n, false, many)`, `FnOnceN` gives `(n, false, once)`, `FnThrowN` and `FnOnceThrowN` likewise with `throws`. The inline unions of trait names (2899, 3295, 3446, 7944) and `_CALLBACK_FN_TRAIT_NAMES` (7356, 7466) include the once traits |
| Explicit constructor: 5963-5990 | the interface type that `core.callback..N(..)` builds | the constructor's name, through `_CALLBACK_KIND_BY_INTRINSIC`, then `_CALLBACK_IFACE_BY_KIND` with the same three values (5977-5982). `callback_once0` builds `CallbackOnce0` and never `Callback0`. `IntrinsicKind` (5984) gets the new names |
| Throw checks on the constructor's argument: 6006, 6063-6126 | whether the body may throw | unchanged: `throws` only |
| Membership sets `_CALLBACK_IFACE_NAMES`, `_CALLBACK_INTRINSIC_NAMES`: 356, 4166, 4177, 4219, 5963, 7545-7546, 7995, 8009, 8102, 8112 | "is this a callback constructor, or a callback interface, at all" | both families are members. The sites that go on to wrap take `once` as in the rows above |

**The pairs the solver proves** (`_CALLBACK_FN_PAIRS`, 239-243, read by `traits/solver.py` 363-380). "today" marks an
existing pair.

| Subject type | `FnN` | `FnOnceN` | `FnThrowN` | `FnOnceThrowN` |
|---|---|---|---|---|
| a non-throwing function type | yes (today, 364-372) | yes | as today | as `FnThrowN` |
| `CallbackN` | yes (today) | yes | no | no |
| `CallbackOnceN` | **no** | yes | no | no |
| `CallbackThrowN` | no | no | yes (today) | yes |
| `CallbackOnceThrowN` | no | no | **no** | yes |

- The two "no" entries in bold are the rule: a call-once callback never satisfies a repeatable bound.
- The throwing and the non-throwing families stay apart, as today. The solver's function-type case covers the
  non-throwing traits only; whatever a function value does under `FnThrowN` today, it does the same under
  `FnOnceThrowN`. No new case is proposed there.
- Interface and constructor: `callbackN` builds `CallbackN`, `callback_throwN` builds `CallbackThrowN`,
  `callback_onceN` builds `CallbackOnceN`, `callback_once_throwN` builds `CallbackOnceThrowN`. Nothing else.
- A parameter bounded by `FnN` and `FnOnceN` of the same arity at once is rejected in the first implementation: the
  combination is redundant, and `f.call()` would name a method of both traits.

The prototype does not show any of this. It adds `FnOnce0` and `FnOnce1` as trait names and two pairs, and no second
callback family, so its tables never meet the collision. The controls are in section 8.

### A call through an `FnOnceN` bound consumes its receiver

**Why the bound must decide, and not the type** (Confirmed unless marked).

- A generic function is checked once as a template, with type variables, and once more per instance: the instance's
  body is a copy of the template's (`inst_hir = normalize_hir(template_hir)`, `driftc.py` 5221), checked with the type
  parameters bound to concrete types (5252-5262).
- In the instance, `f.call()` is resolved by the concrete type of `f`. A function value goes through
  `call_resolver.py` 2318-2348, an interface value through 2349-2431. Both give an indirect call. The bound is not
  consulted. A struct resolves to its own `implement` method.
- The borrow checker treats a receiver as consumed only when the call resolved to a declared method whose first
  parameter is not a reference (`borrow_checker_pass.py` 2492-2497). For an indirect call or a call through a trait it
  reads the receiver (486-512, 2498-2503).
- Step 2 proves `FnOnce0` for `Callback0`, whose `call` borrows (`core.drift` 476-478), and for function values, which
  are Copy. In those instances nothing would consume `f`, and `f.call() + f.call()` under only `F is FnOnce0<Int>`
  would compile.
- Observed, the same gap today with a user trait: `bound_uninstantiated` compiles; `trait_by_value_self` is rejected
  only because its instance is a struct whose method takes `self` by value.
- The instance cannot make the decision itself. There the resolver recovers "this receiver is the type parameter" by
  comparing types (2786-2832), so it cannot tell `f: F` from another value that happens to have the same type.

**The rule (Proposed).**

- In the template check the receiver's type is a type variable, and the call resolves in the bound-dispatch branch
  (`call_resolver.py` 2778-3091), which has found the trait and its method declaration. If the trait is one of
  `FnOnceN` / `FnOnceThrowN`, the call is a *consuming bound call*.
- The resolver records that on the call node, in a new field `HMethodCall.consumes_receiver` (its values are below).
  The node already carries two marks that the resolver writes (`mutates_receiver`, `borrows_receiver`:
  `stage1/hir_nodes.py` 448-454, set at `call_resolver.py` 2484-2485). The borrow checker reads the record, moves the
  receiver place and holds it until the call returns (section 4). Lowering does not need it for a place: the call is
  lowered as today and the value stays where it is (section 4, "The consuming call"). Which receivers are eligible is
  the table of section 4 ("What the receiver may be").
- The Copy-ness of the type does not matter here. The borrow checker uses `_force_move_place_use`, the function behind
  an explicit `move`, which invalidates its source also when the type is Copy (1112-1136). That is what makes the
  function-value instance reject a second call. The first implementation consumes also when the function requires
  `F is core.Copy` as well: stricter than Rust, never unsound, and no existing code uses these traits, so it can be
  relaxed later without breaking anything.
- In an instance the mark makes the call an ordinary move of `f` for the borrow checker: `use after move of 'f'` at a
  second call for a repeatable callback, for a function value and for a call-once callback alike. Nothing lives in
  checker locals (Checker/Lowering Rule 1).
- Scope: the compiler-provided call-once traits only. A user trait with a by-value method keeps today's behaviour,
  checked per instance. Inferred to be sound, because a user type satisfies such a trait only through an `implement`
  whose method has the trait's signature; the implementer confirms that an `implement` cannot give a by-reference
  method for a by-value trait method, or else extends the rule to every by-value trait method.

**The record names its origin** (Proposed). A call is consuming for one of two reasons, and the two records live
differently.

| Value of `consumes_receiver` | Written by | Lifetime |
|---|---|---|
| `"bound"`: the call goes through an `FnOnceN` bound | the template check, in the bound-dispatch branch, and nowhere else | the body's: it must survive every copy of the body, in one build and through a package, because an instance cannot derive it |
| `"type"`: the receiver's type is `CallbackOnceN` or `CallbackOnceThrowN` | every check that resolves the call, template or instance, from the receiver's type | one check: derived again each time, as the other two marks are |
| `None` | the default | |

- The two are disjoint in a template: a `"bound"` receiver has a type variable as its type, a `"type"` receiver has an
  interface type, also when its arguments are type variables (`cb: core.CallbackOnce0<T>`).
- A check never clears and never overwrites `"bound"`. In an instance, a `"bound"` call whose receiver now has a
  call-once type stays `"bound"`.
- The borrow checker and lowering ask one question, "is it set". Only the transport and the count check below
  distinguish the values. A *marked call*, here and in section 4, is a call whose field is set, with either value.
- Example: `fn both<F>(f: F, cb: core.CallbackOnce0<Int>) nothrow -> Int require F is core.FnOnce0<Int> { return
  f.call() + cb.call(); }` has one `"bound"` call and one `"type"` call. Both are consuming; one is a bound call.

**The record must travel with the body** (Confirmed for what exists; the path is Proposed). An instance resolves
`f.call()` by the concrete type, so a `"bound"` record that is lost on the way is an accepted second call.

- *Normalization rebuilds every method call* (Confirmed; the third revision inferred the opposite, and that was
  wrong). `normalize_hir` runs two rewriters (`stage1/normalize.py` 338-339). Each builds a fresh `HMethodCall` from
  the old node's receiver, name, arguments, keyword arguments, type arguments, `origin` and `loc`:
  `stage1/borrow_materialize.py` 352-362 (it also copies `callsite_id`, 361) and `stage1/place_canonicalize.py`
  215-223. Neither copies a resolver mark. That is harmless for the two existing marks, which are derived again. It
  drops a `"bound"` record.
- Normalization is on every path that a generic body takes: an imported template is normalized when it is loaded
  (`driftc.py` 11840), and every instance is `normalize_hir(template_hir)` (5221).
- So both rewriters must copy `consumes_receiver` when they rebuild a call. These are the only two places in
  `lang/driftc` that rebuild an existing method call. Confirmed by reading every construction of `H.HMethodCall`: the
  others build new calls (borrow coercions and `const_share` wraps in `type_checker.py` and `const_share_synth.py`,
  the wrapper template at `driftc.py` 4527, map literals at `hir_to_mir.py` 4712, the parser's lowering in
  `stage1/ast_to_hir.py`).
- How to copy: one explicit line per rewriter. Rebuilding with `dataclasses.replace` would also carry the field, but
  it would start copying `callsite_id` in `place_canonicalize.py`, which drops it today; that is not a neutral
  change, and it is the implementer's choice.
- *In one build.* The template check writes the records onto the template's block (`driftc.py` 4677-4683). Each
  instance is a normalized copy of that block (5221), so with the two rewriters fixed the records arrive. A `"type"`
  record that the copy brings along is derived again by the instance check and is never counted.
- *Through a package.* A package stores each body as it was **before** the type check: `_pre_typecheck_hirs` is a deep
  copy taken at `driftc.py` 12748-12759 and is what 13508-13515 and 13756-13779 encode. The encoder also skips the
  resolver's marks on purpose (`packages/provisional_dmir_v0.py` 124-128: "the consumer type-checks the body again and
  sets its own"). The consumer puts imported bodies into the template map (11840, 4540-4541) and checks instances
  only, with concrete types (5221-5258). So a record written during the producer's template check does not reach the
  consumer by itself. Job 1 adds this path:
  1. After the producer's type check, the `"bound"` records of every generic function are copied onto its snapshot.
     The snapshot is a deep copy made after node ids were assigned (`assign_node_ids`, `stage1/node_ids.py` 106-120),
     so a call node in the snapshot has the node id of the checked one. The implementer confirms that the ids are
     assigned before the copy; if not, the copy is taken after assigning them.
  2. The encoder writes the field when it is `"bound"` and writes nothing for `"type"` and `None` (the field stays
     on the skip list of line 127 for those). The decoder reads it and defaults to `None`.
  3. The template's record carries the number of its `"bound"` calls, `consuming_bound_calls`. In one build the same
     number is kept with the checked function.
- **The count check counts bound calls, at a point where nothing else can be counted** (this replaces step 4 of the
  third revision, which compared bound calls on one side with all consuming calls on the other). For every instance:
  1. after `normalize_hir` and **before** the instance's type check, a walk over the instance body counts the call
     nodes whose field is `"bound"`. The walk reads the field and resolves nothing;
  2. the number must equal the template's `consuming_bound_calls`. If not, the compiler stops with an internal error
     that names the function, the package it came from, and both numbers (Rule 2: a lost record must never become an
     accepted second call);
  3. after the instance check the same walk runs again and must give the same number: the check has not cleared one.
  For `both` above the template's number is 1. The instance has one `"bound"` node, whatever the walk finds on
  `cb.call()`. With the record lost in a rewriter or in the payload, the walk finds 0 and the build stops.
- What the count check does not prove: that the record sits on the right node. A copied field cannot move; the unit
  tests of the two rewriters and the package round-trip test (section 8) cover the copying itself.
- This changes the package payload: one optional field on a call node and one number per generic function. The minor
  version covers it; under the pre-1.0 policy the old payload is not read. Whether the payload's own version number
  must change depends on how strict the decoder is about unknown fields; the implementer decides from the decoder.
- Alternative considered: the consumer runs the template check on every imported generic body before it instantiates
  it. No payload change, but every imported generic function is checked twice, and it needs the template check to
  work in the consumer on a body from another package. Not proposed.

**Observed with the prototype** (Appendix C), in two variants.

- *Second revision:* the receiver is rewritten to a move node in the template.
  `fn twice<F>(f: F) .. require F is core.FnOnce0<Int> { return f.call() * 10 + f.call(); }` is rejected with
  `use after move of 'f'` [E_USE_AFTER_MOVE] at the second call, instantiated with a function value
  (`fn_once_twice_fn_value`, 5:90) and with a repeatable `Callback0` (`fn_once_twice_callback`, 4:90). One call
  compiles and runs for both (`fn_once_single_call` cases 1 and 2); the callback case releases its environment only
  with the owner switch. The positive control, two calls under `F is core.Fn0<Int>`, compiles and runs for both (cases
  3 and 4). In the emitted IR both `once__inst__..` functions zero the moved parameter before the call; the
  `Fn0`-bounded `twice__inst__..` functions do not.
- *Third revision (`DRIFT_LOGICAL=1`):* the call is recorded, the borrow checker moves the receiver place, and lowering
  is untouched. The same two programs are rejected at the same position. `fn_once_single_call` gives the same exit
  codes, and the callback case releases its environment (`destroy K`) **without** the owner switch: the callback stays
  in the parameter and the parameter's scope releases it. The prototype keys the record by source position in a table,
  not by a node field, so it shows the rule and not the transport: it never passes the two rewriters, and it cannot
  tell a bound call from a call that is consuming by type. Neither the origin, nor the copy in the rewriters, nor the
  count check is prototyped.

**What the implementation must still establish.**

| Point | Status |
|---|---|
| The template is checked before any instance copies its body | Observed for a generic function in the program's own module; Inferred elsewhere |
| A generic function that comes from a package carries the record | The path above is Proposed and **not probed**. Regression: the negative of section 8 through `pkg_test_helpers._build_signed_stdlib`, and the count check |
| The count check, in one build and through a package, with a bound call and a call consumed by type in one body | Proposed |
| Both rewriters of `normalize_hir` copy the new field | Confirmed that they do not today; the copy is Proposed, pinned by a unit test per rewriter, and the count check stops every build in which a record was lost |
| The mark is a field of the call node, not a move node, so `HMove.is_implicit` and its `var` requirement (`type_checker.py` 10194-10199) are not involved | Confirmed |
| One diagnostic per source position | Observed: the prototype prints the error twice |
| Wrapper symbols for function values: in the prototype one function given to an `Fn0`-bounded and to an `FnOnce0`-bounded parameter produced `__nothrow_wrap_seven` twice (clang: `invalid redefinition`). On the source commit one function given to two `Fn0`-bounded functions is fine (`same_fn_value_two_generics`). The wrapper's name or its deduplication must cover the new trait family | Observed (prototype) |
| Lowering of the consumed receiver: nothing for a place; a temporary of interface type needs the owner of section 4 | Observed for a place: `fn_once_single_call` case 2, the third revision's variant |

The regressions this requires are in section 8.

`FnMutN` is not needed for this finding and is not proposed here. What an assignment to a capture means for a
repeatable closure is Open 8.

Not proposed: monomorphised closure types ("zero-cost" in §22.4). The spec promises more than the compiler does; this
is listed for the owner in section 7, not changed.

## 4. Question 3: erased callbacks

### Type and constructor (Proposed)

```drift
/// Boxed callable that can be called once. `call` consumes it.
pub interface CallbackOnce0<R> { fn call(self: Self) nothrow -> R; }
pub interface CallbackOnce1<A, R> { fn call(self: Self, a: A) nothrow -> R; }
// ... through CallbackOnce6; CallbackOnceThrow0..6 with a throwing `call`.

@intrinsic pub fn callback_once0<F, R>(f: F) nothrow -> CallbackOnce0<R> require F is FnOnce0<R>;
// ... through callback_once6; callback_once_throw0..6 with FnOnceThrowN.
```

- **One contract per meaning.** `CallbackN` stays the call-many callback, unchanged. `CallbackOnceN` is the call-once
  one. No flag on the existing type: a flag would be checked at run time, and the ruling asks for a compile error.
- **The call consumes.** `cb.call(..)` on a `CallbackOnceN` consumes `cb`. A second call, or any later use, is the
  existing error: `use after move of 'cb'` [E_USE_AFTER_MOVE], with one new note. The declaration says `self: Self`.
  `cb.call()` on a named callback needs no `move`: that is the spec's rule for a by-value receiver on an lvalue
  (§3.7: "copies if `Copy`, otherwise consumes the receiver"), not a new exception. What the compiler does is in "The
  consuming call" below: the callback is **not** moved out of its place.
- **Not through a reference.** `r.call()` with `r: &core.CallbackOnce0<Int>` is an error:
  `cannot call a call-once callback through a reference; 'call' consumes the callback` [E_CALLBACK_ONCE_BY_REF], at the
  receiver, with the help `take the callback by value, or use core.Callback0 for a callback that is called again`.
- **Conversion.** `core.callback_onceN(x)` accepts a lambda, a function, or a `CallbackN` value (it is `FnOnceN` by
  step 2 of section 3). The last is free at run time (see the representation). The implicit wrap that today turns a
  lambda or function given to a `CallbackN`-typed parameter, field, typed binding or return into `core.callbackN(..)`
  also covers a `CallbackOnceN`-typed slot, and there also accepts a `CallbackN` value. It inserts a real
  `core.callback_onceN(..)` node (Rule 1). There is no conversion from `CallbackOnceN` to `CallbackN`.
  Why the implicit conversion matters: 62 lines of in-tree `.drift` and 47 lines of Python test sources pass an
  explicit `core.callback0(..)` to a spawn API. With it, only those whose body moves a capture change (section 6).
- **A conversion is not a transfer.** A *named* `CallbackN` is not Copy, so it is given with `move`, like every named
  owner in an argument position (spec §1.3, §4.1): `core.callback_once0(move cb)`, `conc.spawn(move cb)`. The implicit
  wrap goes around the argument expression as written, `core.callback_onceN(move cb)`, so the move node is still there
  for the borrow checker. Nothing about the wrap may accept a bare name:
  - `conc.spawn(cb)` stays the error `cannot copy 'cb': type 'std.core.Callback0<Int>' is not Copy (use move cb)`;
  - a use of `cb` after `conc.spawn(move cb)` stays `use after move of 'cb'`.

  Both are Observed today (`named_callback_bare_argument`, `named_callback_moved_then_used`) and are regressions of
  Job 1 with a `CallbackOnce0` parameter. A temporary (`make_cb()`, a constructor call, a lambda) converts without
  `move`, as temporaries flow into by-value parameters everywhere (§1.3).
- **Compiler-provided.** `CallbackOnceN` cannot be implemented by a user type:
  `core.CallbackOnce0 is built by core.callback_once0(..) and cannot be implemented for a type`.
- **A user type that implements `core.Callback0`** (possible today) converts in two steps, and the first is today's
  erasure: `val j: core.Callback0<Int> = J(n = 5);` then `core.callback_once0(move j)` or `conc.spawn(move j)`.
  `core.callback_once0(J(n = 5))` is not accepted: the solver proves `FnOnceN` for function types and for the callback
  interfaces only (section 3, step 2), as it proves `FnN` today. `user_callback_impl` shows the erasure step.

### Representation (Proposed)

A `CallbackOnceN` value has the layout of every interface value, and its vtable segment is `[drop, call]`, the same as
`CallbackN`'s. The `call` slot keeps today's convention: it receives the environment pointer, runs the body in place,
and does not release the environment. A consuming call is that same call. Releasing stays with whoever owns the place
the callback is in. The C runtime works the same way for a spawned callback (`drift_run_callback`, `thread_runtime.c`
2135-2150: `call` slot, then `drop` slot).

The environment drop after a body that moved captures out is exact today for `move` captures. Confirmed: a moved-out
slot is emptied and its `__live<slot>` flag cleared (`_move_from_callback_capture_slot`, `hir_to_mir.py` 3923-3952);
`_emit_callback_drop_thunk` (`llvm_codegen.py` 7295) skips it. Observed: `consumed_receiver_env` cases 1, 5, 7, 9, 11.
Pinned in tree by `lang/tests/driver/test_cb_env_destructible_capture_flags.py`. A `share` capture has no such flag
today; that is the next but one subsection.

### The consuming call: the callback stays where it is

**The rule (Proposed).** A consuming call does two things in the checker and nothing new in lowering.

1. *Checker.* The resolver marks the call (`HMethodCall.consumes_receiver`, section 3) when the receiver's type is
   `CallbackOnceN` or `CallbackOnceThrowN`, or when the call goes through an `FnOnceN` bound. The borrow checker moves
   the receiver place through `_force_move_place_use`, and holds that place until the call returns, so that no
   argument can put another value into it ("The receiver's place is held", below). Every later use is
   `use after move`. If the place is a capture, the enclosing closure is call-once by the rule of section 2.
2. *Lowering.* The call is lowered as a call of `CallbackN.call` on that place is lowered today. The interface value
   is read from the local, the parameter or the environment slot; the `call` slot runs; the value stays in its place.
   The place is not zeroed, and a capture's `__live` flag is not cleared.

So a consumed callback keeps the owner it had before the call:

| Where the callback is | Who releases it, and when |
|---|---|
| a local or a parameter | the scope's ordinary cleanup, on every exit of the scope: fall-through, `return`, `break`, `continue`, a propagating error |
| a `move` or `share` capture of a boxed closure (`cb` in the spawn thunk) | the environment's drop thunk, when the enclosing callback is released. For a spawned thunk the runtime does that: after the call returns (`drift_run_callback`), instead of the call when the task never starts (`drift_drop_callback`), and at process exit when the task is still parked (`drift_vt_registry_cleanup_atexit`, `thread_runtime.c` 305-332) |
| a capture of an immediately invoked lambda | the lambda's own cleanup at its return, as for every owned capture of an immediate lambda today (`hir_to_mir.py` 6126-6133) |
| a temporary: `make_once().call()` | a compiler-made local of the enclosing block ("A temporary receiver" below) |

- **Exactly once.** The call never empties the storage, so the storage's one owner releases the value once, and
  nothing else holds it.
- **Why "moved for the checker, still in place" is sound.** Three things can happen to the place, and the checker
  allows exactly two of them.
  - *It is left alone.* Its owner finds a live value and releases it. Observed: `fn_once_single_call` case 2 with the
    third revision's variant: `destroy K` once, by the parameter's scope. `consumed_receiver_env` cases 5 and 7 are
    the same shape with `Callback0` on the source commit.
  - *It is assigned after the call has returned* (`cb = other`). The assignment must release the old value first and
    then store. The old value is a consumed callback: a partly emptied environment whose drop thunk skips the emptied
    slots, which is what every spawned closure that moves a capture is today after its run. **This release does not
    happen today**: an assignment to a variable of interface type never releases the old value (X8; Observed:
    `assign_live_callback`, and `fn_once_reassign_after_call` with the prototype, where `Old` is never destroyed). The
    third revision inferred that it does; that was wrong. Job 0c fixes it for a local and a parameter, Job 0b part 1
    for an owned capture.
  - *It is assigned while the call is still being prepared*, by one of the call's own arguments. That must be
    rejected, or the callback is replaced, and with the two fixes just named released, before it is called. The third
    revision did not see this case. It is the next subsection.
- **`(move cb).call()` on a root place means the same and is lowered the same** (Proposed, not prototyped). When the
  receiver of a marked call is `move x` with `x` a local, a parameter or an owned capture, lowering reads the place and
  does not empty it. Without this the spelling would decide whether a parked task keeps its callback reachable
  (`parked_at_exit` case 3). The mark is in the HIR, so lowering reads no checker state (Rule 1). This applies to
  marked calls only; an explicit `move` anywhere else keeps its meaning. The place is held for this spelling as well.
- **Rule 1.** The decision is a node-level mark. Deleting the checker and lowering the marked HIR gives the same
  program: lowering of a place receiver does not depend on the mark at all, and the `move x` receiver reads it from
  the node.
- **Release point.** A consumed callback is released later than in Rust, where the closure is dropped inside the
  call: here it lives until its place's owner releases it. For the spawn thunk the order is today's: the result is
  published, then the runtime drops the thunk and with it the callback (Open 6).

### The receiver's place is held until the call returns

**The hazard** (the third review's finding; Confirmed in the code, Observed for today's borrowing call).

- Lowering reads the interface value out of the receiver's place first, then evaluates the arguments, then dispatches
  on the value it read (`_lower_iface_call`, `hir_to_mir.py` 10963-10967 and 10995-11035).
- In the borrow checker a moved root becomes valid again when it is assigned (`borrow_checker_pass.py` 2938-2949).
  Nothing stops an argument from doing that: the receiver's loan of an ordinary call is deferred until after the
  arguments (`deferred_recv`, 2500-2555), the existing hold covers only an indexed receiver (2505-2509), and a plain
  owned receiver carries no loan (1465-1473, 1521-1538).
- So `cb.call(match flag { true => { cb = make_once1(); 1 }, false => { 2 } })` would be accepted with
  `cb: core.CallbackOnce1<Int, Int>`, as a local, a parameter or an owned mutable capture. The argument stores a new
  callback into `cb`, and the call then runs the old value that lowering saved. Once an assignment releases the old
  occupant, as Jobs 0b and 0c require, the original environment is freed (its drop thunk, `llvm_codegen.py`
  7322-7359) before its first call.
- Observed on the source commit with `Callback1`, whose `call` borrows: `argument_reassigns_receiver` case 1 compiles
  and runs the old body after the argument has stored the new callback. Nothing is read after its release today only
  because of two other defects: the assignment to a local releases nothing (X8), and the assignment to an owned
  capture is lost (X3). `argument_reassigns_moved_receiver` shows the same for `(move cb).call(..)`.
- Observed with the third revision's prototype: `fn_once_argument_reassigns`, its `(move f)` form and its capture form
  all compile (section 1).

**The rule (Proposed).** From the evaluation of the receiver of a marked call until the call has returned or has been
abandoned, the receiver's root place is *held*: nothing may assign it, move a value into it, or borrow it mutably. It
is also moved, so nothing may read it. The order in the borrow checker, for a receiver written `x.call(..)` or
`(move x).call(..)` with `x` a local, a parameter or an owned capture:

1. The receiver place is visited as a read. It must be valid: a moved place is `use after move`.
2. `_force_move_place_use(root)`: the root is `MOVED`.
3. The hold: a temporary shared loan on the root, taken with the existing `_hold_place` (1534-1538). That helper
   exists for "a place whose address is taken before the operands after it are evaluated", which is this situation.
   It comes after the move and not before it, because a move of a held place is itself rejected (1131-1134).
4. The arguments, positional and keyword, are visited left to right. Inside them:
   - a use of `x` is `use after move` (the state);
   - `x = v` and a compound assignment are rejected by `_reject_write_while_borrowed` (1378-1393);
   - `&mut x`, and with it `mem.replace(x, ..)` and `mem.swap`, conflict with the shared loan;
   - a closure in an argument that captures `x`, in any mode, is a use or a borrow of `x` and is rejected the same
     way.
5. The call is dispatched. The callee cannot reach the place: a local or a parameter belongs to the caller's frame,
   and an owned capture belongs to an environment whose closure is itself consumed and held by its own caller.
6. The hold ends when the call expression is left. It is a temporary loan, and the visit of a method call ends by
   removing the temporary loans that the call made (2556-2557).

After the statement the place is moved and not borrowed: it can be assigned, and then called again.

- **Both spellings, every kind of place.** The receiver `(move x)` of a marked call is handled as `x`: steps 1 to 6 on
  the root, and the move node is not visited a second time. An owned capture is a root place for the borrow checker
  like a local, so the same six steps apply. A temporary receiver has no name, so nothing can assign it.
- **Lowering is unchanged by the hold.** It keeps reading the interface value before the arguments. The hold is what
  makes that read safe: the place cannot change between the read and the dispatch, so the value that lowering saved
  is the value that is still in the place and that the place's owner will release.
- **Exceptional exits: storage.** Nothing has to be undone. The callback has not left its place, so however the
  argument list or the callee is left (a thrown error, or `return`, `break`, `continue` inside an argument), the
  place's owner releases the callback once, called or not. The call registers no cleanup of its own, as today.
  Observed: `fn_once_argument_throws` case 3, `destroy Old` once and the body never runs.
- **Exceptional exits: checker state.** On every edge out of the call the root is moved; Job 0a carries that into a
  handler. The hold must not go with it: in a handler the place may be assigned, which releases the uncalled callback
  and stores the new one. Confirmed: `_add_throw_exits` hands the handlers the loans of the throwing point
  (3012-3014), so the implementation must leave the temporary loans of an abandoned call out of that set. Observed
  with the prototype: `fn_once_argument_throws` case 1 compiles, so the hold was not in the handler's state there;
  the implementer pins this with the regression of section 8 and does not rely on the prototype's result, which was
  not traced to a line of the checker.
- **The diagnostic.** The prototype reports the existing error, `cannot write to 'f' while it is borrowed`, with the
  note `borrow created here` at the statement that contains the call. Proposed for the implementation: the same
  error, and a note at the receiver that says what holds it: `note: 'f' is the receiver of this call; it cannot be
  replaced until the call returns`.
- **Observed with the prototype** (`DRIFT_HOLD=1`; section 1): the three argument-assignment programs are rejected,
  for a parameter, for `(move f).call(..)` and for an owned capture; the assignment after the call's return still
  compiles and runs both callbacks; the throwing-argument cases compile and run.
- **Alternative considered: lowering reads the receiver after the arguments.** Then the call would run the *new*
  callback, while the checker has recorded the place as consumed by the call and as valid again by the assignment: one
  call, and a place that is both consumed and usable. Not proposed for a consuming call. For today's borrowing call it
  is a sound alternative to the hold, and the choice there is the owner's (Open 10).

**Today's borrowing call has the same hole** (X9; existing, not caused by this design). `CallbackN.call` borrows its
receiver, lowering reads the value before the arguments in the same function, and the borrow checker defers the
receiver's loan. The program is accepted today (section 1). It becomes a read of released memory as soon as an
assignment releases the old callback, which Job 0c (a local, X8) and Job 0b (a capture, X3) both do. So the receiver
of every call on an interface value is held the same way, and that hold lands before either of those releases: it is
the first part of Job 0c (section 8). A consuming call then adds only the move in front of the hold.

**Why the callback is not moved into an owner of its own** (the second revision proposed that).

- The second revision rewrote the receiver to a move and stored the value in a compiler-made local of the calling
  scope. In the stdlib thunk that local is on the task's stack.
- Confirmed: process exit drops the callback that the runtime registered for an unfinished task and frees the task's
  stack without unwinding it (`thread_runtime.c` 305-332). The runtime's own comment describes the hazard for owners
  moved onto such a stack (1298-1311).
- The moved callback would be lost, and with it every capture of the user's closure, also those the closure only
  reads. Today's thunk keeps the callback in its environment, and the stdlib keeps the result state there for the same
  reason (`concurrent.drift` 1676-1682).
- Observed: in `parked_at_exit` case 3 the destructor of the live capture never runs, on the source commit and with
  the second revision's prototype; in cases 1 and 2, the in-place call, it runs once during process exit.

**What a parked task can still lose** (Confirmed; existing behaviour, unchanged). Process exit does not unwind a
parked task. Whatever the running body has itself moved onto its stack is not released: a capture that the closure
moved out (`producer(move qp, total)`), a by-value argument, a temporary receiver. That holds for every spawned
closure today, repeatable or not. A callback consumed in place is not among these values.

**A temporary receiver** (Proposed). `make_once().call()` has no place. `CallbackOnceN.call` takes `self` by value, so
a temporary receiver is legal (§3.7), and it needs an owner.

1. `_lower_iface_call` (`hir_to_mir.py` 10956-11036) evaluates the receiver first, as today. A receiver that is a
   function result or a constructor call goes through `_materialize_owned_temp` (1128-1186). That helper allocates a
   local, records its type, calls `_register_drop_local`, which adds it to the drop set of the innermost lexical scope
   (1118-1126), and stores the value. It exists for this ("a materialized owned value that must participate in scope
   cleanup"), is already used for the temporaries of `&rvalue` and of chained `Arc` receivers (11236-11262), and
   `lang/tests/driver/test_owned_temp_materialization_audit.py` rejects hand-rolled variants.
2. The local's name must use a prefix that the function-level classification admits:
   `classify_destructible_locals` (`destructible_authority.py` 219-226) admits `__borrow_tmp` and `__match_binder_`;
   `string_ownership_analysis.py` 996 and `drop_flags.py` 120 have matching lists. Reuse `__borrow_tmp`, as the
   prototype does, or add a prefix in all three places.
3. The arguments are evaluated next, left to right, with the local live. If one throws, the error edge leaves the
   scope and the scope's cleanup releases the callback without it having run.
4. `CallIface` reads the local. Whether the call returns or throws, the local stays owned by the scope and is released
   at the exit of the innermost enclosing block.
5. In a loop body that is the end of each iteration (Inferred from the scope mechanism; regression in section 8).

Observed with the prototype (`DRIFT_RECV_OWNER=1`, about ten lines in `_lower_iface_call`), on the same shape with
`Callback0`: `consumed_receiver_env` case 3 (`make_cb(1).call()`), case 8 (the callback throws) and case 10 (a later
argument throws): `D` and `K` each destroyed once, exit codes unchanged. The prototype treats every non-place
receiver of interface type as owned, also `move x`; the implementation takes the in-place path for `move x` on a root
place and must leave a reference to an interface (`&I`, lowered as a pointer) on today's path.

**A `share` capture that the body moves out needs a live flag** (Proposed; Observed with the prototype).

- Confirmed: the environment gets a `__live<slot>` field only for a capture of kind `MOVE` whose type can run a user
  destructor (`hir_to_mir.py` 5915-5924). The second owner made by `share` keeps kind `SHARE` (5760-5774, 5860-5871).
  Clearing a flag that does not exist does nothing (`_clear_capture_live_flag`, 3891-3921), and both branches of the
  drop thunk drop a field without a flag unconditionally (`llvm_codegen.py` 7330-7346).
- So fixing X1 by letting `_move_from_callback_capture_slot` accept `SHARE` is not enough. Observed:
  `share_capture_user_destructor` case 1 with only that change runs the destructor on the emptied slot (`ZEROED`).
- Rule: a flag is created for every capture that the environment owns, `MOVE` and `SHARE`, under the same type
  condition. Observed with the prototype (one more condition at 5916): in all four cases, moved, not moved on the path
  taken, never called, and only read, the original and the second owner are each destroyed once.
- This is inside the environment, not at the runtime boundary (section 5).

**Limits of this evidence.**

- It counts destructors, or reads an exit code set by one. No memcheck or ASAN run was made (workers do not run those
  lanes); section 8 lists them.
- The recorded variant and the hold were run for the bound call only. `CallbackOnceN` does not exist yet, so the same
  rule on that type, and the in-place lowering of `(move cb).call()`, are not prototyped.
- The hold was run for an assignment in an argument. `&mut x`, `mem.replace` and a capturing closure in an argument
  were not run; they are regressions of section 8.
- Not probed for the temporary's owner: a method inherited from a parent interface (the `IfaceUpcast` path of
  `_lower_iface_call`), a call in a loop, an interface value stored inline (small environment) versus boxed, and
  `break`/`continue` exits.

### What the receiver may be (Proposed)

| Receiver of a consuming call | Action |
|---|---|
| A local, a parameter, or a capture the environment owns (`move`, `share`): a root place, written `x.call()` or `(move x).call()` | The call is marked; the borrow checker moves `x` and holds it until the call returns; lowering calls in place. For a capture, the enclosing closure becomes call-once by the rule of section 2 |
| A temporary: a function result, a constructor call | The call is marked; lowering uses the temporary's owner above |
| A capture by `&` or `&mut` | The existing `E_MOVE_OF_BORROWED_CAPTURE` |
| A projection: `h.cb.call()`, `xs[i].call()` | Error. There are no partial moves, so the checker cannot mark one field of a value consumed: `cannot call 'h.cb': a call-once callback must be moved out of its field before it is called` [E_CALLBACK_ONCE_PROJECTED], help: `hold it as Optional<core.CallbackOnce0<R>> and take it with mem.replace(h.cb, Optional::None), or pass the callback by value` |
| A reference: `r.call()` with `r: &core.CallbackOnce0<R>` | `E_CALLBACK_ONCE_BY_REF` (above) |

Two limits:

- **The general by-value receiver is a different thing.** A method with `self: T` on a struct really takes the value:
  it is moved into the callee, and a Copy receiver is copied, not moved (`_consume_place_value`,
  `borrow_checker_pass.py` 1094-1107; Observed: `implicit_consumes` case 5, `throw_capture` case 2). That is defect X2
  and Job 0b. A consuming call of a callback moves nothing in storage, and it is marked whatever the Copy-ness, which
  the bound call needs for function values (section 3). `CallbackOnceN` itself is never Copy.
- **It inherits whatever the borrow checker does with a move.** Today a move made inside `try` is forgotten on the
  edge into the handler, so the handler could call the callback again. That gap is closed first (section 8, Job 0a).

The diagnostic at a second call is the existing one with one note:

```text
main.drift:9:30: error: use after move of 'cb' [E_USE_AFTER_MOVE]
main.drift:9:12: note: 'cb' is a call-once callback (core.CallbackOnce0<Int>); this call consumed it
```

### Other implementation points (Proposed)

1. **Interface methods by value.** Interface methods must take `self` by reference (`type_checker.py` 1702-1707). Keep
   that rule for user interfaces; exempt the compiler-provided call-once family. General by-value `self` on interfaces
   is not proposed: a user implementation would need its value moved out of the box, which is a new drop contract and
   an ABI change.
2. **Constructor.** `core.callback_onceN(lambda | fn)` lowers like `core.callbackN` (`ConstructIface`, `hir_to_mir.py`
   5150-5190) with the call-once interface type. For a `CallbackN` argument, which is `move cb` or a temporary, the
   value is moved and re-typed; the bits are the same because both segments are `[drop, call]` and both `call` slots
   have the same convention (Inferred from `doc/design/drift-lang-abi.md` §4.2; the implementation pins it with a
   compile-and-run and a memcheck test).
3. **Tables.** The names live in one table (`_CALLBACK_ROWS`); every site that enumerates callback names derives from
   it or must be brought to: `call_contract.py` 221-234, `stage1/call_info.py` 43-56 (`IntrinsicKind`),
   `hir_to_mir.py` 50-63, `type_checker.py` 4831-4856, `traits/solver.py` 363-380, `traits/enforce.py` 488,
   `stage1/non_retaining_analysis.py` 62-74, and two hard-coded lists of arities 0-2: `type_checker.py` 3321 and
   `borrow_checker_pass.py` 67-71. `type_checker.py` 3602 and 3654 test `name.startswith("Callback")`; that prefix
   also matches `CallbackOnceN`, so both sites must be decided on purpose, not by accident. The table's key gets the
   once/many choice as a third value, and every lookup takes it (section 3, "The resolver's tables").

### How `core.callbackN` rejects a call-once closure (Proposed)

```text
main.drift:24:94: error: this closure moves 'qp' out of its environment, so it can run only once; core.callback0 builds a callback that can be called again [E_CLOSURE_CALL_ONCE]
main.drift:24:24: note: boxed as a call-many callback here
help: if it runs at most once, build it with core.callback_once0(..) and give it to a core.CallbackOnce0<Int>; otherwise keep 'qp' in the closure: use it by reference, or make a new owner inside each call (qp.clone()) and move that
```

- **Code:** `E_CLOSURE_CALL_ONCE`, phase `borrowcheck`.
- **Primary span:** the first move out of an owned capture: the `move qp` expression, the scrutinee of the by-value
  `match`, the receiver of a by-value method, the operand of `throw` or of a consume intrinsic, or the capture item of
  the nested lambda.
- **Note span:** the `core.callbackN(..)` call. For an implicit wrap it is the lambda, and the text names the slot:
  `passed here to a parameter of type core.Callback0<Int>`, `stored here as core.Callback0<Int>`, or
  `passed here to a parameter bounded by core.Fn0<Int>`.
- **Suggested fix:** as shown. For a Copy-typed `move` capture the help says `capture it with copy k`.
- **What the help must not say.** The first version suggested to "capture a share and move that". That does not make
  the closure repeatable: `captures(share x)` creates one second owner when the closure is built (spec §22.2.4,
  lines 4632-4635), and moving it out in the body consumes that one owner on the first call. A closure that is called
  again must leave its captures in place: borrow them, or build a fresh owner inside every call (for an `Arc`,
  `val mine = x.clone();` then `move mine`).
- Reported once per lambda, also in a generic function instantiated several times (00P's deduplication).

Observed with the prototype: the error line and code as above, at the move. Its notes had no location, because the
prototype did not carry the constructor's span; the implementation must, and tests assert both spans.

### Alternatives considered

| Alternative | Result |
|---|---|
| A flag on `CallbackN`, checked at run time | Rejected: the ruling asks for a compile error |
| Move the consumed callback into a compiler-made local of the calling scope, also when it is a place (the second revision of this design) | Rejected. Observed: a task parked at process exit loses the callback, because that local is on the task's stack (`parked_at_exit` case 3). Kept only for a temporary, which has no other owner |
| A struct in `std.core` that wraps `Callback0` and has `call(self: CallbackOnce0<R>)` | Works today without any compiler change for the call (Observed: `run_once` 11-12, `second_call_wrapper`), and it has a cleanup owner by construction, the method's `self` parameter (Observed: `consumed_receiver_env` case 12). That owner is on the caller's stack, so in a spawn thunk it has the parked-task problem of the row above. It is the fallback if the interface exemption proves invasive. Costs: the type is not an interface, so §22.5, the implicit wrap and `vt_spawn` need struct special cases; and the wrapper holds a `Callback0`, so it needs a non-public constructor that boxes a call-once closure without the check |
| By-value `self` for all interface methods | Larger: the vtable thunk must move the value out of the box and free the box without dropping it. New drop contract, ABI bump. Not needed here |
| A `call` slot that releases the environment itself, so that the callee is the cleanup owner | Rejected. The runtime calls the `call` slot and then the `drop` slot (`drift_run_callback`), so a spawned call-once callback would be released twice unless the runtime learned to tell the kinds apart: a drop-contract change at the boundary and an ABI bump. A `CallbackN` could no longer be re-typed without a wrapper. And the caller would still need an owner for the case where an argument throws before the call |
| Infer the type from the body (one constructor that yields `CallbackN` or `CallbackOnceN`) | Rejected: the body is classified during lowering, after types are fixed; it would be a checker decision that lowering cannot replay |

## 5. Question 4: runtime APIs

### APIs that run a callback once (Proposed signatures)

| API | Today | Proposed |
|---|---|---|
| `lang.thread.vt_spawn` (`stdlib/lang/thread.drift` 125) | `entry: core.Callback0<Void>` | `entry: core.CallbackOnce0<Void>` |
| `conc.spawn<T>` (`concurrent.drift` 1730) | `var cb: core.Callback0<T>` | `var cb: core.CallbackOnce0<T>` |
| `conc.spawn_cb<T>` (1769) | same | same change, or removed (section 6, "If `conc.spawn_cb` is removed"; Open 4) |
| `conc.spawn_on<T>` (1817), `conc.spawn_on_labeled<T>` (1875) | same | same change |
| `conc.spawn_blocking_on<T>` (1624), `conc.run_blocking_on<T>` (1644) | same | same change |
| `conc.spawn_future<T>` (1918), `conc.spawn_future_on<T>` (1927) | same | same change |

Inside the four functions that build the thunk (`spawn`, `spawn_cb`, `spawn_on`, `spawn_on_labeled`):

```drift
var thunk: core.CallbackOnce0<Void> = core.callback_once0(
	| | captures(move cb, move state_for_cb) => {
		_publish_or_drop(state_for_cb, cb.call());   // consumes `cb`: the thunk is call-once; `cb` stays in the thunk's environment and is released with it
		return;
	}
);
var h = thread.vt_spawn(move thunk, exec.handle);
```

`FutureGroup`, `Future`, executors (`exec_submit` takes a handle), `sleep`, `await_signal` and `block_on_io` take no
callback.

Run-once APIs that may be *widened* later, not required for this finding (they accept strictly more programs, so
nothing breaks):

| API | Today | Could become |
|---|---|---|
| `conc.scope<F>` (2393) | `F is core.Fn1<Scope, Void>`, calls `f` once | `core.FnOnce1<Scope, Void>` |
| `ffi.with_bytes`, `with_cstr`..`with_cstr4`, their `_throw` and `_unsafe` forms, `with_cstring_scope(_throw)` (`stdlib/std/ffi/ffi.drift` 69-432) | `F is core.FnN` / `FnThrowN`, call `body` once | `FnOnceN` / `FnOnceThrowN` |
| `text.with_view_bytes` (`stdlib/std/text.drift` 1629) | `F is core.Fn2`; boxes `body` in a `core.callback2` and gives it to `ffi.with_bytes` | `FnOnce2`, with a `callback_once2` inside |
| `text.with_view_bytes_throw` (1641) | `F is core.FnThrow2`; boxes `body` in a `core.callback_throw2` (`core.CallbackThrow2`) and gives it to `ffi.with_bytes_throw` | `FnOnceThrow2`, with a `callback_once_throw2` inside. The throwing family keeps its own traits and constructors throughout |
| registry droppers: `thread.runtime_registry_set`, `runtime_thread_registry_set`, `std.runtime` (`runtime.drift` 246, 298, 507, 538) | `core.Callback1<mem.Ptr<Byte>, Void>` built from a function | leave: no captures, no hazard |

### ABI and runtime boundary

| Boundary | Change |
|---|---|
| Interface value layout (`DriftIface`, ABI doc §4.1) | none |
| Vtable segment of a callback (`[drop, call]`) | none: `CallbackOnceN` has the same shape |
| `call` thunk convention (environment pointer in, body in place, environment not released) | none |
| `drift_thread_spawn(DriftIface *, exec)` and every other exported helper | none |
| Who drops a spawned callback | none: the runtime, exactly once: after the call, instead of it, or at process exit for a task that is still parked |
| Environment layout, `__live<slot>` flags, environment drop thunk | internal change in Job 0b: a `share` capture gets a flag (below). Not visible to the runtime |

- **A consuming call adds nothing at the boundary** (section 4). It is today's call of the `call` slot on a callback
  that stays in its place. The registered thunk keeps the sole drop responsibility for itself and for the callback in
  its environment, on every path the runtime has.
- **Environment drop after a consuming call.** The body empties what it moves and clears the slot's flag; the drop
  thunk drops the rest (Observed and pinned for `move` captures, section 4).
- **`cb_drop` of the thunk whose callback capture was consumed.** The slot of the inner callback is live on every
  path, because the consuming call does not empty it. The runtime drops the thunk once (Confirmed: `completed` is
  exchanged before the drop, 1268-1317), and the thunk's drop releases the inner callback, which releases its own
  environment.
  - after a run: Observed with `Callback0` on the source commit, `consumed_receiver_env` cases 5 and 7;
  - a callback that is a local value and is dropped without a call: Observed, `run_once` cases 2 and 9. Neither case
    submits a task, so they are controls for the environment's own drop and show nothing about the runtime;
  - a submitted task that never starts: **not run**. Confirmed by source only, `thread_runtime.c`; every site is
    guarded by `atomic_exchange(&vt->completed, 1)` and calls `drift_drop_callback` (2152-2161), which calls the `drop`
    slot and not the `call` slot:

    | Path | Where |
    |---|---|
    | cancelled before start, seen when a worker takes it from the queue | 1264-1269 |
    | cancelled before start, seen at the moment of starting | 1312-1317 |
    | shutdown drain by a worker: a submission that never started | 1280-1287 |
    | the queue walk when the executor is destroyed | 1983-1988 |
    | a cancel on a task that has no executor | 3539-3541 |
    | a failed submit: `spawn` calls `thread.vt_drop` (`concurrent.drift` 1741-1747), and `drift_thread_drop` drops the callback of a task that was never started and has no executor | 3503-3506 |

    Each path gets a regression with a `CallbackOnce0` whose environment holds a destructible capture (section 8);
  - parked at process exit: Observed, `parked_at_exit` cases 1 and 2: the live capture's destructor runs once and the
    process ends normally. That counts destructor runs; it does not show what happens to the memory. The path is
    `drift_vt_registry_cleanup_atexit` (305-332).
- **The flag of a `share` capture is internal.** The environment struct is built, read and dropped by code that the
  compiler emits for one lambda: the constructor, the `call` thunk and the drop thunk (`hir_to_mir.py` 5908-5925,
  `llvm_codegen.py` 7322-7346). The runtime sees an opaque pointer and the two slots; neither the runtime nor
  `doc/design/drift-lang-abi.md` names the flags. The field does appear in the struct types and MIR that a package
  stores for instantiated lambdas (its name is the contract between lowering and codegen, 5908-5912). That is a
  package-content change, covered by the minor version; it is not a change of `DRIFT_RT_ABI_VERSION`.
- **The alternative that would change the boundary** is a `call` slot that releases the environment itself. The
  runtime would then release a spawned call-once callback twice unless it learned to tell the two kinds apart: a
  change of the drop contract and an ABI bump. It is rejected in section 4.
- **`DRIFT_RT_ABI_VERSION` stays 23** (Proposed; re-assessed against the contract above). No signature, layout,
  calling convention or drop contract at the compiler/runtime boundary changes; AGENTS.md says not to bump then. What
  changes is the stdlib's declared type of `vt_spawn`'s first parameter, which is a compiler/stdlib contract and is
  covered by the minor version bump. The implementer re-checks this ruling against the final diff.

## 6. Question 5: migration

One contract, no alias: `core.callbackN` stops accepting call-once closures in the same change that adds
`core.callback_onceN`.

### How the lists were made

- **First scan (Observed).** The prototype, in report-only mode, compiled 27 programs under `examples/` and `tools/`
  (all of them), and the 42 e2e cases, out of 199 that contain a lambda or a callback, in which a text filter found a
  `move name` or `match name {` inside a lambda body. 68 of 69 compiled; the other
  (`lambda_body_use_after_move_rejected`) expects an error. Every row below marked "scan" is a body the classifier
  reported inside a boxed callback.
- **First scan, Python tests.** Drift sources inside `lang/**/*.py` and `tools/**/*.py` were extracted (545 strings with
  a lambda), filtered the same way (79 strings in 24 files), and the 19 complete programs among the boxed candidates
  were compiled with the prototype (15 compiled, 13 reported). The fragments were read by hand; those rows are marked
  "read".
- **What that filter cannot see** (section 2, "Consumes without the word `move`"). The first version of this design
  assumed that an owned capture cannot be consumed without `move` or `match`. That is wrong: `throw x`, an intrinsic
  operand, a by-value receiver and a nested closure that captures implicitly consume without either word. The next
  three items cover them.
- **Second scan, the forms with a textual mark (Observed).** A second body-level filter looked for a bare name as the
  operand of `throw`, a bare name as the last argument of `drop_value`, `replace`, `write`, `maybe_write` or
  `ptr_write`, and any lambda inside a lambda body. It found 14 `.drift` programs and 53 Python strings, 11 of them
  complete programs. All 25 were compiled with the prototype in report-only mode.
  - `.drift`: all 14 compiled. Three reports. Two are closures of the first scan's list
    (`callback_move_capture_nested_callback`, `try_expr_immediate_lambda_capture`). The third is
    `conditional_move_drop_at_scope_end_controls/main.drift:51`, an immediately invoked lambda that moves its `share`
    capture: valid, it runs once.
  - Python: 8 of 11 compiled. One report, `test_callback_arg_nonretaining_param.py` (line 248), already in the list.
    Two of the other three are programs that are expected to be rejected, and one needs a second module; that one and
    the 42 fragments were read. None consumes a capture of an enclosing boxed closure: their nested lambdas capture
    locals and parameters of the enclosing body, their `throw` operands are constructor calls, or the outer lambda is
    immediately invoked.
- **By-value receivers have no textual mark.** In a boxed body such a receiver crashes the compiler today (X2,
  Observed for an explicit `move` capture; Inferred for an implicit one, which is the same capture kind). A program
  that compiles on the source commit therefore cannot contain one, and the in-tree corpus compiles.
- **Unfiltered sample (Observed).** To test the filters, the first 56 e2e cases in alphabetical order that contain a
  lambda (`arc_get_in_move_capture_lambda` to `concurrent_executor_build`) were compiled with the prototype without
  any text filter. 48 compiled; the other 8 are cases that expect a compile error. The classifier reported six
  programs, exactly the six of the first scan's list that fall in that range. No report outside the filters.
- **Not covered.** The other e2e cases that contain a lambda, about 140, were filtered by text and not all compiled.
  Python fragments that are not complete programs were read, not compiled. Lambdas in generic functions that nobody
  instantiates are not checked at all (00P Open 2). The owner's full suite with the implementation is the complete
  check; every site is one `E_CLOSURE_CALL_ONCE` with file and line.

### Stdlib

| Site | Change |
|---|---|
| `stdlib/std/core/core.drift` | add `FnOnceN`, `FnOnceThrowN`, `CallbackOnceN`, `CallbackOnceThrowN`, `callback_onceN`, `callback_once_throwN`, and the exports |
| `stdlib/lang/thread.drift:125` | `vt_spawn(entry: core.CallbackOnce0<Void>, ..)` |
| `stdlib/std/concurrent/concurrent.drift` 1624, 1644, 1730, 1769, 1817, 1875, 1918, 1927 | parameter type `core.CallbackOnce0<T>` (1769 is `spawn_cb`: the same change, or removed, see below) |
| same file, 1734, 1773, 1820, 1878 | the thunk: `core.CallbackOnce0<Void> = core.callback_once0(..)`; its body keeps `cb.call()` |
| same file, doc comments; `stdlib/std/containers/array.drift:216` (doc example, a bare lambda) | text only where it names `Callback0` |

No stdlib closure is call-once in a call-many slot today (Observed: the scan compiles the stdlib with every program;
`text.with_view_bytes` borrows `body`).

### In-tree `.drift` programs (scan)

**No source change**: a bare lambda passed to a spawn API. The implicit wrap becomes `core.callback_once0`.

| Lambda at | API |
|---|---|
| `examples/tcp_client_server/server.drift:18`, `:30` | `conc.spawn_cb` |
| `lang/tests/codegen/e2e/arc_struct_field_get_drop_leak/main.drift:40`, `:64`, `:82` | `conc.spawn_cb` |
| `lang/tests/codegen/e2e/concurrent_spawn_sequential_batches/main.drift:42` | `conc.spawn` |
| `lang/tests/codegen/e2e/perf_vt_loopback_baseline/main.drift:46` | `conc.spawn` |
| `lang/tests/codegen/e2e/rest_health_spawn_cb_iface/main.drift:12` | `conc.spawn_cb` |
| `lang/tests/codegen/e2e/std_net_tcp_stress_connections/main.drift:90` | `conc.spawn` |
| `lang/tests/codegen/e2e/std_net_tcp_stress_connections_with_try/main.drift:111` | `conc.spawn` |
| `lang/tests/codegen/e2e/try_expr_immediate_lambda_capture/main.drift:18` | `conc.spawn` |

**Fix A**: `conc.spawn_cb(core.callback0(<lambda>))` becomes `conc.spawn_cb(core.callback_once0(<lambda>))`, or the
wrapper is dropped: `conc.spawn_cb(<lambda>)`.

| Lambda at |
|---|
| `examples/sync_mpsc_queue/main.drift:24` |
| `lang/tests/codegen/e2e/lockfree_epoch_reclaim_multithread_stress/main.drift:29` |
| `lang/tests/codegen/e2e/lockfree_mpsc_queue_contention/main.drift:34` |
| `lang/tests/codegen/e2e/lockfree_mpsc_queue_contention_order_integrity/main.drift:46` |
| `lang/tests/codegen/e2e/lockfree_mpsc_queue_tiny_capacity_pressure/main.drift:45` |
| `lang/tests/codegen/e2e/std_sync_atomic_compare_exchange_observed_failure_snapshot/main.drift:28` |
| `lang/tests/codegen/e2e/std_sync_atomic_compare_exchange_observed_retry_contention/main.drift:36` |
| `lang/tests/codegen/e2e/std_sync_atomic_fence_message_passing_release_acquire/main.drift:24` |
| `lang/tests/codegen/e2e/std_sync_atomic_fence_message_passing_stress/main.drift:24` |

**Fix B**: the callback is stored first. The constructor and the declared type both change:
`val cb: core.CallbackOnce0<Int> = core.callback_once0(..)`; it is called once.

| Lambda at | Note |
|---|---|
| `lang/tests/codegen/e2e/concurrent_channel_parked_recv_closed_by_last_sender_drop/main.drift:19` | `prod_cb`, then `conc.spawn(move prod_cb)` |
| `lang/tests/codegen/e2e/callback_move_capture_nested_callback/main.drift:14` | `outer` moves `sm2` into `inner`; called once already |
| `lang/tests/codegen/e2e/owned_field_read_destroyed_once/main.drift:64` | `cb2` (`var own = move g`); called once already |

**Fix C**: three e2e cases *pin the defect*: they call a callback twice after its body moved its capture and assert
what the second call sees. They cannot pass under the ruling. Proposed: each becomes a rejected-program case that
expects `E_CLOSURE_CALL_ONCE`, and its first-call assertion moves to a `callback_once0` positive. Changing an existing
test needs the owner's confirmation (AGENTS.md).

| Case | Asserts today |
|---|---|
| `lang/tests/codegen/e2e/callback_move_capture_second_call_moved_path/main.drift:17` | first call 2, second call 1 (the emptied `Stream` takes the throwing path) |
| `lang/tests/codegen/e2e/callback_move_capture_struct_string_drop/main.drift:12` | first call 9, second call 0 |
| `lang/tests/codegen/e2e/callback_move_capture_try_early_return/main.drift:17` | both calls 7 (the move is on the path not taken) |

### Drift sources inside Python tests

| File (under `lang/tests/`) | Source string starts at line | How found | Fix |
|---|---|---|---|
| `driver/test_ssa_load_before_store_regression.py` | 31, 73 | scan | none (bare lambda to `spawn_cb`) |
| `driver/test_hidden_lambda_local_types.py` | 12 | scan | none |
| `driver/test_match_consume_and_arm_call_gate.py` | 185 | scan (by-value `match r`) | none |
| `driver/test_vt_capture_implicit_move_atexit_uaf.py` | 78 | scan | none (`conc.spawn`) |
| `driver/test_cb_env_destructible_capture_flags.py` | 40, 189 | scan, read | none |
| `memcheck/test_spawn_cb_move_capture_zero_back.py` | 37 | scan | none |
| `driver/test_cb_env_destructible_capture_flags.py` | 75, 98, 120, 238 | scan | A (`conc.spawn(core.callback0(..))`) |
| `driver/test_exec_block_admission.py` | 136 (lambda at 162) | read | A (`spawn_blocking_on(.., core.callback0(..))` with `var mine = move t`) |
| `driver/test_exec_block_admission.py` | 65 (lambdas at 90 and 103) | read | none. Each outer lambda moves its capture (`o2`, `o3`) on into the nested callback of the next line, so it is call-once; it is a bare lambda given to `conc.spawn_cb`. The nested `core.callback0` lambdas (79, 91, 104, 343, 356, 509) only read their capture and stay as they are |
| `driver/test_registry_arc_parked_vt_leak.py` | 49 | scan | B (`val cb: core.Callback0<Int> = core.callback0(..)`, then spawned) |
| `driver/test_borrowcheck_lambda_bodies.py` | 198 (`move_capture_moved_on_into_nested`), 204 (`move_capture_moved_once_boxed`) | read | B: `core.callback_once0`; both call once already |
| `driver/test_callback_arg_nonretaining_param.py` | 248 | scan | the inner lambda captures the outer's `Int` with `move extra`; write `copy extra` in the inner list. The test's subject (escape levels) is untouched |
| `driver/test_cross_module_callback_named_fn.py` | lambda at 306 | read | The closure passed as `next` does `cb2.call(a, b, move cb_term)`, so it is call-once. Two edits: the constructor at 306 becomes `core.callback_once2(..)`, and the parameter of `mw1` at 276 becomes `next: core.CallbackOnce2<Int, Int, core.Result<Int, E>>` (`mw1` calls `next` once, which now consumes it). `mw2` and the terminal stay: `cb_term` is built from a function, is repeatable, and `mw2` keeps its `core.Callback2` parameter |

Other strings the filter listed are not affected: an immediate lambda, a by-value match of a Copy value, or a program
that is already expected to be rejected (for example the 30 rejected bodies of `test_borrowcheck_lambda_bodies.py`).
A test that asserts exact diagnostics of such a body keeps its result, because `E_CLOSURE_CALL_ONCE` is not added to a
body that already has an error. `lang/tests/memcheck/test_lambda_body_moves.py` builds its program from the accepted
bodies of `test_borrowcheck_lambda_bodies.py` and follows that file's two edits.

### If `conc.spawn_cb` is removed (conditional; Open 4)

`spawn_cb` has the body of `spawn`, and its doc comment calls it a "compatibility alias for `spawn`", "retained for
older callers" (`concurrent.drift` 1765-1769; Confirmed: the two functions are the same text). The pre-1.0 policy
keeps no alias, and this design changes the contract of both functions. The objective, however, names `spawn_cb` as
an API that takes call-once callbacks. So the choice is the owner's. **Recommended: remove it in Job 2**, as its own
commit after the fixes of this section, because it is a rename and nothing else. The complete migration:

1. `stdlib/std/concurrent/concurrent.drift`: delete the function and its doc comment (1765 to the end of its body),
   the export (line 56) and the mention in the `VirtualThread` doc comment (393).
2. Every call: `conc.spawn_cb(` becomes `conc.spawn(`. The parameter lists are identical, so nothing else changes at
   the call. Where the argument is `core.callback0(<a lambda that moves a capture>)`, fix A of this section applies as
   well, with or without the rename. The calls are the 94 lines in 66 files below (Observed on the source commit:
   `git grep -nF 'conc.spawn_cb(' -- 'examples/*.drift' 'lang/tests/*.drift' 'lang/tests/*.py' 'tools/*.drift'
   'tools/*.py'`; text matches, rejection fixtures included; the list agrees with the reviewer's
   `spawn-cb-sites.txt`).
3. Other references:
   - `README.md` 112-113 and `doc/effective-drift.md` 1631: the call;
   - `lang/driftc/driftc.py` 2858: the `("std.concurrent", "spawn_cb")` row of the escape-level table goes (`spawn`
     has its own row at 2857);
   - comments that use `spawn_cb<T>(cb: Callback0<T>)` as their example: `lang/driftc/checker/call_resolver.py` 319,
     7581, 7755, 7790 and `lang/driftc/driftc.py` 13498;
   - model tests that name it: `lang/tests/borrow_checker/test_escape_level_model.py` 735-801 and
     `lang/tests/type_checker/test_semantic_world_freeze.py` 343-390 (19 lines together);
   - names only, no behaviour: the e2e cases `concurrent_spawn_cb_implicit_callback` and `rest_health_spawn_cb_iface`
     and the file `lang/tests/memcheck/test_spawn_cb_move_capture_zero_back.py`. Renaming them is optional.
4. Tests of the removal: one negative, `conc.spawn_cb(..)` is an unknown name in `std.concurrent`. The positive that
   the objective asks for, a call-once closure into `spawn_cb`, then runs as a call-once closure into `conc.spawn`:
   the e2e case `callback_once_spawn_move_capture` and the driver and memcheck cases of section 8. They exercise the
   same thunk, since the two functions are the same text today. If `spawn_cb` is kept, the same cases run through both
   names.
5. Downstream: the same rename. It goes into the release announcement with the table of this section.

| File | Lines |
|---|---|
| `examples/blocking_ffi/main.drift` | 62 |
| `examples/runtime_registry/per_thread_slots.drift` | 40 |
| `examples/sync_mpsc_queue/main.drift` | 24 |
| `examples/tcp_client_server/server.drift` | 18, 30 |
| `lang/tests/codegen/e2e/arc_struct_field_get_drop_leak/main.drift` | 40, 64, 82 |
| `lang/tests/codegen/e2e/conc_sleep_after_fast_io_direct_resume/main.drift` | 52 |
| `lang/tests/codegen/e2e/conc_sleep_after_fast_io_direct_resume_write/main.drift` | 38 |
| `lang/tests/codegen/e2e/concurrent_default_executor_override/main.drift` | 62, 113 |
| `lang/tests/codegen/e2e/concurrent_join_timeout_after_completion/main.drift` | 8 |
| `lang/tests/codegen/e2e/concurrent_join_twice_closed/main.drift` | 7 |
| `lang/tests/codegen/e2e/concurrent_many_short_tasks/main.drift` | 11 |
| `lang/tests/codegen/e2e/concurrent_many_short_tasks_min_repro/main.drift` | 9 |
| `lang/tests/codegen/e2e/concurrent_reactor_eventfd_unpark/main.drift` | 9 |
| `lang/tests/codegen/e2e/concurrent_spawn_cb_implicit_callback/main.drift` | 6 |
| `lang/tests/codegen/e2e/concurrent_spawn_join_ordering/main.drift` | 7, 8, 9 |
| `lang/tests/codegen/e2e/concurrent_vt_current_in_task/main.drift` | 12 |
| `lang/tests/codegen/e2e/condvar_close_after_signal_all_clean_shutdown/main.drift` | 35, 49, 90 |
| `lang/tests/codegen/e2e/condvar_close_before_wait_returns_closed/main.drift` | 26 |
| `lang/tests/codegen/e2e/condvar_close_during_active_producer_wakes_consumers_with_closed/main.drift` | 31, 61, 90 |
| `lang/tests/codegen/e2e/condvar_close_during_wait_wakes_parked_with_closed/main.drift` | 32 |
| `lang/tests/codegen/e2e/condvar_close_is_idempotent/main.drift` | 32 |
| `lang/tests/codegen/e2e/condvar_predicate_loop_high_contention_producer_consumer/main.drift` | 43, 93 |
| `lang/tests/codegen/e2e/condvar_signal_all_wakes_all_waiters/main.drift` | 23, 41, 59, 77 |
| `lang/tests/codegen/e2e/condvar_signal_one_empty_list_is_noop/main.drift` | 28 |
| `lang/tests/codegen/e2e/condvar_signal_one_skips_dead_record_after_timeout/main.drift` | 45, 68 |
| `lang/tests/codegen/e2e/condvar_signal_one_wakes_exactly_n_of_m_waiters/main.drift` | 36 |
| `lang/tests/codegen/e2e/condvar_signal_one_wakes_one_waiter/main.drift` | 27 |
| `lang/tests/codegen/e2e/condvar_wait_timeout_elapses_returns_timeout/main.drift` | 21 |
| `lang/tests/codegen/e2e/condvar_wait_timeout_negative_duration_returns_failed/main.drift` | 31, 49 |
| `lang/tests/codegen/e2e/condvar_wait_timeout_signaled_before_deadline/main.drift` | 19 |
| `lang/tests/codegen/e2e/condvar_wait_until_past_deadline_returns_timeout/main.drift` | 33 |
| `lang/tests/codegen/e2e/condvar_wait_until_signaled_before_deadline/main.drift` | 26 |
| `lang/tests/codegen/e2e/implicit_callback_borrowed_capture_rejected/main.drift` | 7 |
| `lang/tests/codegen/e2e/lockfree_epoch_reclaim_multithread_stress/main.drift` | 29 |
| `lang/tests/codegen/e2e/lockfree_mpsc_queue_contention/main.drift` | 34 |
| `lang/tests/codegen/e2e/lockfree_mpsc_queue_contention_order_integrity/main.drift` | 46 |
| `lang/tests/codegen/e2e/lockfree_mpsc_queue_tiny_capacity_pressure/main.drift` | 45 |
| `lang/tests/codegen/e2e/mutex_guard_condvar_unlock_relock/main.drift` | 40 |
| `lang/tests/codegen/e2e/perf_smoke_atomic_compare_exchange_hotloop/main.drift` | 24 |
| `lang/tests/codegen/e2e/rest_health_spawn_cb_iface/main.drift` | 12 |
| `lang/tests/codegen/e2e/root_vt_spawn_join_from_main/main.drift` | 7 |
| `lang/tests/codegen/e2e/std_io_nonblocking_wouldblock/main.drift` | 16 |
| `lang/tests/codegen/e2e/std_runtime_global_registry_get_concurrent_stress/main.drift` | 37 |
| `lang/tests/codegen/e2e/std_runtime_global_registry_set_once_race/main.drift` | 21 |
| `lang/tests/codegen/e2e/std_runtime_thread_registry_isolation/main.drift` | 25 |
| `lang/tests/codegen/e2e/std_sync_atomic_compare_exchange_contention/main.drift` | 35 |
| `lang/tests/codegen/e2e/std_sync_atomic_compare_exchange_observed_failure_snapshot/main.drift` | 28 |
| `lang/tests/codegen/e2e/std_sync_atomic_compare_exchange_observed_retry_contention/main.drift` | 36 |
| `lang/tests/codegen/e2e/std_sync_atomic_fence_message_passing_release_acquire/main.drift` | 24 |
| `lang/tests/codegen/e2e/std_sync_atomic_fence_message_passing_stress/main.drift` | 24 |
| `lang/tests/codegen/e2e/std_sync_atomic_fetch_add_contention/main.drift` | 29 |
| `lang/tests/codegen/e2e/std_sync_atomic_message_passing_acqrel/main.drift` | 25 |
| `lang/tests/codegen/e2e/vt_join_timer_uaf/main.drift` | 8 |
| `lang/tests/driver/test_blocking_ffi_observability.py` | 148 |
| `lang/tests/driver/test_cb_env_destructible_capture_flags.py` | 60, 172, 214 |
| `lang/tests/driver/test_exec_block_admission.py` | 90, 103, 236, 296, 400, 442, 531, 587, 673 |
| `lang/tests/driver/test_hidden_lambda_capture_locals.py` | 29 |
| `lang/tests/driver/test_hidden_lambda_local_types.py` | 32 |
| `lang/tests/driver/test_lambda_capture_duration_ssa.py` | 30 |
| `lang/tests/driver/test_liveness_interrogator.py` | 53, 63 |
| `lang/tests/driver/test_match_consume_and_arm_call_gate.py` | 193 |
| `lang/tests/driver/test_pkg_hidden_lambda_construct_iface.py` | 35 |
| `lang/tests/driver/test_ssa_load_before_store_regression.py` | 51, 86 |
| `lang/tests/memcheck/test_pkg_cross_package_scope_drop.py` | 60 |
| `lang/tests/memcheck/test_spawn_cb_move_capture_zero_back.py` | 53 |
| `lang/tests/stage2/test_match_arm_no_scrutinee_drop_on_move.py` | 48 |

### Documentation

`doc/effective-drift.md:1631` repeats the `sync_mpsc_queue` line (fix A). Its table of callback arities (125-131)
gains the call-once family. The stdlib doc comments of the spawn family name `Callback0`. In
`doc/design/drift-concurrency.md`, the four signatures at 288-291 and the sentence at 293 ("the compiler will wrap it
as a `core.callback0(...)`") change; the example at 455 keeps compiling (its closure moves nothing).

### Downstream (not in this checkout)

drift-workflows, drift-web, drift-net-tls and drift-mariadb-client are not visible here. To enumerate, build each with
the new compiler: every site is one error with file and line. The shapes to expect, each with its mechanical fix:

| Shape | Breaks? | Fix |
|---|---|---|
| `conc.spawn(<lambda that moves a capture>)`, the accept-loop and per-connection shape | no | none |
| `conc.spawn*(core.callback0(<lambda that moves a capture>))`, `conc.run_blocking_on(ex, label, core.callback0(..move conn..))` | yes, `E_CLOSURE_CALL_ONCE` | `core.callback_once0`, or drop the wrapper. A snapshot of downstream storage code in `issues/mir-missing-binding-id-conditional-move-ice/context_storage_slice12_snapshot.drift:416` has exactly this: a `core.callback0` lambda with `captures(copy henv, copy hdbi, move body)` whose body ends in `run_read_unit(&vw, move body)`, passed to `conc.run_blocking_on` |
| `conc.spawn*(core.callback0(<lambda that moves nothing>))`, or a stored `Callback0` passed to a spawn API | no | none: a `CallbackN` converts |
| `val cb: core.Callback0<T> = core.callback0(<moves a capture>)`, then spawned or called once | yes | `core.CallbackOnce0<T>` and `core.callback_once0` |
| The library's own wrapper: `fn submit<T>(cb: core.Callback0<T>) { conc.spawn(move cb) }` | the wrapper compiles; its callers with call-once closures break | change the wrapper's parameter to `core.CallbackOnce0<T>`. This is an API change of that library |
| A handler stored and called per request or per row (`CallbackN` in a route table, a row mapper) whose body moves a capture | yes, and it was wrong: the second request saw an emptied value | keep the value in the closure: use it by reference, or make a new owner inside each call (for an `Arc`, `x.clone()`; for a Copy value, a copy) and move that. Capturing with `share` and moving the capture does not help: the one shared owner is consumed by the first call |
| Middleware: `next: core.Callback2<..>` received by value and moved on, or a closure that moves a captured callback into the next stage (`cb2.call(a, b, move cb_term)`) | the closure breaks at its constructor | `next` is run at most once: build the closure with `core.callback_once2(..)` and type the parameter that receives it `core.CallbackOnce2<..>`. A callback that is only passed on and never captured-and-moved stays `core.Callback2`. If a stage must be re-entrant, the closure must not move the terminal: pass it by reference, or hold it in an `Arc` and clone the `Arc` inside each call |
| An `Int`, `Bool` or handle captured with `move` and then moved (`captures(move fd)` .. `use(move fd)`) | yes (section 2, Copy type) | `captures(copy fd)` |
| `F is core.FnN` in a helper that calls `f` once, given a closure that moves a capture | yes | bound the helper by `core.FnOnceN` |
| Code that names `lang.thread.vt_spawn` | yes, type mismatch only if it passes something that is neither a lambda nor a `Callback0` | `core.callback_once0` |

## 7. Question 6: spec

Nothing here is applied. The wording is for the owner to accept, change or reject. §22.4 already states the rule; the
additions name the erased call-once type and say what is enforced.

### Proposed wording

**§22.0.1, second bullet**, replace "a callback interface value (`core.callbackN(...)`)" with:

> a callback interface value (`core.callbackN(...)` for a callback that can be called again, `core.callback_onceN(...)`
> for one that is called once)

The same phrase appears in §22.2.3 ("Closures with only `copy`/`move`/`share` captures may escape through a supported
representation: ..."); the same replacement there.

**§22.4**, after "Closures that move out of their captures implement **only** `FnOnceN`.", add:

> A closure *moves out of a capture* when its body moves a place rooted at a `move` or `share` capture: by `move x`;
> by a by-value `match x`, by `throw x`, by calling a method that takes `self` by value on it, or by giving it to a
> consuming intrinsic, when the type of `x` is neither `Copy` nor a reference; or by a nested closure that captures
> it by move. A `match` of a `Copy` value or of a reference, and a by-value use of a `Copy` value without `move`,
> copy the value and do not count. The rule does not follow control flow: a move on one path, or a move followed by a
> new assignment, counts. An explicit `move` of a `move` capture counts also when the type is `Copy`; capture such a
> value with `copy`. Moving a `copy` capture does not count, because each call has its own copy.
>
> The compiler rejects a closure that implements only `FnOnceN` where `FnN` is required
> (`E_CLOSURE_CALL_ONCE`): as the argument of `core.callbackN`, and for a parameter bounded by `FnN`.
>
> ```drift
> trait FnOnce0<R> {
>     fn call(self: Self) -> R
> }
> ```
>
> Calling a value through an `FnOnceN` bound consumes it, whatever its type: a second call is a use after move also
> when the value is a function or a `CallbackN`.

**§22.5**, after the `Callback1` interface and before `erase1`, add:

> A callback that is called once has its own interfaces. Their `call` takes the callback by value:
>
> ```drift
> interface CallbackOnce0<R> {
>     fn call(self: CallbackOnce0<R>) -> R
> }
>
> interface CallbackOnce1<A, R> {
>     fn call(self: CallbackOnce1<A, R>, a: A) -> R
> }
> ```
>
> `core.callback_onceN(f)` builds one from any `f` that is `FnOnceN`: a closure, a function, or a `CallbackN` value.
> A named `CallbackN` is given with `move`, like every named owner. `core.callbackN(f)` requires `FnN` and rejects a
> closure that moves out of its captures. Calling a `CallbackOnceN` consumes it: the closure runs, and the callback
> cannot be used again. It is not moved by the call: it is released by the owner of the place it is in, which is the
> enclosing scope for a local or a parameter and the capturing closure's environment for a capture. A temporary is
> released at the end of the block that contains the call, also when the call or one of its arguments throws. A
> `CallbackOnceN` cannot be called through a reference or while it is a field of another value, and a second call is
> a compile-time error (use after move), also in a `catch` block of a `try` that contains the first call. While the
> arguments of the call are evaluated and the callback runs, the place that holds the callback cannot be assigned or
> mutably borrowed; it can be assigned once the call has returned. A `CallbackOnceN` does not convert to a
> `CallbackN`.
>
> `CallbackOnceThrowN` relates to `CallbackOnceN` as `CallbackThrowN` to `CallbackN`. The `CallbackOnce` interfaces
> are compiler-provided and cannot be implemented for a user type; they are the only interfaces whose method takes
> `self` by value.

**§19.2, the first example** (`doc/design/drift-lang-spec.md` line 3998), replace the comment
"// lambdas are wrapped as core.callback0(...)" with:

> // the lambda is wrapped as core.callback_once0(...): a spawned task runs once

**§19.2.1** (line 4020), replace the comment "// wrapped as core.callback0(...)" with:

> // wrapped as core.callback_once0(...)

**§19.2.2** (lines 4029-4030) and **§19.8** (lines 4113-4115): the same replacement in each `scope.spawn(..)` comment.
These examples need a second look by the owner whatever is decided here: `conc.Scope` has no `spawn` method in the
stdlib (`concurrent.drift` 431: an empty struct, "reserved"), and `conc.scope` takes `F is core.Fn1<Scope, Void>` and
calls the body once (2393-2397). If `Scope.spawn` is specified, its parameter is a `core.CallbackOnce0<T>` like the
other spawn functions, and after the optional widening of section 5 the scope body is bounded by
`core.FnOnce1<Scope, Void>`. Proposed sentence after the §19.2.2 example:

> The functions that start a task (`spawn`, `spawn_on`, `spawn_future`, `spawn_future_on`, the blocking-pool
> submissions, and `scope.spawn`) run their callback at most once. They take a `core.CallbackOnce0<T>`; a lambda, a
> function or a `core.Callback0<T>` value is accepted and converted.

**§19.7** (line 4096), replace the declaration of `vt_spawn` with:

> ```drift
> @intrinsic fn vt_spawn(entry: core.CallbackOnce0<Void>, exec: ExecutorHandle) nothrow -> VtHandle;
> ```

and add after the code block:

> `vt_spawn` takes ownership of `entry`. The runtime calls it at most once and releases it exactly once, whether or
> not the task ever starts.

**§22.2.4**, the example comment "Callback-boxed (captures-share is the preferred spelling ...)": no change; the
closure there only reads `app`.

**§22.2.4, "Ownership semantics"** (lines 4678-4688). The text says that the second owner "is dropped with the closure
environment" and counts "drop of the env field at closure destruction". That holds only while the body leaves the
second owner in place. Proposed: after "The captured copy is dropped with the closure environment." add

> unless the closure's body moves it out; then its new owner drops it, and the closure moves out of its captures
> (§22.4).

and in the next paragraph replace "drop of the env field at closure destruction" with

> drop of the second owner, at closure destruction or by whoever the body moved it to


**`doc/design/drift-lang-abi.md` §4.1**, after the `CallbackThrowN` paragraph (also a normative document; same
approval):

> Call-once callback interfaces (`CallbackOnceN`, `CallbackOnceThrowN`) use the same interface value layout and the
> same vtable segment (`[drop, call]`) as `CallbackN`. The `call` slot does not release the environment; the owner of
> the value drops it.

**`doc/design/drift-concurrency.md` 288-293**: `cb: core.CallbackOnce0<T>` in the four signatures, and in the next
sentence `core.callback_once0(...)` for `core.callback0(...)`.

### Where the spec and the compiler disagree today (for the owner; nothing changed)

Per AGENTS.md these are reported, not resolved here. The first six do not block this finding. The last two decide how
two existing defects are fixed (section 8, "Waiting for a ruling"); the design does not depend on either answer.
Everything this document reports for these shapes is an observation of the current compiler, not a proposed language
rule.

| Spec | Compiler | Minimal repro |
|---|---|---|
| §22.4: "`FnMutN` and `FnOnceN` follow the same arity pattern"; examples `accumulate` (`FnMut1`) and `run_once` (`FnOnce0`) | Neither family exists | `fn_once_bound`, `fn_mut_bound` |
| §22.4: closures "automatically implement one or more FnN traits"; generics give "zero-cost, monomorphized dispatch" | A capturing closure given to an `FnN`-bounded parameter is boxed as `CallbackN` | section 3 |
| §22.4: "Closures that move out of their captures implement **only** `FnOnceN`" | Not enforced | this finding |
| §22.4: "Mutating closures implement `FnMutN`" | A write to an owned capture of a boxed callback is lost, in the same call and in the next | X3, `capture_write_lost`, `reinit_in_call` |
| §19.2.2 and §19.8: `scope.spawn(..)` | `conc.Scope` is an empty struct without methods (`concurrent.drift` 431) | by reading |
| §4.1: after a move the source is invalid | A value moved inside `try` is usable in the handler | `catch_edge_second_call`; the open finding `work/finding-use-after-move-across-try-edge` |
| §1.3 (lines 41-59) and §4.1 (650-652): a bare named owner that is not Copy is never moved silently; "the source must write `move`" | A bare name is accepted as the operand of `core.drop_value(a)`, `mem.replace(g, a)` and the other consume intrinsics, and is consumed. In a boxed closure the compiler then crashes | `implicit_consumes` cases 1-2; `boxed_drop.drift`, `boxed_replace.drift` of the open finding `work/finding-move-capture-consume-intrinsic-ice`, whose own text leaves the question open (lines 26-27) |
| §3.7 (line 528): "A call on an rvalue (`move obj`, `make()`) can bind only to a `self` receiver; borrowed receivers are not allowed on rvalues" | A borrowing method is accepted on a temporary: `make_cb(1).call()` and `(move cb).call()` with `Callback0.call(self: &Self)` (`core.drift` 476-478). The temporary is then never released (X6) | `consumed_receiver_env` cases 2, 3, 8, 10 |

Notes on the last two rows.

- The controls and prototype runs of this document that call `Callback0.call` on a temporary (`consumed_receiver_env`
  cases 2-4, 6, 8, 10, 13; `moved_receiver_under_fn_bound`) show what the compiler does today. They are not proposed
  as valid programs. The regression plan writes the corresponding cases with `CallbackOnceN`, whose `call` takes
  `self` by value and is therefore legal on a temporary by §3.7 as it stands.
- A consuming call on a *named* callback, `cb.call()`, relies on §3.7's sentence for lvalues ("then `self: T` (copies
  if `Copy`, otherwise consumes the receiver)") and on §3.8.1. §1.3 says that method calls with `self: T` are special
  "only at the call site (the receiver expression must obey the same rules)". If the owner reads that as "a named
  receiver must be written `(move cb).call()`", the design holds unchanged: both spellings are consuming calls and
  are lowered in place (section 4), and the bare form becomes the existing `use move cb` error (Open 7).

After this design and its prerequisite Jobs, rows 3 and 6 are closed, row 1 is half closed (`FnOnceN`), and row 4 is
closed for storage (Job 0b) and open for the trait. Rows 2, 5, 7 and 8 and `FnMutN` stay.

## 8. Question 7: slicing, version, regression plan

### Version and ABI

- **Minor bump**, 0.40.0 to 0.41.0, if 0.40.0 is released when the work lands. The change is user-visible: programs
  that compiled are rejected, stdlib signatures change, new stdlib names appear. If the owner keeps it in the
  unreleased 0.40.0 batch, as 00P was, each Job adds its own `###` section to that entry instead.
- **ABI 23 unchanged** (section 5): a consuming call is today's call on a place, and the flag of a `share` capture is
  inside the environment. No mismatch regression is due.
- History: one `###` section per Job in the release entry, with the migration table of section 6 in short form. The
  heading line is the owner's.
- A release announcement under `/tmp/drift-announce/` is the owner's step; the downstream table of section 6 is its
  content.

### Jobs

The spec wording of section 7 must be approved first, since Job 1 implements it. Its brief then carries the approved
text (`JOB.md` in this folder, committed by the owner). Jobs 0a, 0b and 0c are prerequisites, each made of
LANGUAGE_BUG fixes with their own regression-first tests. Job 0a, the three parts of Job 0b and Job 0c need no spec
decision. Two further defects that the second revision put into Job 0b touch existing spec conflicts and wait for a
ruling; they are listed after Job 0c and block nothing here.

Order: 0a; then the first part of 0c (the hold); then 0b and the second part of 0c in either order; then 1 and 2. The
hold comes before every change that makes an assignment release the old value, because without it such a release can
happen between the read of a receiver and its call (section 4).

**Job 0a: a move made inside `try` is known in the handler** (the open finding
`work/finding-use-after-move-across-try-edge`; LANGUAGE_BUG, regression first).

- Why first: a consuming call is a move for the borrow checker. Today the checker enters a handler with the state from
  before the `try`. Confirmed: an expression `try` starts each arm from `before` (`borrow_checker_pass.py` 2725-2741);
  `_add_throw_exits` sends only the loans to the handlers, and its own comment says that moves in a `try` body are not
  joined (3012-3014); the handlers of a statement `try` branch from the block before the body (3166-3175). Observed:
  `catch_edge_second_call`, four cases, all accepted.
- Required behaviour: a handler is entered with, for every place, the merge of its state before the `try` and its
  state at every point of the body from which control can reach that handler. `merge_place_state`
  (`borrow_checker.py` 85-98) already lets "moved" win a merge. So a value moved anywhere in the body before a point
  that can throw is moved in the handler.
- An equivalent guard that is local to call-once callbacks is not proposed: the gap is general, and a special case
  would leave the same hole for every other consumed value.
- Scope: `lang/driftc/borrow_checker_pass.py`, tests. May reject programs that compile today: user-visible, minor
  bump with the batch.

**Job 0b: owned captures of a boxed closure have one storage location** (LANGUAGE_BUG, regression first; the refactor
trigger of section 9 fires).

A boxed closure keeps its `move` and `share` captures in the environment. Today reads go to the environment slot,
explicit moves of a `move` capture go there too, and everything else goes somewhere else. Three parts, one rule: the
environment slot is the only storage of an owned capture, for reads, writes and moves, and its live flag says whether
it holds a value.

1. *Writes* (X3, X7; the review's reinitialisation case). Confirmed: an assignment to an owned capture falls through
   to `StoreLocal` on a body local of the same name (`hir_to_mir.py` 9452-9503; only `&`/`&mut` captures store through
   their slot, 9460-9468), while a read loads from the environment (3301-3324) and a move empties the environment slot
   (3799-3804, 3923-3952). No body local exists for an owned capture of a boxed closure (the prologue skips it,
   6103-6111). Observed: `reinit_in_call` returns 10 for 12 and runs a destructor on a zeroed value; `reinit_in_loop`
   stops the compiler with an internal contract failure. Required:
   - `x = v` on an owned capture stores through the slot's address;
   - the old value is dropped first when the slot is live: guarded by the flag where the slot has one, unconditional
     where the type's drop is safe on a zeroed value (the same split the drop thunk uses);
   - the flag is set to live after the store. A body that throws between the move and the assignment leaves the slot
     empty and the flag clear, and the environment's drop skips it;
   - the borrow checker already restores validity on assignment (`borrow_checker_pass.py` 2938-2949); nothing changes
     there.
2. *A `share` capture moved out* (X1). `_move_from_callback_capture_slot` accepts `SHARE` as well as `MOVE` (3929),
   **and** the live flag is created for both owned kinds (5915-5924). Observed with the prototype: without the flag
   the environment's drop runs the user destructor on the emptied slot; with it, each owner is destroyed once
   (`share_capture_user_destructor`).
3. *A capture consumed as a by-value receiver* (X2): `o.m()` with `m(self: T)` on a `move` capture is routed through
   the same slot move. The spec allows the bare receiver (§3.7), so no ruling is needed.

- Deliverable, because the trigger fires: every accepted consume that **transfers** a named value reaches lowering as
  a move node, so that one path (`_visit_expr_HMove`) handles locals and the slots of `move` and `share` captures. A
  transfer is a consume after which the value is somewhere else: an argument, a binding, a return, a `throw`, a
  by-value receiver of a declared method, the operand of a consume intrinsic. A Copy receiver of a by-value method
  stays a copy and gets no move node.
- Not a transfer, and so outside that rule: the consuming call of a callback, which Job 1 adds. Nothing leaves the
  place; lowering emits no move for it and identifies it by the record on the call node (section 4). The one move node
  that does not empty its place is the receiver `move x` of a marked call, and it is recognised by that record, not by
  a property of the move. Any audit that Job 0b adds ("no accepted consume without a move node") exempts marked calls
  by the record and nothing else.
- The releases that lowering plans (at the end of a scope, before an overwrite) are decided from what lowering emits,
  where a consuming call is not a move. The borrow checker's `MOVED` state of a consumed callback is not consulted
  there, so the place counts as live and is released by its owner (Observed for the scope end: `fn_once_single_call`
  case 2).
- Effect on a repeatable closure: an assignment to an owned capture is now kept in the environment and seen by the
  next call (`capture_write_lost` returns 23 instead of 11 and 11). Whether such a closure may be a `CallbackN` at
  all is the `FnMutN` question (Open 8); Job 0b only makes the storage consistent.
- Scope: `lang/driftc/stage2/hir_to_mir.py`, `lang/codegen/llvm/llvm_codegen.py` only if the drop thunk needs it (it
  reads the flags by field name already), `lang/driftc/type_checker.py`, `lang/driftc/checker/call_resolver.py`,
  `lang/driftc/borrow_checker_pass.py`, tests, `doc/refactor_triggers.md` (strike the entry through with the version).
  No ABI change (section 5).

**Job 0c: a variable that holds an interface value** (two LANGUAGE_BUG fixes, X9 and X8, regression first each; found
in the fourth revision, section 1).

1. *A call holds its receiver's place* (X9). For a method call whose receiver is a place of interface type, the
   borrow checker holds that place from the receiver's evaluation until the call returns, with the hold of section 4.
   These are the calls that `_lower_iface_call` lowers by reading the value before the arguments.
   - Still legal: an argument that reads the receiver, `cb.call(cb.call(1))`. The hold is a shared loan.
   - Rejected from then on: an argument that assigns the receiver's place, moves out of it, or borrows it mutably.
     This is user-visible: such a program compiles today.
   - Scope of the rule: interface-typed receivers. A struct receiver of a by-reference method is passed by address, so
     a method that is called after such an argument runs on the new value and no saved copy exists (Inferred from the
     lowering path; not probed). The implementer confirms that, or widens the hold.
   - Sampled, not measured: with the prototype's switch for this hold, the two hazard programs are rejected and seven
     other programs with the stdlib they import compile (section 1). How many in-tree lines the hold rejects is not
     known. The Job's first step is to run the focused tests of the borrow checker with the hold and to list what it
     rejects, each with its fix: evaluate the argument into a `val` before the call. The full suite is the owner's.
   - The hold must also cover a receiver that is a field reached through a reference (`self.cb.call(..)`); the
     prototype's switch does not.
   - The alternative for this part only, reading the receiver after the arguments, is Open 10.
   - A limit: the hold sees the arguments of the call it belongs to. It does not see a repeatable closure that is
     entered a second time and assigns a captured callback while the first entry is still inside that callback's
     call. That case exists only if an assignment to an owned capture stays legal in a call-many slot (Open 8).
2. *An assignment releases the old value* (X8). `x = v`, with `x` a local or a parameter of interface type, releases
   the value that the place holds and then stores the new one. Today nothing is released (Observed,
   `assign_live_callback`). The cause is not traced. Confirmed: the assignment lowers to a bare `StoreLocal`
   (`hir_to_mir.py` 9493-9503), and the release before an overwrite is planned per function
   (`drop_before_overwrite`, `stage2/destructible_authority.py` 274-312). Inferred: a local of interface type is not
   in that plan. A struct local is (Observed, case 5).
   - The place may be empty at the assignment (after `move x`): then nothing is released. It may hold a consumed
     callback (after a consuming call): then that callback is released, as a live value.
   - Part 1 lands first. With part 2 alone, the accepted program of X9 would call a released callback.

- Scope: `lang/driftc/borrow_checker_pass.py` (part 1); `lang/driftc/stage2/hir_to_mir.py` and the destructible plan
  under `lang/driftc/stage2/` (part 2); tests. No ABI change: nothing at the runtime boundary. User-visible (part 1
  rejects, part 2 runs destructors that did not run), so the minor bump of the batch.
- Refactor triggers (Proposed; the Job records its own): "Creation-site lifetime registration" does not fire for part
  2 as far as the evidence goes: the variables are named, their release at the end of the scope works (Observed), and
  what is missing is the release before an overwrite. If the traced cause is a local that relies on the return sweep,
  that entry's "third category" trigger fires. "Consolidate borrow-checker walkers" does not fire for part 1: no new
  walker.

**Waiting for a ruling, not prerequisites** (section 7, the conflict table).

- *A bare name that is not Copy as the operand of `core.drop_value`, `mem.replace` and the other consume intrinsics.*
  The compiler accepts it; in a boxed closure it then crashes (the open finding
  `work/finding-move-capture-consume-intrinsic-ice`, which records the question as open in its own text). Spec §1.3
  says a bare named owner is never moved silently. If the owner rules that `move a` is required, the fix is a
  type-checker error and no lowering work. If the bare form stays legal, the operand becomes a move node in Job 0b's
  one path. Until then: in a call-many slot the classification rejects such a body before lowering (Observed with the
  prototype); in a call-once slot it crashes as today.
- *An interface value as a temporary receiver of a borrowing method* (X6): `make_cb().call()` and `(move cb).call()`
  with `Callback0`, whose `call` takes `self: &Self`. The compiler accepts it and never releases the value. Spec §3.7
  says a call on an rvalue can bind only to a by-value receiver. If the form is ruled legal, the fix is the
  temporary's owner of section 4, which Job 1 adds for `CallbackOnceN` anyway. If not, the fix is an error. Nothing in
  this design calls a borrowing method on a temporary: the stdlib thunk calls a place, and `CallbackOnceN.call` takes
  `self` by value.

**Job 1: the mechanism** (compiler and stdlib; no closure is rejected yet).

- `FnOnceN`, `FnOnceThrowN`, `CallbackOnceN`, `CallbackOnceThrowN`, `core.callback_onceN`,
  `core.callback_once_throwN`.
- The resolver's tables keyed by `(arity, throws, once)`, and the solver's pairs (section 3).
- The consuming call of section 4: the record on the call node, the borrow checker's move of the receiver place and
  the hold on it until the call returns, for `x.call()` and `(move x).call()` on a local, a parameter and an owned
  capture; in-place lowering for both spellings; the owner of a temporary receiver; the three receiver diagnostics;
  the note of the hold's diagnostic.
- The consuming bound call of section 3: the record with its origin; its copy in both rewriters of `normalize_hir`;
  the package path (the `"bound"` records on the snapshot, their encoding, the `consuming_bound_calls` number); and
  the count check on each instance before and after its type check.
- The conversion from `CallbackN`, with `move` for a named value; the implicit wrap for `CallbackOnceN` slots and
  `FnOnceN` bounds.
- The spawn APIs and `vt_spawn` take `CallbackOnce0`; the thunks use `core.callback_once0` and call `cb.call()` in
  place.
- Source-compatible for every in-tree caller (lambdas and `Callback0` values convert), so no migration in this Job.
- Scope: `stdlib/std/core/core.drift`, `stdlib/std/concurrent/concurrent.drift`, `stdlib/lang/thread.drift`,
  `lang/driftc/stage1/hir_nodes.py`, `lang/driftc/stage1/borrow_materialize.py`,
  `lang/driftc/stage1/place_canonicalize.py`, `lang/driftc/checker/call_resolver.py`, `lang/driftc/type_checker.py`,
  `lang/driftc/traits/solver.py`, `lang/driftc/traits/enforce.py`, `lang/driftc/call_contract.py`,
  `lang/driftc/stage1/call_info.py`, `lang/driftc/stage1/non_retaining_analysis.py`,
  `lang/driftc/borrow_checker_pass.py`, `lang/driftc/stage2/hir_to_mir.py`, `lang/driftc/driftc.py` (the snapshot copy
  and the count check), `lang/driftc/packages/provisional_dmir_v0.py` and the template record;
  `lang/codegen/llvm/llvm_codegen.py` only if the re-typed conversion or the wrapper symbols need it; tests;
  `doc/history.md`; the approved spec text.
- Boundary guardrails (AGENTS.md): a positive compile-and-run for the new shape, a negative for the unsupported one
  (user implementation of `CallbackOnceN`, by-value `self` on a user interface), and the stale comments that say
  interface methods are by reference only.

**Job 2: enforcement and migration** (depends on Jobs 0b, 0c and 1; same release as Job 1).

- `capture_moves` in the borrow checker; `E_CLOSURE_CALL_ONCE` in `_borrow_check_lambda_body`; the constructor's span
  and slot kind carried on the lambda.
- Every caller of section 6: fixes A and B, the two special rows, the three e2e cases of fix C (with the owner's
  confirmation), `examples/`, `doc/effective-drift.md`.
- If the owner chooses it (Open 4): the removal of `conc.spawn_cb` by the list of section 6, as a separate commit of
  this Job.
- Scope: `lang/driftc/borrow_checker_pass.py`, `lang/driftc/driftc.py`, `lang/driftc/checker/call_resolver.py`,
  `examples/`, the listed tests, docs, `doc/history.md`; with the removal also `stdlib/std/concurrent/concurrent.drift`
  and `README.md`.
- Jobs 1 and 2 must ship in one release: a compiler with the type and without the check is not a state to publish.
  Job 0b must be in before the check is switched on, so that every body the check lets into a call-once slot lowers.
  Job 0c must be in before Job 1: its hold is the one Job 1 uses, and its release on assignment is what makes a
  callback that is assigned after a consuming call be released.

**Job 3, optional: widen the run-once generic APIs** (section 5, second table) to `FnOnceN` and `FnOnceThrowN`. No
caller breaks. Can wait for a user who needs it.

Not in these Jobs: `FnMutN`; the two rulings above; lambda bodies in uninstantiated generic functions and in builds
that emit nothing (00P Open 2 and 3).

### Regression plan

Driver tests, new `lang/tests/driver/test_callback_call_once.py` for Jobs 1 and 2; Jobs 0a, 0b and 0c add theirs next
to the existing tests of their subsystems. Group bodies: one compile costs about a minute of CPU. "Today" means the
source commit.

**Job 0a, negative** (each compiles today):

- The four cases of `catch_edge_second_call`: expression `try` and statement `try`, each with the consumed call
  throwing and with a later operation throwing after a successful call. Expected: `use after move of 'o'` in the
  handler.
- The two programs of the finding's folder (`try_edge_call.drift`, `try_edge_throw.drift`).
- Positive twin: a value moved on a path that cannot reach the handler stays usable there; a Copy value moved by a
  bare read stays usable.
- Jobs 1 and 2 repeat the four cases with a real `core.CallbackOnce0` and `core.CallbackOnceThrow0`, where the
  consumed call is `cb.call()`.

**Job 0b, compile and run, with the result and a destructor count per value** (today: wrong result, phantom
destructor or compiler crash):

- Reinitialisation in one call, `reinit_in_call` cases 1 and 3: result 12, `destroy D` twice, no destructor on a
  zeroed value (the destructor checks its field, as in `share_capture_user_destructor`).
- Reinitialisation in a loop, `reinit_in_loop` case 1: result 7, `destroy D` four times. The function controls of both
  programs keep their results.
- A body that throws between the move and the assignment, called once: the moved value destroyed once, nothing else.
- `capture_write_lost`: the value written in one call is read in the same call and in the next (23).
- `share_capture_user_destructor`, four cases: moved out, not moved on the path taken, never called, only read. In
  each, `original` once and `second owner` once, and never `ZEROED`. The same with a `share` capture whose type has
  the destructor one level down (a struct with a destructible field), and with `conc.Arc` (`share_capture_moved`).
- `by_value_receiver_capture`: compiles and runs; a Copy receiver of a by-value method stays usable
  (`implicit_consumes` case 5).

**Job 0c** (today: part 1 compiles, part 2 loses a destructor run):

- Part 1, negative, with a `core.Callback1<Int, Int>`: `argument_reassigns_receiver` case 1 (a local) and case 3 (an
  owned capture), and `argument_reassigns_moved_receiver`: `cannot write to 'cb' while it is borrowed`, with the note
  at the receiver. The same when the argument takes `&mut cb`, calls `mem.replace(cb, ..)`, or moves `cb` into a
  function; and with a field receiver, `h.cb.call(..)`, whose argument assigns `h.cb` or `h`.
- Part 1, positive, compile and run: an argument that reads the receiver, `cb.call(cb.call(1))`; an assignment after
  the call has returned; a call in a loop whose body assigns the callback after each call.
- Part 2, compile and run with a destructor count per value: the six cases of `assign_live_callback`, `Old` once and
  `New` once in each; an assignment to a moved-from variable (nothing released at the assignment); an assignment in a
  loop, three times; an assignment in a handler after the `try` body threw.
- For the owner: the part 2 programs under memcheck, in a new `lang/tests/memcheck/test_interface_local_assign.py`
  (the name is a proposal).

**Jobs 1 and 2, negative** (assert code and both spans):

- `called_twice` cases 1-9, one program: nine `E_CLOSURE_CALL_ONCE`, each at its move.
- `implicit_consumes` cases 3-4 and a nested boxed lambda that captures implicitly: `E_CLOSURE_CALL_ONCE` at the
  consuming expression; case 5 accepted. Cases 1-2 (intrinsic operands) follow the ruling: the same error, or the
  type checker's `use move a`.
- The implicit slots: a `Callback0` parameter, a struct field, a typed binding, a return, an `Fn0`-bounded parameter
  (`run_once` cases 4, 5, 14), with the note naming the slot.
- A second call of a `CallbackOnce0`: `use after move`, with the new note; the same for a `CallbackOnceThrow0`; the
  same when the first call is written `(move cb).call()`.
- Generic dispatch: `f.call() * 10 + f.call()` under only `F is core.FnOnce0<Int>`, in three programs: instantiated
  with a function value, with a repeatable `core.Callback0`, with a `core.CallbackOnce0`. Each is rejected with
  `use after move of 'f'`, reported once. The same generic function taken from a package
  (`pkg_test_helpers._build_signed_stdlib`), all three kinds of value.
- **A bound call and a call consumed by type in one body.** `both<F>(f: F, cb: core.CallbackOnce0<Int>)` with
  `F is core.FnOnce0<Int>`: `f.call() + f.call() + cb.call()` is rejected at the second `f.call()`;
  `f.call() + cb.call() + cb.call()` at the second `cb.call()`. Each instantiated with a function value, a `Callback0`
  and a `CallbackOnce0`; each defined in the program, and taken from a package.
- **A missing bound record, in one build.** The `both` body with one call of each kind, built with a test hook that
  makes one of the two rewriters rebuild the call without the field (one test per rewriter): the build stops with the
  internal error that names the function and the numbers 1 and 0. It must not compile.
- **A missing bound record, through a package.** The package that holds `both` is built normally, its payload is
  decoded, the field is removed from the bound call while `consuming_bound_calls` stays 1, and the payload is encoded
  again: the consumer stops with the same internal error, naming the package. The opposite tamper, the number set to
  0 with the record present, stops as well. The untampered package builds and runs (the positive below).
- **An argument that replaces the receiver of a consuming call** (the hold): with a `core.CallbackOnce1<Int, Int>`,
  `cb.call(match flag { true => { cb = make_once1(); 1 }, false => { 2 } })` and the same with `(move cb).call(..)`,
  each for a local, a parameter and an owned mutable capture; and the bound-call forms `fn_once_argument_reassigns`,
  `_moved` and `_capture`. Expected in all: `cannot write to .. while it is borrowed`, with the note at the receiver.
  The same when the argument takes `&mut cb`, calls `mem.replace(cb, ..)`, or holds a closure that captures `cb`.
- **The two callback families in the resolver.** For arities 0, 1 and 6, and for the throwing and the non-throwing
  constructors: `val a: core.Callback1<Int, Int> = core.callback_once1(..)` is a type mismatch that names both
  interface types (the constructor built the call-once interface, and nothing converts back); a second call of
  `core.callback_once1(..)` bound to an untyped `val` is `use after move`, while two calls of `core.callback1(..)` in
  the same program compile; a bare lambda given to a `core.CallbackOnce1` parameter is wrapped as call-once (the
  callee's second call is `use after move`); an overload pair that differs only in once/many, given a bare lambda:
  `no matching overload`; a `CallbackOnce1` value given to an `F is core.Fn1` parameter, and a `CallbackOnceThrow1`
  value to `F is core.FnThrow1`: the bound is not satisfied; a throwing lambda in a non-throwing call-once slot: the
  existing throw-mismatch diagnostic.
- Conversion needs `move`: `conc.spawn(cb)` and `core.callback_once0(cb)` with a named `Callback0`: `cannot copy 'cb'
  .. (use move cb)`. A use of `cb` after `conc.spawn(move cb)` and after `core.callback_once0(move cb)`:
  `use after move of 'cb'` (`named_callback_bare_argument`, `named_callback_moved_then_used`).
- `core.callback_once0(J(n = 5))` with a user type that implements `core.Callback0`: rejected, `J` is not `FnOnce0`.
- `cb.call()` through `&CallbackOnce0<Int>`: `E_CALLBACK_ONCE_BY_REF`. `h.cb.call()` on a field:
  `E_CALLBACK_ONCE_PROJECTED`.
- A `CallbackOnce0` given where a `Callback0` is required: type mismatch, no conversion.
- `implement core.CallbackOnce0<Int> for J`, and `self: Self` in a user interface: rejected with their messages.
- One body in a generic function instantiated twice: one error.
- If `spawn_cb` is removed: `conc.spawn_cb(..)` is an unknown name.

**Jobs 1 and 2, positive, compile and run** (Rule 3: every acceptance has a run companion). Every environment holds
one capture the body moves out and a second, live, destructible capture; "each value destroyed once" includes both.

- `run_once` cases 1-13 with `callback_once0` where the body moves: same exit codes, each value destroyed once.
- The consuming call in place, with a `CallbackOnce0` built by a function (`make_once`): a named local (`cb.call()`
  and `(move cb).call()`); a parameter; a capture of an outer call-once callback; the same spawned; nested and
  spawned; a callback that really throws; a later argument that throws before the call (the callback never runs and
  is released by its scope). Each value destroyed once. These are the shapes of `consumed_receiver_env` with the new
  type.
- A temporary receiver: `make_once().call()`; the same when the callback throws and when a later argument throws; in
  a loop body, three iterations; before `break` and `continue`; a method inherited from a parent interface; a small
  environment (stored inline) and a large one (boxed). Each value destroyed once.
- An assignment after a consuming call has returned: `cb.call(); cb = make_once(); cb.call();` runs both, each value
  destroyed once; for a local, a parameter and an owned capture, and in the bound form `fn_once_reassign_after_call`.
  The destructor count needs Job 0c (a local, a parameter) and Job 0b (a capture).
- A throwing argument (`fn_once_argument_throws`, and the same with a `CallbackOnce1`): out of the function, the
  callback is released once and never runs; inside `try`, the handler assigns the place and calls the new callback,
  and the first callback is released once and never runs. Both spellings of the call.
- **The two callback families, same arity, compile and run.** For arities 0, 1 and 6: `core.callbackN(..)` called
  twice and `core.callback_onceN(..)` called once, and the throwing pair; a bare lambda given to a function with a
  `core.Callback1` parameter and to one with a `core.CallbackOnce1` parameter (the implicit wrap), where the first
  callee calls twice and the second once, and the throwing pair `CallbackThrow1` / `CallbackOnceThrow1`; a capturing
  lambda given to `F is core.Fn1`, `F is core.FnOnce1`, `F is core.FnThrow1` and `F is core.FnOnceThrow1`. In every
  case the test asserts the interface that was built: the emitted IR names the constructor's interface type, as the
  existing observation of `run_once` does for `once__inst__..(%DriftIface %f)`, and a call-once body is accepted in
  the once slot and rejected in the many slot of the same arity.
- A bound call and a call consumed by type in one body: `both` with `f.call() + cb.call()`, defined in the program and
  taken from a package, with the three kinds of value for `f`: runs, each value destroyed once.
- `conc.spawn(core.callback_once0(..))` and the bare-lambda form, joined: the value arrives, each value destroyed
  once. The same with a body that throws inside the task. The same through `conc.spawn_cb` while it exists.
- Never run, without the runtime: a `CallbackOnce0` that is a local value and is dropped uncalled (the shape of
  `run_once` cases 2 and 9): each value destroyed once.
- Never run, through the runtime, one test per path of the table in section 5; none of these was run for this design.
  A spawned `CallbackOnce0` whose environment holds a destructible capture and whose body would set a flag:
  cancelled before a worker takes it (an executor with one worker that is kept busy, then `cancel`, then release the
  worker); cancelled at the moment of starting; still queued when the executor shuts down; still queued when the
  executor is destroyed; a failed submit (submit to an executor that is already shut down); a cancel on a task without
  an executor. Expected in each: the body did not run, the capture's destructor ran once. Where the existing runtime
  tests already drive a path with a C callback (`lang/tests/runtime/`), the new test reuses their set-up.
- **Parked at process exit, after entry** (`parked_at_exit`): a spawned call-once closure reports that it has started
  and parks; `main` waits for the report and returns. Three forms: the closure given to `conc.spawn` directly; an
  outer call-once closure that calls the captured inner one with `inner.call()`; the same with `(move inner).call()`.
  Expected in all three: the live capture's destructor runs exactly once during process exit, and the process ends
  with exit code 0. The destructor cannot print through `std.console` that late. It must not end the process either:
  a destructor that exits shows only that it was entered, and it cuts off the rest of the release. So it makes one
  non-terminating write, as the probe does (`putchar` of one character, flushed by libc after the exit handlers; or
  `write(2, ..)`), returns, and the test counts the characters: exactly one. For a deterministic parked state compare
  the runtime test
  `lang/tests/runtime/exec_submit_after_destroy_test.c` 207-226, which waits for `DRIFT_VT_PARKED`; the Drift program
  waits for the task's message and then sleeps briefly. The existing blocked-receive test only asserts a clean exit
  (`lang/tests/driver/test_cb_env_destructible_capture_flags.py` 332-334).
- `core.callback_once0(move cb)` from a named `Callback0`, `core.callback_once0(make_cb())` from a temporary, and the
  two-step form from a user type that implements `Callback0`: runs, each value destroyed once.
- Generic dispatch: one call under `F is core.FnOnce0<Int>` with the three kinds of value; the control with two calls
  under `F is core.Fn0<Int>` with a function value and a repeatable callback (`fn_once_single_call`); one function
  value given to an `Fn0`-bounded and to an `FnOnce0`-bounded function in one program (the wrapper symbol).
- Controls that must stay call-many: `called_twice` 10-12; `test_borrowcheck_lambda_bodies.py`'s
  `move_capture_borrowed_called_twice` and `move_capture_matched_by_reference_twice`.
- The package build: one negative and one positive, since the stdlib's signatures and the marks of generic bodies
  reach the consumer through package content.

**Unit tests**, `lang/tests/borrow_checker/`: `capture_moves` is filled for explicit, by-value-match, by-value
receiver, `throw`, nested-capture and consuming-call moves of a `move` capture and of a `share` capture; empty for a
`copy` capture, a parameter, a local, a Copy receiver. Handler entry state after a move in a `try` body: the moved
root is there and the hold of an abandoned call is not.

**Unit tests for the transport and the tables** (no compile of a program):

- Each rewriter, `BorrowMaterializeRewriter` and `PlaceCanonicalizeRewriter`, run on a block with a method call whose
  `consumes_receiver` is `"bound"`, and again with `"type"`: the rebuilt call has the same value. One of the inputs
  makes the rewriter emit a prefix for the call (a borrowed temporary as an argument), so that the rebuilt node is
  really a new one.
- The package encoder and decoder: `"bound"` survives a round trip, `"type"` comes back as `None`.
- The resolver's tables: the 28 kinds map to 28 different constructor names and 28 different interface names, and
  each forward table is the inverse of its reverse table. This is the collision of section 3, pinned directly.
- The solver's pairs: the table of section 3, cell by cell.

**e2e cases:** `callback_once_spawn_move_capture` (positive, with a destructor), `callback_call_once_rejected`
(negative), and the three rewritten cases of fix C.

**Existing tests to run** next to the gate: every file of section 6, plus
`lang/tests/driver/test_nested_boxed_callback_captures.py`, `test_share_capture_diagnostics.py`,
`test_uninvoked_stored_lambda.py`, `test_pkg_hidden_lambda_construct_iface.py`, `test_intrinsic_call_contract.py`,
`test_owned_temp_materialization_audit.py`, `test_match_consume_and_arm_call_gate.py`,
`test_registry_arc_parked_vt_leak.py`, `lang/tests/borrow_checker/`, and the e2e cases named in section 6.

**For the owner** (workers do not run these lanes). Destructor counts show that a drop ran; only these lanes show that
the environment's memory was returned and not returned twice. Job 0b puts its programs in a new
`lang/tests/memcheck/test_owned_capture_single_storage.py`; Jobs 1 and 2 put their positive programs, including the
three parked-at-exit forms with the non-terminating destructor (so that the release runs to its end under the tool)
and the never-run runtime paths, in a new `lang/tests/memcheck/test_callback_once_env_drop.py` (valgrind, like
`test_lambda_body_moves.py`), and add one test to the driver file that compiles them with
`--sanitize=address,undefined`, like `test_receiver_unjoined_exit_clean_asan` in
`test_cb_env_destructible_capture_flags.py`. The new file names are proposals; the commands are of this shape:

```sh
PYTHONPATH=. .venv/bin/python3 -m pytest -v lang/tests/memcheck/test_owned_capture_single_storage.py lang/tests/memcheck/test_interface_local_assign.py lang/tests/memcheck/test_callback_once_env_drop.py lang/tests/memcheck/test_spawn_cb_move_capture_zero_back.py lang/tests/memcheck/test_lambda_body_moves.py
PYTHONPATH=. .venv/bin/python3 -m pytest -v lang/tests/driver/test_callback_call_once.py lang/tests/driver/test_cb_env_destructible_capture_flags.py lang/tests/driver/test_registry_arc_parked_vt_leak.py
DRIFT_ASAN=1 PYTHONPATH=. .venv/bin/python3 lang/tests/codegen/e2e/runner.py --summarize callback_once_spawn_move_capture callback_move_capture_nested_callback owned_field_read_destroyed_once
```

What they must show: no leak and no invalid free when a callback is consumed in place (direct, nested, spawned), when
the consumed callback throws, when a later argument throws before the call, when the callback is never called, when
it was converted from a `Callback0`, when its task never starts on each runtime path, when its task is parked at
process exit (with the destructor that returns), when a `share` capture was moved out, when a capture was moved and
assigned again, and when a variable that holds a callback is assigned, before a call and after a consuming call.

## 9. Refactor triggers

Whole registry read (`doc/refactor_triggers.md`). These are proposed rulings; each implementation Job records its own.

| Entry | Ruling for this design | Why |
|---|---|---|
| Consolidate borrow-checker walkers | does not fire | No new walker and no new escape rule. The checker's two existing move functions record into a result field |
| Carry implicit-move classification structurally | **fires, in Job 0b** | The entry's sharpened condition (2026-07-13, lines 484-488) fires "if (a) any second implicit-consume position is added or discovered, or (b) another capture-slot mis-route is found at any consume site". Both hold. (b): X2 (by-value receiver), the consume intrinsics of the open finding, and X1 (`share` capture) are three capture-slot mis-routes at consume sites, each a compiler crash (Observed). (a): the by-value receiver, the intrinsic operands and the `throw` operand are implicit-consume positions besides the match scrutinee (section 2), and this design adds the consuming callback call. So Job 0b's deliverable is the structural form: every accepted consume that transfers a value reaches lowering as a move node. The consuming callback call is the one consume that is not a transfer: it leaves the value in place, has no move node, and is carried by the record on the call node (sections 4 and 8). The first version of this design left the ruling open; the sharpened text decides it |
| Add span / provenance to borrow-checker walkers | does not fire | No walker changes its return shape |
| Creation-site lifetime registration | does not fire for Jobs 0b, 1 and 2; to be re-checked in Job 0c | The owner of a temporary receiver is registered through the existing helper `_materialize_owned_temp`; a callback consumed in place keeps its owner. No cleanup rule changes there. Job 0c part 2 (X8) changes a release rule for named variables of interface type; its proposed ruling is in section 8 |
| String ownership-authoring conformance matrix | does not fire | No string lowering or cleanup rule changes |
| DMIR, `RawBuffer`, FFI-handle entries | do not fire | Unrelated subsystems |

## 10. Defects met while probing

Not caused by this finding. X1-X9 need findings of their own; I filed none, because the brief limits this Job to this
folder. Two more are open findings already. Jobs 0a, 0b and 0c (section 8) cover the ones that block the
implementation.

| | Defect | Evidence | Blocks |
|---|---|---|---|
| X1 | A `share` capture moved in the body of a boxed callback crashes the compiler: `RuntimeError: SSA: load before store for local 'a'` (`stage4/ssa.py`). 00P fixed only the twice-moved form, by rejecting it. The slot also has no live flag, so the obvious fix alone would run a user destructor on the emptied slot | Observed: `share_capture_moved`; `share_capture_user_destructor` with the prototype. Confirmed cause: `_move_from_callback_capture_slot` handles `MOVE` slots only (`hir_to_mir.py` 3929); flags are created for `MOVE` only (5915-5924) | Job 0b |
| X2 | A `move` capture consumed as a by-value method receiver, without `move`, in a boxed body crashes the compiler the same way. With `(move o).call()` it compiles and runs | Observed: `by_value_receiver_capture`. Inferred cause: the receiver is not routed through `_move_from_callback_capture_slot` | Job 0b |
| X3 | An assignment to an owned capture in a boxed callback is lost: `d = mk(d.n + 1); return d.n;` returns the old value, in the same call and in the next. After a move, the assignment does not refill the capture: a second move in the same call reads the emptied slot and a destructor runs on the zeroed value | Observed: `capture_write_lost` returns 11 twice, 23 expected; `reinit_in_call` returns 10 for 12 with three destructor runs. Confirmed: the write goes to a body local (`hir_to_mir.py` 9452-9503), reads and moves go to the environment | Job 0b (storage); `FnMutN` stays open |
| X4 | The interface-receiver error has no location: `<unknown location>: interface method 'run' must take self by reference` | Observed: `interface_by_value_self`. Confirmed: `span=None`, `type_checker.py` 1705 | no |
| X5 | `borrow_checker_pass.py` 67-71 lists only `callback0..2` and `callback_throw0..2` as wrapper names, while the table has arities 0-6 | Confirmed by reading; effect not measured | no |
| X6 | An interface value used as a temporary receiver of a borrowing method is never released: `(move cb).call()` and `make_cb().call()` leak the callback's environment; when a later argument throws, the captures are never destroyed. The spec does not allow the form (§3.7) | Observed: `consumed_receiver_env` cases 2, 3, 4, 6, 8, 10, 13. Confirmed: `_lower_iface_call` registers no cleanup (`hir_to_mir.py` 10956-11036) | no; waits for a ruling (section 7) |
| X7 | A boxed callback that moves a capture and assigns it again in a loop stops the compiler with an internal contract message shown as an ordinary error: `internal: destructible plan contract failure (drop_before_overwrite: PathDependent zero-storage-UNSAFE local without a drop flag ..)`, located in `stdlib/lang/atomic.drift` | Observed: `reinit_in_loop` case 1; the same loop in a function compiles and runs. Inferred cause: the stray body local of X3 | Job 0b |
| X8 | An assignment to a local or a parameter of interface type never releases the old value: `var cb = make_old(); cb = make_new();` runs the destructor of the first callback's capture never. A struct local is released | Observed: `assign_live_callback` cases 1-4 and 6, control case 5; `fn_once_reassign_after_call` and `fn_once_argument_throws` case 1 with the prototype. Cause not traced; Inferred: the per-function plan for a release before an overwrite does not cover a local of interface type | Job 0c part 2 |
| X9 | An argument of a call on an interface value may assign the receiver's place. The call then runs the value that was read before the argument. Harmless today only because of X8 (a local) and X3 (a capture): nothing is released by that assignment | Observed: `argument_reassigns_receiver` cases 1 and 3, `argument_reassigns_moved_receiver`. Confirmed: `_lower_iface_call` reads the receiver first (`hir_to_mir.py` 10963-10967); the receiver's loan is deferred until after the arguments (`borrow_checker_pass.py` 2500-2555) | Job 0c part 1 |
| open finding | `work/finding-use-after-move-across-try-edge`: a value moved inside `try` can be used in the handler | Observed again here: `catch_edge_second_call` | Job 0a |
| open finding | `work/finding-move-capture-consume-intrinsic-ice`: a move capture given bare to `mem.replace` or `core.drop_value` in a boxed lambda crashes the compiler | Confirmed in that folder; the prototype classifies both shapes (`implicit_consumes` cases 1 and 2) | no; waits for a ruling (section 7) |

## 11. Open questions for the owner

1. **Names.** `CallbackOnceN` / `callback_onceN` / `FnOnceN`, and for the throwing family `CallbackOnceThrowN` /
   `callback_once_throwN` / `FnOnceThrowN`. The alternative order is `CallbackThrowOnceN`.
2. **Copy-typed `move` captures** (case 9): call-once, with the fix `captures(copy k)`, as proposed? The Rust reading
   would call it call-many, but then the compiler must stop emptying the slot for Copy types.
3. **Implicit conversion** of a `CallbackN` value in a `CallbackOnceN` slot: accept as proposed (a named value still
   needs `move`), or require an explicit `core.callback_onceN(move cb)`? Without it, 62 `.drift` lines and 47 lines of
   Python test sources in tree change, and every downstream `spawn(core.callback0(..))`.
4. **`conc.spawn_cb`.** Remove it in Job 2 (recommended: it is documented as a compatibility alias, and the pre-1.0
   policy keeps none), or keep it with the new parameter type? Section 6 has the complete rename: 94 lines in 66
   files, the stdlib, two documents, one table row in the compiler, and where the `spawn_cb` positive then runs.
5. **The three e2e cases of fix C**: confirm that they may be rewritten as rejected-program cases.
6. **Release point of a consumed callback** (section 4). Proposed: the callback stays in its place and is released
   when the place's owner releases it: at the end of the scope for a local, with the environment for a capture. Rust
   releases the closure inside the call. An earlier release would need the call to empty the place, which is what
   loses the callback of a task parked at process exit.
7. **Spelling of a consuming call on a named callback.** `cb.call()` as proposed (§3.7: a by-value receiver on an
   lvalue consumes it), or must it be written `(move cb).call()` (one reading of §1.3)? The design supports both
   spellings with the same meaning; the question is only whether the bare one is an error.
8. **Assignment to an owned capture in a repeatable closure.** After Job 0b the assignment is kept in the environment
   and the next call sees it. Is such a closure acceptable as a `CallbackN`, whose `call` takes `&Self`, until
   `FnMutN` exists, or should the assignment be rejected in a call-many slot until then? One more argument for
   rejecting, found in the fourth revision (Inferred; not probed): once the assignment releases the old value, a
   repeatable closure that is entered again while one of its captured callbacks is running, and that assigns that
   capture in the inner call, releases a callback that is still executing. The hold of section 4 is static and sees
   only the caller's own arguments; it cannot see a second entry through `&Self`. Exclusive access during the call is
   what `FnMutN` would provide. A call-once closure cannot be entered again, so the question does not arise there.
9. **Two rulings on existing spec conflicts** (section 7): is a bare name that is not Copy a legal operand of a
   consume intrinsic, and is a borrowing method legal on a temporary receiver? Each answer decides how one existing
   defect is fixed; neither is needed for this finding.
10. **An argument that assigns the receiver of today's borrowing call** (X9; `cb.call(match .. { cb = other; 1 } ..)`
    with a `CallbackN`). Proposed: reject it, with the hold that a consuming call needs anyway; that is Rust's
    answer, and it rejects a program that compiles today. The alternative for the borrowing call only: lowering reads
    the receiver after the arguments, the program stays legal and calls the new callback. A consuming call needs the
    hold in either case. This is a question and not a spec conflict: I found no sentence in the spec that says when
    the borrow of a receiver begins relative to its arguments (line 211 fixes only their left-to-right order; §3.6 and
    §3.7 give the receiver's mode).

## Appendix A: programs

Each program is complete. `program <name>` of section 1 copies one out. In the multi-case programs the case number is
the argument count plus one.

### called_twice.drift

```drift
// Boxed closures that compile today. Cases 1-9 move out of a capture and are called again; 10-13 are controls.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn eati(k: Int) nothrow -> Int { return k; }
fn eats(s: String) nothrow -> Int { return s.byte_length(); }
fn mko() nothrow -> Optional<D> { return Optional::Some(mk(3)); }
fn yes(n: Int) nothrow -> Bool { return n > 0; }

// 1. the finding: moved once, called twice.
fn case1() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); return cb.call() * 10 + cb.call(); }
// 2. by-value `match` of a moved-in capture, called twice.
fn case2() nothrow -> Int { val o = mko(); val cb = core.callback0(| | captures(move o) nothrow -> Int => { match o { Some(d) => { return d.n; }, None => { return 9; } } }); return cb.call() * 10 + cb.call(); }
// 3. the capture is returned.
fn case3() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow -> D => { return move d; }); val a = cb.call(); val b = cb.call(); return a.n * 10 + b.n; }
// 4. moved on one path only.
fn case4() nothrow -> Int { val d = mk(1); val cb = core.callback1(|k: Int| captures(move d) nothrow => { if yes(k) { return eat(move d); } return 5; }); return cb.call(0) * 100 + cb.call(1) * 10 + cb.call(1); }
// 5. moved, then assigned again.
fn case5() nothrow -> Int { var d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { val a = eat(move d); d = mk(a + 1); return a; }); return cb.call() * 10 + cb.call(); }
// 6. moved on into a nested callback.
fn case6() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { val inner = core.callback0(| | captures(move d) nothrow => { return d.n; }); return inner.call(); }); return cb.call() * 10 + cb.call(); }
// 7. implicit capture, moved.
fn case7() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | nothrow => { return eat(move d); }); return cb.call() * 10 + cb.call(); }
// 8. throwing callback.
fn case8() nothrow -> Int { val d = mk(1); val cb = core.callback_throw0(| | captures(move d) => { return eat(move d); }); val a = try cb.call() catch { 7 }; val b = try cb.call() catch { 8 }; return a * 10 + b; }
// 9. an `Int` captured by `move` and moved: the second call reads 0.
fn case9() nothrow -> Int { val k = 7; val cb = core.callback0(| | captures(move k) nothrow => { return eati(move k); }); return cb.call() * 10 + cb.call(); }
// 10. control: an `Int` captured by `copy` and moved; each call has its own copy.
fn case10() nothrow -> Int { val k = 7; val cb = core.callback0(| | captures(copy k) nothrow => { return eati(move k); }); return cb.call() * 10 + cb.call(); }
// 11. control: a `String` captured by `copy` and moved.
fn case11() nothrow -> Int { val s = "ab" + "cd"; val cb = core.callback0(| | captures(copy s) nothrow => { return eats(move s); }); return cb.call() * 10 + cb.call(); }
// 12. control: by-value `match` of a Copy capture.
fn case12() nothrow -> Int { val o: Optional<Int> = Optional::Some(4); val cb = core.callback0(| | captures(copy o) nothrow -> Int => { match o { Some(v) => { return v; }, None => { return 9; } } }); return cb.call() * 10 + cb.call(); }
// 13. control: immediate lambda that moves its capture (valid, runs once).
fn case13() nothrow -> Int { val d = mk(6); return (| | captures(move d) nothrow => { return eat(move d); })(); }

fn pick(n: Int) nothrow -> Int {
	if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } if n == 4 { return case4(); } if n == 5 { return case5(); }
	if n == 6 { return case6(); } if n == 7 { return case7(); } if n == 8 { return case8(); } if n == 9 { return case9(); } if n == 10 { return case10(); }
	if n == 11 { return case11(); } if n == 12 { return case12(); }
	return case13();
}
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### run_once.drift

```drift
// Closures that move out of a capture and run at most once. Valid programs; the design keeps them valid.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn twice<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return f.call() * 10 + f.call(); }
fn once<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return f.call(); }
fn takes(cb: core.Callback0<Int>) nothrow -> Int { return cb.call(); }
struct Holder { pub cb: core.Callback0<Int> }
struct Once0<R> { cb: core.Callback0<R> }
implement<R> Once0<R> { pub fn call(self: Once0<R>) nothrow -> R { return self.cb.call(); } }
fn once0<R>(var cb: core.Callback0<R>) nothrow -> Once0<R> { return Once0<type R>(cb = move cb); }
fn make_cb(d: D) nothrow -> core.Callback0<Int> { return core.callback0(| | captures(move d) nothrow => { return eat(move d); }); }

// 1. boxed, called once.
fn case1() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); return cb.call(); }
// 2. boxed, never called: the environment drops the capture.
fn case2() nothrow -> Int { val d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); return 7; }
// 3. conc.spawn, implicit wrap.
fn case3() nothrow -> Int { val d = mk(4); var vt = conc.spawn(| | captures(move d) nothrow => { return eat(move d); }); match vt.join() { Ok(v) => { return v; }, Err(e) => { return 1; } } }
// 4. passed to an Fn-bounded parameter that calls it once.
fn case4() nothrow -> Int { val d = mk(1); return once(| | captures(move d) nothrow => { return eat(move d); }); }
// 5. passed to a Callback0 parameter that calls it once.
fn case5() nothrow -> Int { val d = mk(1); return takes(| | captures(move d) nothrow => { return eat(move d); }); }
// 6. rvalue receiver: a function result called at once.
fn case6() nothrow -> Int { return make_cb(mk(2)).call(); }
// 7. `(move cb).call()`.
fn case7() nothrow -> Int { val cb = make_cb(mk(3)); return (move cb).call(); }
// 8. the spawn-thunk shape: an outer callback consumes an inner callback that it captured by move.
fn case8() nothrow -> Int { val d = mk(4); val inner = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); val outer = core.callback0(| | captures(move inner) nothrow => { return (move inner).call(); }); return outer.call(); }
// 9. as 8, never called: the inner callback and its capture are dropped with the outer environment.
fn case9() nothrow -> Int { val d = mk(4); val inner = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); val outer = core.callback0(| | captures(move inner) nothrow => { return (move inner).call(); }); return 9; }
// 10. throwing callback consumed through an rvalue receiver.
fn case10() nothrow -> Int { val d = mk(6); val cb = core.callback_throw0(| | captures(move d) => { return eat(move d); }); return try (move cb).call() catch { 1 }; }
// 11. a struct wrapper whose `call` takes `self` by value, called once.
fn case11() nothrow -> Int { val d = mk(1); val o = once0(core.callback0(| | captures(move d) nothrow => { return eat(move d); })); return o.call(); }
// 12. the wrapper, never called.
fn case12() nothrow -> Int { val d = mk(1); val o = once0(core.callback0(| | captures(move d) nothrow => { return eat(move d); })); return 7; }
// 13. moved, assigned again, called once: both values are destroyed once.
fn case13() nothrow -> Int { var d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { val a = eat(move d); d = mk(a + 1); return a; }); return cb.call(); }
// 14. the closures of 4 and 5 handed to code that calls twice (the hole in the generic and the implicit-wrap paths).
fn case14() nothrow -> Int { val d = mk(1); val h = Holder(cb = | | captures(move d) nothrow => { return eat(move d); }); val e = mk(2); return h.cb.call() * 10 + h.cb.call() + twice(| | captures(move e) nothrow => { return eat(move e); }) * 100; }

fn pick(n: Int) nothrow -> Int {
	if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } if n == 4 { return case4(); } if n == 5 { return case5(); }
	if n == 6 { return case6(); } if n == 7 { return case7(); } if n == 8 { return case8(); } if n == 9 { return case9(); } if n == 10 { return case10(); }
	if n == 11 { return case11(); } if n == 12 { return case12(); } if n == 13 { return case13(); }
	return case14();
}
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### second_call_wrapper.drift

```drift
// A by-value `self` makes the second call an error today.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
struct Once0<R> { cb: core.Callback0<R> }
implement<R> Once0<R> { pub fn call(self: Once0<R>) nothrow -> R { return self.cb.call(); } }
fn once0<R>(var cb: core.Callback0<R>) nothrow -> Once0<R> { return Once0<type R>(cb = move cb); }
pub fn main() nothrow -> Int { val d = mk(1); val o = once0(core.callback0(| | captures(move d) nothrow => { return eat(move d); })); return o.call() * 10 + o.call(); }
```

### call_through_reference.drift

```drift
// A by-value `self` cannot be called through a reference.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
struct Once0<R> { cb: core.Callback0<R> }
implement<R> Once0<R> { pub fn call(self: Once0<R>) nothrow -> R { return self.cb.call(); } }
fn once0<R>(var cb: core.Callback0<R>) nothrow -> Once0<R> { return Once0<type R>(cb = move cb); }
fn run(o: &Once0<Int>) nothrow -> Int { return o.call(); }
pub fn main() nothrow -> Int { val d = mk(1); val o = once0(core.callback0(| | captures(move d) nothrow => { return eat(move d); })); return run(o); }
```

### moved_receiver_then_use.drift

```drift
// `(move cb).call()` consumes a Callback0 today; a later use is an error.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
pub fn main() nothrow -> Int { val d = mk(3); val cb = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); val a = (move cb).call(); return a * 10 + cb.call(); }
```

### trait_by_value_self.drift

```drift
// A trait method with `self` by value, called twice on a generic value: rejected today.
module main;
import std.core as core;
use trait Once;
struct D { pub n: Int, pub s: String }
trait Once { fn run(self: Self) nothrow -> Int; }
struct J { pub d: D }
implement Once for J { pub fn run(self: J) nothrow -> Int { return self.d.n; } }
fn go<T>(t: T) nothrow -> Int require T is Once { return t.run() * 10 + t.run(); }
pub fn main() nothrow -> Int { return go(J(d = D(n = 5, s = "a" + "b"))); }
```

### interface_by_value_self.drift

```drift
// An interface method with `self` by value: rejected today.
module main;
interface Once { fn run(self: Self) nothrow -> Int; }
struct J { pub n: Int }
implement Once for J { pub fn run(self: J) nothrow -> Int { return self.n; } }
pub fn main() nothrow -> Int { val j: Once = J(n = 5); return j.run(); }
```

### fn_once_bound.drift

```drift
// `FnOnce0` does not exist.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn once<F>(f: F) nothrow -> Int require F is core.FnOnce0<Int> { return f.call(); }
pub fn main() nothrow -> Int { val d = mk(1); return once(| | captures(move d) nothrow => { return eat(move d); }); }
```

### fn_mut_bound.drift

```drift
// `FnMut1` does not exist.
module main;
import std.core as core;
fn acc<F>(f: &mut F) nothrow -> Int require F is core.FnMut1<Int, Int> { return f.call(1); }
pub fn main() nothrow -> Int { return 0; }
```

### projected_move.drift

```drift
// A move of a field of a capture: rejected today (no partial moves).
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
struct W { pub inner: D, pub k: Int }
pub fn main() nothrow -> Int { val w = W(inner = mk(1), k = 2); val cb = core.callback0(| | captures(move w) nothrow => { return eat(move w.inner); }); return cb.call(); }
```

### share_capture_moved.drift

```drift
// Defect X1: a `share` capture moved in a boxed body crashes the compiler. Called once.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn eata(a: conc.Arc<Int>) nothrow -> Int { return *a.get(); }
pub fn main() nothrow -> Int { val a = conc.arc(4); val cb = core.callback0(| | captures(share a) nothrow => { return eata(move a); }); return cb.call(); }
```

### by_value_receiver_capture.drift

```drift
// Defect X2: a capture consumed as a by-value method receiver, without `move`, crashes the compiler.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
struct Once0<R> { cb: core.Callback0<R> }
implement<R> Once0<R> { pub fn call(self: Once0<R>) nothrow -> R { return self.cb.call(); } }
fn once0<R>(var cb: core.Callback0<R>) nothrow -> Once0<R> { return Once0<type R>(cb = move cb); }
pub fn main() nothrow -> Int { val d = mk(4); val o = once0(core.callback0(| | captures(move d) nothrow => { return eat(move d); })); var vt = conc.spawn(| | captures(move o) nothrow => { return o.call(); }); match vt.join() { Ok(v) => { return v; }, Err(e) => { return 1; } } }
```

### capture_write_lost.drift

```drift
// Defect X3: an assignment to a capture of a boxed callback is lost. Expected 23 and 23.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn case1() nothrow -> Int { var d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { d = mk(d.n + 1); return d.n; }); val a = cb.call(); val b = cb.call(); return a * 10 + b; }
fn case2() nothrow -> Int { var k = 1; val cb = core.callback0(| | captures(move k) nothrow => { k = k + 1; return k; }); val a = cb.call(); val b = cb.call(); return a * 10 + b; }
pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return case1(); } return case2(); }
```

### user_callback_impl.drift

```drift
// A user type can implement a callback interface today.
module main;
import std.core as core;
struct J { pub n: Int }
implement core.Callback0<Int> for J { pub fn call(self: &J) nothrow -> Int { return self.n; } }
fn run(cb: core.Callback0<Int>) nothrow -> Int { return cb.call(); }
pub fn main() nothrow -> Int { val j: core.Callback0<Int> = J(n = 5); return run(move j); }
```

### consumed_receiver_env.drift

```drift
// Who releases the environment of a callback that is consumed as a moved receiver? Each environment holds `d`, which
// the body moves out, and `k`, which the body only reads. "destroy K" is printed when the environment is released.
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy D"); } }
struct K { pub n: Int, pub s: String }
implement core.Destructible for K { fn destroy(self: K) nothrow -> Void { console.println("destroy K"); } }
pub error Failed { note: String }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn mkk(n: Int) nothrow -> K { return K(n = n, s = "cc" + "dd"); }
fn eat(d: D) nothrow -> Int { return d.n; }
fn boom(b: Bool) -> Int { if b { throw Failed(note = "x"); } return 0; }
fn make_cb(n: Int) nothrow -> core.Callback0<Int> { val d = mk(n); val k = mkk(2); return core.callback0(| | captures(move d, move k) nothrow => { return eat(move d) + k.n; }); }
fn make_cb1(n: Int) nothrow -> core.Callback1<Int, Int> { val d = mk(n); val k = mkk(2); return core.callback1(|a: Int| captures(move d, move k) nothrow => { return eat(move d) + k.n + a; }); }
fn make_throwing(n: Int) nothrow -> core.CallbackThrow0<Int> { val d = mk(n); val k = mkk(2); return core.callback_throw0(| | captures(move d, move k) => { val a = eat(move d); return a + k.n + boom(true); }); }
struct Once0<R> { cb: core.Callback0<R> }
implement<R> Once0<R> { pub fn call(self: Once0<R>) nothrow -> R { return self.cb.call(); } }
fn late_arg(cb: core.Callback1<Int, Int>) -> Int { return (move cb).call(boom(true)); }
fn late_arg_local(cb: core.Callback1<Int, Int>) -> Int { val mine = move cb; return mine.call(boom(true)); }

// 1. control: a named callback, called once, released at the end of its scope.
fn case1() nothrow -> Int { val cb = make_cb(1); return cb.call(); }
// 2. `(move cb).call()`.
fn case2() nothrow -> Int { val cb = make_cb(1); return (move cb).call(); }
// 3. a function result called at once.
fn case3() nothrow -> Int { return make_cb(1).call(); }
// 4. an outer callback consumes the inner one it captured by move; the outer one is a named local.
fn case4() nothrow -> Int { val inner = make_cb(1); val outer = core.callback0(| | captures(move inner) nothrow => { return (move inner).call(); }); return outer.call(); }
// 5. control for 4: the outer callback calls the captured inner one in place (today's stdlib thunk).
fn case5() nothrow -> Int { val inner = make_cb(1); val outer = core.callback0(| | captures(move inner) nothrow => { return inner.call(); }); return outer.call(); }
// 6. spawned: the task consumes a callback it captured by move.
fn case6() nothrow -> Int { val inner = make_cb(1); var vt = conc.spawn(| | captures(move inner) nothrow => { return (move inner).call(); }); match vt.join() { Ok(v) => { return v; }, Err(e) => { return 90; } } }
// 7. control for 6: the callback is given to spawn directly.
fn case7() nothrow -> Int { val inner = make_cb(1); var vt = conc.spawn(move inner); match vt.join() { Ok(v) => { return v; }, Err(e) => { return 90; } } }
// 8. the consumed callback throws.
fn case8() nothrow -> Int { val cb = make_throwing(1); return try (move cb).call() catch { 8 }; }
// 9. control for 8: a named throwing callback.
fn case9() nothrow -> Int { val cb = make_throwing(1); return try cb.call() catch { 9 }; }
// 10. a later argument throws after the receiver was moved; the callback never runs.
fn case10() nothrow -> Int { return try late_arg(make_cb1(1)) catch { 10 }; }
// 11. control for 10: the receiver is a named local.
fn case11() nothrow -> Int { return try late_arg_local(make_cb1(1)) catch { 11 }; }
// 12. a struct wrapper with a by-value `call`.
fn case12() nothrow -> Int { val o = Once0<type Int>(cb = make_cb(1)); return o.call(); }
// 13. nested and spawned: the task consumes an outer callback that consumes an inner one.
fn case13() nothrow -> Int { val inner = make_cb(1); val outer = core.callback0(| | captures(move inner) nothrow => { return (move inner).call(); }); var vt = conc.spawn(| | captures(move outer) nothrow => { return (move outer).call(); }); match vt.join() { Ok(v) => { return v; }, Err(e) => { return 90; } } }

fn pick(n: Int) nothrow -> Int {
	if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } if n == 4 { return case4(); } if n == 5 { return case5(); }
	if n == 6 { return case6(); } if n == 7 { return case7(); } if n == 8 { return case8(); } if n == 9 { return case9(); } if n == 10 { return case10(); }
	if n == 11 { return case11(); } if n == 12 { return case12(); }
	return case13();
}
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### catch_edge_second_call.drift

```drift
// A value consumed inside `try` and used again in the handler. `Once` stands for a call-once callback: its `call` takes
// `self` by value. All four functions compile today.
module main;
import std.core as core;
import std.console as console;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy D"); } }
pub error Failed { note: String }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn boom(b: Bool) -> Int { if b { throw Failed(note = "x"); } return 0; }
struct Once { d: D, fail: Bool }
implement Once { pub fn call(self: Once) -> Int { val n = self.d.n; if self.fail { throw Failed(note = "y"); } return n; } }
fn once(n: Int, fail: Bool) nothrow -> Once { return Once(d = mk(n), fail = fail); }

// 1. expression try; the call throws; the handler calls again.
fn case1() nothrow -> Int { val o = once(3, true); return try o.call() catch { try o.call() catch { 50 } }; }
// 2. expression try; the call succeeds, a later operation throws; the handler calls again.
fn case2() nothrow -> Int { val o = once(3, false); return try (o.call() + boom(true)) catch { try o.call() catch { 50 } }; }
// 3. statement try; the call throws; the handler calls again.
fn case3() nothrow -> Int { val o = once(3, true); try { val a = o.call(); return a; } catch { return try o.call() catch { 50 }; } return 0; }
// 4. statement try; the call succeeds, a later operation throws; the handler calls again.
fn case4() nothrow -> Int { val o = once(3, false); try { val a = o.call(); val b = boom(true); return a + b; } catch { return try o.call() catch { 50 }; } return 0; }

fn pick(n: Int) nothrow -> Int { if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } return case4(); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### bound_uninstantiated.drift

```drift
// A by-value `self` method called twice through a trait bound, in a generic function that nobody instantiates.
module main;
import std.core as core;
pub trait Tr { fn run(self: Self) nothrow -> Int; }
use trait Tr;
fn twice<T>(t: T) nothrow -> Int require T is Tr { return t.run() * 10 + t.run(); }
pub fn main() nothrow -> Int { return 5; }
```

### moved_receiver_under_fn_bound.drift

```drift
// `(move f).call()` in a generic function bounded by Fn0, instantiated with a function value and with a callback.
module main;
import std.core as core;
import std.console as console;
struct K { pub n: Int, pub s: String }
implement core.Destructible for K { fn destroy(self: K) nothrow -> Void { console.println("destroy K"); } }
fn mkk(n: Int) nothrow -> K { return K(n = n, s = "cc" + "dd"); }
fn seven() nothrow -> Int { return 7; }
fn once<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return (move f).call(); }
fn case1() nothrow -> Int { return once(seven); }
fn case2() nothrow -> Int { val k = mkk(2); return once(| | captures(move k) nothrow => { return k.n; }); }
pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return case1(); } return case2(); }
```

### moved_receiver_twice_under_fn_bound.drift

```drift
// As above with a second `(move f).call()`: expected `use after move of 'f'` for every instantiation.
module main;
import std.core as core;
fn seven() nothrow -> Int { return 7; }
fn twice<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return (move f).call() * 10 + (move f).call(); }
pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return twice(seven); } return twice(| | nothrow => { return 3; }); }
```

### same_fn_value_two_generics.drift

```drift
// One function value given to two generic functions bounded by Fn0.
module main;
import std.core as core;
fn seven() nothrow -> Int { return 7; }
fn once<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return f.call(); }
fn twice<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return f.call() * 10 + f.call(); }
pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return once(seven); } return twice(seven); }
```

### implicit_consumes.drift

```drift
// Boxed closures whose body consumes an owned capture without the word `move`. Cases 1-4 consume; 5 does not.
module main;
import std.core as core;
import std.mem as mem;
import std.console as console;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy D"); } }
struct C { pub n: Int }
implement core.Copy for C {}
implement C { pub fn get(self: C) nothrow -> Int { return self.n; } }
struct Once { d: D }
implement Once { pub fn call(self: Once) nothrow -> Int { return self.d.n; } }
pub error Failed { note: String }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }

// 1. the operand of core.drop_value.
fn case1() nothrow -> Int { val a = mk(1); val cb = core.callback0(| | captures(move a) nothrow => { core.drop_value(a); return 1; }); return cb.call(); }
// 2. the new value of mem.replace.
fn case2() nothrow -> Int { val a = mk(2); val cb = core.callback0(| | captures(move a) nothrow => { var g = mk(5); val old = mem.replace(g, a); return old.n; }); return cb.call(); }
// 3. the receiver of a method that takes `self` by value.
fn case3() nothrow -> Int { val o = Once(d = mk(3)); val cb = core.callback0(| | captures(move o) nothrow => { return o.call(); }); return cb.call(); }
// 4. the operand of `throw`.
fn case4() nothrow -> Int { val e = Failed(note = "x" + "y"); val cb = core.callback_throw0(| | captures(move e) -> Int => { throw e; }); return try cb.call() catch { 4 }; }
// 5. control: a Copy receiver of a by-value method is copied, not moved.
fn case5() nothrow -> Int { val c = C(n = 5); val cb = core.callback0(| | captures(move c) nothrow => { return c.get(); }); return cb.call() * 10 + cb.call(); }

fn pick(n: Int) nothrow -> Int { if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } if n == 4 { return case4(); } return case5(); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### throw_capture.drift

```drift
// A boxed throwing closure that throws a captured error that is not Copy, and a Copy receiver control.
module main;
import std.core as core;
struct C { pub n: Int }
implement core.Copy for C {}
implement C { pub fn get(self: C) nothrow -> Int { return self.n; } }
pub error Failed { note: String }
fn case1() nothrow -> Int { val e = Failed(note = "x" + "y"); val cb = core.callback_throw0(| | captures(move e) -> Int => { throw e; }); val a = try cb.call() catch { 4 }; val b = try cb.call() catch { 5 }; return a * 10 + b; }
fn case2() nothrow -> Int { val c = C(n = 5); val cb = core.callback0(| | captures(move c) nothrow => { return c.get(); }); return cb.call() * 10 + cb.call(); }
pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return case1(); } return case2(); }
```

### fn_once_twice_fn_value.drift

```drift
// Two calls under `F is FnOnce0<Int>` only; instantiated with a function value.
module main;
import std.core as core;
fn seven() nothrow -> Int { return 7; }
fn twice<F>(f: F) nothrow -> Int require F is core.FnOnce0<Int> { return f.call() * 10 + f.call(); }
pub fn main() nothrow -> Int { return twice(seven); }
```

### fn_once_twice_callback.drift

```drift
// Two calls under `F is FnOnce0<Int>` only; instantiated with a repeatable callback.
module main;
import std.core as core;
fn twice<F>(f: F) nothrow -> Int require F is core.FnOnce0<Int> { return f.call() * 10 + f.call(); }
pub fn main() nothrow -> Int { val cb = core.callback0(| | nothrow => { return 3; }); return twice(move cb); }
```

### fn_once_single_call.drift

```drift
// One call under `F is FnOnce0<Int>`, and the positive control with two calls under `F is Fn0<Int>`.
module main;
import std.core as core;
import std.console as console;
struct K { pub n: Int, pub s: String }
implement core.Destructible for K { fn destroy(self: K) nothrow -> Void { console.println("destroy K"); } }
fn mkk(n: Int) nothrow -> K { return K(n = n, s = "cc" + "dd"); }
fn seven() nothrow -> Int { return 7; }
fn eight() nothrow -> Int { return 8; }
fn once<F>(f: F) nothrow -> Int require F is core.FnOnce0<Int> { return f.call(); }
fn twice<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return f.call() * 10 + f.call(); }
fn case1() nothrow -> Int { return once(seven); }
fn case2() nothrow -> Int { val k = mkk(2); val cb = core.callback0(| | captures(move k) nothrow => { return k.n; }); return once(move cb); }
fn case3() nothrow -> Int { return twice(eight); }
fn case4() nothrow -> Int { val k = mkk(2); val cb = core.callback0(| | captures(move k) nothrow => { return k.n; }); return twice(move cb); }
pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return case1(); } if argv.len == 2 { return case2(); } if argv.len == 3 { return case3(); } return case4(); }
```

### parked_at_exit.drift

```drift
// A started task that is parked when the process exits. Its callback keeps `k` alive and only reads it.
// Console output is not visible that late, so the destructor reports through libc: it writes one `K` to the C
// standard output and returns, so that the release it is part of runs to its end. libc flushes that buffer after the
// exit handlers. The number of `K` characters is the number of destructor runs: 1 means released once during process
// exit, 0 means not released. Compile with --allow-unsafe.
module main;
extern "C" fn putchar(c: Int32) nothrow -> Int32;
import std.core as core;
import std.console as console;
import std.concurrent as conc;

struct K { pub n: Int, pub s: String }
implement core.Destructible for K { fn destroy(self: K) nothrow -> Void { unsafe { val r = putchar(cast<Int32>(75)); } } }
fn mkk(n: Int) nothrow -> K { return K(n = n, s = "cc" + "dd"); }
// The callback reports that it has started, then sleeps for ten minutes.
fn make_parker(entered: conc.Sender<Int>) nothrow -> core.Callback0<Int> {
	val k = mkk(2);
	return core.callback0(| | captures(move k, move entered) nothrow => {
		match entered.send(1) { Ok(_) => {}, Err(_) => {} }
		match conc.sleep(conc.Duration(millis = 600000)) { Ok(_) => {}, Err(_) => {} }
		return k.n;
	});
}
// Wait until the task has started, give it time to park, then leave `main` without joining.
fn leave(var entered: conc.Receiver<Int>) nothrow -> Int {
	match entered.recv() { Ok(_) => {}, Err(_) => { return 91; } }
	match conc.sleep(conc.Duration(millis = 200)) { Ok(_) => {}, Err(_) => {} }
	console.println("main leaves");
	return 0;
}
// 1. the callback is given to spawn directly: the stdlib thunk calls it in place.
fn case1() nothrow -> Int { var h = conc.channel<type Int>(); val inner = make_parker(h.take_sender()); val vt = conc.spawn(move inner); return leave(h.take_receiver()); }
// 2. a task calls the callback it captured in place: `inner.call()`.
fn case2() nothrow -> Int { var h = conc.channel<type Int>(); val inner = make_parker(h.take_sender()); val vt = conc.spawn(| | captures(move inner) nothrow => { return inner.call(); }); return leave(h.take_receiver()); }
// 3. a task moves the callback out of its environment and calls it: `(move inner).call()`.
fn case3() nothrow -> Int { var h = conc.channel<type Int>(); val inner = make_parker(h.take_sender()); val vt = conc.spawn(| | captures(move inner) nothrow => { return (move inner).call(); }); return leave(h.take_receiver()); }

fn pick(n: Int) nothrow -> Int { if n == 1 { return case1(); } if n == 2 { return case2(); } return case3(); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### reinit_in_call.drift

```drift
// A moved capture that is assigned again and moved again within ONE call of the callback.
module main;
import std.core as core;
import std.console as console;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy D"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }

// 1. move, assign, move again. Expected: 12, and "destroy D" twice.
fn case1() nothrow -> Int { var d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { val a = eat(move d); d = mk(a + 1); return a * 10 + eat(move d); }); return cb.call(); }
// 2. control for 1: the same body in a function.
fn body1(var d: D) nothrow -> Int { val a = eat(move d); d = mk(a + 1); return a * 10 + eat(move d); }
fn case2() nothrow -> Int { return body1(mk(1)); }
// 3. move, assign, read (no second move). Expected: 12, and "destroy D" twice.
fn case3() nothrow -> Int { var d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { val a = eat(move d); d = mk(a + 1); return a * 10 + d.n; }); return cb.call(); }

fn pick(n: Int) nothrow -> Int { if n == 1 { return case1(); } if n == 2 { return case2(); } return case3(); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### reinit_in_loop.drift

```drift
// A moved capture that is assigned again and moved again in a loop, within one call of the callback.
module main;
import std.core as core;
import std.console as console;

struct D { pub n: Int, pub s: String }
implement core.Destructible for D { fn destroy(self: D) nothrow -> Void { console.println("destroy D"); } }
fn mk(n: Int) nothrow -> D { return D(n = n, s = "aa" + "bb"); }
fn eat(d: D) nothrow -> Int { return d.n; }

// 1. in a boxed callback. Expected: 7 (1, then 2, then 4), and "destroy D" four times.
fn case1() nothrow -> Int { var d = mk(1); val cb = core.callback0(| | captures(move d) nothrow => { var s = 0; var i = 0; while i < 3 { s = s + eat(move d); d = mk(s + 1); i = i + 1; } return s; }); return cb.call(); }
// 2. control: the same loop in a function.
fn body2(var d: D) nothrow -> Int { var s = 0; var i = 0; while i < 3 { s = s + eat(move d); d = mk(s + 1); i = i + 1; } return s; }
fn case2() nothrow -> Int { return body2(mk(1)); }

fn pick(n: Int) nothrow -> Int { if n == 1 { return case1(); } return case2(); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### share_capture_user_destructor.drift

```drift
// A `share` capture of a user type with a destructor, moved out in the body of a boxed callback.
// The original has tag 7; the second owner made by `share` has tag 107. The destructor reports a zeroed value.
module main;
import std.core as core;
import std.core.shareable as shareable;
import std.console as console;

struct Tok { pub tag: Int, pub s: String }
implement core.Destructible for Tok {
	fn destroy(self: Tok) nothrow -> Void {
		if self.tag == 7 { console.println("destroy original"); return; }
		if self.tag == 107 { console.println("destroy second owner"); return; }
		console.println("destroy ZEROED");
	}
}
implement shareable.Share for Tok { pub fn share(self: &Tok) nothrow -> Tok { return Tok(tag = self.tag + 100, s = "aa" + "bb"); } }
fn eat(t: Tok) nothrow -> Int { return t.tag; }
fn yes(n: Int) nothrow -> Bool { return n > 0; }

// 1. taken: the body moves the second owner out. Expected: 107; each owner destroyed once.
fn case1() nothrow -> Int { val t = Tok(tag = 7, s = "cc" + "dd"); val cb = core.callback0(| | captures(share t) nothrow => { return eat(move t); }); return cb.call(); }
// 2. not taken: the move is on a path that does not run. Expected: 5; each owner destroyed once.
fn case2() nothrow -> Int { val t = Tok(tag = 7, s = "cc" + "dd"); val cb = core.callback1(|k: Int| captures(share t) nothrow => { if yes(k) { return eat(move t); } return 5; }); return cb.call(0); }
// 3. never called. Expected: 3; each owner destroyed once.
fn case3() nothrow -> Int { val t = Tok(tag = 7, s = "cc" + "dd"); val cb = core.callback0(| | captures(share t) nothrow => { return eat(move t); }); return 3; }
// 4. control: the second owner is only read. Expected: 107; each owner destroyed once.
fn case4() nothrow -> Int { val t = Tok(tag = 7, s = "cc" + "dd"); val cb = core.callback0(| | captures(share t) nothrow => { return t.tag; }); return cb.call(); }

fn pick(n: Int) nothrow -> Int { if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } return case4(); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### named_callback_bare_argument.drift

```drift
// A named callback given bare to a by-value parameter. Expected today and after the change: an error that asks for `move cb`.
module main;
import std.core as core;
import std.concurrent as conc;
fn make() nothrow -> core.Callback0<Int> { return core.callback0(| | nothrow => { return 3; }); }
pub fn main() nothrow -> Int { val cb = make(); var vt = conc.spawn(cb); match vt.join() { Ok(v) => { return v; }, Err(e) => { return 90; } } }
```

### named_callback_moved_then_used.drift

```drift
// A named callback moved into a by-value parameter and used afterwards. Expected today and after the change: use after move.
module main;
import std.core as core;
import std.concurrent as conc;
fn make() nothrow -> core.Callback0<Int> { return core.callback0(| | nothrow => { return 3; }); }
pub fn main() nothrow -> Int { val cb = make(); var vt = conc.spawn(move cb); val again = cb.call(); match vt.join() { Ok(v) => { return v + again; }, Err(e) => { return 90; } } }
```

### argument_reassigns_receiver.drift

```drift
// An argument of the call assigns the place that holds the receiver. Today `call` borrows its receiver.
// The first callback owns an `Old`, the replacement owns a `New`; a body prints its name when it runs.
module main;
import std.core as core;
import std.console as console;

struct Old { pub n: Int, pub s: String }
implement core.Destructible for Old { fn destroy(self: Old) nothrow -> Void { console.println("destroy Old"); } }
struct New { pub n: Int, pub s: String }
implement core.Destructible for New { fn destroy(self: New) nothrow -> Void { console.println("destroy New"); } }
fn make_old() nothrow -> core.Callback1<Int, Int> { val k = Old(n = 1, s = "aa" + "bb"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("old body runs"); return k.n * 10 + a; }); }
fn make_new() nothrow -> core.Callback1<Int, Int> { val k = New(n = 9, s = "cc" + "dd"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("new body runs"); return k.n * 10 + a; }); }

// 1. a local receiver; the argument assigns it.
fn case1(flag: Bool) nothrow -> Int { var cb = make_old(); return cb.call(match flag { true => { cb = make_new(); 1 }, false => { 2 } }); }
// 3. the receiver is an owned capture of another callback; the argument assigns the capture.
fn case3(flag: Bool) nothrow -> Int { var cb = make_old(); val outer = core.callback0(| | captures(move cb, copy flag) nothrow => { return cb.call(match flag { true => { cb = make_new(); 1 }, false => { 2 } }); }); return outer.call(); }

fn pick(n: Int) nothrow -> Int { if n == 1 { return case1(true); } if n == 2 { return case1(false); } if n == 3 { return case3(true); } return case3(false); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### argument_reassigns_moved_receiver.drift

```drift
// The same with the receiver written `(move cb)`: the argument assigns `cb` after the move.
module main;
import std.core as core;
import std.console as console;

struct Old { pub n: Int, pub s: String }
implement core.Destructible for Old { fn destroy(self: Old) nothrow -> Void { console.println("destroy Old"); } }
struct New { pub n: Int, pub s: String }
implement core.Destructible for New { fn destroy(self: New) nothrow -> Void { console.println("destroy New"); } }
fn make_old() nothrow -> core.Callback1<Int, Int> { val k = Old(n = 1, s = "aa" + "bb"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("old body runs"); return k.n * 10 + a; }); }
fn make_new() nothrow -> core.Callback1<Int, Int> { val k = New(n = 9, s = "cc" + "dd"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("new body runs"); return k.n * 10 + a; }); }

fn case1(flag: Bool) nothrow -> Int { var cb = make_old(); return (move cb).call(match flag { true => { cb = make_new(); 1 }, false => { 2 } }); }
pub fn main(argv: Array<String>) nothrow -> Int { if argv.len == 1 { return case1(true); } return case1(false); }
```

### assign_live_callback.drift

```drift
// Does an assignment to a place that holds a live callback release the old callback?
module main;
import std.core as core;
import std.console as console;

struct Old { pub n: Int, pub s: String }
implement core.Destructible for Old { fn destroy(self: Old) nothrow -> Void { console.println("destroy Old"); } }
struct New { pub n: Int, pub s: String }
implement core.Destructible for New { fn destroy(self: New) nothrow -> Void { console.println("destroy New"); } }
fn make_old() nothrow -> core.Callback1<Int, Int> { val k = Old(n = 1, s = "aa" + "bb"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("old body runs"); return k.n * 10 + a; }); }
fn make_new() nothrow -> core.Callback1<Int, Int> { val k = New(n = 9, s = "cc" + "dd"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("new body runs"); return k.n * 10 + a; }); }

// 1. a local, assigned before any call.
fn case1() nothrow -> Int { var cb = make_old(); cb = make_new(); return cb.call(1); }
// 2. a parameter, assigned by a move from another parameter.
fn param(var f: core.Callback1<Int, Int>, g: core.Callback1<Int, Int>) nothrow -> Int { f = move g; return f.call(1); }
fn case2() nothrow -> Int { return param(make_old(), make_new()); }
// 3. a local, called, then assigned, then called.
fn case3() nothrow -> Int { var cb = make_old(); val a = cb.call(2); cb = make_new(); return a + cb.call(1); }
// 4. a local, assigned inside a match arm.
fn case4(flag: Bool) nothrow -> Int { var cb = make_old(); match flag { true => { cb = make_new(); }, false => {} } return cb.call(1); }
// 5. control: a struct local assigned again.
fn case5() nothrow -> Int { var d = Old(n = 1, s = "aa" + "bb"); d = Old(n = 2, s = "ee" + "ff"); return d.n; }
// 6. the same parameter shape inside a generic function.
fn gen<F>(var f: F, g: F) nothrow -> Int require F is core.Fn1<Int, Int> { f = move g; return f.call(1); }
fn case6() nothrow -> Int { return gen(make_old(), make_new()); }

fn pick(n: Int) nothrow -> Int { if n == 1 { return case1(); } if n == 2 { return case2(); } if n == 3 { return case3(); } if n == 4 { return case4(true); } if n == 5 { return case5(); } return case6(); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

### fn_once_argument_reassigns.drift

```drift
// A consuming call whose argument assigns the receiver's place. `f` holds the first callback (it owns an `Old`),
// `g` the replacement (it owns a `New`). Rejected with the hold; without it the first callback is replaced before it runs.
module main;
import std.core as core;
import std.console as console;

struct Old { pub n: Int, pub s: String }
implement core.Destructible for Old { fn destroy(self: Old) nothrow -> Void { console.println("destroy Old"); } }
struct New { pub n: Int, pub s: String }
implement core.Destructible for New { fn destroy(self: New) nothrow -> Void { console.println("destroy New"); } }
fn make_old() nothrow -> core.Callback1<Int, Int> { val k = Old(n = 1, s = "aa" + "bb"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("old body runs"); return k.n * 10 + a; }); }
fn make_new() nothrow -> core.Callback1<Int, Int> { val k = New(n = 9, s = "cc" + "dd"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("new body runs"); return k.n * 10 + a; }); }

fn run<F>(var f: F, g: F, flag: Bool) nothrow -> Int require F is core.FnOnce1<Int, Int> { return f.call(match flag { true => { f = move g; 1 }, false => { 2 } }); }
pub fn main(argv: Array<String>) nothrow -> Int { return run(make_old(), make_new(), argv.len == 1); }
```

### fn_once_argument_reassigns_moved.drift

```drift
// The same with the receiver written `(move f)`. Rejected with the hold.
module main;
import std.core as core;
import std.console as console;

struct Old { pub n: Int, pub s: String }
implement core.Destructible for Old { fn destroy(self: Old) nothrow -> Void { console.println("destroy Old"); } }
struct New { pub n: Int, pub s: String }
implement core.Destructible for New { fn destroy(self: New) nothrow -> Void { console.println("destroy New"); } }
fn make_old() nothrow -> core.Callback1<Int, Int> { val k = Old(n = 1, s = "aa" + "bb"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("old body runs"); return k.n * 10 + a; }); }
fn make_new() nothrow -> core.Callback1<Int, Int> { val k = New(n = 9, s = "cc" + "dd"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("new body runs"); return k.n * 10 + a; }); }

fn run<F>(var f: F, g: F, flag: Bool) nothrow -> Int require F is core.FnOnce1<Int, Int> { return (move f).call(match flag { true => { f = move g; 1 }, false => { 2 } }); }
pub fn main(argv: Array<String>) nothrow -> Int { return run(make_old(), make_new(), argv.len == 1); }
```

### fn_once_argument_reassigns_capture.drift

```drift
// The receiver is an owned capture of a boxed closure, and an argument assigns that capture. Rejected with the hold.
module main;
import std.core as core;
import std.console as console;

struct Old { pub n: Int, pub s: String }
implement core.Destructible for Old { fn destroy(self: Old) nothrow -> Void { console.println("destroy Old"); } }
struct New { pub n: Int, pub s: String }
implement core.Destructible for New { fn destroy(self: New) nothrow -> Void { console.println("destroy New"); } }
fn make_old() nothrow -> core.Callback1<Int, Int> { val k = Old(n = 1, s = "aa" + "bb"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("old body runs"); return k.n * 10 + a; }); }
fn make_new() nothrow -> core.Callback1<Int, Int> { val k = New(n = 9, s = "cc" + "dd"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("new body runs"); return k.n * 10 + a; }); }

fn run<F>(var f: F, g: F, flag: Bool) nothrow -> Int require F is core.FnOnce1<Int, Int> {
	val outer = core.callback0(| | captures(move f, move g, copy flag) nothrow => { return f.call(match flag { true => { f = move g; 1 }, false => { 2 } }); });
	return outer.call();
}
pub fn main(argv: Array<String>) nothrow -> Int { return run(make_old(), make_new(), argv.len == 1); }
```

### fn_once_reassign_after_call.drift

```drift
// Positive controls for the hold: the place is assigned after the consuming call has returned, and then called again;
// and an argument that only reads other values.
module main;
import std.core as core;
import std.console as console;

struct Old { pub n: Int, pub s: String }
implement core.Destructible for Old { fn destroy(self: Old) nothrow -> Void { console.println("destroy Old"); } }
struct New { pub n: Int, pub s: String }
implement core.Destructible for New { fn destroy(self: New) nothrow -> Void { console.println("destroy New"); } }
fn make_old() nothrow -> core.Callback1<Int, Int> { val k = Old(n = 1, s = "aa" + "bb"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("old body runs"); return k.n * 10 + a; }); }
fn make_new() nothrow -> core.Callback1<Int, Int> { val k = New(n = 9, s = "cc" + "dd"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("new body runs"); return k.n * 10 + a; }); }
fn two() nothrow -> Int { return 2; }

fn again<F>(var f: F, g: F) nothrow -> Int require F is core.FnOnce1<Int, Int> { val a = f.call(two()); f = move g; return a + f.call(1); }
pub fn main(argv: Array<String>) nothrow -> Int { return again(make_old(), make_new()); }
```

### fn_once_argument_throws.drift

```drift
// An argument of a consuming call throws inside `try`. The handler assigns the receiver's place and calls the new
// callback. The hold must not reach the handler; the first callback is never called and must still be released once.
module main;
import std.core as core;
import std.console as console;

struct Old { pub n: Int, pub s: String }
implement core.Destructible for Old { fn destroy(self: Old) nothrow -> Void { console.println("destroy Old"); } }
struct New { pub n: Int, pub s: String }
implement core.Destructible for New { fn destroy(self: New) nothrow -> Void { console.println("destroy New"); } }
pub error Failed { note: String }
fn boom(b: Bool) -> Int { if b { throw Failed(note = "x"); } return 2; }
fn make_old() nothrow -> core.Callback1<Int, Int> { val k = Old(n = 1, s = "aa" + "bb"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("old body runs"); return k.n * 10 + a; }); }
fn make_new() nothrow -> core.Callback1<Int, Int> { val k = New(n = 9, s = "cc" + "dd"); return core.callback1(|a: Int| captures(move k) nothrow => { console.println("new body runs"); return k.n * 10 + a; }); }

// 1. statement try: the argument throws, the handler assigns and calls.
fn stmt<F>(var f: F, g: F, fail: Bool) nothrow -> Int require F is core.FnOnce1<Int, Int> { try { val a = f.call(boom(fail)); return a; } catch { f = move g; return f.call(1); } return 0; }
// 3. no handler: the argument throws out of the function.
fn plain<F>(f: F, fail: Bool) -> Int require F is core.FnOnce1<Int, Int> { return f.call(boom(fail)); }
fn case3() nothrow -> Int { return try plain(make_old(), true) catch { 50 }; }

fn pick(n: Int) nothrow -> Int { if n == 1 { return stmt(make_old(), make_new(), true); } if n == 2 { return stmt(make_old(), make_new(), false); } return case3(); }
pub fn main(argv: Array<String>) nothrow -> Int { return pick(argv.len); }
```

## Appendix B: prototype output

The prototype of Appendix C on an export of the source commit, with `DRIFT_CALLONCE_ENFORCE=1`. Paths shortened; the
two notes that follow each error had no location and are left out.

```text
called_twice.drift:17:113: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
called_twice.drift:19:109: error: this closure moves out of its capture 'o', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
called_twice.drift:21:114: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
called_twice.drift:23:130: error: this closure moves out of its capture 'd', so it can be called only once; core.callback1 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
called_twice.drift:25:114: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
called_twice.drift:27:142: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
called_twice.drift:29:96: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
called_twice.drift:31:111: error: this closure moves out of its capture 'd', so it can be called only once; core.callback_throw0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
called_twice.drift:33:110: error: this closure moves out of its capture 'k', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:18:118: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:21:113: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:23:113: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:25:109: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:27:101: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:29:102: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:35:116: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:35:202: error: this closure moves out of its capture 'inner', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:37:116: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:37:202: error: this closure moves out of its capture 'inner', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:39:112: error: this closure moves out of its capture 'd', so it can be called only once; core.callback_throw0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:41:119: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:43:119: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:45:115: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:47:110: error: this closure moves out of its capture 'd', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
run_once.drift:47:229: error: this closure moves out of its capture 'e', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
```

Second revision. `implicit_consumes.drift` with `DRIFT_CALLONCE_ENFORCE=1`:

```text
implicit_consumes.drift:18:118: error: this closure moves out of its capture 'a', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
implicit_consumes.drift:20:142: error: this closure moves out of its capture 'a', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
implicit_consumes.drift:22:119: error: this closure moves out of its capture 'o', so it can be called only once; core.callback0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
implicit_consumes.drift:24:126: error: this closure moves out of its capture 'e', so it can be called only once; core.callback_throw0 needs a closure that can be called again [E_CLOSURE_CALL_ONCE]
```

`fn_once_twice_fn_value.drift` and `fn_once_twice_callback.drift`:

```text
fn_once_twice_fn_value.drift:5:90: error: use after move of 'f' [E_USE_AFTER_MOVE]
fn_once_twice_callback.drift:4:90: error: use after move of 'f' [E_USE_AFTER_MOVE]
```

Third revision. Outputs of the programs added for the second review; the linker line is left out and paths are
shortened. `parked_at_exit.drift` in its fourth-revision form (the destructor writes one `K` and returns), on the
source commit, and with the second revision's owner prototype (`DRIFT_RECV_OWNER=1`), which gives the same output.
The `K` has no line end of its own:

```text
compile rc=0
main leaves
Kcase 1: rc=0
main leaves
Kcase 2: rc=0
main leaves
case 3: rc=0
```

`reinit_in_call.drift` on the source commit:

```text
compile rc=0
destroy D
destroy D
destroy D
case 1: rc=10
destroy D
destroy D
case 2: rc=12
destroy D
destroy D
case 3: rc=10
```

`reinit_in_loop.drift` on the source commit (the message is one line; cut here after the local's name):

```text
stdlib/lang/atomic.drift:84:5: error: internal: destructible plan contract failure (drop_before_overwrite: PathDependent zero-storage-UNSAFE local without a drop flag at (fn=__lambda_cb_case1_0_0, block=if_then, idx=19, local=d). .. [E-AUTO-1f845372]
compile rc=1
```

`share_capture_user_destructor.drift` with `DRIFT_SHARE_MOVE=1` only:

```text
compile rc=0
destroy second owner
destroy ZEROED
destroy original
case 1: rc=107
destroy second owner
destroy original
case 2: rc=5
destroy second owner
destroy original
case 3: rc=3
destroy second owner
destroy original
case 4: rc=107
```

and with `DRIFT_SHARE_MOVE=1 DRIFT_SHARE_FLAG=1`:

```text
compile rc=0
destroy second owner
destroy original
case 1: rc=107
destroy second owner
destroy original
case 2: rc=5
destroy second owner
destroy original
case 3: rc=3
destroy second owner
destroy original
case 4: rc=107
```

The recorded consuming call, `DRIFT_LOGICAL=1`: `fn_once_twice_fn_value.drift`, `fn_once_twice_callback.drift`,
`fn_once_single_call.drift`:

```text
fn_once_twice_fn_value.drift:5:90: error: use after move of 'f' [E_USE_AFTER_MOVE]
fn_once_twice_fn_value.drift:5:90: error: use after move of 'f' [E_USE_AFTER_MOVE]
compile rc=1
fn_once_twice_callback.drift:4:90: error: use after move of 'f' [E_USE_AFTER_MOVE]
fn_once_twice_callback.drift:4:90: error: use after move of 'f' [E_USE_AFTER_MOVE]
compile rc=1
compile rc=0
case 1: rc=7
destroy K
case 2: rc=2
case 3: rc=88
destroy K
case 4: rc=22
```

`named_callback_bare_argument.drift` and `named_callback_moved_then_used.drift` on the source commit:

```text
named_callback_bare_argument.drift:6:69: error: cannot copy 'cb': type 'std.core.Callback0<Int>' is not Copy (use move cb) [E-AUTO-087ce9c3]
compile rc=1
named_callback_moved_then_used.drift:6:91: error: use after move of 'cb' [E_USE_AFTER_MOVE]
compile rc=1
```

Fourth revision. Outputs of the programs added for the third review. On the source commit,
`argument_reassigns_receiver.drift`, `argument_reassigns_moved_receiver.drift` and `assign_live_callback.drift`:

```text
compile rc=0
old body runs
destroy New
case 1: rc=11
old body runs
destroy Old
case 2: rc=12
old body runs
destroy Old
case 3: rc=11
old body runs
destroy Old
case 4: rc=12
compile rc=0
old body runs
destroy New
case 1: rc=11
old body runs
case 2: rc=12
compile rc=0
new body runs
destroy New
case 1: rc=91
new body runs
destroy New
case 2: rc=91
old body runs
new body runs
destroy New
case 3: rc=103
new body runs
destroy New
case 4: rc=91
destroy Old
destroy Old
case 5: rc=2
new body runs
destroy New
case 6: rc=91
```

With the prototype and `DRIFT_LOGICAL=1`, no hold: `fn_once_argument_reassigns.drift`,
`fn_once_argument_reassigns_moved.drift`, `fn_once_argument_reassigns_capture.drift`:

```text
compile rc=0
old body runs
destroy New
case 1: rc=11
old body runs
destroy New
destroy Old
case 2: rc=12
compile rc=0
old body runs
destroy New
case 1: rc=11
old body runs
destroy New
case 2: rc=12
compile rc=0
old body runs
destroy Old
case 1: rc=11
old body runs
destroy Old
destroy New
case 2: rc=12
```

With `DRIFT_LOGICAL=1 DRIFT_HOLD=1`: the same three programs, then `fn_once_reassign_after_call.drift` and
`fn_once_argument_throws.drift`:

```text
fn_once_argument_reassigns.drift:14:129: error: cannot write to 'f' while it is borrowed [E-AUTO-f85c880e]
fn_once_argument_reassigns.drift:14:92: note: borrow created here [I-AUTO-b4bb3b1a]
compile rc=1
fn_once_argument_reassigns_moved.drift:13:136: error: cannot write to 'f' while it is borrowed [E-AUTO-f85c880e]
fn_once_argument_reassigns_moved.drift:13:92: note: borrow created here [I-AUTO-b4bb3b1a]
compile rc=1
fn_once_argument_reassigns_capture.drift:14:119: error: cannot write to 'f' while it is borrowed [E-AUTO-f85c880e]
fn_once_argument_reassigns_capture.drift:14:82: note: borrow created here [I-AUTO-b4bb3b1a]
compile rc=1
compile rc=0
old body runs
new body runs
destroy New
case 1: rc=103
compile rc=0
new body runs
destroy New
case 1: rc=91
old body runs
destroy New
destroy Old
case 2: rc=12
destroy Old
case 3: rc=50
```

With `DRIFT_HOLD_IFACE=1` (compile only): `argument_reassigns_receiver.drift`, the same without case 1, then
`consumed_receiver_env.drift`, `run_once.drift`, `called_twice.drift` and the four programs under `examples/`:

```text
argument_reassigns_receiver.drift:15:98: error: cannot write to 'cb' while it is borrowed [E-AUTO-e97680cb]
argument_reassigns_receiver.drift:15:60: note: borrow created here [I-AUTO-b4bb3b1a]
compile rc=1
capture_only.drift:15:171: error: cannot write to 'cb' while it is borrowed [E-AUTO-e97680cb]
capture_only.drift:15:133: note: borrow created here [I-AUTO-b4bb3b1a]
compile rc=1
compile rc=0
compile rc=0
compile rc=0
compile rc=0
compile rc=0
compile rc=0
compile rc=0
```

## Appendix C: prototype patch (evidence only)

Against the source commit. It is not a proposed change: no tests, no spans on the notes, environment switches instead
of rules. Its parts are independent:

- `borrow_checker_pass.py` (the `capture_moves` hunks), `driftc.py`, and the `_cb_wrap` stamp in `call_resolver.py`:
  the classification of section 2 (`DRIFT_CALLONCE_REPORT`, `DRIFT_CALLONCE_ENFORCE`). It shows that the two move
  functions and the one reader are enough.
- `hir_to_mir.py`, `_lower_iface_call`: the compiler-made owner of a receiver that is not a place
  (`DRIFT_RECV_OWNER=1`). The second revision proposed it for every consumed receiver; the design keeps it for
  temporaries only (section 4).
- `core.drift` and the bound-dispatch hunk of `call_resolver.py`: `FnOnce0`, `FnOnce1` and the consuming bound call of
  section 3. Without a switch the receiver is rewritten to a move node (second revision). With `DRIFT_LOGICAL=1` the
  call site is recorded in `CONSUMING_CALL_SITES`, keyed by source position, and the `HMethodCall` hunk of
  `borrow_checker_pass.py` moves the receiver place; lowering is untouched (third revision). In that variant a
  receiver written `(move f)` is recorded and checked like `f` (fourth revision; its lowering is still today's).
- The same `HMethodCall` hunk, `DRIFT_HOLD=1`: after the move, the receiver's place is held with `_hold_place` while
  the arguments are visited (fourth revision, section 4).
- `borrow_checker_pass.py`, the ordinary method-call path, `DRIFT_HOLD_IFACE=1`: the same hold for every receiver that
  is a place of interface type, as a measurement for Job 0c part 1 (section 1). This hunk was added after the other
  fourth-revision runs, and it does nothing unless the switch is set. With the patch as printed here, extracted from
  this file and applied to a clean export, three runs were repeated with the same results: `fn_once_argument_reassigns`
  and `fn_once_reassign_after_call` with `DRIFT_LOGICAL=1 DRIFT_HOLD=1`, and `argument_reassigns_receiver` with
  `DRIFT_HOLD_IFACE=1`. All fourth-revision runs with `DRIFT_LOGICAL` were also repeated from the extracted patch as
  it was before this hunk.
- `hir_to_mir.py`, two one-line conditions: `DRIFT_SHARE_MOVE=1` lets `_move_from_callback_capture_slot` take a `share`
  capture, and `DRIFT_SHARE_FLAG=1` creates the live flag for it (section 4).

```diff
--- a/lang/driftc/borrow_checker_pass.py
+++ b/lang/driftc/borrow_checker_pass.py
@@ -106,6 +106,9 @@
 	return any(isinstance(obj, (H.HBreak, H.HContinue)) for obj in walk)
 
 
+CONSUMING_CALL_SITES: set = set()  # PROTOTYPE: call sites recorded by the resolver as consuming their receiver
+
+
 @dataclass
 class Terminator:
 	"""CFG terminator describing control-flow edges out of a basic block."""
@@ -232,6 +235,8 @@
 	copy_type_params: frozenset[TypeId] = frozenset()  # Type parameters that the function requires to be Copy.
 	# When the checked block is the body of a lambda: its captures, with the binding ids the body uses for their roots.
 	lambda_captures: Tuple[C.HCapture, ...] = ()
+	# PROTOTYPE (call-once classification): moves out of a by-value capture root, as (capture, span, how).
+	capture_moves: List[tuple] = field(default_factory=list)
 	_may_hold_ref_cache: Dict[TypeId, bool] = field(init=False, default_factory=dict, repr=False)
 
 	def __post_init__(self) -> None:
@@ -1133,6 +1138,7 @@
 			self._diagnostic(f"cannot move '{place.base.name}' while borrowed", span)
 			self._emit_loan_notes(loan, self._current_block_id)
 			return
+		self._record_capture_move(place, span, "explicit")
 		self._set_state(state, place, PlaceState.MOVED)
 
 	def _force_move_place_use_implicit(self, state: _FlowState, place: Place, span: Span | None = None) -> None:
@@ -1148,8 +1154,24 @@
 			self._diagnostic(f"cannot move '{place.base.name}' while borrowed", span)
 			self._emit_loan_notes(loan, self._current_block_id)
 			return
+		self._record_capture_move(place, span, "implicit")
 		self._set_state(state, place, PlaceState.MOVED)
 
+	def _record_capture_move(self, place: Place, span: Span | None, how: str) -> None:
+		"""PROTOTYPE: in a lambda body, remember a move out of a capture the environment owns (`move` or `share`)."""
+		if place.base.kind is not PlaceKind.CAPTURE:
+			return
+		for cap in self.lambda_captures:
+			if cap.kind not in (C.HCaptureKind.MOVE, C.HCaptureKind.SHARE):
+				continue
+			captured = self._place_from_capture_key(cap.key)
+			if captured is None or not self._places_overlap(place, captured):
+				continue
+			entry = (cap, span, how)
+			if not any(e[0] is cap and e[1] == span for e in self.capture_moves):
+				self.capture_moves.append(entry)
+			return
+
 	def _reject_move_of_borrowed_capture(self, place: Place, span: Span | None) -> bool:
 		"""In a lambda body: report a move out of a place that the lambda captured `&` or `&mut`.  True when reported."""
 		for cap in self.lambda_captures:
@@ -2428,6 +2450,21 @@
 			state.loans -= {ln for ln in new_loans if ln.temporary}
 			return
 		if isinstance(expr, H.HMethodCall):
+			_l = getattr(expr, 'loc', None)
+			if (getattr(_l, 'line', None), getattr(_l, 'column', None)) in CONSUMING_CALL_SITES:
+				# PROTOTYPE: a recorded consuming call. The receiver place is marked moved; the remaining visit is skipped for the receiver's own read.
+				_rx = expr.receiver.subject if isinstance(expr.receiver, H.HMove) else expr.receiver
+				_rp = place_from_expr(_rx, base_lookup=self.base_lookup)
+				if _rp is not None:
+					self._visit_expr(state, _rx, consume=False, escapes=False)
+					self._force_move_place_use(state, _rp, getattr(expr.receiver, 'loc', None) or _l)
+					import os as _os5
+					# PROTOTYPE (hold): the receiver's place is held while the arguments are evaluated, so that an argument cannot assign it.
+					_held = self._hold_place(state, _rp) if _os5.environ.get("DRIFT_HOLD") == "1" else set()
+					for _a in expr.args:
+						self._visit_expr(state, _a, consume=True, escapes=False)
+					state.loans = state.loans - _held
+					return
 			pre_loans = set(state.loans)
 			sig = self._resolve_sig_for_call(expr)
 			_call_fn_id = self._resolve_fn_id_for_call(expr)
@@ -2507,6 +2544,15 @@
 			by_address = deferred_recv is not None or not params_include_receiver or expr.borrows_receiver
 			element = place_from_expr(expr.receiver.subject if isinstance(expr.receiver, H.HBorrow) else expr.receiver, base_lookup=self.base_lookup) if by_address else None
 			held_element = self._hold_place(state, element) if element is not None and any(isinstance(p, IndexProj) for p in element.projections) else set()
+			import os as _os6
+			_held6: set = set()
+			if _os6.environ.get("DRIFT_HOLD_IFACE") == "1":
+				# PROTOTYPE (measurement): hold the place of every receiver of interface type while the arguments are evaluated.
+				_rx6 = expr.receiver.subject if isinstance(expr.receiver, H.HBorrow) else expr.receiver
+				_rp6 = place_from_expr(_rx6, base_lookup=self.base_lookup)
+				_rt6 = self._type_of_place(_rp6) if _rp6 is not None else None
+				if _rt6 is not None and self.type_table.get(_rt6).kind is TypeKind.INTERFACE:
+					_held6 = self._hold_place(state, _rp6)
 			for idx, arg in enumerate(expr.args):
 				if isinstance(arg, H.HBorrow):
 					self._visit_expr(state, arg, consume=False, escapes=False)
@@ -2549,6 +2595,7 @@
 					call_span=getattr(expr, "loc", Span()),
 				)
 			state.loans = state.loans - held_element
+			state.loans = state.loans - _held6
 			if deferred_recv is not None:
 				recv_place, kind_to_use, span = deferred_recv
 				self._end_loans_of_read_arguments(state, expr)
--- a/lang/driftc/checker/call_resolver.py
+++ b/lang/driftc/checker/call_resolver.py
@@ -241,6 +241,9 @@
 ) | frozenset(
 	(r["iface_throw_name"], r["fn_throw_trait"]) for r in _CALLBACK_ROWS
 )
+# PROTOTYPE: FnOnce0 is proved for function values and for Callback0.
+_CALLBACK_FN_TRAIT_NAMES = _CALLBACK_FN_TRAIT_NAMES | frozenset({"FnOnce0", "FnOnce1"})
+_CALLBACK_FN_PAIRS = _CALLBACK_FN_PAIRS | frozenset({("Callback0", "FnOnce0"), ("Callback1", "FnOnce1")})
 
 
 def _callback_arity_from_intrinsic(name: str) -> int | None:
@@ -2994,6 +2997,29 @@
 			if method_sig is None:
 				diagnostics.append(_tc_diag(message=f"no matching method '{expr.method_name}' for receiver {_label_typeid(recv_ty)}", severity="error", span=getattr(expr, "loc", Span())))
 				return MethodCallResult(ctx.unknown_ty, None)
+			# PROTOTYPE (consuming bound call): a call through an FnOnce bound on a receiver whose type is a type variable
+			# moves the receiver.  The move is written into the template HIR, so every instance carries it.
+			if str(getattr(trait_key, "name", "")).startswith("FnOnce") and ctx.type_table.get(recv_ty).kind is TypeKind.TYPEVAR:
+				_r = expr.receiver
+				import os as _os2
+				# PROTOTYPE: `(move x).call()` is recorded like `x.call()` in the recorded variant.
+				if isinstance(_r, H.HMove) and _os2.environ.get("DRIFT_LOGICAL") == "1":
+					_r = _r.subject
+				_rb = _r.base if (isinstance(_r, H.HPlaceExpr) and not _r.projections) else _r
+				if isinstance(_rb, H.HVar) and _os2.environ.get("DRIFT_LOGICAL") == "1":
+					# PROTOTYPE (recorded consuming call): no rewrite; the call site is recorded and the borrow checker marks the receiver moved. Lowering is the ordinary call on the place.
+					from lang.driftc import borrow_checker_pass as _bcp
+					_l = getattr(expr, "loc", None)
+					_bcp.CONSUMING_CALL_SITES.add((getattr(_l, "line", None), getattr(_l, "column", None)))
+				elif isinstance(_rb, H.HVar):
+					_mv = H.HMove(subject=H.HPlaceExpr(base=_rb, projections=[], loc=getattr(_rb, "loc", None) or Span()), loc=getattr(_rb, "loc", None) or Span())
+					if ctx.alloc_node_id is not None:
+						ctx.alloc_node_id(_mv)
+					expr.receiver = _mv
+					import os as _os
+					if _os.environ.get("DRIFT_CALLONCE_REPORT"):
+						with open(_os.environ["DRIFT_CALLONCE_REPORT"], "a") as _fh:
+							_fh.write("BOUNDCONSUME\t%s\t%s\n" % (getattr(_rb, "name", "?"), getattr(expr, "loc", None)))
 			method_type_params = list(getattr(method_sig, "type_params", []) or [])
 			local_type_param_map: dict[str, TypeId] = {"Self": receiver_nominal}
 			trait_type_params = list(getattr(trait_def, "type_params", []) or []) if trait_def is not None else []
@@ -6003,6 +6029,7 @@
 					return record_expr(expr, ctx.unknown_ty)
 			arg_expr.allow_capture_invoke = True
 			arg_expr.capture_as_move = True
+			arg_expr._cb_wrap = (expr.fn.name, getattr(expr, "loc", Span()), bool(getattr(expr, "_is_implicit_wrap", False)))
 			is_throw = _is_callback_throw_intrinsic(expr.fn.name)
 			if expected_type is None:
 				hint = getattr(expr, "expected_type_hint", None)
--- a/lang/driftc/driftc.py
+++ b/lang/driftc/driftc.py
@@ -6498,7 +6498,7 @@
 		import time as _timing_time
 		hidden_lambda_start = _timing_time.perf_counter()
 	_lambda_borrow_diags_seen: set[tuple] = set()
-	def _borrow_check_lambda_body(typed_fn, captures) -> bool:
+	def _borrow_check_lambda_body(typed_fn, captures, lambda_expr=None, is_callback=False) -> bool:
 		"""Borrow-check a lambda body that was type-checked as a function of its own; False when it has errors.
 
 		The enclosing function's check treats the lambda as opaque (it applies the capture moves and loans only), so this
@@ -6514,6 +6514,28 @@
 		)
 		found = bc.check_block(typed_fn.body)
 		_assert_all_phased(found, context="borrowcheck")
+		# PROTOTYPE (call-once): a body that moves out of a capture its environment owns may run once.
+		if bc.capture_moves and not any(d.severity == "error" for d in found):
+			import os as _os
+			_wrap = getattr(lambda_expr, "_cb_wrap", None)
+			_lam_span = getattr(lambda_expr, "loc", None)
+			_rep = _os.environ.get("DRIFT_CALLONCE_REPORT")
+			if _rep:
+				with open(_rep, "a") as _fh:
+					for _cap, _sp, _how in bc.capture_moves:
+						_fh.write("CALLONCE\t%s\t%s:%s:%s\tcap=%s\thow=%s\twrap=%s\tcallback=%s\tlambda=%s:%s\n" % (
+							getattr(typed_fn, "name", "?"), getattr(_sp, "file", None), getattr(_sp, "line", None), getattr(_sp, "column", None),
+							_cap.kind.name, _how, (_wrap[0] + ("(implicit)" if _wrap[2] else "(explicit)")) if _wrap else None, is_callback,
+							getattr(_lam_span, "line", None), getattr(_lam_span, "column", None)))
+			if is_callback and _os.environ.get("DRIFT_CALLONCE_ENFORCE"):
+				_cap, _sp, _how = bc.capture_moves[0]
+				_cname = bc.binding_names.get(int(_cap.key.root_local), "?") if getattr(bc, "binding_names", None) else "?"
+				_wname = _wrap[0] if _wrap else "callbackN"
+				_once = _wname.replace("callback", "callback_once", 1)
+				_d = Diagnostic(message=f"this closure moves out of its capture '{_cname}', so it can be called only once; core.{_wname} needs a closure that can be called again", severity="error", phase="borrowcheck", span=_sp if isinstance(_sp, Span) else Span(), code="E_CLOSURE_CALL_ONCE")
+				_n1 = Diagnostic(message=("the closure is boxed as a call-many callback here" if _wrap and not _wrap[2] else "the closure becomes a call-many callback here"), severity="note", phase="borrowcheck", span=(_wrap[1] if _wrap else (_lam_span if isinstance(_lam_span, Span) else Span())))
+				_n2 = Diagnostic(message=f"use core.{_once}(...) for a callback that runs once, or keep '{_cname}' in the closure (borrow it, or copy/share it before the move)", severity="note", phase="borrowcheck", span=Span())
+				found = list(found) + [_d, _n1, _n2]
 		# A lambda in a generic function is checked once per instantiation: report an error, with its notes, once.
 		groups: list[list[Diagnostic]] = []
 		for d in found:
@@ -7435,7 +7457,7 @@
 			# An implicit capture has the span of its first use, which a bare name does not carry: point at the lambda then.
 			_lam_loc = getattr(spec.lambda_expr, "loc", None)
 			_body_captures = [cap if cap.span.line is not None or not isinstance(_lam_loc, Span) else C.HCapture(kind=cap.kind, key=cap.key, span=_lam_loc) for cap in lam.captures or []]
-			if not _borrow_check_lambda_body(hidden_typed_fn, _body_captures):
+			if not _borrow_check_lambda_body(hidden_typed_fn, _body_captures, lambda_expr=spec.lambda_expr, is_callback=bool(spec.is_callback_lambda)):
 				continue
 			hidden_ret_type = spec.return_type_id
 			if shared_type_table is not None:
--- a/lang/driftc/stage2/hir_to_mir.py
+++ b/lang/driftc/stage2/hir_to_mir.py
@@ -3926,7 +3926,8 @@
 		slot = self._lambda_capture_slots.get(key)
 		if slot is None or slot >= len(self._lambda_capture_kinds):
 			return None
-		if self._lambda_capture_kinds[slot] is not C.HCaptureKind.MOVE:
+		import os as _os3
+		if self._lambda_capture_kinds[slot] is not C.HCaptureKind.MOVE and not (_os3.environ.get("DRIFT_SHARE_MOVE") == "1" and self._lambda_capture_kinds[slot] is C.HCaptureKind.SHARE):
 			return None
 		place = self._place_from_capture_key(key)
 		ptr, inner_ty = self._lower_addr_of_place(place, is_mut=True)
@@ -5913,7 +5914,8 @@
 			# Runtime flags, not static elision: a capture may be moved
 			# out on one branch only.
 			for _slot, _cap in enumerate(lam.captures):
-				if _cap.kind is not C.HCaptureKind.MOVE:
+				import os as _os4
+				if _cap.kind is not C.HCaptureKind.MOVE and not (_os4.environ.get("DRIFT_SHARE_FLAG") == "1" and _cap.kind is C.HCaptureKind.SHARE):
 					continue
 				if _slot >= len(env_field_types):
 					continue
@@ -10960,7 +10962,17 @@
 		method_name: str,
 		info: CallInfo,
 	) -> M.ValueId | None:
-		iface_val = self.lower_expr(iface_expr)
+		import os as _os
+		_recv_ty = self._infer_expr_type(iface_expr)
+		_recv_is_place = isinstance(iface_expr, (H.HVar, H.HField, H.HIndex)) or (hasattr(H, "HPlaceExpr") and isinstance(iface_expr, getattr(H, "HPlaceExpr")))
+		if _os.environ.get("DRIFT_RECV_OWNER") == "1" and _recv_ty is not None and self._type_table.get(_recv_ty).kind is TypeKind.INTERFACE and not _recv_is_place:
+			# PROTOTYPE: an owned rvalue receiver gets a scope-owned synthetic local (the cleanup owner).
+			_recv_local = self._materialize_owned_temp(name_prefix="__borrow_tmp", ty=_recv_ty, value=lambda: self.lower_expr(iface_expr))
+			iface_val = self.b.new_temp()
+			self.b.emit(M.LoadLocal(dest=iface_val, local=_recv_local))
+			self._local_types[iface_val] = _recv_ty
+		else:
+			iface_val = self.lower_expr(iface_expr)
 		arg_vals: list[M.ValueId] = []
 		for idx, arg in enumerate(args):
 			param_ty = info.sig.param_types[idx] if idx < len(info.sig.param_types) else None
--- a/stdlib/std/core/core.drift
+++ b/stdlib/std/core/core.drift
@@ -32,6 +32,8 @@
 	Throw,
 	Result,
 	Fn0,
+	FnOnce0,
+	FnOnce1,
 	Fn1,
 	Fn2,
 	Fn3,
@@ -388,6 +390,14 @@
 	fn call(self: &Self) nothrow -> R;
 }
 
+/// PROTOTYPE: zero-argument callable that is consumed by the call.
+pub trait FnOnce0<R> {
+	fn call(self: Self) nothrow -> R;
+}
+pub trait FnOnce1<A, R> {
+	fn call(self: Self, a: A) nothrow -> R;
+}
+
 /// Trait for single-argument non-throwing callables.  See `Fn0`.
 pub trait Fn1<A, R> {
 	fn call(self: &Self, a: A) nothrow -> R;
```
