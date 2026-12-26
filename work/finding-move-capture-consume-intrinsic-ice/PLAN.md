# Plan (proposed, not started)

1. Regression first: both programs compile and run (one `destroy` per value), next to their `move a` twins.
2. Rule on the implicit-move refactor trigger.
3. Route the bare-name consume of a move-captured local through the capture-slot helper, or reject the bare name with the `use move` hint if the owner rules that way.
