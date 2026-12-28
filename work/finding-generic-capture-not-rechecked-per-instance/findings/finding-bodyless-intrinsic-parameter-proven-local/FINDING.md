# Finding: a callback parameter of an intrinsic without a body is "proven" not to be kept

LANGUAGE_BUG (suspected). Parent: `work/finding-generic-capture-not-rechecked-per-instance`. Found while checking which
stdlib instances the new per-instance check reaches. Not fixed there. Independent of the parent; filed here because
only this folder was in that Job's scope.

**Observed** (7354285e and the parent's candidate), stdlib from source and as a package: this builds and runs (exit 42).

```drift
module main;
import std.core as core;
import std.concurrent as conc;
pub struct Handle { pub tag: Int }
pub variant MaybeRef<T> { Yes(value: T), No }
pub fn main() nothrow -> Int {
	var t = conc.spawn<type MaybeRef<&Handle>>(core.callback0(| | nothrow => { val m: MaybeRef<&Handle> = MaybeRef::No(); return m; }));
	match t.join() { core.Result::Ok(n) => { return 42; }, core.Result::Err(_) => { return 2; } }
}
```

In the instance of `spawn`, the boxed `thunk` captures `state_for_cb`, an `Arc` for which `TypeTable.contains_ref`
answers YES, and is moved into `lang.thread.vt_spawn`, which keeps it for another thread. The escape check exempts it
as an argument "proven" not to be kept.

- **Observed** (stdlib from source): in the per-instance check, `vt_spawn` has `param_escape_level == [LOCAL, None]`,
  although `_apply_stdlib_escape_annotations` gives it `[THREAD, None]`.
- **Confirmed (code):** `analyze_non_retaining_params` (`lang/driftc/stage1/non_retaining_analysis.py`) analyses the
  empty body of an `@intrinsic` like any other. A callable parameter with no use has no retaining use, so it is marked
  not kept, and `_build_pel` lowers an existing THREAD or STATIC to LOCAL.
- **Inferred:** with the stdlib as a package the same proof is in the `SemanticWorld` overlay. `main()` runs the
  analysis before the annotations, and an annotation does not replace a value already there.
- **Open:** whether a program can make a dangling reference this way. The one above does not; it only shows that the
  check is skipped. The other annotated intrinsics (`runtime_registry_set`, `runtime_thread_registry_set`) were not
  tried.
- **Proposed:** leave functions without a body out of the analysis, so that only an annotation can answer for them, and
  never let a proof lower an explicit THREAD or STATIC. Then `spawn<T>` with a `T` that holds a reference is rejected
  in the stdlib instance, with a note at the user's call; check first that no valid program needs it.
