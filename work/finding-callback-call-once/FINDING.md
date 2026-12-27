# Finding: a callback that moves out of its captures can be called twice

Owner ruling, 2026-12-26: Drift follows Rust here. A closure that moves out of its captures can be called only once, and
the compiler enforces that, as spec §22.4 already says ("Closures that move out of their captures implement **only**
`FnOnceN`").

This folder holds the research and design. Nothing is fixed yet. The design is `DESIGN.md`.

## Observed

From Job 00P (`work/finding-borrowcheck-lambda-bodies/DIAGNOSIS.md`, rows 2 and 22, "Open 1"), reproduced again on
`81ce1225` (0.40.0, ABI 23):

- `val cb = core.callback0(| | captures(move d) nothrow => { return eat(move d); }); return cb.call() * 10 + cb.call();`
  compiles. The second call gets the emptied `d` and runs its destructor: exit code 10, `destroy` printed twice for
  one value.
- A boxed callback with a by-value `match o`, which moves `o` into the callback since 00P, returns `None` on its
  second call: exit code 39.
- Nothing reports this. It behaves like a moved-from object in C++.
- In-tree code relies on the shape for callbacks that run exactly once, for example
  `examples/sync_mpsc_queue/main.drift:24`:
  `conc.spawn_cb(core.callback0(| | captures(move qp, copy total) => { return producer(move qp, total); }))`.
- The stdlib has no call-once callback type. `core.Callback0..6` are call-many.

## Suspected subsystem

- Type checker and call resolver (`lang/driftc/checker/call_resolver.py`): `core.callbackN` and the `FnN` bounds accept
  any closure.
- Borrow checker (`lang/driftc/borrow_checker_pass.py`): it knows which bodies move a capture, since 00P checks every
  lambda body, but nobody asks.
- Stdlib (`stdlib/std/core/core.drift`, `stdlib/std/concurrent/concurrent.drift`, `stdlib/lang/thread.drift`): the APIs
  that run a callback once take a call-many type.

## Questions the design answers

1. Classification: where and by which rule the compiler decides that a closure moves out of a capture.
2. Static dispatch: whether the `FnN` / `FnMutN` / `FnOnceN` traits of §22.4 exist, and the smallest correct
   implementation for generics.
3. Erased callbacks: the call-once callback type, its constructor, and how `core.callbackN` rejects a call-once closure.
4. Runtime APIs that run a callback once, with signatures and ABI consequences.
5. Migration: every in-tree caller, and the downstream shapes.
6. Spec: proposed wording for the owner. The spec is not edited here.
7. Slicing: implementation Jobs, version, regression plan.

## Scope of the research Job

`work/finding-callback-call-once/` only. No source, test, spec, history or version change.
