# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The later use of a reference that a note names, and the bounds of the borrow checker's fixed points."""

from __future__ import annotations

import random
import signal

import pytest

from lang.driftc import borrow_checker_pass as pass_module
from lang.driftc import stage1 as H
from lang.driftc.borrow_checker import PlaceBase, PlaceKind
from lang.driftc.borrow_checker_pass import BasicBlock, BorrowChecker, Terminator, _Flow, _NotConverged
from lang.driftc.core.span import Span
from lang.driftc.core.types_core import TypeTable

R = 2  # The binding id of the reference.


@pytest.fixture(autouse=True)
def _hard_timeout():
	"""A test that loops forever fails."""
	def _expired(signum, frame):
		raise TimeoutError("borrow checker test exceeded its time budget")
	previous = signal.signal(signal.SIGALRM, _expired)
	signal.alarm(60)
	yield
	signal.alarm(0)
	signal.signal(signal.SIGALRM, previous)


def _checker(**kwargs) -> BorrowChecker:
	table = TypeTable()
	types = {1: table.ensure_int(), R: table.ensure_ref(table.ensure_int())}
	fn_types = {PlaceBase(PlaceKind.LOCAL, 1, "x"): types[1], PlaceBase(PlaceKind.LOCAL, R, "r"): types[R]}
	return BorrowChecker(type_table=table, fn_types=fn_types, binding_types=types, **kwargs)


def _line(n: int) -> Span:
	return Span(line=n, column=1)


def _use(line: int) -> H.HExprStmt:
	return H.HExprStmt(expr=H.HVar("r", binding_id=R, loc=_line(line)))


def _rebind() -> H.HAssign:
	return H.HAssign(target=H.HVar("r", binding_id=R), value=H.HBorrow(subject=H.HVar("x", binding_id=1), is_mut=False))


def _other() -> H.HExprStmt:
	return H.HExprStmt(expr=H.HLiteralInt(0))


def _leave() -> H.HExprStmt:
	"""A statement with a `break` in an arm."""
	return H.HExprStmt(expr=H.HMatchExpr(scrutinee=H.HLiteralInt(0), arms=[H.HMatchArm(ctor=None, binders=[], block=H.HBlock(statements=[H.HBreak()]), result=None)]))


def _found(edges: dict[int, list[int]], stmts: dict[int, list[H.HStmt]], start: int, step: int | None = None, *, handlers: dict[int, tuple[int, ...]] = {}, breaks: dict[int, int] = {}, exits: dict[int, Span | None] = {}) -> int | None:
	"""The line of the use found from the start of block `start`, or from within its statement `step`."""
	blocks = {b: BasicBlock(id=b, statements=stmts.get(b, []), terminator=Terminator(kind="jump", targets=list(targets)), handlers=handlers.get(b, ()), break_target=breaks.get(b)) for b, targets in edges.items()}
	span = _checker()._find_use(_Flow(blocks, {b: lambda rid, use=use: use for b, use in exits.items()}), start, step, R)
	return span.line if span is not None else None


def test_own_use_first_then_the_first_successor_that_has_one():
	edges = {1: [2, 3], 2: [4], 3: [], 4: []}
	assert _found(edges, {3: [_use(3)]}, 1) == 3
	assert _found(edges, {3: [_use(3)], 4: [_use(4)]}, 1) == 4
	assert _found(edges, {1: [_use(1)], 4: [_use(4)]}, 1) == 1
	assert _found(edges, {}, 1) is None


def test_only_what_follows_the_statement_counts():
	stmts = {1: [_use(10), _use(11), _other()], 2: [_use(20)]}
	assert [_found({1: [2], 2: []}, stmts, 1, step) for step in (None, 0, 1, 2, 3)] == [10, 11, 20, 20, 20]
	# Around a loop, an earlier statement follows too.
	assert _found({1: [1]}, {1: [_use(10), _other()]}, 1, 1) == 10


def test_a_use_after_the_flow_counts():
	assert _found({0: [], 1: [2], 2: [0]}, {}, 1, exits={0: _line(9)}) == 9
	# An exit without a use does not end the search.
	assert _found({0: [], 1: [0, 2], 2: []}, {2: [_use(2)]}, 1, exits={0: None}) == 2


def test_a_cycle_of_first_successors_ends_with_a_use_on_an_exit():
	edges = {1: [2], 2: [3, 4], 3: [1, 5], 4: [], 5: []}
	stmts = {4: [_use(4)], 5: [_use(5)]}
	assert all(_found(edges, stmts, b) in (4, 5) for b in (1, 2, 3))


def test_a_rebind_ends_the_search_of_the_old_value_and_starts_that_of_the_new_one():
	stmts = {1: [_other(), _rebind(), _other()], 2: [_use(2)], 3: [_use(3)]}
	edges = {1: [2], 2: [], 3: []}
	assert [_found(edges, stmts, 1, step) for step in (None, 0, 1, 2)] == [None, None, None, 2]
	assert [_found(edges, stmts, 1, step, handlers={1: (3,)}) for step in (None, 0, 1, 2)] == [3, 3, 3, 2]
	# With `break` in the first statement, the old value can leave the loop.  Later statements cannot do so any more.
	stmts[1][0] = _leave()
	assert [_found(edges, stmts, 1, step, breaks={1: 3}) for step in (None, 0, 1, 2)] == [3, 3, None, 2]


def test_every_use_found_in_a_random_graph_is_one_of_the_value_at_that_point():
	rng = random.Random(41)
	for _ in range(600):
		n = rng.randint(1, 10)
		edges = {b: [rng.randrange(n) for _ in range(rng.randint(0, 3))] for b in range(n)}
		kinds = {b: rng.choices("urooo", k=rng.randint(0, 4)) for b in range(n)}
		stmts = {b: [_use(100 * b + i + 1) if k == "u" else _rebind() if k == "r" else _other() for i, k in enumerate(ks)] for b, ks in kinds.items()}
		for start in range(n):
			for step in (None, *range(len(kinds[start]) + 1)):
				# Every use that a walk over single statements reaches with the same value.
				uses, seen, pending = set(), set(), [(start, 0 if step is None else step)]
				own = step
				while pending:
					at, i = pending.pop()
					if (at, i) in seen:
						continue
					if own is None:
						seen.add((at, i))
					if i == len(kinds[at]):
						pending.extend((target, 0) for target in edges[at])
					elif kinds[at][i] == "u" and own is None:
						uses.add(100 * at + i + 1)
						pending.append((at, i + 1))
					elif kinds[at][i] != "r":
						pending.append((at, i + 1))
					own = None
				found = _found(edges, stmts, start, step)
				assert found in uses if uses else found is None, (edges, kinds, start, step, uses, found)


def _var(name: str, bid: int) -> H.HVar:
	return H.HVar(name, binding_id=bid)


def _guarded_loop(guards: int) -> H.HBlock:
	"""`val r = &x; loop { x = 2; if true { } else { return r; } .. }` with a statement after each guard."""
	body: list[H.HStmt] = [H.HAssign(target=_var("x", 1), value=H.HLiteralInt(2))]
	for _ in range(guards):
		body.append(H.HIf(cond=H.HLiteralBool(True), then_block=H.HBlock(statements=[H.HExprStmt(expr=H.HLiteralInt(1))]), else_block=H.HBlock(statements=[H.HReturn(value=_var("r", R))])))
		body.append(H.HExprStmt(expr=H.HLiteralInt(2)))
	return H.HBlock(statements=[
		H.HLet(name="x", value=H.HLiteralInt(1), declared_type_expr=None, binding_id=1),
		H.HLet(name="r", value=H.HBorrow(subject=_var("x", 1), is_mut=False), declared_type_expr=None, binding_id=R),
		H.HLoop(body=H.HBlock(statements=body)),
	])


@pytest.mark.parametrize("guards", [2, 3, 80])
def test_a_loop_of_guards_is_checked(guards):
	checker = _checker(base_lookup=lambda hv: PlaceBase(PlaceKind.LOCAL, hv.binding_id, hv.name))
	messages = [d.message for d in checker.check_block(_guarded_loop(guards))]
	assert messages == ["cannot write to 'x' while it is borrowed", "borrow created here", "borrow considered live here because of use at (on some path)"]


@pytest.mark.parametrize("analysis", ["reference liveness", "use of a reference", "index inequality facts"])
def test_a_loop_beyond_its_bound_names_the_analysis_and_the_function(monkeypatch, analysis):
	bounded = BorrowChecker._bounded
	monkeypatch.setattr(BorrowChecker, "_bounded", staticmethod(lambda name, limit: bounded(name, -10**9 if name == analysis else limit)))
	_assert_internal_error(analysis)


def test_state_flow_beyond_its_bound_names_the_analysis_and_the_function(monkeypatch):
	bounded = BorrowChecker._bounded
	monkeypatch.setattr(BorrowChecker, "_bounded", staticmethod(lambda name, limit: bounded(name, limit + 10**9)))
	monkeypatch.setattr(pass_module, "_FIXED_POINT_SLACK", -10**6)
	_assert_internal_error("move and loan states")


def _assert_internal_error(analysis: str) -> None:
	checker = _checker(base_lookup=lambda hv: PlaceBase(PlaceKind.LOCAL, hv.binding_id, hv.name), fn_name="m::scan")
	diags = checker.check_block(_guarded_loop(2))
	assert [(d.severity, d.phase) for d in diags] == [("error", "borrowcheck")]
	assert diags[0].message.startswith(f"internal compiler error: the borrow checker's analysis '{analysis}' did not converge in function 'm::scan'")


def test_the_bound_allows_its_rounds_and_then_raises():
	rounds = BorrowChecker._bounded("some analysis", 3)
	for _ in range(3 + pass_module._FIXED_POINT_SLACK):
		next(rounds)
	with pytest.raises(_NotConverged, match="some analysis"):
		next(rounds)
