# Plan

1. Owner decision first: reject a borrow of an arm-result temporary that escapes the arm, or extend the temporary to the
   enclosing scope. Rejecting fits "borrowed references are invalidated at scope exit" (spec 4.12).
2. Regression first: (a), (b), (c), the catch form of (b), the same shapes for a ternary and for `&&`/`||` operands.
3. Rejecting: add the borrow-checker rule for `match` and `try` arm results, then let the parent's catch-arm scope own
   result temporaries. Extending: register them in the enclosing scope and admit `__borrow_tmp*` to `drop_flags`.

Version: minor either way.
