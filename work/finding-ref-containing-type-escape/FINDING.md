# Finding: a value whose type contains a reference can outlive its referent

LANGUAGE_BUG. Job 00K item 1b and N1 (`work/finding-open-bug-recheck/PROGRESS.md`). Observed on 7e5ac403.

- N1: `work/finding-open-bug-recheck/repros/1-boxed-callback-captures/b_general_variant_ref_return.drift` and `b_general_optional_ref_return`
  (`fn make() -> Optional<&Handle> { val h = ...; return Optional::Some(&h); }`) compile and return garbage (112,
  expected 42).
- 1b: `b_escape_via_variant_ref` (callback captures a user variant holding `&Handle` and is returned): compiles;
  debug lane reads a dead frame. Control `b_escape_ref_direct` (a plain `&T` capture) is rejected.
- Expected (§4.12: references are invalid at scope exit): rejected.
- Confirmed: `lambda_validate.py::_is_ref_valued_type` recognises only `&T` and `Optional<&T>`; return/store
  escape checks in `type_checker.py` have the same shallow test.
- Not in scope: the precision limit `b_local_alias_rejected` (`val cb2 = move cb` rejected); optional, later.
