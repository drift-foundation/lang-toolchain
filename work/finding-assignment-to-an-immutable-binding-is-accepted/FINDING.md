# Finding: an assignment to a `val` or a `const` is accepted

LANGUAGE_BUG (invalid code accepted), open. Met while fixing `work/finding-local-named-like-a-const-reads-the-const`; older than that work and independent of it.

- **Observed** (`45b43eb4`): `repro.drift` (`val N: Int = 7; N = 8; return N;`) compiles and exits 8. With `const N: Int = 7;` the assignment is lost and the exit code is 7. With a `val` that a callback captures with `captures(move N)`, an assignment in the callback is accepted as well, and lost (exit code 7). The specification calls a `val` a binding that cannot be rebound.
- **Observed:** `N += 1` is rejected ("cannot assign through an immutable binding"), and so is an assignment in a lambda that captures the name implicitly.
- **Open:** the plain assignment in `lang/driftc/type_checker.py` (`HAssign`) has no such check for a bare name; whether in-tree code relies on that was not looked at.
- **Observed** (`53308a6b`): an assignment to an element of a block constant (`const N: Array<Int> = [4, 7]; N[0] = 1; return N[0];`) passes the checker and stops the compiler with a traceback ("SSA: load before store for local 'N'"). For a module constant the same assignment is rejected.
