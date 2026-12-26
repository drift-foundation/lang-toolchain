# Finding: a generic function's escaping callback is not checked again per instantiation

LANGUAGE_BUG (suspected). Found while fixing the capture part of `work/finding-ref-containing-type-escape` (Job
"1b", 0.40.0). Independent of it: it also affects a plain `&T`, and it was so before that Job. Top-level, because
it may outlive that finding. Not fixed there.

**Observed** on 81ce1225 and on the 1b candidate (both accept; `--test-build-only` exit 0, the linked program runs 42
only because the dead slot is not overwritten):

```drift
module main;
import std.core as core;
pub struct Handle { pub tag: Int }
fn keep<T>(x: T) nothrow -> core.Callback0<Int> { return core.callback0(| | captures(move x) nothrow => { return 42; }); }
fn make() nothrow -> core.Callback0<Int> { val h = Handle(tag = 42); val r = &h; return keep<type &Handle>(r); }
pub fn main() nothrow -> Int { val cb = make(); return cb.call(); }
```

The same with `T = MaybeRef<&Handle>` (a variant holding the reference) is accepted too. Written without the generic
function (`return core.callback0(| | captures(copy r) ..)` in `make`), both are rejected with `E_ESCAPE_REF_CAPTURE`.

- Expected (§4.12: references are invalid at scope exit): rejected, at the call that instantiates `keep` with a type
  that holds a reference, or at the capture in the instance.
- **Confirmed:** the boxed-capture escape check (`stage1/lambda_validate.py::_check_boxed_capture_escapes`) runs from
  `driftc.py` over `typed_fns`, the bodies as written. In `keep` the captured `x` has type `T`.
  `TypeTable.contains_ref(T)` answers UNKNOWN for a type variable, and the check rejects on YES only (before 1b: the
  shallow test answered "not a reference" for `T`).
- **Inferred:** the instantiated body (`keep<&Handle>`) is not passed through that check again. The hidden-lambda
  worklist re-validates lambda bodies that build nested lambdas, which is not this case. Not traced further.
- **Open:** where to reject. Re-running the check on each instance reports inside the generic function, possibly in
  the stdlib; a rule at the instantiating call (`T` is captured by an escaping callback, so `T` must not hold a
  reference) reports at the user's line but needs a per-function summary. The owner analysis planned for returned
  and stored values may subsume it.
- Suspected subsystem: lambda validation over generic instances (`driftc.py`, `lambda_validate.py`).
