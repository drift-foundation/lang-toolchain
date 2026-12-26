# Plan

Proposed: move the `LoadRef` after the argument lowering in every branch (push, insert, set, remove, swap_remove, swap, reserve, extend, truncate, remove_range). `insert` also evaluates its value before its index; settle the order in the same change. Tests: compile-and-run per method with an argument that grows and one that shrinks the array, String elements, memcheck.
