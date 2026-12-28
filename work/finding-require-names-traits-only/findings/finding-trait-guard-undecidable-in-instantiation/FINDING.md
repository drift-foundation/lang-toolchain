# Finding: a trait guard in a generic function fails to compile once the function is instantiated

LANGUAGE_BUG (checker, valid code rejected; §5.7 trait guards are unusable from the CLI). Parent:
`finding-require-names-traits-only`; found while checking what a guard does with an interface. Not caused by it: the
parent's base (`7a5924d1`) behaves the same with a plain local trait. Independent and separately schedulable, so promote
it to `work/finding-trait-guard-undecidable-in-instantiation/` before the parent folder is closed.

## Observed (base `7a5924d1`, compiled with `-o`)

```drift
module main;
pub trait Show { fn show(self: &Self) nothrow -> Int; }
pub struct Dog { pub n: Int }
implement Show for Dog { pub fn show(self: &Dog) nothrow -> Int { return self.n; } }
fn f<T>(x: &T) nothrow -> Int { if T is Show { return 1; } else { return 2; } }
pub fn main() nothrow -> Int { val d = Dog(n = 1); val c = 5; return f(d) * 10 + f(c); }
```

```
main.drift:5:36: error: internal: trait guard is not decidable for a concrete type [E-TRAIT-GUARD-NOT-DECIDABLE]
```

twice, once per instantiation. Expected: exit code 12. Without `-o` the file checks clean, because generic bodies are
instantiated only on the way to codegen. `lang/tests/driver/test_trait_guard_positive.py` and
`test_trait_guard_scoping.py` drive the type checker on the template and do not see it.

## Confirmed (code path)

`lang/driftc/type_checker.py`, `check_function`: for an instantiated body `preseed_type_params` puts `name -> TypeId`
into `type_param_map` (elsewhere it maps to a `TypeParamId`). The `H.HIf` branch of `type_stmt` rewrites the guard's
subject through that map, so the subject becomes a bare `TypeId`. `_collect_trait_subjects` recognises only names and
`TypeParamId`, so `subst` stays empty, `prove_is` answers UNKNOWN ("unknown subject type"), and the branch for a
non-generic guard reports the internal error.

## Proposed

Bind the subject to the `TypeKey` of the preseeded type before proving. Regression: the program above, compiled and run.
Rule 2 of AGENTS.md also applies: "internal:" reaches the user.
