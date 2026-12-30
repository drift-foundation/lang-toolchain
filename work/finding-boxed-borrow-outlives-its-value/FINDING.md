# Finding: a value can be moved while a local callback still borrows it

LANGUAGE_BUG (memory error from safe code), open. Found while fixing `work/finding-lambda-in-catch-arm-uses-binder`, whose review asked for the same check on a caught error. That case is fixed; this is about every other value.

- **Observed** on 72635a84, and unchanged by that work: `repro.drift` compiles and aborts with `[drift:contract] String tombstone observed (byte access)`, exit 134. `core.callback0(| | => size(d.s))` borrows `d.s`, `eat(move d)` empties it, `f.call()` reads it.
- **Expected:** `cannot move 'd' while borrowed` (spec 22.2.1: the read captures `&d`).
- **Confirmed (code path):** `borrow_checker_pass.py` takes no loan for what a boxing call borrows. `validate_lambdas_non_retaining` only proves that the box stays local, not that the value stays valid.
- **Proposed:** `_boxed_error_loans` does it for caught errors: a loan at the boxing call, held by the callback's binding up to its last use. Without its test for an error it covers every shared capture; `&mut` captures (`| | => { c = 8; }`) need `LoanKind.MUT`.
- **Open:** this rejects programs that work today, such as `val f = core.callback0(| | => get(c)); c = 2; f.call()`. It needs a migration note and a scan of the tree.
- **Related, observed:** `core.callback3` to `callback6` and the throwing forms reject a lambda that borrows anything but a caught error (`closures with borrowed captures are non-escaping in v0`), also when the box stays local: `_CALLBACK_WRAPPER_NAMES` in `borrow_checker_pass.py` lists the wrappers of 0 to 2 parameters only (`_boxes_only_error_borrows` is the exception). Do not add the others before the loans exist.
- **Second hole, observed** on 72635a84: `repro_method.drift` passes `| | captures(&d) => ..` to a method that returns its callback; the program compiles and aborts (exit 134). For a function `borrow_checker_pass.py` reports `E_ESCAPE_THREAD`; the argument loop for method calls does not look into the box that the compiler makes. `_check_boxed_error_escape` closes this for caught errors only.
- **Related, observed** on 72635a84: assigning such a lambda (`f = | | captures(&d) => d.byte_length();`) ends in an internal error (`No MIR lowering for expr HLambda`) instead of the message that a `val` gets.
