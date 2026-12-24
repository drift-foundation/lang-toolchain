# Job brief: reject generic interface implementation targets

Read `FINDING.md`. Log in `PROGRESS.md`. AGENTS.md applies (regression first).

- The checker rejects `implement<...> I for X<...>` when `I` is an interface, at the header, with one clear
  diagnostic (interfaces are implemented for concrete types; a generic type can implement a trait). Generic trait
  impls and generic inherent impls stay accepted. Remove the now-dead deferral (`_iface_generic_impl_bases`) and
  the codegen path that crashed, or turn it into an internal assertion.
- Fix the two misleading diagnostics 00K found if they survive the `require` Job: `c_iface_bound_ref_widens`
  ("'T' does not implement") and `e_let_position_widening` ("initializer type 'Ref' does not match declared type
  'Ref'": name both full types).
- Tests: negatives (owned and borrowed upcast shapes, across packages), positives (generic trait impl, concrete
  interface impl). Version: compiler minor in the 0.40.0 soundness batch; history entry. Gate + named tests only.
