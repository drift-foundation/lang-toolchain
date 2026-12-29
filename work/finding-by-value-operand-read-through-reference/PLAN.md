# Plan (proposed)

1. Regression first: `eat(h.res)` and a constructor field through `&` and `&mut` as driver negatives; Copy, `String` and ConstShare fields stay accepted.
2. Drop the `_field_read_through_ref` exemption in `_check_owned_field_call_operands`, or report the general "cannot copy value" error there.
3. Owner decision for `std.log` `LoggerConfigBuilder.build`; then `std.io` `configure_file` and `ExecutorPolicyBuilder.build`.
4. Count the uses in `examples/`, the e2e corpus and downstream before choosing the version.
