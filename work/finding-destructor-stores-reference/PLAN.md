# Plan

1. Regression: `repro.drift` rejected by a check and by a compile; the same for a field and an array element of such a type; valid
   companions that run (the destructor stores a reference that lives long enough, or stores none).
2. Proposed: when a type has a destructor whose summary stores or keeps something (own, or of what it owns), apply that summary where
   a value of the type is dropped; the end of the scope of its binding is the conservative choice.
