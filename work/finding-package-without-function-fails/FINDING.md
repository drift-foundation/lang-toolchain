# Finding: a package with a generic struct and no function cannot be built against the packaged stdlib

LANGUAGE_BUG (valid code rejected), open. Met while writing the package tests for `work/finding-by-value-read-through-reference/`; unrelated
to it, so it is a top-level finding.

**Observed** (source commit `3c33da73`, 0.41.0). `repro.drift`, built with `--emit-package` on a packaged stdlib (`--package-root` and
`--dep std@0.41.0`, an empty `--stdlib-root`), fails with nine or so errors that name only stdlib functions:

```
<unknown location>:?:?: error: generic instantiation missing signature for 'std:std.concurrent::MutexGuard<T>::std.core.Destructible::destroy@15be97..' [E_MISSING_TEMPLATE_SIG]
```

| Module | Result |
|---|---|
| a generic struct, no function | the errors above |
| the same with `import std.core as core;` and a `Copy` impl | the same |
| a struct without type parameters, no function | builds |
| a generic struct and `pub fn f() nothrow -> Int { return 0; }` | builds |

A build of the same module on the stdlib sources was not tried.

**Confirmed (code path).** The error is reported by `_drain_instantiations` in `lang/driftc/driftc.py` (`compile_stubbed_funcs`): a destructor
instance is requested, and `template_sigs_by_key` has no entry for its template.

**Open.** Why the templates of the stdlib are not registered when the module has no function, and why a struct without type parameters does not
request the instances.
