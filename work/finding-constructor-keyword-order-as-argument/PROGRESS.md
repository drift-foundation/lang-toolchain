# Progress

State: fixed, awaiting review. Base 72635a84, version 0.41.0, ABI 23.

Fixed together with named fields of variant constructors in method arguments. The inference in FINDING.md is confirmed and the place is known: resolving
a constructor moved the named arguments to `args` in source order and cleared `kwargs`; typing the same call again found positional arguments. An
argument is typed again against its parameter, and a generic body again for each instance. `HCall.ctor_arg_names` keeps the names.

Test: `test_named_fields_out_of_order` in `lang/tests/driver/test_nested_call_argument_of_method_call.py`. It also covers the instance of a generic function.
`repro.drift` is one of its cases; a constructor called through a module (`lib.Pair(b = 1, a = 3)`) takes the same path and has no case of its own.
