# Repro programs and results

Evidence for `DESIGN.md`. Every row is **Observed** on source commit `7e5ac403` (driftc 0.39.0, ABI 23), compiled with
`python -m lang.driftc.driftc --dev --stdlib-root stdlib X.drift --entry main::main -o X` and run natively.

`net` is allocations minus frees, counted by a small `LD_PRELOAD` counter over malloc/calloc/realloc/aligned_alloc/
posix_memalign/free. A program that only creates one `D` has net 2, so **net 2 is the clean baseline**. No valgrind or ASAN
was used here; the fixtures in `DESIGN.md` section 4 are the sanitizer evidence and are for the owner to run.

Rows R22–R28 and the present R8 were added after the first review, R29–R50 after the second, R51–R63 after the third, R64–R74 after
the fourth, R75–R85 after the fifth. The old R8 also had a `break` in an expression-form catch arm. Spec 8.5 forbids that, so it
moved to `findings/finding-tryexpr-nested-control-flow`; the other half of the old R8 was valid and does not leak on the base.

"Prototype" is a throwaway patch in scratch that implements the target model of `DESIGN.md` section 2, in its sixth version (see
section 2.7). It is not part of this change. "First" to "fifth prototype" are the versions sent to the reviews of the same number,
given where they were run and differ.

Variants that were run and gave the expected result, without a row of their own: R31 and R32 with `{ return; }` (R32 leaks in both
forms on the base, because of R17), R36 with a SHARE and with a COPY capture, R45 with an unused binder. A `match` binder with the
name of an owned parameter works on the base. A catch binder with the name of a **capture** is rejected by the checker. R52–R56 with
the capture called `z`; the assignment to a MOVE and to a COPY capture of a `String`, and to a SHARE capture `__app` with the outer
`Arc` read afterwards: clean on the prototype. On the base R53, R54 and R56 with `z` are clean, R52 with `z` leaks (R15), R55 with
`z` aborts on a damaged String (the two storage places of R11), the Strings leak and read the old length (R12, R16, R17), and the
`Arc` program never runs a `destroy`. R57 with the binder used and as R46 with the name `__match_binder_1_e`; a capture called
`__env_0`: all clean on the prototype, none compiles on the base. The number in `e__b8` (R62) is the binding id of the inner `e` and
depends on the header above. R64 with `catch A(e)`, with the binder `__e`, with `return` in the arm, with an unconditional discard,
and with a can-throw call after the discard that an outer `try` catches: clean on the prototype. On the base only the last one leaks
(R4). R68 with the capture `__z`, as `Array<String>`, `Callback0<Int>`, `Arc<App>` (SHARE) and a COPY capture of a `String`, and
with an assignment and a conditional discard in a loop: clean on the prototype. On the base `__z` leaks, so do the Array, the
callback and the String, the loop does not compile, and only the `Arc` is right. R72 with a parameter in place of the local: as R72
on both. Rows R75–R85 are about **when** `destroy` runs; the cell gives the order of the output. Further shapes with output after
the `if`, all in the right order on the prototype: R75 and R78 with the nested block of R77; R78, R79 and R80 with SHARE while the
outer `Arc` is alive (nothing to see but the count); R75 with a second live local, which is right on the base too, because then the
drop stays at the hook; two nested scopes that end together, with the outer or both locals moved on some paths (right on the base
too); an assignment after the conditional move; the discard of `catch e` with a droppable local in the arm.

| id | shape | base | prototype |
|---|---|---|---|
| R1 | A `throw` inside an inner `try` body in a catch arm drops the arm's own caught error | prints an empty line, exit 249 (`e.tag` empty, `e.n` = 0) | prints the tag, exit 0 |
| R2 | Same as R1, binderless arm followed by `rethrow` | SIGSEGV (exit 139) | exit 3 (= `e.n`, the expected value) |
| R3 | `break` out of a catch arm | net 6 = one error envelope leaked (4 allocations) | net 2 |
| R4 | Can-throw call in a catch arm, error caught by an outer `try` of the same function | net 6, one envelope leaked | net 2 |
| R5 | Conditional `rethrow`, then `return` in the arm | net 6, one envelope leaked | net 2 |
| R6 | Conditional `move e`, then `return` in the arm | net 6, one envelope leaked | net 2 |
| R7 | `catch _`: break, nested can-throw call, conditional rethrow | net 10, two envelopes leaked (break and nested call) | net 2 |
| R8 | Expression-form `try`: can-throw call in the arm, caught by an outer `try` of the same function | net 6, one envelope leaked | net 2 |
| R9 | Second `catch A(e)` uses `e` only inside `throw B(n = e.n)` | exit 251: `e.n` reads 0 | exit 0 |
| R10 | Unused catch binder with the name of an owned outer local | ICE: `field place base is not a struct (checker bug): TypeKind.ERROR` | exit 0, `drop outer_e` once |
| R11 | Immediate lambda mutates a MOVE-captured struct | abort (exit 134), `malformed String handle: nonzero len, NULL storage` | exit 0, net 2 |
| R12 | Immediate lambda assigns to a MOVE-captured name, then reads it | prints `first` (the old value) | prints `second` |
| R13 | Conditional `move` of a MOVE capture | `go(false)` never runs `destroy` | `destroy` once per call |
| R14 | Conditional `move` of a SHARE capture | `drop app` printed once for two calls (the `Arc` stake is lost), net 3 | printed twice, net 2 |
| R15 | MOVE capture of an `Array<String>` | net 5, the array is never dropped | net 2 |
| R16 | MOVE capture of a `String` (three calls) | net 5, one String per call leaked | net 2 |
| R17 | COPY capture of a `String` | net 3, the env copy leaked | net 2 |
| R18 | MOVE capture of a `Callback0<Int>` | net 3, `drop in_cb` never printed | net 2, `drop in_cb` printed |
| R19 | An argument of the immediate call throws after the env is built | `drop cap_z` never printed | printed once |
| R20 | Destruction order of an immediate lambda (no defect) | captures last, by name: `cap_a cap_m cap_z` | captures last, in env order: `cap_z cap_m cap_a` |
| R21 | Destruction order of the same captures in a callback (no defect) | env order: `cap_z cap_m cap_a` | unchanged |
| R22 | `catch _`: `rethrow` on one path, caught by an inner `try`; the arm goes on (no defect today) | net 2 | net 2 (first prototype: net 6, one envelope leaked) |
| R23 | Same as R22, binderless arm (no defect today) | net 2 | net 2 (first prototype: net 6) |
| R24 | Same as R23 in a loop, with `continue` in the arm (no defect today) | net 2 | net 2 |
| R25 | R19 with the handler around the immediate call itself | `drop cap_z` never printed | `drop cap_z` once, before `handler` (first prototype: never) |
| R26 | Same as R25 in a loop: the argument throws in the last two of three rounds | `drop cap_z` once for three captures | three times |
| R27 | R25 with `share`; the outer `Arc` is read after the call, after an error and after success | net 3, `drop app` once for two (the error path loses a stake) | net 2, `drop app` twice, `use app` twice (first prototype: as base) |
| R28 | R25 with `copy` of a String; the outer String is read after the call | net 4, two Strings leaked | net 2 |
| R29 | Immediate lambda with an empty body and a MOVE capture | net 3, `drop cap_z` never printed | net 2, printed once (second prototype: as base) |
| R30 | Same as R29 with the body `{ return; }` (no defect) | net 2, `drop cap_z` once | unchanged |
| R31 | Empty body with a SHARE capture; the outer `Arc` is read after the call | net 4, `use app`, `drop app` never printed | net 2, `use app`, then `drop app` once (second prototype: as base) |
| R32 | Empty body with a COPY capture of a `String` | net 3, one String leaked | net 2 |
| R33 | Empty body with a MOVE capture; the argument throws, then succeeds | net 4, `drop cap_z` never printed | net 2, once per call; on the error path before `handler` |
| R34 | Immediate lambda with an empty body and an owned parameter (no defect: the sweep drops it) | net 2, `drop par_p` once, one site-3 drop | same output, no site-3 drop (second prototype: still one site-3 drop) |
| R35 | Same as R34 for a callback (no defect: the sweep drops it) | net 2, `drop par_p` once, one site-3 drop | same output, no site-3 drop |
| R36 | Callback with an empty body and a MOVE capture, called twice (no defect) | net 2, `called`, then `drop cap_z` once | unchanged |
| R37 | R22 with the binder `__e` (no defect today) | net 2 | net 2 (second prototype: net 6, one envelope leaked) |
| R38 | R13 with the capture called `__z` | `go(false)` never runs `destroy` | `destroy` once per call (second prototype: as base) |
| R39 | R14 with the capture called `__app` | net 3, `drop app` once for two calls | net 2, twice |
| R40 | MOVE capture called `__z`, never moved in the body | net 3, `drop cap_z` never printed | net 2, once |
| R41 | Conditional `move` of an `Array<String>` capture called `__z` | net 4 | net 2 |
| R42 | Conditional `move` of a `String` capture called `__z` | net 4 | net 2 |
| R43 | Unused catch binder with the name of an owned **parameter** | ICE: `field place base is not a struct (checker bug): TypeKind.ERROR` | exit 0, `drop outer_e` once (second prototype: the same ICE) |
| R44 | Same as R43, binder used | ICE: `field place base is not a struct (checker bug): TypeKind.ERROR` | exit 0, `drop outer_e` once (second prototype: the same ICE) |
| R45 | Same as R44, expression form | ICE: `field place base is not a struct (checker bug): TypeKind.ERROR` | exit 0, `drop outer_e` once |
| R46 | `catch e` over an owned parameter `e`; conditional `rethrow` caught inside the arm; both branches | ICE: `field place base is not a struct (checker bug): TypeKind.ERROR` | exit 0, `drop outer_e` once per call |
| R47 | Same as R43, the owned parameter belongs to an immediate lambda | ICE: `field place base is not a struct (checker bug): TypeKind.ERROR` | exit 0, `drop outer_e` once |
| R48 | `val e: Int` in a nested block over an owned parameter `e` | ICE: `field place base is not a struct (checker bug): TypeKind.SCALAR` | exit 0, `drop outer_e` once |
| R49 | R5 with the binder `__e`: conditional `rethrow` out of the arm (no defect today) | net 2 | net 2 |
| R50 | Destruction order of two owned parameters of an empty lambda body (no defect) | by name: `p_first p_second` | last declared first: `p_second p_first`, as the body `{ return; }` gives on the base |
| R51 | R12 with the capture called `__z` | net 2, prints `first` (the old value), no `destroy` at all | `drop first`, `second`, `drop second` (third prototype: `drop first` missing) |
| R52 | Assignment to an `Array<String>` capture called `__z` | net 6, both arrays leaked | net 2 (third prototype: net 4, the old array leaked) |
| R53 | Same, a struct with a `D` and an `Array<String>` | net 8, no `destroy` | net 2, `drop in_one` before `b`, `drop in_two` at the exit (third prototype: net 5, `drop in_one` missing) |
| R54 | Same, `Optional<D>` | net 3, `drop opt_one` missing | net 2, both once, in order (third prototype: as base) |
| R55 | Conditional `move` of `__z`, then an assignment to it; both branches | net 5; only the value moved out in `go(true)` is dropped, the other three never | net 2, every value once (third prototype: net 3, the old value lost on the path without the move) |
| R56 | Three assignments to `__z` in a loop | net 6, no `destroy` | net 2, four values dropped once each (third prototype: net 5, only the last) |
| R57 | R43 with parameter and binder called `__match_binder_e` | ICE: `field place base is not a struct (checker bug): TypeKind.ERROR` | exit 0, `drop outer_e` once (third prototype: the same ICE) |
| R58 | Used binder `__match_binder_e` over an owned **local** of that name | ICE: `field place base is not a struct (checker bug): TypeKind.ERROR` | exit 0, `drop outer_e` once (third prototype: the same ICE) |
| R59 | `catch A(__imm_env_0)` around the first immediate call with a capture; the binder is read after it | does not compile: clang rejects a store of the env struct into the error slot | exit 0, `drop cap_z` once, the binder reads 7 (third prototype: as base) |
| R60 | An owned local called `__imm_env_0` next to the same call | does not compile: clang, type mismatch | exit 0, `drop cap_z` and `drop outer_e` once each (third prototype: as base) |
| R61 | A lambda parameter called `__env_0` next to a capture | the compiler ends with a Python traceback | exit 0, both dropped once (third prototype: as base) |
| R62 | A local called `e__b8` next to a shadowing `e` whose suffixed name is the same | does not compile: clang, type mismatch | exit 0, `drop three_e` and `drop one_e` once each |
| R63 | Conditional `move` of an `Optional<D>` capture called `__z` | net 3, never dropped on the path without the move | net 2, once per call, without a drop flag |
| R64 | `catch e` with `core.drop_value(move e)` on one of two paths (no defect today) | net 2 | net 2 (fourth prototype: compile stopped by the assertion of `DESIGN.md` 3.2) |
| R65 | Same as R64 with the statement `(move e);` (no defect today) | net 2 | net 2 (fourth prototype: as in R64) |
| R66 | Same as R64, expression form (no defect today) | net 2 | net 2 |
| R67 | Same as R64 in a loop, with `continue` in the arm (no defect today) | net 2 | net 2 |
| R68 | Conditional `core.drop_value(move z)` of a MOVE capture | `drop cap_z`, then a second `destroy` of the same value: abort (exit 134), `retain of String tombstone` | `drop cap_z` once per call, net 2 (fourth prototype: as in R64) |
| R69 | Same as R68 with the statement `(move z);` | as R68: abort | once per call, net 2 |
| R70 | Same as R68, followed by an assignment to `z` | does not compile: `drop_before_overwrite: PathDependent zero-storage-UNSAFE local without a drop flag` | `drop cap_z`, `set`, `drop new_z` in both calls, net 2 (fourth prototype: as base) |
| R71 | Same as R68, a `String` capture | net 4, one String per call leaked | net 2 (fourth prototype: as in R64) |
| R72 | Same as R68, an ordinary local and no lambda | as R68: abort; the second `destroy` is a site-3 drop | once per call, net 2, no site-3 drop |
| R73 | R72, only the call that does not discard (no defect today: the sweep drops it) | net 2, `drop loc_z` once, by the sweep | same output, no site-3 drop. With flags for owner slots only and the sweep deleted: net 3, no `destroy` |
| R74 | R72 followed by an assignment to `z` | does not compile, as R70 | each value once, net 2 |
| R75 | Conditional `eat(move z)` of an ordinary local, then output | `drop loc_z` **before** `end` on the path without the move | after `end` (fifth prototype: as base) |
| R76 | R73 with output after the `if` (no defect today: the sweep drops it) | `end`, `drop loc_z` | unchanged (fifth prototype: `drop loc_z` before `end`) |
| R77 | R76 with a nested block that has a local of its own after the `if` (no defect today) | `block`, `drop in_y`, `end`, `drop loc_z` | unchanged (fifth prototype: `drop loc_z` first of all) |
| R78 | R75 with a MOVE capture | net 3, `drop cap_z` never printed on the path without the move | net 2, `end`, `drop cap_z` (fifth prototype: before `end`) |
| R79 | R76 with a MOVE capture, both branches | abort as R68; with `end` between the two `destroy` | `drop cap_z`, `end` with the discard; `end`, `drop cap_z` without (fifth prototype: before `end` in both) |
| R80 | R77 with a MOVE capture, both branches | abort as R68 | without the discard `block`, `drop in_y`, `end`, `drop cap_z` (fifth prototype: `drop cap_z` first of all) |
| R81 | R79 with a SHARE capture that holds the last stake (no defect today: the sweep drops it) | without the discard `eat`, `end`, `drop ap_p` | unchanged (fifth prototype: `drop ap_p` before `end`) |
| R82 | Two ordinary locals, one moved on each branch, then output | the other one is dropped before `end`, in both branches | after `end` (fifth prototype: as base) |
| R83 | R75 in a loop body | `drop it_z`, `end` in the round without the move | `end`, `drop it_z` (fifth prototype: as base) |
| R84 | R76 with the local in a nested block, and output after the block | `block`, `end`, `drop in_z`: too late, at the function's `Return` | `block`, `drop in_z`, `end` (fifth prototype: before `block`) |
| R85 | R76 with a second local `y` declared before `z` | `drop loc_y`, `drop loc_z`: not the reverse of the declarations | `drop loc_z`, `drop loc_y`, both after `end` |

## Common header

Each program below starts with this text.

```drift
module main;
import std.core as core;
import std.console as console;
import std.concurrent as conc;
pub error A { n: Int, tag: String }
pub error B { n: Int }
pub struct D { pub name: String }
implement core.Destructible for D { pub fn destroy(var self: D) nothrow -> Void { console.print("drop "); console.print(self.name); console.print("\n"); return; } }
fn mk(s: String) nothrow -> D { return D(name = s); }
fn fa(n: Int) -> Int { if n >= 0 { throw A(n = n, tag = "tag_payload_long_enough_to_be_heap" + "x"); } return n; }
fn fb(n: Int) -> Int { if n >= 0 { throw B(n = n); } return n; }
```

## Programs

### R1 — A `throw` inside an inner `try` body in a catch arm drops the arm's own caught error

```drift
fn go() nothrow -> Int {
	var s = 0;
	try { s = s + fa(7); } catch A(e) { try { throw B(n = 1); } catch B(g) { s = s + g.n; } console.print(e.tag); console.print("\n"); s = s + e.n; } catch { s = 99; }
	return s;
}
pub fn main() nothrow -> Int { val r = go(); return r - 8; }
```

### R2 — Same as R1, binderless arm followed by `rethrow`

```drift
fn go(i: Int) -> Int { try { return fa(i); } catch { try { throw B(n = 1); } catch B(g) { } rethrow; } }
pub fn main() nothrow -> Int { return try go(3) catch A(e) { e.n } catch { 0 }; }
```

### R3 — `break` out of a catch arm

```drift
fn go(k: Int) nothrow -> Int {
	var i = 0; var s = 0;
	while i < k { i = i + 1; try { s = s + fa(i); } catch A(e) { s = s + e.n; if i == 3 { break; } continue; } catch { s = 99; } }
	return s;
}
pub fn main() nothrow -> Int { val r = go(5); return r - 6; }
```

### R4 — Can-throw call in a catch arm, error caught by an outer `try` of the same function

```drift
fn go() nothrow -> Int {
	var s = 0;
	try { try { s = s + fa(1); } catch A(e) { s = s + fb(e.n); } catch { s = 98; } } catch B(g) { s = s + 10 * g.n; } catch { s = 99; }
	return s;
}
pub fn main() nothrow -> Int { val r = go(); return r - 10; }
```

### R5 — Conditional `rethrow`, then `return` in the arm

```drift
fn go(i: Int) -> Int { try { return fa(i); } catch A(e) { if e.n > 1 { rethrow; } return 1; } }
pub fn main() nothrow -> Int { val a = try go(3) catch { 0 }; val b = try go(1) catch { 0 }; return a + b - 1; }
```

### R6 — Conditional `move e`, then `return` in the arm

```drift
fn go(n: Int, k: Bool) nothrow -> core.Result<Int, Error> { try { val q = fa(n); return core.Result<Int, Error>::Ok(q); } catch e { if k { return core.Result<Int, Error>::Err(move e); } return core.Result<Int, Error>::Ok(3); } }
pub fn main() nothrow -> Int { var t = 0; match go(1, true) { Ok(v) => { t = t + v; }, Err(e) => { t = t + 10; } } match go(1, false) { Ok(v) => { t = t + v; }, Err(e) => { t = t + 100; } } return t - 13; }
```

### R7 — `catch _`: break, nested can-throw call, conditional rethrow

```drift
fn brk(k: Int) nothrow -> Int { var i = 0; while i < k { i = i + 1; try { val x = fa(i); } catch _ { break; } } return i; }
fn nest() nothrow -> Int { var s = 0; try { try { s = s + fa(1); } catch _ { s = s + fb(1); } } catch _ { s = s + 10; } return s; }
fn cre(i: Int) -> Int { try { return fa(i); } catch _ { if i > 1 { rethrow; } return 1; } }
pub fn main() nothrow -> Int { val a = brk(3); console.print("a\n"); val b = nest(); val c = try cre(1) catch { 5 }; val d = try cre(2) catch { 5 }; return a + b + c + d - 17; }
```

### R8 — Expression-form `try`: can-throw call in the arm, caught by an outer `try` of the same function

```drift
fn go(n: Int) nothrow -> Int { var s = 0; try { val x = try fa(n) catch A(e) { fb(e.n) } catch { 1 }; s = s + x; } catch B(g) { s = s + 10 * g.n; } catch { s = 99; } return s; }
pub fn main() nothrow -> Int { return go(1) - 10; }
```

### R9 — Second `catch A(e)` uses `e` only inside `throw B(n = e.n)`

```drift
fn go(n: Int) -> Int {
	var s = 0;
	try { s = s + fa(n); } catch A(e) { s = s + e.n; } catch { s = 90; }
	try { s = s + fa(n + 1); } catch A(e) { throw B(n = e.n); }
	return s;
}
pub fn main() nothrow -> Int { return (try go(4) catch B(x) { x.n } catch { 77 }) - 5; }
```

### R10 — Unused catch binder with the name of an owned outer local

```drift
fn go() nothrow -> Int {
	val e = mk("outer_e"); var s = 0;
	try { s = s + fa(7); } catch A(e) { s = s + 1; } catch { s = 99; }
	return s + e.name.byte_length();
}
pub fn main() nothrow -> Int { val r = go(); console.print("after\n"); return r - 8; }
```

### R11 — Immediate lambda mutates a MOVE-captured struct

```drift
pub struct P { pub a: Array<String> }
fn go() nothrow -> Int { var z = P(a = ["s1" + "t1"]); return (| | captures(move z) => { var i = 0; while i < 20 { z.a.push("s2" + "t2"); i = i + 1; } return z.a.len; })(); }
pub fn main() nothrow -> Int { return go() - 21; }
```

### R12 — Immediate lambda assigns to a MOVE-captured name, then reads it

```drift
fn go() nothrow -> Int { var z = mk("first"); return (| | captures(move z) => { z = mk("second"); console.print(z.name); console.print("\n"); return 1; })(); }
pub fn main() nothrow -> Int { return go() - 1; }
```

### R13 — Conditional `move` of a MOVE capture

```drift
fn eat(d: D) nothrow -> Int { return d.name.byte_length(); }
fn go(k: Bool) nothrow -> Int { val z = mk("cap_z"); return (| | captures(move z, copy k) => { var r = 0; if k { r = eat(move z); } return r; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 5; }
```

### R14 — Conditional `move` of a SHARE capture

```drift
pub struct App { pub d: D }
fn cur(k: Bool) nothrow -> Int { val app = conc.arc(App(d = mk("app"))); val r = (| | captures(share app, copy k) => { if k { val b = move app; return 2; } return app.get().d.name.byte_length(); })(); console.print("back\n"); return r; }
pub fn main() nothrow -> Int { return cur(true) + cur(false) - 5; }
```

### R15 — MOVE capture of an `Array<String>`

```drift
fn go() nothrow -> Int { var z: Array<String> = []; z.push("arr_payload_long_enough_to_be_heap" + "x"); z.push("b" + "c"); return (| | captures(move z) => { return z.len; })(); }
pub fn main() nothrow -> Int { return go() - 2; }
```

### R16 — MOVE capture of a `String` (three calls)

```drift
fn go() nothrow -> Int { val z: String = "str_payload_long_enough_to_be_heap" + "x"; return (| | captures(move z) => { val n = z.byte_length(); return n; })(); }
fn go2(k: Bool) nothrow -> Int { val z: String = "str_payload_long_enough_to_be_heap" + "x"; return (| | captures(move z, copy k) => { if k { return z.byte_length(); } return 35; })(); }
pub fn main() nothrow -> Int { return go() - 35 + go2(true) - 35 + go2(false) - 35; }
```

### R17 — COPY capture of a `String`

```drift
fn go() nothrow -> Int { val z: String = "str_payload_long_enough_to_be_heap" + "x"; return (| | captures(copy z) => { return z.byte_length(); })(); }
pub fn main() nothrow -> Int { return go() - 35; }
```

### R18 — MOVE capture of a `Callback0<Int>`

```drift
fn go() nothrow -> Int { val d = mk("in_cb"); val z: core.Callback0<Int> = core.callback0(| | captures(move d) => { return d.name.byte_length(); }); return (| | captures(move z) => { return z.call(); })(); }
pub fn main() nothrow -> Int { return go() - 5; }
```

### R19 — An argument of the immediate call throws after the env is built

```drift
fn go(n: Int) -> Int { val z = mk("cap_z"); return (|p: Int| captures(move z) => { return p + z.name.byte_length(); })(fa(n)); }
pub fn main() nothrow -> Int { return try go(3) catch { 0 }; }
```

### R20 — Destruction order of an immediate lambda (no defect)

```drift
pub fn main() nothrow -> Int {
	val z = mk("cap_z"); val m = mk("cap_m"); val a = mk("cap_a");
	val r = (|p: D, q: D| captures(move z, move m, move a) => { val b1 = mk("body1"); val b2 = mk("body2"); return z.name.byte_length() + p.name.byte_length(); })(mk("par_p"), mk("par_q"));
	console.print("after\n");
	return r - 10;
}
```

### R21 — Destruction order of the same captures in a callback (no defect)

```drift
fn go() nothrow -> Int {
	val z = mk("cap_z"); val m = mk("cap_m"); val a = mk("cap_a");
	val cb: core.Callback0<Int> = core.callback0(| | captures(move z, move m, move a) => { val b1 = mk("body1"); return z.name.byte_length() + m.name.byte_length(); });
	return cb.call();
}
pub fn main() nothrow -> Int { val r = go(); console.print("after\n"); return r - 10; }
```

### R22 — `catch _`: `rethrow` on one path, caught by an inner `try`; the arm goes on (no defect today)

```drift
fn go(n: Int, k: Bool) nothrow -> Int { var s = 1; try { val q = fa(n); } catch _ { try { if k { rethrow; } } catch { s = s + 10; } s = s + 100; } return s; }
pub fn main() nothrow -> Int { val a = go(1, true); val b = go(1, false); return a + b - 212; }
```

### R23 — Same as R22, binderless arm (no defect today)

```drift
fn go(n: Int, k: Bool) nothrow -> Int { var s = 1; try { val q = fa(n); } catch { try { if k { rethrow; } } catch { s = s + 10; } s = s + 100; } return s; }
pub fn main() nothrow -> Int { val a = go(1, true); val b = go(1, false); return a + b - 212; }
```

### R24 — Same as R23 in a loop, with `continue` in the arm (no defect today)

```drift
fn go(n: Int) nothrow -> Int { var s = 0; var i = 0; while i < 4 { i = i + 1; try { val q = fa(n); } catch { try { if i % 2 == 0 { rethrow; } s = s + 1; } catch A(g) { s = s + g.n; } catch { s = 0; } if i == 3 { continue; } s = s + 100; } } return s; }
pub fn main() nothrow -> Int { return go(7) - 316; }
```

### R25 — R19 with the handler around the immediate call itself

```drift
fn go(n: Int) nothrow -> Int { val z = mk("cap_z"); val r = try (|p: Int| captures(move z) => { console.print("body\n"); return p + z.name.byte_length(); })(fa(n)) catch { console.print("handler\n"); 0 }; console.print("after\n"); return r; }
pub fn main() nothrow -> Int { return go(3); }
```

### R26 — Same as R25 in a loop: the argument throws in the last two of three rounds

```drift
fn go() nothrow -> Int { var i = 0; var s = 0; while i < 3 { val z = mk("cap_z"); val r = try (|p: Int| captures(move z) => { return p + z.name.byte_length(); })(fa(i - 1)) catch { 0 }; s = s + r; i = i + 1; } console.print("after\n"); return s; }
pub fn main() nothrow -> Int { return go() - 4; }
```

### R27 — R25 with `share`; the outer `Arc` is read after the call, after an error and after success

```drift
pub struct App { pub d: D }
fn go(n: Int) nothrow -> Int { val app = conc.arc(App(d = mk("app"))); val r = try (|p: Int| captures(share app) => { return p + app.get().d.name.byte_length(); })(fa(n)) catch { 0 }; console.print("use "); console.print(app.get().d.name); console.print("\n"); return r; }
pub fn main() nothrow -> Int { return go(3) + go(0 - 3); }
```

### R28 — R25 with `copy` of a String; the outer String is read after the call

```drift
fn go(n: Int) nothrow -> Int { val z: String = "str_payload_long_enough_to_be_heap" + "x"; val r = try (|p: Int| captures(copy z) => { return p + z.byte_length(); })(fa(n)) catch { 0 }; return r + z.byte_length(); }
pub fn main() nothrow -> Int { return go(3) + go(0 - 3) - 102; }
```

### R29 — Immediate lambda with an empty body and a MOVE capture

```drift
fn go() nothrow -> Int { val z = mk("cap_" + "z"); (| | captures(move z) => {})(); console.print("after\n"); return 0; }
pub fn main() nothrow -> Int { return go(); }
```

### R30 — Same as R29 with the body `{ return; }` (no defect)

```drift
fn go() nothrow -> Int { val z = mk("cap_" + "z"); (| | captures(move z) => { return; })(); console.print("after\n"); return 0; }
pub fn main() nothrow -> Int { return go(); }
```

### R31 — Empty body with a SHARE capture; the outer `Arc` is read after the call

```drift
pub struct App { pub d: D }
fn go() nothrow -> Int { val app = conc.arc(App(d = mk("ap" + "p"))); (| | captures(share app) => {})(); console.print("use "); console.print(app.get().d.name); console.print("\n"); return 0; }
pub fn main() nothrow -> Int { return go(); }
```

### R32 — Empty body with a COPY capture of a `String`

```drift
fn go() nothrow -> Int { val z: String = "str_payload_long_enough_to_be_heap" + "x"; (| | captures(copy z) => {})(); return z.byte_length(); }
pub fn main() nothrow -> Int { return go() - 35; }
```

### R33 — Empty body with a MOVE capture; the argument throws, then succeeds

```drift
fn go(n: Int) nothrow -> Int { val z = mk("cap_" + "z"); try { (|p: Int| captures(move z) => {})(fa(n)); } catch { console.print("handler\n"); } console.print("after\n"); return 0; }
pub fn main() nothrow -> Int { return go(3) + go(0 - 3); }
```

### R34 — Immediate lambda with an empty body and an owned parameter (no defect: the sweep drops it)

```drift
fn go() nothrow -> Int { (|p: D| => {})(mk("par_" + "p")); console.print("after\n"); return 0; }
pub fn main() nothrow -> Int { return go(); }
```

### R35 — Same as R34 for a callback (no defect: the sweep drops it)

```drift
fn go() nothrow -> Int { val cb: core.Callback1<D, Void> = core.callback1(|p: D| => {}); cb.call(mk("par_" + "p")); console.print("called\n"); return 0; }
pub fn main() nothrow -> Int { return go(); }
```

### R36 — Callback with an empty body and a MOVE capture, called twice (no defect)

```drift
fn go() nothrow -> Int { val z = mk("cap_" + "z"); val cb: core.Callback0<Void> = core.callback0(| | captures(move z) => {}); cb.call(); cb.call(); console.print("called\n"); return 0; }
pub fn main() nothrow -> Int { return go(); }
```

### R37 — R22 with the binder `__e` (no defect today)

```drift
fn go(n: Int, k: Bool) nothrow -> Int { var s = 1; try { val q = fa(n); } catch __e { try { if k { rethrow; } } catch { s = s + 10; } s = s + 100; } return s; }
pub fn main() nothrow -> Int { val a = go(1, true); val b = go(1, false); return a + b - 212; }
```

### R38 — R13 with the capture called `__z`

```drift
fn eat(d: D) nothrow -> Int { return d.name.byte_length(); }
fn go(k: Bool) nothrow -> Int { val __z = mk("cap_z"); return (| | captures(move __z, copy k) => { var r = 0; if k { r = eat(move __z); } return r; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 5; }
```

### R39 — R14 with the capture called `__app`

```drift
pub struct App { pub d: D }
fn cur(k: Bool) nothrow -> Int { val __app = conc.arc(App(d = mk("app"))); val r = (| | captures(share __app, copy k) => { if k { val b = move __app; return 2; } return __app.get().d.name.byte_length(); })(); console.print("back\n"); return r; }
pub fn main() nothrow -> Int { return cur(true) + cur(false) - 5; }
```

### R40 — MOVE capture called `__z`, never moved in the body

```drift
fn go() nothrow -> Int { val __z = mk("cap_" + "z"); return (| | captures(move __z) => { return __z.name.byte_length(); })(); }
pub fn main() nothrow -> Int { return go() - 5; }
```

### R41 — Conditional `move` of an `Array<String>` capture called `__z`

```drift
fn eat(a: Array<String>) nothrow -> Int { return a.len; }
fn go(k: Bool) nothrow -> Int { var __z: Array<String> = []; __z.push("arr_payload_long_enough_to_be_heap" + "x"); return (| | captures(move __z, copy k) => { var r = 0; if k { r = eat(move __z); } return r; })(); }
pub fn main() nothrow -> Int { return go(true) + go(false) - 1; }
```

### R42 — Conditional `move` of a `String` capture called `__z`

```drift
fn eat(a: String) nothrow -> Int { return a.byte_length(); }
fn go(k: Bool) nothrow -> Int { val __z: String = "str_payload_long_enough_to_be_heap" + "x"; return (| | captures(move __z, copy k) => { var r = 0; if k { r = eat(move __z); } return r; })(); }
pub fn main() nothrow -> Int { return go(true) + go(false) - 35; }
```

### R43 — Unused catch binder with the name of an owned parameter

```drift
fn go(e: D) nothrow -> Int { var s = 0; try { s = s + fa(7); } catch A(e) { s = s + 1; } catch { s = 99; } return s + e.name.byte_length(); }
pub fn main() nothrow -> Int { val r = go(mk("outer_" + "e")); console.print("after\n"); return r - 8; }
```

### R44 — Same as R43, binder used

```drift
fn go(e: D) nothrow -> Int { var s = 0; try { s = s + fa(7); } catch A(e) { s = s + e.n; } catch { s = 99; } return s + e.name.byte_length(); }
pub fn main() nothrow -> Int { val r = go(mk("outer_" + "e")); console.print("after\n"); return r - 14; }
```

### R45 — Same as R44, expression form

```drift
fn go(e: D) nothrow -> Int { val s = try fa(7) catch A(e) { e.n } catch { 0 }; return s + e.name.byte_length(); }
pub fn main() nothrow -> Int { val r = go(mk("outer_" + "e")); console.print("after\n"); return r - 14; }
```

### R46 — `catch e` over an owned parameter `e`; conditional `rethrow` caught inside the arm; both branches

```drift
fn go(e: D, k: Bool) nothrow -> Int { var s = 0; try { s = s + fa(7); } catch e { try { if k { rethrow; } } catch { s = s + 1; } s = s + 1; } return s + e.name.byte_length(); }
pub fn main() nothrow -> Int { val r = go(mk("outer_" + "e"), true) + go(mk("outer_" + "e"), false); console.print("after\n"); return r - 17; }
```

### R47 — Same as R43, the owned parameter belongs to an immediate lambda

```drift
fn go() nothrow -> Int { return (|e: D| => { var s = 0; try { s = s + fa(7); } catch A(e) { s = s + 1; } catch { s = 99; } return s + e.name.byte_length(); })(mk("outer_" + "e")); }
pub fn main() nothrow -> Int { val r = go(); console.print("after\n"); return r - 8; }
```

### R48 — `val e: Int` in a nested block over an owned parameter `e`

```drift
fn go(e: D, k: Bool) nothrow -> Int { var s = 0; if k { val e = 5; s = s + e; } return s + e.name.byte_length(); }
pub fn main() nothrow -> Int { val r = go(mk("outer_" + "e"), true); console.print("after\n"); return r - 12; }
```

### R49 — R5 with the binder `__e`: conditional `rethrow` out of the arm (no defect today)

```drift
fn go(i: Int) -> Int { try { return fa(i); } catch A(__e) { if __e.n > 1 { rethrow; } return 1; } }
pub fn main() nothrow -> Int { val a = try go(3) catch { 0 }; val b = try go(1) catch { 0 }; return a + b - 1; }
```

### R50 — Destruction order of two owned parameters of an empty lambda body (no defect)

```drift
fn go() nothrow -> Int { (|a: D, b: D| => {})(mk("p_first"), mk("p_second")); console.print("after\n"); return 0; }
pub fn main() nothrow -> Int { return go(); }
```

### R51 — R12 with the capture called `__z`

```drift
fn go() nothrow -> Int { var __z = mk("first"); return (| | captures(move __z) => { __z = mk("second"); console.print(__z.name); console.print("\n"); return 1; })(); }
pub fn main() nothrow -> Int { return go() - 1; }
```

### R52 — Assignment to an `Array<String>` capture called `__z`

```drift
pub struct H { pub d: D, pub xs: Array<String> }
fn arr(s: String) nothrow -> Array<String> { var a: Array<String> = []; a.push(s + "x"); return move a; }
fn some(s: String) nothrow -> Optional<D> { return Optional<D>::Some(mk(s)); }
fn go() nothrow -> Int { var __z = arr("arr_payload_one_long_enough_for_heap"); return (| | captures(move __z) => { console.print("a\n"); __z = arr("arr_payload_two_long_enough_for_heap"); console.print("b\n"); return __z.len; })(); }
pub fn main() nothrow -> Int { return go() - 1; }
```

### R53 — Same, a struct with a `D` and an `Array<String>`

```drift
pub struct H { pub d: D, pub xs: Array<String> }
fn arr(s: String) nothrow -> Array<String> { var a: Array<String> = []; a.push(s + "x"); return move a; }
fn some(s: String) nothrow -> Optional<D> { return Optional<D>::Some(mk(s)); }
fn go() nothrow -> Int { var __z = H(d = mk("in_" + "one"), xs = arr("arr_payload_one_long_enough_for_heap")); return (| | captures(move __z) => { console.print("a\n"); __z = H(d = mk("in_" + "two"), xs = arr("arr_payload_two_long_enough_for_heap")); console.print("b\n"); return __z.xs.len; })(); }
pub fn main() nothrow -> Int { return go() - 1; }
```

### R54 — Same, `Optional<D>`

```drift
pub struct H { pub d: D, pub xs: Array<String> }
fn arr(s: String) nothrow -> Array<String> { var a: Array<String> = []; a.push(s + "x"); return move a; }
fn some(s: String) nothrow -> Optional<D> { return Optional<D>::Some(mk(s)); }
fn go() nothrow -> Int { var __z = some("opt_" + "one"); return (| | captures(move __z) => { console.print("a\n"); __z = some("opt_" + "two"); console.print("b\n"); return match __z { Some(q) => { q.name.byte_length() }, None => { 0 } }; })(); }
pub fn main() nothrow -> Int { return go() - 7; }
```

### R55 — Conditional `move` of `__z`, then an assignment to it; both branches

```drift
fn eat(d: D) nothrow -> Int { return d.name.byte_length(); }
fn go(k: Bool) nothrow -> Int { var __z = mk("one_" + "z"); return (| | captures(move __z, copy k) => { var r = 0; if k { r = eat(move __z); } __z = mk("two_" + "z"); console.print("set\n"); return r + __z.name.byte_length(); })(); }
pub fn main() nothrow -> Int { return go(true) + go(false) - 15; }
```

### R56 — Three assignments to `__z` in a loop

```drift
fn go() nothrow -> Int { var __z = mk("it_" + "0"); return (| | captures(move __z) => { var i = 0; while i < 3 { __z = mk("it_" + "n"); i = i + 1; } return i; })(); }
pub fn main() nothrow -> Int { return go() - 3; }
```

### R57 — R43 with parameter and binder called `__match_binder_e`

```drift
fn go(__match_binder_e: D) nothrow -> Int { var s = 0; try { s = s + fa(7); } catch A(__match_binder_e) { s = s + 1; } catch { s = 99; } return s + __match_binder_e.name.byte_length(); }
pub fn main() nothrow -> Int { val r = go(mk("outer_" + "e")); console.print("after\n"); return r - 8; }
```

### R58 — Used binder `__match_binder_e` over an owned local of that name

```drift
fn go() nothrow -> Int { val __match_binder_e = mk("outer_" + "e"); var s = 0; try { s = s + fa(7); } catch A(__match_binder_e) { s = s + __match_binder_e.n; } catch { s = 99; } return s + __match_binder_e.name.byte_length(); }
pub fn main() nothrow -> Int { val r = go(); console.print("after\n"); return r - 14; }
```

### R59 — `catch A(__imm_env_0)` around the first immediate call with a capture; the binder is read after it

```drift
fn go() nothrow -> Int { var s = 0; try { s = s + fa(7); } catch A(__imm_env_0) { val z = mk("cap_" + "z"); s = s + (| | captures(move z) => { return z.name.byte_length(); })(); s = s + __imm_env_0.n; } catch { s = 99; } return s; }
pub fn main() nothrow -> Int { return go() - 12; }
```

### R60 — An owned local called `__imm_env_0` next to the same call

```drift
fn go() nothrow -> Int { val __imm_env_0 = mk("outer_" + "e"); val z = mk("cap_" + "z"); val r = (| | captures(move z) => { return z.name.byte_length(); })(); return r + __imm_env_0.name.byte_length(); }
pub fn main() nothrow -> Int { return go() - 12; }
```

### R61 — A lambda parameter called `__env_0` next to a capture

```drift
fn go() nothrow -> Int { val z = mk("cap_" + "z"); return (|__env_0: D| captures(move z) => { return z.name.byte_length() + __env_0.name.byte_length(); })(mk("par_" + "p")); }
pub fn main() nothrow -> Int { return go() - 10; }
```

### R62 — A local called `e__b8` next to a shadowing `e` whose suffixed name is the same

```drift
fn go(k: Bool) nothrow -> Int { val e = mk("one_" + "e"); val e__b8 = "two"; var s = 0; if k { val e = mk("three_" + "e"); s = s + e.name.byte_length(); } return s + e__b8.byte_length() + e.name.byte_length(); }
pub fn main() nothrow -> Int { return go(true) - 15; }
```

### R63 — Conditional `move` of an `Optional<D>` capture called `__z`

```drift
pub struct H { pub d: D, pub xs: Array<String> }
fn arr(s: String) nothrow -> Array<String> { var a: Array<String> = []; a.push(s + "x"); return move a; }
fn some(s: String) nothrow -> Optional<D> { return Optional<D>::Some(mk(s)); }
fn eat(o: Optional<D>) nothrow -> Int { return 1; }
fn go(k: Bool) nothrow -> Int { val __z = some("opt_" + "z"); return (| | captures(move __z, copy k) => { var r = 0; if k { r = eat(move __z); } console.print("end\n"); return r; })(); }
pub fn main() nothrow -> Int { return go(true) + go(false) - 1; }
```

### R64 — `catch e` with `core.drop_value(move e)` on one of two paths

```drift
fn go(k: Bool) nothrow -> Int { var s = 1; try { s = fa(7); } catch e { if k { core.drop_value(move e); } s = 2; } return s; }
pub fn main() nothrow -> Int { return go(true) + go(false) - 4; }
```

### R65 — Same as R64 with the statement `(move e);`

```drift
fn go(k: Bool) nothrow -> Int { var s = 1; try { s = fa(7); } catch e { if k { (move e); } s = 2; } return s; }
pub fn main() nothrow -> Int { return go(true) + go(false) - 4; }
```

### R66 — Same as R64, expression form

```drift
fn go(k: Bool) nothrow -> Int { return try fa(7) catch e { if k { core.drop_value(move e); } 2 }; }
pub fn main() nothrow -> Int { return go(true) + go(false) - 4; }
```

### R67 — Same as R64 in a loop, with `continue` in the arm

```drift
fn go() nothrow -> Int { var s = 0; var i = 0; while i < 4 { i = i + 1; try { s = s + fa(7); } catch e { if i % 2 == 0 { core.drop_value(move e); } if i == 3 { continue; } s = s + 1; } } return s; }
pub fn main() nothrow -> Int { return go() - 3; }
```

### R68 — Conditional `core.drop_value(move z)` of a MOVE capture

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("cap_" + "z"); return (| | captures(move z, copy k) => { if k { core.drop_value(move z); }  return 1; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R69 — Same as R68 with the statement `(move z);`

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("cap_" + "z"); return (| | captures(move z, copy k) => { if k { (move z); }  return 1; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R70 — Same as R68, followed by an assignment to `z`

```drift
fn go(k: Bool) nothrow -> Int { var z = mk("cap_" + "z"); return (| | captures(move z, copy k) => { if k { core.drop_value(move z); } z = mk("new_" + "z"); console.print("set\n"); return 1; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R71 — Same as R68, a `String` capture

```drift
fn go(k: Bool) nothrow -> Int { val z: String = "str_payload_long_enough_to_be_heap" + "x"; return (| | captures(move z, copy k) => { if k { core.drop_value(move z); }  return 1; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R72 — Same as R68, an ordinary local and no lambda

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("loc_" + "z"); if k { core.drop_value(move z); } return 1; }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R73 — R72, only the call that does not discard

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("loc_" + "z"); if k { core.drop_value(move z); } return 1; }
pub fn main() nothrow -> Int { val b = go(false); console.print("after\n"); return b - 1; }
```

### R74 — R72 followed by an assignment to `z`

```drift
fn go(k: Bool) nothrow -> Int { var z = mk("loc_" + "z"); if k { core.drop_value(move z); } z = mk("new_" + "z"); return 1; }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R75 — Conditional `eat(move z)` of an ordinary local, then output

```drift
fn eat(d: D) nothrow -> Void { console.print("eat\n"); return; }
fn go(k: Bool) nothrow -> Int { val z = mk("loc_" + "z"); if k { eat(move z); } console.print("end\n"); return 1; }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R76 — R73 with output after the `if`

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("loc_" + "z"); if k { core.drop_value(move z); } console.print("end\n"); return 1; }
pub fn main() nothrow -> Int { val b = go(false); console.print("after\n"); return b - 1; }
```

### R77 — R76 with a nested block that has a local of its own after the `if`

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("loc_" + "z"); if k { core.drop_value(move z); } { val y = mk("in_" + "y"); console.print("block\n"); } console.print("end\n"); return 1; }
pub fn main() nothrow -> Int { val b = go(false); console.print("after\n"); return b - 1; }
```

### R78 — R75 with a MOVE capture

```drift
fn eat(d: D) nothrow -> Void { console.print("eat\n"); return; }
fn go(k: Bool) nothrow -> Int { val z = mk("cap_" + "z"); return (| | captures(move z, copy k) => { if k { eat(move z); } console.print("end\n"); return 1; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R79 — R76 with a MOVE capture, both branches

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("cap_" + "z"); return (| | captures(move z, copy k) => { if k { core.drop_value(move z); } console.print("end\n"); return 1; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R80 — R77 with a MOVE capture, both branches

```drift
fn go(k: Bool) nothrow -> Int { val z = mk("cap_" + "z"); return (| | captures(move z, copy k) => { if k { core.drop_value(move z); } { val y = mk("in_" + "y"); console.print("block\n"); } console.print("end\n"); return 1; })(); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R81 — R79 with a SHARE capture that holds the last stake

```drift
pub struct App { pub d: D }
fn eata(a: conc.Arc<App>) nothrow -> Int { console.print("eat\n"); return 1; }
fn go(k: Bool) nothrow -> Int { val z = conc.arc(App(d = mk("ap_" + "p"))); return (|n: Int| captures(share z, copy k) => { if k { core.drop_value(move z); } console.print("end\n"); return n; })(eata(move z)); }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R82 — Two ordinary locals, one moved on each branch, then output

```drift
fn eat(d: D) nothrow -> Void { console.print("eat\n"); return; }
fn go(k: Bool) nothrow -> Int { val y = mk("loc_" + "y"); val z = mk("loc_" + "z"); if k { eat(move y); } else { eat(move z); } console.print("end\n"); return 1; }
pub fn main() nothrow -> Int { val a = go(true); console.print("--\n"); val b = go(false); console.print("after\n"); return a + b - 2; }
```

### R83 — R75 in a loop body

```drift
fn eat(d: D) nothrow -> Void { console.print("eat\n"); return; }
fn go() nothrow -> Int { var i = 0; while i < 2 { i = i + 1; val z = mk("it_" + "z"); if i == 2 { eat(move z); } console.print("end\n"); } return 1; }
pub fn main() nothrow -> Int { return go() - 1; }
```

### R84 — R76 with the local in a nested block, and output after the block

```drift
fn go(k: Bool) nothrow -> Int { { val z = mk("in_" + "z"); if k { core.drop_value(move z); } console.print("block\n"); } console.print("end\n"); return 1; }
pub fn main() nothrow -> Int { val b = go(false); console.print("after\n"); return b - 1; }
```

### R85 — R76 with a second local `y` declared before `z`

```drift
fn go(k: Bool) nothrow -> Int { val y = mk("loc_" + "y"); val z = mk("loc_" + "z"); if k { core.drop_value(move z); } console.print("end\n"); return 1; }
pub fn main() nothrow -> Int { val b = go(false); console.print("after\n"); return b - 1; }
```
