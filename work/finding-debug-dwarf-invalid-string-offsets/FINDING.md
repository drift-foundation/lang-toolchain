# Finding: debug-lane binaries fail `llvm-dwarfdump --verify` (invalid string offsets)

LANGUAGE_BUG (toolchain: debug info). Baton Job 00H, labels `0.41`, `bug`.

## Observed (LLVM phase 1 probe, Job 00D, main b7ef229f, 2026-12-23)

`llvm-dwarfdump --verify` (23.1.8) on the debug-lane binary of the e2e case `throw_catch_print`
(`lang/tests/codegen/e2e/throw_catch_print/`) reports `Section contribution contains invalid string offset occurred
1388 time(s)`, identically for the clang 23 and clang 19 builds. Every runtime archive object verifies clean with
either clang, so the bad DWARF comes from what driftc emits (Inferred), not from the runtime C code.

## Impact (Inferred)

Debuggers may show wrong or missing names for Drift code; any tool that validates DWARF (packagers, symbolizers,
crash reporters) may reject or mis-read our binaries. gdb tests (`lang/tests/gdb/`) still pass, so the damage is
partial.

## Open

Which section/attribute (`.debug_str_offsets` contribution header, `DW_AT_str_offsets_base`, DWARF 5 vs 4 form mix
between driftc's IR and clang-compiled objects at link time) is wrong, and whether it comes from driftc's LLVM IR
debug metadata or from how objects are linked.
