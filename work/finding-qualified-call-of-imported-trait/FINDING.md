# Finding: `Trait::method(x)` with a trait from another package stops with an internal error

LANGUAGE_BUG (internal diagnostic on a valid-looking program), open. Met while writing a regression for traits read from
a package (0.41.0). Not caused by that work: it happens for an ordinary trait method too.

**Observed.** Package `acme.err` exports `pub trait Plain { fn plain(self: Self) nothrow -> Int; }`. The program

```drift
module main;
import acme.err as err;
use trait err.Plain;
struct Code { pub n: Int }
implement err.Plain for Code { pub fn plain(self: Code) nothrow -> Int { return self.n; } }
fn go<T>(x: T) nothrow -> Int require T is err.Plain { return Plain::plain(move x); }
pub fn main() nothrow -> Int { return go<type Code>(Code(n = 40)); }
```

is refused with `error: internal: missing CallInfo for callsite_id in 'go' (ids: [0])`, at the call. With `x.plain()`
instead of `Plain::plain(move x)` such a call works.

**Open.** Whether `Plain::` may name a trait that is in scope through `use trait`, or must be written with the module
alias. Either way the answer must not be an internal error. Not tried: the trait in another source module.
