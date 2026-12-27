# Plan

Proposed: add the inner lambda's captures to the outer lambda's usage (REF as a read, REF_MUT as `mutated`, MOVE as a move), without the inner lambda's own names. An explicit `captures(..)` list of the outer lambda then has to name them: enumerate the corpus first.
