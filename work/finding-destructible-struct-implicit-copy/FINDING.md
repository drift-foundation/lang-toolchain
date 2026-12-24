# Finding: a struct with a destructor is copied by a bare read (double destroy)

LANGUAGE_BUG. Found by Job 00K (N3 in `work/finding-open-bug-recheck/PROGRESS.md`). Observed on 7e5ac403, re-run by the owner's copilot.

- Repro: `work/finding-open-bug-recheck/repros/1-boxed-callback-captures/x_destructible_scalar_struct_copied.drift`:
  `pub struct Res { pub n: Int }` + `implement core.Destructible for Res`; `val h = Res(n = 42); val a = h;`
  compiles, one value constructed, `destroy` runs twice, exit 42.
- Expected (spec §4.2, the `struct File { fd: Int }` example; §1.3): rejected, "cannot copy 'h': type 'Res' is not
  Copy (use move h)".
- Observed: the type satisfies `require T is shareable.ConstShare` and not `core.Copy`. Inferred:
  `const_share_synth.py` derives ConstShare from the fields without excluding Destructible types, and the checker
  then duplicates the value implicitly. A file-descriptor wrapper has exactly this shape.
