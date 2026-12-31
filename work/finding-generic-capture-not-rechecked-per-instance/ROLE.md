# The role of the per-instance capture check next to the origin analysis (Job 080)

Commit e671ceba, compiler 0.41.0. **Result: (a). The check stays.** It is the only rule that rejects the shapes in the
first two tables. Without it, four of them read freed memory and one reads a value that was replaced under the callback. Every shape is pinned by
`lang/tests/driver/test_generic_capture_held_callback.py`, or by an existing test where the table says so. The tests
only show the rejection; what happens without the check is from the paired probe runs described next.

Method: every probe in the first two tables was built twice as a full build, with this compiler ("with") and with a
scratch copy in which `_validate_instance_captures` only empties its queue ("without"); what built was run. The sources
are those of the tests, taken from the test files, plus the aborting form of the stored lambda. The package probes emit
the library and build the consumer with the same compiler, against a std package. With the check every one is rejected
with `E_ESCAPE_REF_CAPTURE` only. 134 is SIGABRT on reading a freed array; 42 is the intended result. `keep` is
`fn keep<T>(x: T) -> core.Callback0<Int> { return core.callback0(| | captures(move x) ..); }`.

## Only this check rejects it, and without it the program is unsound

| Probe | Without | Why the other rules miss it | Pinned |
|---|---|---|---|
| `val cb = keep(View::Of(&h)); eat(move h); cb.call()` | 134 | A reference inside a value takes no loan; the origin analysis compares scopes | `referent_moved_while_held` |
| The same with `h = [9, 9, 9];` | 9 instead of 42 (the borrowed array was replaced) | same | `referent_assigned_while_held` |
| The instance sends the callback through a channel; the referent's block ends; the receiver calls it | 134 | Two handles of one storage (known limit of the origin analysis) | `sent_through_a_channel` |
| The instance binds the callback, then `conc.spawn(move cb)` | 134 | The borrow checker looks at a lambda written as the argument, not at a binding | `bound_then_spawned` |
| A lambda stored as `Fn(..)` returns `keepv(View::Of(&h))` for a local array `h` | 134 | Its body is not analysed at all: a defect, filed as `work/finding-stored-function-body-not-origin-checked` | `called_in_a_stored_function` (existing test; the same shape with `keep(&h)`, where the callback does not read `h`: 42 without the check) |

## Only this check rejects it; the referent outlives the callback (without the check: 42)

Plain code refuses the same captures (`E_ESCAPE_REF_CAPTURE`, also when `h` is a reference parameter). The first two
rows above are what happens when a program of this kind is changed a little, so the rule cannot be relaxed to "accept
when the scopes fit" without loans for references inside values.

| Probe | Pinned |
|---|---|
| Returned by the instance, held by the caller in the referent's scope | `returned_and_held_by_the_caller` |
| The same with `&mut Handle`; with a `Callback1` | `mutable_reference`; `callback_with_a_parameter` |
| `make(h: &Handle)` returns `keep(h)` | `made_from_a_reference_parameter` |
| Implicit capture; implicit capture by a `match` | `implicit_capture`, `implicit_capture_by_a_match` |
| Kept in a struct field, a variant arm, a re-assigned local | `in_a_struct_field`, `in_a_variant_arm`, `assigned_to_a_local` |
| Assigned to a field or pushed to an array through a `&mut` parameter; stored by a method in its receiver | `assigned_through_a_parameter`, `pushed_through_a_parameter`, `stored_by_a_method_in_its_receiver` |
| Captured by another callback | `captured_by_another_callback` |
| Instance asked for by a function reference that is called; by one that is never called | `function_reference`; `function_reference_never_called` |
| Instance asked for in a function that is never called | `called_in_a_function_never_called` |
| Instance asked for by a generic caller; by a lambda body (made late) | `two_instances_through_a_generic_caller` (without the check 126, the intended sum of three 42); `called_in_a_boxed_callback` |
| Template from a package, held by the consumer | `test_template_from_a_package_held_by_the_consumer_is_rejected`; with generic helpers: the five cases of `test_package_template_with_a_retaining_generic_helper_is_rejected` (existing) |
| Instance inside an emitted package (without the check the package is written; not run) | `test_instance_held_inside_an_emitted_package_is_rejected` |

## Another rule rejects it first

| Probe | Rule |
|---|---|
| The callback is returned past its referent | return rule |
| Pushed to an outer array from an inner block; set in the global registry | store rule |
| `conc.spawn(core.callback0(..))` in an instance, also a late one, also through a helper that spawns | borrow checker, `E_ESCAPE_THREAD` |
| Implicit borrow (`Val::v(&x)` without a capture list) | `E_CALLBACK_BORROWED_CAPTURE` on the template: the capture kind does not depend on the type argument |
| The type argument is a struct with a direct `&T` field and the method captures `self` | "lambda capturing borrowed aggregate cannot escape .." |

Not covered by any rule: a callback that is only called where it was made, after its referent was moved (plain and
generic code). Added to `work/finding-local-callback-borrow-not-tracked`.

## Which message for a returned callback

The return rule's. Recommended: **no ordering change.**

- It is at the user's `return`, names the variable that dies, and a check-only run gives it too. The capture message
  is inside the generic function, possibly in a package the user cannot edit; the user's call is only in its note.
- Showing the capture message first needs the instances. They do not exist when the origin analysis reports, and are
  not made for a program with errors, so a build would have to go on past an error, and a check-only run and a build
  would report different errors for one program.

The return message has one weakness. It suggests that `h` only has to live longer. If the user then takes `h` as a
`&Handle` parameter, the next error is `E_ESCAPE_REF_CAPTURE` (probe `make(h: &Handle)` above). **Proposed, not
implemented, for the owner:** when the returned or stored value is a callback, the return and store rules add a note:
"a callback that leaves the function that makes it may not hold a reference; capture an owned value, or pass the
reference as a call argument". It needs only the type of the value, keeps the order, and works in a check-only run.
