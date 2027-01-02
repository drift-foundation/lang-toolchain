# Known bugs

The open bugs of this release that can affect your programs.  Every bug listed here is important and is fixed as soon
as possible.  A fixed bug leaves this file in the change that fixes it, and `doc/history.md` describes the fix.

| ID | Bug | Effect |
|---|---|---|
| [09P](#09p) | A stored reference does not keep its source borrowed | use after free |
| [09R](#09r) | A reference to an interface value made for a call outlives the call | use after free |
| [09O](#09o) | A function stores one reference of its argument through another one | use after free |
| [056](#056) | An unnamed temporary with a destructor lives until the end of the block | use after free |
| [052](#052) | A closure loses writes to a variable that it captured with `move` | wrong result, or a stop with an `IndexError` |

Use the ID when you write to the Drift team about a bug.  Each entry says what goes wrong, shows a complete program, and
gives a work-around.

A test may be skipped, or marked as an expected failure, because of a bug only if the bug is listed here.  The entry
names these tests, and the reason given in the test starts with the ID.

## Use after free that the compiler does not report

The compiler accepts these programs.  At run time they read memory that is already released: the result can be a wrong
value, an abort or a crash.  Specification sections 1.3 and 3.10 say that they must be rejected.

<a id="09p"></a>

### 09P: A stored reference does not keep its source borrowed

**Stored by a call.**  When a function stores a reference in another variable (`Array.push`, `Cell.set`, a field
written through a reference), that variable does not keep the source borrowed.  You can then move, change or end the
source while the stored reference is still in use.

```drift
module main;

import std.core as core;

struct Big { pub xs: Array<Int> }
fn mk(n: Int) nothrow -> Big { return Big(xs = [n, 2, 3]); }
fn eat(b: Big) nothrow -> Int { return b.xs.len; }

pub fn main() nothrow -> Int {
	val a = mk(1);
	val b = mk(42);
	var rs = [&a];
	val rb = &b;
	rs.push(rb);
	val n = eat(move b); // accepted, should be rejected
	return rs[1].xs[0]; // reads released memory
}
```

**Work-around.**  Finish with the stored references before you move or change the value they refer to:

```drift
	rs.push(rb);
	val first = rs[1].xs[0];
	val n = eat(move b);
	return first;
```

If the values must live as long as the container, store the values themselves, or an `Arc`, instead of references.

**Held in an interface value.**  A struct that holds a reference loses track of it when it becomes an interface value.

```drift
module main;

import std.core as core;

struct Big { pub xs: Array<Int> }
fn mk(n: Int) nothrow -> Big { return Big(xs = [n, 2, 3]); }
fn eat(b: Big) nothrow -> Int { return b.xs.len; }

pub interface Reader { fn first(self: &Self) nothrow -> Int; }
struct View { pub r: &Big }
implement Reader for View { pub fn first(self: &View) nothrow -> Int { return self.r.xs[0]; } }

pub fn main() nothrow -> Int {
	val b = mk(42);
	val i: Reader = View(r = &b);
	val n = eat(move b); // accepted, should be rejected
	return i.first(); // reads released memory
}
```

**Work-around.**  Keep the concrete type (`val i = View(r = &b);`): the compiler then rejects the move.  Where you need
the interface value, do not move or change `b` while the interface value is in use.

<a id="09r"></a>

### 09R: A reference to an interface value made for a call outlives the call

Giving a `&Prov` to a parameter of type `&Reader` makes an interface value that lives only as long as the calling
function.  A function that returns or stores its `&Reader` parameter can carry a reference to that value further.

```drift
module main;

import std.core as core;

pub interface Reader { fn peek(self: &Self) nothrow -> Int; }
struct Prov { pub n: Int }
implement Reader for Prov { pub fn peek(self: &Prov) nothrow -> Int { return self.n; } }

fn id(r: &Reader) nothrow -> &Reader { return r; }
fn view(p: &Prov) nothrow -> &Reader { return id(p); } // accepted, should be rejected
fn deep(n: Int) nothrow -> Int {
	val a = n;
	val b = n + 1;
	val r: Reader = Prov(n = 9);
	if n > 0 { return deep(n - 1) + a + b; }
	return r.peek();
}

pub fn main() nothrow -> Int {
	val p = Prov(n = 42);
	val r = view(p);
	val c = deep(5);
	return r.peek(); // reads the stack frame of a function that has returned
}
```

**Work-around.**  Return or store the reference to the concrete type, and let the last user turn it into the interface:

```drift
fn view(p: &Prov) nothrow -> &Prov { return p; }
```

<a id="09o"></a>

### 09O: A function stores one reference of its argument through another one

One argument holds two references, and the function stores the second through the first.  The caller is not told that
the stored reference must live longer.

```drift
module main;

import std.core as core;

struct Handle { pub tag: Int }
struct Slot { pub c: core.Cell<Optional<&Handle>> }
struct Pair { pub out: &Slot, pub h: &Handle }

fn opt(o: Optional<&Handle>) nothrow -> Int { match o { Some(p) => { return p.tag; }, None => { return 1; } } }
fn clobber(n: Int) nothrow -> Int { val h = Handle(tag = n); val p = &h; return p.tag; }
fn finish(l: &Pair) nothrow -> Void { l.out.c.set(Optional::Some(l.h)); }
fn hold(s: &Slot) nothrow -> Int {
	val h = Handle(tag = 42);
	val l = Pair(out = s, h = &h);
	finish(l); // accepted, should be rejected: `s` now refers to `h`, which ends here
	return 0;
}

pub fn main() nothrow -> Int {
	val s = Slot(c = core.cell<type Optional<&Handle>>(Optional::None<type &Handle>()));
	val z = hold(s);
	val c = clobber(5);
	return opt(s.c.get()); // reads the stack frame of a function that has returned
}
```

**Work-around.**  Pass the two references as two parameters.  The compiler then rejects the call in `hold`:

```drift
fn finish(out: &Slot, h: &Handle) nothrow -> Void { out.c.set(Optional::Some(h)); }
```

<a id="056"></a>

### 056: An unnamed temporary with a destructor lives until the end of the block

A temporary that has no name is released at the end of the enclosing block, not at the end of its statement.  If its
destructor uses a reference, the value behind the reference can be gone by then.

```drift
module main;

import std.core as core;
import std.console as console;

struct Big { pub xs: Array<Int> }
struct Peek { b: &Big }
implement core.Destructible for Peek {
	pub fn destroy(self: Peek) nothrow -> Void { console.println(f"end {self.b.xs[0]}"); }
}
implement Peek { pub fn get(self: &Peek) nothrow -> Int { return self.b.xs[0]; } }
fn mk(n: Int) nothrow -> Big { return Big(xs = [n, 2, 3]); }
fn eat(b: Big) nothrow -> Int { return b.xs.len; }
fn peek(b: &Big) nothrow -> Peek { return Peek(b = b); }

pub fn main() nothrow -> Int {
	val b = mk(42);
	val n = peek(b).get();
	val m = eat(move b); // accepted, should be rejected
	return n; // the temporary `Peek` ends here and reads released memory
}
```

**Work-around.**  Use the temporary in a block of its own, so that it ends there:

```drift
	var n = 0;
	{
		n = peek(b).get();
	}
	val m = eat(move b);
```

If you give the temporary a name (`val p = peek(b);`), the compiler rejects the move.

Tests: `lang/tests/driver/test_rvalue_arg_temp_drop_ab.py`, the two `test_r2_programmatic_baseline_full_pipeline_*` tests
and the `cf_field` case of the two `test_ab_ownership_parity_*` tests (expected failures).

## Wrong results

<a id="052"></a>

### 052: A closure loses writes to a variable that it captured with `move`

Assigning a new value to such a variable inside the closure has no effect.  Assigning to an element (`xs[0] = 7;`) stops
the program with an `IndexError`.

```drift
module main;

import std.core as core;

pub fn main() nothrow -> Int {
	var xs = [3];
	val add = core.callback0(| | captures(move xs) nothrow => {
		xs = [7];
		return xs[0]; // 3, should be 7
	});
	return add.call();
}
```

**Work-around.**  Keep state that changes in a cell:

```drift
	val n = core.cell(3);
	val add = core.callback0(| | captures(move n) nothrow => {
		n.set(7);
		return n.get(); // 7
	});
```

Assigning to a field of a captured struct (`p.n = 7;`) and calling a method that changes the variable (`xs.push(4);`)
work.
