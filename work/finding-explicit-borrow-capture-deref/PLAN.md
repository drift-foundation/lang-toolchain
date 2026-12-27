# Plan

Proposed: give the name one type, `&T` / `&mut T`, in both checks and in lowering. Open (language question, needs Slawomir): `x = x + 1` and `x + w` on such a name are accepted today and pinned by tests, while the spec says there is no implicit auto-deref.
