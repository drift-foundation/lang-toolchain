# Finding: A reference returned by a call, or held inside a value, takes no loan

LANGUAGE_BUG. Found while working on `work/finding-array-mutator-element-borrow` (its parent then; promoted since). Observed on 860e6b9e. Repro: `repro.drift` next to this file.

- **Fixed by the parent:** `xs.get(0)` on `Array`, stored, matched directly or passed as an argument; a direct match on a call that returns
  `Optional<&mut T>`; the variable of a `for` loop when it is a reference.
- **Observed, still open:** each of these compiles, and the later read sees freed memory, for a built-in mutator, a `&mut` parameter call and a
  plain assignment alike: `val r = f(xs[0])` with `f(p: &Int) -> &Int`; `val v = View(r = &xs[0])`; `val v = [xs.get(0)]`; a callback that captured one, `core.callback0(| | captures(copy r) ..)`; `val v = xs.range()`; `d.at(0)` and `d.get(0)` on
  `Deque`; `m.get(k)` on `HashMap` and `TreeMap`. Also `it.next()` called by hand,
  and a `for` variable that is a struct with reference fields (`HashMapItemRef`). The list, the callback and `HashMapItemRef` were only compiled, not run. The run-time check of an iterator does not help: it is in
  `next()`, so it does not run between a change and a later read of the item already handed out.
- **Confirmed:** `borrow_checker_pass.py::_carried_loans` decides which borrows the value of an expression carries. For a call it knows
  only a built-in method marked `borrows_receiver` (`get`), `Optional<&mut T>` (tied to the receiver or the first argument), a constructor, and the
  `iter` / `next` calls the compiler writes for a `for` loop. Only a binding of type `&T`, `&mut T` or `Optional` of these holds loans.
- **Open (language question):** which argument a returned reference borrows from when several are references, as in `get(self: &M, key: &K) -> Optional<&V>`.
  Tying it to every reference argument rejects valid code. Related: `work/finding-ref-containing-type-escape`, the same values escaping a scope.
