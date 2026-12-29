# Progress

**LANGUAGE_BUG · awaiting review**

On 7354285e the seven positive driver cases in
`lang/tests/driver/test_explicit_borrow_capture_deref.py` failed.
The compiler rejected `*x` and `*x = 4` with “deref requires a reference
value” and checked `x += 4` against RefMut. The first fix passed all ten
cases, including the three rejection tests. It carried explicit modes
into the hidden function check, recorded reference and value uses for
MIR lowering, and checked assignment against the captured storage.

On 8d3e68d0 the four positive cases in
`lang/tests/driver/test_nested_explicit_borrow_capture.py` still failed
with the dereference diagnostic. An implicit inner lambda lost the
outer binding's mode. The revision retains that information on TypedFn
and maps it to the inner capture's binding id and borrow mode. Coverage
includes reads, a write visible to the owner, two implicit levels and
rejection of a write through a shared outer borrow.

No entry in `doc/refactor_triggers.md` fired. This concerns reference
typing and lowering, with no new ownership transfer, lifetime or escape
rule. The compiler remains at 0.41.0 and the runtime ABI at 23.

**Open for Slawomir.** The value reads in `x = x + 1` and `x + w` remain
accepted as pinned by existing tests. PLAN.md asks how those forms
should relate to §22.2.2's prohibition on implicit auto-dereference
rewrites. This fix leaves that question and the specification unchanged.
