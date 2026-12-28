# Finding: a sound callback passed to a generic function of a package is rejected outside instance bodies

LANGUAGE_BUG (false rejection). Parent: `work/finding-generic-capture-not-rechecked-per-instance`. Found in review of
the parent. Older than the parent's fix and not changed by it; filed here because only this folder was in that Job's
scope.

**Observed** on 7354285e, stdlib and `klib` as packages. Package:

```drift
module klib;
import std.core as core;
export { prun, entry };
pub fn prun<F>(cb: F) nothrow -> Int require F is core.Fn0<Int> { return cb.call(); }
pub fn entry<T>(y: T) nothrow -> Int {
	val o = core.callback0(| | captures(move y) nothrow => { return prun(core.callback0(| | captures(move y) nothrow => { return 42; })); });
	return o.call();
}
```

1. Plain code in the consumer: `val r = &h; return klib.prun(core.callback0(| | captures(copy r) nothrow => { return 42; }));`
2. A callback made inside another lambda of an instance: `klib.entry<type &Handle>(&h)`.

Both are rejected with `E_ESCAPE_REF_CAPTURE`. `prun` only calls its callback, so both are sound. With the same call
directly in the body of an instance, the parent's fix accepts it.

- **Confirmed (code):** a package's generic functions reach the consumer as templates only
  (`external_template_hirs_by_key`), not in `typed_fns`, so `analyze_non_retaining_params` in `main()` proves nothing
  for them and `SemanticWorld.effective_param_escape_level` answers THREAD.
- **Confirmed (code):** case 1 is decided in `main()`, before any instance exists. Case 2 is decided in the hidden
  lambda worklist of `compile_stubbed_funcs`, which uses the same levels.
- **Proposed:** case 2 can use `_prove_instance_params`, with the calls of the lambda body redirected in the same way.
  Case 1 needs either the check moved after instantiation (a check-only run then no longer reports it) or the proven
  levels stored in the package (a metadata format change).
