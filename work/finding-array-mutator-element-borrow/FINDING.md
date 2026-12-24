# Finding: Array.push (and likely other mutating built-ins) ignores live element borrows

LANGUAGE_BUG. Job 00K N2 (`work/finding-open-bug-recheck/PROGRESS.md`). Observed on 7e5ac403.

- `work/finding-open-bug-recheck/repros/1-boxed-callback-captures/x_array_push_while_borrowed.drift`:
  `var xs = [42, 2, 3]; val r = &xs[0]; xs.push(9); return *r;` compiles and returns 0 (read after realloc).
- Control `x_control_push_via_fn` (the same mutation through a `&mut Array<Int>` parameter) is rejected.
- Expected (§1.3): rejected, "cannot mutate 'xs' while it is borrowed".
- Inferred: the built-in Array methods in `checker/call_resolver.py` record the receiver by value with no
  `&mut` mode, so `borrow_checker_pass.py` takes no loan. `insert`, `clear`, `reserve`, ... likely share it
  (00K tested only push).
