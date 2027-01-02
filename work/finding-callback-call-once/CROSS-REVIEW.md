# 056 — temporary receivers and arguments

| Ruling or text | Verdict | Evidence |
|---|---|---|
| 9b, including the 30 December extension to arguments | **Yes** | A shared borrow can last through the statement with one owner. On main, `cb("temporary").call()` loses its destructor while the named control runs it. |
| Approved §3.6 | **Yes-with-changes** | `val q = borrow_text(make(4));` followed by a read works today. Reject that escape, but define the boundary for repeated conditions and a throw caught inside a statement. |
| Approved §3.7 | **Yes-with-changes** | `make().pick()` selects by value today when both modes exist. The new bullet admits both without ranking them and can be read to require caller cleanup even after ownership transfers. |

Independent review by **OpenAI Codex (gpt-6.3-astra, high)** on `769f7b2cc5c8285429946061cf692b74d75804ac`, Drift 0.41.0, ABI 24 (`lang/versions.py`). I agree on statement lifetime for both shared auto-borrows. I would get the clarifications below approved before treating the two bullets as implementation instructions. All suggested wording is for owner review. The checked-in spec still says scope end for arguments and forbids borrowing rvalue receivers.

## 9b — what changes on this tree

**Observed.** I ran 17 probes from the checkout with sources and outputs under `$TMPDIR/probes`. This command reproduces the first probe given its source. The logs retain complete sources and output. Program exit codes encode results. The proposed once types were reviewed against the spec and source only. Examples labelled proposed are discriminating cases for the new rules.

```sh
export DRIFT_TMP_ROOT="$TMPDIR/drift-tmp"
p="$TMPDIR/probes/tagged"
PYTHONPATH=. /opt/drift-venv/bin/python3 -m lang.driftc.driftc --dev --stdlib-root stdlib "$p.drift" --entry main::main -o "$p"
timeout 10 "$p"
```

```drift
module main;
import std.core as core;
import std.console as console;
struct K { pub tag: String }
implement core.Destructible for K { fn destroy(self: K) nothrow -> Void { console.println(self.tag); } }
implement K { pub fn read(self: &K) nothrow -> Int { return 1; } }
fn make(tag: String) nothrow -> K { return K(tag = move tag); }
fn arg(x: &K) nothrow -> Int { return 2; }
fn cb(tag: String) nothrow -> core.Callback0<Int> { val k = make(move tag); return core.callback0(| | captures(move k) nothrow => k.read()); }
pub fn main() nothrow -> Int {
    val a = arg(make("arg"));
    console.println("after arg");
    val b = make("recv").read();
    console.println("after recv");
    val c = cb("temporary").call();
    console.println("after cb");
    val f = cb("local");
    val d = f.call();
    console.println("after local");
    val g = cb("moved");
    val e = (move g).call();
    console.println("after moved");
    return a + b + c + d + e;
}
```

Exit 6. Output in order was `after arg`, `after recv`, `after cb`, `after local`, `after moved`, `local`, `recv`, `arg`. The ordinary shared argument and receiver survive until block exit. The named callback releases its capture. Neither `temporary` nor `moved` prints (LANGUAGE_BUG X6). Under 056 each temporary tag should precede its corresponding `after` line, with `local` still last. This probe uses the existing borrowing `Callback0.call` throughout.

**Observed escape** (`escape`). Both references are used on a later line.

```drift
module main;
import std.core as core;
import std.console as console;
struct B { pub n: Int, pub s: String }
implement B { pub fn text(self: &B, k: Int) nothrow -> &String { return &self.s; } }
implement core.Destructible for B { pub fn destroy(self: B) nothrow -> Void { console.println(f"drop {self.n}"); } }
fn make(n: Int) nothrow -> B { return B(n = n, s = "s" + "t"); }
fn borrow_text(b: &B) nothrow -> &String { return &b.s; }
pub fn main() nothrow -> Int {
    val r = make(3).text(.n);
    val q = borrow_text(make(4));
    console.println(f"{*r} {*q}");
    return 0;
}
```

Exit 0, printing `st st`, `drop 4`, `drop 3`, in order. Both initializers must be diagnosed under 056 (“temporary dropped while still borrowed; bind it to a variable first”). Using either result directly inside another call in that statement should work. §2.x evaluates a leading-dot receiver once. Its synthetic `val` must preserve the source receiver's lifetime and category. It cannot turn this into the scope-lived binding of §3.5 or make an rvalue mutable.

**Proposed release note for 056.** A temporary auto-borrowed at a shared parameter formerly lived to the end of the enclosing block. Its destructor now runs at statement end. Shared temporary receivers get the same limit. Code that saved a reference into either temporary for the next statement must bind the owner first, e.g. `val b = make(4); val q = borrow_text(b);`. Audit unsafe code keeping raw pointers too. §5.14.1 leaves those lifetimes to the programmer. The lifetime example `unsafe { mk_cstr().get() }` in `doc/history.md` around line 450 needs a migration warning if `get` borrows that temporary.

Existing expectations to reconcile with owner approval include `lang/tests/driver/test_receiver_placeholder_borrowed_result.py` (also accepts `make(3).grow(.n)` with `&mut self`), its memcheck companion and `lang/tests/codegen/e2e/branch_only_temporary_destroyed` (especially `tern_ref` and the destructor traces). These are concrete compatibility changes beyond fixing the missing callback drop.

## §3.6 — give both bullets one cleanup boundary

§3's “Statement terminators” includes whole compound statements. §8.2 re-evaluates the condition, §8.5 permits a handler inside an initializer, and §22.1 allows a lambda body with no statement at all. “End of the statement that contains the call” alone gives different answers here.

```drift
var i = 0;
while i < 2 and arg(make("round")) == 2 { i = i + 1; }
val f = core.callback0(| | nothrow => arg(make("body")));
```

**Proposed.** Treat a simple statement, including its nested calls, as one cleanup scope. An expression-bodied function or lambda has an implicit return statement per invocation. For compound statements, keep a borrowed scrutinee or iterable alive through its dependent arms or iteration. Give a repeated test its own dynamic lifetime through that round, ending before retest and on false, break, continue or unwinding. A counted loop step gets a fresh lifetime each time. This preserves the order pinned by `branch_only_temporary_in_loop_condition/expected.json` (body then drop). Waiting until the whole loop exits would accumulate owners. A short-circuited operand creates none.

**Exceptional exit** (`fail`, using a throwing later argument).

```drift
module main;
import std.core as core;
import std.console as console;
pub error Boom { k: Int }
struct K { pub tag: String }
implement core.Destructible for K { fn destroy(self: K) nothrow -> Void { console.println(self.tag); } }
fn cb(tag: String) nothrow -> core.Callback1<Int, Int> { val k = K(tag = move tag); return core.callback1(|a: Int| captures(move k) nothrow => { console.println(k.tag); return a; }); }
fn fail() -> Int { throw Boom(k = 1); }
fn g(x: &K, n: Int) nothrow -> Int { return n; }
pub fn main() nothrow -> Int {
    val a = try cb("receiver").call(fail()) catch { console.println("caught 1"); 1 };
    val b = try g(K(tag = "arg"), fail()) catch { console.println("caught 2"); 2 };
    console.println("after");
    return a + b;
}
```

Exit 3. Output was `caught 1`, `caught 2`, `after`, `arg`. No `receiver` line appeared. The argument failed before either body ran. Under the source-boundary reading the order should be `caught 1`, `receiver`, `caught 2`, `arg`, `after`.

§8.5 calls expression `try` sugar for a block. Specify whether that lowering can advance a drop. I recommend using the source boundary. A catch inside the same initializer runs before statement cleanup. A throw leaving a statement cleans it up before transferring to an outside handler. This also covers a later sibling throwing after a successful call. Drop only completed, still-owned temporaries, once in reverse construction order (§§4.12, 16.1.1). Register each before evaluating the next operand. Costs include tracking which branches constructed a value and preserving cleanup on all exits.

Apply the escape check to the actual referent, including a reference carried by an aggregate, returned from a nested call or stored via a mutable parameter. A reference to an independently live owner returned through a temporary wrapper can survive. Passing an existing reference, `xs[i]` rooted in a named array, or a reference-returning `x.get()` creates no new owner of the referent. Borrowing a field of a fresh owner still depends on that owner. Explicit `val r = &make();` and `val p = &mut make();` keep §3.5's binding lifetime. The cost is propagating origins through projections and call results. A blanket ban on reference results would reject valid chains.

## §3.7 — rank the modes and follow ownership

**Overload counterexample** (`over`).

```drift
module main;
struct B { pub n: Int }
implement B {
    pub fn pick(self: B) nothrow -> Int { return 1; }
    pub fn pick(self: &B) nothrow -> Int { return 2; }
}
fn make() nothrow -> B { return B(n = 1); }
pub fn main() nothrow -> Int { val x = make(); return make().pick() * 10 + x.pick(); }
```

Exit 12, consistent with `lang/driftc/type_checker.py::_receiver_preference`. Shared-first on both would give 22. §3.6 explicitly preserves receiver overloading. Prefer an equally applicable by-value overload on an owned rvalue, then shared, never mutable. Keep the lvalue rule. This preserves the old §3.7 choice wherever one existed.

**Transfer counterexample** (`identity`).

```drift
module main;
import std.core as core;
import std.console as console;
struct K { pub n: Int }
implement core.Destructible for K { pub fn destroy(self: K) nothrow -> Void { console.println("drop"); } }
implement K { pub fn keep(self: K) nothrow -> K { return move self; } }
pub fn main() nothrow -> Int {
    val v = K(n = 7).keep();
    console.println("after");
    return v.n;
}
```

Exit 7, printing `after` then `drop`. Here the result owns the original receiver across the statement.

Limit statement cleanup to a temporary the caller still owns. For an ordinary by-value receiver, protect it while arguments evaluate, then hand destruction responsibility to the callee on dispatch (§§3.8.1, 4.12). The callee may even return it. Destroying it again in the caller would violate §16.1.1. If a later argument throws before transfer, the caller still owns it. For shared dispatch the caller retains it throughout. The special in-place once call is covered under ruling 6. Cost is one ownership transition in cleanup planning, including the pre-dispatch failure path.

**Direct moves affect both bullets** (`mixed`).

```drift
module main;
import std.core as core;
struct B { pub n: Int }
implement core.Destructible for B { pub fn destroy(self: B) nothrow -> Void { } }
implement B { pub fn read(self: &B) nothrow -> Int { return self.n; } }
fn read(b: &B) nothrow -> Int { return b.n; }
pub fn main() nothrow -> Int {
    val x = B(n = 1);
    val y = B(n = 2);
    return read(move x) * 10 + (move y).read();
}
```

Compilation exited 1 with “cannot borrow an expression that moves the borrowed value” on both operands. §3.5 rejects borrowing the moved value itself. The replacement §3.7 explicitly lists `move obj`. I recommend specifying that automatic shared borrowing of an owned move result first transfers it to a fresh statement owner, in both positions. Keep the rejection for explicit `&(move x)` in bindings. This needs a narrow clarification of §3.5, transfer tracking and a diagnostic for subsequent uses of the source. It avoids silently legalizing arbitrary explicit borrows of moved places. A call producing a fresh result from a moved argument, e.g. `arg(make(move tag))`, is independently valid.

## Remaining 02R rulings and JOB.md

| Ruling | Verdict | Reason |
|---|---|---|
| 1 — names | Yes | `Once` belongs to the callable family. `Throw` keeps its existing position before arity, with the corresponding snake-case constructors. |
| 2 — explicit move of Copy | Yes | §4.1 invalidates even a Copy source. Moving into a closure and moving out of its persistent slot are separate events. |
| 3 — implicit conversion | Yes | Restricting a repeatable callback to one invocation is sound with matching signature, effect and escape constraints. Transfer of a named owner still requires `move`. |
| 4 — remove `spawn_cb` | Yes | The alias duplicates `spawn` and pre-1.0 policy rules out keeping both after migration. |
| 5 — fix C | Yes | All three fixtures construct a repeatable callback with a syntactic move out, including the untaken branch. Preserve first-call results 2, 9 and 7 separately. |
| 6 — release by place owner | Yes-with-changes | Keep the owner, including for a parked task. Resolve the explicit-move exception, overwrite and the obsolete “block end” row. |
| 7 — bare consuming call | Yes | §3.7 permits a consuming lvalue method. For this specific call the receiver loses usability without transferring its cleanup obligation. |
| 8 — writes to owned captures | Yes | A persistent write needs exclusive access. §22.4 gives mutating closures `FnMutN` and `FnOnceN`, while `CallbackN.call` takes shared self. |
| 9a — bare consuming operand | Yes | §§1.3 and 4.1 require an explicit transfer of a named move-only value, even at an intrinsic. Apply §4.3's duplication rules. |
| 10 — receiver held during call | Yes | Argument evaluation must preserve the receiver already selected. Today's borrowing callback can run the old body after replacement. |
| JOB.md as a whole | Yes-with-changes | Keep the two callable families and runtime ownership. Resolve the conflicts and omissions below before verbatim adoption. |

### 6 — a consumed callback still has an owner

`stdlib/std/concurrent/concurrent.drift:1747–1757` captures `cb` in the thunk. In `lang/language_runtime/posix/thread_runtime.c`, `drift_run_callback` calls then drops (2173–2188), `drift_drop_callback` drops without calling (2190ff), and `drift_vt_registry_cleanup_atexit` drops an incomplete task's registered callback before freeing its stack (315–340). Moving the inner callback into an ordinary stack local would remove that ownership path. I inspected the parked-task path in source only. It gives no guarantee for resources already moved onto the abandoned stack.

**Counterexample for §§3.7, 3.8.1, 4.12 and JOB §22.5** (proposed once types, with an observable destructor in each environment).

```drift
var cb = make_once("old");
(move cb).call();
mark();
cb = make_once("new");
cb.call();
```

§3.7 names `move obj` as an rvalue. §4.12 says “Moving (`move x`) transfers destruction responsibility to the receiver.” JOB says the value “is not moved by the call”. The three readings can release `old` inside the call, at the semicolon or on overwrite. Only the last implements rulings 6 and 7 together.

**Recommendation.** Define a consuming callback invocation as an explicit exception for a root local, parameter or owned capture, both `cb.call()` and `(move cb).call()`, including dispatch through an `FnOnceN` bound. Consume permission at receiver evaluation. Leave the value live for cleanup in the original place until overwrite (§16.1.1) or owner destruction. In this example, `mark()` precedes the drop of `old`, and `new` drops on scope exit. An ordinary `val other = move cb;` still transfers ownership. A genuine temporary `make_once().call()` has a statement owner per 9b, superseding only the block lifetime in DECISIONS item 6 and DESIGN §4. A borrowing `(move many).call()` gets the ordinary temporary rule. For ruling 7, cross-reference this exception from §§1.3 and 4.1. Their explicit-transfer rule still applies to `take(move cb)`. Leave the general by-value method question open.

**Cost.** Keep static usability separate from drop responsibility. Clear a capture's live flag on an actual transfer, retain it on in-place consumption and restore it on reinitialization. Keep a bound call's consumption recorded through generic instantiation and package round trips even when instantiated with a Copy function or `CallbackN`. A consumed value can retain a lock or last sender until its owner dies. Use a shorter owner scope where timely release matters. No new runtime slot or callee drop is needed.

### JOB §22.4 — classify valid operations, then check the required trait

**2 and 9a, observed.** These two programs separate legal duplication, explicit consumption and invalid source.

```drift
module main;
import std.core as core;
pub fn main() nothrow -> Int {
    val k = 7;
    val f = core.callback0(| | captures(move k) nothrow => { return move k; });
    val j = 7;
    val g = core.callback0(| | captures(copy j) nothrow => { return move j; });
    return f.call() * 10 + f.call() + g.call() * 10 + g.call();
}
```

Exit 147 (70 + 77). `hir_to_mir.py::_move_from_callback_capture_slot` loads, zeroes and clears the live flag for a MOVE or SHARE slot. §4.13.4 makes the zero an implementation detail. Under ruling 2 reject the first constructor with `E_CLOSURE_CALL_ONCE`, even if the callback is invoked only once. Suggest `captures(copy k)`. The second moves a per-call copy. A body that only reads `k` after `captures(move k)` leaves the environment reusable.

```drift
module main;
import std.core as core;
import std.mem as mem;
struct D { pub n: Int }
implement core.Destructible for D { pub fn destroy(self: D) nothrow -> Void { } }
pub fn main() nothrow -> Int {
    val a = D(n = 1);
    core.drop_value(a);
    var g = D(n = 2);
    val b = D(n = 3);
    val old = mem.replace(g, b);
    return old.n * 10 + g.n;
}
```

Compilation exited 1 with `cannot copy 'a': type 'D' is not Copy (use move a)` and the same error for `b`. Changing only the operands to `core.drop_value(move a)` and `mem.replace(g, move b)` gave exit 23 (`transfer`). The destination `g` is borrowed. The destructor matters for the probe. Without the destructor, changing the return to `return old.n * 10 + g.n + a.n + b.n;` compiled and returned 27 (`duplicate`). A plain scalar record is a poor negative control for 9a. See `lang/driftc/type_checker.py:15285` for the resolved operand check.

JOB counts “by `throw x`” and “by giving it to a consuming intrinsic” for non-Copy values. §14.3.2 instead requires `throw move e`. I compiled `fn forward(e: Error) -> Void { throw e; }` with an empty main returning 0. Exit 1, `cannot copy 'e': type 'Error' is not Copy (use move e)`. Even a once slot must reject these bare operands. Only valid consumption contributes to the trait. Spell the examples with `move`, include §4.3 `ConstShare` wherever duplication is allowed, and retain the primary ownership error. A by-value match that consumes (§10.4), a consuming receiver or building a nested move capture can count without a separate move expression. No projected move is legalized (§4.13.1).

**Implicit capture counterexample** (child finding, reproduced as `nested`).

```drift
module main;
import std.core as core;
pub fn main() nothrow -> Int {
	val N: Int = 7;
	val f = core.callback0(| | nothrow => { val g = core.callback0(| | nothrow => N); return g.call(); });
	return f.call() * 10 + f.call();
}
```

Exit 70. The second invocation reads zero. §22.2.1 expressly says “read-only uses still borrow.” The observed result cannot establish that reading a Copy name implicitly moves it. Apply §22.2.1 first, then §22.2.3's escape rules. Reject a prohibited borrow escape at its boundary. Count a nested capture against the outer closure only if construction actually consumes an owned outer slot. Explicit `captures(move N)` on the inner closure provides that case when the outer owns `N`. Treating all boxed reads as moves would require separate owner approval. Cost is distinguishing inferred capture mode from the representation chosen for boxing.

### JOB §§22.4–22.5 — writes are missing

```drift
module main;
import std.core as core;
pub fn main() nothrow -> Int {
    var k = 1;
    val cb = core.callback0(| | captures(move k) nothrow => { k = k + 1; return k; });
    val a = cb.call();
    val b = cb.call();
    return a * 10 + b;
}
```

Exit 11. This body assigns a persistent slot without moving it out. JOB §22.5 requires `FnN`, but its §22.4 rejection rule covers only closures that implement **only** `FnOnceN`. A mutating closure also implements `FnMutN`. State the write restriction explicitly for repeatable slots including implicit conversions. Reserve `E_CLOSURE_CALL_ONCE` for actual consumption and explain the need for exclusive access on a write. Reject writes to owned storage through fields, mutable methods or `mem.replace(g.res, fresh())` too. DESIGN §2's “borrows: call-many” for that last example only answers the move question. Keep a move out on any path sufficient for once-only, even after reinitialization. A once invocation must read its own writes.

Cost is checking exclusive uses as well as moves and keeping one authoritative slot. A per-invocation copy is separate. A suggestion to borrow a local mutably must respect non-escape (§22.2.3) and the callable's mutation requirements. It cannot generally repair a stored or spawned closure.

### JOB §22.5 — when a call starts and ends

**10, observed** (`hold`).

```drift
module main;
import std.core as core;
pub fn main() nothrow -> Int {
    var cb = core.callback1(|a: Int| nothrow => 10 + a);
    return cb.call(match true { true => { cb = core.callback1(|b: Int| nothrow => 90 + b); 1 }, false => { 2 } });
}
```

Exit 11. The old callback ran. The approved hold should reject the program before lowering. `hir_to_mir.py::_lower_iface_call` evaluates the receiver before its arguments. `borrow_checker_pass.py:2628–2760` defers receiver loans and specifically holds indexed places. Interface assignment already accounts for the old value's destruction (`stage2/destructible_authority.py::DropClassifier`, `test_interface_assignment.py`). For an owning callback, releasing the old environment between that read and dispatch could leave the call using released storage (LANGUAGE_BUG X9). This probe uses captureless bodies and establishes selection order only.

JOB places the prohibition in the once paragraph. Extend it explicitly to borrowing dispatch. Hold the evaluated place, including overlapping bases and projections, through positional and keyword arguments and execution. Forbid replacement, move-out and conflicting mutable access, including via a nested capture. Allow compatible reads on shared calls. A consuming receiver is already unusable. This includes `(move cb).call(...)` on a once root. Preserve the restrictions of an exclusive receiver when one is required. End the hold on return **or abandonment**, retaining any longer result loan.

```drift
try { cb.call(fail()); } catch { cb = fresh(); cb.call(1); }
```

For a mutable once binding, the later argument's throw leaves the original consumed even though the body never ran. A retry without assignment is invalid. Replacing it in the handler releases it and permits the fresh call. Conversely, a handler reached only from a throw **before** receiver evaluation has no consumption from that call. Replace the blanket “a `catch` block of a `try` that contains the first call” with a rule over reaching paths. Cost is carrying consumption and expiring the call's own hold independently on exceptional edges. If an argument catches its own error and evaluation continues, keep the hold.

Also replace “while it is a field” with the supported receiver set in DESIGN §4. Exclude `xs[i].call()`, borrowed captures and references as well as fields for consuming dispatch. Allow extraction into an owner via replacement. Apply the same restrictions to bound dispatch so specialization cannot bypass them.

### JOB — conversion, effects and API inventory

- **§§22.0.1, 22.2.3, 22.5.** The first bullet says callback interfaces “do not capture environment and may be stored/returned freely”. §6.9 and §22.2.3 restrict escape. §22.5 says “Erasure is explicit”. Specify that the interface can own an environment and that a typed once destination requests conversion. For example, `val one: core.CallbackOnce0<Int> = move many;` works, a bare named `many` fails, and assignment, field initialization, argument and return follow the same rule. Keep the conversion one-way and preserve the explicit move in the implicit wrapper. A type implementing `Callback0` can first erase to that interface. Do not infer a direct `FnOnce0` proof from arbitrary user methods. Cost is recording the conversion in HIR and preserving escape checks. An explicit `core.callback0` around a consuming body still fails before any outer conversion. Split the existing code fence around the insertion before `erase1`.
- **§22.4 and ABI §4.1.** Change “may also” to guarantee the matching once capability for repeatable functions and callbacks. State the 0–6 families, `FnOnceThrowN` and `callback_once_throwN` explicitly. Mark nonthrowing examples `nothrow` as in `stdlib/std/core/core.drift:388,477`. Same slot order means the same layout. A throwing slot still returns a `FnResult`-shaped result (§14.6.1), so `CallbackThrow0<Int>` cannot be retyped as nonthrowing. Cost is keying resolution by arity, effect and multiplicity (`checker/call_resolver.py:210–229`) and specifying which bound selects the call when both are present. A body `return f.call() + f.call();` under only `F is core.FnOnce0<Int>` must fail even for a function argument. DESIGN §3 proposes rejecting mixed bounds initially.
- **§22.2.4.** The proposed correction for a moved second owner is sound. Include overwrite as another release point. In `captures(share a)`, replacing the captured value drops the previous owner then (§16.1.1). Count each live owner once, wherever it ends up. This requires the same slot tracking as ruling 6.
- **§§19.2–19.8 and drift-concurrency.md:288–293.** Use “at most once” throughout, including §22.0.1. A dropped callback or rejected submission need never run. Keep the four signature changes and the `vt_spawn` ownership sentence. Include `spawn_on_labeled` and name `spawn_blocking_on` and `run_blocking_on` (`concurrent.drift:1892,1641,1661`). Preserve §19.9 constraints. Omit `scope.spawn` from the normative list as instructed. The example comments confer no API approval. The alias migration count still matches 94 lines in 66 files (`rg -F 'conc.spawn_cb(' -g '*.drift' -g '*.py' examples lang/tests tools`). Include the escape-table row at `lang/driftc/driftc.py:2898`. I could not verify downstream counts from this tree.
- **Migration cost.** The three tests in ruling 5 are only part of it. For example, `test_consume_intrinsic_bare_operand.py` now includes a positive `boxed_drop` with `core.callback0` and `core.drop_value(move a)`. Preserve its drop check in a once slot and re-enumerate affected callers and ownership corpus expectations at implementation time. Existing-test approval for the three named cases does not extend to those additional files.
