# Plan (proposed, not started)

1. Regression first: `ref_to_local.drift` is rejected, `ref_to_temporary.drift` returns 0, memcheck clean.
2. Borrow checker: call `_check_value_outlives_locals` for the arms of a value `match` too. A reference to a binder of a
   by-value scrutinee needs a decision of its own; one to a binder of `match &x` stays valid.
3. Lowering: use `_hand_over_result_temps` for the result temporaries of an arm; best by sharing the method.
