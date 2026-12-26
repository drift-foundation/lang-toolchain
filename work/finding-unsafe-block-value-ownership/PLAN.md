# Plan (proposed, not started)

1. Regression first: the three programs compile and exit 0, memcheck clean.
2. Type the result expression inside the block's scope (checker), and lower it before the block's locals are dropped, copying or moving the result out first (lowering).
