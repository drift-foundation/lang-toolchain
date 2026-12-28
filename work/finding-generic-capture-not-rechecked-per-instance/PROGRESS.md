# Progress

Status: fixed, awaiting review. Classification: LANGUAGE_BUG (dangling reference), confirmed.

## Claims re-checked on 7354285e

- **Confirmed:** `keep<type &Handle>(r)` and the `MaybeRef<&Handle>` form build and run (exit 42); the plain form is
  rejected.
- **Confirmed (was "Inferred"):** no instance body reached `_check_boxed_capture_escapes`. `main()` runs it over
  `typed_fns`, the bodies as written; `compile_stubbed_funcs` makes the instances and ran it only for hidden lambda
  bodies that build nested lambdas.
- **Correction:** the finding observed the bug with `--test-build-only` and no `-o`. That run ends before any instance
  is made, so it still exits 0, as it does for every error that depends on a type argument. The rejection needs a full
  build (`-o`, `--emit-ir`, `--emit-package`).

## Decision: reject in the instance body, name the call in a note

- The instance is where the facts are: the concrete capture type, and the proofs that the callback stays local. The
  check is the one plain code gets, with better proofs where a generic helper is involved (see "Change").
- It covers every way to make an instance: explicit and inferred type arguments, a generic caller, a function
  reference, a call in a lambda body, a template from a package.
- A rule at the call needs a per-function summary ("T is captured by an escaping callback"), carried through generic
  callers and package metadata (a format change), and has to answer the same question about `Wrapper<T>` or
  `Optional<T>` captures symbolically. It would be a second authority for one rule.
- Its one advantage is the user's line. The notes give that: one per instantiation, from the capture back to source
  code.

## Change

`lang/driftc/driftc.py`, `compile_stubbed_funcs`: every instance type-checked without errors is queued, and
`_validate_instance_captures` checks the queue after the borrow check and again after each late drain (instances first
asked for by lambda bodies). `inst_requested_by` records who asked, for the notes. One error per capture, however many
instances have it.

Proofs: the instance is checked with the levels known for source bodies. If that rejects, `_prove_instance_params` runs
`analyze_non_retaining_params` over the instances, with each call redirected to the instance it calls, and the check
runs again with the result. This is needed for templates from packages: they have no typed body in the consumer, so
nothing was proven for them, and a sound `grun(core.callback0(..))` inside a package template was rejected (found in
review of the first proposal, reproduced on c8e63a1e). The SemanticWorld is not written, because the analysis would
reset the levels of every other function there. An explicit THREAD or STATIC annotation wins over such a proof.

An earlier, interrupted attempt had the queue and the check. Its negative tests used the run without `-o`, so they
failed with the fix in place; they are replaced by full builds.

## Refactor triggers

`doc/refactor_triggers.md` scanned, none fires. Closest: "Consolidate borrow-checker walkers", trigger "any new escape
rule beyond the current direct-store + call shapes". This is no new rule and no new walker: an existing rule runs on
bodies it missed.

## Children

- `findings/finding-package-generic-helper-not-proven-outside-instances/`: open, older than this Job, not needed to
  close this one. Promote it to `work/` before this folder is deleted.
- `findings/finding-bodyless-intrinsic-parameter-proven-local/`: open, not needed to close this one. Promote it to
  `work/` before this folder is deleted.
