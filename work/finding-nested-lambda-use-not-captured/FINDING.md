# Finding: A use inside a nested lambda is not a use of the lambda around it

LANGUAGE_BUG. Found while fixing `work/finding-lambda-captured-array-reference`. Observed on 81ce1225 and unchanged by that fix. Repro: `repro.drift` next to this file.

- **Observed:** a name used only in the inner of two implicit-capture lambdas is `unknown name 'd'`. When the outer body reads `p: &mut Array<Int>` and only the
  inner one changes it (`(| | nothrow => { (| | nothrow => { p.push(9); })(); return p.len; })()`), the outer captures `&p` and the inner use is
  rejected: `cannot take mutable borrow while borrow active on 'p'` (on 81ce1225: an internal MIR lowering failure).
- **Confirmed:** `stage1/capture_discovery.py::_walk_expr` returns at a nested `HLambda` ("captures are per-lambda").
- **Works:** the outer body uses the name at least as strongly itself.
