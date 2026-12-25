# Copy decisions, by example: when does it bite a user?

Every program is in `examples/` and was compiled and run on main 716268a8 (0.40.0) on 2026-12-24.
Outputs are pasted as observed. Companion to `PROPOSAL.md` (decisions 1-5).

## Decision 4: is a scalar-only struct Copy without saying so?

`examples/a_conn_handle.drift`. A user wraps a pool connection id and closes it by hand (no destructor, the
common shape for C handles, fds, DB connection ids, GPU buffer ids):

```drift
pub struct Conn { pub id: Int }
...
val conn = open_conn(open);
val for_logger = conn;           // reads like a hand-off; is a silent copy
close_conn(conn, open);          // the handler closes its connection
query(for_logger, open);         // the logger still has a "live" handle
close_conn(for_logger, open);    // and closes it again
```

Today it compiles and runs:

```
closed conn 0
query on conn 0: CONNECTION ALREADY CLOSED
closed conn 0
```

- **Bites:** use after close and double close, with no warning. The user never wrote `Copy`; §4.2 says this
  exact shape (`struct File { fd: Int }`) is move-only, so the user had every reason to expect an error.
- **If move-only (spec §4.2):** `val for_logger = conn;` is rejected: `cannot copy 'conn' ... (use move
  conn)`. After `move`, `close_conn(conn, ...)` is a use-after-move error. The bug cannot be written.
- **Cost of move-only:** plain data structs (`Point { x: Int, y: Int }`, `Duration`, config records) need
  `implement core.Copy for Point {}` once each. The stdlib already writes this for its value types
  (`Duration`, `JsonLimits`, `SourcePos`, ... 40 impls), so it is the established style.

## Decision 3: may a Copy type have a destructor?

`examples/b_copy_plus_destructor.drift`. The same user adds a destructor that closes the connection, and also
declares `Copy` to keep writing `log_conn(conn)` without `move`:

```drift
implement core.Copy for Conn {}
implement core.Destructible for Conn { pub fn destroy(self: Conn) nothrow -> Void { /* close */ } }

fn log_conn(c: Conn) nothrow -> Void { ... }
val conn = Conn(id = 7);
log_conn(conn);                       // passes a copy
console.println("main: still using conn 7");
```

Today:

```
log: using conn 7
destroy: closing conn 7               <- the copy closed the real connection
main: still using conn 7              <- now using a closed connection
destroy: closing conn 7               <- double close
```

- **Bites:** every copy runs the destructor, so the first function that takes the handle by value closes it.
  A destructor that releases a shared resource is never right for a type that is copied implicitly.
- **If rejected:** `implement core.Copy for Conn` is an error naming `Destructible` ("a type with a destructor
  cannot be Copy; pass it with `move` or borrow it"). The user borrows (`c: &Conn`) or moves.
- **Cost:** none found in the tree. 00M already made derived Copy/ConstShare skip destructor types; only an
  explicit `Copy` impl still allows it. Downstream repos need a scan.

## Decision 2: does ConstShare count where the spec says "requires Copy"?

`examples/d_shared_config.drift`. Immutable config shared by many workers, the textbook `ConstArc` use:

```drift
val cfg = core.const_arc(Config(retries = 3, name = "prod"));
val w1 = Worker(cfg = cfg, n = 1);    // implicit share: works today
val w2 = Worker(cfg = cfg, n = 2);
val cfgs = [cfg, cfg];                // same intent in an array literal
```

Today: **the compiler crashes** (`AssertionError: implicit ConstShare wrap discipline violated`). The same
with a map literal `{ "a": cfg }`. `[move cfg]` gives a wrong message ("arrays of zero-sized element types
are not supported").

- **If yes (ConstShare counts):** the literal compiles; each element is another owner of the same immutable
  config, exactly as in `Worker(cfg = cfg)`. Nothing can go wrong: the config cannot be mutated through any
  owner (`&mut` of a ConstShare value is rejected), and it is freed when the last owner drops.
- **If no:** the literal is rejected with "array literals require Copy element type", while the struct
  constructor on the line above accepts the same `cfg`. The user writes a `var` array and `push` instead.
  Inconsistent, but safe.
- **Risk of yes:** none to soundness (the duplicate is unobservable). It widens what `arr[i]` and `copy x`
  accept, which is what a user would expect after `val b = cfg` works.

## Decision 1: Arc stays out (the line the guarantee draws)

`examples/e_arc_counter.drift`:

```drift
val a = core.arc(5);
val b = a;      // error: cannot copy 'a': type 'Arc<Int>' is not Copy (use move a)
```

This is the behaviour to keep. An `Arc` owner can mutate (`get_mut`, `Mutex` inside), so a silent second
owner would make writes through `b` show up through `a`. §1.3.1 requires `share a` for that, so the aliasing
is visible in the source. "O(1) and observationally independent" is exactly the rule that admits `String` and
`ConstArc` and keeps `Arc` out.

## Decision 5: stdlib handle types that are Copy today

Not run: these depend on the process environment.

- `InputStream`, `OutputStream`, `Process{Stdin,Stdout,Stderr}Capability` are `{ fd: Int }` views of the
  process's standard streams. They have no `close`, and a program expects every copy of "stdout" to be the
  same stdout. A copy can surprise a user only by sharing the stream position, which is how stdin behaves in
  every language. **Low bite risk.**
- `Executor { policy, handle }`, `BlockingExecutor`: a copy submits to the same executor, which is what a
  user wants when handing the executor to helpers. **Low bite risk** while nothing can shut one down through
  a copy (check before deciding).
- `ReleasedCBytes { ptr, len }`, `CArgv { argv, argc }`: raw pointers for FFI. A copy outliving the release
  call is a use-after-free. **Real bite risk**, but only in FFI code that already handles raw pointers.

Two consistent ways out:
- (a) treat these as **non-owning handles**: like a borrow or a raw pointer, they name something they do not
  own, so copying them copies the name, not the thing. State that in the guarantee ("a `Copy` type owns
  nothing that a duplicate could release twice"), keep them `Copy`, and make the FFI ones move-only.
- (b) apply the strict reading to all of them (move-only or `Share`), which costs an API migration in the
  stdlib and the four downstream repos for little safety gained on the stream types.

## Summary

| Decision | What bites today | Fix cost |
|---|---|---|
| 4 scalar struct auto-Copy | use-after-close, double close, silently (example A) | `implement Copy` on plain data structs |
| 3 Copy + destructor | destructor runs per copy: early close, double close (example B) | none in tree; scan downstream |
| 2 ConstShare in literals | compiler crash (example D) | small: one walker case + spec wording |
| 1 Arc not Copy | nothing; keep as is (example E) | none |
| 5 stdlib handles | low for streams/executors, real for FFI pointers | (a) small, (b) large |
