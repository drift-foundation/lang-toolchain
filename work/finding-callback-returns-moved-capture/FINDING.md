# Finding: a boxed lambda that returns its move capture with a bare `return s` corrupts the value

LANGUAGE_BUG (memory error in accepted code), open. Found while probing nested calls; independent of them. Not fixed.

- **Observed** on 72635a84, `fn call0<T>(var f: core.Callback0<T>) nothrow -> T { return f.call(); }`:

  ```drift
  val s = "abc" + "d";
  val r = call0(| | captures(move s) nothrow => { return s; });
  return r.byte_length() - 4;
  ```

  compiles; the program aborts with `[drift:contract] String flags: reserved bit set` (exit 134).
- **Observed, control:** `return move s;` runs correctly, and so does `captures(copy s)` with `return copy s;`.
- **Inferred:** the bare `return s` hands out the String of the callback's environment without a duplicate and without clearing the slot, and the
  environment then releases it. The code path was not searched.
- **Related:** `work/finding-callback-call-once` (a callback that moves out of its captures can be called twice).
