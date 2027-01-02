# Drift development history

Releases 0.40.0 and earlier are recorded in this file at tag `v0.40.0` (`git show v0.40.0:doc/history.md`).

## 2026-12-27 (0.41.0: a deploy never replaces or deletes an existing destination; ABI 23)

### A program that made the borrow checker loop forever now compiles

**LANGUAGE_BUG (compiler hang).**  0.40.0 never finished compiling some
functions with a reference used in a loop: one CPU at 100%, constant memory, no
output.  The simplest is a loop with `if c { .. } else { .. uses r .. }`, where
`r` is used again after the loop.  0.38.0 and 0.39.0 had the same defect in fewer
programs, for example two such `if`/`else` in one loop, with no use of `r` after it.

To say why a loan is still active ("borrow considered live here because of use
at ..."), the borrow checker kept a later use of each live reference for every
block.  A block copied the use found by its first successor and copied it again
when that changed.  Around a loop the first successors can form a cycle, and
different uses followed each other round it without end.

The use is now looked up only when the note is printed, by one search from the
statement in error that enters each block at most once.  Which programs are
accepted does not change.  The note is more exact: it no longer names a use that
is already over, a use after the reference was bound to another place, or a
use that the statement cannot reach, and it appears in some errors that had none.

Every fixed-point loop of the borrow checker now has a bound.  An analysis that
exceeds it is reported as `internal compiler error: the borrow checker's
analysis '...' did not converge in function '...'` instead of running forever.

**Migration.**  None.

Tests: `lang/tests/driver/test_borrow_witness_fixed_point.py` and
`lang/tests/borrow_checker/test_use_witnesses.py`.

### Integer division and remainder stop on invalid operands

Integer `/`, `%`, `/=` and `%=` previously had undefined behavior for a zero
divisor and for the signed minimum value with divisor `-1`. In every build,
these cases now abort with the operation and source location on stderr.
A literal zero divisor is a compile-time error. The operations stay `nothrow`.
`Uint` and `Uint64` now support both compound forms.

**Migration.** For recoverable errors, import `std.num` and use `checked_div`
or `checked_rem` on `Int`, `Uint` or `Uint64`. These `nothrow` functions return
`None` for either invalid case and `Some(result)` otherwise.

### A deploy never replaces or deletes an existing destination

**Tooling defect (data loss).**  `just deploy --dest DIR` published flat by
renaming an existing `DIR` to a backup, renaming the new toolchain into
place and then deleting the backup, without looking at what `DIR` held.
Given a parent directory (`--dest ~/opt/drift`, as the justfile example
showed) it deleted everything under it, including the certified snapshots
and the staged trees.

Now `--dest` must not exist or must be an empty directory; anything else
(a previous toolchain, a directory holding other trees, a file, a symlink)
is refused before the build starts, and again before the publishing rename,
with nothing moved or deleted.  Publishing is one rename onto the new or
empty directory; the backup, rollback and deletion are gone.  Replacing an
old toolchain is an explicit step: remove or rename it, then deploy.  The
build orchestrator is unaffected (it deploys into a fresh, empty run
directory).  The justfile examples now name the toolchain directory itself
(`~/opt/drift/staged/toolchain/drift-<version>+abi<N>`).

Migration: a script that redeployed over an existing `--dest` now gets
`refusing --dest ...`; remove the old directory first.

Tests: `tools/deploy/test_publish_dest_guard.py` (the parent holding
`certified/` and `staged/`, a previous toolchain, a file, a symlink, all
left untouched; missing and empty destinations accepted; `deploy.main`
refuses before any build step).  In `tools/deploy/test_publish.py`
(owner-approved) the replace-via-rename and rollback tests became
`test_publish_flat_refuses_existing_deploy` and
`test_publish_flat_into_empty_dest`.

### flocker pools are host-wide, whatever `TMPDIR` is

**Tooling defect.**  `flocker` kept its pools under `${TMPDIR:-/tmp}/flocker`.  The
toolchain's test runner (`lib/tools/drift_test_run.py`) wraps every parallel job in
`flocker --key drift-jobs -j N` so that all gates on a host share one cap.  Callers
with different `TMPDIR`s (each project pointing it at its own scratch area) got a
private pool each, and the host-wide cap silently stopped applying across them.

Now the default is `/tmp/keepers/flocker` for every caller (`flocker` 0.3.0): `/tmp/keepers/`
is the host's place for coordination state that a `/tmp` age cleaner must not touch
(flocker's lock files are empty and old by design).  `FLOCKER_DIR`
still overrides it, and every caller that must share a pool needs the same value.
The pool files are created with the caller's umask, so callers of one pool should
run as one user.

Migration: a setup that exported `FLOCKER_DIR` to a shared directory to work around
this should drop the export, so that every caller uses the same default.  One that relied on a per-`TMPDIR` pool must now set
`FLOCKER_DIR` itself.

Tests: `tools/test_flocker_default_dir.py` (the default ignores `TMPDIR`; a `-j 1`
slot held by a caller with one `TMPDIR` blocks a caller with another).

### A test session deletes its temp root after a clean run

**Test tooling.**  Every pytest run and every run of the standalone e2e
runners (`runner.py`, `pkg_consumer_runner.py`, `pex_e2e_runner.py`,
`pkgb_runner.py`) creates `build/tmp/session-<pid>-<stamp>`, and nothing
deleted it: 457 of them held 167 GiB on one host.

Now a session whose tests all passed deletes the root it created when the
process exits.  A session with a failure, an error or an interruption
(Ctrl-C, SIGTERM or SIGHUP, a crash) keeps it and prints
`[drift-tmp] session temp root kept: <path>` to stderr last; only SIGKILL
and a crash of the interpreter itself leave no message.  A pytest run that
exits non-zero for any reason, "no tests collected" included, keeps it.
`DRIFT_KEEP_TMP=1` keeps it after a clean run.  Under xdist the
controller's final exit status decides; a runner decides from its failed
cases, also where it exits 0 without `--blocking`.

A session that creates its root first deletes the `session-<pid>-<stamp>`
directories in the same `build/tmp` that are older than 7 days, counted
from the later of the start time in the name and the directory's mtime,
unless a process with that pid exists.  This applies to every leftover,
including roots kept with `DRIFT_KEEP_TMP=1` and those from before this
change: copy out anything worth keeping longer.

A session's root is always a newly made directory: if the name is taken,
the next free stamp is used, so a run never deletes a directory it did not
create.

A root given through `DRIFT_TMP_ROOT` belongs to the caller and is never
deleted.  After a clean pytest run only that run's own
`pytest/pytest-of-<user>/pytest-<n>` tree inside it is, and old sessions
are not looked at.

One implementation, `TmpSession` in `lang/test_support/drift_tmp.py`; none
of that code ships in the deployed toolchain.  Tests:
`lang/test_support/tests/test_tmp_session_cleanup.py`.

### `require` names traits only; `Arc.as_interface` validates "T implements I" itself

**LANGUAGE_BUG: `require T is I` accepted an interface.**  The specification lets a clause
name a trait and calls `T is Interface` invalid (§5.5, §5.6, §6.7).  The compiler proved such a
clause from `implement I for T`, and the bound then did nothing: `x.speak()` or widening `x` to
`&I` in the body failed later, at the use.

- `require X is I` with an interface is rejected at the clause (`E-REQUIRE-NOT-A-TRAIT`), once,
  whether or not the declaration is used: function, method, struct, trait and `implement`
  header, inside `and` / `or` / `not`, through a type alias (generic ones included), and for an
  interface from another module or package.  "`require T is Speaker`: 'Speaker' is an interface. `require` takes
  traits; dynamic dispatch goes through `&Speaker` / `Arc<Speaker>` values (§6.7)".
- A type parameter on the right of `is` (`fn f<T, I>(x: T) require T is I`) is rejected the same
  way.  It stands for a type, never for a trait, and only an interface argument ever satisfied it.
- A trait guard `if T is I` over an interface or a type parameter is rejected with the same code
  (§5.7: a guard names traits).
- The solver no longer proves interfaces: `TraitWorld.interfaces`,
  `interface_impls_by_iface_target`, the linker and package-import code that filled them, and
  the substitution of type parameters into the trait side of a clause are deleted.  The rule
  that `core.CallbackN<..>` satisfies `core.FnN<..>` stays: there the bound is a trait and only
  the subject is an interface value (`fn f<F>(cb: F) require F is core.Fn1<Int, Int>`).
- `Arc<T>.as_interface<type I>()` has no `require` clause (§6.16.1 item 2, reworded).  The type
  checker validates at each call that `T` implements `I`, from the implements relation that
  interface coercions already use, and records the intrinsic call only then.  Otherwise:
  "'Cat' does not implement interface 'Speaker' (required by `as_interface<type Speaker>()`)",
  code `E_REQUIREMENT_NOT_SATISFIED` as before.  A target that is not an interface
  is `E_AS_INTERFACE_TARGET`.  Accepted calls behave as before.
- In a generic function the call is validated for each instantiation, so
  `fn face<T, I>(a: &Arc<T>) nothrow -> Arc<I> { return a.as_interface<type I>(); }` needs no bound.
- Three `as_interface` calls changed verdict.  Two crashed the compiler and are now rejected:
  `as_interface<type Sink<String>>()` on a type that implements only `Sink<Int>`, and a view taken
  of an `Arc<Speaker>` that is already a view, when `implement Listener for Speaker` exists (it has
  no concrete payload type).  A target given by context
  (`val s: Arc<Speaker> = a.as_interface();`) was refused and now works.
- Fixed with it, both in a method's own `require` clause.  Its trait was not resolved through an
  import alias (`import iface as i; ... fn m<U>(..) require U is i.Show` was refuted at every call).
  And on a generic receiver the method's type parameter was proved as the receiver's type argument:
  with `implement<T> Box<T> { fn m<U>(self: &Box<T>, x: &U) .. require U is Show }`,
  `Box<Dog>.m(cat)` was accepted because `Dog` is `Show`, and `Box<Cat>.m(dog)` was refused.
- Pinned by `lang/tests/driver/test_require_interface_impl.py` (every position, guards, rejected
  and accepted `as_interface` calls, method clauses on generic receivers, compile-and-run,
  interfaces from a package) and `lang/tests/traits/test_names_interface.py` (aliases).
  `lang/tests/driver/test_method_type_param_require.py` pinned the type-parameter form as
  accepted and now pins its rejection.

**Migration.**  "`require T is I` with an interface is now an error; use a trait bound, or take
`&I`."  Per site:
- the body calls the interface's methods on the value: take `&I` (or `Arc<I>`) instead of a
  generic `T`, or declare a `trait` with those methods, implement it and bound on that;
- the clause only guarded an `as_interface` call: delete it, the call checks itself;
- `require T is I` with `I` a type parameter: delete it; nothing can satisfy it;
- a call newly refused with `E_REQUIREMENT_NOT_SATISFIED` on a generic receiver passed an argument
  that does not implement the trait the method asks for: implement it, or drop the clause.

The only in-tree clause over an interface was `as_interface`'s own.  Rebuild packages with 0.40.0.
No runtime boundary changed, so `DRIFT_RT_ABI_VERSION` stays 23.

### `move`, `copy` and `share` cannot name a variable

**LANGUAGE_BUG (compiler crash).**  A variable named `move`, `copy` or `share`
could be declared but not used.  In an expression the three are prefix
operators, so `share.len` parsed as `share` applied to the leading-dot expression
`.len`, and the compiler stopped with a Python traceback (`ValueError: Unexpected
postfix child: leading_suffix`, or `NotImplementedError: No HIR lowering for expr
type Placeholder`).

**Change (§9.1).**  Declaring such a variable is an error at the name,
`E_KEYWORD_AS_VARIABLE_NAME`: "`share` is a keyword and cannot name a variable;
choose another name".  It covers function, method and lambda parameters, `val`,
`var` and `const` names, and `for`, match and catch binders.  The declaration is
the only thing reported.  Where no such variable is declared, `share.x` reports
`E_KEYWORD_BEFORE_DOT` instead of crashing.

The three stay valid as module-path segments, member names, and function and
method names.  Two gaps there are closed: `x.move()` and `x.copy()` parse (only
`x.share()` did), and so does a member after `::`, as in
`core.Share::share(&a)`.

Pinned by `lang/tests/parser/test_parser_keyword_variable_names.py` and
`lang/tests/driver/test_keyword_variable_names.py`.

**Migration.**  Rename a variable called `move`, `copy` or `share`.  To call into
a module whose last path segment is one of them, import it with `as`.
`DRIFT_RT_ABI_VERSION` stays 23.

### A fully qualified name resolves like the aliased one, so `implement std.core.Copy for T` takes effect

**LANGUAGE_BUG: `implement std.core.Copy for P {}` was accepted and did nothing.**
The specification writes the opt-in this way (§4.3), with no import needed.  The
program compiled without a diagnostic, but `P` was not `Copy`: a later
`val b = a;` failed with `cannot copy 'a': type 'P' is not Copy`.

**Root cause.**  `std.core` re-exports `Copy` from `std.core.copy`.  The parser
stores the path of a name with three or more segments as its module id, and the
workspace resolver only followed exports and re-exports for the two-segment
aliased form.  The implementation was therefore recorded for a trait
`std.core.Copy` that nothing declares.  Importing `std.core` made no difference
to it; the aliased spelling `core.Copy` always worked.

**Fix.**  `_resolve_type_expr_in_file` (`lang/driftc/parser/__init__.py`) sends
the fully qualified form through the same lookup, for every type and trait
reference it handles: `implement` headers (trait and target), `require` clauses,
signatures, fields and bodies.

**Same defect, other traits and types.**
- `Share` through `std.core`: failed with an internal-sounding "does not exist
  in the trait index" error; now works.
- `Frozen` and `ConstShare` through `std.core`: the header was accepted and
  ignored, bypassing the "compiler-derived, cannot be implemented" rejection;
  now rejected like the aliased spelling.
- `require T is std.core.Copy`: never satisfied; now is.
- `std.core.Arc<T>` and other re-exported types in signatures and fields: did
  not match the type `core.arc(...)` returns; now do.
- A trait re-exported by a user or packaged merge module: same failure and fix.
- `Destructible`, `Diagnostic` and `Throw` are declared in `std.core` itself and
  were not affected.
- `Send` and `Sync` are defined by the specification but absent from the
  standard library; `implement std.core.Send for T {}` was silently accepted and
  is now an error.

**Now rejected.**  A fully qualified type or trait name that names nothing was
accepted silently in many positions.  It now reports `module 'std.core' does not
export trait 'Send'` (or `type`), or `unknown module 'a.b' in type reference
'a.b.C'`.  This includes an item the module declares but does not export, which
§7.2 does not let other modules name.  A module may still name its own items by
full path, and `lang.core` types such as `lang.core.Optional<T>` still resolve.

**Tests.**  `lang/tests/driver/test_qualified_implement_header_resolution.py`.

**Migration.**  Correct or remove a qualified name that is now reported; such an
`implement` never had any effect.  `DRIFTC_VERSION` 0.40.0 → 0.41.0 (language
acceptance changes).  `DRIFT_RT_ABI_VERSION` stays 23: no runtime boundary
changes.

### An ASAN build instruments compiled Drift code, not only the C runtime

**Test-lane hole (security test plan, probe P6).**  A build with
`--sanitize=address` (or the `DRIFT_ASAN=1` alias) passed `-fsanitize=address`
to clang and linked the ASAN runtime archive, but clang instruments a function
of an IR module only when the function carries the `sanitize_address`
attribute, and the compiler emitted none.  Of 1491 functions in a small
program, 0 carried it; the object had no `__asan_report_*` reference.  ASAN
therefore checked the C runtime and libc calls and not one load or store of
compiled Drift code.  A read one element past a heap buffer, done through
`mem.ptr_offset` / `mem.ptr_read`, ran to completion and exited 0 in an ASAN
build.  Memcheck was the only lane that saw such a defect.

**Fix.**  `LlvmModuleBuilder.render` (`lang/codegen/llvm/llvm_codegen.py`) adds
`sanitize_address` to every function the module defines when `address` is
selected: lowered functions, thunks, drop helpers, export wrappers, the entry
wrapper and the weak helpers.  It is the only place that decides it; no emitter
adds the attribute itself.  The selection reaches lowering through
`link_selection.codegen_sanitizers()`, which reads the same normalized channel
as the clang flags and the runtime archive variant, so the three cannot
disagree.  The same program now has 1491 of 1491 functions marked, the object
references `__asan_report_load*` / `__asan_report_store*`, and the read past the
buffer is reported as `heap-buffer-overflow ... READ of size 8`.

- No emitted function is excluded.  The compiler emits no naked, trampoline or
  context-switch code; that lives in the runtime (`drift_context.S`,
  `thread_runtime.c`).  The build-info constant keeps its
  `no_sanitize_address`: that is a global attribute and part of the
  `.drift_build_info` section contract.
- `undefined` adds nothing to compiled Drift code.  UBSAN checks are emitted by
  clang's C front end; LLVM IR has no function attribute or pass for them
  (`clang -fsanitize=undefined` over the emitted IR produces an object with no
  `__ubsan_*` reference).  `--sanitize=undefined` keeps checking the C runtime.
- No ASAN fiber annotation was added.  VirtualThread programs were measured
  with instrumented code and showed no false report (see below); each
  VirtualThread stack is a fresh mapping, released with `munmap`, and ASAN
  clears the shadow of a mapping when it is unmapped and when it is mapped.
- No runtime-exported signature or layout changed.  `DRIFT_RT_ABI_VERSION`
  stays 23.

**Measured.**  A 16-VirtualThread, four-carrier spawn / yield / join program and
a recursive variant with stack-resident structs and 200 short-lived
VirtualThreads ran clean in 360 ASAN runs: optimized and `DRIFT_DEBUG=1`
builds, `detect_stack_use_after_return` on and off, default options otherwise
(leak detection on).  The 27 existing driver tests that build with
`--sanitize=address,undefined` and run the binary (14 files) pass with
instrumented code, as do `test_channel_close_race.py`,
`test_vt_drop_started_running_uaf.py` and
`test_std_json_deep_input_fiber_no_signal.py` under `DRIFT_ASAN=1`.  No genuine
memory error was exposed by these.  The full ASAN corpus has not been run with
instrumented code.

**Visible change.**  An ASAN build now reports memory errors in compiled Drift
code and exits non-zero where it used to exit 0.  The binary is larger (3.36 MB
to 3.81 MB for the VirtualThread program) and the build slightly slower (27 s
to 30 s, one measurement).  Builds without a sanitizer are unchanged: no
function carries a sanitizer attribute.

**Migration.**  None for source.  A project that runs its tests under
`--sanitize=address` or `DRIFT_ASAN=1` may see new ASAN reports; each is a
memory error in compiled code (through `unsafe` code or a compiler defect) that
the lane could not see before.  Do not silence one with a suppression or by
turning a detector off; report it.

Pinned by `lang/tests/driver/test_asan_instruments_emitted_code.py`: every
function marked and the object referencing the ASAN load and store checks; the
read past the buffer reported while the in-bounds read stays clean; no
attribute without a selection or with `--sanitize=none`; the `DRIFT_ASAN=1`
alias instrumenting like the flag; attribute placement on every define-line
shape; the VirtualThread program clean over ten runs.

### No failure in nothrow code is silent

An error that cannot propagate ends the process.  Until now `drift_error_raise`,
the runtime function it ends in, discarded the error and called `abort()`: exit
134 and an empty stderr.  The error is now printed first:

```
nothrow function pick failed at main@main.drift:4
fatal error: std.err:IndexError {"container_id":"std.containers:Array","index":7}
  <stacktrace unavailable in normal build; rebuild with DRIFT_DEBUG=1 for backtraces>
```

The `fatal error` line is the event name and the params JSON.  A `context` line
follows when the function has `^`-captured locals.  A debug build prints the
symbolized stack, as a failed `assert` does.  The first line, the source location,
is printed for an element read (`xs[i]`).  A borrow (`&xs[i]`), an indexed store
(`xs[i] = v`) and the standard library's raw buffers are checked inside the
runtime, which is not told the location; they print the other lines.  Which
failures are fatal did not change, and neither did the signal they end with.

Other fatal paths that ended without a message now name what failed:
- a virtual thread stack that cannot be allocated (for example an oversized
  `ExecutorPolicyBuilder.stack_bytes`), and the main virtual thread itself;
- out of memory while allocating a `String`, a C string or byte copy, or an error
  object;
- a failed write to stdout in `lang.thread.console_write` / `console_writeln`;
- an internal zlib failure or a failed allocation in `std.codec` gzip;
- a `String` refcount underflow and a failed number-to-string conversion.

### Size overflow is reported

- `std.text.repeat(s, n)` computed `s.byte_length() * n` unchecked; a product over
  `Int` gave a buffer of the wrong size and a silent abort.  It now aborts with
  `text.repeat: result size overflows Int`.  Still `nothrow`, same signature, and
  ordinary results are unchanged.
- `std.containers.hash_map_with_capacity` and `hash_set_with_capacity` (the shared
  `HashMap` capacity computation): a huge capacity wrapped, which either reserved
  nothing or never returned.  It now aborts with
  `HashMap: requested capacity overflows Int`.

Pinned by `lang/tests/driver/test_nothrow_failures_loud.py`.

**Migration.**  None for code that does not fail.  A test or supervisor that matched
on an empty stderr after exit 134 sees the diagnostic instead.  A
`hash_map_with_capacity` call that passed a number above a twentieth of the largest
`Int` (461168601842738790 on 64 bits) as "no limit" must pass a real estimate.  No
runtime signature or layout changed, so `DRIFT_RT_ABI_VERSION` stays 23.

### The emitted IR no longer depends on Python's string-hash seed

**LANGUAGE_BUG (toolchain determinism).**  Compiling the same sources twice gave
different LLVM IR, and so different binaries: the order of phi operands and the SSA
name suffixes changed from build to build (about 10,000 diff lines for a
125,000-line program).  Program behaviour was not affected, but a build could not
be identified by its hash.  Reported by PushCoin on 0.38.0.

**Cause.**  Python randomizes string hashes per process, and SSA construction
(`stage4/ssa.py`) iterated sets of block names: definition sites, dominance
frontiers, successors and dominator-tree children.  The order in which it walked
the dominator tree decided the suffixes and the order of the phi operands.

**Fix.**  SSA construction keeps those collections in block order.  The other
places where a set's order could reach an output now use a stable order too: the
definition order of synthesized wrappers and the function table in package-consumer
builds, module numbering for packages without impl metadata, source files with
identical content, the export tables, and which conflicting borrow, import cycle,
alias cycle or unmet struct requirement a diagnostic reports first.  The compiler
does not set or require `PYTHONHASHSEED`.

**What still differs between two builds.**  The build-info document carries a UTC
time stamp, in the `.drift_build_info` section and in the string behind
`std.meta.build_info()`.  To compare two IR files, drop those lines.

**Visible change.**  When a use conflicts with several active borrows, the
diagnostic now always names the one created first in the source; before, it could
name a different one in each run.

Pinned by `lang/tests/driver/test_ir_deterministic_across_hash_seeds.py`, which
compiles two programs under two hash seeds and compares the IR.  No runtime
boundary or package format changed, so `DRIFT_RT_ABI_VERSION` stays 23.

### The value of an `unsafe` block or a `catch` arm is part of the block

**LANGUAGE_BUG (use after free in an accepted program; valid programs rejected).**  The last expression of
`unsafe { ...; value }` was evaluated after the block's locals had been dropped, and so was the value of a `catch` arm in
`try expr catch { ...; value }`:

- `unsafe { val g = mk("t"); g.text.byte_length() }` aborted on a freed string or read zeroed memory; a call in the value
  got a destroyed argument.
- `unsafe { val a = mk("a"); a }` was rejected with `unknown name 'a'` (§8.5 makes the arm's block produce the value).  If an
  outer `a` existed, the value had the type of the outer one: a false type error, or a wrong copy.
- `unsafe { h }` and `catch { h }` with a shareable non-Copy struct stopped the compiler with an internal error, as did
  `unsafe { core.drop_value(move r) };`.
- `xs.push(unsafe { s })` with a `String` named `s` freed the string twice.

**Fix.**  The value is resolved, typed and computed in the scope of the block, stored as an owned value, and only then are
the locals dropped, as in a match arm.  Name resolution (`stage1/ast_to_hir.py`, `_lower_value_block`), the second type pass
(`checker/__init__.py`, `_infer_block_result`), the implicit `const_share` rewrite (`type_checker.py`) and the lowering
(`stage2/hir_to_mir.py`, `_lower_value_block`) each had the block and its value apart.

**Newly rejected.**  A value that borrows from a local of the block: `unsafe { val a = mk("a"); &a }`, or `&a.text`,
`Optional::Some(&a)`, `xs.get(0)` of a local array, `&mk("a")`, and the same in a `catch` arm.  The borrow checker's rule
for these is `the value of this block borrows 'a', which is dropped at the end of the block` (`E_BORROW_OUTLIVES_BLOCK`).
The origin analysis of the section "A value that holds a reference cannot be returned or stored past its referent" runs
before the borrow checker and has a block rule of its own, so the message a user gets for these programs is that rule's:
`the value of this block holds a reference to 'a', which does not outlive the block (MVP escape rule)`.  That rule also
follows a reference that a call returns: `unsafe { val a = mk("a"); same(a) }` is rejected with the same message.

**Temporaries.**  A temporary created by the value still lives until the end of the surrounding scope, as without the block:
in `val p = unsafe { mk_cstr().get() };` the pointer stays valid as long as `p` is in scope.  Only a temporary that itself
holds a reference, possibly to a local of the block, now ends with the block, unless the value can hold a reference or a raw
pointer.  A temporary of a `catch` arm that outlives the arm is not released (a leak, not new, and shared with ternary
branches).

**Migration.**  Yield the value itself instead of a reference to a block's local.  Lowering and checking only: `DRIFT_RT_ABI_VERSION` stays 23.

Pinned by `lang/tests/driver/test_block_value_ownership.py` (64 programs run, 14 rejected) and the Valgrind lane over the
same programs, `lang/tests/memcheck/test_block_value_ownership.py`.

### A value moved inside `try` cannot be used where the throw lands

**LANGUAGE_BUG: the borrow checker accepted a use in `catch` of a value moved in the `try` body.**
`try { val n = take(move p); f(true); } catch { return p.s.byte_length(); }`
compiled and aborted with `String tombstone observed`; so did reading an error
that is not Copy in the `catch` of its own `throw e`.  Both are now rejected as
§1.3 and §4.1 of the specification require (`use after move of 'p'`, `cannot
borrow from moved or uninitialized 'p'`), in the statement and the expression
form of `try`.

- Root cause (`lang/driftc/borrow_checker_pass.py`): a `catch` was entered with
  the moves made before the `try`; the edges from the body carried loans only.
  Every point that can throw (a call that can throw, after its operands were
  moved into it; `throw`; `rethrow`) now carries its full state to the handlers
  that the throw can reach.
- A `try` with a catch-all arm stops what its body throws, so its body has no
  edge to the handlers around it.
- The branches of a ternary were checked one after the other, so each saw what
  the other had moved or assigned.  Each is now checked from the state after the
  condition, and their ends are joined; the right operand of `and` / `or` is
  joined with the path that skips it.  This also accepts
  `b ? take(move p) : take(move p)`, which was reported as a use after move, and
  rejects reading `p` after it was refilled on one of the two paths only.

A move after the last call that can throw, or on a path that cannot reach the
handler, leaves the value usable in the `catch`.  Pinned by
`lang/tests/driver/test_use_after_move_across_try_edge.py` and the e2e fixtures
`use_after_move_in_catch_rejected`,
`use_after_move_thrown_error_in_catch_rejected` and
`value_usable_in_catch_when_not_moved`.

**Migration.**  Code that is now rejected read a moved value on the throwing
path.  Move the value after the last call that can throw, lend it (`&T`
parameter), or assign a new value before the use.  `DRIFT_RT_ABI_VERSION` stays
23.

### A temporary made in one branch of an expression only is destroyed

**LANGUAGE_BUG (leak, compiler crash).**  A temporary is destroyed at the end of
the scope it is made in (§3.6).  One made on some paths only never was: in a
ternary branch, the right operand of `and` / `or`, a `catch` arm of a `try`
expression, or a `try` attempt after a call that can throw.
`val n = k ? make().n : 0;` leaked what `make()` returned, and its `destroy` did
not run.  `while i < n and f(make()) { ... }` did not compile at all ("destructible
plan contract failure") if the temporary has a destructor.

**Root cause.**  Whether such a temporary exists is known only at run time, which
takes a drop flag, and `drop_flags` gave none to compiler-made locals.  Now a
compiler-made local gets one when the end of its scope can be reached both with
and without it.  LLVM lowering no longer needs to have seen the store to a local
before a load from it.

**Release note.**  Destructors that were skipped now run, at the end of the
enclosing scope, in reverse order with the other locals.  `DRIFT_RT_ABI_VERSION`
stays 23.

Pinned by the e2e fixtures `branch_only_temporary_destroyed`,
`branch_only_temporary_in_loop_condition` and `branch_only_temporary_matrix` (run by
`lang/tests/driver/test_branch_only_temporary.py`) and by
`lang/tests/stage2/test_drop_flags_branch_only_temporary.py`.

### Lambda bodies are borrow-checked at definition

The compiler now reports borrow errors in a lambda even when no one
instantiates its enclosing generic function. A library build points to
the offending use in the library source. A check with `--test-build-only`
and no output runs the same check for callbacks, immediately invoked
lambdas and stored function pointers, including nested lambdas.

Previously these errors surfaced only when the compiler lowered a
concrete body. Code that now fails must finish using a value before
moving it and end conflicting borrows before writing to it. No standard
library or example needed a change. The runtime ABI remains 23.

### Pin the host flocker with FLOCKER

Drift no longer ships `bin/flocker`. The shared test runner and `just deps-check`
use the [flocker project](https://github.com/drift-foundation/flocker)'s host
installation. The check prints the version. Parallel and serial jobs both
pass `--scope=try --pressure-gate` to isolate jobs for oomd where supported
and delay starts under memory pressure.

Teams with the host copy installed need no separate installation. Export
`FLOCKER=/home/sl/opt/flocker/releases/0.4.0/flocker` in the team environment,
remove any `--flocker` argument and leave `FLOCKER_DIR` unset to share
`/tmp/keepers/flocker`. Update the versioned path deliberately on upgrades.
The Baton gate runs pytest directly under the worker's cgroup limits and
needs no host mount. Container runs of the shared runner still need an
accessible pin. The runtime ABI stays at 23.

### Discarded String results are released

**LANGUAGE_BUG (leak).**  A statement such as `fst();` leaked the heap
string returned by `fst`.  The compiler treated a cheap copy as proof
that the value needed no cleanup.  Statement lowering now releases an
owned `String` result, including a concatenation, an intrinsic result
or the successful payload of a throwing call.  Reading a local or field
as a statement leaves its owner's reference intact.

Struct fields named `len`, `cap`, `capacity` or `gen` were lowered by a
separate path that did not record who owns the value.  They now follow
the same rule as every other field.  This also stops a leak: reading such
a field from a temporary (`make().gen`) never released the temporary.

The e2e cases `discarded_string_call`, `discarded_string_ownership` and
`discarded_string_named_fields` check allocation balance and reuse of the
source values.  Recompile affected programs to pick up the fix.  No
source changes are needed.
The runtime ABI stays at 23.

### Leading-dot arguments (`xs.push(.len)`, `R[.len]`) work

**LANGUAGE_BUG (compiler crash).**  The receiver placeholder of §2.x was parsed
and never lowered: `xs.push(.len)` ended in `NotImplementedError: No HIR lowering
for expr type Placeholder`, `xs.push(.remove(0))` in `ValueError: Unexpected
postfix child: leading_suffix`.

Now `R.method(.a(), .b)` is `R.method(R.a(), R.b)` with `R` evaluated once, also
in nested expressions, lambdas and `match` / `catch` arms of an argument, and
`R[.len]` is `R[R.len]`.  The innermost receiver is meant.  A receiver that is a
variable, field or element is used in place; any other is held in a temporary
that lives as long as the temporary of a call without a leading dot.

- What is an error with the receiver written out is the same error with the dot.
- A leading dot without a receiver is `E_LEADING_DOT_NO_RECEIVER`: outside a
  method call or index, or as a part of an index (`xs[.len - 1]`: §2.x wants the
  leading-dot form to be the whole index).
- `copy .name` in an argument copies that field.  `copy.name`, without the space,
  is still `E_KEYWORD_BEFORE_DOT`.

Pinned by `lang/tests/driver/test_receiver_placeholder.py` and, under valgrind,
`lang/tests/memcheck/test_receiver_placeholder.py`.

**Migration.**  None; no program that uses the form compiled before.
`DRIFT_RT_ABI_VERSION` stays 23: no runtime boundary changed.

### Mutable interface methods borrow the receiver and update it in place

**LANGUAGE_BUG.** A call to an interface method declared with `self: &mut Self`
now takes an exclusive loan, including when a lambda captures the receiver.
Previously, `val r = &c; val k = c.bump(); return peek(r) + k;` compiled even
though `r` kept a shared borrow live across the mutation. Interface calls also
lost writes to small payloads stored inline because they dispatched on a copy.

The checker records the receiver mode separately from the explicit arguments.
Mutable dispatch uses the receiver's address, including for inherited methods
and calls through `&mut Interface`. The runtime ABI stays at 23.

To migrate, finish using shared references before the call. For an owned
temporary, bind it first with `var c = mk();` and then call `c.bump()`.
For a field such as `h.c`, use mutable storage or an `&mut H` reference.
Declaring `var h: &H` only allows rebinding `h`. A shared reference anywhere
in the field or index path prevents mutation, including by built-in array
methods. Methods declared with `&Self` still allow shared reads.

Regression coverage lives in `lang/tests/driver/test_interface_mut_receiver_loan.py`.

### An immediate lambda reads a captured `Bool` or a captured field through its reference

**LANGUAGE_BUG, fixed in 0.40.0; pinned here.**  `val g = (| | nothrow => { return yes ? 0 : 1; })();` with a
captured `Bool` did not build (clang: `'%field_byte2' defined with type 'ptr' but expected 'i8'`), and
`(| | captures(&t) nothrow => { return t.text.byte_length(); })()` stopped the compiler (`AddrOfField base pointer
type mismatch`).  Both have the cause fixed in 0.40.0 under "A borrowed capture of a lambda is a reference to the
value, not a second one".  No compiler change in 0.41.0; no migration.

- Pinned by the e2e case `immediate_lambda_borrowed_condition_and_field`: a captured `Bool` in every condition
  position, also when the body changes it, and field reads through `captures(&t)` and `captures(&mut t)`.

### A generic function's escaping callback is checked in every instance

**Compiler bug (dangling reference).**  A boxed callback that leaves its
function may not capture a reference, or a value that holds one
(`E_ESCAPE_REF_CAPTURE`).  The check ran on functions as written only.  In

```drift
fn keep<T>(x: T) nothrow -> core.Callback0<Int> {
	return core.callback0(| | captures(move x) nothrow => { return 42; });
}
```

the type of `x` is not known there, so `keep<type &Handle>(&h)` compiled and
returned a callback holding a pointer into a dead frame.  Now the check also
runs on the body of every instance, with the same exemptions as in plain code:
a callback that is only called where it was made, or passed to a parameter
that does not keep it, may still capture a reference.  That parameter may
belong to a generic function of a package: whether it keeps the callback is
then proven on the instance that is called.

The error is at the capture inside the generic function, which may be in a
package.  A note for each call that led to the instance follows it:

```
klib.drift:6:95: error: boxed callback captures a reference value and escapes its defining scope; ... [E_ESCAPE_REF_CAPTURE]
main.drift:5:101: note: 'keep' is instantiated here with <Ref<Handle>>
```

Instances are made by a full build (`-o`, `--emit-ir` or `--emit-package`)
only.  A check-only run of `driftc` still reports none of the errors that
depend on a type argument.

Migration: a call rejected now let a callback carry a reference out of the
function that made it, which plain code could not do.  Give the generic
function an owned value (or an `Arc`), or pass the reference when the callback
is called.

Known limit, unchanged: outside the body of an instance, a callback that
captures a reference is still rejected when it is passed to a generic function
of a package, even if that function does not keep it.  This concerns plain
code and callbacks made inside another lambda.

Tests: `lang/tests/driver/test_generic_capture_escape.py`.

### A shift count at or above the type's width yields 0

**LANGUAGE_BUG (undefined behaviour in safe code).**  `x << n` and `x >> n` compiled to a bare LLVM `shl` /
`lshr`, which has no defined result once `n` reaches the bit width of `x`: `1u64 << n` with `n = 70u64` gave
neither 0 nor 64, and the optimiser could assume that it never happens.

Now such a shift yields `0` (spec §3.1.1), also as `<<=` / `>>=`, on both types that shift (`Uint`, whose width
is the target's pointer width, and `Uint64`).  It never aborts or throws.  A count the compiler knows to be in
range (a literal, a named constant, or a cast of one) still compiles to the bare instruction; any other count
adds one compare and one select.

A count written as an integer literal at or above the width is an error, `E-SHIFT-COUNT-RANGE`: `x << 64u64`,
`x >>= 70`.  A variable, a named constant or a cast is not a literal and follows the run-time rule.

An untyped literal count now takes the type of the shifted value, so `x << 3` and `x >>= 3` compile for a
`Uint` or `Uint64` `x`.  Before, both were type errors and the count had to be written `3u` or `3u64`.  The
other bitwise operators still want both operands typed.

The width is that of the target being compiled for.  A build without packages ignored `--target-word-bits` in code
generation and emitted the host's `Int` and `Uint`; `--emit-ir` now follows the option.  Such a build for a 32-bit
target leaves out `std.time` and the stdlib modules that import it, which a 32-bit program cannot use.
A 32-bit module is now valid LLVM IR: `AtomicUint64` operations use 64-bit values at every pointer width, and the
entry wrapper no longer truncates an `Int` that is already 32 bits wide.  The runtime is built for the host only, so
`-o` for another pointer width is an error, `E_LINK_TARGET_WIDTH`.

Migration: code that relied on what an over-wide shift happened to give must say what it wants.  To shift by the
count modulo the width, as x86 does, write `x << (n & 63u64)`.  Replace a literal over-shift with `0`.  The runtime
ABI stays at 23.

Tests: `lang/tests/driver/test_integer_shift_overcount.py`.

### A consuming intrinsic takes a named non-Copy value only as `move a`

**LANGUAGE_BUG: `core.drop_value(a)` and `mem.replace(g, a)` moved a bare name.**  The
specification never moves a bare named non-Copy owner silently (§1.3, §4.1).  Every ordinary
call rejected `f(a)`; the intrinsics accepted it, and inside a boxed lambda with
`captures(move a)` the same call stopped the compiler with `RuntimeError: SSA: load before
store for local 'a'`.

**Newly rejected.**  A bare non-Copy name as the by-value operand of `core.drop_value`,
`mem.replace`, `mem.write`, `mem.ptr_write`, `mem.maybe_write` and `mem.dealloc` (a
`RawBuffer<T>` is not Copy), inside and outside lambdas and at any depth of an expression:
`cannot copy 'a': type 'T' is not Copy (use move a)`.  This includes types with an implicit
share such as `Arc<T>`: these operands were never shared.  A generic body with a bare `x: T`
is checked for each instance, like any by-value argument.

- Root cause: the call checks look at the declared parameter type, which is the type variable
  `T` for an intrinsic, and skip it.  The operand is now checked against the parameter type of
  the call itself (`type_checker.py`).
- **Moving a `share` capture out of a boxed lambda works.**  `captures(share a)` followed by any
  `move a` in the body crashed with the same message.  The value now leaves the environment as
  that of a `move` capture does, and the environment no longer destroys it (`hir_to_mir.py`).

**Migration.**  Write `move a`: `core.drop_value(move a)`, `mem.replace(g, move a)`.
`mem.dealloc` is a consuming intrinsic too: `mem.dealloc(buf)` is rejected for every element
type, `mem.dealloc(move buf)` is the form.  Copy operands and temporaries are unchanged.  In the tree:
`std.containers`, `std.core`, `std.core.arc`, `std.concurrent`, `std.io`, `std.log`, `std.text`
and `examples/maybe_uninit_local.drift`.  `DRIFT_RT_ABI_VERSION` stays 23.

Pinned by `lang/tests/driver/test_consume_intrinsic_bare_operand.py` and the Valgrind lane over
the same program, `lang/tests/memcheck/test_consume_intrinsic_bare_operand.py`.

### A use inside a `for`, a `match` or an assertion of a lambda is captured

**Compiler defect.**  A variable that a lambda used only inside a nested body was
not captured, and the program was rejected:

```drift
(| | nothrow => { for x in xs { ys.push(*x); } })();   // use of uninitialized 'ys'
```

Capture discovery walked the lambda body with a list of the node kinds it knew.
It did not go into the arms of a `match` (the body of a `for` is one), the arms
of a `try` expression, the holes of an f-string, the arguments of a thrown error,
or an assertion.  It also skipped what a field is read from unless that is a
variable: `f(y).n`, `(match .. { .. }).n` and `xs[0].n` captured nothing.  It now
walks every part of the body, so such a use is a capture like any other (spec §22.2),
with the same capture mode and the same move and borrow rules.  In a lambda
without a `captures(...)` list a `catch` binder is no longer taken for a variable
of the enclosing function.

Migration: a use in a nested body now counts when the capture mode is chosen, as
it already did in an `if` or a `while`.  A lambda that moves a variable and also
borrows it in a `match` arm gets `lambda capture mixes move and borrow/write
uses`, and a name missing from `captures(...)` is reported as such (it was
`use of uninitialized`).

Tests: `lang/tests/driver/test_lambda_captures_in_nested_bodies.py` (immediate
and boxed lambdas, compiled and run; use after move, borrow conflicts, unlisted
names).

### Every binding has a slot of its own, whatever it is called

**LANGUAGE_BUG: a catch binder or a local could share the storage of another binding.**
MIR lowering gave two bindings one slot in these cases.  The results were a wrong
value, an internal compiler error (`field place base is not a struct (checker
bug)`), a clang type mismatch or a Python traceback.

- **A later catch arm that reuses a binder name and uses it only inside `throw`.**
  In `try { .. } catch A(e) { .. }  try { .. } catch A(e) { throw B(n = e.n); }` the
  second `e.n` read 0.  Lowering found a binder's slot by looking for a read of the
  name in the arm, and did not look inside `throw`: the error was stored in one slot
  and read from another.  The expression form of the same program was rejected with a
  spanless `use of uninitialized 'e'`: the borrow checker had the same search.
- **A catch binder that its arm never reads, with the name of an owned local.**  The
  search found nothing, and the caught error was stored over the local.
- **A catch binder, or a `val` in a nested block, with the name of an owned
  parameter**, of a function or of a lambda, read or not: it got the parameter's
  slot.
- **An owned parameter that its function never reads**, next to another binding of
  its name.  The type checker then had no read to take the parameter's identity from.
  With a nested `val e` it took the local's (when a package was consumed, as with the
  deployed stdlib): the program compiled and the parameter was never destroyed.  With
  catch binders in a body that declares nothing else, a binder could be given the
  parameter's identity (codegen error `phi with mixed incoming types`).
- **A `val e` directly in the body of a function with a parameter `e`**.  The local
  took the parameter's identity and its slot: the incoming value was never destroyed,
  or was destroyed when the local was initialized, before the function's end.
- **A package function that reads its parameter `e` only in an `assert`** and has a
  catch binder `e`: a program that consumed the package was rejected (`use of
  uninitialized 'e'`), because the binder was given the parameter's identity.
- **A package function that names its parameter only in a capture list**
  (`captures(copy e)` on a lambda that does not read `e`): in a program that consumed
  the package, the parameter got a new identity and the capture kept the old one
  (the compiler stopped with `SSA: load before store for local '__b1'`).  With an
  argument such as `*(&(3 + 4))` in that function, the temporary made for it had
  been given the parameter's identity before the package was written.
- **A capture list inside a catch arm that names the arm's binder, in a function with
  a parameter of that name** (`catch e { (| | captures(move e) ...)() }` under
  `fn g(e: Int)`): the lambda captured the parameter, not the caught error.  A
  lambda that returned `e` gave back the parameter's value; one that moved `e` made
  the parameter unusable after the `try`.
- **A catch binder read in a generic function or in a method of a generic type,
  statement form** (`try { .. } catch A(x) { s = s + x.n; }` in `fn g<T>(..)`): once
  the function was instantiated the compiler rejected it with `use of uninitialized
  'x'`.  The body of an instantiation shared its expressions with the template's
  body, and the check of the instantiation wrote its binder identity into the
  template's read of `x`.  Each instantiation now has a body of its own.
- **A source name spelled like a name the compiler invented**: `__match_binder_1_x`
  next to the first `match` binder `x` of a module, `__match_binder_e` as a
  parameter and a catch binder, `__imm_env_0` next to an immediately called lambda
  with captures, `__env_0` as a lambda parameter next to a capture, and `e__b9` next
  to a shadowing `e` whose binding id is 9.  The grammar accepts all of them.

**Fix.**
- The type checker records a catch binder's identity on the arm in both `try` forms
  (`HTryExprArm.binder_id`, as `HCatchArm.binder_id` already did), and every pass
  that rebuilds an arm keeps it.  Lowering names the slot from it; the search of the
  arm's body is deleted.  The borrow checker uses it for expression-form arms too.
- A parameter's slot belongs to the parameter's own binding.  The driver passes the
  checker's parameter ids to lowering; any other binding with that name gets its own
  slot.
- A parameter's binding id is the one its declaration got in stage 1
  (`HBlock.param_binding_ids`), in every type check, the driver's first one included.
  The checker reserves the declared ids before it allocates any id of its own.  HIR
  without that map (a package payload, a lambda body) no longer takes the id of a
  binding declared inside the body for the parameter's.  Stage 1 records the map
  before it lowers the body, so a local declared directly in the body cannot replace
  a parameter in it.  The checker's fresh ids start above every id the body carries,
  wherever it stands (an `assert` was not looked into), and above every parameter id.
  Without the map, an entry of a capture list counts as a reference to the parameter
  it names, as a read does.  Normalization gives its temporaries ids above every id
  the body carries and above the parameters' ids.
- A capture list names the binding that is in scope where the lambda stands, as a
  read of the name does.  Inside a catch arm that is the arm's binder.  A program
  that used the captured `e` as the shadowed parameter there is now rejected (for
  example `cannot copy 'e': type 'Error' is not Copy`); name the binder differently
  to capture the parameter.
- These invented names now contain a `.`, which no identifier can
  (`lang/driftc/core/internal_names.py`): `__match_binder_.<N>_<source>`,
  `<name>.b<id>`, `__imm_env_.<N>`, `__env_.<N>`.  Only a name in the first form is
  shown by its source spelling in diagnostics; a binding that a program itself calls
  `__match_binder_1_e` is shown as written.
- Borrow-check errors show a `match` arm binder by its source name, as the other
  diagnostics do (`use after move of 'x'`); they printed the invented name.  So does
  the error for a write through a shared capture when a package is emitted
  (`capture 'x' is shared; capture &mut x to mutate`), whose suggestion is text to
  write, the hints of a `share` expression (`copy x`, `move x`), the arity error of a
  call through a function value (`no matching overload for function 'f'`) and the
  auto-borrow error (`cannot auto-borrow 'x' as &mut`).
- Pinned by `lang/tests/driver/test_catch_binder_slot_identity.py` with the e2e
  cases `catch_binder_sibling_throw_use`, `catch_binder_unused_shadows_owned_local`,
  `catch_binder_shadows_owned_param`, `source_names_like_invented_names`,
  `param_unread_owner_keeps_its_slot` and `catch_binder_in_lambda_bodies`, by
  `lang/tests/driver/test_param_declared_binding_ids.py` (also on the path that
  consumes a package), by `lang/tests/stage2/test_creation_site_owner_slots.py` and by
  `lang/tests/borrow_checker/test_try_expr_arm_marks_own_binding.py`.

**Package format: `payload_version` 3.**  A package payload carries HIR, so the new
field and the new `match` binder names change it.  The compiler reads version 3
only.  A package built by an earlier compiler is refused:

`package 'acme.lib', module 'acme.lib' (<path>): unsupported package payload
(payload_kind 'provisional-dmir', payload_version 2); this compiler reads only
payload_kind 'provisional-dmir', payload_version 3: rebuild the package with this
compiler`

This is an ordinary `package` diagnostic with exit code 1; a wrong version used to
stop the compiler with an assertion.  Both writers and the reader take the number
from one constant (`PAYLOAD_VERSION` in
`lang/driftc/packages/provisional_dmir_v0.py`).  Pinned by
`lang/tests/driver/test_package_payload_version.py`.

**Not fixed here.**  A lambda without a capture list that stands in a catch arm and
uses the arm's binder does not compile: `unknown name 'e'`, or an internal error when
an outer binding has the binder's name.  List the capture (`captures(move e)`,
`captures(&e)`), or read the field into a local first.

**Migration.**
- **Rebuild every package with 0.41.0.**
- No source change is needed.  Programs that compiled keep their meaning, except the
  first case above, which now reads the right value, and a parameter shadowed by a
  `val` of its name, which is now destroyed once, at the end of its function.
- In debug info a shadowing local is now called `<name>.b<id>` (it was
  `<name>__b<id>`), and a `match` binder `__match_binder_.<N>_<source>`.
- No runtime boundary changed, so `DRIFT_RT_ABI_VERSION` stays 23.

### The error that a `catch` arm caught is released once, however control leaves the arm

**LANGUAGE_BUG: a caught error was dropped while the arm still used it, or never.**
Lowering released it where the arm fell through and at every `throw` written in the
arm, and nowhere else.

- **A `throw` inside the arm that an inner `try` of the arm catches** released the
  arm's own error although the arm went on.  Afterwards the binder read an empty
  error (`e.n` 0, `e.tag` empty), and `rethrow` sent one on, which crashed where its
  fields were read (SIGSEGV).  Example:
  `catch A(e) { try { throw B(n = 1); } catch B(g) { .. }  use(e.n); }`.
- **One leaked error each time** for: `break` or `continue` out of an arm with a
  binder; a call in the arm that throws to an outer `try` of the same function, in
  both `try` forms; and `rethrow`, `throw e` or `move e` on one of two paths of an
  arm that does not simply fall through on the other.  Which of these leaked depended
  on the binder: `catch A(e)`, `catch e` and `catch _` differed from `catch { .. }`.

**Fix.**  A caught error now has one owner slot, in a scope of the arm's own, in both
`try` forms and for every kind of binder.  Every way out of the arm ends that scope,
as it does for a local: fall-through, `return`, `break`, `continue`, and an error that
leaves the arm.  A throw that is caught inside the arm does not leave it.  If the
program empties the slot on some paths only (`rethrow`, `throw e`, `move e`,
`core.drop_value(move e)`, `(move e);`), a drop flag decides at the end of the arm.
Lowering records such slots in `MirFunc.owner_slots`; `drop_flags` and
`cleanup_authoring` ask that set and not the slot's name, so a binder called `__e` is
treated like any other.  An owner slot that would leak because nothing decides about
it stops the compile with an internal error.  The inline cleanup at the end of an arm
and the separate cleanup at a `throw` are deleted.

On `return` and on propagation the caught error is now released with the arm, before
the locals around it.  No program can see that: releasing an error runs no user code.

Pinned by `lang/tests/driver/test_catch_arm_owner_scope.py` with the e2e cases
`catch_arm_inner_try_keeps_error`, `catch_arm_inner_try_then_rethrow`,
`catch_arm_exits_release_error`, `catch_arm_rethrow_caught_inside`,
`catch_binder_conditional_discard`, `try_expr_arm_throwing_call`,
`try_expr_arm_result_moves_binder` and `try_expr_arm_result_temporary` (all with the
allocation-tracking runtime), by `lang/tests/stage2/test_catch_arm_owner_slots.py`,
and under valgrind by `lang/tests/memcheck/test_catch_arm_error_lifetime.py`.

**Migration.**  None: no source, package or runtime boundary changes.
`DRIFT_RT_ABI_VERSION` stays 23.

### Dereferencing explicit borrow captures in lambdas

A lambda with `captures(&x)` can read `*x`. With `captures(&mut x)`,
`*x = 4`, `*x += 4` and `x += 4` update the enclosing variable.
An immediately invoked inner lambda can also read or update `*x`
when it implicitly borrows that binding. Shared captures remain
read-only. The compiler now carries the borrow mode into each
separate check of a lambda body and uses the reference in the
closure environment when lowering a dereference.

No source migration or runtime ABI change is required.

### An interface cannot be implemented for a generic type

**LANGUAGE_BUG.**  `implement<T> I for X<T>` with an interface `I` was
accepted, but no such implementation can back an interface value.  Once one
existed, any owned value was allowed to convert to `I`, even an unrelated
`Int`, and the compiler then crashed (`NotImplementedError: interface impl
not found for interface value`); a borrowed use (`&X<Int>` for `&I`) was told
that the type "does not implement" the interface.

Now a header with type parameters whose left side is an interface is rejected
at the header with `E_GENERIC_INTERFACE_IMPL`, once per header, before any
function body is checked, whether or not the implementation is used and
whatever the target is (`X<T>`, `T`, `&X<T>`, `X<Int>` with an unused
parameter).  A package with such a header is not emitted; a consumer of a
package published with one by an older compiler gets the same error, naming
the package and module.  Generic trait implementations, generic inherent
blocks and concrete interface implementations (`implement I for X<Int>`) are
unaffected.  The deferral that let the conversions through is gone.  If
codegen ever meets a conversion without an implementation again, it reports
an internal compiler error with the two types and the source position instead
of a traceback.

Two diagnostics of the same programs are corrected:

- Passing `&T` of a type parameter `T` where `&Interface` is expected no
  longer claims that `T` does not implement the interface; it says that a
  reference widens to an interface only from a concrete type.
- An initializer or a returned value that does not fit its declared type is
  reported with both full types: `'Ref<Dog>' does not match declared type
  'Ref<Speaker>'` instead of `'Ref' ... 'Ref'`.

Migration: write one implementation without type parameters for each concrete
type that is used as an interface value (`implement I for X<Int>`,
`implement I for X<String>`), or make `I` a trait if it is only used as a
bound or for method calls.  Republish a package that ships such a header.
No implementation in the stdlib or the examples was affected.

With `Arc.as_interface`: a program with a generic interface header gets the
header error instead of an error at each `as_interface` call; for concrete
implementations the calls are checked as before.  A `require` clause that
names an interface is reported earlier still (`E-REQUIRE-NOT-A-TRAIT`), also
on such a header.

Tests: `lang/tests/driver/test_generic_interface_impl_target.py`.
`test_as_interface_generic_impl_proves_nothing` in
`lang/tests/driver/test_require_interface_impl.py` now expects the header
error.

### Direct tooling uses the caller’s scratch bucket

Downstream teams should set `TMPDIR` to their own TTL bucket, for example
`/tmp/<team>/ttl/4h`, before running Drift tools. Direct sessions now use
`$TMPDIR/drift-session-<pid>-<stamp>`. With `TMPDIR` unset, empty or set
to `/tmp`, they use `/tmp/drift/ttl/1d/session-<pid>-<stamp>`. Clang
intermediates and timing files from `drift build` and `drift deploy`
follow the same rule. Run `tools/drift_janitor.sh` with the same `TMPDIR`
to preview stale sessions.

An explicit `DRIFT_TMP_ROOT` still wins. Repo gates keep using
`build/tmp` and retain failed sessions as before.

### Compiled programs put temporary files in the caller's `TMPDIR`

`std.env.drift_tmp_path(name)` and the `SIGUSR2` liveness dump now use
`$TMPDIR` when it is set and non-empty, whatever its value, else `/tmp`.
Before, both ignored `TMPDIR` and used `/tmp`. `DRIFT_TMP_ROOT` for the
helper, and `DRIFT_LIVENESS_JSON_PATH` and `DRIFT_LIVENESS_DUMP_DIR` for
the dump, still come first.

Look for liveness dumps in `$TMPDIR` if your service sets it. The
directory must exist: the runtime does not create it, and a dump that
cannot be written says so on stderr. The path is on the
`[drift:liveness] json=` line. ABI unchanged.

### An immediate lambda takes its return type from every `return` of its body

**LANGUAGE_BUG.**  A lambda without `-> T` takes its type from its `return`
statements (spec §22.1.1).  When an immediately invoked one ended in a `match`,
an `if` or a block that returns, the compiler stopped with an internal error
(`Void function must not have a return value`):

```drift
(| | nothrow => { match o { Some(d) => { return d; }, None => { return 9; } } })()
```

The checker inferred `Int`, but lowering looked for the type again, in the last
statement only, and took the lambda for a `Void` one.  It now uses the type that
the checker recorded for the call.

A returning `match` at the end of a lambda was also lowered as if it had a value.
An arm that ends in dead code, such as `try { return d; } catch { }` where nothing
in the `try` can throw, then stopped the compiler (`value-producing match arm must
yield a value or terminate`), in every kind of lambda and with `-> T` too.  Such a
`match` is now lowered as the statement it is.

A lambda that returns a value on some paths only also stopped the compiler, with
or without `-> T`.  It is now an error (`E-LAMBDA-MISSING-RETURN`), as it is for a
named function: `lambda must return a value on all paths` when a path runs off the
end, `non-void lambda must return a value` for a bare `return;`.

Other lambda programs that were reported with this one already compile and run,
and are pinned here: `match &o` on a captured `o` and `p.xs.len` through a capture
(fixed in 0.40.0 by "A borrowed capture of a lambda is a reference to the value,
not a second one"), a capture used only in a `match` arm, and `*xs = [7]` under
`captures(&mut xs)` (both fixed by sections above).

No source migration: a lambda that can reach such a path never compiled.  No ABI
change.

Tests: `lang/tests/driver/test_immediate_lambda_return_type.py`.

### A ConstShare value is accepted wherever a Copy value is required

**LANGUAGE_BUG (compiler crash).**  A bare `core.ConstArc<T>` name, or a name
of a struct or variant that derives `ConstShare`, crashed the compiler as an
element of an array literal (`[cfg, cfg]`) or as a key or value of a map
literal (`{ "a": cfg }`): `implicit ConstShare wrap discipline violated`.  Other
places refused such a value although it can be duplicated: `[move c]` and
`[core.const_arc(5)]` ("arrays of zero-sized element types are not
supported"), `val a = xs[0]`, `copy c`, `val a = w.cfg` and `*r`.

The specification now says it (§4.3, with §1.3, §4.4 and §12): wherever a value
must be `Copy` for an implicit duplicate, an element, an index read or `copy x`,
a `ConstShare` value is accepted too and is duplicated with `const_share()`.
Each duplicate is another owner of the same frozen value.  The source stays
usable, and the shared value is destroyed when its last owner goes.  `Arc<T>`
and types with a destructor are rejected as before.

- Accepted places: elements of an array literal; keys and values of a map
  literal; `xs[i]`, `w.cfg` and `*r` read by value, in any position (`val`,
  assignment, `return`, argument, constructor field, by-value receiver, branch
  value, `match` scrutinee, the statement `xs[i];`), also through a reference
  and in a lambda; `copy x` of a name, field, element or reference;
  `captures(copy x)`.
- Root cause of the crash: the pass that puts the `const_share()` calls into
  the HIR had a list of the positions to look at, and the literals were not on
  it.  It now replaces every read that the type checker marked, wherever it
  stands.
- "Zero-sized element types" was reported for the instance of *any* generic
  struct, `Copy` or not: the check read the field types from a place where such
  an instance has none.  It now looks at the instance's own fields.
- Two silent double frees are gone.  `copy r` with `r: &ConstArc<T>`, and
  `match *r` or `match r.slot` on a `ConstShare` variant behind a reference,
  copied the value without adding an owner.
- A literal whose later element throws (`[c, may()]`, `{ "a": c, "b": may() }`), or
  returns from an `unsafe` block, leaked the elements stored before it and the
  buffer, for Copy elements too.  They are now destroyed on the way out.
- `xs[i].k` skipped the Copy check for every value of the element's type inside
  the index expression.  Only the projected element is exempt now.
- A bare `ConstShare` name used as a by-value receiver (`c.consume()`) is
  duplicated, as an argument is.  It was moved out, so a second use failed with
  `use after move`.

**Migration.**  None required: source that was rejected or crashed now compiles.
`[c.const_share()]`, `xs[0].const_share()` and the like can be written as `[c]`
and `xs[0]`.  `Array.extend()` and `Array.dup()` still require `Copy` elements.
A program that leaked the elements of an abandoned literal now runs their
destructors.  No runtime boundary changed, so `DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_const_share_copy_places.py`,
`lang/tests/memcheck/test_const_share_copy_places_memcheck.py` and the e2e cases
`constshare_copy_places`, `constshare_by_value_reads` and
`literal_element_leaves_early`.

### A use inside a nested lambda is a use in the lambda around it

**Compiler defect.**  A variable used only in a lambda nested in another lambda was
not captured by the outer one, and the program was rejected with that error or with
`unknown name`:

```drift
(| | nothrow => { return (| | nothrow => { return get(d); })(); })()   // cannot borrow from moved or uninitialized 'd'
```

When the outer body read a variable and only the nested lambda changed it, the outer
lambda took `&x`, and the change was rejected with `cannot take mutable borrow while
borrow active on 'x'`.

Capture discovery stopped at a nested lambda.  What the nested lambda captures is now
a use in the outer body, whether the nested one has a `captures(...)` list or not: a
borrow is a read or a mutation there, and a move is a move.  A boxed lambda
(`core.callbackN`) takes what it reads by value, so the lambda around it does too.
A nested lambda in an f-string hole or in an arm of a `try` expression was also
`unknown name` when the outer lambda named the variable in its list; that is fixed too.

Migration: the `captures(...)` list of an outer lambda must name what the lambdas
nested in it capture.  A name left out is reported as `value used in closure body is
not listed in captures(...)` (it was one of the errors above), and a variable that a nested
lambda changes must be listed as `&mut`.  A capture mode conflict between the outer
body and a nested lambda (one moves what the other borrows mutably) is reported at the
outer lambda.  A part that only nested lambdas use (`d.n`) needs no capture of its own
when the outer body moves or replaces the whole (`move d`), so such programs compile as
before.  No program in the tree needed a change.

**Memory error, also with a single lambda.**  An immediately called lambda that changed
a captured value in place and then moved it freed the value twice:

```drift
(| | nothrow => { ys.push(3); return eat_all(move ys); })()
```

A by-value capture had two storages in the body: the change went to one and the move
took the other.  It has one now.  A value captured by move that the body did not move
out, and a `String` captured by `copy`, was never released; it is released when the
body ends, also when the body moves it on one path only (`if k { eat(move d); }`) and
takes the other.

**Order of the captures.**  An immediately called lambda evaluates its `captures(...)`
list left to right, and destroys its by-value captures after its body's locals and its
parameters, the last one of the list first.  The list used to be evaluated in the order
in which the variables are declared, and several captures used to be destroyed in the
order of the variables' names.  Without a list the order of the declarations counts.

Known limit: an immediately called lambda with an empty body (`{}`) still does not
release what it captured by value; `{ return; }` does.

Tests: `lang/tests/driver/test_nested_lambda_captures.py` (compiled and run; a value
changed and then moved, use after move, borrow conflicts, `captures(...)` lists, templates from a package),
`lang/tests/driver/test_immediate_lambda_capture_order.py` (every `destroy` printed),
`lang/tests/driver/test_immediate_lambda_copy_struct_capture.py` (a Copy struct that holds a `String`),
and the Valgrind lane over the same programs, the files of the same names in `lang/tests/memcheck/`.

### A value behind a reference is not duplicated by `copy r` or a by-value `match`

**LANGUAGE_BUG (double destroy from safe code).**  With `r: &Res`, `h: &Holder`
and types that are neither `Copy` nor `ConstShare`, three reads made a second
owner of a value that its owner still held, and both destroyed it:

- `copy r`.  The check asked whether `&Res` is `Copy`, which every shared
  reference is.  It asks about `Res` now, which is what `copy r` duplicates (§4.4).
- `match *r { .. }` and `match h.slot { .. }`, also without a binder
  (`Full(_)`).  Nothing checked them.  `match` consumes a scrutinee that is not of
  a reference type (§10.4, §11.5) and nothing can be moved out of a reference
  (§4.1), so they are errors now (`E_MATCH_THROUGH_REF`).  0.40.0 did this for a field of an
  owned value.

In a generic function the type is checked in each instance.  Copy and ConstShare
values are read as before, through a reference too: `copy r`, `match *r` and
`match h.slot` duplicate them.  `captures(copy r)` copies the reference itself and
is unchanged.

A package build rejected valid code: there `Optional<&T>` was not `Copy`, because
the compiler looked up a reference type under the name of the package being built.

A consumer of packages got wrong answers for generic trait impls that it read
from a package, because the type parameters of the impl were looked up under
another name than the impl gives them:

- With another package between the consumer and the stdlib, `implement<T> Copy for &T`
  matched nothing.  `Optional<&T>` was not `Copy`, and the by-value `match` on such
  a field, which std.json has too, was an error with the check above.
- `implement<U> Copy for Pair<U>` for a `struct Pair<T>` matched nothing: a
  `Pair<String>` from a package was not `Copy`.
- `implement<B, A> Mark for Marked<B, A> require B is Copy` for a
  `struct Marked<A, B>` asked whether the *second* argument is `Copy`.  Valid code
  was rejected and invalid code accepted.  Code of the second kind is an error now
  (`E_REQUIREMENT_NOT_SATISFIED`), as it always was in a source build.

This holds for every trait, not only `Copy`.  The package format is unchanged.

**Migration.**

| Rejected | Write |
|---|---|
| `match *r { .. }` | `match r { .. }`: the binders are references |
| `match h.slot { .. }` | `match &h.slot { .. }`, or `match &mut h.slot` to change the payload |
| `copy r` with `r: &Array<T>` (it was a deep copy) | `r.dup()` |
| `copy r` with `r: &Arc<T>` | `r.clone()` |
| taking the value out | `std.mem.replace(h.slot, <new value>)` with `h: &mut Holder` |

The stdlib needed no change.  No runtime boundary changed, so
`DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_read_through_reference_not_copied.py`,
`lang/tests/driver/test_copy_query_in_package_consumer.py` (the same answers in source and package builds),
`lang/tests/memcheck/test_read_through_reference_memcheck.py` and the e2e case
`read_through_reference_destroyed_once`.  Two e2e cases
(`mem_replace_named_ref_accepts_scoped_reborrow`, `mem_replace_named_ref_rejects_live_reborrow`)
and the program in `lang/tests/driver/test_constshare_generic_field_frontend.py` used
`match *r` on such a type and now use `match r`; what they expect is unchanged.

### A ternary with different arm types reports both types

**LANGUAGE_BUG.** With `r: &Tag` and `mk("u")` returning a `Tag`, the expression
`yes ? r : mk("u")` could crash LLVM code generation or report an internal
lowering error. The type checker now reports `E_TERNARY_ARM_TYPE_MISMATCH`
at the expression. Both arms must have the same type (§8.4), even when the
result has a type annotation.

**Migration.** For a `Copy` value, write `yes ? *r : mk("u")`. To select a
reference, supply references in both arms, as in `yes ? r : &other`.

### A lambda that copies or shares a captured value reads it when it is created

**LANGUAGE_BUG (use after move accepted).**  The borrow checker looked at the
by-value captures of a lambda only when they move.  A capture that copies or
shares was not checked at all, so a moved value could be captured:

```drift
val g = Res(n = 4);
val a = eat(move g);
return a + run(| | => g.n);   // compiled; read what the move left behind
```

A boxed lambda that only reads a Copy field captures a copy of that field, which is
why `g.n` was missed; `g` itself was reported.  `captures(copy x)` and
`captures(share x)` after `move x` compiled too, also in an immediately called
lambda; the shared one aborted at run time.  Each such capture is now checked where
the lambda is created: a `captures(..)` item like `copy x` or `share x` outside a
lambda (§4.1, §22.2.2), a field read like in an immediately called lambda, with the
same messages.

**Migration.**

| Now an error | Write |
|---|---|
| `cannot borrow from moved or uninitialized 'g'` (a boxed lambda reads `g.n`), `use after move of 'x'` (`captures(copy x)`, `captures(share x)`): the lambda is created after the move | create the lambda, or read the field into a `val`, before the move |
| `cannot take shared borrow while mutable borrow active on 'g'` (`g.n`), `cannot read 'x' while it is mutably borrowed` (`captures(..)`): a `&mut` borrow of the value is still in use | create the lambda before the borrow or after its last use |

The stdlib needed no change.  No runtime boundary changed, so
`DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_lambda_by_value_capture_reads.py` and the Valgrind
lane over its accepted programs, the file of the same name in `lang/tests/memcheck/`.

### A field behind a reference is not duplicated by a call or a constructor; config and policy builders are consumed by `build`

**LANGUAGE_BUG (double destroy from safe code).**  With `h: &Holder` (or
`&mut Holder`) and a field that is neither `Copy` nor `ConstShare`, `eat(h.res)`
and `Optional::Some(h.res)` compiled.  The callee, or the new value, destroyed the
field and its owner destroyed it again; with a heap `String` in it the program
aborted.  `val a = h.res` and `return h.res` were errors already.  Now every
by-value operand is checked (spec §1.3, §4.1), and these are errors too
(`E_FIELD_COPY_THROUGH_REF`):

- an argument of a function, a method, an interface method, a function value or a
  generic function, and a field of a struct or variant constructor;
- the element given to `Array.push`, and the new value of `mem.replace`;
- nested fields (`o.h.res`), `(*h).res`, a field of an array element
  (`o.hs[0].res`), a field of a returned reference (`get(h).res`) and one read
  inside a lambda body;
- a dereferenced operand with no name of its own: the result of a call
  (`eat(*same(h.res))`) and a reference reached through a reference (`eat(*h.r)`,
  `eat(*xs[0])` with `xs: &Array<&Res>`);
- `*r` as the new value of `mem.replace`, the element given to `Array.push`, `insert`
  or `set`, and an argument of an immediate lambda or an interface method.  `eat(*r)`
  was an error already; these have its code, `E_USE_AFTER_MOVE`.

A field that holds a `&mut T` is not `Copy` either.  `Link(r = h.r)`,
`Optional::Some(h.r)`, `xs.push(h.r)` and an argument whose parameter is a bare type
variable (`fn f<T>(x: T)`, also with `T = &mut Cell`) take the reference itself (spec
§3.6), so two values held one exclusive reference.  They are errors now; for a field of
a value owned here the code is `E_OWNED_FIELD_COPY`, as for `val a = h.r`.  A parameter
declared `&mut T` or `&T` still reborrows the field.  For a method of a trait
implementation the trait's declaration counts, in `t.take(h.r)` as in
`Take::take(t, h.r)`: with `fn take(self: &Self, v: V)` the argument is taken by value.
So `t.take(&mut c)` is accepted there too; it was reported as a redundant borrow.

In a generic function the type is checked in each instance.  `Copy` and
`ConstShare` fields are duplicated as before, and a parameter of type `&T` borrows
the field.  `Array<T>` is neither, so `f(h.items)` with `f(xs: Array<Int>)`, which
silently copied the whole array, is an error as well.  An array element read by
value inside a lambda body (`eat(h.items[0])`) stopped the compiler with an internal
error and is reported as elsewhere.

**API break (`std.log`, `std.concurrent`).**  `LoggerConfigBuilder.build` took
`self: &LoggerConfigBuilder` and did exactly this with the sink: a user `Sink` with
a destructor was destroyed twice.  `LoggerConfigBuilder.build` and
`ExecutorPolicyBuilder.build` take `self` by value now and consume the builder.
`ExecutorPolicyBuilder.build_executor` still borrows it.

**Migration.**

| Rejected | Write |
|---|---|
| `eat(h.res)`, `Optional::Some(h.res)`, `One(res = h.res)` that only reads | take `&Res` / store a reference: `look(h.res)`, `Optional::Some(&h.res)` |
| the same, taking the value out | `mem.replace(h.res, <new value>)` with `h: &mut Holder` |
| the same with an `Arc<T>` field | `h.res.clone()` |
| the same with an `Array<T>` field (it was a copy) | `h.items.dup()` |
| `eat(*same(h.res))`, `eat(*h.r)`, `mem.replace(x, *r)`, `xs.push(*r)` | as for `h.res`: borrow, or copy explicitly |
| `Link(r = h.r)`, `Optional::Some(h.r)`, `f(h.r)` with `fn f<T>(x: T)`, for a `&mut T` field | `&mut *h.r` |
| `return Link(r = h.r)` with `h: Link` owned | `val r = &mut *h.r; return Link(r = r);` |
| a copying builder: `fn with_n(self: &Config, n: Int) -> Config { return Config(self.items, n); }` | `self.items.dup()`, or take `self` by value |
| `val c = b.min_level(..).build();` (`build` on the `&mut` that a configurator returns) | `b.min_level(..); val c = b.build();` |
| `b.build()` twice, or in a loop, on one builder | one builder for each `build` |
| `fn f(b: &log.LoggerConfigBuilder) { .. b.build() .. }` | take the builder by value |

`var b = log.config_builder(); .. b.build()` needs no change.  Packages built
earlier can carry such reads: rebuild them.  No runtime boundary changed, so
`DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_operand_through_reference_not_copied.py`,
`lang/tests/memcheck/test_operand_through_reference_memcheck.py` and the e2e case
`operand_through_reference_destroyed_once`.

`std.io.configure_file` copied the `closed` cell of the `File` in the same way and now
writes the copy out; its behavior is unchanged.  Four e2e programs passed an `Array`
field, or a field that holds one, to a constructor through `self: &Config`
(`array_deep_nested_struct_borrow_copy`, `array_recursive_struct_borrow_copy`,
`array_string_move_into_struct_field`, `variant_recursive_borrow_copy`).  They now copy
it with `.dup()` or a small recursive function; what they expect is unchanged.

### Compiler: a call that is an argument of a method call is typed as in a free call

`vts.push(conc.spawn(| | nothrow => { return 7; }))` stopped the compiler with
`NotImplementedError: No MIR lowering for expr HLambda`.  Binding the inner call
to a variable first worked.  Two defects in the checker:

- A call among the arguments of a method was put off, untyped, when it contained a
  lambda, a `match`, a block or a variable bound to a lambda, on the assumption that
  the method call would type it again against the parameter.  The built-in array
  methods, interface methods and function values never did.  For the array methods
  this ended in an internal error, for the others in `argument 1 type mismatch`.
  Such a call is now typed at once, as it is among the arguments of a free function.
- The last typing of the arguments of a method used the parameter types shifted by
  one: the first argument was typed against the receiver.  So `h.add(f(| | => ..))`
  and `xs.push(f(g))`, with `f` generic in its result, were rejected
  (`conflicting constraints`), and `xs.push((| | nothrow => { return 4; })())`
  reported that `Int` is not `Array`.

An argument that does take its type from the parameter now gets it from its own
parameter, in the array methods too:

- An unqualified variant constructor (spec 10.3): `h.mix(1, Some(7))` with
  `b: Optional<Int>` and `xs.push(Some(7))` were rejected with `E-CTOR-EXPECTED-TYPE`.
- An empty literal: `xs.push([])` on an `Array<Array<Int> >`.  On an `Array<Int>` it
  ended in an internal MIR contract failure and is now reported
  (`cannot infer element type for array literal`, or the map literal message).

The payload of an unqualified variant constructor is checked against its field like
that of a qualified one.  A lambda or function given to a field of another type
(`Some(| | captures(copy k) ..)` for `Optional<Int>` or `Optional<core.Callback0<Int> >`)
ended in an internal error, for both spellings of the constructor; it is now reported
(`variant 'Some' payload type mismatch`).  A callback payload is written
`Some(core.callback0(| | ..))`.

A payload that is a conditional expression with a lambda in one branch is reported too.

A call of a computed function (`make()(6)`) as an argument of a function or of a qualified
constructor stopped the compiler with an `AttributeError`; it is typed now.

**Silent wrong result:** a constructor with named arguments that are not in field order
got them in the wrong fields when its call was typed more than once: as an argument
(`g(S(b = 7, a = 1))` passed `a = 7, b = 1`) and in the instance of a generic function.
The names are kept now (`HCall.ctor_arg_names`).  Evaluation stays in source order.

A function named like a constructor (`fn Some(x: Int) -> Optional<Int>`) stays the
callee when its call is an argument and is typed again against the parameter.  Before,
`take(Some(7))` built the variant instead of calling the function.

Diagnostics about an array or map literal now carry its source position instead of
`<unknown location>`.

A parameter type does not supply the type arguments of a call, in a method call or in a
free call.  That is unchanged for free functions and declared methods.  The built-in array
methods did not check it.

**Migration.**

| Rejected | Write |
|---|---|
| `xs.push(empty())` for `fn empty<T>() -> Optional<T>` (it was an internal error) | `xs.push(empty<type Int>())` |
| `xs.push(ident([]))` for `fn ident<T>(x: T) -> T` (it was accepted, with `T` taken from the array itself) | `xs.push(ident<type Array<Int> >([]))`, or bind the argument first |
| `take(Some(7))` meaning the constructor, where a function `Some` with the same result type is visible (it was the constructor in a free call) | `take(Optional::Some(7))` |

No runtime boundary changed, so `DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_nested_call_argument_of_method_call.py`.

### A value that holds a reference cannot be returned or stored past its referent

**LANGUAGE_BUG: a reference inside another value escaped the frame it pointed into (use after free).**
`fn make() nothrow -> Optional<&Handle> { val h = Handle(tag = 42); return Optional::Some(&h); }`
compiled, and the caller read `h` after `make` had returned.  So did the same return
through a user variant, a nested struct, an array, a generic struct, an interface value
and a callback capture; a plain `&T` escaped too when it was re-assigned, passed through a
method argument, or returned inside a `match` arm, a `for` body or a bare block.  And no
rule looked at stores at all: `r = &h;` in an inner block left `r` dangling after the
block, and `*out = Optional::Some(&h)`, `xs.push(p)`, `mem.replace(o, ..)` and
`registry.set(o)` handed a reference to a local to the caller or to the process.

- One analysis now, `lang/driftc/stage1/ref_origins.py`, run after type checking on every
  function body and every lambda body.  For each expression it computes where the
  references inside the value may point: a local of this function, what a parameter
  points at, what is reachable from there, or storage behind a raw pointer.  It follows
  bindings, re-assignment, fields, `match` binders, ternaries, `move` / `copy`, closures
  (a closure holds what it captured) and calls.  A call goes through a summary of the
  callee (which parameters the result derives from, which parameters receive references
  from which others, which are kept forever), computed for all functions to a fixed point,
  so a store made by a callee of a callee is reported at the outermost call that passes a
  local.  A form the analysis does not know is an error, never "no constraint", under
  every rule: a value that holds something the analysis cannot name is rejected where it
  is returned, stored (`stored value may hold a reference the compiler cannot trace (MVP escape rule)`),
  passed to a retaining parameter or left as the value of a block, and an assignment
  whose target the analysis cannot name, or a local whose scope it did not record, is
  reported as an internal compiler error instead of being taken for one that lives long
  enough.  No program is known that reaches any of these; the tests force them.  No
  iteration is cut short: the summaries of all functions, the origins inside one body and
  the calls a function makes through the callables it was handed are each computed until
  nothing changes (a chain of 48 calls needs 48 rounds and gets them); each only adds to
  sets over finitely many names, so each ends.  A callable that reaches itself (a closure
  kept in a struct that calls itself through the struct, a visitor whose callback walks on
  with the same context) is followed once per set of arguments, and meeting the same
  application again ends that path.  The one limit left is on different callables applied
  inside each other at a single call, 512 levels (a table of handlers that call each other
  through the table nests as deep as the table is long).  A call that reaches the limit is
  rejected, whether or not a reference escapes in it:
  `this call applies callables inside callables more than 512 levels deep; the compiler cannot follow references through it (MVP escape rule)`.
  The
  capture checks for escaping callbacks run first and keep their messages; on a program
  with type errors the two rules are reported together with them, as before.
- **Return rule.**  A returned value may not hold a reference to a local or a temporary of
  the returning function, whatever type carries it.  New message, for every shape the old
  rules did not name:
  `returned value holds a reference to 'h', which does not outlive the function (MVP escape rule)`.
  A plain `&T` and a struct with a direct `&T` field keep their messages
  ("reference return must be derived from a reference parameter (MVP escape rule)",
  "borrowed aggregate return must derive from a reference parameter (MVP escape rule)").
- **Store rule (new).**  A reference may not be written into a place that lives longer
  than its referent:
  `cannot store a reference to 'h' in 'r': 'h' does not live as long as 'r'` (an outer
  variable, also a field or an element of it, also through a callee),
  `cannot store a reference to 'h' through parameter 'o': 'h' does not outlive the call`
  (through a `&mut` parameter, a built-in array method, `mem.replace`, `mem.swap`), and
  `cannot pass a reference to 'h' to retaining parameter 'value': 'h' does not outlive the call`
  (the global registries).  A store that a method makes into its receiver is seen as a
  store through that parameter; a store into storage that several handles share is not
  seen through the other handles (see "Not covered").  The rule is not flow-sensitive: `r = &inner; ..; r = &outer;`
  is rejected although `r` ends on a valid referent.
- **Block rule (new).**  The value that a `match` arm, a `catch` arm or an `unsafe`
  expression ends with may not hold a reference to a local of that block, or to a
  temporary that ends with it.
  `val r: Optional<&Array<Int>> = match o { Some(n) => { val b = [n, 1, 2]; Optional::Some(&b) }, None => { .. } };`
  compiled, and the program aborted on the freed array; the same value handed straight to
  a call (`head(match o { .. })`) did too, and a plain `&T` was accepted in this position
  as well.  No store is made in either form, so the store rule did not see them.  New
  message, at the value:
  `the value of this block holds a reference to 'b', which does not outlive the block (MVP escape rule)`.
  A value that holds a reference to something outside the block is accepted, and so is a
  `match` or an `unsafe` expression used as a statement, whose value is dropped where it
  is made.  When the reference
  exists only for some callables or some type arguments (the arm ends with `f(&h)` for a
  callable parameter `f`, or with a value of type-variable type), the function is accepted
  and the call that passes such a callable or such a type argument is rejected, as for a
  store.
  - Temporaries.  A temporary made inside a `match` arm ends with the arm, also one made
    by the value of the arm itself: `match o { Some(n) => { first([n, 1, 2]) }, .. }`
    (`first` hands back a reference to its argument) compiled and aborted on the freed
    array, and is rejected with
    `the value of this block holds a reference to a temporary, which does not outlive the block (MVP escape rule)`.
    The same call as a statement of the function (`val r = first([n, 1, 2]);`) is valid:
    that temporary lives as long as `r`.  A temporary of the scrutinee belongs to the
    scope the `match` is in.  A temporary made by the value of a `catch` arm or of an
    `unsafe` expression lives on in the surrounding scope, as before, so
    `val g = unsafe { first([42, 1, 2]) };` stays valid; one made by a statement of the
    block (`unsafe { val r = first([42, 1, 2]); r }`) ends with the block and is rejected.
  - `catch` arms and `unsafe` expressions.  The borrow checker's rule for these two forms
    (`E_BORROW_OUTLIVES_BLOCK`) saw a borrow written in the block and not a reference that
    a call hands back: `val g = try boom() catch { val b = [42, 1, 2]; first(b) };`
    compiled, in safe code, and aborted.  The block rule judges the value of both forms,
    and it reports before the borrow checker runs: a program that was rejected with
    `the value of this block borrows 'a', which is dropped at the end of the block [E_BORROW_OUTLIVES_BLOCK]`
    is now rejected with the message above, at the value.  The borrow checker's rule is
    kept as it is, a second and independent look at a borrow written in the block;
    `lang/tests/driver/test_borrow_block_value_rule.py` pins what it says by itself.
  - The binder of a `catch` arm of a `try` expression (`catch e { .. }`,
    `catch Failed(e) { .. }`) is a local of the arm: it holds the caught error and is
    dropped when the arm ends.  The analysis took it for a variable of an enclosing
    function, which outlives everything: `val g = try f() catch e { wrap(e) };` (`wrap`
    hands back a reference to its argument) compiled and read the freed error, also in a
    lambda body, and so did `catch e { r = wrap(e); 5 }` with an outer `r`.  The first is
    now rejected by the block rule
    (`the value of this block holds a reference to 'e', which does not outlive the block (MVP escape rule)`),
    the second by the store rule
    (`cannot store a reference to 'e' in 'r': 'e' does not live as long as 'r'`).
    `catch e { show(e) }` and `catch Failed(e) { e.note }`, which copies the field out,
    stay valid.
    `catch Failed(e) { sames(e.note) }`, a reference to a field of the binder handed back by a call, is rejected by the block rule, as `&e.note` is by the borrow checker.
  - A local that a store inside the block was already reported for
    (`unsafe { var r = &o; if c { val z = ..; r = &z; } r }`:
    `cannot store a reference to 'z' in 'r': 'z' does not live as long as 'r'`), or the
    value of a block inside the block, is not reported a second time.
- **Calls whose callee is not a named function.**
  - A built-in array method borrows its receiver, also when the receiver is a local array
    and not a reference to one: `xs.push(p)`, `xs.set(i, p)`, `xs.insert(i, p)` and
    `xs.extend(ys)` store into `xs`, the result of `xs.get(i)` and `xs.range()` borrows
    `xs`, and `xs.pop()`, `xs.remove(i)`, `xs.swap_remove(i)` and `xs.dup()` hand out what
    `xs` holds.
  - A call through a function value (`f(v, &h)`, `f.call(x)`) does what the function
    behind `f` does, when the compiler can see it: a named function (`val f = stash;`), a
    lambda of the same function, or a callable that came in through a parameter.  In the
    last case the function that receives the callable is accepted as written, and every
    call of it is checked with the callable that call passes:
    `fn outer(f: Fn(&Handle) nothrow -> Speaker) nothrow -> Speaker { val h = ..; return f(&h); }`
    is accepted, and `outer(mk)` is rejected with
    `call result holds a reference to a local of the called function, which does not outlive the call (MVP escape rule)`
    when `mk` returns a value that holds its argument.  The function that receives the
    callable may also keep the result, or hand the callable a local of its own by `&mut`,
    in a way that is wrong only for some callables:
    `fn keepit(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { var keep = ..; if c { val h = ..; keep = f(&h); } .. }`
    is accepted as written, and `keepit(mk)` is rejected when `mk` gives its argument back
    (or stores one argument through another), with
    `the callable passed to this call hands back or stores a reference to its argument, and the called function keeps that reference longer than the local it points at (MVP escape rule)`;
    `keepit(none)` with a callable that returns nothing of its argument is accepted.  What a
    local handed to the callable holds is taken to come back with the result, and a local
    the callable takes by `&mut` is taken to receive the other arguments, whatever the
    callable is.  A function may also pass its callable parameter on:
    `fn gk(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Optional<&Handle> { val h = ..; return f(&h); }`
    and `fn mid(f: Fn(&Handle) nothrow -> Optional<&Handle>) nothrow -> Int { val v = gk(f); .. return opt(v); }`.
    `mid` does not know the callable either, and the local of `gk` is gone when `gk` has
    returned, so whatever `mid` does with the result (a local, a field, the argument of the
    next call) it holds a reference past its referent if the callable gave its argument
    back.  `mid` is accepted as written and `mid(pick)` is rejected with the message above;
    `mid(none)` is accepted.  The same holds when `gk` stores the result through a `&mut`
    parameter that `mid` points at a local of its own, and when the callable stores the
    local of `gk` into a local of `mid` that it takes by `&mut`.  (All of these compiled
    before, in a full build of one source, and read the dead local.  The last form was
    rejected inside `mid` whatever the callable did; it is now accepted when the callable
    stores nothing.)  When `mid` returns the result as it is, or `gk` stores through a
    parameter of `mid`, the caller of `mid` is told what the result holds and what its
    place receives, and gets the one message for that.  For the single-parameter rule of a
    plain `&T` result, the callable the
    result came out of is not counted next to a reference parameter.  A callable nothing is known about
    (one that came out of a call, for example) is judged by the parameter types alone: the
    result may hold a reference from every argument, and what a `&mut` argument points at
    may receive every other argument.
  - A call of an interface method may do what any implementation of that method in the
    program does: `s.put(h)` on a `var s: Sink` is rejected when one `implement Sink for T`
    stores `h` in `self`, and accepted when none does.
  - A lambda is followed to where it is called.  Called where it is written
    (`(|x: &Handle| captures(&mut r) nothrow => { r = x; return 0; })(h)`), or by a function
    it was handed to (`each(xs, |x: &Handle| captures(&mut r) nothrow => { r = x; return 0; })`),
    what its body stores into a captured variable is held against that variable at that
    call.  When the function that calls the callback passes it a local of its own, the
    message names it as `a local of the called function`.
- **Generic functions.**  A generic function may hand a local to a callback and return
  what the callback returns (`fn with_local<R>(body: core.Callback1<&Handle, R>) -> R`):
  whether the result can hold a reference to that local depends on `R`.  The generic
  function is accepted, and the call that makes `R` a type that can hold a reference is
  rejected:
  `call result holds a reference to a local of the called function, which does not outlive the call (MVP escape rule)`.
  A generic function that hands its argument on to a function value and returns the result
  (`fn apply<T, R>(f: Fn(T) nothrow -> R, x: T) -> R`) returns what the function it is
  given returns for that argument, in a check-only run as in a compile.
  The same holds for a store.  In
  `fn g<T>(out: &mut T, x: &T) nothrow -> Void require T is Combiner { val h = ..; *out = Combiner::combine(x, h); }`
  the stored value holds a reference to `h` only if `T` is a type that holds one.  The
  generic function is accepted, and what it does goes into its summary: a parameter, a
  captured variable or the argument of a callable parameter receives a reference to a
  local of the function when a type argument holds a reference, or the function keeps
  such a reference in a longer-lived local of its own.  The call whose type arguments are
  concrete decides.  `g<type View>(v, w)` is rejected with
  `cannot store a reference to a local of the called function in 'v': ..`; a generic
  function that keeps the reference in a place of its own is rejected at the call with
  `the called generic function keeps a reference to a local of its own longer than that local when a type argument holds a reference, as one does at this call (MVP escape rule)`;
  the same calls with a type that holds no reference are accepted.  A generic function
  that passes its type variable on to such a function hands the question to its own
  callers, also when the store lands in a local of its own
  (`fn mid<T>(..) { var v = ..; g<type T>(v, x); .. }`: `mid` then keeps the reference, and
  `mid<type View>(w, a)` is rejected with the message above).  The same holds for a
  result: with `fn made<T>(x: &T) nothrow -> T require T is Combiner { val h = ..; return Combiner::combine(x, h); }`,
  a generic function that keeps the result of `made<type T>(x)` in a local or a field, or
  uses it as a temporary (`Combiner::tag(made<type T>(x))`), holds a value past its
  referent when `T` holds a reference, and the call that names such a `T` is rejected with
  that message; a generic function that returns the result as it is leaves it to its
  caller, which gets `call result holds a reference to a local of the called function, ..`.
  The answer comes from the summary, not from checking the instance, so a check-only run
  gives the message and position a compile gives, and so does a program that takes the
  functions from a package.
- **Packages.**  The module payload of a package has a new list, `origin_summaries`: per
  function, what a call does to references (what the result may hold, what is stored
  where, which callables are called with what).  A consumer does not type-check the body
  of a generic function of a package again, so it reads the summary; the programs of the
  tests get the same answers with the stdlib loaded from source and loaded as a package
  (one program that does not is listed under "Not covered"), and a call of
  a generic function of a package with a type argument that holds a reference is rejected
  as it is when the function is in the same source.  The list is required: a package
  whose module payload has no `origin_summaries`, or whose list holds an entry or an atom
  this compiler does not know, is refused, for example
  `package 'acme.lib' module 'acme.lib' has no `origin_summaries` list; rebuild the package with this compiler`.
  There is no fallback that reads such a package and judges the calls into it by their
  parameter types.  A list that can be read but has no entry for a generic function of
  the package is an error at the call of that function:
  `the package of the called function 'first' carries no origin summary for it; rebuild the package with this compiler (MVP escape rule)`.
  The writer of the payload (`encode_module_payload_v0`) requires the list.
- **Unchanged rules.**  A plain `&T` result must still come from one reference parameter
  (`cannot return from different params`), and a struct built by a constructor from two
  reference parameters is still rejected.  The rule is not extended: an `Optional<&T>`, a
  variant or a struct returned from `a` on one path and from `b` on another is accepted,
  and the caller treats the result as borrowing from both.
- The type checker's own origin tracking is deleted: `ref_origin_param`, `_return_origin`,
  `_borrowed_aggregate_origins`, `_return_borrowed_aggregate_origins`,
  `_infer_borrowed_return_origins` with its helpers, and the two return walkers.  They
  followed one binding step, saw `return` in some statement forms only, and knew two type
  shapes.  The rejections by type (`_check_borrowed_arg_boundary`, the lambda capture of a
  struct with a direct `&T` field) are unchanged.
- Also changed, as a consequence: `HashMap<Int, &T>.insert` of a reference to a local is
  reported at the user's call (it was reported inside `array.drift`); a lambda body that
  returns a reference to its own local is rejected by a check-only run as well (it was
  rejected only when the program was compiled); a plain `&T` assigned from two different
  parameters and then returned is rejected by the single-parameter rule (the old tracking
  kept the last assignment only).
- Pinned by `lang/tests/driver/test_ref_containing_escape.py` (each rejected shape with
  its message and position, a store made by a callee in another module, the shapes that
  were already rejected, compile-and-run of the valid ones, call chains and chained
  callables longer than any earlier round limit, a function that keeps what a callable
  parameter hands back, callables that reach themselves, a table of handlers below and
  above the depth limit, a generic function that keeps a local behind a type variable
  (check-only and compile, in one source and in a package, also when a second generic
  function passes the type variable on and receives the store in a local of its own, or
  keeps the result of the call), a function that passes its callable parameter on and
  keeps the result or receives the store (check-only, compile, in a package, and valid
  with a callable that gives nothing back), the value of a block that holds a local of the
  block or a temporary that ends with it (`match` arms, `catch` arms and `unsafe`
  expressions, check-only and compile, with valid companions that run), a reference to
  the binder of a `catch` arm that leaves the arm (check-only and compile, also in a
  lambda body, with valid companions that run), a
  package without the list or with an unknown atom refused, a call of a package function
  that the list has no entry for, and the same answers with the
  stdlib loaded as a package), `lang/tests/driver/test_ref_origins_fail_closed.py` (the
  states the analysis cannot follow, forced, each an error),
  `lang/tests/driver/test_borrow_block_value_rule.py` (the borrow checker's block rule by
  itself), `lang/tests/stage1/test_ref_origins_package_summaries.py`
  (the form of a summary in a package) and the e2e cases
  `variant_ref_return_local_rejected`, `ref_inner_scope_store_rejected` and
  `ref_holding_values_valid_flows`.
- One existing test changes what it expects:
  `test_wrong_block_values_are_rejected` in `lang/tests/driver/test_block_value_ownership.py`.
  Its eight programs that the borrow checker's block rule rejected are still rejected;
  seven now expect the block rule's message and one
  (`unsafe { var r = &o; if .. { val z = ..; r = &z; } r }`) the store rule's.  The
  programs and the rest of the file are unchanged.

**Not covered.**
- Shared ownership (known as H1): **closed by the rule that shared storage holds no
  reference**, see "An `Arc` can no longer hold a reference" below.  This analysis does
  not know that two handles reach the same storage when a callee made the second handle
  and handed it out some other way than as its result for that argument (a struct that
  holds an `Arc` and a clone of it, the two halves of a channel), so a store through one
  handle is not seen through the other.  No such store can be written any more: an `Arc`
  over a type that stores a reference, `Arc<Cell<Optional<&Handle>>>` or
  `conc.channel<type Optional<&Handle>>()`, is itself an error, in a check-only run, in a
  build from source and in a build against the stdlib package alike.
- A borrowed view that keeps a raw pointer instead of a `&T` (`std.runtime.ScopeGuard<T>`
  and similar): the analysis treats a raw pointer as an alias, not as a borrow.  (A store
  by safe code of such a guard in a place that lives longer than its stack is now rejected,
  see "A value with a destructor cannot reach a local that is destroyed before it" below,
  which also lists what is not: a guard that is returned, for one.)  A
  reference result built from a raw pointer of unknown provenance is accepted in `unsafe`
  code and in the standard library, and rejected elsewhere as before.
- A closure that has left the function it was written in (returned, kept in a struct, or
  handed to a function that keeps it) is called without its body being known there.  A
  store its body makes through a `&mut` reference it captured by value is not seen at
  that call.  A closure with a borrowed capture cannot leave its function, so only a
  by-value capture of a `&mut` reference is affected.
- A destructor that reads a reference field re-pointed at a local declared later in the
  same scope (`var g = Guard(a = &a); val b = ..; g.a = &b;`): now rejected, see "A value
  with a destructor cannot reach a local that is destroyed before it" below.
- The implementations an interface method call may reach are those declared in the
  program being compiled.  For a generic function of a package this is the program the
  package was built from: its summary was computed there and the consumer reads it as it
  is.  An `implement` block in the consumer, for an interface whose method such a function
  calls, is not seen by that summary: if the new implementation stores its argument, the
  call is accepted.  Non-generic package functions are analysed again by the consumer and
  are not affected.
- A callee that cannot be looked into (an extern function) is taken to call a closure it
  is handed with what it was handed.  That it might
  call the closure with a local of its own, which the closure then stores, is not assumed.
- A function that passes a local of its own to a callable parameter and hands the result
  on is judged where it is called, with the callable that call passes.  When nothing in
  the program calls it, nothing is reported.
- A valid program that applies more than 512 different callables inside each other at one
  call is rejected (the limit above).
- A generic function with several type variables that keeps a local behind a value of one
  of them is rejected when any type argument of the call holds a reference, also when the
  one in question does not: the type arguments of a call are not told apart.
- A reference inside an aggregate still takes no loan: `val o = Optional::Some(&h);`
  followed by a move of or a write to `h` compiles.
- One escape can get two messages at one call: a function that assigns the result of a
  forwarded callable or of a forwarded type variable to a place reached through a
  parameter of its own is reported as keeping it and, by its caller's store, as storing
  it.  Only a `return` of the call itself and a store the callee makes are told apart.
- The value of a `match` or of an `unsafe` expression that is a statement of its own is
  not looked at by the block rule.
- A block value that is assigned to an outer variable (`r = try f() catch { val h = ..; first(h) };`)
  gets two messages, one from the block rule and one from the store rule.

**Migration.**  Code that is now rejected kept a reference to storage that ended first.
Per site: return or store the owned value instead of a view of it; declare the referent in
the scope of the variable that keeps the reference (an outer `var` of reference type that
is set inside a loop or a block is the common shape); or take the referent as a `&T`
parameter, so that the caller owns it.  No in-tree Drift source needed a change.
Every 0.41 package built before this change must be rebuilt with this compiler: without the
`origin_summaries` list above it is refused, with a message that says so.  The list
belongs to the payload version 0.41 already introduced; this change adds no version
number of its own.  No runtime boundary changed, so `DRIFT_RT_ABI_VERSION` stays 23.

### A lambda in a `catch` arm captures the binder of the arm

**LANGUAGE_BUG.**  A free name of a lambda body that is a binding around the lambda is
captured (§22.2.1).  The binder of a `catch` arm was not:

```drift
try { throw Odd(n = 6); } catch Odd(e) { return (| | nothrow => { return e.n; })(); } catch { }
```

- It was rejected: `unknown name 'e'`; in a boxed lambda, with a `captures(...)` list, or
  inside another lambda `Typed catch field projection is only supported on the immediate
  catch binder`; for a borrowed field or a stored callback an internal error.
- **Wrong value, no error.**  With a variable `e` outside the `try`, the lambda
  read that variable instead of the caught error.
- **The same without `catch`.**  A lambda without a `captures(...)` list read the
  *outermost* variable of a name, not the innermost:
  `val e = f(40); if c { val e = f(6); return (| | nothrow => { return e; })(); }` returned 40.

The binder gets its identity before the arm is lowered, as a `match` binder does, so capture
discovery finds it, and the body of the lambda knows which declared error it is.  This holds
for both `try` forms, typed and untyped arms, immediate, boxed and nested lambdas, and
functions from a package.

A caught error is captured whole, not field by field, because its fields are decoded on each
read.  A lambda that only reads it borrows it, also a boxed one (`core.callbackN`), so such a
callback cannot leave the `catch` arm, and the error cannot be moved or sent on by `rethrow`
before the callback's last call, also when the callback reads it through `val p = &e;`:
take the error with `captures(move e)` for that.
A lambda that moves the error (`captures(move e)`, `throw e` in the body) compiles now.

**`rethrow` needs the caught error.**  `val f = move e; rethrow;` compiled and crashed, and so
did a second `rethrow` after one that an inner `try` caught; a read of `e` after such a
`rethrow` gave 0.  `rethrow` gives the error back to the unwinder (§14.5.2), so it counts as
a move of it now: these are `use after move of 'e'`, on every path, also when a lambda took
the error, and `use after move of 'the caught error'` in an arm without a binder.

**Callbacks in an arm of a `try` expression.**  A callback that borrows a local could be
stored outside such an arm, or be its value, and was called after the local was gone.  It is
`E_CALLBACK_BORROWED_CAPTURE` now, as everywhere else.

**Borrowed fields of a caught error.**  `if c { size(e.tag); } size(e.tag)` aborted, with `c`
true or false: the fields were decoded at the first borrow, inside the branch.  They are
decoded at the start of the arm, or of the lambda that captured `e`, and live as long as it.

**Migration.**  Check lambdas that use a name declared twice around them: they read the
inner variable now.  After a `move` of the caught error, or a `rethrow` that is caught inside
the arm, do not `rethrow` or use it again.  A `captures(...)` list must name the catch binder if the body uses it
(`value used in closure body is not listed in captures(...)`).  No `.drift` file in the tree
needed a change.  The package format is unchanged, but a package built by an earlier 0.41.0
snapshot carries no identity for these binders: rebuild it.  No runtime boundary changed, so
`DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_lambda_uses_catch_binder.py` (compiled and run; also the
rejected uses and functions from a package) and the Valgrind lane over the same program,
`lang/tests/memcheck/test_lambda_uses_catch_binder.py`.

### An escaping callback cannot share a value that holds a reference

`captures(move x)` and `captures(copy x)` of a value that holds a reference were rejected
in a callback that is stored, returned or given to a thread (`E_ESCAPE_REF_CAPTURE`).
`captures(share x)` was not: both checks looked at `move` and `copy` captures only.  Safe
code could read a dead frame this way:

```drift
struct Pair { a: core.Arc<Int>, r: Optional<&Array<Int>> }
implement shareable.Share for Pair { pub fn share(self: &Pair) nothrow -> Pair { return Pair(a = self.a.clone(), r = self.r); } }
fn make() nothrow -> core.Callback0<Int> {
	val b = [42, 1, 2];
	val x = Pair(a = core.arc(1), r = Optional::Some(&b));
	return core.callback0(| | captures(share x) nothrow => { return first(x.r); });
}
```

The callback now gets the same error at the capture, also in the instance of a generic
function and of a template from a package.  An `Arc<Optional<&T>>` shared into
`conc.spawn` is rejected too.  A callback that is only called where it is made, or is
passed to a parameter that does not keep it, may still share such a value.

What counts for `share` is what the type stores (`TypeTable.stores_ref`).  A callback, a
function type or another interface that *takes* a reference stores none, so sharing an
`Arc<Router<&Request>>`, whose router holds only `Callback1<&Request, Int>` values, into a
callback works as before.  A type argument counts only if the type keeps a value of it; a raw
pointer does not count; `std.mem.RawBuffer<T>` and `std.mem.MaybeUninit<T>` count their `T`.
`move` and `copy` captures are judged as before, by `TypeTable.contains_ref`, which counts
every type argument.

**Migration.** If `captures(share x)` now reports `E_ESCAPE_REF_CAPTURE`, let the shared
value own its data: hold an `Arc<Config>` or `core.ConstArc<Config>` instead of a
`&Config`, or an index or a key into an owned collection.  A reference that the callback
needs only while it runs can be a parameter of the callback.

No runtime boundary changed, so `DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_share_capture_escape.py`,
`lang/tests/core/test_type_table_stores_ref.py`.

### A lambda that uses a value and a part of it takes it once

**LANGUAGE_BUG (valid program rejected).**  A lambda without a `captures(...)` list
that changed a part of a value and also used the whole was rejected, without a file
or a line:

```drift
(| | nothrow => { g.items = [1, 2]; return look(g); })()   // overlapping lambda captures are not supported with mutable or move captures
(| | nothrow => { val q = d.n; return q + eat(move d); })()   // the same
(| | nothrow => { c = 3; return get(c); })()               // lambda capture uses both shared and mutable access
(| | nothrow => { val q = look(g); return q + eat(move g); })()   // lambda capture mixes move and borrow/write uses
```

Capture discovery made a capture for the part and another for the whole, and
rejected a place that is borrowed and also changed or moved, whatever the order in
the body.  The uses of a value and of its parts are now one capture, of the widest
place that the body uses, in the mode that they need together (spec §22.2.1): by
move if the body moves it, else `&mut` if the body changes any part of it, else
`&`.  Whether the uses fit together is for the borrow check of the lambda body, with
the rules and messages of a named function: `val r = &g; g.n = 3; return r.n;` is
still an error (`cannot write to 'g' while it is borrowed`).  Parts that do not
overlap (`g.items` and `g.n`, without a use of `g`) stay separate captures.

A boxed lambda that reads a field and also uses the whole (`| | => a.n + a.m()`)
compiles too.  `--emit-package`, which discovers captures before type checking too, accepts the
same programs; it still refuses a lambda that captures only a field.

A lambda around a boxed one that changes a part of a Copy value and reads the whole
(`run(| | => { s.n = 2; val q = s; return q.n; })`) borrows the value like the boxed
lambda does, and no longer moves it.

**Positions.**  `lambda move captures of projections are not supported yet` and
`value used in closure body is not listed in captures(...)` had no position when the use was
a plain read.  They are reported at the use.

Migration: none for programs; only rejected programs are affected.  A tool that
matches the three messages above finds them no longer; a body that does break a rule
gets the message of the borrow check.  This replaces the migration note on `lambda capture
mixes move and borrow/write uses` in the section on nested bodies above.

Tests: `lang/tests/driver/test_lambda_part_and_whole_captures.py` (compiled and run; move
and borrow conflicts in the body and around it; a position; a package and its consumer),
`lang/tests/stage1/test_lambda_capture_merge.py` (the capture for each pair of uses) and
`lang/tests/memcheck/test_lambda_part_and_whole_captures.py` (the same program under Valgrind).
In `lang/tests/stage1/test_lambda_capture_discovery.py` the case that expected the overlap message is
now `test_capture_discovery_merges_overlapping_mutable_captures` and expects one `&mut` capture
(approved by the owner).

### A `pub` method and a trait bound do not depend on what the caller imports

**LANGUAGE_BUG (valid code rejected in a source build).**  `driftc` run on sources
answered two questions from the imports of the calling module.  A module that comes
from a package was always visible, so a deployed toolchain compiled the same
programs.

- `h.n.clone_deep()`, with a field `n: json.JsonNode` of an imported struct, was
  `method 'clone_deep' exists but is not visible here` unless the caller imported
  `std.json`.  A `pub` method is accessible outside its module (§7.0.1); no import
  is needed.  This holds for inherent and interface methods, for methods that a
  module implements for a type of another module, and for trait methods in scope
  whose impl is in the module of the type or of the trait.
- `lib.need(n)` with `require T is core.Copy` was `trait requirements not met`
  unless the caller imported `std.core`.  An impl in the module of the trait or of
  the type now counts for every caller, and so does an impl in a module that the
  declaring module imports.  Whether a value is `ConstShare` no longer depends on
  the import of its type's module either.

Private methods stay private.  A trait method still needs `use trait` (§5.6.1).
A `pub` method of a type that its module does not export is not visible outside
that module (§7.0.1), also when the caller got the value from another call and never
names the type, and in the qualified form `lib.Show::show(&x)`.  The error carries
the note `type 'T' is private to module 'M'`.
Before, such a call was accepted when the module was imported or came from a package.

**One error per cause.**  What uses the result of a rejected method call (a
constructor field, an argument of a function, method, interface or function value,
a borrow, an operator, an assignment such as `+=`, a `match`, a `for`, an `assert`, an element, an f-string
hole, an array index) no longer reports it again as a problem with the type
`Unknown`.  An error that the call has whatever that argument's type is, such as a
wrong number of arguments or of type arguments, is still reported, and so is an
error in another argument or in an index (`&x[b.other()]`).  A rejected
constructor with named fields no longer adds `keyword arguments are only supported
for constructors`.

**Migration.**  A call of a `pub` method on a value of a type that its module does not
export: export the type, or offer the operation on an exported type or as a function.
In a source build a call can become ambiguous when a module that the caller does not
import implements a `pub` method of the same name and parameters for the same type,
as it already was with packages: rename one of the two.

Two limits remain in a source build.  A module that nothing imports is not part of
the program, so its methods for a built-in type are not found (`byte_at` of
`String` is in `std.text`).  A trait impl in a module of its own, neither the
trait's nor the type's, still has to be imported by the caller, for a method call,
or by the caller or the module that declares the bound.

No runtime boundary changed: `DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_visibility_independent_of_imports.py` (compiled and
run with the stdlib as source and as a package; the errors, each reported once).

### The `require` clause of a struct of a package is enforced in the consumer (LANGUAGE_BUG)

A package declares `pub struct W<T> require T is shareable.Frozen { .. }`.  A program that
uses the package could build `W<Array<Int>>`; the same struct declared in that program was
rejected.  The clause was not written into the package, so the consumer had nothing to
check.  The `require` clauses of functions and of `implement` blocks were written and
enforced.

- **Now** the consumer rejects it as the single program does, with the same message and
  code, at the use in the consumer:
  `main.drift:3:39: error: requirement not satisfied: .. Array<Int> is std.core.shareable.Frozen (required by struct 'W') [E_REQUIREMENT_NOT_SATISFIED]`.
  This holds for a constructor call and for a struct named as the type of a parameter, of a
  result or of a `val`, for structs of the stdlib loaded as a package (`ConstArc`,
  `TokenStream`), and in a package that is built against another package.
- **Only structs** have such a clause.  The grammar has none for a variant or an interface.
  A struct inside a variant payload is checked where the struct is built.
- **A clause that names a trait the package does not export.**  The consumer did not know
  the trait and took every type for one that does not implement it: `fn f<T>(a: T) require
  T is Tag`, with a private `Tag`, could not be called from a consumer at all.  The package
  now carries the declaration of its private traits, for deciding such clauses.  The trait
  stays private: the consumer can neither import it nor call its methods.
- **A type parameter with the short name of a trait.**  In `struct W<Frozen> require Frozen is
  shareable.Frozen` the package lost the module of the trait and the consumer looked for a
  trait `Frozen` in the package's module; the same held for the clause of a function.  A
  qualified name in a package now keeps its module: only a bare name is a type parameter.
  The message for an unmet `not (..)` clause of a package's struct writes the parameter by its
  declared name (it wrote `T` for every one).
- **A type that belongs to no module is the same type everywhere.**  The implementation
  `implement Accepts<Array<Int>> for S` of a package did not meet the clause `T is
  Accepts<Array<Int>>` in the consumer, so `require not (..)` accepted `S`.  `Array`, `Fn`,
  `FnResult`, `Int32` and `Uint32` took the module that named them.  They have none now.  An
  implementation for such a type (`implement Mark for Array<Int>`) counts in every module,
  also without a package; before, only the module that declared it saw it.
- **A type alias in a clause or in an implementation stands for its target**, also when only
  one of the two uses the alias.  A package now records whether the function type behind an
  alias can throw: `pub type Handler = Fn(Int) nothrow -> Int` became a throwing function type
  in the consumer.
- **The orphan rule (spec 5.4) covers these types and aliases.**  `implement core.Destructible
  for Array<Int>` outside the package of the trait is `E-IMPL-ORPHAN`, as it was for `Int`; the
  same for `Fn`, `FnResult`, `Int32` and `Uint32`.  An alias of another package's type is no
  type of your own: `type Other = lib.Two; implement lib.Marked for Other` is rejected too.
- **Two implementations of a generic trait for one type** (`Into<Bool>` and `Into<Int>`) both
  count in a clause.  The second one was ignored when their methods had the same shape, and
  always when they came from a package.
- **A trait named `Self`** keeps its arguments in a package.
- **Positions.**  A constructor call through a module alias (`lib.W(..)`) keeps its source
  position, so an unmet clause of its struct names file, line and column, also when the
  modules are compiled together.  A call of a function through an alias still has none.
- **Package format: `payload_version` 4.**  The module payload has two new required lists,
  `struct_requires` and `private_traits`, and the target of a type alias has the throw mode of
  its function types.  Payload version 4 refuses every earlier package, with the message of
  `payload_refusal`: a compiler that reads version 3 ignores the lists
  and accepts what the declaring module rejects.  This also covers the origin summaries of
  the section on values that hold a reference: a version-3 package is refused whether it has
  them or not.  A version-4 package in which a list is missing, or an entry of a list cannot be
  read, is refused too.  There is no fallback.

**Migration.**  Every 0.41 package built before this change must be rebuilt with this
compiler.  A program that is now rejected used a package's struct with a type argument its
declaration excludes: use a type that meets the clause.  An implementation that is now an
orphan: declare a struct around the type and implement the trait for that.  No runtime
boundary changed, so `DRIFT_RT_ABI_VERSION` stays 23.

A generic function that builds `W<T>` for its own `T` without repeating the clause is
rejected when the instance is compiled, in the function's body.  A check-only run
(`--test-build-only`) does not report it, in one program and through a package alike.

Pinned by `lang/tests/driver/test_package_struct_requires.py`.

### An interface implementation of the program is seen by the generic functions of a package

**LANGUAGE_BUG: a reference kept by an implementation the package did not know was not reported (use after free).**
A package carries what a call of its generic functions does to references.  That was
computed when the package was built, with the interface implementations written by then:

```drift
// package acme.lib; the only implementation of Sink here keeps nothing
pub fn feed<T>(s: &mut Sink, h: &Handle, x: T) nothrow -> T { s.put(h); return move x; }

// the program
implement lib.Sink for Keeper { pub fn put(self: &mut Keeper, h: &lib.Handle) nothrow -> Void { self.h = h; } .. }
fn hold(s: &mut lib.Sink) nothrow -> Int { val h = lib.Handle(tag = 42); return lib.feed<type Int>(s, h, 0); }
```

`hold` compiled, and `s.tag()` after it read the dead frame.  It is now rejected at the
call: `cannot store a reference to 'h' through parameter 's': 'h' does not outlive the call`.

- When any function of a package, generic or not, calls a method with the name of a method
  that an interface implementation outside that package has (in the program or in another
  package), the compiler type-checks the generic functions of the packages again and
  computes what they do to references with every implementation of the program.  A generic
  function that reaches the method through another function is covered, whether that
  function is generic or not, also across packages.
- When the package function gives a local of its own to the method and the new
  implementation keeps it, the error is in the body of the package function, and the
  message ends with `(in a function of package 'acme.lib', with the interface
  implementations of this program)`.  As for a function that is not generic, it is
  reported whether or not the program calls the function.
- If the body of a package function cannot be type-checked in the program that uses it, a
  call of it is an error (`the program implements an interface that a package calls, and
  the body of the called package function '..' cannot be checked with that implementation`).
- **A call of an interface method named `call`** was judged as the call of a callback, in
  any program: `s.call(h)` with an implementation that keeps `h` was accepted.  It is
  now judged by the implementations, as for every other method name.
- A trait method that always throws (`fn throw_self(self: Self) throws;`) was dropped when
  the trait was read from a package, so a generic function that calls it on a type
  variable did not type-check against the package.  It is read now.

A program that implements no interface whose method names a package calls compiles as before.
Otherwise the second check costs time: about 1.5 s for all generic functions of the stdlib
package (measured on one machine).

A trait method called on a type variable (`require T is Put`) is covered by the section on
trait implementations below.

**Migration.** Code that is now rejected kept a reference past its referent; let the
implementation keep an owned value, or pass it something that lives as long as the
interface value does.  The package format is unchanged, so neither `PAYLOAD_VERSION` nor
`DRIFT_RT_ABI_VERSION` changes, and packages need no rebuild.

Tests: `lang/tests/driver/test_package_interface_implementations.py`.

### A local callback keeps what it borrows borrowed

**LANGUAGE_BUG (use after move from safe code).**  A boxed lambda without a `captures(...)`
list borrows the value it calls a method on, passes to a `&T` parameter, or writes
(§22.2.1).  Such a callback cannot leave the function, but nothing kept the value alive or
unchanged while the callback was still to be called:

```drift
val d = mk(4);
val cb = core.callback0(| | nothrow => d.s.byte_length());
val a = eat(move d);
return a * 10 + cb.call();
```

This compiled and aborted in `cb.call()` (`String tombstone observed`).  It is
`cannot move 'd' while borrowed` now.  A binding that holds a callback is treated like one
that holds a reference: from where the callback is made to its last use, what the lambda
borrows is borrowed.

- **Shared borrow** (the lambda only looks): the value cannot be moved, written
  (`cannot write to 'c' while it is borrowed`) or borrowed `&mut` (`xs.push(..)`:
  `cannot take mutable borrow while borrow active on 'xs'`).  Reading it, and a second
  callback that only looks, are fine.
- **Exclusive borrow** (the lambda writes): the value cannot be read, borrowed or captured
  by a second callback either (`cannot read 'c' while it is mutably borrowed`).
- **Made after the move**: `cannot borrow from moved or uninitialized 'd'`, as for the same
  lambda passed straight to a function.
- **Captured references**: with `val p = &d;`, a callback that uses `p` keeps `d` borrowed
  after the last use of `p` itself.
- **Writes through a `&mut` reference that the callback took.**  A boxed lambda that uses
  `p: &mut T` as a whole (`*p`, `peek(p)`) moves `p` into the callback.  A plain assignment
  through `p` after that (`*p = 3`, `p.n = 3`, `p[0] = 3`) compiled to a store through a null
  pointer, also after the callback's last use and after `run(| | => *p)`.  It is
  `use after move of 'p'` now, as reading `*p` and `*p += 3` were.  Those two were accepted
  as well when `*p` had been assigned before the callback took `p`; no longer.
- **In one call**: `run_with(| | => d.s.byte_length(), eat(move d))` is rejected too, for
  functions, methods and `core.callback1(..).call(..)`.

The rules for where a callback may go are unchanged.

**Migration.**  Call the callback for the last time before the move or the write, in a
statement of its own (`val k = cb.call(); return k + eat(move d);`: a borrow lasts to the end
of the statement, as for a reference), or make the callback after it.  To let the callback
outlive the value, give it its own: `captures(move d)`, `captures(copy x)` or
`captures(share a)`.  Write through a `&mut` reference before a callback takes it, or bind
the reference again.  A callback that is never called keeps its borrows to the end of its
scope, as an unused reference does; a name that starts with `_` does not.
No `.drift` file in the tree needed a change.

**Not covered.**  A captured struct or array that holds a reference (`captures(move w)` with
an `Optional<&D>` field in `w`) takes no loan, as such a value takes none outside a lambda
either.  `core.callback3` to `callback6` still reject a lambda that borrows anything but a
caught error.

No runtime boundary or package format changed, so `DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_local_callback_borrow_loans.py` (rejected uses; valid ones
compiled and run) and the Valgrind lane over the same program,
`lang/tests/memcheck/test_local_callback_borrow_loans.py`.

### A trait method signature names types through the import aliases of its module

**LANGUAGE_BUG.**  With `import std.core as core`, this was rejected:

```drift
trait Mk { fn mk(self: Self) nothrow -> core.Callback0<Int> }
implement Mk for W { fn mk(self: W) nothrow -> core.Callback0<Int> { ... } }
```

with `E_TRAIT_METHOD_RETURN_MISMATCH`, "expects core.Callback0<Int> but got
std.core.Callback0<Int>", and a call of the method had a result type `main.Callback0<Int>`
that does not exist.  Aliases were resolved in function and implementation signatures and in
the `require` clause of a trait, but not in the signatures of its methods.  They are now, for
return and parameter types and for type arguments (`Array<core.X>`, `&core.X`), always with
the aliases of the module that declares the trait.  This covers a call through a type
parameter bounded by the trait, and a trait from another module or package.

The check of an implementation against its trait also read an unqualified type argument of an
imported generic in the generic's module: in `trait Echo { fn echo(self: &Self) nothrow -> l.Box<S> }`
it took `S` for `l.S` when `l` has a type of that name.  `S` is the type of the trait's module,
as in any other signature.

**Migration.**  A type in a trait method signature that its module does not export, or an
unknown alias, is an error at the trait now, also when nothing implements the trait; it was
accepted silently.  A package that exports a trait with an aliased type in a method signature
recorded the wrong module for that type: rebuild it.  The package format is unchanged, and no runtime boundary changed, so
`DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_trait_method_alias_types.py` (compiled and run; also the
rejected signatures).

### Throwing a named error needs `move`

**LANGUAGE_BUG, with an approved spec change (§14.3.2; §§1.3, 10.4, 14, 14.1, 14.5.2, 21.4 and the grammar follow).**
`throw e;` moved a non-Copy error although nothing in the source said so, and
`throw move e;` did not parse.  A throw now follows the rule of a return:

- `throw E(...);` throws a fresh value, as before.
- `throw move e;` transfers a named error: a local, a parameter, a catch binder, a
  binder of a by-value `match` arm, or an error that a closure owns.  `e` is unusable
  afterwards, in a handler too and also when its type is `Copy`.
- `throw e;` duplicates a `Copy` error and leaves `e` usable.  An error that is
  `ConstShare` and not `Copy` is accepted in the same way and is duplicated with
  `const_share()`: where §14.3.2 asks for `Copy`, §4.3 applies.  An error whose fields
  are all scalars and strings derives `ConstShare`, so its bare name is accepted in a
  module that imports `std.core` (without that import no type is seen as `ConstShare`,
  as for every other duplicate).  For any other error, such as one with an array, it is
  an error:
  `cannot copy 'e': type 'TagErr' is not Copy (use move e)`.  A caught error has the
  type `Error`, which is neither, whatever event it carries.
- A borrow, a field (`throw h.cached;`) and any other expression are rejected.
  `rethrow;` is unchanged.

A binding called `error` can be thrown in both forms.  The compiler no longer adds a
move of its own; the generated `throw_self` is `throw move self;`.

Seven defects stood in the way in closures and are fixed with it:

- A closure in a `catch` arm captured an outer variable with the name of the arm's
  binder, or none: `unknown name 'e'` without a capture list, and a package build
  rejected `captures(move e)`.  The binder now has its identity before the arm is
  lowered.  (This was listed as "not fixed" under "Every binding has a slot of its
  own".)
- A closure without a capture list used the outermost of several variables with one
  name.  It uses the innermost.
- A closure that is the value of a `match` arm did not see the locals of that arm.
- A closure that used a capture inside an entry of a map literal was rejected
  (`use of uninitialized 'e'`) or stopped the compiler (`missing binding_id for local
  read`).
- A closure could declare a local with the name of an explicit capture in the `catch`
  arm of an expression-form `try`, and a local or a catch binder with that name in an
  entry of a map literal.  §22.2.2 makes it an error, and it now is one there too:
  `capture name 'e' collides with a local binding`.
- The same error was reported for a local or a binder of a closure *nested* in the one
  that has the capture.  The nested closure is a scope of its own, so such a name is
  accepted; only the nested closure's own captures count for it.
- Moving a caught `Error` into an immediate closure stopped the compiler with
  `tombstone unsupported for ERROR`.

**Migration.**  Source change needed.  List every throw of a name:

`rg -n -U -g '*.drift' '\bthrow\s+[A-Za-z_][\w.]*\s*;'`

| Site | Write |
|---|---|
| `throw e;` with a caught, matched, local or parameter error that is neither `Copy` nor `ConstShare` | `throw move e;` |
| `throw e;` with a `Copy` or `ConstShare` error | nothing, or `throw move e;` if `e` is not used again |
| a local or catch binder inside `captures(... e)` that is called `e` as well | another name for the local |

The compiler reports every site that must change.  No runtime boundary changed, so
`DRIFT_RT_ABI_VERSION` stays 23.

**Package format: `payload_version` 4.**  This replaces the version 3 described above.
In a version-3 payload a bare `throw e` is a marked move (`HThrow.bare_name`); without
the mark, which is gone, it would read as `throw move e`.  The compiler reads version 4
only and refuses any other with the message to rebuild the package.  Rebuild every
package, including those built with an earlier 0.41.0 development compiler.

Tests: `lang/tests/driver/test_throw_move_named_error.py`,
`lang/tests/parser/test_throw_operand_syntax.py`,
`lang/tests/stage1/test_throw_operand_lowering.py`,
`lang/tests/memcheck/test_throw_move_named_error.py` and the e2e cases
`throw_move_named_error`, `throw_move_captured_error` and `throw_const_share_error`.
Existing tests that threw a non-Copy error by its bare name now write `throw move e`;
what they expect is unchanged.  `stage1/test_ast_to_hir_try_throw.py` pins a bare name
as a read and an explicit `move` as the move.  The tests that pin the payload version
(`driver/test_package_payload_version.py`, `driver/test_driftc_package_v0.py`,
`packages/test_package_v0_determinism.py`) have 4, and version 3 is among the refused.

### An `Arc` can no longer hold a reference

**LANGUAGE_BUG: safe code could read freed memory through shared storage.**  An `Arc` can
outlive any one scope and its owners see each other's writes.  A reference that one owner
put in could be read by another after its referent was gone, and nothing tied the two
handles together:

```drift
var halves = conc.channel<type Optional<&Array<Int>>>();
var rx = halves.take_receiver();
{ val tx = halves.take_sender(); val b = [42, 1, 2]; val _ = tx.send(Optional::Some(&b)); }
match rx.recv() { .. }		// read `b` after it was destroyed: abort (rc 134)
```

The value in shared storage must now be `Unborrowed` (spec §5.14.1, §5.10.1): it stores
no reference.  All of these report `E_SHARED_HOLDS_REFERENCE`:

- **`Arc<T>` and `ConstArc<T>`**, wherever the type appears, also inside another type:
  `Sender`, `Receiver`, `VirtualThread`, `Future`, a struct of the program or of a
  package.  The message names the library type and leads to the reference:
  `'ChannelHalves<Optional<&Array<Int>>>' keeps its value in shared storage (Arc), and that value holds a reference: Optional<&Array<Int>> -> &Array<Int>. Shared storage can outlive the scope the reference points into. Keep the owned value there (Array<Int>, or Arc<Array<Int>>), or an index or a key`,
  `'Arc<Slot>' cannot hold a reference: Slot -> field 'v' -> Optional<&Array<Int>> -> &Array<Int>. ..`.
- **`std.runtime`'s `type_box<T>` and `set<T>` of the global and the thread registry**,
  which hide the type of what they keep.
- **An interface value made from a value that stores a reference** (spec §6.9).  Its type
  does not show the reference, so it does not escape: it may be used where it is made,
  moved to another local, borrowed, and passed to a parameter that does not keep it, but
  not returned or stored.  The error is at the conversion.  A parameter of an interface
  type is known not to keep its argument if the function only calls its methods, moves it
  to a local, borrows it, or passes it on to such a parameter; an interface method called
  through an interface value, a function value and a constructor keep it.
- **`&mut Concrete` passed for a `&mut Interface` parameter that lets the value out**, by
  `mem.replace` for example.  The argument becomes a view of the caller's storage, so this
  read freed memory whatever `Concrete` stores.  A parameter that only calls methods takes
  such a view as before.

The analysis that tells whether a function keeps a callback parameter now sees one kept
in a map literal, in an `assert` or in an f-string hole.  Before, such a function was
taken not to keep it, and a callback that captured a reference by `copy` could be handed
to it.

What a type only *names* does not count.  A callback, a function type or an interface
whose parameters are references stores none, so an `Arc<App>` whose `App` holds
`Callback2<&Request, &mut Context, R>` values works as before, and so does
`Arc<Router<&Request>>` with only callbacks inside.  A raw pointer does not count;
`std.mem.RawBuffer<T>` and `std.mem.MaybeUninit<T>` count their `T`.  `MutexGuard`,
`JsonCursor` and the borrowing iterators hold a reference.  The test is the one that
`captures(share x)` uses (`TypeTable.stores_ref`).

Where it is checked (`lang/driftc/stage1/shared_storage.py`): the signatures and bodies of
functions as written; the declarations, so that an unused struct field, variant field or
interface method signature is an error too and a package that declares one is not written;
and each instance of a generic function, where the error is in the generic function and
notes lead to the call.  One error per distinct `Arc` type in a function: a
type with several gets one for each, as in `'Arc<Optional<&Int>>' in 'Pair<&Int>' cannot
hold a reference: Optional<&Int> -> &Int`.  The check runs after the capture checks and the return and store rules, on a program that both accept, so
those keep their messages (a `share` capture of an `Arc<Optional<&T>>` in a spawned
callback is still `E_ESCAPE_REF_CAPTURE`).  Two errors of the type checker come first as
well: `core.const_arc(v)` of a value with a reference is "not `Frozen`", and a struct with
a direct `&T` field given to a registry is the
`borrowed aggregate argument cannot flow through retaining parameter` error.  For
`core.arc(view)` and `type_box(view)` the new error replaces that one.

No `require` clause was added to `Arc`: generic code that makes an `Arc<T>` needs no
change, and the package format is the same.  `Unborrowed` cannot be written in a
`require` clause yet.

**Migration.**  `Arc<T>` and the types built on it (`Sender`, `Receiver`,
`VirtualThread`, `Future`), `type_box` and the global and thread registries reject a `T`
that contains a `&` anywhere inside.  Callbacks that *take* references are not affected.
An interface value made from a struct that holds a reference can no longer be returned or
stored, nor can one be taken out of a `&mut Interface` parameter that was given a `&mut`
to a concrete value.  If you get `E_SHARED_HOLDS_REFERENCE`, share the owned value (`Arc<Config>` or
`ConstArc<Config>` instead of a `&Config` field), send it with `move`, or keep an index or
a key.  A program that was sound because the `Arc` never left the scope of the referent is
rejected as well; so is an `Arc` that holds a reference to an entry of the global
registry, although such an entry is never removed: register an `Arc<Cfg>` and share that.
Nothing in this repository had to change.

**Not covered.**  A type alias or a trait method signature that names such an `Arc` and
that nothing uses is accepted; a function that uses it, or implements the method, is
rejected.  Unsafe code that keeps values behind a raw pointer must itself see to it that
they do not outlive what they borrow from.  A function that gets `&Concrete`, passes it
for a `&Interface` parameter and returns the `&Interface` it gets back returns a reference
to a temporary view: accepted, as before this change, and it crashes.

Refactor-triggers scan (`doc/refactor_triggers.md`): no entry fires.  The nearest,
"Consolidate borrow-checker walkers", is about the walkers of `borrow_checker_pass.py`;
the new rule judges types and has no walker there.

No runtime boundary changed, so `DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_shared_storage_holds_no_reference.py` (rejected programs,
accepted ones compiled and run, generic instances, packages),
`lang/tests/stage1/test_shared_storage.py` (each kind of type) and the Valgrind lane over
accepted programs, `lang/tests/memcheck/test_shared_storage_holds_no_reference.py`.

### `self` is checked for use after move like any other name

**LANGUAGE_BUG (use after move from safe code).**  The borrow checker took every place
rooted in a binding named `self` for valid, whatever had happened to it.  A method could
move its receiver and go on using it:

```drift
implement D { pub fn twice(self: D) nothrow -> Int { val a = eat(move self); return a * 10 + self.s.byte_length(); } }
```

This compiled and aborted (`String tombstone observed`).  It is
`cannot borrow from moved or uninitialized 'self'` now, or `use after move of 'self'` where
the later use is a read, a write or a second move: the errors that a parameter of any other
name always got.  The name has no special meaning to the check any more; `self` starts out
initialized because it is a parameter, or because a lambda captured it.

- **By-value receiver**: any use after `move self`, on every path that can reach it (a loop,
  a `catch` arm, one side of an `if`), and in a lambda body that owns `self`.
- **Reference receiver**: a boxed lambda without a `captures(...)` list that uses `self` as a
  whole (`run(| | => peek(self))`, `inc(self)`) moves the reference into the callback, for
  `&self` as for `&mut self`.  A later `self.n`, `self.n = 3` or a second such lambda went
  through an emptied reference and crashed; it is `use after move of 'self'`.
- **Names of module constants**: a local or parameter with the name of a `const` of the same
  module was exempt in the same way, and is checked now.

**Migration.**  Use `self` before the move, or assign it again (`var self: D`) first.  For a
`&self` method that uses `self` after a boxed lambda did, write
`captures(copy self)` in the lambda.  For `&mut self`, do what needs `self` before the
callback takes it, or use an immediately invoked lambda, which only borrows it.
No `.drift` file in the tree needed a change.

No runtime boundary or package format changed, so `DRIFT_RT_ABI_VERSION` stays 23 and
`PAYLOAD_VERSION` stays 4.

Tests: `lang/tests/driver/test_use_after_move_of_self.py` (rejected uses, each beside the
same code with another name; valid ones compiled and run) and the Valgrind lane over the
same program, `lang/tests/memcheck/test_use_after_move_of_self.py`.

### An interface method signature names types through the import aliases of its module

**LANGUAGE_BUG.**  With `import std.core as core`, this was rejected in a module that also
declares a type `Callback0`:

```drift
pub interface Mk { fn mk(self: &Self) nothrow -> core.Callback0<Int> }
```

The alias in an interface method signature was not resolved and then dropped, so the return
type was read as an unqualified `Callback0`: a call had the type `main.Callback0<Int>`, or the
implementation was rejected with `E_INTERFACE_METHOD_RETURN_MISMATCH` or
`E_INTERFACE_METHOD_PARAM_MISMATCH`.  The same happened when two other modules both have a
type of that name.  Aliases are now resolved as in functions and trait methods, for return and
parameter types and for type arguments, always with the aliases of the module that declares
the interface, also for an interface from another module or package.

**An unqualified name is a type of the interface's own module, or of the type prelude**
(spec §3.4, §7.1: an import binds a module, not its types).  An interface method accepted
`P` for `l.P` when no type `P` was declared in its module, and picked one when several modules
have it.  Functions, trait methods and fields of structs that are not generic never did.

**Migration.**
- A qualified type in an interface method signature that its module does not export, or an unknown
  alias, is an error at the type now, as in a function: "module 'std.core' does not export type
  'Nope'".  It was reported without a position, or not at all for a parameter.
- An unqualified type of another module in an interface method signature no longer matches: the
  implementation is rejected with one of the two codes above.  Write `l.P`.
- A package that exports an interface with an aliased type in a method signature may have recorded no
  module for that type: rebuild it.  The package format is unchanged, and no runtime boundary changed,
  so `DRIFT_RT_ABI_VERSION` stays 23.

**Not covered.**
- The parent of an interface from another module (`interface J : l.I`) is still rejected
  ("unknown nominal type").
- An unqualified type name that nothing declares is still not reported at the signature, in
  functions, traits and interfaces alike.

Tests: `lang/tests/driver/test_interface_method_alias_types.py` (compiled and run, also with
the interface from a package; also the rejected signatures).

### `std.runtime.ScopeGuard` borrows its stack and cannot outlive it

**LANGUAGE_BUG (memory safety).**  `ScopedStack.push` is a safe call, but the
`ScopeGuard<T>` it returned kept a raw pointer to the stack.  The compiler does
not treat a raw pointer as a borrow, so a guard could be returned, stored,
captured or handed out of a block past its stack, and its destructor then popped
a stack that no longer existed (a guard kept in the thread registry crashed with
signal 11).

`ScopeGuard<T>` now holds a `&mut ScopedStack<T>`.  The existing rules for values
that hold a reference apply to it, with no new syntax and no change to the
compiler: every such escape is a compile error, for example
`cannot store a reference to 'st' in 'o': 'st' does not live as long as 'o'`.

The guard has new methods, so a scope can use the stack through its guard:
`push` (a nested scope), `peek`, `peek_mut` and `depth`.

**Not covered.**  A reference inside a struct still takes no loan, and a guard is
now such a struct.  Moving the stack away while a guard is alive is accepted, and
so is a reference taken with `st.peek()` or `g.peek()` inside a scope and read
after the guard has popped the entry.  Using the stack directly while a guard is
alive (`st.push(..)`, `st.depth()`) also still compiles.

**Migration.**  Code that keeps the guard within the life of its stack needs no
change, including a function that takes `&mut ScopedStack<T>` and returns the
guard, and a stack kept in a registry.  Code that is now rejected used the guard
after its stack: declare the stack in the scope that keeps the guard or in one
around it, or pass it in as `&mut ScopedStack<T>`.  In new code prefer the
guard's own methods to the stack's while the guard is alive (`g.push(v)`,
`g.depth()`): the direct calls conflict with the guard's borrow and will be
rejected when references in structs take loans.  No in-tree caller changed.
`DRIFT_RT_ABI_VERSION` stays 23.

Tests: `lang/tests/driver/test_scope_guard_borrows_stack.py` and the e2e case
`scope_guard_nested_push`.

### std.io: every handle of a file shares one closed state, and a dropped file is closed

`io.configure_file` is documented to return a handle that shares the descriptor and the
closed state of its `File`, but each handle had a closed state of its own.  After one
handle was closed, the others still counted as open: their reads, writes and closes went
to whatever file had received the same descriptor number since.  A `File` comes only
from `file_from_fd`, which test builds alone export, so released programs could not
reach this part.

The handles share one owner of the descriptor now.  Closing any of them closes the file
for all: reads and writes on the others fail with `"errno"` / EBADF, also a read that is
waiting for a pipe, and a second `close` returns `Ok` whichever handle it is called on.
A close waits, within its timeout, for a system call or pool job that another handle has
begun, so an operation can never reach a file that was given the same number.

**Behavior changes (`std.io`, all users).**

- A file that was opened with `file_builder(..).build()` and never closed kept its
  descriptor until the process ended, although the documentation said that it is closed
  when the file is dropped.  It is closed now when the last handle is dropped.  The drop
  never waits: a worker of the blocking pool closes a regular file soon after, also when the
  pool's queue is full, on a cancelled virtual thread, or while the process exits (it waits
  up to 2 s for workers that are stuck in a filesystem call).  An error of that close is lost.
- After a `close` that returned `"saturated"` the file counts as closed (reads fail with
  EBADF); before, it was open again.  Calling `close` again still releases the descriptor,
  and so does dropping the file.
- A `close` no longer fails for lack of memory (`"errno"` / ENOMEM, which lost the
  descriptor): what it needs, a pool worker included, is there when the file is opened, and
  `build()` fails with that error instead.  `file_from_fd` (test builds only) then returns a
  closed `File` and leaves the descriptor, unchanged, to the caller, who must close it.  The
  new `file_took_fd` (test builds only) tells whether the file took the descriptor.
- `ConfiguredInputStream` is no longer `Copy`.  A stream made from a file
  (`configured_input_from_file`, test builds only) shares the ownership of the file: it
  keeps the file open, and its reads see a close.  It read by descriptor number before.

**Migration.**

| Rejected | Write |
|---|---|
| `val b = a;` and then using `a`, with `a: ConfiguredInputStream` | pass `&ConfiguredInputStream`, or call `build()` on the builder again |

Call `close` where its error matters, as before.

**ABI 24: every artifact built against ABI 23 must be rebuilt.**  The runtime takes over the
last close of a file: `drift_fs_file_op` has a new operation, RELEASE, which moves the
ownership of a descriptor to the runtime, and an open reserves the job that will close its
descriptor.  A runtime of ABI 23 refuses RELEASE and the descriptor would leak, so
`DRIFT_RT_ABI_VERSION` goes from 23 to 24 and the link stamp rejects a mix of the two in both
directions.  The sections of this entry that say it stays 23 speak of their own change.

The blocking pool counts these closes apart from its queue of 64 jobs, whose limit and
`"saturated"` error are unchanged.  There are never more of them than open descriptors.  At
exit the workers stay until every executor has stopped, so a file dropped by the executor
shutdown is not closed on a carrier either.

A wait on a descriptor (`std.io`, `std.net`) that finds no memory for its timer no longer parks
without one: it lets the other virtual threads run and tries again, so a read whose place in the
reactor another read took still sees the close.  A virtual thread that is woken no longer needs
memory for its entry in the run queue; without memory the wake was lost.

Tests: `lang/tests/driver/test_std_io_file_shared_close.py`,
`lang/tests/driver/test_fs_abandoned_open.py`,
`lang/tests/driver/test_abi_version_stamp.py`,
`lang/tests/memcheck/test_std_io_file_shared_close_memcheck.py`.

### A value with a destructor cannot reach a local that is destroyed before it

**LANGUAGE_BUG: a destructor read a local of its own scope that was already destroyed (use
after free in safe code).**  The locals of a scope are destroyed in reverse order of
declaration.  In `var g = Guard(a = &a); val b = [42, 1, 2]; g.a = &b;`, where `Guard` has a
destructor that reads `self.a`, `b` is destroyed first and the destructor of `g` then read
the freed array.  The store rule of the origin analysis compared scopes only, so a referent
in the scope of the variable counted as living long enough.

- **Rule.**  Everything that a variable or temporary with a destructor that can read a
  reference reaches must outlive it, also what it reaches through other variables.  Of two
  locals of one scope, the one declared first lives longer; a temporary counts from its
  expression to the end of the block.  The store of the later one is rejected:
  `cannot store a reference to 'b' in 'g': 'b' does not live as long as 'g'`, or, when the
  variable written to is only on the way (`var r = &a; val f = Far(r = &r); val b = ..; r = &b;`),
  `cannot store a reference to 'b' in 'r': 'f' has a destructor that can read it through 'r', and 'b' does not live as long as 'f'`.
- A type counts when it, or a field, arm or element of it at any depth, has a destructor and
  can hold a reference.  An interface value and a value whose type is a type variable hide
  what they hold: they count.
- **Without such a destructor the store stays valid**: `var r = &a; val b = ..; r = &b;`
  compiles.  Once `b` is destroyed no statement of the scope runs any more, only destructors.
- It holds for an assignment to the variable or to a part of it, a store made by a callee, a
  method or a lambda, the binder of a `match` arm and a local of the arm, and parameters:
  they are declared in order, before every local (`fn f(var g: Guard, b: Array<Int>) { g.a = &b; }`
  read `b` after it was gone); and for every way out of the scope (its end, `return`,
  `throw`, `break`, `continue`).
- **`std.runtime.ScopeGuard<T>`.**  A guard reads its stack through a raw pointer when it is
  destroyed.  Safe code may not store a guard in a place that lives longer than the local the
  stack is in: a variable declared before that local or in an outer scope (first message), or
  anything reached through a parameter
  (`cannot store a reference to 't' through parameter 'o': 't' does not outlive the call`).
  The stack may be the local itself or a part of it (a field, an arm, an element, a value a
  container owns).  The guard may be stored on its own, in another value or container, behind
  an interface value or a callback, by a callee or by a lambda.  The same holds for any type
  with a destructor and a `Ptr<X>`, for a local that is or owns an `X`; `unsafe` code vouches
  for the raw pointers it stores itself.
- **A value that refers to itself.**  A value is moved out of its place before its destructor
  runs.  `s.g.a = &s.arr;`, where `s.g` is a `Guard`, made the destructor read what was left
  in the place.  Rejected when destroying the value can read the reference:
  `cannot store a reference to 's' in 's': 's' has a destructor that can read the reference, and it runs after the value has left its place`.
- **A temporary with a destructor that outlives the block of its referent.**  A temporary made
  by the value of a `catch` arm or of an `unsafe` expression lives on in the surrounding
  scope.  In `try f() catch { val a = ..; keep(o, Guard(a = &a)) }` the destructor of the
  `Guard` temporary read `a` after the block had ended.  Rejected at the temporary:
  `this temporary holds a reference to 'a', which does not live as long as the temporary, and has a destructor that can read it`.
  A temporary without such a destructor stays valid there.
- **A lambda that stores one captured variable in another.**  Whether the one outlives the
  other was not checked at all, also for different scopes:
  `var r = &a; if c { val b = ..; (| | captures(&mut r, &b) => { r = &b; return 0; })(); }`
  left `r` dangling.  The place that calls the lambda now applies the store rule to the two
  variables.  A variable captured by value (`captures(&mut r, move b)`) is storage of the
  closure and ends with it: a reference to it stored in a variable of the enclosing function
  is rejected inside the lambda.  The result of a method called on a variable captured by
  borrow (`r = b.view();`) counts as a reference to that variable; it was not seen before.
- Pinned by `lang/tests/driver/test_store_declaration_order.py` (each rejected shape with its
  message and position, valid companions compiled and run).

**Not covered.**
- A `std.runtime.ScopeGuard<T>` that outlives its stack without a store: it is returned
  (`return s.push(x);`), it is the value of a block the stack is local to
  (`val g = unsafe { var s = ..; s.push(x) };`, the same for a `match` or `catch` arm), or the
  stack is moved away or destroyed while the guard is alive.  The raw pointer is not a borrow.
  See the item on borrowed views under "A value that holds a reference cannot be returned or
  stored past its referent".
- Raw pointers in other types with a destructor: a `Ptr<Byte>` does not say what it points at
  and is not held against the local.  Behind an interface value, a callback or a type variable
  the local must have the pointee type inside it by value: a guard of a stack that a container
  or a shared handle owns, and a pointer to a scalar, are accepted there.
- The rule is not flow-sensitive and does not follow moves: a variable that is moved away or
  re-pointed before the scope ends is judged like one that is not, and a `match` on a
  temporary keeps the temporary to the end of the block.  A value is one place: a
  reference from one field to another counts as a reference to the value itself.
- A generic function that does this with a value of type-variable type is rejected for every
  type argument that holds a reference, also one without a destructor: its summary does not
  tell them apart.

**Migration.**  Declare the referent before the variable that has the destructor
(`val b = ..;` above `var g = ..;`; bind a temporary to a `val` first).  No in-tree Drift
source needed a change.  A package needs a rebuild only if it does not compile any more; the
payload format and the runtime boundary are unchanged (ABI 23).

### An interface can extend an interface of another module

**LANGUAGE_BUG (valid code rejected).**  With `import z as q`, this failed with "unknown
nominal type main:I (INTERFACE)":

```drift
pub interface J : q.I { fn j(self: &Self) nothrow -> Int }
```

The alias of the parent was dropped and the parent looked up in the module of `J`.  A parent
also had to be declared before its child, so one that stood later in the same module was
rejected too.  A parent can now be in any module of the program or of a package, wherever it is
declared, and be generic (`q.I<Int>`, `interface K<A, B> : q.I<B>`).  A package whose interface
extends one of a module that comes later in name order can be imported.

**Diagnostics.**
- A parent that its module does not export, a trait as a parent, and an unknown alias are
  reported at the parent, as in a function signature: "module 'z' does not export type 'I'".
- An inheritance cycle inside a module is reported as "interface inheritance cycle detected" at
  each interface in it, not as an unknown type.
- Errors in the declarations of structs, variants and interfaces are reported for all modules at
  once; before, the first module with one ended the build.

No migration is needed.  This changes neither the package format nor the ABI.

**Not covered.**
- With `M : I`, `L : I` and `J : M, L`, a `J` converted to `M` still runs the wrong method when a
  method of `I` is called on it.  Call the method on the `J`, or convert the `J` to `I` directly.
- An implementation of a generic interface (`implement I<Int> for W`) is still not checked
  against the interface.

Tests: `lang/tests/driver/test_interface_parent_from_another_module.py` (compiled and run, also
with parents from packages and from the standard library; also the rejected parents).

### A `return` after a constant condition is not lost when a `match` follows

**LANGUAGE_BUG (wrong result, no diagnostic).**  Reported by another team (hi5 thread 035) in this
shape, which gave 2 and not 3:

```drift
fn check(x: Optional<Int>) nothrow -> Int {
	if true { return 3; }
	match x {
		Some(v) => { return 2; },
		default => { return 1; }
	}
}
```

Releases 0.38.0 through 0.40.0 have it, and possibly earlier ones.

For `if true` and `if false` the compiler emits the taken branch only, in the block that it is
building.  If that branch returns, the block is complete, but the statements after the `if` were
still compiled into it, and the first one that splits control flow replaced the `return` by its own
jump.  The condition is not the cause: a plain `return 3;`, or a `{ return 3; }` block, with a
`match` after it was lost in the same way.  So was a `throw`, a `rethrow`, a `break` (the loop
did not end) and a `continue`, and what followed could also be a ternary, `and` / `or`, `assert`,
`try .. catch` or a call that can throw.  In some programs the statements that ran by mistake read
a value that was already destroyed, and the program was stopped.

The same loss happened inside one `return` whose value is Void: in
`return unsafe { if true { throw Stop(); } core.void_value() };` the error was lost and the function
returned normally, also inside a `try`, whose `catch` did not run.  With `Result::Ok(..)` around
the `unsafe` block, a `return` in the block was lost too.

A statement after a completed one is no longer compiled into the function.  It is type-checked and
borrow-checked as before.  `if 1 == 1 { .. }` and a condition in a local were always correct.

**Migration.**  None in the source.  Rebuild a program that has such code: what runs changes to
what the source says.

Tests: `lang/tests/driver/test_unreachable_after_constant_if.py`.

### An interface value that holds a reference can be lent to a generic function of a package

**LANGUAGE_BUG: valid programs were rejected.**  An interface value made from a value that
stores a reference may be "passed to a parameter that does not keep it" (spec §6.9).  When
the parameter was one of a generic function or method of a package, it was always taken to
keep its argument:

```drift
// package acme.lib
pub fn feed<T>(s: &mut Sink, h: &Handle, x: T) nothrow -> T { s.put(h); return move x; }

// the program; Keeper has a field `h: &lib.Handle`
val k = Keeper(h = &a);
var s: lib.Sink = move k;		// E_SHARED_HOLDS_REFERENCE: `s` leaves the scope it is made in
val z = lib.feed<type Int>(s, b, 0);
```

The same functions in one module were accepted.  The rule reads the body of the function
that gets the value, and the program has no typed body of a generic function of a package.
The compiler now type-checks that body when the rule asks for it, so package functions are
judged as the functions of the program are.  The cases that were wrong:

- the call itself, by value, by `&mut`, and with `&mut Concrete` for a `&mut Interface`;
- a call through any other function, of the program or of a package;
- a value made in an instance of a generic function of the program and lent through a function
  that is not generic;
- a package that makes such a value and calls another package: it could not be built.

A package function that stores the value, captures it in a callback that it stores, takes it
out through `&mut`, hands it back or sends it through a channel is rejected as before.  So
is one whose body cannot be type-checked in the program that uses it.

Only programs that were rejected change, so there is nothing to migrate.  The package
format is unchanged (`PAYLOAD_VERSION` stays 5) and packages need no rebuild; no runtime
boundary changed (`DRIFT_RT_ABI_VERSION`).

Refactor-triggers scan (`doc/refactor_triggers.md`): no entry fires.

Tests: `lang/tests/driver/test_package_function_borrows_interface_value.py`,
`lang/tests/driver/test_package_interface_implementations.py`.

### A local with the name of a constant is the local

**LANGUAGE_BUG (silent wrong value).**  With `const n: Int = 3;` in the module, this returned 3
for every argument:

```drift
fn f(n: Int) nothrow -> Int { return n; }
```

The type checker resolved the name to the parameter, but lowering looked it up among the
constants first.  With another type for the local the compiler crashed.  A name that is bound in
the function (a parameter, a `val`, `var` or block `const`, a `match`, `for` or `catch` binder, a
lambda parameter, a capture) is that binding now, in templates and packages as well.  The
constant is still meant before the local is declared and after its scope.

Fixed with it:

- `other.N` beside a local or a captured `N`: `N` read the constant, and a callback that
  captured `N` could take `other.N` for its capture.  `move other.N` moved the local.
- A block `const` captured by a lambda read the module constant of the same name; a callback
  that captured one without a `captures(...)` list crashed the compiler.  A captured constant
  is a constant in the lambda as well: each use makes a value of its own, and none consumes it,
  not even `move N` or a capture by a nested callback.
- `xs[i]` used the element type of an array `xs` that the local shadows (an error of clang where
  the types differ in LLVM).
- A call through a parameter named like a struct or a variant arm was an internal error.

**Migration.**  None for the source.  A program that has a local with the name of a constant
changes its result: rebuild it.  No runtime boundary or package format changed.

**Not covered.**

- A constant array that is lent to a function (`see(T)` with `xs: &Array<Int>`), or that an
  immediately invoked lambda captures by borrow (`(| | nothrow => N.len)()`), still aborts with
  `free(): invalid pointer`.
- A `val`, `var` or parameter that a callback captures and a callback inside it uses is still
  moved into the inner one: a second call of the outer callback reads 0 or an empty value.  Write
  `captures(copy x)` on the inner callback.
- A module constant whose name starts with a lowercase letter still cannot be read by its bare
  name ("unknown name").
- A `nothrow` function that two functions use as a value is still an error of clang
  ("invalid redefinition").

Tests: `lang/tests/driver/test_local_named_like_a_const.py` (compiled and run, also with a package).

### The result of a leading-dot call may borrow a receiver that is a temporary

**LANGUAGE_BUG (valid program rejected).**  `val r = make(3).text(.n);`, where `text`
returns a reference into its receiver, failed with "the value of this block holds a
reference to a temporary, which does not outlive the block (MVP escape rule)".  §2.x says
that it means `val r = make(3).text(<n of the same receiver>);` and §3.6 that the temporary
receiver lives to the end of the scope, so the program is valid.

The compiler keeps the receiver in a hidden local of the surrounding scope.  The origin
analysis took that local for one of a block that ends with the call.  It now treats it as
any other temporary receiver.  The generated code was right already: the receiver was
dropped once, at the end of the scope, so no program read a dead receiver.

A result that does outlive the receiver (returned, stored in an outer local, the value of
a `match` arm) is still rejected, with the error of the same call without the leading dot.

Pinned by `lang/tests/driver/test_receiver_placeholder_borrowed_result.py` and, under
valgrind, `lang/tests/memcheck/test_receiver_placeholder_borrowed_result.py`.

**Migration.**  None.

### An unqualified type name that nothing declares is an error

**LANGUAGE_BUG.**  A type name that no declaration explains was taken as a type of the module
and never reported.  `fn mk(h: &Nope)` compiled and the program ran; `Optional<Nope>` in a used
place ended in an internal error ("LLVM codegen v1: unsupported param type id").  An unqualified
name in a variant arm or in a field of a generic struct took a type of that name from any other
module:

```drift
import a as a;
variant V { One(p: P) }   // `P` is declared in `a` only
```

An unqualified name is a type of its module, a type parameter, or a name of the type prelude
(spec §3.4, §7.1: an import binds a module, not its types).  Any other is an error now, at the
name: "unknown type 'P'", with the note "write 'a.P'" where an imported module exports it.  This
holds for every place where a program writes a type: signatures, `throws` lists, fields, variant
arms, aliases, constants, `implement` headers, type arguments (also in `assert`, in `Base<T>`
after an interface and on a function used as a value), casts, annotations, and before `::`.

Two kinds of valid programs that were rejected compile now:

- `Int32` and `Uint32` in a variant arm or in a field of a generic struct ("have Int32, expected
  Int32"), also in a package;
- `throws a.E` when a second module of the program also has an error `E` ("throws clause type 'E'
  is not a `pub error`").

This replaces what "An interface method signature names types through the import aliases of its
module" above says of undeclared names: `P` for `l.P` in an interface method is reported in the
interface, as "unknown type 'P'", and no longer at the implementation.

**Migration.**

| Rejected | Write |
|---|---|
| `P` for a type of an imported module, also in a variant arm, a generic struct or a `throws` list | `a.P` |
| `Ptr<T>` outside `std.mem` | `mem.Ptr<T>`, with `import std.mem as mem` |
| `Self` outside a trait, an interface and an `implement` block | the type |
| `implement Box<T>` with an undeclared `T` | `implement<T> Box<T>` |
| a trait as a type (`&Tr`, `Optional<Tr>`) | an interface, or a type parameter with `require` |

The package format is unchanged, and no runtime boundary changed.

**Not covered.**
- `implement Debug for Box<T>` without `implement<T>` (spec §5.4.1) still does not make `T` a type
  parameter.  `T` is not reported where the target type is written, in the header or in a method, so a
  misspelled type there is not either.  The implementation applies to no `Box`, and a method that
  takes `Box<T>` by value or uses a field of type `T` still ends in the internal error above.  Write
  `implement<T> Debug for Box<T>`.  Any other use of such a `T`, and every undeclared name in an
  `implement` block without a trait, is an error.
- A reserved fixed-width type (`Int8`, `F32`, ...) is still reported only in function bodies and in
  interface methods, not in other signatures and fields.

Tests: `lang/tests/driver/test_unknown_type_name.py` (compiled and run, also with the types from a
package; also every rejected place).

### A concrete value assigned to a place of interface type becomes an interface value

**LANGUAGE_BUG: a valid program ended in a clang error.**  `var o: Named = Owns(s = "x");`
converted the value to the interface; the assignment `o = Owns(s = "x");` did not:

```drift
var o = plain();       // fn plain() nothrow -> Named
o = Owns(s = "x");     // clang: '%.t2' defined with type '%DriftIface' but expected '%Struct_main_Owns_..'
```

The checker accepted the assignment without looking at the interface.  The lowering stored the
struct as it was and took the variable for an `Owns` from there on, so the drop of the variable
and its method calls did not fit the interface value.  Every concrete type was affected, with or
without a field to drop, and a type that does not implement the interface was not reported either.

- **An assignment converts like a declaration and a `return`**: the three use one rule in the
  checker.  It holds for a variable, a field (`h.o = Owns(..)`), an array element, `*r` and a
  variable captured by `&mut`.  A child interface is converted to its parent, and a lambda or
  function given for a `CallbackN` place is wrapped in `core.callbackN(..)`.
- **LANGUAGE_BUG (leak): the value that an assignment replaced in a variable was never
  destroyed**, if the variable has an interface type or a type that holds an interface value.
  This includes the form that did compile, `o = move w;` with `w: Named`, and a replaced
  `CallbackN`: no destructor ran and the memory was lost.  The pass that drops the old value of
  a variable (`DropClassifier` in `lang/driftc/stage2/destructible_authority.py`) did not count
  an interface as a type with drop work; every other pass did.  Fields, array elements and `*r`
  were not affected.  The old value is now destroyed once, at the assignment, and the new one
  once, with the place.
- **New errors, where the program ended in clang or codegen before**:
  `'Tk' does not implement interface 'Named'`, and for an interface value given for another type
  `assignment type 'Named' does not match declared type 'Row'`.  A reference or a function given
  for an interface that it does not implement is reported in the same words in a declaration and
  a `return` too; those ended in an internal error.
- An interface value that holds a reference may not be stored (language specification, 6.9).  The
  rule now sees the assignment as well: `h.o = Sees(r = &row);` is rejected.
- The lowering stops with an internal error that names both types if an assignment mixes an
  interface value and another value without a recorded conversion.
- Pinned by `lang/tests/driver/test_interface_assignment.py`,
  `lang/tests/stage2/test_interface_assignment_lowering.py` and
  `lang/tests/memcheck/test_interface_assignment_memcheck.py`.

**Not covered.**  An assignment between two other types that do not match (`var x = 1; x = "a";`)
is still not reported by the checker and ends in a clang error.

**Migration.**  A destructor that did not run before now runs when a variable of interface or
`CallbackN` type is assigned again.  Rebuild packages to get the fix in their code.  The payload
format and the runtime boundary are unchanged (ABI 24).

### The body of a lambda used as a function value is checked for escaping references

**LANGUAGE_BUG (use after free accepted from safe code).**  A lambda without captures
that is given a function type becomes a function of its own.  The origin analysis (see
"A value that holds a reference cannot be returned or stored past its referent" above)
never saw the body of such a function, so all of these compiled and read freed memory:

```drift
val f: Fn(Int) nothrow -> Optional<&Array<Int> > = |n: Int| nothrow => { val h = [n, 1, 2]; return Optional::Some(&h); };
val g: Fn(Int) nothrow -> &Array<Int> = |n: Int| nothrow => { val h = [n, 1, 2]; return &h; };
val s: Fn(&mut Optional<&Array<Int> >) nothrow -> Int = |out: &mut Optional<&Array<Int> >| nothrow => { val h = [42, 1, 2]; *out = Optional::Some(&h); return 0; };
```

The body is now analysed like the body of a named function: the return, store and block
rules apply to it, with the messages they have elsewhere
(`returned value holds a reference to 'h', which does not outlive the function (MVP escape rule)`,
`cannot store a reference to 'h' through parameter 'out': 'h' does not outlive the call`).
It does not matter whether the lambda is called, where it is stored (a local, a field, the
result of a function), or whether it stands in another lambda or in a generic function.
A named function that the body uses as a value counts there as it does in a named function:
`return apply(some, h);` is rejected when `some` hands its argument back.

- **Calls.**  A call of such a function value does what the body does; it was judged by
  its parameter types.  Newly rejected: a call that hands a reference to a local to a
  body that keeps it for the life of the program
  (`cannot pass a reference to 'h' to retaining parameter 'v': ..`), and a call that
  makes the body hold a reference to its own local through a callable or a type argument
  (`call result holds a reference to a local of the called function, ..`).  Newly accepted:
  a use of the result that is wrong only for an argument the body does not hand back.
  With `val first: Fn(&Handle, &Handle) nothrow -> &Handle = |a: &Handle, _b: &Handle| nothrow => a;`
  the result of `first(&outer, &inner)` may be kept as long as `outer` lives.
- **Generic functions.**  An escape in such a body is reported once, in the generic
  function, with and without instances.
- **Packages.**  A package with such an escape is not built.  When a function of a package
  returns such a lambda, `origin_summaries` has an entry for the lambda too, under its
  generated name.  A call of one without an entry is an error that says to rebuild the
  package (`the package of the called function '__lambda_fn_..' carries no origin summary for it; ..`).
- **Package format: `payload_version` 6.**  A generic function of a package may use such a
  lambda only inside its own body.  No summary names that lambda, so the package cannot
  show that it was never checked, and the instance made from it read freed memory.  The
  compiler therefore reads version 6 only and refuses every package built before this
  change, those of earlier 0.41 builds (versions 3 to 5) included.
- **Names of generated functions.**  The function made from a lambda was called
  `__lambda_fn_<function>_<N>`.  A source function can have that name, and the lambdas of
  the second overload of `f` (`f#1`) and of a function `f_1` got the same one: such a
  program did not link, or one lambda ran in place of the other.  The name is now
  `__lambda_fn_<function>.<N>`, with `.o` for `#`, `.m` for `::` and `..` for a dot, which no
  source function can have and no two lambdas share.

**Migration.**  Return or store the owned value, or take the referent as a `&T` parameter.
No in-tree Drift source needed a change.  Rebuild every package built by an earlier 0.41
compiler.  No runtime boundary changed, so `DRIFT_RT_ABI_VERSION` stays 24.

Tests: `lang/tests/driver/test_stored_function_body_origins.py`.

### A method that reads an array takes an array that a call returns

**LANGUAGE_BUG: valid programs stopped the compiler, were rejected, or leaked.**  A `&T`
receiver borrows an rvalue as a temporary that is dropped once, at the end of its scope
(spec §3.6).  The built-in methods of `Array` did not do so:

```drift
fn two() nothrow -> Array<Int> { var out: Array<Int> = [1, 2]; return move out; }
pub fn main() nothrow -> Int { return two().len() - 2; }	// NotImplementedError: Array method requires an lvalue receiver in v1
```

- `len`, `cap`, `capacity` and `gen` on an array that is not a place stopped the compiler.
- `get` and `range` were rejected ("requires an lvalue Array receiver"), also on a reference
  that a call returns (`b.all().get(0)`).
- `two().dup()`, `two()[0]`, `two().len`, `.cap`, `.capacity` and `.gen` compiled and never
  released the array.
- `a[1].len` with an `Array<Array<T>>` stopped the compiler, for a local `a` too.

All of them work now when a call, a literal, a ternary, a `match`, a `try` or a field of a
returned struct makes the array.  The type checker borrows the receiver, as it does for
the methods of a program, so a reference into the temporary (`two().get(0)`, `two().range()`)
cannot leave its scope.

**LANGUAGE_BUG: a borrowed constant array was freed.**  The elements of `const CA: Array<Int> = [..]`
are in read-only storage (spec §3.9).  `CA.len()`, `CA.cap()`, `CA.capacity()`, `CA.gen()`, `&CA`,
`f(CA)` with a `&Array<Int>` parameter and `for x in CA` compiled, and the program crashed when the
scope ended, because it released that storage.  A block constant and a constant of another module of
the program did the same, and `L.get(i)` with a block constant.  A borrow of a constant array
releases nothing now.  `CA.get(i)` and `CA.range()` were rejected and work.  `&CA[i]` was an internal
error and works.

A mutable temporary has no spelling (spec §3.6), so `push`, `pop`, `insert`, `remove`,
`swap_remove`, `swap`, `set`, `clear`, `reserve`, `shrink_to_fit`, `extend`, `truncate`,
`remove_range` and `range_mut` on a temporary stay errors.  The message now says what to do:
`Array.push() requires a mutable Array receiver; this one is a temporary: bind it to a `var`
first`.  On a module constant it ends with `this one is a constant`.  `(move a).len()` is an
error because it borrows a moved value (spec §3.5).

**Migration.**  None.  The array of `two().len` or `two()[0]` is now destroyed at the end of
the scope, so the destructors of its elements run where they did not before.

Refactor-triggers scan (`doc/refactor_triggers.md`): no entry fires.

Tests: `lang/tests/driver/test_array_methods_on_temporaries.py`,
`lang/tests/memcheck/test_array_methods_on_temporaries_memcheck.py`.

### An interface value converted to a parent calls the right method in a diamond

**LANGUAGE_BUG (miscompile).**  This program returned 3, the result of `l`, without a diagnostic:

```drift
pub interface I { fn i(self: &Self) nothrow -> Int }
pub interface M : I { fn m(self: &Self) nothrow -> Int }
pub interface L : I { fn l(self: &Self) nothrow -> Int }
pub interface J : M, L { fn j(self: &Self) nothrow -> Int }
// W implements J; its `i` returns 42 and its `l` returns 3
val b: J = W(t = 1);
val m: M = move b;
return m.i();
```

The same happened when `m` was converted on to `I`.  When `l` had another signature than `i`, the
call had undefined behavior.  When `L` had no methods, `m.i()` ran the destructor of the value, which
was then destroyed a second time.  A `J` converted to its last parent or directly to `I` was right.

A vtable held each ancestor once, in the order J, M, L, I, and a conversion moves the vtable pointer
to the target.  Code that holds an `M` knows only the layout of `M`, where `I` follows `M`; in the
vtable of `J`, `L` did.  Now a vtable is the segment of its interface followed by the complete vtable
of each parent, so a conversion always ends at a complete vtable of the target
(`doc/design/drift-lang-abi.md` §4.2-4.5).

**Cost.**  Calls and conversions cost what they did.  A vtable repeats an ancestor once for each path
to it, so a chain of n stacked diamonds holds 2^n copies of the top interface.  A hierarchy with one
path to each ancestor keeps its layout.

**Versions.**  The runtime ABI stays 24, because no shape at the boundary of compiler and runtime
changes: the runtime reads only the vtables of callbacks, whose interfaces have no parents and whose
layout is the same.  The package format is unchanged too: a package holds no vtable or offset, and the
compiler of the consumer computes them all.  No migration is needed, but a program with such a
conversion must be rebuilt.  The first item under "Not covered" in the section above no longer applies.

Tests: `lang/tests/driver/test_interface_diamond_upcast.py` (each conversion compiled and run, also in
a nested diamond, with parents from another module, with generic, mutating and throwing methods, and
with a destructor; also the layout itself).

### The parent of an interface is the name of an interface, with all its type arguments

The rule, for section 6.1 of the specification: "An interface may extend other interfaces:
`interface J : I, K<Int>`. Each parent is the name of an interface, not of a type alias, with all
its type arguments."

**LANGUAGE_BUG (invalid code accepted).**  The type arguments of a parent were not counted, so
`J : I` for an `I<T>`, and `J : I<Int>` for an `I` without type parameters, were accepted, and
only some uses of `J` failed later.  A wrong count is now an error at the parent, in the same or
another module:

```
parent 'main::I' of interface 'main::J' expects 1 type argument(s), got 0
```

**Diagnostics.**  A type alias as a parent (`type A = I; interface J : A`) was already rejected, as
"unknown nominal type main:A (INTERFACE)" at `J`.  The error is now at the parent and names the
interface behind the alias, also for an alias of another module or package, a generic alias and an
alias of an alias:

```
'A' is a type alias; name the interface 'main::I' as the parent
```

`implement` and `require` want the real name too.  An alias can still be the type of a value
(`val a: A = w;`) and a type argument of a parent (`J : K<N>`).

**Migration.**  Write the type arguments the parent needs (`J : I<Int>`, `J<T> : I<T>`), or
remove the extra ones.  This changes neither the package format nor the ABI.

**Not covered.**  The type arguments of a type argument (`J : I<Box>` for a `Box<T>`) are not
counted, as in struct fields and method signatures.

Tests: `lang/tests/driver/test_interface_parent_type_argument_count.py` and
`lang/tests/driver/test_interface_parent_type_alias.py` (the rejected parents; the right ones
compiled and run).

### An implementation of a generic interface is checked against the interface

**LANGUAGE_BUG (invalid code accepted and miscompiled).**  Nothing was checked when the
interface has type parameters.  This compiled, and the String passed to `k.i` was read as an
Int:

```drift
pub interface I<T> { fn i(self: &Self, x: T) nothrow -> T }
pub interface K<A, B> : I<B> { }
implement K<Int, String> for W { pub fn i(self: &W, x: Int) nothrow -> Int { return x; } }
```

Now `implement I<Int> for W` is checked as for an interface without type parameters, with the
type arguments of the header: a missing method, a method the interface does not have, and a
wrong parameter count, parameter type, return type or terminal `throws` are errors, with the
same codes (`E_INTERFACE_METHOD_*`).  The methods of a parent are checked with the type
arguments that the child passes on (`String` above).

**Type arguments of the header.**  A wrong number of them dropped the implementation without a
diagnostic, and using it then failed in the compiler or was reported at the use.  It is reported
at the header: `E_INTERFACE_IMPL_MISSING_TYPE_ARGS` if there are none, otherwise the new
`E_INTERFACE_IMPL_TYPE_ARG_COUNT`, also for `implement N<Int> for W` when `N` has no type
parameters.

**`Int32` and `Uint32` in declarations (LANGUAGE_BUG, valid code rejected).**  A method of an
interface, a field of a generic struct and a payload of a variant can have these types now.
They were read as unknown types there: a plain interface could not be implemented ("expects
Int32 but got Int32"), a call through a generic one was an argument type mismatch, and the
field or payload could not be initialized or used.

**Migration.**  Correct the implementations that are reported; they did not match their
interface.  No in-tree Drift source needed a change.  This changes neither the package format
nor the ABI.

**Not covered.**  For every interface, generic or not, an implementation that takes `self: W` or
`self: &mut W` where the interface says `&Self` is still accepted; the first reads garbage when
it is called through the interface.

This closes the second item under "Not covered" of "An interface can extend an interface of another
module".

Tests: `lang/tests/driver/test_generic_interface_impl_checked.py` (the rejected programs, also
with the interface in another module and in a package; the valid ones compiled and run).

### A `nothrow` function can be used as a value in more than one function

**LANGUAGE_BUG (valid code rejected).**  This stopped in clang with "invalid redefinition of
function '__nothrow_wrap_six'"; with one of `ca` and `cb` it compiled:

```drift
fn six(x: Int) nothrow -> Int { return x + 6; }
fn a(f: Fn(Int) nothrow -> Int) nothrow -> Int { return f(1); }
fn ca() nothrow -> Int { return a(six); }
fn cb() nothrow -> Int { return a(six); }
```

Code generation makes a can-throw wrapper for each `nothrow` function that is used as a value.
It remembered the wrappers per function, but wrote them to the module.  The module remembers
them now.  This closes the "invalid redefinition" item under "Not covered" of "A local with the name
of a constant is the local".

Fixed with it, each an error of clang as well:

- `b_c` of module `a` and `c` of module `a_b`, both used as values: their wrappers had the same
  name.
- The second and later overloads of a function used as a value, and a `nothrow` function outside
  `main` stored in a `Fn(...) -> T` field: the name of the wrapper was not a name in LLVM.
- A `nothrow` function with a `Bool` result used as a value or stored in a `Fn(...) -> Bool`
  field, and a `nothrow` implementation of an interface method `-> Bool` that may throw: the
  wrapper stored the result as one bit where the carrier has a byte.

**Migration.**  None.  No runtime boundary or package format changed.

Refactor-triggers scan (`doc/refactor_triggers.md`): no entry fires.

Tests: `lang/tests/driver/test_nothrow_function_value_wrappers.py` (compiled and run, also with a package).

### A reserved fixed-width type is an error wherever it is written

```drift
fn f(x: &Int8) nothrow -> Int { return 1; }   // compiled
struct S { x: Optional<F32> }                 // compiled
fn g(x: Uint8) nothrow -> Int { return 1; }   // "unsupported param type id": an internal error
```

Spec §3.1 reserves `Int8`, `Int16`, `Int64`, `Uint8`, `Uint16`, `F32` and `F64` outside `lang.abi.*`.
They were rejected only in an annotation or a cast of a function body, in an interface method, and
where a variant constructor was called.  They are an error now at every place where a program
writes a type: signatures (also `extern "C"`, traits, `implement` blocks), fields, variant arms,
aliases, constants, type arguments, and generic declarations that nothing uses.  Each is reported
once, with its line and column: "fixed-width type 'Int8' is reserved in v1; use Int/Uint/Float or
Byte" (`E_FIXED_WIDTH_RESERVED`).  The error for an interface method had no position before.  A
type parameter or a type of the module with a reserved name does not free the name.

`Float32` and `Float64` were treated as reserved too, but the specification does not reserve them.
They are names like any other now: "unknown type 'Float32'" if nothing declares them, and a type
that a module declares with that name can be used in function bodies as well.

This closes the second item under "Not covered" of "An unqualified type name that nothing declares is
an error".

**Migration.**  Write `Int`, `Uint`, `Float`, `Byte`, `Int32`, `Uint32` or `Uint64` instead.  The
package format is unchanged, and no runtime boundary changed.

Tests: `lang/tests/driver/test_fixed_width_reserved_in_declarations.py` (every rejected place, also for
a package; the accepted programs are compiled and run).

### Constant arrays that are lent: more tests

"A method that reads an array takes an array that a call returns" fixed the crash.  The programs of
the separate report are tests now: a constant array of the module, of a block or of another module as
an argument, as `&T`, as a method receiver, in `for x in &T`, captured by borrow in an immediately
invoked lambda, and `&T[i]`.  This closes the constant-array item under "Not covered" of "A local with
the name of a constant is the local".  No behaviour changed.

**Not covered** (older, independent):

- A block constant of type `Array<Uint>` or `Array<Uint64>` is an error of clang wherever it is used.
- A program cannot use a package that exports a constant array ("unsupported literal value kind").
- `val r = &T; r[1]` is rejected with "indexing requires an Array value"; `val r: &Array<Int> = &T`
  and `(*r)[1]` work.

Tests: `lang/tests/driver/test_constant_array_lent.py` (compiled and run, also with a package).

### A trait method that keeps its argument is seen through a generic function

**LANGUAGE_BUG: a reference kept by a trait implementation was not reported (use after free).**
A generic function that calls a trait method on a type variable was judged by the parameter
types of the method.  They do not show a store through a shared receiver:

```drift
trait Put { fn put(self: &Self, h: &Handle) nothrow -> Void; }
struct Keeper { pub c: core.Cell<Optional<&Handle>> }
implement Put for Keeper { pub fn put(self: &Keeper, h: &Handle) nothrow -> Void { self.c.set(Optional::Some(h)); } }
fn feed<T>(s: &T, h: &Handle) nothrow -> Void require T is Put { Put::put(s, h); }
fn hold(s: &Keeper) nothrow -> Int { val h = Handle(tag = 42); feed<type Keeper>(s, h); return 0; }
```

With the stdlib as a package, as in a deployed toolchain, `hold` compiled, and reading
`s.c` after it read the dead frame.  A check (`--test-build-only`) reported nothing; only a
full build with the stdlib from source did.  Now every build reports it at the call:
`cannot store a reference to 'h' through parameter 's': 'h' does not outlive the call`.
An implementation that keeps its argument for good (in the global registry) is covered too.

- Such an implementation counts for the calls that it can matter to: those with a type
  argument that is the type it is written for, or is built from it (`Wrap<Keeper>`).
  `feed` with another type is judged as before, also in the same program.
- The generic function may be in a package that does not know the implementation, and may
  reach it through functions of other packages, the stdlib included.  The compiler then
  type-checks the generic functions of the packages again, as for an interface
  implementation (section above).
- When the generic function gives a local of its own to the method, the error is in its
  body, but only if the program calls it with such a type.  For a function of a package the
  message ends with `(in a function of package 'acme.lib', with the trait implementations of
  this program)`.
- A trait method named `call` that is called on a type variable is judged in the same way.
- A lambda used as a function value inside the generic function (section on the body of such a
  lambda above) is judged with the function: for a type whose implementation keeps its
  argument, and not for another type.
- Fixed with it: when the compiler type-checked the generic functions of a package again, it
  refused the call of one that calls such a lambda of its own (`the package of the called
  function '__lambda_fn_..' carries no origin summary for it; rebuild the package ..`), and
  rebuilding did not help.

A program without such an implementation compiles as before, and a package built from it is
unchanged; the stdlib has none.

**Not covered.** The type arguments of one call are not told apart, nor are the traits of a
type: a call `both<type Idle, Keeper>(..)` is judged as if `Idle` kept its argument as well,
and is rejected if that would be wrong.  What a destructor (`Destructible.destroy`) that runs
at the end of a scope does to references is not analysed.

**Migration.** Code that is now rejected kept a reference past its referent: let the
implementation keep an owned value, or pass it something that lives as long as the value
that keeps it.  For a call with several type arguments that is rejected although the kept
reference is in order, call the method in two functions.  Neither the package format nor the
runtime ABI changes, and packages need no rebuild.

Tests: `lang/tests/driver/test_trait_method_implementations.py`.

### A `val`, a `const` or a parameter cannot be assigned

**LANGUAGE_BUG (invalid code accepted, silent wrong value).**  `=` did not look at how the name was
declared.  `val n: Int = 7; n = 8;` changed `n`, and so did a write to a field or an element of a
`val`.  The assignment was lost, without a word, for a `const` and for a `val` that a callback
captures with `captures(move n)`.  An assignment to an element of a block `const` array crashed the
compiler.  `n += 1` was an error all along.

Both forms follow one rule now (spec §3, §3.9, §4.1, §12.2):

- A write to the binding itself (`n`, `s.field`, `xs[i]`) needs a `var`.  A parameter (also
  `self`), a lambda parameter, a `match`, `for` or `catch` binder and a captured name are no
  exception.  The error is "cannot assign through an immutable binding; declare it with `var`".
- A write behind a reference needs `&mut`, and the binding that holds the reference may be a `val`.

The second part changes three more things:

- `r.field += 1` and `r[i] += 1` for `val r = &mut x` or a parameter `r: &mut T` were errors; they
  compile.
- `r.field += 1` for `var r = &x`, and `r = 8` for a reference `r: &Int`, wrote through the shared
  reference; they are errors.
- `*q = &b` for `q: &mut &T` was an error; it compiles.

**Migration.**  Write `var` where the error points.  For a parameter write `fn f(var n: Int)`; for
a `match` binder, `Some(var x)`.  No runtime boundary or package format changed.

**Not covered.**

- `n = 8` in a callback that captures a `var n` with `captures(move n)` or `captures(copy n)` is
  still lost, and `n += 1` there crashes the compiler.
- A value of the wrong type (`var n = 7; n = "a";`) is still not reported as such: the compiler
  fails later, with an internal error.

Tests: `lang/tests/driver/test_assignment_to_an_immutable_binding.py` (the accepted forms are
compiled and run).  The fixtures `string_array_store_len` and `string_array_store_read` wrote to an
element of a `val`, which §12.2 forbids; they declare a `var` now.

### An interface cannot inherit one interface with different type arguments

**LANGUAGE_BUG (type confusion in safe code).**  This was accepted, and a `J` converted to `L`
passed a String to the method that takes an Int:

```drift
interface M : I<Int> { }
interface L : I<String> { }
interface J : M, L { }
```

Only the direct form, `J : I<Int>, I<String>`, was rejected.  The compiler followed the first
path to `I` and ignored the type arguments of the others.  The declaration of `J` is now an
error (`E_INTERFACE_PARENT_TYPE_ARGS_CONFLICT`), at any depth and across modules and packages:

```
interface 'main::J' inherits 'main::I' with different type arguments: I<Int> through M, I<String> through L
```

A type parameter differs from every other type: `J<T> : M<T>, L<Int>` is rejected when both
reach `I`, although a `J<Int>` would be consistent.  Paths that reach the same instantiation
lead to one ancestor and stay valid (`J : M<Int>, N<Int>`); a type alias counts as the type it
names.  The error is reported once, where the paths meet, not again at the children of `J`.
"has duplicate parent entries", for the direct form, now has a source location.

**Migration.**  Split an interface that is rejected, and implement the parts separately for the
type.  Neither the package format nor the ABI changed.

Tests: `lang/tests/driver/test_interface_parent_type_argument_conflict.py` (the valid programs
compiled and run, also with parents from a package).

### `implement Debug for Box<T>` declares the type parameter `T`

**LANGUAGE_BUG.**  Spec §5.4.1 writes a generic trait implementation without a list after
`implement`:

```drift
implement Debug for Box<T> require T is Debug { ... }
```

The header was accepted, but `T` was no type parameter.  The implementation applied to no `Box` ("no
matching method" at the call), a method that used the field of type `T` was rejected, and one that
needed the layout of `T` ended in an internal error, called or not.  The header now means the same as
`implement<T> Debug for Box<T> ...`, which stays valid.

Without a list, a name is a parameter if it is a direct argument of the target type and means nothing
else: no type or trait of the module, no name of the prelude, no reserved name.  A type that an
imported module exports is still reported ("write 'a.P'").  A header with a list declares what the
list says, and nothing more.

This replaces what "An unqualified type name that nothing declares is an error" above says of this
header under "Not covered".

**Migration.**
- A misspelled type there (`implement Q for Box<Strng>`) is a type parameter, so the implementation is
  for every `Box`; beside another one for a `Box` it is reported as overlapping (`E-IMPL-OVERLAP`).
- `implement I for Box<T>` with an undeclared `T` and an interface `I` was accepted and had no effect.
  It is now rejected like `implement<T> I for Box<T>` (`E_GENERIC_INTERFACE_IMPL`): implement the
  interface for each concrete type.
- `implement Q for &T` with an undeclared `T` is "unknown type 'T'"; write `implement<T> Q for &T`.

The package format is unchanged, and no runtime boundary changed.

Tests: `lang/tests/driver/test_implement_header_type_params.py` (compiled and run, also from a package).

### `SIGUSR2` shows where a running `driftc` is

`kill -USR2 <pid>` on a `driftc` prints the Python stack of the compiler on stderr, and the compile
goes on with the same output and exit status.  Before, the signal ended the compile (exit status
140), and `PYTHONFAULTHANDLER` was no help, because the Python of the deployed `driftc` is isolated
and ignores it.  It is the signal that dumps the scheduler of a running Drift program.

For the deployed `bin/driftc` the signal goes to the process that was started.  Only while the
launcher is still starting its bundled Python does `SIGUSR2` end the process.  Details, and how to
read the stack: `doc/liveness.md`, "A slow or hung `driftc`".

**Migration.**  None.  Artifacts, the package format and the ABI do not change.

Tests: `tools/deploy/test_driftc_stack_dump.py` (the front end as a Python module and the deployed
`bin/driftc`, signalled from its first step until it has exited).

### A nested callback leaves the outer callback its captures

**LANGUAGE_BUG (silent wrong value).**  This returned 70:

```drift
val N: Int = 7;
val f = core.callback0(| | nothrow => {
	val g = core.callback0(| | nothrow => N);
	return g.call();
});
return f.call() * 10 + f.call();
```

A callback without a `captures(...)` list takes what it reads by value.  Inside another callback
it took the value out of the environment of that one, so the second call of `f` read 0, an empty
`String`, an array without elements or a null reference.  Now a nested callback that only reads
what the callback around it captured copies a Copy value and borrows any other (spec §22.2.1:
only a move or a consuming use moves); one that changes it in place (`a.push(9)`) borrows it
`&mut`.  The same holds through an immediately invoked lambda in between, at any depth, and in
packages.  The result above is 77.

Also accepted now: using or writing such a Copy value in the outer callback after the nested one
is made, and making the nested one in a loop ("use after move" before).

**Migration.**  A nested callback that reads a value that is not Copy and leaves the outer
callback (returned, stored, or given to `conc.spawn`) is an error now
(`E_CALLBACK_BORROWED_CAPTURE`).  It worked for the first call of the outer callback only.  If
there is only one call, write `captures(move a)` on the nested callback.  The outer callback
captures as before, except when it also writes the value (`n = n + 1`), itself or in a lambda inside
it.  Then it borrows the value `&mut`, as a write does without the nested callback: the write
reaches the variable outside, and the outer callback cannot be returned.  Rebuild packages: no format or runtime boundary
changed.

**Not covered.**  A callback that moves a capture out explicitly (`move a`, or `captures(move a)`
on a nested callback), or by a by-value `match` of a value that is not Copy, still compiles, and
its second call finds the value gone.  An assignment to a value that a callback captured with
`captures(move n)` is still lost: `n = 7; return n` returns the old value.

This closes the item on nested callbacks under "Not covered" of the section above.

Tests: `lang/tests/driver/test_nested_callback_keeps_outer_capture.py` (compiled and run, also with
a package).

### `Trait::method(value)` accepts a trait named by `use trait`

**LANGUAGE_BUG: an internal error on a valid program.**  With a trait of another module or package,

```drift
import acme.err as err;
use trait err.Plain;
fn go<T>(x: T) nothrow -> Int require T is err.Plain { return Plain::plain(move x); }
```

stopped with `internal: missing CallInfo for callsite_id in 'go'`.  It compiles now.  As the
specification says (5.6.1, 22.2.4), a qualified call names its trait in one of two ways:

- by its bare name, when the module has a `use trait` directive for it.  A type or trait of
  the module itself, or a builtin type, with that name is the nearer one;
- by its module-qualified name (`err.Plain::plain(move x)`), with or without a directive.

A base that names nothing in scope was the same internal error.  Each case now has its own:

- `trait 'Plain' is not in scope in 'Plain::plain'`, with a note that gives both spellings,
  when an imported module declares such a trait and there is no directive;
- `ambiguous trait name 'Plain' in 'Plain::plain'`, when directives name two traits `Plain`:
  write the module-qualified name;
- `unknown type or trait 'Nope' in 'Nope::plain'`;
- `type parameter 'T' cannot qualify a call`, for `T::plain(x)`;
- `member 'plain' not found on type 'Int'`, for a builtin type.

A module-qualified type or trait name in an `assert`, in a map literal
(`{"a": err.Plain::peek(&x)}`) or in an argument of a macro call
(`log.info!(logger, err.Text::text(x))`) ended in the same internal error.  Both spellings
work there now.

This works next to "An unqualified type name that nothing declares is an error" above: the base
of a qualified call (`Base::method(...)`) is reported once, by the call itself, with the messages
listed here, and no longer as "unknown type"; its type arguments, and the base of a pattern
(`Nope::B =>`), still follow that section.  For a type of an imported module the error has a note
with the qualified spelling (`a.P::...`).

**Not covered.**  A qualified call inside an f-string hole is still rejected: the `::` is read
as the start of a format specification.  Bind the result to a `val` first.

**Migration.**  None: every program affected was rejected before.  The package format is
unchanged, so neither `PAYLOAD_VERSION` nor `DRIFT_RT_ABI_VERSION` changes.

Tests: `lang/tests/driver/test_qualified_call_of_imported_trait.py`.

### What a reference borrows, and for how long

**LANGUAGE_BUG: a value could be changed, moved or freed while a reference that a call had returned
was in use (use after free in safe code).**  With `fn text(self: &B) nothrow -> &String { return &self.s; }`,
`val r = b.text(); b = make("2"); .. *r ..` printed the string of the new value, and
`val r = same(xs[0]); xs = [1]; return *r;` read freed memory.  The borrow checker ended the loans
of a call with the call, although its result carries them.  The rule is now written down: spec §3.10
(new), §4.9 and §8.3.

- **The result of a call** borrows the arguments that the called function can return a reference into,
  or out of, for as long as the result is used.  A change or move before the last use is rejected with
  the messages that `val r = &b.s;` already gave: `cannot write to 'b' while it is borrowed`,
  `cannot move 'b' while borrowed`, `cannot take mutable borrow while borrow active on 'b'`.  The
  bodies decide, as for the return rule (`stage1/ref_origins.py`): `m.get(k)` borrows `m`, not `k`, and an
  owned result borrows nothing.  This holds for methods, free and generic functions, interface
  methods, function values and lambdas.
- **Callables in a parameter.**  What `f` returns in `fn use_it(f: Fn(&Int) nothrow -> &Int)` is not known there: the
  result of `f(a[0])` borrows every argument that a reference of its type can come out of.
- **Through a `&mut` or a raw pointer.**  A reference reached through a `&mut` or a raw pointer inside an
  argument keeps the argument itself borrowed: `val v = g.get_mut();` borrows the `MutexGuard` `g`,
  `w.cur()` borrows `w` when `w` holds a `&mut` to what is returned, and `rt.downcast(b)` borrows the
  box.  A shared reference that is only copied out (`deque_of_refs.pop_front()`) does not.  A guard that is
  destroyed earlier than the variable which holds such a reference is rejected by the escape rules
  (`cannot store a reference to 'g' in 'r': 'g' does not live as long as 'r'`).
- **A value that holds a reference** (a struct, an `Optional` of one, an array, at any depth) keeps what it
  borrows borrowed like a plain `&T` does, also when no call is involved: `val v = View(r = &b.s);`.  If
  it holds an `&mut`, what that leads to cannot be read elsewhere either.
- **Iterators and ranges** borrow their container like any other value, in a variable and in a `for` loop.
  `for x in &xs { xs.push(*x); }`, `for x in &xs { xs[1] = 7; }`, and
  `var it = m.iter(); m.insert(..); it.next()` compiled and stopped at run time, or went on over changed
  elements; they are errors now.  A loop that is left after the change (`break`, `return`) is valid.  The
  run-time check stays for a change that the compiler cannot see, such as one through a second
  reference from a registry.
- **Destructors.**  When the destructor of a value can read the reference, the value borrows until it is
  destroyed, or moved away on every path: `val g = b.guard(); val z = move b;` is rejected also when `g` is
  not used after it.
- `p = ..` for a reference `p` no longer counts as a change of what `p` pointed at:
  `val r = &p.s; p = same(c); .. *r ..` was rejected.
- `share x` of a value whose type only names a reference (`Arc<Router<&Request>>`, whose router holds
  callbacks) stays valid: a type argument is not a stored reference (§5.14.1).
- A call for which the analysis has no answer is an internal compiler error, never "borrows nothing".

**Not covered.**  (1) A reference that a callee stores through an argument (`refs.push(b.text())`), or that is
stored through a local reference: the variable that receives it does not keep `b` borrowed.  (2) A reference that only an
interface value or a value of a type variable holds: its type does not show it.  (3) An *unnamed* temporary with a
destructor that reads a borrow: `val n = make_reader(xs[0]).get(); xs = [1];` is accepted, and the destructor
runs at the end of the block.  Give such a value a name.  (4) References from the registries
(`rt.get`, `rt.expect`): no value in the program owns their storage.

**Migration.**  Finish with the result before the change: a smaller block, a copy (`val n = *b.num();`), or an
owned value.

- *Condition variables.*  Do not keep the `&mut` of the guard across the wait.  Instead of
  `val v = g.get_mut(); while not *v { cv.wait(g); }` write

  ```drift
  while not *g.get_mut() { cv.wait(g); }
  ```

- *Containers changed in a loop.*  Collect the changes and make them after the loop, go through the
  elements by index (`while i < xs.len() { xs[i] = ..; }`), use `for x in &mut xs { *x = ..; }` for element writes, or leave the
  loop after the change.
- *Iterators kept in a variable.*  Make a new one after the change.
- *Guards, and other values with an `&mut` in them.*  What such a value borrows is used through it: while
  `var g = st.push(..)` of a `std.runtime.ScopedStack` is alive, write `g.push(..)`, `g.peek()` and `g.depth()`, not
  `st.depth()`, and `token.session.drops`, not `session.drops`.  Put a guard in a block of its own, or `move` it to its
  consumer, before its referent is changed.

The stdlib and the examples needed no change.  **Package format: `payload_version` 7.**  An origin summary says whether
a result was reached through a `&mut` or a raw pointer.  A package built before has no such mark, and a
call into it would borrow too little, so rebuild every package, those of earlier 0.41 builds included.  No
runtime boundary changed: `DRIFT_RT_ABI_VERSION` stays 24.

Tests: `lang/tests/driver/test_call_result_holds_borrow.py`, `test_iterator_changed_out_of_sight.py`,
`test_package_result_keeps_argument_borrowed.py`, and `lang/tests/borrow_checker/test_call_without_borrow_fact.py`.
