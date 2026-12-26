# Plan (proposed, not started)

1. Regression first: memcheck carrier; `s;` and `h.s;` controls stay clean.
2. Release a discarded owned `String` rvalue (call result, concatenation), not a discarded read of a place.
