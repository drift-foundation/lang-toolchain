# Plan (proposed, not started)

1. Regression first: `main.drift` compiles and exits 42, with the parent's module before and after the child's in name order, and from a package.
2. Visit the parents in the alias pass; declare the interfaces of all modules before any parent is looked up.
