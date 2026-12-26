# Plan

Proposed: never register a REF / REF_MUT capture slot for drop. Tests: destructor count for implicit, `captures(&x)` and `captures(&mut x)`; a struct, `Array<Int>`, `Array<String>`; compile-and-run and memcheck.
