# Review: Job 095's borrow rule against 02E's plan and the specification

Research only; no compiler, stdlib, test or specification file was changed.
Labels: **Observed** (run here), **Confirmed** (read in the code or the spec), **Inferred**, **Proposed**, **Open**.

## Verdict

| Decision | 095's choice | 02E recommends | This review recommends | 095 agrees with this review |
|---|---|---|---|---|
| 1. Which arguments a result borrows | 1A, the bodies decide. Gap: a callable that came in as a parameter borrows nothing (B2) | 1A | 1A, with the gap closed | rule yes, coverage no |
| 2. Reached through a `&mut` or raw pointer in the argument | 2C, not at all. For `Optional<&mut T>` this is **less than main has today** (B1) | 2A | 2A. Minimum to integrate: the `&mut` half for results that hold a `&mut` | **no** |
| 3. Iterator kept in a variable | A fourth option, "3C": the container's own methods are left to the run-time check, everything else is rejected. Gap: a `&mut` into the container (B3) | 3A | 3C, with the gap closed. 3A is also sound but changes normative text of spec 8.3 | yes, except the gap |
| 4. Destructor is a use | 4A, now | 4A, as a second step | 4A, now | yes |

**Recommendation: integrate 095 after one correction round; do not replace it, and do not integrate it as it is.** 095 is the right base: of 02E's 59 probes
that read freed memory on main it rejects 57 (the other two belong to decision 2), it rejects nothing in the stdlib or the examples, and has no wrong result on
02E's "which argument" programs. But it also makes main worse in one place: programs that main rejects compile again and read freed memory, one of them with only public
stdlib calls and a crash with signal 11. Corrections:

1. **B1, regression, blocking.** A result that holds a `&mut` reached through a `&mut` operand must keep that operand borrowed. This also closes the nested `ScopeGuard`.
2. **B2, blocking.** A call of a callable *parameter* must borrow its arguments. `doc/history.md` of 095 says function values are covered.
3. **B3, blocking if 3C is chosen.** A `&mut` into a container must not stay usable while a live iterator hands out the same element.
4. **Decision 2, shared and raw-pointer half** (`w.cur()`, `rt.downcast`): take 2A in the same round if the owner agrees. Otherwise list it as not covered;
   095's "Not covered" does not mention it.
5. Each correction needs a rejected and a valid, compiled-and-run regression. The "Not covered" text of 095 must name every form in question 2 that stays open.
6. The spec text of question 4, once approved. 02E's wording is not correct for 095 as built.
7. Smaller: a call without a recorded fact should be an internal error, as `PLAN.md` step 4 asks, not "no loan" (question 2, last part).

The owner decides 2 and 3 and the wording. If only what main has today is to be kept, correction 1 can be limited to `Optional<&mut T>`.

## How this was tested

- **Trees** (under `$TMPDIR`): *main* = `cb1a6bcd`; *095* = main + `candidate-095.diff`; *prototype* = main + `repros/prototype.diff`, used with
  `summary` and with `summary` + tie (decision 2A).
- **Merge (Observed).** The diff conflicts in three places, not two, all trivial: the end of `doc/history.md`, the parameter list of `from_typed_fn`, and the call in
  `_borrow_check_lambda_definitions` (keep both `outer_const_ids` and `borrow_facts`).
- **Probes:** 02E's 108 with `repros/run_probes.py`, and about 110 of this review with the same runner. The source of those that matter is at the end of this file. "freed" = valgrind
  reports an invalid read. An exit code after a freed read means nothing.
- **Corpus:** `repros/corpus.py` (1159 programs), plus the cases it leaves out, run with the e2e runner on the 095 tree.
- **Tests on the 095 tree:** `test_call_result_holds_borrow.py`, `test_scope_guard_borrows_stack.py`, `test_array_mutator_receiver_loan.py` and the changed test of
  `test_operand_through_reference_not_copied.py`: 106 passed. `test_store_declaration_order.py -k scope_guard`: 20 passed; the rest of that file was not run to the end.
- **Not run:** the full suite, sanitizer and memcheck lanes, downstream code, the Drift programs inside the other Python tests, the stdlib as a package.

Line numbers `bcp:N` and `ro:N` mean `lang/driftc/borrow_checker_pass.py` and `lang/driftc/stage1/ref_origins.py` in the merged 095 tree; `diff:N` is a line of `candidate-095.diff`.

## 1. Which option does 095 implement?

### Decision 1: 1A (Confirmed)

`_note_sources` (`ro`, diff:956 ff.) turns the origin summary of 01W into `CallSource(points, holds)` per operand, and `_call_result_loans` (bcp:1845 ff.) makes loans of it.

- **Observed:** `second(a, b)` with `a` changed is accepted, with `b` changed rejected; `either(..)` borrows both; the key of `m.get(k)` and `s.pick(k)` is free. A call through an interface borrows what an
  implementation in the program can return. Same answers as 02E's *summary* prototype.
- 1A is right, for 02E's reason: the signature rules reject valid stdlib code.
- **Gap B2 (Observed).** `fn use1(f: Fn(&Int) nothrow -> &Int) .. { .. val r = f(a[0]); a = [1]; return *r; }` is accepted and reads freed memory. The same holds for a `View` result, a
  two-argument function, a `Callback1` parameter, a callable that is passed on (`app(a[0], f)`), and a `&mut B` parameter as the argument. Accepted on main too, so not a regression. A local function value, a struct field and a local callback are
  rejected correctly.
- **Cause (Confirmed by experiment).** The result of such a call is the atom `KL(b)`, "a reference to local `b` if the callable hands it back". `_note_sources` compares it with the operand's `L(b)`
  (ro:2565, `args[idx] & result`), which never matches. Reading `KL(b)` as `L(b)` there made 095 reject all of these except the `&mut B` parameter, whose operand is a parameter and not a local. A valid callable such
  as `second` is then rejected as well: the function cannot know which one it gets. That is the same conservative answer that 1A gives for two possible arguments.

### Decision 2: 2C, and a regression (Observed)

A `holds`-only operand gives only what lies *behind* it: `loans |= self._loans_behind(given, keep=False)` (diff:554). The loan on the operand itself is dropped.

02E describes 2C as "nothing newly rejected, safe code still reads freed memory". With 095 it is worse than that. Main has a special rule: `Optional<&mut T>` borrows the receiver or first
argument (`_call_returns_optional_mut_ref`). 095 returns from the new branch at bcp:1820 before it reaches that rule (bcp:1826).

| Program (`w: W { m: &mut Array<Int> }`) | main | 095 | prototype, no tie | prototype + tie (2A) |
|---|---|---|---|---|
| `val a = w.opt_mut(); w.reset(); .. a ..` | rejected | **freed** | freed | rejected |
| the same through a free function | rejected | **freed** | freed | rejected |
| the same, `w` moved away | rejected | **freed** | freed | rejected |
| `match w.opt_mut() { Some(q) => { w.reset(); .. *q .. } .. }` | rejected | **freed** | freed | rejected |
| two live `&mut` to one element | rejected | **accepted**, both write | accepted | rejected |
| `val a = g.peek_mut(); val g2 = g.push([1]); .. a ..` (`ScopeGuard`) | rejected | **freed, signal 11** | freed, signal 11 | rejected |
| `g.peek_mut()` twice, one replaces the value, the other reads | rejected | **freed** | freed | rejected |
| `w.cur_mut()` (plain `&mut`), then `w.reset()` | freed | freed | freed | rejected |
| 02E's `x_two_mut_items` (two items of a mutable iterator) | rejected | accepted, 42 | accepted | rejected |

- The last row's program is harmless (two different elements), but the same change lets in the unsafe ones. 02E's text missed this: the prototype without tie regresses in the same way, and `PLAN.md` step 3 proposes to remove
  `_call_returns_optional_mut_ref`. That is safe only together with 2A or 2B.
- **Which is right: 2A.** A `&mut` cannot be copied. A `&mut` in the result that came through a `&mut` operand is therefore a reborrow of that operand (or was moved out of it), and two such results must
  not live at once. For shared results through a `&mut` or a raw pointer, 02E's argument stands.
- **Cost, measured.** In a copy, 095 was given one more rule: when the result holds a `&mut` and the operand is taken by `&mut`, its own loan stays. All rows above are then rejected. Over the 1159 programs
  exactly the 9 `condvar_*` programs of `PLAN.md` are newly rejected (`val v = g.get_mut();` kept across `cv.wait(g)`), and nothing in the stdlib. This rule does not close `w.cur()` (shared result).
- Limiting the rule to `Optional<&mut T>` restores main. **Inferred:** it costs no program, because main has that rule and the corpus compiles.

### Decision 3: an option of its own, "3C"

Confirmed in `_conflicting_loans` (bcp:1374), `_is_container_method` (diff:163), `_is_iterated_container` (diff:557). For ten named types of `std.containers`, as long as they run over the container itself:

| Change while `it` is used later | 095 | 3A | 3B |
|---|---|---|---|
| a method of the container (`xs.push(3)`, `m.insert(..)`) | compiles; run-time check | rejected | run-time check |
| an element write (`xs[1] = 7`) | compiles | rejected | compiles |
| `xs = ..`, `move xs`, `refill(xs)`, `&mut xs`, a change of a value around the container | rejected | rejected | compiles |
| an item handed out before the change is used after it | rejected | rejected | rejected |
| the iterator came from your own function | borrows like any value | rejected | compiles |

- **It is coherent (Confirmed).** The run-time check reads the container's `gen`. It is valid exactly as long as the container stays where it is, and 095 rejects what breaks that. It closes what 3B leaves open, and
  also the same holes in `for` loops (`for x in &xs { xs = ..; }`). Every `gen` write in `stdlib/std/containers/array.drift` is `self.gen + 1`, so a method cannot restore an old value (the `gen` of the built-in array is the compiler's; it was not read).
- **But it has a gap, B3 (Observed, freed on main and on 095).** The exemption also lets you *keep* a `&mut` into the container, and a write through it does not change `gen`:

  ```drift
  var it = iter.Iterable::iter(&xs);          // xs: Array<Array<Int>>
  val q = &mut xs[0];
  match it.next() { Some(a) => { val e = &a[0]; *q = [1]; return *e; }, None => { return 98; } }   // freed
  ```

  The same with `m.get_mut(1)` under a `HashMap` iterator, and in a `for` loop that keeps `q = &mut xs[i]` for the next round. Without an iterator the program is rejected (`s.get(0)` instead of `it.next()`).
  3A rejects the first two; the prototype accepts the `for` form, so 3A alone does not close that one.
- **Proposed fix for B3:** when an iterator hands out an item (`next`, also the one of a `for` loop), treat it as a borrow of the container at that point, and report a live `&mut` loan inside it. `xs[1] = 7` and
  `m.get_mut(k)` whose result is no longer used stay valid; the e2e case `hashmap_iter_getmut_no_invalidate` needs the second.
- **Which is right?** 3C, corrected. It agrees with spec 8.3 as it stands: modifying a container during iteration "abort[s] the process", and the text does not separate `for` from a hand-written `next()`. 3A needs a change of that
  rule and a rewrite of 18 existing tests. Against 3C: the error comes at run time, and the compiler has a list of type names, which a new stdlib iterator must join. If the owner prefers compile-time errors, 3A is a clean later step.

### Decision 4: 4A, now

`_destructor_reads_borrow` (diff:364) keeps the loans to the end of the scope or to a move that always happens.

- **Observed:** the freed read in a destructor is rejected, also through `Optional`, for a `_`-prefixed name and with an early block end. The prototype accepts the `_` case, so 095 is better here.
- 02E wanted a second step because of `concurrent.drift:2377` and the scope of a bare block. 095 solves that (a block of its own in the flow graph, diff:731-738), and no stdlib place is rejected. There is no reason left to wait.

## 2. Soundness: what stays open with 095

### 02E's 108 probes (Observed)

59 read freed memory on main, 2 with 095. 68 are newly rejected (those 57, and 11 that read a changed or moved value or use a stack under its guard); 1 is newly accepted (`x_two_mut_items`, above). Still accepted:

| Probe | Result with 095 | Closed by decision 2 |
|---|---|---|
| `x_reborrow_through_mut` (`w.cur()`) | freed | 2A, 2B |
| `x_downcast_box_dropped` | freed | 2A only |
| `x_guard_peek_after_pop` (`g.peek()` stored) | aborts | no: `DIAGNOSIS.md` section 5 (still accepted with the tie) |
| `x_mutex_ref_after_unlock` | writes without the lock | 2A only |
| `x_registry_ref_after_set` | 42, no invalid read | no option |
| `x_condvar_idiom` | 42 | 2A rejects it |
| `range_builtin` (`xs.range()`, then a method) | throws, as intended by 3C | not applicable |

### Further shapes of this review (Observed)

| Shape | main | 095 | Closed by |
|---|---|---|---|
| `Optional<&mut T>` through a `&mut` (9 programs, see B1) | rejected | **accepted: 6 freed, 2 with two `&mut` to one value, 1 harmless** | 2A, 2B |
| `w.cur_mut()`, `o.w.cur()` (nested field), `&w.arr()[0]`, then `w.reset()` | freed | freed | 2A, 2B |
| Nested guard: `var g2 = g1.push(..); val e = &(g2.peek() item)[0];`, then `g1` is moved away | freed | freed | 2A, 2B (prototype + tie rejects) |
| A reference into a mutex value, the guard moved away, another lock replaces the value | freed | freed | 2A only |
| Callable parameter (B2: 7 forms) | freed | freed | correction 2, not decision 2 |
| `&mut` into a container under a live iterator (B3: 3 forms) | freed | freed | correction 3, not decision 2 |
| Store by a call or through a reference: `rs.push(b.first())`, `l.note(..)`, `q.last = ..`, `keep(s, xs[0])`, `d.push_back(..)`, in a lambda | freed | freed | question 6 |
| `val v: Num = b.view();` (interface value), then `b` changed | freed | freed | question 6 |
| Generic body: `val t = f(b); b = ..; u(t)` with `T = View` | freed | freed | question 6 |

The nested guard matters for 095's own text: the migration note tells users to write `g1.push(..)`, and that result does not keep `g1` borrowed.

Rejected by 095 and freed on main, beyond 02E's list: `mem.replace(v, b.view())`, `rs[0] = b.first()`, a ternary, a `try` expression, a boxed callback over a call result, a write through `p` while `p.first()` is used, `&b.get()[0]` on a `Box`.
Valid and accepted by both: `share a` while `a.get()` is used (spec 4.4a requires it), a view rebound in a loop, two shared results, builder chains, `*g.get_mut()` in a loop condition.

### Calls without a fact

- **Confirmed:** a call that is not in `borrow_facts` silently gets only the old built-in shapes (bcp:1820; comment at diff:150). `PLAN.md` step 4 asks for an internal error.
- **Observed:** with a log in that place, over the corpus and the probes, the only such calls in the two main passes were calls of a qualified member without call info, such as `Optional::None()`; the ones looked at take no argument and so
  borrow nothing. The re-check of a lambda body after specialization (`_borrow_check_lambda_body`, `driftc.py`) runs with *no* facts at all.
- **Inferred:** that re-check loses nothing for a lambda in a plain function, whose definition was checked with facts. In a generic function the type was unknown then, so it has the gap of question 6.
- No freed read was traced to a missing fact. The internal error is still worth having: it turns a future hole into a report.

## 3. Over-rejection

**Observed, existing code.** Stdlib: nothing. Examples: nothing (`maybe_uninit_local.drift` fails on main too, before the borrow checker). Corpus: 35 conflicts in 11 of 1159 programs, all of them the edited ones; with 095's edits, 0. The 274 cases that expect an
error still give it. The 47 cases of several files pass. (Nine cases timed out at first while other work shared the 2 CPUs, and passed when run alone.) One case, `operand_through_reference_destroyed_once`, cannot be checked by `corpus.py` on either tree.

| Newly rejected | Spec as it stands | Proposed wording | Judgement |
|---|---|---|---|
| The 11 e2e programs: `sess` or `st` used while a token or guard with a `&mut` to it lives | 1.3: "`&mut` forbids any other use while borrowed". That the *value* borrows is not said | required | right |
| `val g = Guard(..); .. last use ..; b = ..` with a destructor that reads | not settled | required (4A) | right |
| The same with an empty `destroy` body | not settled | as "can read" is understood: by type | conservative, acceptable |
| `if c { finish(move g); } b = ..` | not settled | unclear: "to its destruction or move" | conservative; on one path `g` still lives. The wording should say it |
| `val r = b.first(); b = ..;` with `r` *never used* | not settled; 4.9 says "scoped to braces" | **against it**: "to the last use" | consistent with `val r = &b.s;`, which main rejects. The wording must say it |
| `var it = wrapit(xs); xs[1] = 5; it.next()` with an own function that returns `xs.iter()` | neither requires it | 02E's 8.3 sentence requires it | conservative: the compiler cannot know what the iterator runs over |
| `val e = m.entry_mut(1); m.insert(..)` with `e` never used | 1.3 if `e` borrows | see "never used" | consistent |
| `xs = ..` under a live range or in a `for` loop | 1.3; 8.3 speaks of structure only | required | right |

No rejection was found that is simply wrong.

## 4. The specification

**Does the current text already require 095's behaviour? The principle yes, the rule no.**

- **Confirmed, what it says.** 1.3: a borrow "temporarily restricts what the owner can do", until "the borrow ends". 4.2 (table): one "cannot move out of an owner while it is borrowed". 12.1.1: moving the owner "invalidates outstanding slices, just like any other
  borrow". 5.14.1 calls "any type whose validity depends on an owner's lifetime" borrowed. 12.2.1 calls `get` "borrowed element access".
- **Inferred:** a program that reads through a returned reference after its owner changed is against 1.3, so the defect is a LANGUAGE_BUG and its rejection needs no new rule.
- **Confirmed, what it does not say:** which argument a result borrows; that a struct or an `Optional` with a reference borrows; when a borrow ends; whether a destructor counts; what is allowed under a kept iterator. 3.6 and 3.7 say how a call borrows, not for how long.
- **Conflict (Confirmed):** 4.9 says "Borrow lifetimes are scoped to braces". The compiler, before and after 095, ends a borrow at the last use. 095 and the proposed text both contradict that sentence; it must change in the same approval.

**Is 02E's wording correct for 095 as built? No:**

1. The number 3.8 is taken ("Unqualified names inside method bodies"), and a 3.8.1 already stands under 3.7. The next free number is 3.10.
2. "If the reference was reached through a `&mut` or a raw pointer .., the argument itself is borrowed too": not implemented by 095 (2C).
3. The 8.3 sentence ("changing the container while the iterator is used later is a compile-time error"): describes 3A, not 095.
4. "The borrow is exclusive if the value holds a `&mut`": too wide. A `Guard(r = &c.., out = &mut out)` borrows `c` shared; 095 lets `c` be read (Observed), and that is right.
5. "To the last use": the never-used binding, and the value moved on one path only.
6. Nothing about a callee that is not known at the call.
7. "A value that holds references .. borrows what they borrow" also promises stores through a call and references hidden in an interface value, which 095 does not cover.

**Proposed** corrected wording, for the owner's approval. It fits 095 *after* corrections 1 to 4; sentences in [brackets] depend on a decision.

> ### 3.10. What a reference borrows, and for how long
>
> **The result of a call** borrows from an argument if it may hold a reference that the called function took from that argument: into the argument, into what it points at, or copied out of it. If it may come from several arguments, it borrows from all of
> them. An argument that cannot reach the result is not borrowed once the call has returned. The bodies of the called functions decide. Where the function is not known (a parameter of function or callback type, an interface method), the result borrows from every argument
> that any function possible there could return a reference from. [2A: If the reference was reached through a `&mut` or a raw pointer inside the argument, the argument itself is borrowed too.]
>
> **A value that holds references** (a struct, a variant, an array, a closure, an iterator) borrows what they borrow. Each place is borrowed exclusively if the value may hold a `&mut` to it, otherwise shared.
>
> **The borrow lasts** to the last use of the value or of anything taken from it. A value whose type has a destructor that can read the reference borrows until it is destroyed, or moved away on every path. A binding that is never used borrows to the end of its scope,
> unless its name starts with `_`.

> 4.9, last sentence, instead of "Borrow lifetimes are scoped to braces; ..": A borrow ends with its last use (§3.10); then moving is allowed again.

> [3C] 8.3, added to *Iterator invalidation*: The same holds for an iterator or range of a standard container that is kept in a variable: calling the container's own methods and writing its elements is left to this check. Moving or replacing the container, passing it on as `&mut`, or
> changing a value that contains it is a compile-time error while the iterator is used later. So is using an item after such a change, and keeping a `&mut` into the container while the iterator hands out items. Any other iterator borrows like other values (§3.10).
>
> [3A instead] 02E's sentence, unchanged.

**Open, for the owner:** whether the rule for unused and `_` names belongs in the specification; whether the forms of question 6 are named there as a limit of the implementation, or only in `doc/history.md`.

## 5. The edited e2e programs

There are 12 edited files but **11 programs**; the twelfth file is the generator `_gen.py`. 095 also changes valid programs in three existing Python tests, which the brief does not list: `test_scope_guard_borrows_stack.py` (3 programs),
`test_store_declaration_order.py` (2), `test_operand_through_reference_not_copied.py` (1). `AGENTS.md` asks for the owner's agreement to those as well.

**Observed:** with the 095 compiler all 11 old programs are rejected, and all 11 new ones compile, run and pass.

| Program | Edit required by the rule? | Original purpose kept? |
|---|---|---|
| `om_local_assign_token`, `om_return_value_token`, `om_struct_ctor_token` | yes: `sess` read while the token holds `&mut sess` | yes: the same counter, read through the token |
| `om_match_bind_token` | yes | yes. `sess_fb` is no longer read while `returned` lives, but the counter only grows and is checked right after |
| `result_ok_mixed_payload_arms_drop_ordering`, `result_ok_move_conn_source_drop_regression`, `result_ok_noncopy_binder_drop_ordering` | yes: `alive` / `drops` read while `conn` is used later | yes: the same flag, read through `conn` |
| `scope_guard_nested_push` | yes: `st.pop()` under a live guard | yes (guard on a drained stack), but through the registry, see below |
| `std_log_context_scoped`, `std_log_context_nested_scopes` | yes: `st.depth()` / `st.peek()` / `st.push()` under a live guard | yes: the same log records, through the guard |
| `std_runtime_scoped_stack_basic` | yes | mostly. `ScopedStack.peek`, `peek_mut` and `depth` on a filled stack are now reached only through the guard, which calls them (`runtime.drift:208-227`) |

- **Concern.** `_drained`, `_popped_directly` and one Python test now keep a guard of a stack in the thread registry and reach the same stack a second time with `rt.get_mut`. That works only because registry references are untracked. The tests make this hole look like a
  supported pattern and would fail if it were ever closed. They are acceptable as a test of "the guard survives a drained stack"; the comment should say that it relies on the registry being untracked.
- **Generator.** `_gen.py` is the right place: the four `om_*` programs are its output. **Observed:** `_gen.py --check` passes on the 095 tree ("82 fixtures up to date") and on main. The new generator against the old fixtures reports exactly those four as changed.
- With 2A, the nine `condvar_*` programs must change too: `while not *g.get_mut() { cv.wait(g) .. }`.

## 6. What 095 leaves out

| Left out | Sound to defer? | Where |
|---|---|---|
| A reference that a callee stores through an argument, or that is stored through a local reference | Safe code still reads freed memory (Observed, 7 forms), but main does too, and 095 neither widens it nor depends on it. Yes, as the **next** Job | 095 already files it: `work/finding-stored-borrow-not-held` |
| A reference held only in an interface value | the same (Observed, 1 form) | **Proposed:** one Job with the next row, "a borrow hidden by the type of a value". No folder exists |
| A reference held in a value of a type variable | the same (Observed, 1 form) | the same Job |

- **Feasible (Observed).** The prototype rejects 6 of the 7 store forms (not the store inside an immediate lambda), the interface value and the generic body. It does so because it lets a binding hold loans unless its type is known to hold *no* reference; 095 asks for
  `contains_ref(..) is YES` (diff:199), so `UNKNOWN` holds nothing.
- **Order.** Stores first: they occur in ordinary code (`refs.push(b.text())`). Hidden types second: in generic code "unknown" may reject more, and that was not measured for 095.
- **Not sound to leave unnamed.** 095's list omits decision 2, callable parameters, a `&mut` under an iterator, and the registry. Of these only the registry can stay open for good: its storage has no owner in any signature (`PLAN.md`).
- **Refactor trigger.** `PLAN.md` step 6 expects "Consolidate borrow-checker walkers" to fire. 095 keeps `_arm_binder_escapes` and `_expr_passes_binder_to_call` and does not say why. **Open:** whether they are still needed; not examined here.

## Repro source

Each body goes into `fn name() nothrow -> Int { .. }` of one program, run with `repros/run_probes.py`. Shared declarations:

```drift
struct B { pub a: Array<Int>, pub n: Int }
struct View { pub r: &Int }
struct W { pub m: &mut Array<Int> }
implement B { pub fn first(self: &B) nothrow -> &Int { return &self.a[0]; } pub fn view(self: &B) nothrow -> View { return View(r = &self.a[0]); } }
implement W {
	pub fn cur(self: &W) nothrow -> &Int { return &self.m[0]; }
	pub fn opt_mut(self: &mut W) nothrow -> Optional<&mut Int> { return Optional::Some(&mut self.m[0]); }
	pub fn reset(self: &mut W) nothrow -> Int { *self.m = [1]; return 0; }
}
interface Num { fn num(self: &Self) nothrow -> Int; }
implement Num for View { pub fn num(self: &View) nothrow -> Int { return *self.r; } }
fn mk(n: Int) nothrow -> B { return B(a = [n, 2, 3], n = n); }
fn same(x: &Int) nothrow -> &Int { return x; }
fn vw(b: &B) nothrow -> View { return b.view(); }
fn un(v: &View) nothrow -> Int { return *v.r; }
fn eatsg(g: rt.ScopeGuard<Array<Int>>) nothrow -> Int { return 0; }
fn eatmg(g: conc.MutexGuard<Array<Int>>) nothrow -> Int { return 0; }
fn keep(slot: &mut Optional<&Int>, p: &Int) nothrow -> Int { *slot = Optional::Some(p); return 0; }
```

```drift
// B1: rejected on main, accepted by 095. Freed.
var xs: Array<Int> = [42, 2, 3]; var w = W(m = &mut xs); match w.opt_mut() { Some(q) => { val z = w.reset(); return *q; }, None => { return 99; } }
// B1: rejected on main, accepted by 095. Signal 11. Public stdlib calls only.
var st = rt.scoped_stack<type Array<Int>>(); var g = st.push([42, 2]); val a = g.peek_mut(); val g2 = g.push([1]); return match a { Some(q) => { q[0] }, None => { 98 } };
// B2: accepted by both. Freed. Called as use1(same).
fn use1(f: Fn(&Int) nothrow -> &Int) nothrow -> Int { var a: Array<Int> = [42, 2]; val r = f(a[0]); a = [1]; return *r; }
// B3: accepted by both. Freed. First an iterator kept by hand, then a for loop.
var xs: Array<Array<Int>> = []; xs.push([42, 2]); xs.push([7, 2]); var it = iter.Iterable::iter(&xs); val q = &mut xs[0]; match it.next() { Some(a) => { val e = &a[0]; *q = [1]; return *e; }, None => { return 98; } }
var xs: Array<Array<Int>> = []; xs.push([42, 2]); xs.push([7, 2]); var ys: Array<Array<Int>> = []; ys.push([5]); var q = &mut ys[0]; var s = 0; var i = 0; for x in &xs { val e = &x[0]; *q = [1]; s = *e; i = i + 1; if i < 2 { q = &mut xs[i]; } } return s;
// Decision 2, nested guard: accepted by both. Freed.
var st = rt.scoped_stack<type Array<Int>>(); var g1 = st.push([7, 2]); var g2 = g1.push([42, 2]); match g2.peek() { Some(a) => { val e = &a[0]; val z = eatsg(move g1); return *e; }, None => { return 98; } }
// Decision 2, mutex: accepted by both. Freed.
val mx = conc.mutex([42, 2]); var g = mx.lock(); val r = g.get_mut(); val e = &r[0]; val z = eatmg(move g); if true { var h = mx.lock(); val w = h.get_mut(); *w = [1]; } return *e;
// Question 6: accepted by both. Freed. A store, an interface value, a generic body (called as gen(mk(42), vw, un)).
var xs: Array<Int> = [42, 2, 3]; var s: Optional<&Int> = Optional::None(); val z = keep(s, xs[0]); xs = [1]; return match s { Some(p) => { *p }, None => { 99 } };
var b = mk(42); val v: Num = b.view(); b = mk(1); return v.num();
fn gen<T>(var b: B, f: Fn(&B) nothrow -> T, u: Fn(&T) nothrow -> Int) nothrow -> Int { val t = f(b); b = mk(1); return u(t); }
```

Commands for the owner, not run here: `run-all-tests.sh`, and `just` with the memcheck and sanitizer variants of the `om_*` programs (justfile lines 263-292), on the corrected candidate.
