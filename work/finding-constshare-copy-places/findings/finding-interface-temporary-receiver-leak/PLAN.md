# Plan (proposed)

1. Regression first: the repro as an e2e case with a payload that prints in `destroy`, plus a memcheck case.
2. Find the interface branch that lowers a by-reference receiver (`HIRToMIR._lower_iface_call`) and give an owned temporary an owner slot
   (`_materialize_owned_temp`), as for a struct receiver.
