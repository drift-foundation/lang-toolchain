# Finding: a method's own type parameter is bound to the receiver's type argument when its `require` is proved

LANGUAGE_BUG (checker, valid code rejected and invalid code accepted). Parent: `finding-require-names-traits-only`; found while writing its
tests. Not caused by it: the parent's base (`7a5924d1`) behaves the same.

**Closed: fixed in the parent.** The review asked for it there, because the parent resolves a method clause through
import aliases and so let more programs reach the wrong proof. The positional loop is removed; the impl's arguments are
applied to the signature and the method's own parameters come from inference or the explicit type arguments. Pinned by
`test_method_clause_on_generic_receiver_is_proved_for_the_argument` and by the compile-and-run test in
`lang/tests/driver/test_require_interface_impl.py`. The rest of this file is the state at discovery.

## Observed (base `7a5924d1` and the parent's candidate, same output)

```drift
module main;
pub trait Named { fn name(self: &Self) nothrow -> Int; }
pub struct Dog { pub n: Int }
implement Named for Dog { pub fn name(self: &Dog) nothrow -> Int { return self.n; } }
pub struct Box<T> { pub v: T }
implement<T> Box<T> { pub fn name_of<U>(self: &Box<T>, x: &U) nothrow -> Int require U is Named { return x.name(); } }
pub fn main() nothrow -> Int { val b = Box<type Int>(v = 1); val d = Dog(n = 42); return b.name_of(d); }
```

```
main.drift:7:99: error: requirement not satisfied: Int is __local__::main.Named (required by method 'name_of') [E_REQUIREMENT_NOT_SATISFIED]
main.drift:6:112: error: no matching method 'name' for receiver Ref<U> [E-AUTO-b054011d]
```

`U` is `Dog`; the checker proves the clause for `Int`, the argument of the receiver `Box<Int>`. With a non-generic
receiver struct the same method compiles and runs.

The converse is a wrong proof (observed on the base): with `Box<Dog>` as receiver and an argument of a type `Cat` that
does not implement `Named`, `name_of` with the body `{ return 1; }` compiles and runs (exit code 1). The clause must be
refuted.

## Confirmed (code path)

`lang/driftc/checker/call_resolver.py`, `resolve_method_call`, the loop under "`if sig_local and getattr(sig_local,
"type_params", None) and receiver_args is not None`": it walks the METHOD's own `type_params` and, for each one that is
a subject of the clause, sets `subst[tp] = receiver_args[idx]` by position. The inferred binding computed right after it
(`inst_res.subst`) then skips the parameter because it is already in `subst`. The impl's parameters are bound above, from
`impl_subst_req`, so for a signature with `impl_type_params` this loop has nothing correct to add.

## Open at discovery, answered

- No signature needed the loop: the require, trait, callback and interface tests pass without it.
- The second error (`x.name()` in the template body) is not a defect: a method of a trait needs `use trait`, also for a
  trait of the same module.
