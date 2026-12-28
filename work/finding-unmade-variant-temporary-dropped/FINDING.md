# Finding: a variant temporary of a branch that did not run is dropped from uninitialized storage

LANGUAGE_BUG (memory unsafety in an accepted, safe program), open. Met while fixing `work/finding-branch-only-temp-leak`
(0.41.0); not caused and not changed by that fix: same result on its source commit `7354285e`.

**Observed.** `repro.drift`: `val g = k ? has(opt("v")) : false;` with `k` false, `opt` returning `Optional<Res>`, `Res` with a
destructor. Prints `after`, then `[drift:contract] malformed String handle: nonzero len, NULL storage`, exit 134. With
`Optional<String>` in place of `Optional<Res>`, or with `k` true, the program is right.

**Confirmed** (final MIR). `__borrow_tmp*` is path-dependent at the scope's `CleanupHook`. `cleanup_authoring` drops a
path-dependent variant or array without a flag, because `zero_storage_drop_safe` says that dropping zeroed storage does
nothing. But nobody zeroes this local: `ownership_normalization` (R1) zeroes the Strings, the arrays and
`nullsafe_destructible_locals`, and `DropClassifier.is_nullsafe_drop` is false for a variant with a payload that has a
destructor. The local's address is taken, so it is an `alloca`, and the drop reads the tag from it uninitialized.

**Inferred.** `Optional<Arc<T>>` is hit as well (`Arc` has a destructor). A local whose address is not taken is safe: SSA gives
zero on the path without a store (`k ? (match opt("s") {...}) : 0` is right).
