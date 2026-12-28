# Finding: a lambda that captures an `Error` by reference releases it

Parent: `work/finding-site3-creation-site-cleanup`. Raised 2026-12-27 by the implementer of slice 1, while pinning the fix for a capture
list inside a catch arm. LANGUAGE_BUG, lambda lowering (suspected: the type the hidden lambda function gives a by-reference capture of
an `Error`). Memory safety: the program aborts in the runtime's String contract check; without that check it would be a double release.

## Observed

Source commit `8bdb4bbc`, the reviewed checkpoint `700fdc9d` and the slice-1 candidate, all the same:

```drift
module main;

pub error Boom { code: Int }

fn fa(i: Int) -> Int {
	if i > 5 { throw Boom(code = i); }
	return i;
}

fn g(p: Int) nothrow -> Int {
	var r = 0;
	try { r = fa(7); }
	catch e { val x = move e; r = (| | captures(&x) nothrow => { return 5; })(); }
	return r;
}
pub fn main() nothrow -> Int { return g(42) - 5; }
```

Compiles; at run time `[drift:contract] String flags: reserved bit set`, exit 134.

With the binder captured directly, `catch e { r = (| | captures(&e) nothrow => { return 5; })(); }`:

| tree | result |
|---|---|
| `8bdb4bbc`, `700fdc9d` | rejected: `cannot borrow from moved or uninitialized '_b'` (an error that names nothing in the program) |
| slice-1 candidate | compiles; at run time `[drift:contract] malformed String handle: nonzero len, NULL storage`, exit 134 |

The candidate resolves a capture list against the scope where the lambda stands, so the capture now names the binder; the program then
reaches the defect above. `captures(move e)` in the same place compiles and runs (pinned by the slice's tests).

## Confirmed (IR of the second program on the candidate)

The enclosing function stores the address of the binder's slot in the environment (`insertvalue … ptr %e__addr, 0`), calls the lambda
and releases the error afterwards. The lambda function loads the environment field and calls `drift_error_release` on it: it releases
the ADDRESS of the slot as if it were an error it owned.

## Inferred

Inside the hidden lambda function the local for a by-reference capture of an `Error` has type `Error` instead of `&Error`, so its
scope-end cleanup releases it. Not traced to a line.

## Open

- Whether it is specific to `Error` (reference-counted, released with `drift_error_release`) or holds for other types whose release is
  not a `Destructible` call.
- Whether a callback (not immediately called) does the same.
