# Plan

Proposed: have the type checker mark the call from the schema's `self` mode, as it marks built-in array mutators (`HMethodCall.mutates_receiver`); the borrow checker and capture discovery already read the mark. Check interface receivers captured by lambdas.
