# Plan (proposed, not started)

1. Regression first: every rejected body of `FINDING.md`, in an immediate lambda and in `core.callback0`; an explicit list that omits the name must give the "not listed in captures(...)" error.
2. Make the capture walk complete over the HIR node kinds instead of adding one case per position; arm binders and arm locals stay lambda-local.
3. Test the open question: a write, `&mut` borrow or move only inside an arm, with a read outside.
4. An explicit list now has to name such uses: enumerate the corpus before landing.
