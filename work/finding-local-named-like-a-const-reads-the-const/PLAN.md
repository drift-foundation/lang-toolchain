# Plan (proposed, not started)

1. Regression first, compiled and run: a parameter, a local, a pattern binder and a lambda parameter named like a constant, with the constant's type and with another type.
2. Let a recorded binding win over the constant table in the lowering of `HVar`.
3. Look for other lookups by name that ignore `binding_id`.
