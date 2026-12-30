# Finding: two values can hold an exclusive reference to the same place

LANGUAGE_BUG (exclusivity, spec §1.3 and §3), open. Found while fixing `work/finding-by-value-operand-read-through-reference/`, in the review of
that Job. Top-level: it is a borrow-checker question and needs none of that Job's changes.

**Observed** on `bb20e10a` and on that Job's candidate: `repro.drift` compiles, exits 0 and prints `bare 12`, `ctor 12`, `field 22`. In each
function two `Link` values hold a `&mut Cell` to one `Cell`, and a write through the second shows in the first.

| Written | Today |
|---|---|
| `val a = Link(r = r); val b = Link(r = r);` with `r: &mut Cell` | accepted |
| `val a = Link(r = &mut c); val b = Link(r = &mut c);` | accepted |
| `val a = Link(r = &mut *h.r); val b = Link(r = &mut *h.r);` with `h: &mut Link` | accepted |
| `val a = &mut *h.r; val b = &mut *h.r;`, both used later | rejected ("cannot take mutable borrow while borrow active on 'h'") |
| `val a = r; val b = r;` | rejected ("cannot copy 'r'") |
| `Link(r = h.r)`, a field read by value | rejected since that Job (`E_FIELD_COPY_THROUGH_REF`, `E_OWNED_FIELD_COPY`) |

**Inferred** (review of that Job, from the source): a borrow made for a constructor argument is a temporary loan that ends when the constructor
returns; no loan is bound to a struct result (`lang/driftc/borrow_checker_pass.py`, `_loans_through_ref` / `_bind_loans`). The bare `r` is let
through by the call-argument rule in `lang/driftc/type_checker.py`, which skips every argument of a reference type.

**Not checked:** variants (`Optional::Some(&mut c)`), a generic function that returns its argument, and how much in-tree code stores one `&mut`
variable twice.
