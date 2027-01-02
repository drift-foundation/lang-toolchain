# Finding: a program cannot use a package that exports a constant array

LANGUAGE_BUG (valid code rejected), open. Met while fixing `work/finding-constant-array-lent-to-a-function-is-freed`; older than that work and independent of it.

- **Observed:** a package with `export { X };` and `pub const X: Array<Int> = [4, 7];` is emitted without an error. Compiling any program with `--dep` on it stops with `<package>:?:?: error: exported const 'X' has unsupported literal value kind`. The specification (3.9) allows constant arrays and says that the type and the value of an exported constant are part of the module interface. A constant array that the package keeps to itself works, also in a generic function that the program instantiates.
- **Confirmed (code path):** the check of exported constants in `lang/driftc/packages/package_validate.py` accepts a `bool`, `int`, `float` or `str` value only.
- **Open:** whether the payload already holds the list in a usable form. If it does not, the fix changes the payload format and bumps `PAYLOAD_VERSION`.
