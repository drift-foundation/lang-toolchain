# Plan (proposed, not started)

1. Regression first: a missing method, a wrong parameter, a wrong return type and an unknown method, for a generic interface with and without a
   generic parent; valid ones compiled and run.
2. Take the base id and the type arguments from the instance also when the type is of kind INTERFACE.
3. Then `interface_instance_view_map` must get the instance, not the base as now: with the base it raises, `inst_map` is empty and the methods of a
   parent are checked with the type arguments of the child (wrong for `K<A, B> : I<B>`).
