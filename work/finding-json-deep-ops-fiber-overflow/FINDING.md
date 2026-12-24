# Finding: `encode_canonical` and `clone_deep` overflow a default fiber stack on accepted input (debug lane)

LANGUAGE_BUG class (stdlib crash on accepted input). Job 00K item 5 (`work/finding-open-bug-recheck/PROGRESS.md`, `work/finding-open-bug-recheck/repros/5-fiber-stack/`).
Observed on 7e5ac403.

- A depth-128 array/object chain (the standard profiles' default `max_depth` is 128, so it is accepted) on a
  spawned fiber with the 256 KiB default: `encode_canonical` and `clone_deep` exit 139 (SIGSEGV) in a
  `DRIFT_DEBUG=1` build. Normal lane at depth 128: 104,112 and 104,528 bytes (40%).
- Deepest surviving chain on a default fiber: encode_canonical 325 normal / 71 debug; clone_deep 325 / 92;
  parse 1917 / 340 (the parser is iterative).
- Code: `stdlib/std/json/json.drift`: `encode_canonical` (~2812) and its helpers, `_clone_deep_impl` (~2996); both
  recurse per level. Same class as the recursive-parser overflow fixed in 0.33.90, whose regression
  (`lang/tests/driver/test_std_json_deep_input_fiber_no_signal.py`) covers parsing only.
- Owner ruling 2026-12-24: fix the operations; the default fiber stack stays 256 KiB in both lanes; Job 005 (fiber
  stack overflow diagnostic) makes a remaining overflow name its cause.
