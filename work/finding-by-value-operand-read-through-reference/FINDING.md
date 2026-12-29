# Finding: a by-value argument or constructor field read through a reference is duplicated

LANGUAGE_BUG (double destroy, memory unsafety), open. Met while fixing `work/finding-by-value-read-through-reference/`; same class, another
check. Top-level: the fix needs a `std.log` API decision, so it can be scheduled alone.

**Observed** (`dcc5b8f6`, 0.41.0). `repro.drift` compiles, exits 0 and prints `destroy 1`, `destroy 2`, `destroy 2`, `destroy 1` for two values.

| Read | Today |
|---|---|
| `eat(h.res)` with `h: &Holder` | the callee destroys the value, then `h` does |
| `Optional::Some(h.res)`, any constructor field | the same |
| `eat(*r)`, `Optional::Some(*r)` | rejected (`E_USE_AFTER_MOVE`, "move of a projected place") |
| `h.res.consume()` | rejected (`E_CONSUME_THROUGH_BORROWED_PROJECTION`) |
| `val a = h.res`, `return h.res` | rejected ("cannot copy value of type") |

**Observed in the stdlib:** `std.log` `LoggerConfigBuilder.build(self: &LoggerConfigBuilder)` writes `sink = self.sink`.
A user `Sink` with a destructor is destroyed twice (`log_builder.drift` prints `destroy 9` twice).

**Confirmed (code path).** `_check_owned_field_call_operands` (`lang/driftc/type_checker.py`) skips an operand when
`_field_read_through_ref(operand)` holds, on the assumption that another rule judges it. For a `val` one does; for a call operand none does.

**Measured.** Three reads in the whole stdlib would be rejected (all modules compiled with a probe in the check):
`std.log` `LoggerConfigBuilder.build` (`sink`), `std.io`
`configure_file` (`closed = self.closed`, a `Cell<Bool>`; inferred from the source: the two files get separate cells, although the doc comment
says they share one) and
`std.concurrent` `ExecutorPolicyBuilder.build` (`on_saturation`, a variant without fields that the query calls not Copy). User code and the
tests were not counted.

**Open.** What `LoggerConfigBuilder.build` should be: a by-value `self`, or shared sinks (`Arc<Sink>`). Either changes a public API.
