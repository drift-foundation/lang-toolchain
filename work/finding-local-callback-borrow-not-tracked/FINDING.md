# Finding: the borrow of a callback that stays local is not tracked

LANGUAGE_BUG (use after move accepted from safe code), open. Met while fixing by-value lambda captures that were not checked as reads (0.41.0); independent of that fix, and the same before and after it. Repro: `repro.drift` next to this file.

A lambda in `val cb = core.callback0(..)` that borrows implicitly (a method call on a captured value or field, or passing it to a `&T` parameter) is accepted when `cb` is only called or passed to a parameter that does not keep it.

- **Observed:** moving the captured value between the creation of `cb` and `cb.call()` compiles. `d.s.byte_length()` aborts (String tombstone); a plain `String` captured the same way too. `peek(d)` with `fn peek(d: &D)` reads the emptied value and happens to return the old number.
- **Observed:** creating `cb` after the move (`val a = eat(move d); val cb = core.callback0(| | nothrow => d.s.byte_length());`) compiles and aborts as well.
- **Observed:** passing the lambda straight to a function (`run(| | => d.s.byte_length())`) after the move is rejected, `cannot borrow from moved or uninitialized 'd'`. `captures(&d)` in the `val` form is rejected as an escaping borrow.
- **Confirmed (code path):** `stage1/lambda_validate.py::_check_boxed_capture_escapes` accepts these callbacks on purpose. `borrow_checker_pass.py::_add_lambda_capture_loans` is called for immediate lambdas and for lambda arguments of annotated parameters, not for the lambda argument of a `core.callbackN` wrapper that is bound by `val`.
- **Open:** whether a write to, or a `&mut` borrow of, the captured value while `cb` is live is missed too (likely, not tried).
- **Observed (2026-12-30, e671ceba):** the same with a reference captured by value. `val r = &h; val cb = core.callback0(| | captures(copy r) nothrow => { return r[0]; }); val _e = eat(move h); return cb.call();` with `h: Array<Int>` compiles and reads the freed array (SIGABRT). In a generic function too (`f<T>` captures its `x: T`, `T` holds a reference, and moves the referent it also got before `cb.call()`): the per-instance capture check exempts a callback that is only called where it is made. A loan for borrow captures alone (plan step 2) does not cover this form.
