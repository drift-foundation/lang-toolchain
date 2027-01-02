# Progress

Filed 2026-12-31 with a repro. **Status: open; no fix started.**

2027-01-01: re-verified on 09c58783; more wrong cases in `destructor.drift` and `every_parent.drift`. **Status: waiting for the owner's approval of
`PROPOSAL.md`; no fix started.** The related `work/finding-interface-ancestor-with-two-type-arguments` is filed separately.

2027-01-01: the owner approved the layout and the ABI document text of `PROPOSAL.md` verbatim; `DRIFT_RT_ABI_VERSION` stays 24 and `PAYLOAD_VERSION` is
unchanged. Implemented: `interface_vtable_segments` (`types_core.py`), used by `interface_segment_offsets` and `_ensure_interface_vtable`. Regression:
`lang/tests/driver/test_interface_diamond_upcast.py` (8 of 15 fail on 09c58783). **Status: fixed, awaiting review.**
