# Finding: `make_array().len` never releases the array

LANGUAGE_BUG (leak), open. Met while fixing `work/finding-branch-only-temp-leak` (0.41.0); no branch is involved, and the result is
the same on that fix's source commit `7354285e`.

**Observed.** `repro.drift`: `val n = words("a").len;`. Exit 0; valgrind: 32 bytes definitely and 38 indirectly lost, the array
and its two Strings. `words("a")[0].byte_length()` and passing the array to a `&Array<String>` parameter do not leak.

**Confirmed** (final MIR). `Call(words)`, `ArrayLen`, and no local or drop for the array. The `len` branch of `_visit_expr_HField` in
`lang/driftc/stage2/hir_to_mir.py` returns before the general field path, which materializes an owned subject as `__field_src_*`.

**Open.** Whether `.cap` / `.capacity` / `.gen` and a `String`'s length field have it too.
