# The receiver of an interface implementation is not checked against the interface

LANGUAGE_BUG (suspected; invalid programs are accepted and miscompiled), open. Compiler 0.41.0, on 09c58783. Found while fixing
`implement I<Int> for W`; needs no generics and is the same for generic interfaces. Repro: `main.drift`.

- **Observed:** the interface says `self: &Self`. An implementation with `self: W` compiles; through the interface `main.drift` exits with 144, not 42.
- **Observed:** an implementation with `self: &mut W` compiles too, and changes the value through a `val` of the interface type
  (`self.t = self.t + 1` from 20: two calls return 21 and 22).
- **Confirmed:** `validate_interface_impls` (`lang/driftc/type_checker.py`) skips the parameter `self` after checking its name.
- **Inferred:** the vtable thunk passes the data pointer as declared by the interface; the method with `self: W` reads the pointer as a `W`.
- **Open:** `self: &W` where the interface says `&mut Self` looks harmless; whether it is meant to be accepted.
- **Open:** an implementation without `nothrow` of a `nothrow` interface method is accepted; what happens when it throws was not tested.
