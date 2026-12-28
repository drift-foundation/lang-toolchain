# Finding: a `Copy` clause on an impl parameter is checked against the receiver's first type argument

LANGUAGE_BUG (checker, invalid code accepted). Parent: `finding-require-names-traits-only`; found while answering its
review. Present on the parent's base (`7a5924d1`) and on its candidate. Independent, so promote
it to `work/finding-copy-clause-checks-first-receiver-arg/` before the parent folder is closed.

## Observed (type check only)

```drift
module main;
import std.core as core;
pub struct Cat { pub n: Int }
pub struct M<K, V> { pub k: K, pub v: V }
implement<K, V> M<K, V> {
	pub fn c(self: &M<K, V>) nothrow -> Int require V is core.Copy { return 1; }
}
fn go(b: &M<Int, Cat>) nothrow -> Int { return b.c(); }
pub fn main() nothrow -> Int { return 0; }
```

compiles without a diagnostic. `Cat` is not `Copy`; the call must be refused.

## Confirmed (code path)

`lang/driftc/checker/call_resolver.py`, `resolve_method_call`: when the whole clause is one atom naming a trait called
`Copy`, the candidate is accepted if `is_copy(receiver_args[0])`, whichever impl parameter the clause names. The trait is
compared by bare name, so a user trait named `Copy` takes the same path. (A clause on the method's own parameter no
longer does; the parent fixed that.)

## Proposed

Look up the receiver argument of the parameter the clause names (`impl_subst_req`, computed just below), and compare the
canonical trait key. Regression: the program above, plus `M<Cat, Int>`, which must stay accepted.
