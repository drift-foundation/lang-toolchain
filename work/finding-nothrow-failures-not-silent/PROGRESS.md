# Progress: no failure in nothrow code is silent; `text.repeat` size overflow (0.41.0)

Implementer-owned. Source commit `391998ec` (0.40.0, ABI 23). Status: **revised after the first review, ready for
review**. ABI stays 23, version is 0.41.0.
Test logs and counts are in the Job handoff.

## Findings that correct the brief

- **Where the symbol comes from.** `drift_error_raise` has one definition, `lang/compiler_infra/error_dummy.c`, in every runtime archive
  (`nm` on default, debug, asan, asan_ubsan and alloc_track; ubsan and the memcheck lane build from the same source list, memcheck runs
  the default or debug archive). The compiled module only declares it. The module's `weak` stubs of `drift_error_new` / `drift_error_release`
  (which return null / do nothing) lose to the archive's strong ones, because the reference to `drift_error_raise` pulls `error_dummy.o`:
  the linked programs show both as `T`.
- **Two ways into it.** Reading an element (`xs[i]` as a value) in a nothrow function is checked in MIR and ends in `M.ErrorRaise`; that
  site knows its source location. A borrow (`&xs[i]`), an indexed store (`xs[i] = v`) and raw buffers (`std.mem`) go straight to the C check
  `drift_bounds_check`, which is not told a location. `text.repeat` took the raw-buffer way.
- A `throw`, or a call that can throw, with no covering `try` is a compile error in a nothrow function, so `M.ErrorRaise` is reached only
  by the compiler's own `IndexError`.

## What was chosen for the location

On the failing branch, just before the raise, the compiled code prints `nothrow function <fn> failed at <module>@<file>:<line>` through the
existing `drift_console_eprint` with a static literal (`llvm_codegen.py`, `ErrorRaise`). `drift_error_raise` then prints the error. The
error itself is not touched: its context array holds only `^`-captured frames, as the specification says (§14.2.3, §14.4). No signature,
layout or new runtime symbol is involved, so no ABI bump.

Limitation: failures found by `drift_bounds_check` (borrow, indexed store, raw buffer) print event, params and stack trace, but no
location. That needs a wider signature (ABI bump) or an inline check at every such site. A debug build's stack trace names the function.

`drift_debug_print_stacktrace` is now shared (was `static` in `assert_runtime.c`), called from inside the runtime archive only.

## Sweep: fatal paths

Made loud. Only the message is new: every path ends with the signal it ended with before.

| place | when | message | test |
|---|---|---|---|
| `error_dummy.c` `drift_error_raise` | error in nothrow code | `fatal error: <event> <params>`, captured context, stack trace | yes |
| `error_dummy.c` `drift_error_new_dummy` | out of memory | `drift_error_new: out of memory` | yes |
| `string_runtime.c` block allocation | out of memory | `drift_string_alloc: out of memory` | yes |
| `string_runtime.c` `to_cstr` (`std.env`) | out of memory | `drift_string_to_cstr: out of memory` | yes |
| `string_runtime.c` `to_owned_cstr`, `..._unchecked`, `to_owned_cbytes` (`std.ffi`) | out of memory | `<function>: out of memory` | yes, each |
| `codec_gzip_runtime.c` `drift_codec_abort` | zlib internal error, out of memory | `drift_codec_gzip: internal failure in <fn> (zlib code N)` | yes: encode output, decode growth |
| `console_runtime.c` write to stdout | `console_write` fails, e.g. disk full | `write to stdout failed: <errno text>` | yes (`/dev/full`) |
| `thread_runtime.c` virtual thread stack | `mmap` and `malloc` both fail, e.g. a huge `stack_bytes` | `cannot allocate a virtual thread stack (bytes=N)` | yes |
| `thread_runtime.c` main virtual thread | out of memory at start | `out of memory creating the main virtual thread` | yes |
| `string_runtime.c` release at count 0 | compiler bug or corruption | `String refcount underflow` | no: not reachable from a correct program |
| `string_runtime.c` Int / Uint / Float to String | `snprintf` or Ryu failure | `... formatting failed` | no: cannot fail for these inputs |
| `argv_runtime.c` | null output pointer | contract message | no: compiled `main` always passes one |

The tests produce the allocation failures with a preloaded `malloc` that refuses chosen sizes. The two `thread_runtime.c` rows used to
write through the missing pointer (SIGSEGV). They now print and raise SIGSEGV directly, so a supervisor sees the same signal without the
invalid write. When the main virtual thread cannot be created, user `main` has already run inline; that is unchanged.

Already loud: the four aborts in `array_runtime.c` (negative length, size overflow, out of memory, invalid commit length),
`drift_contract_fail`, `drift_assert_loc`, the checked `string_byte_at` (an `assert`), Ryu's C `assert`s.

Left alone:

| place | why |
|---|---|
| `console_runtime.c`, write to stderr fails | stderr itself is broken, there is nowhere to print |
| `llvm.trap` on an invalid variant tag (copy, clone and drop, three places in `llvm_codegen.py`) | every constructible tag has a case, so only memory corruption or a compiler bug gets there; no error object to print |
| `llvm.trap` in `drift_fnresult_unwrap_ok_or_trap_*` | nothing calls the emitter; dead code |
| `ud2` in `drift_context.S` | runs only if the fiber entry returns; it ends in a switch back to the scheduler |
| `unreachable` in LLVM IR | after noreturn calls and proven-exhaustive matches |
| weak `drift_iface_alloc` in the module (unchecked `malloc`) | the archive's strong one (`drift_alloc_array`, loud) wins: `T` in the linked programs |
| integer `/` and `%` by zero, shift counts | separate 0.41 Jobs |
| stack overflow (SIGSEGV on the guard page) | `work/finding-fiber-stack-overflow-diagnostics` |

Silent but not fatal, seen on the way and not changed (they lose work or hang, they do not abort): `drift_exec_create` returning 0 makes
`exec_submit` report success, so a `join` waits forever (the same for a default executor that could not be created at start); `drift_exec_enqueue` drops the task when its node cannot be allocated;
`pthread_create` results are not checked for executor workers. All need resource exhaustion. A separate finding if wanted.

## Audit: stdlib size arithmetic

Fixed:

| function | was | now |
|---|---|---|
| `std.text.repeat` | `sn * n` wraps | `assert(n <= _int_max() / sn, ...)` before multiplying |
| `HashMap` `ensure_capacity` (`hash_map_with_capacity`, `hash_set_with_capacity`) | `need * 10` and `new_cap * 7` wrap: capacity 8 for `MAX`, an endless loop for `922337203685477580` | `assert(need <= _int_max() / 20, ...)`; every product in the function stays under `20 * need` |

`_int_max()` computes the largest `Int` from `Uint` arithmetic, because `Int` is as wide as the target word and a 64-bit literal would
become -1 in 32-bit IR. The whole stdlib does not lower for 32 bits (`now_us requires a 64-bit target`), so the test compiles the function
alone at 32 and 64 bits and checks the constant LLVM folds it to.

Listed ("real length" means the length of something in memory, so below 2^47 bytes):

| place | verdict |
|---|---|
| `text.pad_start`, `pad_end` | no arithmetic on the size: `io.buffer(width)`; a huge width is a loud out-of-memory |
| `text.join`, `replace` | grow through the string builder with real lengths |
| `text.string_builder`, `_sb_grow` | the start capacity is passed on unchanged; `cap * 2` is of an allocated size, and `needed` wins if it were smaller |
| `text` substring / trim / split / case functions | sizes are at most the source length |
| `io.buffer` | no arithmetic; negative and impossible sizes are loud in `drift_alloc_array` |
| `io` line reader, `fs` reads, `random_secure_bytes` | caller's size passed on unchanged or read in fixed chunks |
| `Array` growth and `reserve` (compiler-emitted) | `cap * 2` falls back to `need`; element size times capacity is checked in `drift_alloc_array` |
| `Array.clone_with_capacity` | takes the larger of two values, no arithmetic |
| `Deque`, `TreeMap` growth | needed is always `len + 1`; no caller-given capacity |
| `sync.mpsc_queue` | pushes one slot at a time |
| `codec` hex (`n * 2`), base64 (`/ 3 * 4`), base32 (`/ 5 * 8`) | `n` is a real length |
| `codec` gzip (C) | output bound from zlib; growth has its own overflow guard and a cap |
| `crypto` (`len + 72`, `len + 144`, ...), `hkdf_expand` | real lengths plus a constant; `hkdf_expand` limits `len` to 8160 |
| `regex` (`4 * prog_len`, node sizes) | linear in the pattern's real length, there is no counted repetition |
| `ffi` argv (`n + 1`), `uuid`, `json`, `source`, `console` | real lengths plus a constant, or a constant |
| `time`, `parse` | arithmetic on values, not sizes |

## Regression first

`lang/tests/driver/test_nothrow_failures_loud.py` (one program, cases picked by argument). On the source commit 27 of 37 fail:

| case | source commit | now |
|---|---|---|
| element read at 7 and -1 in nothrow code; debug build | SIGABRT, empty stderr | location, event, params, stack trace; no context |
| the same with a `^`-captured local | SIGABRT, empty stderr | plus exactly one context frame, the captured one |
| borrow, indexed store, raw buffer out of range | SIGABRT, empty stderr | event, params, stack trace |
| `repeat`, size wraps to a small positive number | SIGABRT, empty stderr | `text.repeat: result size overflows Int` |
| `repeat`, size wraps to a negative number (two cases) | SIGABRT, `drift_alloc_array: negative len/cap`, which does not name the function | the same message |
| `hash_map_with_capacity(MAX)` / `(922337203685477580)` | exit 0 with a small table / does not return | `HashMap: requested capacity overflows Int` |
| `stack_bytes(2^50)`; main virtual thread refused | SIGSEGV, empty stderr | SIGSEGV with a message |
| each refused allocation of the sweep table; stdout on `/dev/full` | SIGABRT, empty stderr | SIGABRT with a message |
| `_int_max` at 32 and 64 bits | the function does not exist | largest `Int` of the target |

The others pass on both and are the controls: index in range and index error caught in throwing code; ordinary `repeat` (n = 3, 1, 0,
negative, empty string with `MAX`, 5000); the largest `repeat` size that fits, which the allocator refuses with its own message; ordinary
map capacities; the refused calls again with memory available.

Lanes: the shared program is built in the active lane. The debug build made in a normal session carries the marker that keeps the sentinel
audit of `conftest.py` away. With a sanitizer the symbolized-trace test and the 11 tests that need the runtime's own allocator skip.

## Existing tests

None edited, none fails because of this change. Their comments that call this path silent are out of date:
`test_string_store_stakes.py` (module comment and the out-of-bounds row) and `test_string_byte_access_result.py` (module comment).

Refactor triggers: `doc/refactor_triggers.md` scanned, none matches.

## Review log

- First review (candidate `ab1507f8`): the location was a frame in the error's context, against §14.2.3 and §14.4, and the audit wrongly
  said user indexing never ends in the C check; the tests broke under sanitizers and the sentinel audit; two `thread_runtime.c` paths
  changed the signal or aborted where the process used to wait; allocation failures lacked tests; the guards' bound was a 64-bit literal.
  All corrected as described above.
