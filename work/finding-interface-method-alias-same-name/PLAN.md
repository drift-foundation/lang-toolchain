# Plan (proposed, not started)

1. Regression first: `repro.drift` compiles and exits 42; the same for a parameter, and for an interface from a package.
2. In the alias pass, visit the parameter and return types of interface methods as is done for trait methods. **Observed:** with
   that change on 4f49558f, `repro.drift` and the `l.P` case compile and exit 42. No other test was run with it.
3. The message for an unexported type changes (see FINDING.md): look for existing tests that expect the old one.
