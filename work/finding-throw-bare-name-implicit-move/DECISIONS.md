# Owner rulings for Job 03A

Append only; a changed ruling is a new dated entry naming what it supersedes.

- 2026-12-28 owner (Job 03A): **B -- `throw` of a named value needs `move`, like `return move x`.** "I agree, move is consistent." `throw move e` becomes legal; a bare named non-Copy operand (`throw e`) is rejected with the usual `use move` hint (spec 1.3: "never silently moved ... not by a return"). Throwing a fresh value is unchanged and needs no `move` (`throw E(...)`). Migrate in-tree sites (stdlib, compiler-generated `throw self`, tests' programs only with approval for existing tests); downstream sites are listed in the release mail, teams migrate their own code.
- Open, needs approved wording before implementation: spec 14.3.2 says "Exception throws use constructor syntax only: `throw E(...)`", which as written forbids throwing a named value at all (also a caught or matched one). The Job proposes the 14.3.2 text first; it goes through an opposite-model review and then to the owner for approval.
