# Progress

Implementer-owned.

## 2026-12-25: research pass (no code change)

- Source commit `9f5ba89a`. Result in `DIAGNOSIS.md`. Only this folder changed; no version bump.
- Outcome: the verifier errors are a false positive. The linker (bfd) merges string suffixes in `.debug_str`, which is
  valid; the LLVM verifier assumes nobody does that. Names are identical with and without the merging. Plain C has the
  same result.
- FINDING.md claims that did not hold: "the bad DWARF comes from what driftc emits" (driftc's object is clean) and
  "gdb tests still pass, so the damage is partial" (the gdb runner looks in a directory that does not exist and runs no
  cases).
- Refactor triggers: none fires.
- Proposed for Job 00H: one regression test, no product change. The test text is in `DIAGNOSIS.md` section 7.
- Owner decisions are listed in `DIAGNOSIS.md` section 6.
- Not run: gdb and lldb (not in the image), ASAN with clang 19 (no runtime library), package consumers.

## 2026-12-25: response to review

Both findings accepted and fixed in `DIAGNOSIS.md`.

- Reproduction (section 1.1): one loop now gives each compiler its own build root, archive, binary and extraction
  directory, and reports build and extraction errors. Run from an empty temp directory: 1394 errors in both e2e
  binaries, 19 clean members in each archive, and the members name the compiler that built them.
- Proposed test (section 7): it now opts its debug binaries out of the session lane audit. Run with the repository hooks
  on, it passes in both lanes. Without the marker the session fails, as the review said.
- Also corrected: bfd is this image's default `ld`, not something the e2e runner or `--linker ld` forces. Commands added
  for the string comparison and the small repros.
- State: awaiting review.
