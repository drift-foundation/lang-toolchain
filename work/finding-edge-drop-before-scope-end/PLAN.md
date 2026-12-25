# Plan

Do this before parent slice 3 and before `finding-conditional-discard-no-flag`. It depends on nothing and can go first.

1. Regression first, e2e fixture `conditional_move_drop_at_scope_end`: R75, R82, R83, both branches, for a `val`, a `var`, a
   parameter and a `match` binder, types Destructible struct, `Arc` with the last stake, `Callback0<Int>`; output after the `if`,
   then a nested block with a droppable local. The whole output is compared: no leak check can see this. Also shapes that are right
   today and must stay so: a second live local in the scope, two nested scopes that end together, and R76, R77.
2. Proposed: in `author_cleanup`, use the edge form only if the hook is the first instruction of its block (`hook_idx == 0` in the
   condition `all_pd_flag_managed`). Otherwise the flag-guarded drop at the hook, which exists already. Correct the module comment.
3. Stage-2 pins: a statement before the hook gives no drop on an edge and one guarded drop after the statement; without a statement
   the edge form stays; two hooks in one block keep inner before outer.
4. Existing tests: `stage2/test_cleanup_authoring_flag_guarded.py` pins the edge form with the hook first in its block. No test
   needed a change in the trial (below).

**Observed:** step 2 alone on the base gives R75, R82 and R83 the right order. 133 tests in 24 files pass on it, among them the
authoring, flag and match-arm files.

Not chosen: moving the preceding statements into account one by one (which of them can be observed). It saves a flag test in some
blocks and needs a list of harmless instructions that must stay right for ever.

Cost: a flag test at the end of the scope in place of a drop on an edge. Over the 836 fixtures only five different hooks have
flagged candidates alone, and in two of them something comes before the hook: `std.fs::read_to_string`, which every fixture
compiles, and one in `cfrv_match_generic_result`. All candidates of these two are Strings, whose release no program can see. The
corpus diff is small and the same in nearly every fixture (`work/finding-site3-creation-site-cleanup/DESIGN.md` 4.6).

Version: minor (a value is destroyed later than before; release note). No ABI change.
