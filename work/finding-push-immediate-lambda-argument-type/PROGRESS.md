# Progress

State: fixed, awaiting review. Base 72635a84, version 0.41.0, ABI 23.

Resolved together with the crash on `xs.push(f(| | => ..))`. The inference in FINDING.md is confirmed: the last typing of the arguments of a
method call (`type_checker.py`, `H.HMethodCall`) indexed the recorded parameter types from the receiver, so argument 0 was typed against the
receiver. `insert(0, ..)` worked because argument 1 was typed against the index. Parameters and arguments are lined up now.

Test: both forms of FINDING.md are in `lang/tests/driver/test_nested_call_argument_of_method_call.py` (`test_builtin_array_methods`).
