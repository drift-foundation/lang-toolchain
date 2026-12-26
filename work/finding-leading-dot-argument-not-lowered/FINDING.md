# Finding: A leading-dot argument (`xs.push(.len)`) crashes the compiler

LANGUAGE_BUG (spec "2.x. Receiver placeholder (`.foo`, `.foo(...)`)" is not implemented past the parser). Found while working on
`work/finding-array-mutator-argument-mutates-receiver`, on 2e6afaa4; independent of it. Not fixed.

- **Observed:** with `var xs = [1,2,3];`, `xs.push(.len);` ends in a Python traceback, `NotImplementedError: No HIR lowering for expr type
  Placeholder` (`stage1/ast_to_hir.py::lower_expr`). `xs.push(.remove(0));` and `s.byte_at(.byte_length() - 1)` stop earlier, in
  `parser/parser.py::_apply_postfix_suffixes`: `ValueError: Unexpected postfix child: leading_suffix`.
- **Confirmed:** the grammar wraps the call in `leading_suffix` (`grammar.lark`: `leading_suffix: call_suffix`), which
  `_apply_postfix_suffixes` does not know.
- **Open:** whether any placeholder form reaches HIR; only method arguments were tried, not `R[.len]`.
- When it is implemented, `xs.push(.remove(0))` must behave as `xs.push(xs.remove(0))`: the receiver place is evaluated once, the array is read
  after the arguments.
