A trait method called on a type variable (`require T is Put`) is covered by the section on
trait implementations below.
### A trait method that keeps its argument is seen through a generic function

**LANGUAGE_BUG: a reference kept by a trait implementation was not reported (use after free).**
A generic function that calls a trait method on a type variable was judged by the parameter
types of the method.  They do not show a store through a shared receiver:

```drift
trait Put { fn put(self: &Self, h: &Handle) nothrow -> Void; }
struct Keeper { pub c: core.Cell<Optional<&Handle>> }
implement Put for Keeper { pub fn put(self: &Keeper, h: &Handle) nothrow -> Void { self.c.set(Optional::Some(h)); } }
fn feed<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { Put::put(s, h); }
fn hold(s: &Keeper) nothrow -> Int { val h = Handle(tag = 42); feed<type Keeper>(s, h); return 0; }
```

With the stdlib as a package, as in a deployed toolchain, `hold` compiled, and reading
`s.c` after it read the dead frame.  A check (`--test-build-only`) reported nothing; only a
full build with the stdlib from source did.  Now every build reports it at the call:
`cannot store a reference to 'h' through parameter 's': 'h' does not outlive the call`.
An implementation that keeps its argument for good (in the global registry) is covered too.

- Such an implementation counts for the calls that it can matter to: those with a type
  argument that is the type it is written for, or is built from it (`Wrap<Keeper>`).
  `feed` with another type is judged as before, also in the same program.
- The generic function may be in a package that does not know the implementation, and may
  reach it through functions of other packages, the stdlib included.  The compiler then
  type-checks the generic functions of the packages again, as for an interface
  implementation (section above).
- When the generic function gives a local of its own to the method, the error is in its
  body, but only if the program calls it with such a type.  For a function of a package the
  message ends with `(in a function of package 'acme.lib', with the trait implementations of
  this program)`.
- A trait method named `call` that is called on a type variable is judged in the same way.

A program without such an implementation compiles as before, and a package built from it is
unchanged; the stdlib has none.

**Not covered.** The type arguments of one call are not told apart, nor are the traits of a
type: a call `both<type Idle, Keeper>(..)` is judged as if `Idle` kept its argument as well,
and is rejected if that would be wrong.  What a destructor (`Destructible.destroy`) that runs
at the end of a scope does to references is not analysed.

**Migration.** Code that is now rejected kept a reference past its referent: let the
implementation keep an owned value, or pass it something that lives as long as the value
that keeps it.  For a call with several type arguments that is rejected although the kept
reference is in order, call the method in two functions.  Neither the package format nor the
runtime ABI changes, and packages need no rebuild.

Tests: `lang/tests/driver/test_trait_method_implementations.py`.

