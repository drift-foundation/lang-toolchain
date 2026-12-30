# A summary read from a package does not know the consumer's implementations of an interface

Parent: `work/finding-ref-containing-type-escape` (N1, origin analysis). Found by the second review of Job 01W
(its F5), 2026-12-29. LANGUAGE_BUG: yes, if the inferred program compiles (read after free in safe code).
Not reproduced: nobody has built the package yet.

## Confirmed (code paths, compiler 0.41.0, ABI 23)

- `RefOriginAnalysis.dispatch_targets` (`lang/driftc/stage1/ref_origins.py`) answers a call of an interface
  method with the union of the summaries of the implementations found in `signatures_by_id` of the compilation
  that runs the analysis.
- A consumer of a package does not type-check the bodies of the package's generic functions. The analysis has
  no body for them and takes the summary the package build computed (`origin_summaries` in the module
  payload, `external_summaries`). A non-generic package function is analysed again by the consumer.
- The exported summary is a set of atoms over the function's parameters. It does not say that it was computed
  from an interface call, nor which implementations that call was resolved to.

## Inferred (not run)

A package whose generic function calls an interface method with a local of its own, accepted at package build
because every implementation the package declares leaves the argument alone:

```drift
module lib;
pub struct Handle { pub tag: Int }
pub interface Sink { fn put(self: &mut Self, h: &Handle) nothrow -> Void; }
pub struct Null { pub n: Int }
implement Sink for Null { pub fn put(self: &mut Null, h: &Handle) nothrow -> Void { self.n = h.tag; } }
pub fn feed<T>(s: &mut Sink, x: T) nothrow -> Void { val h = Handle(tag = 42); s.put(h); }
```

A consumer that adds an implementation which keeps the argument:

```drift
module main;
import lib;
pub struct Keeper { pub h: &lib.Handle }
implement lib.Sink for Keeper { pub fn put(self: &mut Keeper, h: &lib.Handle) nothrow -> Void { self.h = h; } }
pub fn main() nothrow -> Int {
	val a = lib.Handle(tag = 9);
	var k: lib.Sink = Keeper(h = &a);
	lib.feed<type Int>(k, 1);
	..read through k..
}
```

Expected by the code paths above: `feed` has the empty summary in the package, the consumer applies it, and
`Keeper.h` points at the dead local `h` of `feed`. With `lib` compiled from source in the same program the
analysis sees `Keeper.put` and rejects `feed` (store through parameter `s`).

The second shape is the same with the roles turned: the generic package function passes its *parameter* on
(`s.put(x)` with `x: &Handle`), and the consumer's implementation stores it; the summary lacks the store edge
from `x` to `s`, and a caller that passes a short-lived `x` is accepted.

## Why a flag and a conservative fallback are not enough (analysis of the fix shapes)

- "Mark the summary as depending on an interface call and let the consumer fall back to the summary by
  parameter types" does not close the first shape: the summary by types says what the callee may do with its
  *arguments*; it cannot say that the callee hands a local of its own to the receiver. The dangling reference
  is to storage of the callee, which no caller-side assumption about arguments covers.
- Reporting an error whenever a consumer implements an interface that a generic package function calls would
  reject ordinary valid programs (an iterator or a getter implementation returns a reference derived from
  `self`, which is a non-empty summary), with nothing the user could change.

## Open

- Whether the second shape can also be reached through the stdlib package today: needs a list of the generic
  stdlib functions that call an interface method on a parameter (`dispatch_targets` call sites during the
  stdlib build).
