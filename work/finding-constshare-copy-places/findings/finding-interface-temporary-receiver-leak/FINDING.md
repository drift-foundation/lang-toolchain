# Finding: an interface value returned by a call and used as a receiver is never released

LANGUAGE_BUG (leak), open. Parent: `work/finding-constshare-copy-places/`, where it was met while writing a test. Independent of it: promote
it to `work/` when the parent closes.

**Observed** (source commit `eaaa51be`, valgrind). `repro.drift` calls `mk(5).id()`, where `mk` returns an interface value around a struct that
holds a `String`. Exit 0, 19 bytes definitely lost (the String). A `ConstShare` payload loses its 32-byte box in the same way. With
`val m = mk(5); m.id()` nothing is lost.

**Inferred.** The temporary that holds the receiver has no owner slot, so no cleanup sees it. Not traced further.
