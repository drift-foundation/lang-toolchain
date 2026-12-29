# Finding: whether a call meets a bound depends on what the calling module imports (source build)

Suspected LANGUAGE_BUG, open. Met while checking `work/finding-by-value-read-through-reference/`; independent of it, so top-level.

**Observed** (source commit `3c33da73`, 0.41.0). `lib.need<T>` requires `T is core.Copy`; `main.drift` calls it with an `Int` and does not
import `std.core`.

| Build | Result |
|---|---|
| `lib` as source, `main` without `import std.core` | `trait requirements not met for call to 'need'` (`E_REQUIREMENT_NOT_SATISFIED`), no position |
| the same with the import added | builds (seen on a larger program) |
| `lib` as a package, `main` without the import | builds |

**Inferred.** The bound is judged in the world of traits that the calling module can see, not in that of the module that declares it.

**Open.** Whether that is meant. The caller does not name the trait, and the answer should not differ between the two builds. The spec was not
searched for a visibility rule on `require`.
