# Plan (proposed, not started)

1. Regression first: both programs are rejected with `use after move`; a twin that moves on a path that cannot reach the handler stays accepted.
2. Find how the borrow checker joins the state on the edge into a catch block; a move made anywhere in the `try` body before a throwing point reaches the handler as "maybe moved".
