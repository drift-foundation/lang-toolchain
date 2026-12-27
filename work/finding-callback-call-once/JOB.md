# 02R: owner-approved spec wording for call-once closures

Approved by Slawomir on 2026-12-27, with one change: a temporary receiver is released at the end of the
**statement** that contains the call (ruling 9b), where the design's draft said "block". The text below is the
design's section 7 ("Proposed wording") with that change and nothing else. The implementation Jobs apply it to
`doc/design/drift-lang-spec.md`, `doc/design/drift-lang-abi.md` and `doc/design/drift-concurrency.md` exactly as
written; any further change to it needs the owner's approval. The owner's rulings on the design's open questions are
in `DECISIONS.md`; the design itself is `DESIGN.md`.

Not covered by this approval: whether `conc.Scope` gets a `spawn` method (the §19.2.2 and §19.8 examples name
`scope.spawn`, which the stdlib does not have). The comment replacements in those examples are approved; the
proposed sentence listing `scope.spawn` among the spawn functions is applied without `scope.spawn` until the owner
rules on it.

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
> released at the end of the statement that contains the call, also when the call or one of its arguments throws. A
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

