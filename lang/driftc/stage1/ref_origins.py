# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Origin analysis: where can the references held by a value point?

One analysis answers that question for every expression of a function, and
these rules are checked against the answer:

- Return rule: a returned value may not hold a reference to a local or a
  temporary of the returning function.
- Store rule: a reference may not be written into a place that lives longer
  than what it points at: an outer local, anything reached through a
  parameter, or a place that is kept forever (the global registries). The
  locals of one scope are destroyed in reverse order of declaration, so of two
  locals of the same scope the one declared first lives longer. When they are
  destroyed only destructors still run in that scope: a reference to the later
  one that is stored in the earlier one is an error only if a destructor can
  read it (the destructor rule below).
- Block rule: the value that a match arm, a `catch` arm or an `unsafe`
  expression ends with may not hold a reference to a local of that block, or
  to a temporary that ends with it. No store is made when such a value
  initialises a new local or goes straight into a call, so the store rule
  does not see it. A temporary made in a match arm ends with the arm, also
  one made by the value itself. A temporary made by the value of an `unsafe`
  expression or of a `catch` arm lives on in the surrounding scope; one made
  by a statement of the block ends with the block.

- Destructor rule: everything that a local or a temporary with a destructor
  that can read a reference reaches, also through other locals, must outlive
  it (`_check_destructors`). A type has such a destructor if a value of it can
  run one that reads a reference, at any depth; an interface value and a type
  variable hide what they hold and count (`destructor_reads`). Parameters are
  declared in order, before every local; a temporary is made where its
  expression is and counts until its block ends. Such a value may not reach
  itself either: it is moved out of its place before its destructor runs. A
  temporary made by the value of a `catch` arm or of an `unsafe` expression
  may not hold a reference to a local of the block (`_check_temp`). A value
  whose destructor reads a local through a raw pointer to it (the guard that
  `std.runtime.ScopedStack.push` returns) may not be stored by safe code in a
  local that lives longer than that one, or through a parameter (`_check_view`,
  `_viewed_locals`). Only stores are held against this: a raw pointer is not a
  borrow, so returning such a value or moving the local away is not seen.

The rules apply to every type that can hold a reference, as answered by
`TypeTable.contains_ref`: `&T` itself, `Optional<&T>`, a variant arm, a struct
field at any depth, an array element, a type argument, and values whose type
hides what they hold (an interface value, a type variable, a closure).

Model
-----
The analysis works on regions of storage, named by atoms:

- `L(b)`: the storage of local binding `b` (a by-value parameter and a
  temporary are locals too),
- `H(b)`: the same storage, reached through a raw pointer. It aliases `L(b)`,
  but holding it is not a borrow of `b`: raw-pointer views are outside the
  rules (unsafe code vouches for them); what the storage holds still counts,
- `A(i)`: what the references in parameter `i` point at; `HA(i)` is the same
  storage reached through a raw pointer,
- `B(i)`: everything reachable through further references from `A(i)`,
- `M(i)`: a mark next to a `B(i)`: the reference leads through a `&mut` or a
  raw pointer that is stored there. Only the borrow checker asks for it (the
  result of such a call keeps the argument itself borrowed); no rule here
  looks at it, and it is not a region of its own,
- `G(b)`: the mark that `M(i)` becomes at a call whose argument is local `b`,
  if `b` has a destructor (a lock guard, a box): the reference is valid only
  until that runs, so the rules treat it as a reference to `b`. Nothing is
  stored in `b` through it, so it is not a region either,
- `RAW`: storage behind a raw pointer of unknown provenance.

The origin of an expression is the set of regions the references inside its
value may point into. A binding's origin is the union over its initializer,
every assignment to it or into it, and its match position: the analysis is
flow-insensitive inside a function and iterates to a fixed point.

Calls go through a per-function summary: which parameters the result derives
from (`A(i)`: it points where the argument points; `B(i)`: it holds references
copied out of what the argument points at, with `M(i)` if they lead through a
`&mut` or a raw pointer there), which parameters may receive
references from which others, and which parameters are kept forever. The
summaries are computed for all functions together, to a fixed point, so a
store made by a callee of a callee is seen at the outermost call. A callee
that cannot be looked into (no body, an unknown callable) gets a summary from
its parameter types: the result may derive from every argument, what a `&mut`
argument points at may receive every other argument, and an argument that may
be a closure may be called with every other argument. A call of an interface
method may do what any implementation of that method in the program does.
Generic functions are analysed once, as templates; a type variable counts as
a type that can hold a reference.

A trait method called on a type variable is judged by its parameter types.
They do not show everything: an implementation can store an argument through
a shared receiver (in a `core.Cell`) or keep it for good. The implementations
that do such a thing are found with the summaries (`beyond_types`); most
programs have none. When there is one, every generic function gets a second
summary (`involved_summaries`), in which a trait method called on a type
variable also does what any implementation of the trait does. A call uses the
second summary when one of its type arguments is, or is built from, a type
that such an implementation is written for, or when its type arguments are not
known (`_involved_call`). In the second summary the type variables are not told
apart, nor the traits. An error in the body of a generic function that only
the second pass over it finds is reported when a call reaches that pass.
A lambda without captures that became a function (below) belongs to the
function it is written in: in a generic function it has a second summary too,
its second pass counts when that of the function does, and the function value
says which of the two passes made it (`involved_fn_refs`).

A package carries the summaries of its functions (`origin_summaries` in the
module payload, `export_summaries`). A compilation that loads the package
does not type-check the bodies of its generic functions again and takes
their summaries from there (`external_summaries`). That includes what a
generic function keeps only for some type arguments (`CLOC`, `CX`, below).
The list is part of the payload format: a compilation refuses a package
whose module payload has no such list, or whose list holds an entry or an
atom this compiler does not know (`origin_summaries_problem`), and asks for
the package to be rebuilt. A call of a generic function of a package that
the list has no entry for is an error too (`MSG_PACKAGE_NO_SUMMARY`). There is
no second way to read a package. When a summary names a lambda that became a
function (a function that returns one), the list has an entry for that lambda
as well, and a call of one without an entry is the same error.

A summary read from a package knows the interface implementations its own
build had. The program that uses the package may have more: its own, or those
of another package. When any function of a package, generic or not, calls a
method that such an implementation has, the driver type-checks the generic
functions of the packages again (`package_functions_to_check_again`) and hands
their bodies to the analysis like those of the program (`checked_again`): the
summaries are computed anew, with every implementation of the program. (The
functions that are not generic are type-checked in every program that uses the
package.) All generic functions are checked, not only the callers of the
method: one that calls a function that calls the method has a summary that
depends on it too. When a body
cannot be checked here, its summary is not used, and a call of the function is
an error (`MSG_PACKAGE_NOT_CHECKED`).

A package does not carry the second summary of a generic function
(`involved_summaries`), nor does it know the trait implementations of the
program. When the analysis has found an implementation that does more than its
types say (`implementations_beyond_types`) and a package calls a method of
that name, the driver type-checks the generic functions in the same way and
runs the analysis again, until no such implementation is new.
The lambdas in these bodies that became functions are analysed with them.

A lambda body is checked where it is written, as a function of its own: its
parameters are the parameters, its returns are held against its own result
type, and the variables of the enclosing function that it uses outlive it.
A closure value carries an atom `F(n)` naming the lambda it was made from, so
that the place that calls it, directly or by handing it to a function that
calls it, applies what the body does to the arguments: a store into a
captured variable is held against that variable there.

A lambda without captures that is given a function type is a function of its
own: the type checker takes it out of the enclosing body and leaves a function
value there (`HFnPtrConst`; the lambda is kept in a `LambdaFnSpec`, where the
functions its own body uses as values are `HFnPtrConst` too). Its body
is analysed like the body of a named function, with the types of the function
it was written in (`lambda_specs`), and has a summary under its generated name.

A named function used as a value carries `FN(n)` in the same way, and so does
a lambda that became a function. A summary
also says which callable parameters the function calls, and with what
(`K(i, pos)`; `KM` when the callable takes that argument by `&mut`), and that
the result holds what such a call gives (`KR(i)`), so that a lambda or a
function handed to it is applied at the call that hands it over. A callable
that came out of a call nobody can look into is `UKF`: calling it is judged
by the parameter types, as above.

What such a call does to the storage of the function that makes it, only that
function can check, and it does not know the callable. When it calls a
callable parameter with a local `b` of its own, the result may be a reference
to `b` (`KL(b)`), and a local the callable takes by `&mut` may receive one
(`KS(b)`); both also receive what `b` holds. No rule reports `KL` or `KS` in
that function. When such a reference reaches a place `b` does not outlive,
the summary says so (`KX(i)`), and the call that hands over a callable which
gives its argument back, or stores one argument through another, is reported.

A function can also pass its callable parameter on, to a callee that calls it
with a local of the callee. When that callee has returned, its local is gone,
and what the callable handed back for it (`KD(i)`) is a reference past its
referent wherever the forwarding function has it: in a local, in a field, as
the argument of the next call. That is a `KX(i)` fact of the forwarding
function at once, with no place to compare lifetimes with (`_call_result`,
`_store`); so is a local of the forwarding function that the callable takes
by `&mut` next to the callee's local (`_callable_param_effects`). Only a
result that the forwarding function returns as it is, and a store the callee
made through a parameter of the forwarding function, are left to the caller
of the forwarding function: it is told what the result holds and what its
place receives, and reports that.

Inside a generic function, a value whose type can hold a reference only if a
type variable stands for such a type (`R`, `Optional<R>`) cannot hold a
reference to a local of that function unless a callback or a generic callee
put it there. Such a reference is kept as `CL(b)`, which no rule reports in
the template: whether it exists depends on the type argument. The summary of
the template tells the call that knows the type argument instead. The result
may hold a reference to a local of the callee (`LOC`). A parameter, a
captured variable or the argument of a callable parameter receives one if a
type argument holds a reference (`CLOC`). The function keeps one in a place
of its own that outlives the local, under the same condition (`(CX, LOC)`).
A call whose type arguments are concrete decides (`_type_args_hold`): when
one of them holds a reference, a `CLOC` is a local that is already gone and
is held against the caller's places, and a `CX` fact is reported at the
call; when none does, nothing was kept. A call in a generic function that
passes a type variable of its own on hands both facts to its own callers: a
`CLOC` becomes a conditional local of a callee that has returned, and a
store of it into a local of the forwarding function is a `CX` fact of that
function. The result of such a call, when it holds a local of the callee, is
a `CX` fact too unless the forwarding function returns it as it is: declared
into a local, put in a field or used as a temporary, it is held past its
referent. Every walk of a body records these facts, not only the one that
reports, so the summary does not depend on which walk made it.
Nothing here waits for the instance to be checked, so a check without a
build, and a program that takes the generic function from a package, get the
answer a build of one source gets (but see shared storage under Limits). The
type arguments of a call are not told
apart: a function with two type variables that keeps a value of only one of
them is rejected when the other one stands for a type that holds a reference.

The borrow checker uses the answers too (`BorrowFacts`): which operands the
result of a call may point into, or hold references out of, decides what stays
borrowed while the result is in use. The analysis itself does not look at the
order of statements; whether the referent is changed or moved while the result
is used is found there.

The analysis fails closed: an expression form it does not know yields the
`UNK` origin, which no rule accepts. A value that holds it is an error where
it is returned (`MSG_RETURN_UNTRACED`), stored (`MSG_STORE_UNTRACED`), passed
to a retaining parameter (`MSG_RETAIN_UNTRACED`) or left as the value of a
block (`MSG_BLOCK_UNTRACED`). An assignment whose target is not a place the
analysis can name (`MSG_STORE_NO_PLACE`) and a local without a recorded scope
(`MSG_SCOPE_UNKNOWN`) are errors as well, never "it lives long enough". A
function pointer that names no function is an unknown function (`UKF`).

Limits
------
No iteration is cut short. The three fixed points (the origins inside one
body, the summaries of all functions, the calls a callee makes through the
callables it was handed) run until nothing changes; each only adds atoms to
sets over a finite universe, and the summaries are joined with their previous
value, so each ends. A callable is applied to one set of arguments once per
walk of a body (`_apply_callable`): an application that is met again while it
is being worked out, as when a closure reaches itself through the struct it
is stored in, gives what is known of it so far, and the walk is repeated
until that no longer grows. The one limit is `_MAX_CALL_DEPTH`, on different
applications nested inside each other at one call. A call that reaches it is
rejected (`MSG_CALL_TOO_DEEP`), whether or not a reference escapes in it: the
analysis neither accepts what it did not follow nor goes on without end.

Not followed, and accepted: a callee that cannot be looked into is taken to
call a closure it is handed with what it was handed, not with a local of its
own. Storage that two handles share (a clone of an `Arc` that a callee made
and handed out some other way than as its result for that argument, the two
halves of a channel) is not known to be one storage, but no reference can be
stored through either handle: `shared_storage.py` rejects an `Arc` over a type
that stores one.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Callable, Iterable, Mapping

from lang.driftc.core.diagnostics import Diagnostic
from lang.driftc.core.function_id import FunctionId, function_id_from_obj, function_id_to_obj
from lang.driftc.core.internal_names import is_lambda_fn_name
from lang.driftc.core.span import Span
from lang.driftc.core.types_core import ContainsRef, TypeId, TypeKind, TypeTable
from lang.driftc.stage1 import hir_nodes as H
from lang.driftc.stage1.call_info import CallTargetKind, IntrinsicKind
from lang.driftc.stage1.closures import HCaptureKind
from lang.driftc.stage1.node_ids import iter_hir_walk

Atom = tuple

_RAW: Atom = ("RAW", 0)
_UNK: Atom = ("UNK", 0)
# Summary only: a local of the callee. At the call it becomes the region of a local that is already gone.
_LOC: Atom = ("LOC", 0)
# A callable nothing is known about: a closure that came out of a call, or was made in a function that returned it.
_UKF: Atom = ("UKF", 0)
_PARAM_KINDS = ("A", "HA", "B")
# What a summary can say a value holds besides what the parameters hold: the result of calling the callable in a
# parameter (`KR(i)`), a named function (`FN(n)`), an unknown callable.
_CARRIED_KINDS = ("KR", "FN", "UKF")
_CALLABLE_ATOMS = ("F", "FN")
# The atoms a summary of a named function is made of: what a package may carry.
_SUMMARY_KINDS = ("A", "HA", "B", "M", "VA", "RAW", "LOC", "FN", "UKF", "K", "KM", "KR", "KX", "CLOC", "CX")
# Summary of a generic function only. `CLOC`: a local of the callee, if a type argument of the call is a type that
# holds a reference (what `CL(b)` becomes when it is stored through a parameter or handed to a callable parameter).
# `(CX, LOC)`: under the same condition the function keeps a reference to a local of its own where that local does
# not live long enough. The call that makes the type argument concrete decides both (`_type_args_hold`).
_CLOC: Atom = ("CLOC", 0)
_CX: Atom = ("CX", 0)
# Inside the function that calls a callable parameter with a local `b` of its own: a reference to `b`, if the callable
# hands its argument back (`KL(b)`, always next to the `KR` of that call) or stores it through another argument it
# takes by `&mut` (`KS(b)`). Only the caller knows the callable, so no rule reports these; see `_keeps`.
_HANDED_KINDS = ("KL", "KS")
# Inside a function that passes a callable parameter on: `KD(i)` is what the callable in parameter `i` handed back
# after a callee that has returned called it with a local of its own. If the callable hands its argument back, that is
# a reference to a local that is gone already, wherever this function puts it (`_call_result`, `_store`).
# The pseudo binding that stands for a local of a function that has returned, and the scope nothing lives in.
_DEAD_BID = -(1 << 40)
_DEAD: Atom = ("L", _DEAD_BID)
# The same local where only a type argument decides whether a reference to it exists (what `CLOC` becomes at a call
# that passes a type variable on).
_CL_DEAD: Atom = ("CL", _DEAD_BID)
_GONE = (_DEAD, _CL_DEAD)
_DEAD_SCOPE = -3
# `K(i, pos)`: the callable in parameter `i` (or reachable through it) is called with this as argument `pos`;
# `KM(i, pos)`: the same, and the callable takes that argument by `&mut` to something that can hold a reference.
_K_ANY = 255
# How deep callables may be applied inside callables at one call. A callable that is already being applied with the
# same arguments is not applied again (`_apply_callable`), so recursion does not count; only a chain of that many
# different applications reaches the limit, and the call is then reported (`MSG_CALL_TOO_DEEP`). The limit guards the
# compiler's own stack (about six frames per level); it is far above what a table of handlers that call each other
# through the table needs, which nests as deep as the table is long.
_MAX_CALL_DEPTH = 512

MSG_RETURN_REF = "reference return must be derived from a reference parameter (MVP escape rule)"
MSG_RETURN_REF_SINGLE = "reference return must derive from a single reference parameter (cannot return from different params)"
MSG_RETURN_REF_MUT = "mutable reference return must derive from an &mut parameter"
MSG_RETURN_AGGREGATE = "borrowed aggregate return must derive from a reference parameter (MVP escape rule)"
MSG_RETURN_AGGREGATE_SINGLE = "borrowed aggregate return must derive from a single reference parameter (cannot return from different params)"
MSG_RETURN_AGGREGATE_MUT = "borrowed aggregate return with mutable references must derive from an &mut parameter"
MSG_RETURN_HOLDS = "returned value holds a reference to {what}, which does not outlive the function (MVP escape rule)"
MSG_RETURN_UNTRACED = "returned value may hold a reference the compiler cannot trace to a parameter (MVP escape rule)"
MSG_STORE_LOCAL = "cannot store a reference to {what} in '{target}': {what} does not live as long as '{target}'"
MSG_STORE_THROUGH = "cannot store a reference to {what} in '{target}': {holder} has a destructor that can read it through '{target}', and {what} does not live as long as {holder}"
MSG_STORE_ITSELF = "cannot store a reference to {what} in '{target}': {what} has a destructor that can read the reference, and it runs after the value has left its place"
MSG_TEMP_HOLDS = "this temporary holds a reference to {what}, which does not live as long as the temporary, and has a destructor that can read it"
MSG_STORE_PARAM = "cannot store a reference to {what} through {role} '{target}': {what} does not outlive the call"
MSG_STORE_RETAINED = "cannot pass a reference to {what} to retaining parameter '{target}': {what} does not outlive the call"
MSG_BLOCK_VALUE = "the value of this block holds a reference to {what}, which does not outlive the block (MVP escape rule)"
MSG_STORE_UNTRACED = "stored value may hold a reference the compiler cannot trace (MVP escape rule)"
MSG_BLOCK_UNTRACED = "the value of this block may hold a reference the compiler cannot trace (MVP escape rule)"
MSG_RETAIN_UNTRACED = "value passed to retaining parameter '{target}' may hold a reference the compiler cannot trace (MVP escape rule)"
MSG_STORE_NO_PLACE = "internal compiler error: the escape analysis cannot name the place this assignment writes; the program is not accepted (MVP escape rule)"
MSG_SCOPE_UNKNOWN = "internal compiler error: the escape analysis does not know how long {what} lives; the program is not accepted (MVP escape rule)"
MSG_PACKAGE_NO_SUMMARY = "the package of the called function '{name}' carries no origin summary for it; rebuild the package with this compiler (MVP escape rule)"
MSG_PACKAGE_NOT_CHECKED = "the program implements {what} that a package calls, and the body of the called package function '{name}' cannot be checked with that implementation; the program is not accepted (MVP escape rule)"
# Appended to a violation found in the body of a package function that is checked again.
MSG_IN_PACKAGE_SUFFIX = " (in a function of package '{package}', with the {what} implementations of this program)"
MSG_CALL_RETURNS_LOCAL = "call result holds a reference to a local of the called function, which does not outlive the call (MVP escape rule)"
MSG_CALL_GENERIC_KEEPS = "the called generic function keeps a reference to a local of its own longer than that local when a type argument holds a reference, as one does at this call (MVP escape rule)"
MSG_CALL_TOO_DEEP = "this call applies callables inside callables more than {limit} levels deep; the compiler cannot follow references through it (MVP escape rule)"
MSG_CALL_KEEPS_LOCAL = "the callable passed to this call hands back or stores a reference to its argument, and the called function keeps that reference longer than the local it points at (MVP escape rule)"


def _A(i: int) -> Atom:
	return ("A", i)


def _HA(i: int) -> Atom:
	return ("HA", i)


def _B(i: int) -> Atom:
	return ("B", i)


def _M(i: int) -> Atom:
	"""The mark of a reference that leads through a `&mut` or a raw pointer stored in what parameter `i` points at."""
	return ("M", i)


def _VA(i: int) -> Atom:
	"""Summary only: the buffer behind the `RawBuffer` in parameter `i` (see `_instantiate`)."""
	return ("VA", i)


def _CV(i: int) -> Atom:
	"""Summary of a lambda only: the storage of captured variable `i` itself."""
	return ("CV", i)


def _HCV(i: int) -> Atom:
	"""Summary of a lambda only: the same storage, reached through a raw pointer."""
	return ("HCV", i)


def _K(i: int, pos: int, mutable: bool = False) -> Atom:
	return ("KM" if mutable else "K", i * 256 + min(pos, _K_ANY))


def _KR(i: int) -> Atom:
	return ("KR", i)


def _KX(i: int) -> Atom:
	"""Summary only, as the target of a store edge `(KX(i), LOC)`: the function keeps what the callable in parameter
	`i` hands back or stores longer than a local of its own that it called the callable with, or holds it at all after
	a function it passed the callable on to called it with a local of that function."""
	return ("KX", i)


def _KD(i: int) -> Atom:
	return ("KD", i)


@dataclass(frozen=True)
class OriginSummary:
	"""What a call does to references, in terms of the callee's parameters.

	`ret`: parameter atoms the result derives from. `stores`: pairs
	`(target, source)`: the storage named by `target` may receive references
	named by `source`. `retained`: parameters whose references are kept past
	the call, for as long as the program runs.
	"""

	ret: frozenset = frozenset()
	stores: frozenset = frozenset()
	retained: frozenset = frozenset()


@dataclass(frozen=True)
class CallSource:
	"""An operand of a call that the result of the call may borrow from; the borrow checker keeps it borrowed.

	`points`: the result may point where the operand points (for a place that the call borrows: into that place).
	`holds`: the result may hold references copied out of what the operand points at.
	`through`: such a reference may lead through a `&mut` or a raw pointer stored there, so that it is valid only as long as
	nobody else uses the operand.
	"""

	operand: H.HExpr
	by_ref: bool  # The callee takes it as a reference, also when the call is written with the place itself.
	by_mut: bool  # As an `&mut`.
	points: bool
	holds: bool
	through: bool = False


@dataclass
class BorrowFacts:
	"""What the origin analysis tells the borrow checker about a program."""

	# What the result of each call borrows, by the identity of the call node (kept next to it, so that the identity stays
	# taken).
	call_sources: dict[int, tuple[H.HExpr, tuple[CallSource, ...]]] = field(default_factory=dict)
	# `RefOriginAnalysis.destructor_reads`.
	destructor_reads: Callable[[TypeId], bool] = lambda ty: False
	# Adds the calls of a body that was typed after the analysis ran (`RefOriginAnalysis.note_body`).
	note_body: Callable[[FunctionId, object], None] | None = None


_EMPTY_SUMMARY = OriginSummary()


def _summary(ret: Iterable[Atom] = (), stores: Iterable[tuple[Atom, Atom]] = ()) -> OriginSummary:
	return OriginSummary(ret=frozenset(ret), stores=frozenset(stores))


_CALLBACK_SUMMARY = _summary(ret=[_A(0)])

# Compiler intrinsics have no body to analyse; these are their summaries.
_INTRINSIC_SUMMARIES: dict[IntrinsicKind, OriginSummary] = {
	IntrinsicKind.SWAP: _summary(stores=[(_A(0), _B(1)), (_A(1), _B(0))]),
	IntrinsicKind.REPLACE: _summary(ret=[_B(0)], stores=[(_A(0), _A(1))]),
	IntrinsicKind.RAWBUFFER_PTR: _summary(ret=[_HA(0)]),
	IntrinsicKind.RAWBUFFER_FROM_PARTS: _summary(ret=[_A(0)]),
	IntrinsicKind.RAW_PTR_AT_REF: _summary(ret=[_VA(0)]),
	IntrinsicKind.RAW_PTR_AT_MUT: _summary(ret=[_VA(0)]),
	IntrinsicKind.RAW_WRITE: _summary(stores=[(_A(0), _A(2))]),
	IntrinsicKind.RAW_READ: _summary(ret=[_B(0)]),
	IntrinsicKind.PTR_FROM_REF: _summary(ret=[_HA(0)]),
	IntrinsicKind.PTR_FROM_REF_MUT: _summary(ret=[_HA(0)]),
	IntrinsicKind.PTR_OFFSET: _summary(ret=[_A(0)]),
	IntrinsicKind.PTR_READ: _summary(ret=[_B(0)]),
	IntrinsicKind.PTR_WRITE: _summary(stores=[(_A(0), _A(1))]),
	IntrinsicKind.PTR_AS_MUT_REF: _summary(ret=[_A(0)]),
	IntrinsicKind.MAYBE_WRITE: _summary(ret=[_A(0)], stores=[(_A(0), _A(1))]),
	IntrinsicKind.MAYBE_ASSUME_INIT_REF: _summary(ret=[_A(0)]),
	IntrinsicKind.MAYBE_ASSUME_INIT_MUT: _summary(ret=[_A(0)]),
	IntrinsicKind.MAYBE_ASSUME_INIT_READ: _summary(ret=[_B(0)]),
	IntrinsicKind.ARC_CLONE: _summary(ret=[_HA(0)]),
	IntrinsicKind.ARC_GET: _summary(ret=[_A(0)]),
	IntrinsicKind.ARC_AS_INTERFACE: _summary(ret=[_HA(0)]),
}
for _kind in IntrinsicKind:
	if _kind.name.startswith("CALLBACK"):
		_INTRINSIC_SUMMARIES[_kind] = _CALLBACK_SUMMARY
# Intrinsics that neither return nor store a reference, whatever their types say.
for _kind in (
	IntrinsicKind.WRAPPING_ADD_U64, IntrinsicKind.WRAPPING_MUL_U64, IntrinsicKind.BYTE_LENGTH, IntrinsicKind.STRING_BYTE_AT,
	IntrinsicKind.STRING_BYTES_BASE, IntrinsicKind.STRING_EQ, IntrinsicKind.STRING_CONCAT, IntrinsicKind.TYPE_ID, IntrinsicKind.DROP_VALUE,
	IntrinsicKind.RAW_ALLOC, IntrinsicKind.RAW_DEALLOC, IntrinsicKind.RAWBUFFER_CAP, IntrinsicKind.RAWBUFFER_EMPTY, IntrinsicKind.PTR_IS_NULL,
	IntrinsicKind.MAYBE_UNINIT, IntrinsicKind.ARC_DESTROY,
):
	_INTRINSIC_SUMMARIES[_kind] = _EMPTY_SUMMARY

# Built-in Array methods (`lang.__intrinsic::__method::<name>`); the receiver is parameter 0.
_INTRINSIC_METHOD_MODULE = "lang.__intrinsic"
_INTRINSIC_METHOD_PREFIX = "__method::"
_ARRAY_METHOD_SUMMARIES: dict[str, OriginSummary] = {
	"get": _summary(ret=[_A(0)]),
	"dup": _summary(ret=[_B(0)]),
	"ref_at": _summary(ret=[_A(0)]),
	"range": _summary(ret=[_A(0)]),
	"range_mut": _summary(ret=[_A(0)]),
	"pop": _summary(ret=[_B(0)]),
	"remove": _summary(ret=[_B(0)]),
	"swap_remove": _summary(ret=[_B(0)]),
	"push": _summary(stores=[(_A(0), _A(1))]),
	# `extend` copies the elements out of the array its argument points at.
	"extend": _summary(stores=[(_A(0), _B(1))]),
	"insert": _summary(stores=[(_A(0), _A(2))]),
	"set": _summary(stores=[(_A(0), _A(2))]),
}
for _name in ("len", "cap", "capacity", "gen", "swap", "clear", "reserve", "shrink_to_fit", "truncate", "remove_range"):
	_ARRAY_METHOD_SUMMARIES[_name] = _EMPTY_SUMMARY

# Parameters that keep what they are given for as long as the program runs. The
# registries store through a raw pointer, which hides the store from the analysis.
_RETAINING_PARAMS: dict[tuple[str, str], tuple[int, ...]] = {
	("lang.thread", "runtime_registry_set"): (1,),
	("lang.thread", "runtime_thread_registry_set"): (1,),
}

_CLOSURE_KINDS = (TypeKind.FUNCTION, TypeKind.UNKNOWN)
_RAW_OR_CLOSURE_KINDS = (TypeKind.RAW_PTR,) + _CLOSURE_KINDS
# Types whose values hide what they hold, whatever a type variable stands for.
_OPAQUE_KINDS = (TypeKind.INTERFACE, TypeKind.FUNCTION, TypeKind.UNKNOWN)
_CALLABLE_KINDS = (TypeKind.INTERFACE, TypeKind.FUNCTION, TypeKind.UNKNOWN, TypeKind.TYPEVAR)


def _first_span(*nodes: object) -> Span:
	"""The first source position among these nodes, else the first one found inside them."""
	for node in nodes:
		span = getattr(node, "loc", None)
		if isinstance(span, Span) and span.line is not None:
			return span
	stack: list[object] = [n for n in reversed(nodes) if n is not None]
	while stack:
		cur = stack.pop()
		for name in ("loc", "span"):
			span = getattr(cur, name, None)
			if isinstance(span, Span) and span.line is not None:
				return span
		children: list[object] = []
		for name in getattr(cur, "__dataclass_fields__", None) or ():
			val = getattr(cur, name, None)
			if isinstance(val, (H.HNode, H.HKwArg)):
				children.append(val)
			elif isinstance(val, list):
				children.extend(v for v in val if isinstance(v, (H.HNode, H.HKwArg)))
		stack.extend(reversed(children))
	return Span()

# Scope ids: 0 is the function body (parameters live there too); captured variables of a lambda body live outside it.
_OUTER_SCOPE = -2


class RefOriginAnalysis:
	"""Summaries of all analysed functions, and the checks that use them."""

	def __init__(
		self,
		*,
		type_table: TypeTable,
		signatures_by_id: Mapping[FunctionId, object] | None = None,
		function_keys_by_fn_id: Mapping[FunctionId, object] | None = None,
		lenient: bool = False,
		external_summaries: Mapping[FunctionId, object] | None = None,
		package_functions: Iterable[FunctionId] = (),
		checked_again: Mapping[FunctionId, object | None] | None = None,
		lambda_specs: Iterable[object] = (),
		checked_again_for_trait: bool = False,
	) -> None:
		self.type_table = type_table
		# The program already has type errors. Its typed bodies may be incomplete, so a form the analysis cannot
		# follow is not reported on top of them, and a body it cannot walk is left out.
		self.lenient = lenient
		self.signatures_by_id: Mapping[FunctionId, object] = signatures_by_id or {}
		self.summaries: dict[FunctionId, OriginSummary] = {}
		# `BorrowFacts.call_sources`; filled by the walks that report.
		self.call_sources: dict[int, tuple[H.HExpr, tuple[CallSource, ...]]] = {}
		# The same by pass: a generic function may be walked twice (`involved_summaries`), and a call borrows what either finds.
		self._pass_sources: dict[tuple[int, bool], tuple[CallSource, ...]] = {}
		# A generic function has a second summary, for the calls whose type arguments involve a type with a trait
		# implementation that does more than its parameter types say (`implementations_beyond_types`). `beyond_types` are
		# those implementations and `beyond_heads` the types they are written for (`_head`). Empty in nearly every program.
		self.involved_summaries: dict[FunctionId, OriginSummary] = {}
		self.beyond_types: set[FunctionId] = set()
		self.beyond_heads: set[tuple] = set()
		self._fn_by_key: dict[object, FunctionId] = {}
		for fn_id, key in (function_keys_by_fn_id or {}).items():
			self._fn_by_key.setdefault(key, fn_id)
		self._holds_cache: dict[TypeId, bool] = {}
		self._borrow_free_cache: dict[TypeId, bool] = {}
		self._ret_kind_cache: dict[TypeId, tuple[str, bool]] = {}
		self._conditional_cache: dict[TypeId, bool] = {}
		self._callable_cache: dict[TypeId, bool] = {}
		self._exclusive_cache: dict[TypeId, bool] = {}
		self._runs_destructor_cache: dict[TypeId, bool] = {}
		self._destructor_cache: dict[TypeId, bool] = {}
		self._views_cache: dict[tuple[TypeId, bool], tuple[frozenset[TypeId], frozenset[TypeId]]] = {}
		self._all_views_cache: frozenset[TypeId] | None = None
		self._destructor_names: set[tuple[str | None, str]] | None = None
		# Methods written in `implement <interface> for <type>` blocks, by method name: what an interface call may reach.
		self._impl_methods: dict[str, list[tuple[FunctionId, object]]] = {}
		for fn_id, sig in self.signatures_by_id.items():
			method = getattr(sig, "method_name", None)
			if method and getattr(sig, "impl_trait_name", None) and not getattr(sig, "is_wrapper", False):
				self._impl_methods.setdefault(method, []).append((fn_id, sig))
		self._family_cache: dict[TypeId, set[tuple[str, str]]] = {}
		# Named functions used as values: the `FN` atoms, valid in every function of the program.
		self.fn_refs: list[FunctionId] = []
		self._fn_ref_index: dict[tuple[FunctionId, bool], int] = {}
		# Those that stand for a lambda of a generic function as its second pass sees it (`involved_summaries`).
		self.involved_fn_refs: set[int] = set()
		# Functions whose body is not in this compilation (a generic function of a package): the package says what a call
		# does. A function analysed here replaces what a package said about it.
		self._analysed: list[FunctionId] = []
		for fn_id, obj in (external_summaries or {}).items():
			decoded = self._summary_from_obj(obj)
			if decoded is None:
				# The driver refuses a package whose list it cannot read (`origin_summaries_problem`) before it gets here.
				raise ValueError(f"origin summary of package function '{fn_id.name}' is not well formed")
			self.summaries[fn_id] = decoded
		# The generic functions of the loaded packages. Each must have a summary: a call of one that has none is an error
		# (`_FnPass._summary_of`), never judged by its parameter types alone.
		self.package_functions: frozenset[FunctionId] = frozenset(package_functions)
		# Generic functions of packages whose bodies are analysed here, because the implementations the package was built
		# with are not all there are (`package_functions_to_check_again`). What the package said about them is not used.
		# None: the body could not be checked; a call of the function is an error.
		self.checked_again: Mapping[FunctionId, object | None] = checked_again or {}
		self.checked_again_for_trait = checked_again_for_trait
		for fn_id in self.checked_again:
			self.summaries.pop(fn_id, None)
		# The lambdas that became functions of their own, by generated name.
		self.lambda_specs: dict[FunctionId, object] = {spec.fn_id: spec for spec in lambda_specs}

	# ── summaries in a package ───────────────────────────────────────────

	def _atom_to_obj(self, atom: Atom) -> list:
		if atom[0] == "FN":
			return ["FN", function_id_to_obj(self.fn_refs[atom[1]])]
		return [atom[0], int(atom[1])]

	def _atom_from_obj(self, obj: object) -> Atom | None:
		if not isinstance(obj, list) or len(obj) != 2 or obj[0] not in _SUMMARY_KINDS:
			return None
		if obj[0] == "FN":
			fn_id = function_id_from_obj(obj[1])
			return self.fn_atom(fn_id) if fn_id is not None else None
		return (obj[0], obj[1]) if isinstance(obj[1], int) and not isinstance(obj[1], bool) else None

	def _summary_from_obj(self, obj: object) -> OriginSummary | None:
		"""A summary read from a package. None when it is not well formed."""
		if not isinstance(obj, dict):
			return None
		ret_obj, stores_obj, retained_obj = obj.get("ret"), obj.get("stores"), obj.get("retained")
		if not isinstance(ret_obj, list) or not isinstance(stores_obj, list) or not isinstance(retained_obj, list):
			return None
		ret = [self._atom_from_obj(a) for a in ret_obj]
		stores = [(self._atom_from_obj(e[0]), self._atom_from_obj(e[1])) if isinstance(e, list) and len(e) == 2 else (None, None) for e in stores_obj]
		if any(a is None for a in ret) or any(t is None or src is None for t, src in stores):
			return None
		if any(not isinstance(i, int) or isinstance(i, bool) or i < 0 for i in retained_obj):
			return None
		return OriginSummary(ret=frozenset(ret), stores=frozenset(stores), retained=frozenset(retained_obj))

	def export_summaries(self) -> dict[FunctionId, dict]:
		"""The summaries of the functions analysed here, in the form a package carries them."""
		out: dict[FunctionId, dict] = {}
		for fn_id in self._analysed:
			summary = self.summaries.get(fn_id)
			if summary is None:
				continue
			out[fn_id] = {
				"ret": sorted((self._atom_to_obj(a) for a in summary.ret), key=repr),
				"stores": sorted(([self._atom_to_obj(t), self._atom_to_obj(src)] for t, src in summary.stores), key=repr),
				"retained": sorted(int(i) for i in summary.retained),
			}
		return out

	def note_body(self, fn_id: FunctionId, typed_fn: object) -> None:
		"""Record what the calls of this body borrow (`call_sources`). For the body of a lambda that is type-checked again as
		a function of its own: its rules were checked where the lambda is written, so nothing is reported here."""
		_FnPass(self, fn_id, typed_fn).run(report=True)

	# ── types ────────────────────────────────────────────────────────────

	def may_hold(self, ty: TypeId | None) -> bool:
		"""Can a value of this type carry an origin: a reference, a raw pointer, or something unknown?"""
		if ty is None:
			return True
		hit = self._holds_cache.get(ty)
		if hit is not None:
			return hit
		res = self.type_table.contains_ref(ty) is not ContainsRef.NO or self._holds_kind(ty, _RAW_OR_CLOSURE_KINDS)
		self._holds_cache[ty] = res
		return res

	def _holds_kind(self, ty: TypeId, kinds: tuple) -> bool:
		"""Does a value of this type hold a value of one of these kinds directly (itself, in a field, an arm or an element)?

		`contains_ref` answers NO for a raw pointer and a function value, rightly: neither is a borrow. The analysis
		still follows them: a raw pointer aliases the storage it points into, and a function value may be a closure that
		holds what it captured.
		"""
		seen: set[TypeId] = set()
		stack = [ty]
		while stack:
			tid = stack.pop()
			if tid in seen:
				continue
			seen.add(tid)
			td = self.type_table.get(tid)
			if td.kind in kinds:
				return True
			if td.kind is TypeKind.STRUCT:
				layout = self.struct_fields(tid)
				if layout is not None:
					stack.extend(layout[1])
			elif td.kind is TypeKind.VARIANT:
				inst = self.type_table.get_variant_instance(tid)
				for arm in (inst.arms if inst is not None else []):
					stack.extend(arm.field_types)
			elif td.kind in (TypeKind.ARRAY, TypeKind.FNRESULT):
				stack.extend(td.param_types or [])
		return False

	def holds_exclusive(self, ty: TypeId | None) -> bool:
		"""Can a value of this type store a `&mut` or a raw pointer: itself, in a field, an arm or an element?"""
		if ty is None:
			return True
		hit = self._exclusive_cache.get(ty)
		if hit is None:
			hit = self._exclusive_cache[ty] = self._any_part(ty, lambda _tid, td: td.kind is TypeKind.RAW_PTR or (td.kind is TypeKind.REF and bool(td.ref_mut)), through_refs=False)
		return hit

	def leads_through_exclusive(self, ty: TypeId | None) -> bool:
		"""Can something behind a value of this type be reached only through a `&mut` or a raw pointer stored behind it?"""
		if ty is None:
			return True
		td = self.type_table.get(ty)
		inner = td.param_types[0] if td.kind is TypeKind.REF and td.param_types else ty
		return self._any_part(inner, lambda _tid, td: td.kind in (TypeKind.RAW_PTR, TypeKind.INTERFACE, TypeKind.TYPEVAR, TypeKind.UNKNOWN) or (td.kind is TypeKind.REF and bool(td.ref_mut)), through_refs=True)

	def runs_destructor(self, ty: TypeId | None) -> bool:
		"""Does destroying a value of this type run a destructor written for it or for a field, an arm or an element of it?"""
		if ty is None:
			return True
		hit = self._runs_destructor_cache.get(ty)
		if hit is None:
			hit = self._runs_destructor_cache[ty] = self._any_part(ty, lambda tid, _td: self._has_destructor(tid), through_refs=False, type_args=False)
		return hit

	def may_lead_to(self, ty: TypeId | None, result_ty: TypeId | None) -> bool:
		"""Could a function that gets a value of type `ty` return a reference out of it in a result of type `result_ty`?

		Judged by the types: what a reference in the result points at must be part of what the value reaches. A type that
		hides what it holds, on either side, may."""
		if ty is None or result_ty is None:
			return True
		if not self.may_hold(ty):
			return False
		hides = (TypeKind.INTERFACE, TypeKind.TYPEVAR, TypeKind.UNKNOWN, TypeKind.FUNCTION, TypeKind.RAW_PTR, TypeKind.FORWARD_NOMINAL)
		wanted: set[TypeId] = set()

		def refs_of(_tid: TypeId, td: object) -> bool:
			if td.kind is TypeKind.REF and td.param_types:
				wanted.add(td.param_types[0])
			return td.kind in hides or (td.kind is TypeKind.REF and (not td.param_types or self.type_table.get(td.param_types[0]).kind in hides))

		if self._any_part(result_ty, refs_of, through_refs=False) or not wanted:
			return True
		return self._any_part(ty, lambda _tid, td: td.kind in hides, through_refs=True, wanted=wanted)

	def _any_part(self, ty: TypeId, test: Callable[[TypeId, object], bool], *, through_refs: bool, type_args: bool = True, wanted: Iterable[TypeId] = ()) -> bool:
		"""Is a part of a value of this type (a field, an arm, an element; `type_args`: also a type argument; `through_refs`: also what a
		reference in it points at) one of `wanted`, or does `test` hold for it and its definition?"""
		seen: set[TypeId] = set()
		stack = [ty]
		while stack:
			tid = stack.pop()
			if tid in seen:
				continue
			seen.add(tid)
			td = self.type_table.get(tid)
			if tid in wanted or test(tid, td):
				return True
			if td.kind in (TypeKind.STRUCT, TypeKind.VARIANT):
				stack.extend([*self._by_value_parts(tid), *(self._type_args(tid) if type_args else ())])
			elif td.kind in (TypeKind.ARRAY, TypeKind.FNRESULT) or (through_refs and td.kind is TypeKind.REF):
				stack.extend(td.param_types or [])
		return False

	def is_borrow_free(self, ty: TypeId) -> bool:
		"""A type that holds no reference: what a value of it points at, it points at through raw pointers only."""
		hit = self._borrow_free_cache.get(ty)
		if hit is None:
			hit = self.type_table.contains_ref(ty) is ContainsRef.NO and not self._holds_kind(ty, _CLOSURE_KINDS)
			self._borrow_free_cache[ty] = hit
		return hit

	def is_conditional(self, ty: TypeId | None) -> bool:
		"""A type that holds a reference only if a type variable stands for a type that does (`R`, `Optional<R>`)."""
		if ty is None:
			return False
		hit = self._conditional_cache.get(ty)
		if hit is None:
			hit = self.type_table.contains_ref(ty) is ContainsRef.UNKNOWN and self.type_table.has_typevar(ty) and not self._holds_kind(ty, _OPAQUE_KINDS)
			self._conditional_cache[ty] = hit
		return hit

	def may_hide_callable(self, ty: TypeId | None) -> bool:
		"""Can a value of this type be, hold or point at a closure?"""
		if ty is None:
			return True
		hit = self._callable_cache.get(ty)
		if hit is not None:
			return hit
		res = False
		seen: set[TypeId] = set()
		stack = [ty]
		while stack:
			tid = stack.pop()
			if tid in seen:
				continue
			seen.add(tid)
			td = self.type_table.get(tid)
			if td.kind in _CALLABLE_KINDS:
				res = True
				break
			if td.kind is TypeKind.STRUCT:
				layout = self.struct_fields(tid)
				if layout is not None:
					stack.extend(layout[1])
				inst = self.type_table.get_struct_instance(tid)
				stack.extend(getattr(inst, "type_args", None) or [])
			elif td.kind is TypeKind.VARIANT:
				inst = self.type_table.get_variant_instance(tid)
				for arm in (inst.arms if inst is not None else []):
					stack.extend(arm.field_types)
				stack.extend(getattr(inst, "type_args", None) or [])
			elif td.kind in (TypeKind.ARRAY, TypeKind.FNRESULT, TypeKind.REF, TypeKind.RAW_PTR):
				stack.extend(td.param_types or [])
		self._callable_cache[ty] = res
		return res

	def interface_self_mode(self, ty: TypeId | None, method_name: str) -> str | None:
		"""How a method of an interface takes its receiver: 'shared', 'mut' or 'value'. None when `ty` is not an interface."""
		while ty is not None and self.type_table.get(ty).kind is TypeKind.REF:
			ty = self.pointee(ty)
		if ty is None or self.type_table.get(ty).kind is not TypeKind.INTERFACE:
			return None
		inst = self.type_table.get_interface_instance(ty)
		base_id = inst.base_id if inst is not None else ty
		try:
			_owner, method = self.type_table.interface_method_lookup(base_id, method_name)
		except Exception:
			return "mut"
		for param in method.params:
			if param.name == "self":
				name = getattr(param.type_expr, "name", "")
				return "shared" if name == "&" else "mut" if name == "&mut" else "value"
		return "mut"

	def _has_destructor(self, tid: TypeId) -> bool:
		"""Is `core.Destructible` implemented for this type? A destructor of a generic type is registered for its template,
		so an instance is also looked up by name, as `TypeTable.has_drop` does."""
		if self.type_table.is_destructible(tid):
			return True
		if self._destructor_names is None:
			registered = getattr(self.type_table, "destructor_fns", None) or {}
			self._destructor_names = {(td.module_id, td.name) for td in map(self.type_table.get, registered)}
		td = self.type_table.get(tid)
		return (td.module_id, td.name) in self._destructor_names

	def destructor_reads(self, ty: TypeId | None) -> bool:
		"""Can destroying a value of this type run code that reads a reference the value holds?

		The type has a destructor and can hold a reference, or holds such a type by value (a field, an arm, an element).
		An interface value and a type variable hide what they hold: they may."""
		if ty is None:
			return True
		hit = self._destructor_cache.get(ty)
		if hit is not None:
			return hit
		res = False
		seen: set[TypeId] = set()
		stack = [ty]
		while stack and not res:
			tid = stack.pop()
			if tid in seen:
				continue
			seen.add(tid)
			td = self.type_table.get(tid)
			if td.kind in (TypeKind.INTERFACE, TypeKind.UNKNOWN, TypeKind.TYPEVAR):
				res = True
			elif td.kind in (TypeKind.ARRAY, TypeKind.FNRESULT):
				stack.extend(td.param_types or [])
			elif td.kind in (TypeKind.STRUCT, TypeKind.VARIANT):
				if self._has_destructor(tid) and self.type_table.contains_ref(tid) is not ContainsRef.NO:
					res = True
				elif td.kind is TypeKind.STRUCT:
					layout = self.struct_fields(tid)
					stack.extend(layout[1] if layout is not None else [])
				else:
					inst = self.type_table.get_variant_instance(tid)
					for arm in (inst.arms if inst is not None else []):
						stack.extend(arm.field_types)
		self._destructor_cache[ty] = res
		return res

	def destructor_views(self, ty: TypeId | None, *, through_refs: bool = False) -> tuple[frozenset[TypeId], frozenset[TypeId]]:
		"""The types that a destructor run for a value of this type can reach through a raw pointer the value holds: `X`
		for every `Ptr<X>` in a type with a destructor (`std.runtime.ScopeGuard<T>` holds a `Ptr<ScopedStack<T>>`).

		Looks at the value itself, with `through_refs` at what it points at (a store through a `&mut` parameter puts it
		there), and at type arguments (a container owns values of its type arguments). An interface value and a type
		variable hide what they hold, so any such `X` of the program is possible: the second set (`_all_views`)."""
		hit = self._views_cache.get((ty, through_refs)) if ty is not None else (frozenset(), self._all_views())
		if hit is not None:
			return hit
		found: set[TypeId] = set()
		hides = False
		seen: set[tuple[TypeId, bool]] = set()
		stack = [(ty, False)]
		while stack:
			tid, inside = stack.pop()
			if (tid, inside) in seen:
				continue
			seen.add((tid, inside))
			td = self.type_table.get(tid)
			if td.kind is TypeKind.RAW_PTR:
				if inside:
					found.update(td.param_types or [])
			elif td.kind in (TypeKind.INTERFACE, TypeKind.TYPEVAR, TypeKind.UNKNOWN):
				hides = True
			elif td.kind in (TypeKind.ARRAY, TypeKind.FNRESULT) or (through_refs and td.kind is TypeKind.REF):
				stack.extend((t, inside) for t in td.param_types or [])
			elif td.kind in (TypeKind.STRUCT, TypeKind.VARIANT):
				inside = inside or self._has_destructor(tid)
				stack.extend((t, inside) for t in self._by_value_parts(tid))
				stack.extend((t, False) for t in self._type_args(tid))
		res = self._views_cache[(ty, through_refs)] = (frozenset(found), self._all_views() if hides else frozenset())
		return res

	def _all_views(self) -> frozenset[TypeId]:
		"""Every `X` that some type of the program with a destructor holds a `Ptr<X>` to, for a value whose type hides
		what it is. Not a scalar `X`, which nearly every type contains, and not a type that keeps a reference next to
		the pointer (`MutexGuard<T>`): the reference is followed as such."""
		if self._all_views_cache is None:
			found: set[TypeId] = set()
			table = self.type_table
			for tid in {*table.struct_instances, *(getattr(table, "destructor_fns", None) or {})}:
				if table.get(tid).kind is not TypeKind.STRUCT or not self._has_destructor(tid):
					continue
				parts = [table.get(t) for t in self._by_value_parts(tid)]
				if any(td.kind is TypeKind.REF for td in parts):
					continue
				for td in parts:
					if td.kind is TypeKind.RAW_PTR:
						found.update(t for t in td.param_types or [] if table.get(t).kind in (TypeKind.STRUCT, TypeKind.VARIANT, TypeKind.ARRAY))
			self._all_views_cache = frozenset(found)
		return self._all_views_cache

	def _by_value_parts(self, tid: TypeId) -> list[TypeId]:
		"""The types of the fields of a struct, or of the payloads of the arms of a variant."""
		if self.type_table.get(tid).kind is TypeKind.STRUCT:
			layout = self.struct_fields(tid)
			return list(layout[1]) if layout is not None else []
		inst = self.type_table.get_variant_instance(tid)
		return [t for arm in (inst.arms if inst is not None else []) for t in arm.field_types]

	def _type_args(self, tid: TypeId) -> list[TypeId]:
		if self.type_table.get(tid).kind is TypeKind.STRUCT:
			inst = self.type_table.get_struct_instance(tid)
		else:
			inst = self.type_table.get_variant_instance(tid)
		return list(getattr(inst, "type_args", None) or [])

	def owns_one_of(self, ty: TypeId | None, wanted: frozenset[TypeId], *, by_value: bool) -> bool:
		"""Is a value of one of the types `wanted` part of the storage that a value of type `ty` owns: `ty` itself, a field,
		an arm or an element at any depth? Unless `by_value`, a type argument of a container counts too, and so do an
		interface value and a type variable, which may own one. `Ptr<Byte>` is a pointer to anything, so `Byte` matches
		only itself."""
		if ty is None or ty in wanted:
			return bool(wanted)
		wanted = frozenset(t for t in wanted if self.type_table.get(t).name != "Byte")
		if not wanted:
			return False
		seen: set[TypeId] = set()
		stack = [ty]
		while stack:
			tid = stack.pop()
			if tid in seen:
				continue
			seen.add(tid)
			td = self.type_table.get(tid)
			if tid in wanted or (not by_value and td.kind in (TypeKind.INTERFACE, TypeKind.TYPEVAR, TypeKind.UNKNOWN)):
				return True
			if td.kind in (TypeKind.ARRAY, TypeKind.FNRESULT):
				stack.extend(td.param_types or [])
			elif td.kind in (TypeKind.STRUCT, TypeKind.VARIANT):
				stack.extend(self._by_value_parts(tid))
				if not by_value:
					stack.extend(self._type_args(tid))
		return False

	def fn_atom(self, fn_id: FunctionId, involved: bool = False) -> Atom:
		idx = self._fn_ref_index.get((fn_id, involved))
		if idx is None:
			idx = len(self.fn_refs)
			self.fn_refs.append(fn_id)
			self._fn_ref_index[(fn_id, involved)] = idx
			if involved:
				self.involved_fn_refs.add(idx)
		return ("FN", idx)

	def _interface_family(self, owner_id: TypeId) -> set[tuple[str, str]]:
		"""The interface that declares a method, and every interface that inherits it, as (module, name)."""
		hit = self._family_cache.get(owner_id)
		if hit is not None:
			return hit
		family: set[tuple[str, str]] = set()
		for base_id, schema in self.type_table.interface_bases.items():
			try:
				related = base_id == owner_id or owner_id in self.type_table.interface_linearization(base_id)
			except Exception:
				related = True
			if related:
				family.add((schema.module_id, schema.name))
		self._family_cache[owner_id] = family
		return family

	def dispatch_targets(self, ty: TypeId | None, method_name: str) -> list[FunctionId] | None:
		"""The analysed implementations a call of an interface method may reach: empty when none is written, None when they
		cannot all be looked into (also when `ty` is not an interface).

		The program is whole: every type that implements the interface is declared in it. An implementation is matched
		by the name of the interface it is written for; a name the block did not qualify matches every interface of
		that name, which only adds implementations.
		"""
		while ty is not None and self.type_table.get(ty).kind is TypeKind.REF:
			ty = self.pointee(ty)
		if ty is None or self.type_table.get(ty).kind is not TypeKind.INTERFACE:
			return None
		inst = self.type_table.get_interface_instance(ty)
		base_id = inst.base_id if inst is not None else ty
		try:
			owner_id, _method = self.type_table.interface_method_lookup(base_id, method_name)
		except Exception:
			return None
		family = self._interface_family(owner_id)
		names = {name for _module, name in family}
		targets: list[FunctionId] = []
		for fn_id, sig in self._impl_methods.get(method_name, ()):
			trait_name = getattr(sig, "impl_trait_name", None)
			trait_module = getattr(sig, "impl_trait_module", None)
			if trait_name not in names or (trait_module is not None and (trait_module, trait_name) not in family):
				continue
			target = self.resolve(fn_id, None)
			if target is None:
				return None
			targets.append(target)
		return targets

	def trait_targets(self, trait_key: object, method_name: str | None) -> list[FunctionId]:
		"""The analysed implementations a call of a trait method on a type variable may reach, whatever the type variable
		stands for. Matched by the trait they are written for, as in `dispatch_targets`. An implementation without a
		summary (an intrinsic has no body) is left out: the call is judged by the parameter types as well."""
		module, name = getattr(trait_key, "module", None), getattr(trait_key, "name", None)
		targets: list[FunctionId] = []
		for fn_id, sig in self._impl_methods.get(method_name or "", ()):
			impl_module = getattr(sig, "impl_trait_module", None)
			if getattr(sig, "impl_trait_name", None) != name or (impl_module is not None and module is not None and impl_module != module):
				continue
			target = self.resolve(fn_id, None)
			if target is not None:
				targets.append(target)
		return targets

	def conservative_summary(self, arg_types: list[TypeId | None], force_mut: Iterable[int] = (), never_mut: Iterable[int] = ()) -> OriginSummary:
		"""What a callee that cannot be looked into may do, read off its parameter types alone.

		The result may derive from every argument; what a `&mut` argument points at may receive every other argument;
		an argument that may be a closure may be called with every other argument.
		"""
		holders = [i for i, ty in enumerate(arg_types) if self.may_hold(ty)]
		ret: set[Atom] = set()
		for i in holders:
			ret.add(_A(i))
			ret.add(_B(i))
		stores: set[tuple[Atom, Atom]] = set()
		for i, ty in enumerate(arg_types):
			if i in never_mut:
				continue
			if i in force_mut:
				receives = ty is None or self.may_hold(ty)
			elif ty is None:
				receives = False
			else:
				td = self.type_table.get(ty)
				receives = td.kind is TypeKind.REF and bool(getattr(td, "ref_mut", False)) and self.may_hold(self.pointee(ty))
			if not receives:
				continue
			for j in holders:
				if j != i:
					stores.add((_A(i), _A(j)))
					stores.add((_A(i), _B(j)))
		for i in holders:
			if not self.may_hide_callable(arg_types[i]):
				continue
			for j in holders:
				if j != i:
					stores.add((_K(i, _K_ANY), _A(j)))
					stores.add((_K(i, _K_ANY), _B(j)))
		return OriginSummary(ret=frozenset(ret), stores=frozenset(stores))

	def implementations_beyond_types(self, *, involved: bool = False) -> set[FunctionId]:
		"""The methods of trait implementations that do more with references than their parameter types say.

		A call of a trait method on a type variable is judged by the parameter types. These are the implementations for
		which that is not enough: one that stores through a shared receiver, or keeps an argument for good. `involved`: also
		one written for a generic type that does so only for some of its type arguments (its second summary says so).
		"""
		out: set[FunctionId] = set()
		interfaces = {(schema.module_id, schema.name) for schema in self.type_table.interface_bases.values()}
		for impls in self._impl_methods.values():
			for fn_id, sig in impls:
				if (getattr(sig, "impl_trait_module", None) or fn_id.module, getattr(sig, "impl_trait_name", None)) in interfaces:
					# A call of an interface method is always judged by the implementations (`dispatch_targets`).
					continue
				target = self.resolve(fn_id, None)
				found = [self.summaries.get(target), self.involved_summaries.get(target) if involved else None] if target is not None else []
				if any(summary is not None and not self._follows_from_types(summary, sig) for summary in found):
					out.add(fn_id)
		return out

	def _head(self, ty: TypeId) -> tuple:
		"""A type without its type arguments: what an implementation is written for."""
		td = self.type_table.get(ty)
		return td.kind, td.module_id, td.name

	def _implemented_for(self, fn_id: FunctionId) -> tuple | None:
		"""The type a method of an implementation is written for; None when it is written for every type, or not known."""
		sig = self.signatures_by_id.get(fn_id)
		ty = getattr(sig, "impl_target_type_id", None)
		if ty is None:
			ty = next(iter(getattr(sig, "param_type_ids", None) or []), None)
			while ty is not None and self.type_table.get(ty).kind is TypeKind.REF:
				ty = self.pointee(ty)
		return None if ty is None or self.type_table.get(ty).kind is TypeKind.TYPEVAR else self._head(ty)

	def involves_beyond_types(self, ty: TypeId, typevars: bool) -> bool:
		"""Is this type, or one it is built from, a type with an implementation in `beyond_types`? `typevars`: the answer for
		a type variable. A function that is given the type can call trait methods on these types only: it does not see
		what a type is made of."""
		seen: set[TypeId] = set()
		stack = [ty]
		while stack:
			tid = stack.pop()
			if tid in seen:
				continue
			seen.add(tid)
			td = self.type_table.get(tid)
			if td.kind is TypeKind.TYPEVAR:
				if typevars:
					return True
				continue
			if td.kind is TypeKind.UNKNOWN or self._head(tid) in self.beyond_heads:
				return True
			parts = self.type_parts(tid)
			if parts is None and self.type_table.has_typevar(tid):
				return True
			# A struct or variant without type parameters has no parts.
			stack.extend(parts or [])
		return None in self.beyond_heads

	def type_parts(self, ty: TypeId) -> list | None:
		"""The types a type is built from: the type arguments of a struct, variant or interface, else its parameter types."""
		table = self.type_table
		td = table.get(ty)
		instances = table.struct_instances if td.kind is TypeKind.STRUCT else table.variant_instances if td.kind is TypeKind.VARIANT else table.interface_instances if td.kind is TypeKind.INTERFACE else None
		if instances is None:
			return list(td.param_types or [])
		inst = instances.get(ty)
		return list(inst.type_args) if inst is not None else None

	def _follows_from_types(self, summary: OriginSummary, sig: object) -> bool:
		"""Does `conservative_summary` for the parameter types of `sig` cover this summary?"""
		if getattr(sig, "method_name", None) == "call":
			# A call of `f.call(..)` on a type variable is judged as the call of a closure, not by the parameter types.
			return summary == _EMPTY_SUMMARY
		param_types = list(getattr(sig, "param_type_ids", None) or [])
		by_types = self.conservative_summary(param_types)

		def covered(a: Atom) -> bool:
			# What is reached through a raw pointer is held against no rule; what a callable gives back derives from what the
			# arguments hold.  A result that may point into an argument is taken to lead through what is behind it, too (`M`).
			return a[0] == "RAW" or (a[0] in _PARAM_KINDS + ("M", "VA", "KR") and _A(a[1]) in by_types.ret)

		def edge_covered(target: Atom, source: Atom) -> bool:
			if target[0] in ("K", "KM") and source[0] in _PARAM_KINDS and target[1] // 256 == source[1]:
				# A callable that an argument holds is called with what the argument holds (`TypeBox.destroy`).
				return source[0] == "B" or (source[1] < len(param_types) and self.type_table.get(param_types[source[1]]).kind is not TypeKind.REF)
			if target[0] not in _PARAM_KINDS or source[0] not in _PARAM_KINDS:
				return (target, source) in by_types.stores
			if target[0] == "B":
				# The types say what an argument itself may receive, not what is behind a reference that it holds.
				return False
			# What an argument already holds outlives it.
			return target[1] == source[1] or (_A(target[1]), _A(source[1])) in by_types.stores

		return not summary.retained and all(covered(a) for a in summary.ret) and all(edge_covered(t, src) for t, src in summary.stores)

	def pointee(self, ty: TypeId | None) -> TypeId | None:
		if ty is None:
			return None
		td = self.type_table.get(ty)
		if td.kind in (TypeKind.REF, TypeKind.RAW_PTR) and td.param_types:
			return td.param_types[0]
		return None

	def struct_fields(self, ty: TypeId) -> tuple[list[str], list[TypeId]] | None:
		inst = self.type_table.get_struct_instance(ty)
		if inst is not None:
			return list(inst.field_names), list(inst.field_types)
		td = self.type_table.get(ty)
		if td.kind is not TypeKind.STRUCT or td.field_names is None:
			return None
		return list(td.field_names), list(td.param_types)

	def field_type(self, ty: TypeId | None, name: str) -> TypeId | None:
		if ty is None or self.type_table.get(ty).kind is not TypeKind.STRUCT:
			return None
		layout = self.struct_fields(ty)
		if layout is None:
			return None
		names, types = layout
		if name in names:
			return types[names.index(name)]
		return None

	def _has_direct_ref_field(self, ty: TypeId) -> tuple[bool, bool]:
		if self.type_table.get(ty).kind is not TypeKind.STRUCT:
			return False, False
		layout = self.struct_fields(ty)
		if layout is None:
			return False, False
		refs = [self.type_table.get(ft) for ft in layout[1]]
		refs = [td for td in refs if td.kind is TypeKind.REF]
		return bool(refs), any(bool(getattr(td, "ref_mut", False)) for td in refs)

	def return_kind(self, ty: TypeId) -> tuple[str, bool]:
		"""Which wording a violation in a return of this type gets: 'ref', 'aggregate' or 'value'; and whether it needs an `&mut` source.

		'aggregate' is the shape the rule first covered and existing diagnostics name: a struct with a `&T` field of its
		own, or a variant with a one-field arm holding such a struct.
		"""
		hit = self._ret_kind_cache.get(ty)
		if hit is not None:
			return hit
		td = self.type_table.get(ty)
		res: tuple[str, bool] = ("value", False)
		if td.kind is TypeKind.REF:
			res = ("ref", bool(getattr(td, "ref_mut", False)))
		else:
			direct, needs_mut = self._has_direct_ref_field(ty)
			if direct:
				res = ("aggregate", needs_mut)
			elif td.kind is TypeKind.VARIANT:
				inst = self.type_table.get_variant_instance(ty)
				for arm in (inst.arms if inst is not None else []):
					if len(arm.field_types) != 1:
						continue
					direct, needs_mut = self._has_direct_ref_field(arm.field_types[0])
					if direct:
						res = ("aggregate", needs_mut)
						break
		self._ret_kind_cache[ty] = res
		return res

	# ── callee resolution ────────────────────────────────────────────────

	def resolve(self, symbol: FunctionId | None, instantiation: object | None) -> FunctionId | None:
		"""The analysed function a call target stands for (a generic instance stands for its template). A generic
		function of a package is found also when the package has no summary for it: the call of it is an error
		(`_FnPass._summary_of`)."""
		if symbol is not None and (symbol in self.summaries or symbol in self.package_functions):
			return symbol
		key = getattr(instantiation, "target_key", None)
		if key is not None:
			fn_id = self._fn_by_key.get(key)
			if fn_id is not None and (fn_id in self.summaries or fn_id in self.package_functions):
				return fn_id
		if symbol is not None and "__inst__" in symbol.name:
			template = FunctionId(module=symbol.module, name=symbol.name.split("__inst__", 1)[0], ordinal=symbol.ordinal)
			if template in self.summaries or template in self.package_functions:
				return template
		return None

	def _is_bodiless(self, fn_id: FunctionId) -> bool:
		"""A declaration whose body is not written in the language: an intrinsic or an extern function."""
		sig = self.signatures_by_id.get(fn_id)
		return sig is not None and bool(getattr(sig, "is_intrinsic", False) or getattr(sig, "is_extern", False) or getattr(sig, "is_extern_c", False))

	def declared_summary(self, fn_id: FunctionId | None) -> OriginSummary | None:
		"""The summary of an intrinsic that is called through its declaration."""
		sig = self.signatures_by_id.get(fn_id) if fn_id is not None else None
		kind = getattr(sig, "intrinsic_kind", None) if sig is not None and getattr(sig, "is_intrinsic", False) else None
		return _INTRINSIC_SUMMARIES.get(kind) if kind is not None else None

	# ── drivers ──────────────────────────────────────────────────────────

	def analyze_program(self, typed_fns: Mapping[FunctionId, object]) -> list[Diagnostic]:
		"""Compute the summaries of all functions to a fixed point, then check every function."""
		bodies = {fn_id: typed_fn for fn_id, typed_fn in [*typed_fns.items(), *((f, t) for f, t in self.checked_again.items() if t is not None and f not in typed_fns)] if getattr(typed_fn, "body", None) is not None and self.declared_summary(fn_id) is None and not self._is_bodiless(fn_id)}
		passes: dict[tuple[FunctionId, bool], _FnPass] = {}

		def add(fn_id: FunctionId, involved: bool, start: OriginSummary) -> None:
			spec = self.lambda_specs.get(fn_id)
			try:
				if spec is None:
					passes[(fn_id, involved)] = _FnPass(self, fn_id, bodies[fn_id], involved=involved)
				else:
					assert spec.checked_lambda is not None, f"the check of the function around {fn_id.name} did not finish"
					passes[(fn_id, involved)] = _FnPass(self, spec.origin_fn_id, replace(bodies[fn_id], call_info_by_callsite_id=spec.call_info_by_callsite_id, instantiations_by_callsite_id=spec.instantiations_by_callsite_id), lam=spec.checked_lambda, return_type=spec.return_type, involved=involved)
			except Exception:
				if not self.lenient:
					raise
				return
			(self.involved_summaries if involved else self.summaries)[fn_id] = start

		for fn_id in bodies:
			add(fn_id, False, _EMPTY_SUMMARY)
		for fn_id, spec in self.lambda_specs.items():
			typed_fn = typed_fns.get(spec.origin_fn_id) or self.checked_again.get(spec.origin_fn_id)
			if typed_fn is not None:
				bodies[fn_id] = typed_fn
				# A generated name has a node id in it. If a package names a lambda the same (one of a function whose body is
				# analysed again here), what the package says about it stays part of the answer.
				add(fn_id, False, self.summaries.get(fn_id, _EMPTY_SUMMARY))
		self._iterate(passes)
		# A trait implementation that does more than its parameter types say is met only now. The generic functions then get
		# their second summary, and everything is computed further with it; that may uncover more such implementations.
		while True:
			beyond = self.implementations_beyond_types()
			if beyond <= self.beyond_types:
				break
			self.beyond_types |= beyond
			self.beyond_heads |= {self._implemented_for(fn_id) for fn_id in beyond}
			for fn_id in bodies:
				if (fn_id, False) in passes and (fn_id, True) not in passes and self.is_generic(fn_id):
					add(fn_id, True, self.summaries[fn_id])
			self._iterate(passes)
		diagnostics: list[Diagnostic] = []
		# The second pass over a generic function counts only where a call with such a type argument reaches it.
		reached: set[tuple[FunctionId, bool]] = {key for key in passes if not key[1]}
		pending = list(passes)
		seen: set[tuple] = set()
		while pending:
			key = pending.pop(0)
			if key not in reached:
				continue
			fn_id, involved = key
			p = passes[key]
			try:
				p.run(report=True)
			except Exception:
				if not self.lenient:
					raise
				continue
			# What both passes over a generic function find is reported once.
			p.diagnostics = [d for d in p.diagnostics if (fn_id, d.message, d.span.file, d.span.line, d.span.column) not in seen]
			seen.update((fn_id, d.message, d.span.file, d.span.line, d.span.column) for d in p.diagnostics)
			spec = self.lambda_specs.get(fn_id)
			written_in = spec.origin_fn_id if spec is not None else fn_id
			if written_in in self.checked_again and written_in not in typed_fns:
				package = _package_of_module(self.type_table, fn_id.module)
				p.diagnostics = [replace(d, message=d.message + MSG_IN_PACKAGE_SUFFIX.format(package=package, what="trait" if involved else "interface"), code=None) for d in p.diagnostics]
			diagnostics.extend(p.diagnostics)
			more = {callee for callee in p.callees if callee[1] and callee in passes and callee not in reached}
			if involved:
				# The body of a lambda is checked whether it is called or not.
				more |= {(lam_id, True) for lam_id, lam_spec in self.lambda_specs.items() if lam_spec.origin_fn_id == fn_id and (lam_id, True) in passes and (lam_id, True) not in reached}
			reached |= more
			pending = [*sorted(more, key=lambda k: (k[0].module, k[0].name, k[0].ordinal)), *(k for k in pending if k not in more)]
		# A lambda that became a function goes with the summaries that name it: nobody else can call it.
		self._analysed = [fn_id for fn_id, involved in passes if not involved and fn_id not in self.lambda_specs]
		listed = set(self._analysed)
		for fn_id in self._analysed:
			summary = self.summaries[fn_id]
			for atom in sorted(summary.ret | {a for edge in summary.stores for a in edge}):
				target = self.fn_refs[atom[1]] if atom[0] == "FN" else None
				if (target, False) in passes and target not in listed:
					listed.add(target)
					self._analysed.append(target)
		return diagnostics

	def _iterate(self, passes: dict[tuple[FunctionId, bool], "_FnPass"]) -> None:
		"""Run the passes until no summary changes."""
		pending = list(passes)
		# No round limit: a summary only grows (each result is joined with the one before), and the atoms a summary can
		# be made of are a finite set, so the loop ends. One round moves a fact one call up: a chain of calls needs as
		# many rounds as it is long.
		while pending:
			changed: set[tuple[FunctionId, bool]] = set()
			for key in pending:
				if key not in passes:
					continue
				fn_id, involved = key
				summaries = self.involved_summaries if involved else self.summaries
				try:
					new = passes[key].run(report=False)
				except Exception:
					if not self.lenient:
						raise
					# Callers fall back to the summary derived from the signature.
					del passes[key]
					del summaries[fn_id]
					changed.add(key)
					continue
				old = summaries[fn_id]
				if not (new.ret <= old.ret and new.stores <= old.stores and new.retained <= old.retained):
					summaries[fn_id] = OriginSummary(ret=old.ret | new.ret, stores=old.stores | new.stores, retained=old.retained | new.retained)
					changed.add(key)
			if not changed:
				break
			# Only a caller of a changed function can change next; a function that changed is run again too.
			pending = [key for key, p in passes.items() if key in changed or (p.callees & changed)]

	def is_generic(self, fn_id: FunctionId) -> bool:
		"""Does the body of this function see type variables? A lambda that became a function sees those around it."""
		spec = self.lambda_specs.get(fn_id)
		sig = self.signatures_by_id.get(spec.origin_fn_id if spec is not None else fn_id)
		return bool(getattr(sig, "type_params", None) or getattr(sig, "impl_type_params", None))


class _FnPass:
	"""The analysis of one function body."""

	def __init__(self, an: RefOriginAnalysis, fn_id: FunctionId, typed_fn: object, *, lam: H.HLambda | None = None, return_type: TypeId | None = None, involved: bool = False) -> None:
		"""`lam` selects the body of a lambda written in `typed_fn`: its parameters are the parameters, the bindings of
		the enclosing function it uses outlive it, and its returns are checked against its own result type:
		`return_type`, for a lambda that became a function, else the one recorded for the lambda. `involved`: the type
		variables may stand for the types in `beyond_heads` (`involved_summaries`)."""
		self.an = an
		self.tt = an.type_table
		self.fn_id = fn_id
		self.involved = involved
		self.tf = typed_fn
		self.lam = lam
		self.body: H.HBlock | None = typed_fn.body if lam is None else lam.body_block
		self.expr_types: Mapping[int, TypeId] = typed_fn.expr_types
		self.binding_types: Mapping[int, TypeId] = typed_fn.binding_types
		self.binding_names: Mapping[int, str] = typed_fn.binding_names
		self.binding_for_var: Mapping[int, int] = getattr(typed_fn, "binding_for_var", None) or {}
		self.call_info: Mapping[int, object] = getattr(typed_fn, "call_info_by_callsite_id", None) or {}
		self.instantiations: Mapping[int, object] = getattr(typed_fn, "instantiations_by_callsite_id", None) or {}
		self.call_resolutions: Mapping[int, object] = getattr(typed_fn, "call_resolutions", None) or {}
		# The value a lambda body yields without a `return`: its expression body, or the expression its block ends with.
		self.tail: H.HExpr | None = None
		if lam is None:
			self.params: list[int] = list(getattr(typed_fn, "param_bindings", None) or [])
			sig = an.signatures_by_id.get(fn_id)
			self.return_type: TypeId | None = getattr(sig, "return_type_id", None) if sig is not None else None
		else:
			self.params = [int(p.binding_id) for p in lam.params if p.binding_id is not None]
			lam_ty = self.expr_types.get(lam.node_id)
			lam_td = self.tt.get(lam_ty) if lam_ty is not None else None
			self.return_type = return_type if return_type is not None else lam_td.param_types[-1] if lam_td is not None and lam_td.kind is TypeKind.FUNCTION and lam_td.param_types else None
			if lam.body_expr is not None:
				self.tail = lam.body_expr
			elif self.body is not None and self.body.statements and isinstance(self.body.statements[-1], H.HExprStmt):
				self.tail = self.body.statements[-1].expr
			if self.tail is not None and self.return_type is None:
				self.return_type = self.expr_types.get(self.tail.node_id)
		self.param_index: dict[int, int] = {bid: i for i, bid in enumerate(self.params)}
		module = getattr(fn_id, "module", None) or ""
		self.in_stdlib = (getattr(an.type_table, "module_packages", None) or {}).get(module) == "std" or module.startswith(("std.", "lang."))
		self.declared: set[int] = set(self.params)
		# Arms of `try` expressions that name a binder, and the binding of each binder (by `id` of the arm).
		self._try_arms: list[H.HTryExprArm] = []
		self._try_arm_binders: dict[int, int] = {}
		self._collect_declared(self.body if lam is None else [n for n in (lam.body_block, lam.body_expr) if n is not None])
		declared_binders = {id(arm): self._find_try_arm_binder(arm) for arm in self._try_arms}
		for key, bid in declared_binders.items():
			if bid is not None:
				self._try_arm_binders[key] = bid
				self.declared.add(bid)
		self._checked_lambdas: set[int] = set()
		# Variables this lambda captured by value: in its body their storage is in the closure and ends with it.
		self._owned_captures: set[int] = set()
		if lam is not None and lam.captures:
			self._owned_captures = {int(c.key.root_local) for c in lam.captures if c.kind not in (HCaptureKind.REF, HCaptureKind.REF_MUT)}
		elif lam is not None:
			self._owned_captures = {int(c.binding_id) for c in lam.explicit_captures or [] if c.binding_id is not None and c.kind not in ("ref", "ref_mut")}
		# Lambdas written in this body, by node id: the `F` atoms. Each has one pass of its own, made when first needed.
		self._lambdas: dict[int, H.HLambda] = {}
		self._lambda_passes: dict[int, _FnPass] = {}
		self._active_lambdas: set[int] = set()
		self._call_depth = 0
		# What applying a lambda or a named function to given arguments gave, and whether it stored a dead local into a
		# dead local. Kept across the walks of this body and only ever grown; each walk applies a given application once.
		self._call_memo: dict[tuple, tuple[set, bool]] = {}
		self._calls_in_progress: set[tuple] = set()
		self._calls_done: set[tuple] = set()
		# What the type arguments of the call being applied say about `CLOC`: 'holds', 'conditional' or 'none'.
		self._cond = "holds"
		# Locals of this function that a callable parameter was called with, and which parameters those were.
		self._handed: dict[int, set[int]] = {}
		# Set when a callable applied at a call here stored a reference to a local of the callee into a local of the callee.
		self._dead_stored = False
		# The call expression whose value the function returns as it is: its caller takes the result over.
		self._returned: object | None = None
		# The expression statement being walked: its value is dropped where it is made.
		self._discarded: object | None = None
		# Scope of an `unsafe` expression or a `catch` arm whose value is being evaluated -> the scope its temporaries live in.
		self._value_scope: dict[int, int] = {}
		# Locals a store or a block value was reported for: the value of a block around it does not report them again.
		self._reported_referents: set[int] = set()
		self.full_summary: OriginSummary = _EMPTY_SUMMARY
		# Bindings of an enclosing function that a lambda body uses: they outlive the body, like parameters.
		self.outer_index: dict[int, int] = {}
		self.origins: dict[int, set] = {}
		self.contents: dict[Atom, set] = {}
		self.scope_of: dict[int, int] = {}
		self.scope_parent: dict[int, int] = {0: _OUTER_SCOPE, _OUTER_SCOPE: -1, _DEAD_SCOPE: -1}
		self.scope_of[_DEAD_BID] = _DEAD_SCOPE
		# Position of each local and temporary in the order they are made. Those of one scope are destroyed in reverse.
		self.order_of: dict[int, int] = {}
		# Stores of a reference to a local into one of the same scope that is declared before it: (written to, reference,
		# position). Wrong only if a destructor reads it (`_check_destructors`).
		self._late_stores: list[tuple[int, Atom, Span | None]] = []
		self.callees: set[tuple[FunctionId, bool]] = set()
		self.diagnostics: list[Diagnostic] = []
		self._seen_diags: set[tuple] = set()
		self._reset_outputs()
		for i, bid in enumerate(self.params):
			self.scope_of[bid] = 0
			self._note_order(bid)
			if an.may_hold(self.binding_types.get(bid)):
				self.origins[bid] = {_A(i)}

	def _reset_outputs(self) -> None:
		self.changed = False
		self.report = False
		self.returns: dict[int, tuple[set, Span, H.HExpr]] = {}
		self.store_edges: set[tuple[Atom, Atom]] = set()
		self.retained: set[int] = set()
		self.unsafe_returns: set[int] = set()
		self._unsafe_depth = 0
		self._stmt_span = Span()
		self._scope_stack: list[int] = [0]
		self._next_scope = 1
		self._calls_done = set()
		self._late_stores = []

	def _collect_declared(self, node: object) -> None:
		stack: list[object] = list(node) if isinstance(node, list) else [node]
		while stack:
			cur = stack.pop()
			if isinstance(cur, H.HLambda):
				continue
			if isinstance(cur, (H.HLet, H.HLocalConst)):
				if cur.binding_id is not None:
					self.declared.add(int(cur.binding_id))
			elif isinstance(cur, H.HMatchArm):
				self.declared.update(int(b) for b in cur.binder_ids or [])
			elif isinstance(cur, H.HCatchArm):
				if cur.binder_id is not None:
					self.declared.add(int(cur.binder_id))
			elif isinstance(cur, H.HTryExprArm):
				if cur.binder:
					self._try_arms.append(cur)
			for name in getattr(cur, "__dataclass_fields__", None) or ():
				val = getattr(cur, name, None)
				if isinstance(val, (H.HNode, H.HTryExprArm, H.HKwArg)):
					stack.append(val)
				elif isinstance(val, list):
					stack.extend(v for v in val if isinstance(v, (H.HNode, H.HTryExprArm, H.HKwArg)))

	def _find_try_arm_binder(self, arm: H.HTryExprArm) -> int | None:
		"""The binding of the binder of an arm of a `try` expression, None when the arm does not use it.

		The arm carries the binder's name and no binding. As in the lowering, the binding is that of a variable with
		this name used in the arm; here it must be one that nothing else declares: not a `val`, a binder or a lambda
		parameter inside the arm, and not inside an inner arm that names its own binder the same."""
		inner: set[int] = set()
		uses: list[int] = []
		stack: list[object] = [arm.block, arm.result]
		while stack:
			cur = stack.pop()
			if cur is None:
				continue
			if isinstance(cur, H.HVar):
				if cur.name == arm.binder:
					bid = self._binding_of(cur)
					if bid is not None:
						uses.append(bid)
			elif isinstance(cur, (H.HLet, H.HLocalConst)):
				if cur.binding_id is not None:
					inner.add(int(cur.binding_id))
			elif isinstance(cur, H.HMatchArm):
				inner.update(int(b) for b in cur.binder_ids or [])
			elif isinstance(cur, H.HCatchArm):
				if cur.binder_id is not None:
					inner.add(int(cur.binder_id))
			elif isinstance(cur, H.HLambda):
				inner.update(int(p.binding_id) for p in cur.params if p.binding_id is not None)
			elif isinstance(cur, H.HTryExprArm) and cur.binder == arm.binder:
				continue
			for name in getattr(cur, "__dataclass_fields__", None) or ():
				val = getattr(cur, name, None)
				if isinstance(val, (H.HNode, H.HTryExprArm, H.HKwArg)):
					stack.append(val)
				elif isinstance(val, list):
					stack.extend(v for v in val if isinstance(v, (H.HNode, H.HTryExprArm, H.HKwArg)))
		for bid in uses:
			if bid not in inner and bid not in self.declared and self.binding_names.get(bid) == arm.binder:
				return bid
		return None

	# ── running ──────────────────────────────────────────────────────────

	def run(self, *, report: bool) -> OriginSummary:
		# No round limit: `changed` is set only when the origin of a binding or the contents of a region grew, and both
		# are sets over the finitely many atoms of this body.
		while True:
			self._reset_outputs()
			self._walk_body()
			if not self.changed:
				break
		if report:
			self._reset_outputs()
			self.report = True
			self.diagnostics = []
			self._seen_diags = set()
			self._checked_lambdas = set()
			self._walk_body()
		return self._summarize()

	def _walk_body(self) -> None:
		self._walk_block(self.body, new_scope=False)
		tail = self.tail
		if tail is not None and self.return_type is not None and not self.tt.is_void(self.return_type):
			self._returned = tail
			self.returns[id(tail)] = (self._eval(tail), _first_span(tail), tail)
		self._check_destructors()

	def _summarize(self) -> OriginSummary:
		ret: set[Atom] = set()
		raw_in_result = False
		self._ref_origin_param: int | None = None
		for origin, span, expr in self.returns.values():
			expanded, saw_raw = self._expand(origin)
			raw_in_result = raw_in_result or saw_raw
			in_unsafe = id(expr) in self.unsafe_returns
			ret.update(a for a in origin if a[0] in _PARAM_KINDS)
			ret.update(a for a in expanded if a[0] in _PARAM_KINDS or a[0] in _CARRIED_KINDS or a[0] == "M")
			if any(a[0] == "F" for a in expanded):
				# A closure made here leaves with the result: the caller knows nothing about it.
				ret.add(_UKF)
			if any(a[0] == "CL" for a in expanded):
				# A reference to a local, if the type variable in the result type stands for a type that holds one.
				ret.add(_LOC)
			for a in sorted(expanded):
				if a[0] == "KS":
					# A reference to a local, if a callable stored it there. (`KL` is covered by the `KR` next to it.)
					self._keeps(a[1])
			if self.report:
				self._check_return(origin, expanded, saw_raw and (in_unsafe or self.in_stdlib), span, expr)
		if raw_in_result:
			# Storage behind a raw pointer of unknown provenance: it stays unknown for the caller.
			ret.add(_RAW)
		# What the place that calls a lambda needs: the variables it captured are numbered after its parameters.
		self.full_summary = OriginSummary(ret=frozenset(ret), stores=frozenset(self.store_edges), retained=frozenset(self.retained))
		n_params = len(self.params)

		def own(a: Atom) -> bool:
			if a[0] in ("RAW", "LOC", "FN", "UKF", "CLOC", "CX"):
				return True
			if a[0] in ("K", "KM"):
				return a[1] // 256 < n_params
			return a[0] not in ("CV", "HCV") and a[1] < n_params

		stores = {(t, s) for (t, s) in self.store_edges if own(t) and own(s)}
		return OriginSummary(ret=frozenset(a for a in ret if own(a)), stores=frozenset(stores), retained=frozenset(i for i in self.retained if i < n_params))

	# ── regions and their contents ───────────────────────────────────────

	def _binding_of(self, var: H.HVar) -> int | None:
		bid = var.binding_id
		if bid is None:
			bid = self.binding_for_var.get(var.node_id)
		return None if bid is None else int(bid)

	def _outer(self, bid: int) -> int | None:
		"""Index of a binding that belongs to an enclosing function, None for a binding of this function."""
		if bid in self.declared:
			return None
		idx = self.outer_index.get(bid)
		if idx is None:
			idx = len(self.params) + len(self.outer_index)
			self.outer_index[bid] = idx
		return idx

	def _region_of_binding(self, bid: int) -> set:
		if self._outer(bid) is not None:
			# The storage of a captured variable. It outlives every local of the body; a reference to it may be stored
			# in another captured variable, but the body may not return one.
			self.scope_of.setdefault(bid, _OUTER_SCOPE)
		return {("L", bid)}

	def _origin_of_binding(self, bid: int) -> set:
		idx = self._outer(bid)
		if idx is not None:
			# What the captured variable held when the body started, and what the body stored into it.
			return {_A(idx), _B(idx)} | self.origins.get(bid, set())
		return set(self.origins.get(bid, ()))

	def _load(self, regions: set, ty: TypeId | None) -> set:
		"""`_contents` for a value of type `ty` that is read out of these regions, or for a reference of that type that is
		followed there. A `&mut` or a raw pointer stored in what a parameter points at marks what it leads to (`M`); a
		shared reference that is copied out does not depend on the way to it."""
		out = self._contents(regions)
		if self.an.holds_exclusive(ty):
			out.update(_M(a[1]) for a in regions if a[0] in ("A", "HA", "B", "M"))
		return out

	def _contents(self, atoms: Iterable[Atom]) -> set:
		"""Where the references stored inside these regions point."""
		out: set = set()
		for a in atoms:
			kind = a[0]
			if kind in ("M", "G"):
				continue
			if kind in ("L", "H"):
				out.update(self.origins.get(a[1], ()))
				if a[1] >= 0 and a[1] not in self.declared:
					# A captured variable: it also holds what it held when the body started.
					idx = self._outer(a[1])
					out.add(_A(idx))
					out.add(_B(idx))
			elif kind in ("A", "HA"):
				out.add(_B(a[1]))
				out.update(self.contents.get(_A(a[1]), ()))
			else:
				out.add(a)
				out.update(self.contents.get(a, ()))
		return out

	def _reach(self, atoms: Iterable[Atom]) -> set:
		"""Everything reachable from these regions through one or more references."""
		out: set = set()
		frontier = self._contents(atoms)
		while not frontier <= out:
			out |= frontier
			frontier = self._contents(frontier)
		return out

	def _expand(self, atoms: Iterable[Atom]) -> tuple[set, bool]:
		"""Replace regions reached through raw pointers by what they hold. Returns the borrow atoms and whether RAW was met."""
		out: set = set()
		saw_raw = False
		seen: set = set()
		work = list(atoms)
		while work:
			a = work.pop()
			if a in seen:
				continue
			seen.add(a)
			kind = a[0]
			if kind == "H":
				work.extend(self.origins.get(a[1], ()))
			elif kind == "HA":
				out.add(_B(a[1]))
				work.extend(self.contents.get(_A(a[1]), ()))
			elif kind == "RAW":
				saw_raw = True
				work.extend(self.contents.get(a, ()))
			else:
				out.add(a)
		return out, saw_raw

	@staticmethod
	def _through_raw(atoms: Iterable[Atom]) -> set:
		out: set = set()
		for a in atoms:
			if a[0] == "L":
				out.add(("H", a[1]))
			elif a[0] == "A":
				out.add(_HA(a[1]))
			else:
				out.add(a)
		return out

	def _note_order(self, bid: int) -> None:
		"""Local `bid` is made here. Every walk makes the locals of a body in the same order, so the first one counts."""
		self.order_of.setdefault(bid, len(self.order_of))

	def _destroyed_first(self, referent: int, holder: int) -> bool:
		"""Are both locals of one scope, and `referent` made after `holder`? Then `referent` is destroyed first."""
		scope = self.scope_of.get(referent)
		if scope is None or scope == _OUTER_SCOPE or scope != self.scope_of.get(holder):
			return False
		return self.order_of.get(referent, -1) > self.order_of.get(holder, -1)

	def _outlives(self, referent: int, holder: int) -> bool:
		"""Does local `referent` live at least as long as local `holder`? The locals of one scope are destroyed in reverse
		order of declaration, so of two in the same scope the one declared first does. Not when either scope is not
		known: the caller reports that as an error of the compiler (`_scope_known`)."""
		ref_scope = self.scope_of.get(referent)
		scope = self.scope_of.get(holder)
		if ref_scope is None or scope is None or self._destroyed_first(referent, holder):
			return False
		while scope != -1:
			if scope == ref_scope:
				return True
			scope = self.scope_parent.get(scope, -1)
		return False

	def _made_before(self, bid: int, origin: set) -> set:
		"""The part of `origin` that local `bid` can hold when it is made: a local declared after it in its scope does not
		exist yet. (The origin of a variable that `bid` is a copy of also has what is stored in the variable later.)"""
		return {a for a in origin if a[0] not in ("L", "CL") + _HANDED_KINDS or not self._destroyed_first(a[1], bid)}

	def _ends_with_closure(self, referent: int, holder: int) -> bool:
		"""In the body of a lambda: is `referent` a variable captured by value, whose storage ends with the closure, and
		`holder` a variable of the enclosing function? Of two variables captured by value both end with the closure; only
		a destructor can then read the one through the other."""
		if referent not in self._owned_captures or holder in self.declared or holder < 0:
			return False
		return holder not in self._owned_captures or self.an.destructor_reads(self.binding_types.get(holder))

	def _scope_known(self, bid: int, span: Span | None) -> bool:
		"""Is the scope of local `bid` recorded? Every local is declared before it is used, so "no" is an error of the
		compiler: it is reported, and the reference is taken for one that does not live long enough."""
		if bid in self.scope_of:
			return True
		if self.report and not self.an.lenient:
			self._diag(MSG_SCOPE_UNKNOWN.format(what=self._what(bid)), span)
		return False

	def _untraced(self, atoms: set, message: str, span: Span | None) -> None:
		"""A value that holds something the analysis cannot name (`UNK`) reaches a place where its lifetime matters: an
		error, never "no constraint"."""
		if _UNK in atoms and self.report and not self.an.lenient:
			self._diag(message, span)

	def _leave_block(self, block_expr: object, value: H.HExpr, origin: set) -> None:
		"""A block of `block_expr` (a match arm, a `catch` arm, the body of an `unsafe` expression) ends with `value`,
		which leaves the scope of the block: it may not hold a reference to a local of that scope or to a temporary that
		ends with it, whatever is done with the value outside (declared into a local, passed on, read).

		A temporary is judged by the scope `_temp` recorded for it, and what it holds is looked at too. A reference that
		exists only for some callables or some type arguments is a fact for the caller, as in `_store`. Nothing is held
		when the expression is a statement of its own: its value is dropped where it is made. A local that a store or
		the value of a block inside this one was reported for is not reported again."""
		if block_expr is self._discarded:
			return
		leaving = self._scope_stack[-1]
		atoms = self._expand(origin)[0]
		atoms |= self._reach({a for a in atoms if a[0] == "L" and a[1] < 0 and a[1] != _DEAD_BID})
		self._untraced(atoms, MSG_BLOCK_UNTRACED, _first_span(value))
		for a in sorted(atoms):
			if a[0] not in ("L", "CL", "G") + _HANDED_KINDS:
				continue
			known = self._scope_known(a[1], _first_span(value))
			scope = self.scope_of.get(a[1])
			while scope is not None and scope != leaving and scope != -1:
				scope = self.scope_parent.get(scope, -1)
			if scope != leaving and known:
				continue
			if a[0] == "CL":
				self.store_edges.add((_CX, _LOC))
			elif a[0] not in ("L", "G"):
				self._keeps(a[1])
			elif self.report and known and a[1] not in self._reported_referents:
				self._reported_referents.add(a[1])
				self._diag(MSG_BLOCK_VALUE.format(what=self._what(a[1])), _first_span(value))

	def _eval_block_value(self, value: H.HExpr) -> set:
		"""The origin of the value that an `unsafe` expression or a `catch` arm ends with, evaluated in the scope of the
		block. A temporary the value makes lives on in the scope around the block, as without the block."""
		scope = self._scope_stack[-1]
		outer = self._scope_stack[-2]
		self._value_scope[scope] = self._value_scope.get(outer, outer)
		try:
			return self._eval(value)
		finally:
			del self._value_scope[scope]

	def _temp(self, node: H.HExpr, origin: set, *, of_block: bool = False) -> set:
		"""The region of a temporary that holds the value of `node`. `of_block`: it ends with the block it is made in, also
		when the value of an `unsafe` expression or of a `catch` arm makes it."""
		tid = -int(getattr(node, "node_id", 0) or 0) - 1
		scope = self._scope_stack[-1]
		self.scope_of[tid] = scope if of_block else self._value_scope.get(scope, scope)
		self._note_order(tid)
		origin = self._made_before(tid, origin)
		cur = self.origins.setdefault(tid, set())
		if not origin <= cur:
			cur |= origin
			self.changed = True
		if any(a[0] in ("L", "CL") + _HANDED_KINDS for a in cur) and self.an.destructor_reads(self.expr_types.get(getattr(node, "node_id", None))):
			self._check_temp(tid, _first_span(node))
		return {("L", tid)}

	def _check_temp(self, tid: int, span: Span | None) -> None:
		"""Temporary `tid` has a destructor that can read what it holds. A temporary made by the value of a `catch` arm or
		of an `unsafe` expression lives on in the surrounding scope: it may not hold a reference to a local of the
		block, which is gone when the destructor runs. (Without such a destructor nothing reads it there.) A local of the
		temporary's own scope got there by a later store: `_check_destructors`."""
		for a in sorted(self._reach({("L", tid)})):
			if a[1] == tid or a[1] == _DEAD_BID or a[0] not in ("L", "CL") + _HANDED_KINDS:
				continue
			known = self._scope_known(a[1], span)
			if known and (self._outlives(a[1], tid) or self._destroyed_first(a[1], tid)):
				continue
			if a[0] == "CL":
				self.store_edges.add((_CX, _LOC))
			elif a[0] != "L":
				self._keeps(a[1])
			elif self.report and known and a[1] not in self._reported_referents:
				self._reported_referents.add(a[1])
				self._diag(MSG_TEMP_HOLDS.format(what=self._what(a[1])), span)

	def _destructor_runs(self, bid: int) -> bool:
		"""Can destroying local or temporary `bid` run code that reads a reference it holds? Besides its type
		(`destructor_reads`), a closure may own such a value: a variable it captured by value."""
		ty = self.binding_types.get(bid) if bid >= 0 else self.expr_types.get(-bid - 1)
		if self.an.lenient and (ty is None or self.tt.get(ty).kind is TypeKind.UNKNOWN):
			# The program has type errors and this is one of them: nothing is known to run here.
			return False
		if self.an.destructor_reads(ty):
			return True
		if not self.an._holds_kind(ty, _CLOSURE_KINDS):
			return False
		if self.tt.get(ty).kind is not TypeKind.FUNCTION:
			return True
		return any(a == _UKF or (a[0] == "F" and self._closure_owns_destructor(a[1])) for a in self.origins.get(bid, ()))

	def _closure_owns_destructor(self, lam_id: int) -> bool:
		lam = self._lambdas.get(lam_id)
		if lam is None:
			return True
		if lam.captures:
			owned = [int(c.key.root_local) for c in lam.captures if c.kind not in (HCaptureKind.REF, HCaptureKind.REF_MUT)]
		else:
			owned = [int(c.binding_id) for c in lam.explicit_captures or [] if c.binding_id is not None and c.kind not in ("ref", "ref_mut")]
		return any(self._destructor_runs(bid) for bid in owned)

	def _held_by(self, bid: int) -> dict[int, set]:
		"""The locals that local `bid` reaches through one or more references. For each: None when it does, or the atom
		(`CL`, `KL`, `KS`) that says what the first uncertain reference on the way depends on."""
		held: dict[int, set] = {}
		seen: set = set()
		work = [(a, None) for a in self._contents({("L", bid)})]
		while work:
			item = work.pop()
			if item in seen:
				continue
			seen.add(item)
			atom, cond = item
			if atom[0] in ("CL",) + _HANDED_KINDS:
				cond = cond or atom
				atom = ("L", atom[1])
			if atom[0] in ("L", "H"):
				held.setdefault(atom[1], set()).add(cond)
			work.extend((a, cond) for a in self._contents({atom}))
		return held

	def _check_destructors(self) -> None:
		"""Everything that a value with a destructor reaches must outlive it, also what it reaches through other locals.

		When the locals of a scope are destroyed, only destructors still run in it, so a reference to a local that is
		gone matters only if one of them can read it. A reference to a local of an inner scope is rejected where it is
		stored. What is left is a store into a local declared before the referent (`_late_stores`): an error if the
		local, or an earlier one that reaches it, has such a destructor. Every other reference points at something that
		outlives its holder, so a value that reaches a dead local reaches it through one of these stores."""
		if not self._late_stores:
			return
		for bid in sorted(self.origins, key=lambda b: self.order_of.get(b, -1)):
			if bid not in self.order_of or not self._destructor_runs(bid):
				continue
			held = self._held_by(bid)
			for target, atom, span in self._late_stores:
				conds = {None} if target == bid else held.get(target)
				if not conds or (atom[1] != bid and self._outlives(atom[1], bid)):
					continue
				for cond in ({atom} if atom[0] != "L" else conds):
					if cond is None:
						self._report_late_store(bid, target, atom[1], span)
					elif cond[0] == "CL":
						# Wrong only if the type variable stands for a type that holds a reference: the call that says so reports.
						self.store_edges.add((_CX, _LOC))
					else:
						self._keeps(cond[1])

	def _report_late_store(self, bid: int, target: int, referent: int, span: Span | None) -> None:
		if not self.report:
			return
		self._reported_referents.add(referent)
		what, name = self._what(referent), self._place_name(target)
		if target == bid:
			self._diag(MSG_STORE_LOCAL.format(what=what, target=name), span)
		elif referent == bid:
			self._diag(MSG_STORE_ITSELF.format(what=what, target=name), span)
		else:
			holder = self._place_name(bid)
			holder = "a temporary" if bid < 0 or holder.startswith("__") else f"'{holder}'"
			self._diag(MSG_STORE_THROUGH.format(what=what, target=name, holder=holder), span)

	# ── names and diagnostics ────────────────────────────────────────────

	def _what(self, bid: int) -> str:
		if bid == _DEAD_BID:
			return "a local of the called function"
		name = self.binding_names.get(bid, "?")
		if bid < 0 or name.startswith("__"):
			# A temporary of an expression, or one the compiler bound to a hidden local (`&make()`).
			return "a temporary"
		return f"'{name}'"

	def _place_name(self, bid: int) -> str:
		"""The name a message gives to the local that is written to. The binder of a match arm has a hidden one
		(`__match_binder_.<n>_<name>`)."""
		name = self.binding_names.get(bid, "a temporary")
		return name.split("_", 5)[-1] if name.startswith("__match_binder_.") else name

	def _target_name(self, idx: int) -> tuple[str, str]:
		if idx < len(self.params):
			return "parameter", self.binding_names.get(self.params[idx], "?")
		for bid, i in self.outer_index.items():
			if i == idx:
				return "captured variable", self.binding_names.get(bid, "?")
		return "parameter", "?"

	def _type_of_index(self, idx: int) -> TypeId | None:
		"""The type of parameter `idx`, or of the captured variable numbered so."""
		if idx < len(self.params):
			return self.binding_types.get(self.params[idx])
		return next((self.binding_types.get(bid) for bid, i in self.outer_index.items() if i == idx), None)

	def _diag(self, message: str, span: Span | None) -> None:
		span = span if isinstance(span, Span) else Span()
		if span.line is None:
			# A node without a position of its own (a call through a module alias): the statement it is in.
			span = self._stmt_span
		key = (message, span.file, span.line, span.column)
		if key in self._seen_diags:
			return
		self._seen_diags.add(key)
		self.diagnostics.append(Diagnostic(message=message, severity="error", phase="typecheck", span=span))

	# ── the store rule ───────────────────────────────────────────────────

	def _store(self, target: Atom, origin: set, span: Span | None, seen: set | None = None) -> None:
		"""References with `origin` are written into region `target`."""
		kind = target[0]
		if not origin or kind in ("M", "G"):
			return
		key = ("L", target[1]) if kind in ("L", "H") else _A(target[1]) if kind in ("A", "HA") else target
		if seen is None:
			seen = set()
		if key in seen:
			return
		seen.add(key)
		if key[0] == "L":
			bid = key[1]
			if bid == _DEAD_BID:
				# A local of a callee that has returned: what was stored there is gone with it. The callee is told when the
				# reference points at another local of its own (see `_apply_summary`).
				if _DEAD in self._expand(origin)[0]:
					self._dead_stored = True
				return
			if bid >= 0 and not self.an.may_hold(self.binding_types.get(bid)):
				return
			cur = self.origins.setdefault(bid, set())
			aliases = [a for a in cur if a[0] in ("H", "HA", "RAW")]
			if not origin <= cur:
				cur |= origin
				self.changed = True
			if bid >= 0 and bid not in self.declared:
				# A captured variable receives what the parameters hold: the place that calls the lambda checks it.
				captured = _CV(self._outer(bid))
				for a in self._expand(origin)[0] | origin:
					if a[0] in _PARAM_KINDS:
						self.store_edges.add((captured, _A(a[1]) if a[0] == "A" else a))
					elif a[0] in _CARRIED_KINDS:
						self.store_edges.add((captured, a))
					elif a[0] == "F":
						self.store_edges.add((captured, _UKF))
					elif a[0] == "CL":
						self.store_edges.add((captured, _CLOC))
					elif a[0] == "L" and a[1] >= 0 and a[1] not in self.declared and a[1] not in self._owned_captures:
						# A reference to another captured variable: only the enclosing function knows which of the two lives longer.
						self.store_edges.add((captured, _CV(self._outer(a[1]))))
				for referent in self._viewed_locals(self.binding_types.get(bid), origin):
					if referent >= 0 and referent not in self.declared and referent not in self._owned_captures:
						# The same for a guard that holds a raw pointer to another captured variable.
						self.store_edges.add((captured, _HCV(self._outer(referent))))
			# Every walk looks at what reaches the local, not only the one that reports: a reference that exists only for
			# some callables or some type arguments (`KL`, `KS`, `CL`) becomes a fact of the summary here, and the summary
			# must not depend on which walk made it or on where in the body the reference came from.
			expanded = self._expand(origin)[0]
			self._untraced(expanded, MSG_STORE_UNTRACED, span)
			for a in sorted(expanded):
				if a[0] == "KD":
					# What a callable parameter handed back for a local of a callee that has returned: no local outlives that.
					self.store_edges.add((_KX(a[1]), _LOC))
					continue
				if a == key and bid >= 0 and self.report and self.an.destructor_reads(self.binding_types.get(bid)):
					# A value is moved out of its place before its destructor runs, so a reference to the place reads what is left.
					self._diag(MSG_STORE_ITSELF.format(what=self._what(bid), target=self._place_name(bid)), span)
				if a[1] == bid or a[0] not in ("L", "CL", "G") + _HANDED_KINDS:
					continue
				known = self._scope_known(a[1], span) and self._scope_known(bid, span)
				if known and self._outlives(a[1], bid) and not self._ends_with_closure(a[1], bid):
					continue
				if known and self._destroyed_first(a[1], bid):
					# Gone before the local is, but nothing reads the local then, unless a destructor does.
					self._late_stores.append((bid, ("L", a[1]) if a[0] == "G" else a, span))
					continue
				if a[0] == "CL":
					# Wrong only if the type variable stands for a type that holds a reference: the call that says so reports.
					self.store_edges.add((_CX, _LOC))
				elif a[0] not in ("L", "G"):
					self._keeps(a[1])
				elif self.report and known:
					what = self._what(a[1])
					self._reported_referents.add(a[1])
					self._diag(MSG_STORE_LOCAL.format(what=what, target=self._place_name(bid)), span)
			if self.report:
				self._check_view(bid, origin, span)
			# Storage reached through a raw pointer may be the same storage: the store reaches it too.
			for alias in aliases:
				self._store(alias, {a for a in origin if a[0] != "G"}, span, seen)
			return
		cur = self.contents.setdefault(key, set())
		if not origin <= cur:
			cur |= origin
			self.changed = True
		if key[0] not in ("A", "B"):
			# Unknown storage behind a raw pointer: what it holds is remembered, nothing can be checked.
			return
		expanded = self._expand(origin)[0]
		self._untraced(expanded, MSG_STORE_UNTRACED, span)
		if self.report:
			role, name = self._target_name(key[1])
			for referent in self._viewed_locals(self._type_of_index(key[1]), origin, through_refs=True):
				self._diag(MSG_STORE_PARAM.format(what=self._what(referent), role=role, target=name), span)
		for a in sorted(expanded | {x for x in origin if x[0] in _PARAM_KINDS}):
			if a[0] in ("L", "G"):
				if self.report:
					role, name = self._target_name(key[1])
					self._diag(MSG_STORE_PARAM.format(what=self._what(a[1]), role=role, target=name), span)
			elif a[0] in _PARAM_KINDS:
				src = _A(a[1]) if a[0] == "A" else a
				if src != key and not (src[0] == "B" and key[0] == "B" and src[1] == key[1]):
					self.store_edges.add((key, src))
			elif a[0] in _CARRIED_KINDS:
				self.store_edges.add((key, a))
			elif a[0] == "F":
				self.store_edges.add((key, _UKF))
			elif a[0] == "KS":
				self._keeps(a[1])
			elif a[0] == "CL":
				self.store_edges.add((key, _CLOC))

	def _viewed_locals(self, target_ty: TypeId | None, origin: set, *, through_refs: bool = False) -> list[int]:
		"""Safe code stores a value with `origin` in a place of type `target_ty`: the locals that a destructor of the value
		can read through a raw pointer it holds (the guard that `ScopedStack.push` returns reads its stack). A raw
		pointer into a local counts when its pointee type is that of the local or of something the local owns. Unsafe
		code vouches for the raw pointers it stores itself."""
		if self._unsafe_depth or self.in_stdlib:
			return []
		locals_ = sorted({a[1] for a in origin if a[0] == "H" and a[1] != _DEAD_BID})
		if not locals_:
			return []
		views, hidden = self.an.destructor_views(target_ty, through_refs=through_refs)
		out: list[int] = []
		for bid in locals_:
			ty = self.binding_types.get(bid) if bid >= 0 else self.expr_types.get(-bid - 1)
			# Where the type of the place hides what is stored, only a local with the pointee inside it counts: a shared
			# handle to one would match for nearly every callback made from the handle.
			if self.an.owns_one_of(ty, views, by_value=False) or self.an.owns_one_of(ty, hidden, by_value=True):
				out.append(bid)
		return out

	def _check_view(self, bid: int, origin: set, span: Span | None) -> None:
		"""A local whose destructor reads another one through a raw pointer may not outlive it (`_viewed_locals`)."""
		for referent in self._viewed_locals(self.binding_types.get(bid), origin) if bid >= 0 else ():
			if referent == bid or not self._scope_known(referent, span) or not self._scope_known(bid, span):
				continue
			if not self._outlives(referent, bid) or self._ends_with_closure(referent, bid):
				self._reported_referents.add(referent)
				self._diag(MSG_STORE_LOCAL.format(what=self._what(referent), target=self._place_name(bid)), span)

	def _keeps(self, bid: int) -> None:
		"""A reference to local `bid` that exists only if a callable parameter handed it back or stored it reaches a
		place that `bid` does not outlive. The callable is not known here: the summary tells the caller, who is."""
		for idx in sorted(self._handed.get(bid, ())):
			self.store_edges.add((_KX(idx), _LOC))

	def _retain(self, origin: set, span: Span | None, param_name: str) -> None:
		"""References with `origin` are handed to a parameter that keeps them forever."""
		expanded = self._expand(origin)[0]
		self._untraced(expanded, MSG_RETAIN_UNTRACED.format(target=param_name), span)
		for a in sorted(expanded | set(origin)):
			if a[0] in ("L", "G"):
				if self.report:
					self._diag(MSG_STORE_RETAINED.format(what=self._what(a[1]), target=param_name), span)
			elif a[0] in _PARAM_KINDS:
				self.retained.add(a[1])
			elif a[0] in _HANDED_KINDS:
				self._keeps(a[1])
			elif a[0] == "KD":
				self.store_edges.add((_KX(a[1]), _LOC))
			elif a[0] == "CL":
				self.store_edges.add((_CX, _LOC))

	# ── the return rule ──────────────────────────────────────────────────

	def _check_return(self, origin: set, expanded: set, raw_vouched: bool, span: Span, expr: H.HExpr) -> None:
		ret_ty = self.return_type
		if ret_ty is None or not self.an.may_hold(ret_ty):
			return
		kind, needs_mut = self.an.return_kind(ret_ty)
		locals_ = sorted({a[1] for a in expanded if a[0] in ("L", "G")})
		untraced = _UNK in expanded and not self.an.lenient
		param_ids = sorted({a[1] for a in expanded if a[0] in _PARAM_KINDS} | {a[1] for a in origin if a[0] in _PARAM_KINDS})
		if kind == "ref":
			if locals_ or untraced or (not param_ids and not raw_vouched):
				self._diag(MSG_RETURN_REF, span)
				return
			if not param_ids:
				# Storage behind a raw pointer of unknown provenance. Unsafe code vouches for it, and so does the standard
				# library, which wraps storage owned by the runtime; elsewhere a reference return needs a parameter.
				return
			if needs_mut and any(self._is_shared_ref_param(i) for i in param_ids):
				self._diag(MSG_RETURN_REF_MUT, span)
			# The single parameter rule counts reference parameters. A callable that the result came out of is not one,
			# when a reference parameter is among the origins too (`return f(&v)` with `v` built from parameter `h`).
			ref_param_ids = [i for i in param_ids if not self._is_callable_param(i)] or param_ids
			if len(ref_param_ids) > 1:
				self._diag(MSG_RETURN_REF_SINGLE, span)
			elif self._ref_origin_param is None:
				self._ref_origin_param = ref_param_ids[0]
			elif ref_param_ids[0] != self._ref_origin_param:
				self._diag(MSG_RETURN_REF_SINGLE, span)
			return
		if kind == "aggregate":
			if locals_ or untraced:
				self._diag(MSG_RETURN_AGGREGATE, span)
				return
			if len(param_ids) > 1 and self._is_constructor_call(expr):
				self._diag(MSG_RETURN_AGGREGATE_SINGLE, span)
				return
			if needs_mut and any(self._is_shared_ref_param(i) for i in param_ids):
				self._diag(MSG_RETURN_AGGREGATE_MUT, span)
			return
		for bid in locals_:
			self._diag(MSG_RETURN_HOLDS.format(what=self._what(bid)), span)
		if untraced and not locals_:
			self._diag(MSG_RETURN_UNTRACED, span)

	def _is_shared_ref_param(self, idx: int) -> bool:
		if idx >= len(self.params):
			return False
		ty = self.binding_types.get(self.params[idx])
		if ty is None:
			return False
		td = self.tt.get(ty)
		return td.kind is TypeKind.REF and not bool(getattr(td, "ref_mut", False))

	def _is_callable_param(self, idx: int) -> bool:
		"""A parameter that is a callable by value: a function value, a callback, an interface value."""
		if idx >= len(self.params):
			return False
		ty = self.binding_types.get(self.params[idx])
		return ty is not None and self.tt.get(ty).kind is not TypeKind.REF and self.an._holds_kind(ty, _OPAQUE_KINDS)

	def _is_constructor_call(self, expr: H.HExpr) -> bool:
		while isinstance(expr, (H.HMove, H.HCopy)):
			expr = expr.subject
		if not isinstance(expr, H.HCall):
			return False
		info = self.call_info.get(expr.callsite_id) if expr.callsite_id is not None else None
		return info is not None and info.target.kind is CallTargetKind.CONSTRUCTOR

	# ── statements ───────────────────────────────────────────────────────

	def _push_scope(self) -> None:
		scope = self._next_scope
		self._next_scope += 1
		self.scope_parent[scope] = self._scope_stack[-1]
		self._scope_stack.append(scope)

	def _pop_scope(self) -> None:
		self._scope_stack.pop()

	def _declare(self, bid: int | None, origin: set) -> None:
		if bid is None:
			return
		bid = int(bid)
		# In the value of an `unsafe` expression or a `catch` arm, only the temporary of a receiver is declared here: it lives
		# where the other temporaries of that value do.
		scope = self._scope_stack[-1]
		self.scope_of[bid] = self._value_scope.get(scope, scope)
		self._note_order(bid)
		origin = self._made_before(bid, origin)
		if not origin or not self.an.may_hold(self.binding_types.get(bid)):
			return
		cur = self.origins.setdefault(bid, set())
		if not origin <= cur:
			cur |= origin
			self.changed = True

	def _walk_block(self, block: H.HBlock | None, *, new_scope: bool = True) -> None:
		if block is None:
			return
		if new_scope:
			self._push_scope()
		for stmt in block.statements:
			self._walk_stmt(stmt)
		if new_scope:
			self._pop_scope()

	def _walk_stmt(self, stmt: object) -> None:
		if self.report and not isinstance(stmt, (H.HBlock, H.HIf, H.HLoop, H.HTry, H.HUnsafeBlock)):
			self._stmt_span = _first_span(stmt)
		if isinstance(stmt, H.HLet):
			self._declare(stmt.binding_id, self._eval(stmt.value))
		elif isinstance(stmt, H.HLocalConst):
			self._declare(stmt.binding_id, set())
		elif isinstance(stmt, H.HAssign):
			origin = self._eval(stmt.value)
			place = self._place(stmt.target)
			span = _first_span(stmt, stmt.target, getattr(stmt.target, "base", None), stmt.value)
			if place is None:
				# Not a place the analysis can name: what is written there cannot be checked.
				if origin and self.report and not self.an.lenient:
					self._diag(MSG_STORE_NO_PLACE, span)
				return
			for region in sorted(place[0]):
				self._store(region, origin, span)
		elif isinstance(stmt, H.HAugAssign):
			self._eval(stmt.value)
			self._place(stmt.target)
		elif isinstance(stmt, H.HExprStmt):
			self._discarded = stmt.expr
			self._eval(stmt.expr)
		elif isinstance(stmt, H.HReturn):
			if stmt.value is not None:
				self._returned = stmt.value
				origin = self._eval(stmt.value)
				self.returns[id(stmt)] = (origin, _first_span(stmt, stmt.value), stmt.value)
				if self._unsafe_depth:
					self.unsafe_returns.add(id(stmt.value))
		elif isinstance(stmt, H.HIf):
			self._eval(stmt.cond)
			self._walk_block(stmt.then_block)
			self._walk_block(stmt.else_block)
		elif isinstance(stmt, H.HLoop):
			self._walk_block(stmt.body)
		elif isinstance(stmt, H.HBlock):
			self._walk_block(stmt)
		elif isinstance(stmt, H.HUnsafeBlock):
			self._unsafe_depth += 1
			self._walk_block(stmt.block)
			self._unsafe_depth -= 1
		elif isinstance(stmt, H.HTry):
			self._walk_block(stmt.body)
			for arm in stmt.catches:
				self._push_scope()
				self._declare(arm.binder_id, set())
				self._walk_block(arm.block, new_scope=False)
				self._pop_scope()
		elif isinstance(stmt, H.HThrow):
			self._eval(stmt.value)
		elif isinstance(stmt, H.HAssert):
			self._eval(stmt.cond)
			if stmt.msg is not None:
				self._eval(stmt.msg)
		elif isinstance(stmt, H.HExpr):
			self._discarded = stmt
			self._eval(stmt)
		# HBreak, HContinue, HRethrow: nothing flows.

	# ── places ───────────────────────────────────────────────────────────

	def _place(self, expr: object) -> tuple[set, TypeId | None] | None:
		"""The regions a place expression may name, and its type. None when `expr` is not a place."""
		if isinstance(expr, H.HVar):
			bid = self._binding_of(expr)
			if bid is None or bid not in self.binding_types:
				return None
			return self._region_of_binding(bid), self.binding_types.get(bid)
		if isinstance(expr, H.HPlaceExpr):
			cur = self._place(expr.base)
			if cur is None:
				return None
			regions, ty = cur
			for i, proj in enumerate(expr.projections):
				if i == 0 and isinstance(proj, H.HPlaceDeref) and self._is_borrowed_capture(expr.base):
					continue
				if isinstance(proj, H.HPlaceDeref):
					regions, ty = self._load(regions, ty), self.an.pointee(ty)
					continue
				regions, ty = self._auto_deref(regions, ty)
				if isinstance(proj, H.HPlaceField):
					ty = self.an.field_type(ty, proj.name)
				elif isinstance(proj, H.HPlaceIndex):
					self._eval(proj.index)
					ty = self._element_type(ty)
				else:
					ty = None
			final = self.expr_types.get(expr.node_id)
			return regions, (final if final is not None else ty)
		if isinstance(expr, H.HField):
			cur = self._place(expr.subject) or self._ref_rvalue_place(expr.subject)
			if cur is None:
				return None
			regions, ty = self._auto_deref(*cur)
			final = self.expr_types.get(expr.node_id)
			return regions, (final if final is not None else self.an.field_type(ty, expr.name))
		if isinstance(expr, H.HIndex):
			cur = self._place(expr.subject) or self._ref_rvalue_place(expr.subject)
			if cur is None:
				return None
			self._eval(expr.index)
			regions, ty = self._auto_deref(*cur)
			final = self.expr_types.get(expr.node_id)
			return regions, (final if final is not None else self._element_type(ty))
		if isinstance(expr, H.HUnary) and expr.op is H.UnaryOp.DEREF:
			cur = self._place(expr.expr)
			if cur is not None and self._is_borrowed_capture(expr.expr):
				regions, ty = cur
			elif cur is not None:
				regions, ty = self._load(cur[0], cur[1]), self.an.pointee(cur[1])
			else:
				regions, ty = self._eval(expr.expr), self.an.pointee(self.expr_types.get(expr.expr.node_id))
			final = self.expr_types.get(expr.node_id)
			return regions, (final if final is not None else ty)
		return None

	def _is_borrowed_capture(self, expr: object) -> bool:
		"""A variable that the lambda captured by borrow, where the body has it as the reference it captured (the receiver
		of a method call): its value is a reference to the variable, not what the variable holds."""
		if not isinstance(expr, H.HVar):
			return False
		bid = self._binding_of(expr)
		ty, declared_ty = self.expr_types.get(expr.node_id), self.binding_types.get(bid) if bid is not None else None
		if ty is None or declared_ty is None or ty == declared_ty or bid in self.declared:
			return False
		return self.tt.get(ty).kind is TypeKind.REF and self.an.pointee(ty) == declared_ty

	def _ref_rvalue_place(self, expr: H.HExpr) -> tuple[set, TypeId | None] | None:
		"""A reference that is not itself a place (a call result): its fields and elements are places in what it points at."""
		ty = self.expr_types.get(getattr(expr, "node_id", None))
		if ty is None or self.tt.get(ty).kind is not TypeKind.REF:
			return None
		return self._eval(expr), self.an.pointee(ty)

	def _is_place_expr(self, expr: object) -> bool:
		if isinstance(expr, H.HVar):
			bid = self._binding_of(expr)
			return bid is not None and bid in self.binding_types
		if isinstance(expr, H.HPlaceExpr):
			return self._is_place_expr(expr.base)
		if isinstance(expr, (H.HField, H.HIndex)):
			subject_ty = self.expr_types.get(getattr(expr.subject, "node_id", None))
			return self._is_place_expr(expr.subject) or (subject_ty is not None and self.tt.get(subject_ty).kind is TypeKind.REF)
		if isinstance(expr, H.HUnary):
			return expr.op is H.UnaryOp.DEREF
		return False

	def _auto_deref(self, regions: set, ty: TypeId | None) -> tuple[set, TypeId | None]:
		"""A field or an element of a reference is a field or an element of what it points at."""
		while ty is not None and self.tt.get(ty).kind is TypeKind.REF:
			regions, ty = self._load(regions, ty), self.an.pointee(ty)
		return regions, ty

	def _element_type(self, ty: TypeId | None) -> TypeId | None:
		if ty is None:
			return None
		td = self.tt.get(ty)
		if td.kind is TypeKind.ARRAY and td.param_types:
			return td.param_types[0]
		return None

	# ── expressions ──────────────────────────────────────────────────────

	def _eval(self, expr: object) -> set:
		"""Origin of the value of `expr`. Evaluates every sub-expression, so that calls and stores inside are seen."""
		origin = self._eval_inner(expr)
		ty = self.expr_types.get(getattr(expr, "node_id", None)) if isinstance(expr, H.HNode) else None
		if ty is None:
			return origin
		if not self.an.may_hold(ty):
			return set()
		if self.an.is_conditional(ty):
			# Only a callback or a generic callee can have put a reference to a local in here, and only if the type
			# variable stands for a type that holds one: no rule reports it in the template, the summary tells the call that
			# knows the type argument (see the module text).
			if any(a[0] == "L" for a in origin):
				origin = {("CL", a[1]) if a[0] == "L" else a for a in origin}
			return origin
		if self.an.is_borrow_free(ty):
			# Only raw pointers in here, and a raw pointer is not a borrow.
			origin = self._through_raw(origin)
			if not origin and self.tt.get(ty).kind is TypeKind.RAW_PTR:
				# A raw pointer that came from nowhere the analysis saw points at unknown storage.
				origin = {_RAW}
		return origin

	def _eval_inner(self, expr: object) -> set:
		if isinstance(expr, H.HVar):
			bid = self._binding_of(expr)
			if bid is None or bid not in self.binding_types:
				return set()
			if self._is_borrowed_capture(expr):
				return self._region_of_binding(bid)
			return self._origin_of_binding(bid)
		if isinstance(expr, H.HFnPtrConst):
			# A named function used as a value: the place that calls it applies its summary.
			fn_id = getattr(expr.fn_ref, "fn_id", None)
			return {self.an.fn_atom(fn_id, self.involved and fn_id in self.an.lambda_specs)} if fn_id is not None else {_UKF}
		if isinstance(expr, (H.HLiteralInt, H.HLiteralString, H.HLiteralBool, H.HLiteralUint, H.HLiteralUint64, H.HLiteralFloat, H.HQualifiedMember, H.HTraitExpr)):
			return set()
		if isinstance(expr, H.HPlaceExpr):
			if not expr.projections:
				return self._eval(expr.base)
			return self._read_place(expr)
		if isinstance(expr, (H.HField, H.HIndex)):
			subject_ty = self.expr_types.get(getattr(expr.subject, "node_id", None))
			if self._is_place_expr(expr.subject) or (subject_ty is not None and self.tt.get(subject_ty).kind is TypeKind.REF):
				return self._read_place(expr)
			# A field or an element of a value that is not stored anywhere yet: it holds what the value holds.
			origin = self._eval(expr.subject)
			if not isinstance(expr.subject, (H.HField, H.HIndex)):
				# What is not read stays behind in a temporary of the block, with its destructor.
				self._temp(expr.subject, origin, of_block=True)
			if isinstance(expr, H.HIndex):
				self._eval(expr.index)
			return origin
		if isinstance(expr, H.HUnary):
			if expr.op is H.UnaryOp.DEREF:
				return self._read_place(expr)
			self._eval(expr.expr)
			return set()
		if isinstance(expr, H.HBorrow):
			place = self._place(expr.subject)
			if place is not None:
				return set(place[0])
			return self._temp(expr.subject, self._eval(expr.subject))
		if isinstance(expr, (H.HMove, H.HCopy)):
			return self._eval(expr.subject)
		if isinstance(expr, H.HCast):
			return self._eval(expr.value)
		if isinstance(expr, H.HBinary):
			self._eval(expr.left)
			self._eval(expr.right)
			return set()
		if isinstance(expr, H.HTernary):
			self._eval(expr.cond)
			return self._eval(expr.then_expr) | self._eval(expr.else_expr)
		if isinstance(expr, (H.HCall, H.HMethodCall, H.HInvoke)):
			return self._eval_call(expr)
		if isinstance(expr, H.HLambda):
			return self._eval_lambda(expr)
		if isinstance(expr, H.HMatchExpr):
			return self._eval_match(expr)
		if isinstance(expr, H.HTryExpr):
			origin = self._eval(expr.attempt)
			for arm in expr.arms:
				self._push_scope()
				# The binder holds the caught error and is dropped when the arm ends: a local of the arm.
				self._declare(self._try_arm_binders.get(id(arm)), set())
				self._walk_block(arm.block, new_scope=False)
				if arm.result is not None:
					value = self._eval_block_value(arm.result)
					self._leave_block(expr, arm.result, value)
					origin |= value
				self._pop_scope()
			return origin
		if isinstance(expr, H.HUnsafeExpr) and not expr.is_unsafe:
			# Not a block of the source: the temporaries of a receiver that leading-dot arguments use again. They belong to
			# the surrounding scope, and the value is the one of the call (or index) itself.
			self._walk_block(expr.body, new_scope=False)
			if expr is self._returned:
				self._returned = expr.result
			return self._eval(expr.result)
		if isinstance(expr, H.HUnsafeExpr):
			# The value is computed inside the block and moved out of it: it may not hold a reference to a local of the
			# block (the block rule), here and in a `catch` arm above.
			self._push_scope()
			self._unsafe_depth += 1
			self._walk_block(expr.body, new_scope=False)
			origin = self._eval_block_value(expr.result)
			self._leave_block(expr, expr.result, origin)
			self._unsafe_depth -= 1
			self._pop_scope()
			return origin
		if isinstance(expr, H.HArrayLiteral):
			origin: set = set()
			for el in expr.elements:
				origin |= self._eval(el)
			return origin
		if isinstance(expr, H.HMapLiteral):
			origin = set()
			for entry in expr.entries:
				origin |= self._eval(entry.key)
				origin |= self._eval(entry.value)
			return origin
		if isinstance(expr, H.HExceptionInit):
			for arg in expr.pos_args:
				self._eval(arg)
			for kw in expr.kw_args:
				self._eval(kw.value)
			return set()
		if isinstance(expr, H.HFString):
			for hole in expr.holes:
				self._eval(hole.expr)
			return set()
		if isinstance(expr, H.HTypeApp):
			return self._eval(expr.fn)
		# A form this analysis does not know. Its value may hold what its parts hold, and more.
		origin = {_UNK}
		for name in getattr(expr, "__dataclass_fields__", None) or ():
			val = getattr(expr, name, None)
			if isinstance(val, H.HExpr):
				origin |= self._eval(val)
			elif isinstance(val, list):
				for item in val:
					if isinstance(item, H.HExpr):
						origin |= self._eval(item)
		return origin

	def _read_place(self, expr: H.HExpr) -> set:
		place = self._place(expr)
		if place is None:
			return {_UNK}
		regions, ty = place
		if ty is not None and not self.an.may_hold(ty):
			return set()
		return self._load(regions, ty)

	def _eval_lambda(self, lam: H.HLambda) -> set:
		"""A closure holds what it captured. Its body is checked as a function of its own, once, when violations are reported."""
		if self.report and id(lam) not in self._checked_lambdas:
			self._checked_lambdas.add(id(lam))
			inner = self._lambda_pass(lam)
			inner.run(report=True)
			for d in inner.diagnostics:
				self._diag(d.message, d.span)
		origin: set = set()
		if lam.node_id is not None:
			self._lambdas[int(lam.node_id)] = lam
			origin.add(("F", int(lam.node_id)))
		captures = list(lam.captures or [])
		if captures:
			for cap in captures:
				bid = int(cap.key.root_local)
				if cap.kind in (HCaptureKind.REF, HCaptureKind.REF_MUT):
					origin |= self._region_of_binding(bid)
				else:
					origin |= self._origin_of_binding(bid)
			return origin
		for cap in lam.explicit_captures or []:
			if cap.binding_id is None:
				continue
			bid = int(cap.binding_id)
			if cap.kind in ("ref", "ref_mut"):
				origin |= self._region_of_binding(bid)
			else:
				origin |= self._origin_of_binding(bid)
		return origin

	def _eval_match(self, expr: H.HMatchExpr) -> set:
		scrutinee = self._eval(expr.scrutinee)
		scrut_ty = self.expr_types.get(expr.scrutinee.node_id)
		scrut_place = self._place(expr.scrutinee)
		by_ref = scrut_ty is not None and self.tt.get(scrut_ty).kind is TypeKind.REF
		# A scrutinee that is not a place is a temporary of the scope the match is in, not of an arm.
		scrut_temp: set | None = None
		if scrut_place is None and not by_ref:
			scrut_temp = self._temp(expr.scrutinee, scrutinee)
		origin: set = set()
		for arm in expr.arms:
			self._push_scope()
			for pos, bid in enumerate(arm.binder_ids or []):
				binder_ty = self.binding_types.get(int(bid))
				field_ty = self._arm_field_type(scrut_ty, arm, pos)
				binder_is_ref = binder_ty is not None and self.tt.get(binder_ty).kind is TypeKind.REF
				takes_value = field_ty is not None and binder_ty == field_ty
				if by_ref:
					# Through a reference, the binder is a reference to the payload unless the payload is taken out by value.
					if not binder_is_ref or takes_value:
						bound = self._load(scrutinee, binder_ty)
					elif field_ty is None:
						bound = scrutinee | self._load(scrutinee, binder_ty)
					else:
						bound = scrutinee
				elif binder_is_ref and not takes_value:
					# The binder borrows the payload where the scrutinee lives. When the payload type is not known, it may
					# also be a reference taken out by value.
					bound = set(scrut_place[0]) if scrut_place is not None else set(scrut_temp or ())
					if field_ty is None:
						bound |= scrutinee
				else:
					bound = scrutinee
				self._declare(int(bid), bound)
			self._walk_block(arm.block, new_scope=False)
			if arm.result is not None:
				value = self._eval(arm.result)
				self._leave_block(expr, arm.result, value)
				origin |= value
			self._pop_scope()
		return origin

	def _arm_field_type(self, scrut_ty: TypeId | None, arm: H.HMatchArm, pos: int) -> TypeId | None:
		if scrut_ty is None or arm.ctor is None:
			return None
		ty = scrut_ty
		while self.tt.get(ty).kind is TypeKind.REF:
			nxt = self.an.pointee(ty)
			if nxt is None:
				return None
			ty = nxt
		if self.tt.get(ty).kind is not TypeKind.VARIANT:
			return None
		inst = self.tt.get_variant_instance(ty)
		if inst is None:
			return None
		arm_inst = getattr(inst, "arms_by_name", {}).get(arm.ctor)
		if arm_inst is None:
			return None
		indices = list(arm.binder_field_indices or [])
		idx = indices[pos] if pos < len(indices) else pos
		if 0 <= idx < len(arm_inst.field_types):
			return arm_inst.field_types[idx]
		return None

	# ── calls ────────────────────────────────────────────────────────────

	def _eval_call(self, expr: H.HExpr) -> set:
		info = self.call_info.get(expr.callsite_id) if getattr(expr, "callsite_id", None) is not None else None
		target = info.target if info is not None else None
		kind = target.kind if target is not None else None
		callee_id: FunctionId | None = None
		symbol: FunctionId | None = target.symbol if kind is CallTargetKind.DIRECT else None
		summary: OriginSummary | None = None
		array_method = False
		# The implementations that a call of a trait method on a type variable may reach.
		trait_targets: list[FunctionId] = []
		if kind is CallTargetKind.INTRINSIC:
			summary = _INTRINSIC_SUMMARIES.get(target.intrinsic)
		elif symbol is not None:
			if symbol.module == _INTRINSIC_METHOD_MODULE and symbol.name.startswith(_INTRINSIC_METHOD_PREFIX):
				if self._receiver_is_array(expr):
					array_method = True
					summary = _ARRAY_METHOD_SUMMARIES.get(symbol.name[len(_INTRINSIC_METHOD_PREFIX):])
			else:
				summary = self.an.declared_summary(symbol)
				if summary is None:
					callee_id = self.an.resolve(symbol, self.instantiations.get(expr.callsite_id))
					if callee_id is None:
						callee_id = self._resolved_decl(expr)
					if callee_id is not None:
						summary = self._summary_of(callee_id, _first_span(expr), self._involved_call(expr, callee_id, info))
		elif kind is None or kind is CallTargetKind.TRAIT:
			callee_id = self._resolved_decl(expr)
			if callee_id is not None:
				summary = self._summary_of(callee_id, _first_span(expr), self._involved_call(expr, callee_id, info))
			elif kind is CallTargetKind.TRAIT and self.involved:
				trait_targets = self.an.trait_targets(target.trait_key, target.method_name)

		# The arguments in parameter order, the receiver first.
		arg_exprs: list[H.HExpr] = []
		callee_expr: H.HExpr | None = None
		if isinstance(expr, H.HMethodCall):
			arg_exprs.append(expr.receiver)
		elif isinstance(expr, H.HInvoke):
			callee_expr = expr.callee
		elif isinstance(expr, H.HCall) and kind is not CallTargetKind.CONSTRUCTOR:
			# A callee that is a value (a closure in a local); a function name has no origin.
			if not isinstance(expr.fn, (H.HVar, H.HQualifiedMember, H.HTypeApp)) or (isinstance(expr.fn, H.HVar) and self._binding_of(expr.fn) is not None):
				callee_expr = expr.fn
		arg_exprs.extend(expr.args)
		kw_exprs = [kw for kw in getattr(expr, "kwargs", None) or []]
		param_names = self._callee_param_names(callee_id)
		slots: dict[int, H.HExpr] = dict(enumerate(arg_exprs))
		for kw in kw_exprs:
			idx = param_names.index(kw.name) if param_names and kw.name in param_names else len(slots)
			while idx in slots:
				idx += 1
			slots[idx] = kw.value
		sig_params: list[TypeId | None] = list(info.sig.param_types) if info is not None else []
		indirect = kind is CallTargetKind.INDIRECT
		# How an interface method takes its receiver; None for every other call.
		self_mode: str | None = None
		# The implementations that a call of an interface or trait method named `call` may reach.
		call_targets: list[FunctionId] | None = []
		call_self_mode: str | None = None
		if isinstance(expr, H.HMethodCall) and expr.method_name == "call" and summary is None and kind in (CallTargetKind.INDIRECT, CallTargetKind.TRAIT, None):
			# `f.call(args)` on a closure or a callback: the receiver is the callee value, not a parameter.
			indirect = True
			callee_expr = arg_exprs[0]
			slots = {i - 1: e for i, e in slots.items() if i > 0}
			if len(sig_params) == len(slots) + 1:
				sig_params = sig_params[1:]
			# `call` may also be a method of an interface with written implementations: the call may do what they do.
			call_self_mode = self.an.interface_self_mode(self.expr_types.get(expr.receiver.node_id), "call")
			if call_self_mode is not None:
				call_targets = self.an.dispatch_targets(self.expr_types.get(expr.receiver.node_id), "call")
			elif trait_targets:
				call_targets = trait_targets
		elif indirect and isinstance(expr, H.HMethodCall):
			recv_ty = self.expr_types.get(expr.receiver.node_id)
			self_mode = self.an.interface_self_mode(recv_ty, expr.method_name)
			if len(sig_params) == len(slots) - 1:
				# Interface dispatch: the recorded signature lists the parameters after `self`.
				sig_params = [None] + sig_params
			targets = self.an.dispatch_targets(recv_ty, expr.method_name) if self_mode is not None else None
			if targets:
				# The call reaches one of the implementations: it may do what any of them does.
				summary = self._dispatch_summary(targets, _first_span(expr))
				indirect = False
		callee_value: set = self._eval(callee_expr) if callee_expr is not None else set()
		n = (max(slots) + 1) if slots else 0
		args: list[set] = [set() for _ in range(n)]
		arg_types: list[TypeId | None] = [None] * n
		# Parameters that take their argument by `&mut` whatever the recorded type says, and those that never do.
		force_mut: set[int] = set()
		never_mut: set[int] = set()
		# Parameters that are references, and those that are `&mut` (for `CallSource`).
		by_ref: set[int] = set()
		by_mut: set[int] = set()
		for idx in sorted(slots):
			arg = slots[idx]
			origin = self._eval(arg)
			arg_ty = self.expr_types.get(arg.node_id)
			param_ty = sig_params[idx] if idx < len(sig_params) else None
			if idx == 0 and isinstance(expr, H.HMethodCall) and arg is expr.receiver:
				param_is_ref = param_ty is not None and self.tt.get(param_ty).kind is TypeKind.REF
				if arg_ty is not None and self.tt.get(arg_ty).kind not in (TypeKind.REF, TypeKind.RAW_PTR) and not isinstance(arg, H.HBorrow) and (param_is_ref or array_method or self_mode in ("shared", "mut")):
					# The receiver is borrowed for the call. A built-in array method and an interface method record the
					# receiver by its own type, not as a reference: the receiver is still the place, not a copy of it.
					place = self._place(arg)
					origin = set(place[0]) if place is not None else self._temp(arg, origin)
					if param_is_ref:
						arg_ty = param_ty
					elif array_method or self_mode == "mut":
						force_mut.add(0)
				if self_mode == "shared":
					never_mut.add(0)
			args[idx] = origin
			arg_types[idx] = param_ty if param_ty is not None else arg_ty
			mode = self.tt.get(arg_types[idx]) if arg_types[idx] is not None else None
			if (mode is not None and mode.kind is TypeKind.REF) or (idx == 0 and isinstance(expr, H.HMethodCall) and arg is expr.receiver and (array_method or self_mode in ("shared", "mut"))):
				by_ref.add(idx)
				if idx in force_mut or self_mode == "mut" and idx == 0 or (mode is not None and mode.kind is TypeKind.REF and mode.ref_mut):
					by_mut.add(idx)

		span = _first_span(expr, getattr(expr, "receiver", None), getattr(expr, "fn", None), *arg_exprs)
		if kind is CallTargetKind.CONSTRUCTOR:
			result: set = set()
			for origin in args:
				result |= origin
			return result
		if isinstance(callee_expr, H.HLambda) and callee_expr.node_id is not None:
			# A lambda called where it is written: its own summary says what the call does.
			invoked = self._invoke_lambda(int(callee_expr.node_id), args, span)
			if invoked is not None:
				self._note_sources(expr, slots, args, arg_types, by_ref, by_mut, invoked, None, callee_expr)
				return self._call_result(expr, invoked, span)
		if callee_expr is not None:
			# The callee is a value. A lambda or a named function is applied; a callable that came in through a parameter
			# is left to the caller, who may know it; of anything else only the parameter types are known. The result may
			# also hold what the callee value holds. A lambda body may not return a reference to its own captured storage,
			# so the storage of the callee value is not among the origins.
			mut_pos = {i for i, ty in enumerate(arg_types) if self._takes_mut(ty)}
			result = set(callee_value) | self._reach(callee_value)
			result |= self._call_through(callee_value, args, span, mut_pos=mut_pos)
			if call_targets is None or call_targets:
				receiver_ty = self.expr_types.get(callee_expr.node_id)
				receiver = callee_value
				if receiver_ty is None or self.tt.get(receiver_ty).kind is not TypeKind.REF:
					place = self._place(callee_expr)
					receiver = set(place[0]) if place is not None else self._temp(callee_expr, callee_value)
				if call_targets is None:
					# An implementation that cannot be looked into: judged by the parameter types, as for other method names.
					dispatched = self.an.conservative_summary([receiver_ty, *arg_types], (0,) if call_self_mode == "mut" else (), (0,) if call_self_mode == "shared" else ())
				else:
					dispatched = self._dispatch_summary(call_targets, span)
				self._apply_retaining(None, dispatched, [receiver, *args], span)
				result |= self._apply_summary(dispatched, [receiver, *args], span, cond="conditional" if trait_targets else "holds")
			self._note_sources(expr, slots, args, arg_types, by_ref, by_mut, result, None, callee_expr)
			return self._call_result(expr, result, span)
		if indirect:
			# A method behind an interface whose implementations cannot all be looked into.
			summary = self.an.conservative_summary(arg_types, force_mut, never_mut)
			result = self._apply_summary(summary, args, span)
			self._note_sources(expr, slots, args, arg_types, by_ref, by_mut, result, summary)
			return self._call_result(expr, result, span)
		if summary is None:
			summary = self.an.conservative_summary(arg_types, force_mut, never_mut)
			if trait_targets:
				# The type variable may stand for a type whose implementation does more than the parameter types say.
				result = self._apply_summary(summary, args, span) | self._apply_trait_targets(trait_targets, args, span)
				self._note_sources(expr, slots, args, arg_types, by_ref, by_mut, result, summary)
				return self._call_result(expr, result, span)
		self._apply_retaining(callee_id if callee_id is not None else symbol, summary, args, span)
		result = self._apply_summary(summary, args, span, cond=self._type_args_hold(expr, callee_id, info))
		self._note_sources(expr, slots, args, arg_types, by_ref, by_mut, result, summary)
		return self._call_result(expr, result, span)

	def _note_sources(self, expr: H.HExpr, slots: Mapping[int, H.HExpr], args: list[set], arg_types: list[TypeId | None], by_ref: set[int], by_mut: set[int], result: set, summary: OriginSummary | None, callee: H.HExpr | None = None) -> None:
		"""Record which operands the result of this call borrows from (`CallSource`).

		The summary names them. What a callable among the arguments hands back is known only as regions of this function,
		and so is the result of calling a value (`summary` is None, `callee` is that value): there an operand counts when
		the result may point where it points, or hold what is stored there. Of a callable that came in through a parameter
		(`KR`) nothing is known here: it may return a reference out of every argument that has one to give.
		"""
		if not self.report:
			return
		points: set[int] = set()
		holds: set[int] = set()
		through: set[int] = set()
		handed: set[int] = set()
		if summary is None:
			handed.update(slots)
		else:
			fed: dict[int, set[Atom]] = {}
			for target, source in summary.stores:
				if target[0] in ("K", "KM"):
					fed.setdefault(target[1] // 256, set()).add(source)
			work = list(summary.ret)
			seen: set[Atom] = set()
			while work:
				atom = work.pop()
				if atom in seen:
					continue
				seen.add(atom)
				if atom[0] in ("A", "VA"):
					points.add(atom[1])
				elif atom[0] == "B":
					holds.add(atom[1])
				elif atom[0] in ("M", "HA"):
					# `HA`: a raw pointer to what the argument points at, next to the references in the result.
					holds.add(atom[1])
					through.add(atom[1])
				elif atom[0] == "KR":
					# The result of calling the callable in this parameter: what it captured, or what it was called with.
					handed.add(atom[1])
					for source in fed.get(atom[1], ()):
						if source[0] in ("A", "VA", "B"):
							handed.add(source[1])
						else:
							work.append(source)
		result_ty = self.expr_types.get(getattr(expr, "node_id", None))
		unknown = any(a[0] == "KR" for a in result)
		for idx in handed & set(slots):
			if args[idx] & result or (unknown and self.an.may_lead_to(arg_types[idx], result_ty)):
				points.add(idx)
			if self._reach(args[idx]) & result:
				holds.add(idx)
				if self.an.leads_through_exclusive(arg_types[idx]):
					through.add(idx)
		sources = [CallSource(slots[idx], idx in by_ref, idx in by_mut, idx in points, idx in holds, idx in through) for idx in sorted(slots) if idx in points or idx in holds]
		if isinstance(callee, H.HLambda):
			# Called where it is written: the result may borrow what the lambda captured.
			inner = self._lambda_pass(callee)
			for bid, _idx in sorted(inner.outer_index.items(), key=lambda item: item[1]):
				var = H.HVar(name=self.binding_names.get(bid, "_b"), binding_id=bid)
				region, origin = self._region_of_binding(bid), self._origin_of_binding(bid)
				if region & result or (origin & result and bid not in inner._owned_captures and self.an.leads_through_exclusive(self.binding_types.get(bid))):
					sources.append(CallSource(var, True, True, True, bool(origin & result)))
				elif origin & result:
					sources.append(CallSource(var, False, False, True, bool(self._reach(origin) & result)))
		elif callee is not None:
			# A closure holds what it captured, and a method behind an interface may hand out a reference to its receiver.
			sources.append(CallSource(callee, self._reads_receiver(callee, result), False, True, True))
		self.an._pass_sources[(id(expr), self.involved)] = tuple(sources)
		self.an.call_sources[id(expr)] = (expr, (*sources, *self.an._pass_sources.get((id(expr), not self.involved), ())))

	def _reads_receiver(self, callee: H.HExpr, result: set) -> bool:
		"""True if the result of calling this value may be a reference to the storage of the value itself."""
		place = self._place(callee)
		return place is not None and bool(set(place[0]) & result)

	def _dispatch_summary(self, targets: list[FunctionId], span: Span | None) -> OriginSummary:
		"""A call of an interface or trait method reaches one of these implementations: it may do what any of them does."""
		found = [self._summary_of(t, span) or _EMPTY_SUMMARY for t in targets]
		return OriginSummary(ret=frozenset().union(*(f.ret for f in found)), stores=frozenset().union(*(f.stores for f in found)), retained=frozenset().union(*(f.retained for f in found)))

	def _apply_trait_targets(self, targets: list[FunctionId], args: list[set], span: Span | None) -> set:
		"""A call of a trait method on a type variable: apply what any of the implementations does. An implementation may be
		written for a generic type, whose arguments are part of what the type variable stands for: what it does only for
		some of them is passed on to the caller of this function, who knows them."""
		summary = self._dispatch_summary(targets, span)
		self._apply_retaining(targets[0], summary, args, span)
		return self._apply_summary(summary, args, span, cond="conditional")

	def _takes_mut(self, ty: TypeId | None) -> bool:
		"""A parameter type through which the callee can store a reference: `&mut` to something that can hold one."""
		if ty is None:
			return False
		td = self.tt.get(ty)
		return td.kind is TypeKind.REF and bool(getattr(td, "ref_mut", False)) and self.an.may_hold(self.an.pointee(ty))

	def _call_result(self, expr: H.HExpr, result: set, span: Span | None) -> set:
		"""A result that may hold a reference to a local of the callee: reported here when its type can hold one."""
		ty = self.expr_types.get(getattr(expr, "node_id", None))
		if ty is not None and self.an._holds_kind(ty, _OPAQUE_KINDS) and not any(a[0] in _CALLABLE_ATOMS for a in result):
			# A value that may be a closure, and no lambda or function it could be is known: whoever calls it knows
			# nothing about it.
			result = result | {_UKF}
		# A result that this function returns as it is goes to the caller, who is told what it holds. Anything else this
		# function does with it, it does with a value whose referent is gone already: a local, a field, an argument of
		# the next call and a temporary all hold it past its referent. When only the caller knows whether the reference
		# exists (it knows the callable, or the type argument), the summary tells the caller so.
		taken_over = expr is self._returned
		handed_back = {a for a in result if a[0] == "KD"}
		if handed_back and not taken_over:
			for a in sorted(handed_back):
				self.store_edges.add((_KX(a[1]), _LOC))
			result = result - handed_back
		if _DEAD not in result:
			return result
		if ty is not None and self.an.is_conditional(ty):
			# Still behind a type variable: the caller of this function decides.
			if not taken_over:
				self.store_edges.add((_CX, _LOC))
			return result
		result = result - {_DEAD}
		if self.report and (ty is None or self.an.may_hold(ty)):
			self._diag(MSG_CALL_RETURNS_LOCAL, span)
		return result

	# ── closures ─────────────────────────────────────────────────────────

	def _lambda_pass(self, lam: H.HLambda) -> "_FnPass":
		key = id(lam)
		inner = self._lambda_passes.get(key)
		if inner is None:
			inner = _FnPass(self.an, self.fn_id, self.tf, lam=lam, involved=self.involved)
			self._lambda_passes[key] = inner
		return inner

	def _invoke_lambda(self, lam_id: int, args: list[set], span: Span | None) -> set | None:
		"""Apply what the body of a lambda written in this function does to these arguments. None when it cannot be told."""
		lam = self._lambdas.get(lam_id)
		if lam is None or lam_id in self._active_lambdas:
			return None
		inner = self._lambda_pass(lam)
		self._active_lambdas.add(lam_id)
		try:
			inner.run(report=False)
		finally:
			self._active_lambdas.discard(lam_id)
		self.callees |= inner.callees
		ext: list[set] = [set(args[i]) if i < len(args) else set() for i in range(len(inner.params))]
		captured: dict[int, set] = {}
		for bid, idx in sorted(inner.outer_index.items(), key=lambda item: item[1]):
			while len(ext) <= idx:
				ext.append(set())
			ext[idx] = self._origin_of_binding(bid)
			captured[idx] = self._region_of_binding(bid)
		for idx in sorted(inner.full_summary.retained):
			if idx < len(ext) and ext[idx]:
				self._retain(ext[idx], span, lam.params[idx].name if idx < len(lam.params) else "?")
		# A lambda has no type arguments of its own: what is behind a type variable in it is behind one here.
		return self._apply_summary(inner.full_summary, ext, span, captured, cond="conditional")

	def _call_through(self, callee: set, args: list[set], span: Span | None, every: set | None = None, mut_pos: Iterable[int] = ()) -> set:
		"""A callable value with origin `callee` is called with these arguments, here or by a function it was handed to.
		Returns what the result may hold.

		`every` is what any of its arguments may be, when the positions are not known; `mut_pos` are the positions it
		takes by `&mut` to something that can hold a reference. A lambda of this function and a named function: what
		the body does is applied. A callable that came in through a parameter: the summary tells the caller, who may
		know it. Anything else: the result may hold what any argument holds, and what a `&mut` argument points at may
		receive every other argument.
		"""
		every = every or set()
		mut_pos = set(mut_pos)
		result: set = set()
		everything: set = set(every)
		for origin in args:
			everything |= origin
		known = False
		unknown = _UKF in callee
		if self._call_depth >= _MAX_CALL_DEPTH:
			# Too deep to follow. Nothing further is applied; the call is an error, and its result holds something the
			# analysis cannot name.
			if self.report and not self.an.lenient:
				self._diag(MSG_CALL_TOO_DEEP.format(limit=_MAX_CALL_DEPTH), span)
			return everything | self._reach(everything) | {_UNK}
		self._call_depth += 1
		try:
			for atom in sorted(callee):
				if atom[0] in _CALLABLE_ATOMS:
					applied = self._apply_callable(atom, args, every, span)
					if applied is None:
						unknown = True
					else:
						known = True
						result |= applied
				elif atom[0] in _PARAM_KINDS:
					known = True
					result.add(_KR(atom[1]))
					own_locals: set[int] = set()
					for pos, origin in list(enumerate(args)) + [(_K_ANY, every)]:
						edge = _K(atom[1], pos, pos in mut_pos)
						seen = self._expand(origin)[0] | origin
						if any(a in _GONE for a in seen):
							# Called by a callee that has returned, with a local of that callee: what the callable handed back
							# for it points at nothing now.
							result.add(_KD(atom[1]))
						for a in seen:
							if a[0] == "L":
								outer = self._outer(a[1]) if a[1] >= 0 and a[1] not in self.declared else None
								self.store_edges.add((edge, _CV(outer) if outer is not None else _LOC))
								if outer is None and a[1] != _DEAD_BID:
									own_locals.add(a[1])
							elif a[0] in _HANDED_KINDS:
								self.store_edges.add((edge, _LOC))
							elif a[0] == "CL":
								self.store_edges.add((edge, _CLOC))
								if a[1] != _DEAD_BID:
									own_locals.add(a[1])
							elif a[0] in _PARAM_KINDS:
								self.store_edges.add((edge, _A(a[1]) if a[0] == "A" else a))
							elif a[0] in _CARRIED_KINDS:
								self.store_edges.add((edge, a))
							elif a[0] == "F":
								self.store_edges.add((edge, _UKF))
					if own_locals:
						result |= self._callable_param_effects(atom[1], own_locals, args, every, mut_pos, span)
			if unknown or not known:
				result |= everything | self._reach(everything)
				for pos in sorted(mut_pos):
					if pos >= len(args):
						continue
					others: set = set(every)
					for other, origin in enumerate(args):
						if other != pos:
							others |= origin | self._reach(origin)
					for region in sorted(args[pos]):
						self._store(region, others, span)
			if unknown or not known or any(a[0] in _PARAM_KINDS for a in callee):
				# A callable that is not looked into here may call the closures it is handed, with anything it is given.
				handed = {a for a in everything | self._reach(everything) if a[0] in _CALLABLE_ATOMS}
				if handed:
					self._call_through(handed, [], span, every=everything)
		finally:
			self._call_depth -= 1
		return result

	def _apply_callable(self, atom: Atom, args: list[set], every: set, span: Span | None) -> set | None:
		"""Apply a lambda of this function or a named function to these arguments. None when it cannot be looked into.

		A callable can reach itself: a closure kept in a struct that calls itself through its argument, a visitor whose
		callback walks on, a table of handlers that call each other through the table. An application that is already
		in progress with the same arguments is therefore not started again: it gives what is known of its result so
		far. The results are remembered and only grow; when one grew, the body is walked again (`changed`), so the
		answer is the least fixed point. Within one walk an application is done once, which also keeps a table of `n`
		handlers at `n` applications instead of one per path through the table.
		"""
		pos_of = getattr(span, "line", None), getattr(span, "column", None), getattr(span, "file", None)
		key = (atom, tuple(frozenset(a) for a in args), frozenset(every), pos_of)
		if key in self._calls_in_progress or key in self._calls_done:
			got, dead_stored = self._call_memo.get(key, (set(), False))
			self._dead_stored = self._dead_stored or dead_stored
			return set(got)
		self._calls_in_progress.add(key)
		dead_stored_before, self._dead_stored = self._dead_stored, False
		try:
			if atom[0] == "F":
				lam = self._lambdas.get(atom[1])
				width = max(len(args), len(lam.params) if lam is not None else 0) if every else len(args)
				got = self._invoke_lambda(atom[1], [(args[pos] if pos < len(args) else set()) | every for pos in range(width)], span)
			else:
				got = self._apply_function(atom[1], args, every, span)
		finally:
			self._calls_in_progress.discard(key)
			dead_stored, self._dead_stored = self._dead_stored, dead_stored_before or self._dead_stored
		if got is None:
			return None
		self._calls_done.add(key)
		old, old_dead = self._call_memo.get(key, (set(), False))
		if not got <= old or (dead_stored and not old_dead):
			self._call_memo[key] = (old | got, old_dead or dead_stored)
			self.changed = True
		return old | got

	def _callable_param_effects(self, idx: int, own_locals: set[int], args: list[set], every: set, mut_pos: set[int], span: Span | None) -> set:
		"""The callable in parameter `idx` is called with locals of this function among its arguments. What the callable
		does is known to the caller only (the `K` edges tell it); this is what the call may do to this function's own
		storage, which the caller cannot see. Returns what the result may hold besides `KR(idx)`.

		The result may be a reference to such a local (`KL`), and may hold what the local holds. A local that the
		callable takes by `&mut` may receive a reference to every other argument (`KS` for a local), what those hold,
		and what the callable itself holds.
		"""
		for bid in own_locals:
			self._handed.setdefault(bid, set()).add(idx)
		result: set = {("KL", bid) for bid in own_locals}
		result |= self._reach({("L", bid) for bid in own_locals})
		for pos in sorted(mut_pos):
			if pos >= len(args):
				continue
			targets = [r for r in sorted(args[pos]) if r[0] in ("L", "H") and r[1] in own_locals]
			if not targets:
				continue
			others: set = set(every) | self._reach(every) | {_A(idx), _B(idx)}
			for other, origin in enumerate(args):
				if other != pos:
					others |= origin | self._reach(origin)
			others = {("KS", a[1]) if a[0] == "L" and a[1] in own_locals else a for a in others}
			if any(a in _GONE for a in others):
				# Another argument is a local of a callee that has returned. If the callable stores it here, this local holds
				# it past its referent whatever its own scope is: the caller, who knows the callable, is told.
				self.store_edges.add((_KX(idx), _LOC))
				others = others - set(_GONE)
			for region in targets:
				self._store(region, others, span)
		return result

	def _apply_function(self, fn_index: int, args: list[set], every: set, span: Span | None) -> set | None:
		"""Apply the summary of a named function that was used as a value. None when the function cannot be looked into."""
		fn_id = self.an.fn_refs[fn_index] if fn_index < len(self.an.fn_refs) else None
		if fn_id is None:
			return None
		summary = self.an.declared_summary(fn_id)
		target: FunctionId | None = None
		if summary is None:
			target = self.an.resolve(fn_id, None)
			if target is None:
				if is_lambda_fn_name(fn_id.name) and self.report and not self.an.lenient:
					# A lambda in the summary of a package function, and the package has no entry for the lambda.
					self._diag(MSG_PACKAGE_NO_SUMMARY.format(name=fn_id.name), span)
				return None
			# The type arguments of a named function used as a value are not known here. Those of a lambda are the ones of the
			# function it was written in: the pass over that function that made the value says what they are.
			summary = self._summary_of(target, span, target not in self.an.lambda_specs or fn_index in self.an.involved_fn_refs)
			if summary is None:
				return None
		sig = self.an.signatures_by_id.get(target if target is not None else fn_id)
		width = max(len(args), len(getattr(sig, "param_type_ids", None) or []) if every else 0)
		if every and is_lambda_fn_name(fn_id.name):
			# No signature is recorded under a generated name: as many arguments as the summary speaks of.
			atoms = summary.ret | {a for edge in summary.stores for a in edge}
			width = max([width] + [i + 1 for i in summary.retained] + [(a[1] // 256 if a[0] in ("K", "KM") else a[1]) + 1 for a in atoms if a[0] not in ("RAW", "LOC", "FN", "UKF", "CLOC", "CX")])
		padded = [(args[pos] if pos < len(args) else set()) | every for pos in range(width)]
		self._apply_retaining(target, summary, padded, span)
		spec = self.an.lambda_specs.get(fn_id)
		# Called in the function it was written in, a lambda has that function's type variables: they are still open here.
		return self._apply_summary(summary, padded, span, cond="conditional" if spec is not None and spec.origin_fn_id == self.fn_id else "holds")

	def _involved_call(self, expr: H.HExpr, callee_id: FunctionId, info: object | None) -> bool:
		"""Does this call give a generic function a type argument with an implementation in `beyond_types`, as far as this
		function knows? Yes when the type arguments are not known."""
		if not self.an.beyond_types or not self.an.is_generic(callee_id):
			return False
		type_args = self._type_args_of(expr, callee_id, info)
		return not type_args or any(self.an.involves_beyond_types(t, self.involved) for t in type_args)

	def _summary_of(self, callee_id: FunctionId, span: Span | None, involved: bool = True) -> OriginSummary | None:
		"""The summary of a called function; None when it has none. A generic function of a package without one is an
		error: its body is not here, and the package that analysed it must say what a call does. So is one whose body had
		to be checked again here and could not be. `involved`: see `_involved_call`; so for every call that does not say
		what the type arguments are."""
		if involved and callee_id in self.an.involved_summaries:
			self.callees.add((callee_id, True))
			return self.an.involved_summaries[callee_id]
		self.callees.add((callee_id, False))
		summary = self.an.summaries.get(callee_id)
		if summary is None and callee_id in self.an.checked_again and self.report and not self.an.lenient:
			self._diag(MSG_PACKAGE_NOT_CHECKED.format(name=callee_id.name, what="a trait" if self.an.checked_again_for_trait else "an interface"), span)
		elif summary is None and callee_id in self.an.package_functions and self.report and not self.an.lenient:
			self._diag(MSG_PACKAGE_NO_SUMMARY.format(name=callee_id.name), span)
		return summary

	def _receiver_is_array(self, expr: H.HExpr) -> bool:
		if not isinstance(expr, H.HMethodCall):
			return False
		ty = self.expr_types.get(expr.receiver.node_id)
		while ty is not None and self.tt.get(ty).kind is TypeKind.REF:
			ty = self.an.pointee(ty)
		return ty is not None and self.tt.get(ty).kind is TypeKind.ARRAY

	def _resolved_decl(self, expr: H.HExpr) -> FunctionId | None:
		res = self.call_resolutions.get(getattr(expr, "node_id", None))
		decl = getattr(res, "decl", res)
		fn_id = getattr(decl, "fn_id", None)
		if fn_id is None:
			return None
		return self.an.resolve(fn_id, None)

	def _callee_param_names(self, callee_id: FunctionId | None) -> list[str]:
		spec = self.an.lambda_specs.get(callee_id)
		if spec is not None:
			return [p.name for p in spec.lambda_expr.params]
		sig = self.an.signatures_by_id.get(callee_id) if callee_id is not None else None
		return list(getattr(sig, "param_names", None) or [])

	def _instantiate(self, atom: Atom, args: list[set], captured: Mapping[int, set] | None = None, called: Mapping[int, set] | None = None) -> set:
		"""What a summary atom stands for at this call. `called`: per parameter, what calling the callable in it gave."""
		if atom[0] == "RAW":
			return {_RAW}
		if atom[0] == "LOC":
			return {_DEAD}
		if atom[0] == "CLOC":
			return {_DEAD} if self._cond == "holds" else {("CL", _DEAD_BID)} if self._cond == "conditional" else set()
		if atom[0] in ("FN", "UKF"):
			return {atom}
		idx = atom[1]
		if atom[0] == "CV":
			return set(captured.get(idx, ())) if captured is not None else set()
		if atom[0] == "HCV":
			return self._through_raw(captured.get(idx, ())) if captured is not None else set()
		if atom[0] == "KR":
			return set(called.get(idx, ())) if called is not None else set()
		if idx >= len(args):
			return set()
		if atom[0] == "A":
			return set(args[idx])
		if atom[0] == "HA":
			return self._through_raw(args[idx])
		if atom[0] == "VA":
			# An element of a buffer is in the storage that owns the buffer, unless the `RawBuffer` was rebuilt from a raw
			# pointer (`rawbuffer_from_parts`): then it is only a view, and the element is where that pointer points.
			out: set = set()
			for region in args[idx]:
				held = self.origins.get(region[1], ()) if region[0] in ("L", "H") else self.contents.get(_A(region[1]), ()) if region[0] in ("A", "HA") else ()
				views = {a for a in held if a[0] in ("H", "HA", "RAW")}
				out |= views if views else {region}
			return out
		if atom[0] == "M":
			# What a local reaches that way is valid only while the local is, if it has a destructor: a guard gives it back.
			guards = {("G", a[1]) for a in args[idx] if a[0] == "L" and a[1] != _DEAD_BID and self.an.runs_destructor(self.binding_types.get(a[1]) if a[1] >= 0 else self.expr_types.get(-a[1] - 1))}
			return guards | {_M(a[1]) for a in args[idx] if a[0] in ("A", "HA", "B", "M")}
		return self._reach(args[idx])

	def _type_args_hold(self, expr: H.HExpr, callee_id: FunctionId | None = None, info: object | None = None) -> str:
		"""What the type arguments of this call say about a reference that exists in the callee only if a type variable
		stands for a type that holds one: 'holds' (one of them does, or they are not known), 'conditional' (none does,
		and one is still a type variable of this function), 'none'."""
		type_args = self._type_args_of(expr, callee_id, info)
		if not type_args:
			return "holds"
		if any(self.an.may_hold(t) and not self.an.is_conditional(t) for t in type_args):
			return "holds"
		return "conditional" if any(self.an.is_conditional(t) for t in type_args) else "none"

	def _type_args_of(self, expr: H.HExpr, callee_id: FunctionId | None, info: object | None) -> tuple:
		"""The type arguments of a call, in no particular order; empty when they are not known."""
		inst = self.instantiations.get(expr.callsite_id) if getattr(expr, "callsite_id", None) is not None else None
		return getattr(inst, "type_args", None) or self._bound_type_args(callee_id, info)

	def _bound_type_args(self, callee_id: FunctionId | None, info: object | None) -> tuple:
		"""What the type variables of the callee stand for at a call whose type arguments the checker did not record.

		It records them only when they are all concrete, so this is a call in a generic function that passes a type
		variable of its own on. The declared parameter and return types are matched against the types this call gives
		them. Empty when a type variable of the callee is left without an answer.
		"""
		sig = self.an.signatures_by_id.get(callee_id) if callee_id is not None else None
		call_sig = getattr(info, "sig", None)
		declared = list(getattr(sig, "param_type_ids", None) or [])
		wanted = len(getattr(sig, "type_params", None) or []) + len(getattr(sig, "impl_type_params", None) or [])
		if sig is None or call_sig is None or wanted == 0 or len(declared) != len(call_sig.param_types):
			return ()
		bound: dict = {}
		pairs = list(zip(declared, call_sig.param_types))
		if sig.return_type_id is not None:
			pairs.append((sig.return_type_id, call_sig.user_ret_type))
		if not all(self._bind_type_vars(d, a, bound) for d, a in pairs) or len(bound) < wanted:
			return ()
		return tuple(sorted({t for types in bound.values() for t in types}))

	def _bind_type_vars(self, declared: TypeId, actual: TypeId, bound: dict) -> bool:
		"""Match a declared type against the type a call gives it; note what each type variable stands for. False: they do not line up."""
		table = self.an.type_table
		td = table.get(declared)
		if td.kind is TypeKind.TYPEVAR:
			bound.setdefault(td.type_param_id if td.type_param_id is not None else declared, set()).add(actual)
			return True
		if not table.has_typevar(declared):
			return True
		ta = table.get(actual)
		if ta.kind is not td.kind or ta.name != td.name:
			return False
		parts_d, parts_a = self.an.type_parts(declared), self.an.type_parts(actual)
		if parts_d is None or parts_a is None or len(parts_d) != len(parts_a):
			return False
		return all(self._bind_type_vars(d, a, bound) for d, a in zip(parts_d, parts_a))

	def _apply_summary(self, summary: OriginSummary, args: list[set], span: Span | None, captured: Mapping[int, set] | None = None, cond: str = "holds") -> set:
		cond_before, self._cond = self._cond, cond
		try:
			if (_CX, _LOC) in summary.stores:
				if cond == "conditional":
					self.store_edges.add((_CX, _LOC))
				elif cond == "holds" and self.report:
					self._diag(MSG_CALL_GENERIC_KEEPS, span)
			return self._apply_summary_edges(summary, args, span, captured)
		finally:
			self._cond = cond_before

	def _apply_summary_edges(self, summary: OriginSummary, args: list[set], span: Span | None, captured: Mapping[int, set] | None = None) -> set:
		# Calls the callee makes through a callable it was handed, and what they give: an argument of one such call may be
		# the result of another, hence the rounds.
		call_edges = sorted(e for e in summary.stores if e[0][0] in ("K", "KM"))
		# A second round is needed only when an argument of one such call is the result of another.
		fed_by_results = any(source[0] == "KR" for _target, source in call_edges)
		called: dict[int, set] = {}
		# No round limit: `called` only grows, over the finitely many atoms of this body.
		while call_edges:
			calls: dict[int, dict[int, set]] = {}
			mut_pos: dict[int, set[int]] = {}
			for target, source in call_edges:
				origin = self._instantiate(source, args, captured, called)
				idx, pos = target[1] // 256, target[1] % 256
				calls.setdefault(idx, {}).setdefault(pos, set()).update(origin)
				if target[0] == "KM":
					mut_pos.setdefault(idx, set()).add(pos)
			before = {idx: set(val) for idx, val in called.items()}
			for idx in sorted(calls):
				if idx >= len(args):
					continue
				by_pos = dict(calls[idx])
				every = by_pos.pop(_K_ANY, set())
				if not every and not any(by_pos.values()):
					continue
				callables = {a for a in args[idx] | self._reach(args[idx]) if a[0] in _CALLABLE_ATOMS or a[0] in _PARAM_KINDS or a == _UKF}
				if not callables:
					# The argument holds no callable (a generic parameter that turned out to be plain data): nothing is called.
					continue
				width = (max(by_pos) + 1) if by_pos else 0
				dead_stored_before, self._dead_stored = self._dead_stored, False
				got = self._call_through(callables, [by_pos.get(pos, set()) for pos in range(width)], span, every, mut_pos.get(idx, ()))
				dead_stored, self._dead_stored = self._dead_stored, dead_stored_before or self._dead_stored
				called.setdefault(idx, set()).update(got)
				if (_KX(idx), _LOC) in summary.stores:
					# The callee keeps what this callable hands back or stores longer than a local it calls it with. A
					# callable that is a parameter here is known to the caller of this function only.
					for a in sorted(callables):
						if a[0] in _PARAM_KINDS:
							self.store_edges.add((_KX(a[1]), _LOC))
					if self.report and (dead_stored or _DEAD in got):
						self._diag(MSG_CALL_KEEPS_LOCAL, span)
			if called == before or not fed_by_results:
				break
		for target, source in sorted(summary.stores):
			if target[0] in ("K", "KM", "KX", "CX"):
				continue
			origin = self._instantiate(source, args, captured, called)
			if not origin:
				continue
			for region in sorted(self._instantiate(target, args, captured, called)):
				self._store(region, origin, span)
		result: set = set()
		for atom in summary.ret:
			result |= self._instantiate(atom, args, captured, called)
		return result

	def _apply_retaining(self, callee_id: FunctionId | None, summary: OriginSummary, args: list[set], span: Span | None) -> None:
		retained = set(summary.retained)
		names: list[str] = self._callee_param_names(callee_id)
		if callee_id is not None:
			retained.update(_RETAINING_PARAMS.get((callee_id.module, callee_id.name), ()))
		for idx in sorted(retained):
			if idx < len(args) and args[idx]:
				self._retain(args[idx], span, names[idx] if idx < len(names) else "?")


def _package_of_module(type_table: TypeTable, module: str | None) -> str | None:
	return (getattr(type_table, "module_packages", None) or {}).get(module)


# Packages of the toolchain: they use no other package.
TOOLCHAIN_PACKAGES = ("std", "lang.core")


def _called_method_names(body: H.HBlock) -> set[str]:
	"""The names of all methods a body calls, by itself or in a lambda (`x.name(..)`, `Type::name(..)`)."""
	names: set[str] = set()
	for node in iter_hir_walk(body):
		if isinstance(node, H.HMethodCall):
			names.add(node.method_name)
		elif isinstance(node, H.HQualifiedMember):
			names.add(node.member)
	return names


def package_functions_to_check_again(generic_bodies: Mapping[FunctionId, H.HBlock], other_bodies: Mapping[FunctionId, H.HBlock], signatures_by_id: Mapping[FunctionId, object], type_table: TypeTable, trait_implementations: Iterable[FunctionId] = ()) -> list[FunctionId]:
	"""The generic functions of the loaded packages whose summaries may miss an implementation of this program.

	`generic_bodies`: the untyped bodies of the generic functions of the packages. `other_bodies`: the bodies of every
	other function a generic function of a package may reach: those of the packages that are not generic, and the
	stdlib's when it is compiled from source. They have summaries of their own here, but a generic function that calls
	one still has the summary its package computed. A package saw the implementations written in it. An implementation written anywhere else (in the program, in another package) may be new to it. If a function of a
	package calls a method with the name of a method of such an implementation, the summaries of that package, and of
	every package that may use it, are not to be relied on. Only names are compared: the bodies are not typed yet, so a
	method of another type with that name counts too, which costs time and nothing else.

	`trait_implementations`: methods of trait implementations that count as well (`implementations_beyond_types`),
	wherever they are written: a package does not carry the second summary of its generic functions. A trait is
	implemented in nearly every program, and nearly no implementation does more than its parameter types say, so these
	are known only after a first analysis.
	"""
	interfaces = {schema.name for schema in type_table.interface_bases.values()}
	implementers: dict[str, set[str | None]] = {}
	for fn_id, sig in signatures_by_id.items():
		method = getattr(sig, "method_name", None)
		if method and getattr(sig, "impl_trait_name", None) in interfaces and not getattr(sig, "is_wrapper", False):
			implementers.setdefault(method, set()).add(_package_of_module(type_table, fn_id.module))
	trait_methods = {getattr(signatures_by_id[fn_id], "method_name") for fn_id in trait_implementations}
	if not implementers and not trait_methods:
		return []
	affected: set[str | None] = set()
	for fn_id, body in [*generic_bodies.items(), *other_bodies.items()]:
		package = _package_of_module(type_table, fn_id.module)
		if package not in affected and any(name in trait_methods or implementers.get(name, set()) - {package} for name in _called_method_names(body)):
			affected.add(package)
	if not affected:
		return []
	in_toolchain = any(package in TOOLCHAIN_PACKAGES for package in affected)
	return [fn_id for fn_id in generic_bodies if in_toolchain or _package_of_module(type_table, fn_id.module) not in TOOLCHAIN_PACKAGES]


def _atom_obj_problem(obj: object) -> str | None:
	if not isinstance(obj, list) or len(obj) != 2 or not isinstance(obj[0], str):
		return "an atom that is not a [kind, value] pair"
	if obj[0] not in _SUMMARY_KINDS:
		return f"an atom of kind '{obj[0]}', which this compiler does not know"
	if obj[0] == "FN":
		return None if function_id_from_obj(obj[1]) is not None else "an `FN` atom without a function id"
	return None if isinstance(obj[1], int) and not isinstance(obj[1], bool) else f"a '{obj[0]}' atom whose value is not an integer"


def origin_summaries_problem(entries: object) -> str | None:
	"""What is wrong with the `origin_summaries` list of a package module payload; None when it can be read.

	The list is required, and every entry must be one this compiler wrote or could have written. A consumer refuses
	the package otherwise: judging the calls into it by their parameter types instead would be a second, silent way to
	read the format, and it would hide a summary that an older compiler cannot express.
	"""
	if not isinstance(entries, list):
		return "has no `origin_summaries` list"
	for entry in entries:
		fn_id = function_id_from_obj(entry.get("fn_id")) if isinstance(entry, dict) else None
		if fn_id is None:
			return "has an origin summary without a function id"
		where = f"has an origin summary of '{fn_id.name}' with"
		ret_obj, stores_obj, retained_obj = entry.get("ret"), entry.get("stores"), entry.get("retained")
		if not isinstance(ret_obj, list) or not isinstance(stores_obj, list) or not isinstance(retained_obj, list):
			return f"{where} a missing `ret`, `stores` or `retained` list"
		for edge in stores_obj:
			if not isinstance(edge, list) or len(edge) != 2:
				return f"{where} a store that is not a [target, source] pair"
		for atom_obj in list(ret_obj) + [a for edge in stores_obj for a in edge]:
			problem = _atom_obj_problem(atom_obj)
			if problem is not None:
				return f"{where} {problem}"
		if any(not isinstance(i, int) or isinstance(i, bool) or i < 0 for i in retained_obj):
			return f"{where} a retained parameter that is not an index"
	return None


def analyze_ref_origins(
	typed_fns: Mapping[FunctionId, object],
	signatures_by_id: Mapping[FunctionId, object] | None,
	*,
	type_table: TypeTable,
	function_keys_by_fn_id: Mapping[FunctionId, object] | None = None,
	lenient: bool = False,
	external_summaries: Mapping[FunctionId, object] | None = None,
	package_functions: Iterable[FunctionId] = (),
	checked_again: Mapping[FunctionId, object | None] | None = None,
	lambda_specs: Iterable[object] = (),
	checked_again_for_trait: bool = False,
	summaries_out: dict[FunctionId, dict] | None = None,
	beyond_types_out: set[FunctionId] | None = None,
	borrow_facts_out: BorrowFacts | None = None,
) -> list[Diagnostic]:
	"""Run the origin analysis over all typed function bodies, lambda bodies included, and return the violations.

	`lenient`: the program already has type errors; see `RefOriginAnalysis`. `external_summaries`: what the loaded
	packages say about their functions, for those whose body is not in `typed_fns`. `package_functions`: the generic
	functions of the loaded packages; a call of one that has no summary is an error. `checked_again`: the typed bodies of
	those that had to be type-checked here (`package_functions_to_check_again`), None for one that could not be;
	`checked_again_for_trait`: because of a trait implementation, which only the wording of the errors depends on.
	`lambda_specs`: the lambdas that the type checker made functions of their own (`TypeChecker.lambda_fn_specs`), those of
	the `checked_again` bodies included; their bodies are not in `typed_fns`.
	`summaries_out` receives the summaries of the functions analysed here, in the form a package carries them.
	`beyond_types_out` receives the methods of trait implementations that do more than their parameter types say.
	`borrow_facts_out` receives what the borrow checker needs to know."""
	analysis = RefOriginAnalysis(type_table=type_table, signatures_by_id=signatures_by_id, function_keys_by_fn_id=function_keys_by_fn_id, lenient=lenient, external_summaries=external_summaries, package_functions=package_functions, checked_again=checked_again, lambda_specs=lambda_specs, checked_again_for_trait=checked_again_for_trait)
	diagnostics = analysis.analyze_program(typed_fns)
	if summaries_out is not None:
		summaries_out.update(analysis.export_summaries())
	if beyond_types_out is not None:
		beyond_types_out.update(analysis.implementations_beyond_types(involved=True))
	if borrow_facts_out is not None:
		borrow_facts_out.call_sources = analysis.call_sources
		borrow_facts_out.destructor_reads = analysis.destructor_reads
		borrow_facts_out.note_body = analysis.note_body
	return diagnostics


__all__ = ["TOOLCHAIN_PACKAGES", "BorrowFacts", "CallSource", "OriginSummary", "RefOriginAnalysis", "analyze_ref_origins", "package_functions_to_check_again"]
