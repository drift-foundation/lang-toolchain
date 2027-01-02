# Finding: a destructor that stores a reference held by the value is not judged

LANGUAGE_BUG (use after free in safe code), open. Met while closing `finding-trait-method-shared-receiver-store` (0.41.0);
independent of it: no generic function and no package is involved.

**Observed.** `repro.drift`: `Late` holds `out: &Slot` and `h: &Handle`; its `destroy` puts `h` into the `core.Cell` of `out`.
`hold` makes a `Late` with a local `Handle` and the caller's `Slot`. The program compiles (stdlib from source, `--dev`)
and reads the dead frame of `hold`: exit code 192 in one run, neither 42 nor 1.

**Confirmed (code path).** `lang/driftc/stage1/ref_origins.py` applies summaries at calls written in the HIR. A value that is
dropped when its scope ends has no call there, so what its destructor does to references is applied nowhere.

**Open.** Values that own such a value (a struct field, an element of an array, `Optional`), `core.drop_value`, an assignment that
drops the old value, a type variable, the destructor of a value that a callee drops.
