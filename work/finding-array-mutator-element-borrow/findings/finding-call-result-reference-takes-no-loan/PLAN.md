# Plan

Proposed: settle the provenance rule first (receiver if there is one, else the only reference argument?), then extend `_carried_loans` to every call result and constructor whose type contains a reference. Enumerate the corpus before changing behaviour: `Optional<&V>` results are common.
