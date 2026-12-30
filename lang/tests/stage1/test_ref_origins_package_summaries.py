# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The form in which a package carries the origin summaries of its functions (`origin_summaries` in a module payload).

A consumer of a package has no type-checked body for a generic function of the package: the origin analysis
(`lang/driftc/stage1/ref_origins.py`) reads what a call of it does to references from the package. These tests pin the
form: a summary written by one analysis is read back unchanged by another, and an entry that is not well formed is an
error: there is no fallback that judges the call by its parameter types.
"""
from __future__ import annotations

import json

import pytest

from lang.driftc.core.function_id import FunctionId
from lang.driftc.core.types_core import TypeTable
from lang.driftc.stage1.ref_origins import OriginSummary, RefOriginAnalysis

_OWNER = FunctionId(module="pkg.mod", name="Box<T>::each", ordinal=0)
_STASH = FunctionId(module="pkg.mod", name="stash", ordinal=0)
_OTHER = FunctionId(module="pkg.mod", name="other", ordinal=1)


def _exported(summary: OriginSummary, analysis: RefOriginAnalysis) -> object:
	analysis.summaries[_OWNER] = summary
	analysis._analysed = [_OWNER]
	return json.loads(json.dumps(analysis.export_summaries()[_OWNER]))


def test_summary_is_read_back_as_it_was_written() -> None:
	writer = RefOriginAnalysis(type_table=TypeTable())
	writer.fn_atom(_OTHER)
	stash_in_writer = writer.fn_atom(_STASH)
	summary = OriginSummary(
		ret=frozenset({("A", 0), ("B", 1), ("HA", 0), ("VA", 0), ("KR", 2), ("UKF", 0), ("LOC", 0), ("RAW", 0), stash_in_writer}),
		stores=frozenset({(("A", 0), ("B", 1)), (("A", 0), stash_in_writer), (("K", 2 * 256 + 255), ("LOC", 0)), (("KM", 2 * 256), ("A", 0)), (("B", 0), ("KR", 2))}),
		retained=frozenset({1}),
	)
	obj = _exported(summary, writer)

	reader = RefOriginAnalysis(type_table=TypeTable(), external_summaries={_OWNER: obj})
	got = reader.summaries[_OWNER]
	# A named function used as a value is numbered per analysis: the package names it, the reader numbers it again.
	stash_in_reader = reader.fn_atom(_STASH)
	assert stash_in_reader != stash_in_writer

	def renumbered(atom: tuple) -> tuple:
		return stash_in_reader if atom == stash_in_writer else atom

	assert got.ret == frozenset(renumbered(a) for a in summary.ret)
	assert got.stores == frozenset((renumbered(t), renumbered(s)) for t, s in summary.stores)
	assert got.retained == summary.retained


def test_written_form_does_not_depend_on_set_order() -> None:
	first = RefOriginAnalysis(type_table=TypeTable())
	second = RefOriginAnalysis(type_table=TypeTable())
	atoms = [("B", 3), ("A", 0), ("KR", 1), ("A", 2), ("LOC", 0)]
	stores = [(("A", 0), ("B", 3)), (("K", 511), ("A", 2)), (("A", 2), ("A", 0))]
	a = _exported(OriginSummary(ret=frozenset(atoms), stores=frozenset(stores), retained=frozenset({2, 0})), first)
	b = _exported(OriginSummary(ret=frozenset(reversed(atoms)), stores=frozenset(reversed(stores)), retained=frozenset({0, 2})), second)
	assert json.dumps(a) == json.dumps(b)


@pytest.mark.parametrize("obj", [
	None,
	[],
	{},
	{"ret": [], "stores": []},
	{"ret": {}, "stores": [], "retained": []},
	{"ret": [["XX", 0]], "stores": [], "retained": []},
	{"ret": [["L", 4]], "stores": [], "retained": []},
	{"ret": [["A", "0"]], "stores": [], "retained": []},
	{"ret": [["A", True]], "stores": [], "retained": []},
	{"ret": [["A", 0, 1]], "stores": [], "retained": []},
	{"ret": [["FN", {"module": "pkg.mod"}]], "stores": [], "retained": []},
	{"ret": [], "stores": [[["A", 0]]], "retained": []},
	{"ret": [], "stores": [[["A", 0], ["CV", 1]]], "retained": []},
	{"ret": [], "stores": [], "retained": [-1]},
	{"ret": [], "stores": [], "retained": ["0"]},
])
def test_entry_that_is_not_well_formed_is_an_error(obj: object) -> None:
	"""The driver refuses the package before the analysis sees such an entry (`origin_summaries_problem`); an analysis
	that is handed one all the same does not go on without it."""
	with pytest.raises(ValueError, match="origin summary of package function 'Box<T>::each' is not well formed"):
		RefOriginAnalysis(type_table=TypeTable(), external_summaries={_OWNER: obj})


def test_instance_of_a_package_function_stands_for_its_template() -> None:
	obj = {"ret": [["A", 0]], "stores": [], "retained": []}
	reader = RefOriginAnalysis(type_table=TypeTable(), external_summaries={_OWNER: obj})
	instance = FunctionId(module=_OWNER.module, name=_OWNER.name + "__inst__0123456789abcdef", ordinal=0)
	assert reader.resolve(instance, None) == _OWNER
	assert reader.summaries[_OWNER].ret == frozenset({("A", 0)})


def test_what_a_generic_function_keeps_for_some_type_arguments_is_read_back() -> None:
	"""A reference to a local of a generic function that exists only if a type argument holds a reference: stored through
	a parameter or handed to a callable parameter (`CLOC`), or kept in a longer-lived place of the function (`CX`)."""
	writer = RefOriginAnalysis(type_table=TypeTable())
	summary = OriginSummary(
		ret=frozenset({("A", 0)}),
		stores=frozenset({(("A", 0), ("CLOC", 0)), (("CX", 0), ("LOC", 0)), (("K", 1 * 256), ("CLOC", 0))}),
		retained=frozenset(),
	)
	obj = _exported(summary, writer)

	reader = RefOriginAnalysis(type_table=TypeTable(), external_summaries={_OWNER: obj})
	got = reader.summaries[_OWNER]
	assert got.ret == summary.ret
	assert got.stores == summary.stores
	assert got.retained == summary.retained


def _entry(**changes: object) -> dict:
	entry: dict = {"fn_id": {"module": "pkg.mod", "name": "stash", "ordinal": 0}, "ret": [["A", 0]], "stores": [[["A", 0], ["B", 1]]], "retained": [1]}
	entry.update(changes)
	return entry


def test_list_a_compiler_wrote_has_no_problem() -> None:
	from lang.driftc.stage1.ref_origins import origin_summaries_problem
	writer = RefOriginAnalysis(type_table=TypeTable())
	summary = OriginSummary(ret=frozenset({("A", 0), ("LOC", 0), writer.fn_atom(_STASH)}), stores=frozenset({(("A", 0), ("CLOC", 0)), (("CX", 0), ("LOC", 0)), (("KX", 1), ("LOC", 0))}), retained=frozenset({0}))
	from lang.driftc.core.function_id import function_id_to_obj
	assert origin_summaries_problem([{"fn_id": function_id_to_obj(_OWNER), **_exported(summary, writer)}]) is None
	assert origin_summaries_problem([]) is None
	assert origin_summaries_problem([_entry()]) is None


@pytest.mark.parametrize("entries, problem", [
	(None, "has no `origin_summaries` list"),
	({}, "has no `origin_summaries` list"),
	(["x"], "without a function id"),
	([_entry(fn_id=None)], "without a function id"),
	([_entry(ret=[["ZZ", 0]])], "an atom of kind 'ZZ', which this compiler does not know"),
	([_entry(stores=[[["A", 0], ["ZZ", 0]]])], "an atom of kind 'ZZ', which this compiler does not know"),
	([_entry(ret=[["A", "0"]])], "whose value is not an integer"),
	([_entry(ret=[["A", True]])], "whose value is not an integer"),
	([_entry(ret=[["FN", None]])], "an `FN` atom without a function id"),
	([_entry(ret=["A"])], "not a [kind, value] pair"),
	([_entry(stores=[[["A", 0]]])], "not a [target, source] pair"),
	([_entry(stores=None)], "a missing `ret`, `stores` or `retained` list"),
	([_entry(retained=[-1])], "a retained parameter that is not an index"),
])
def test_list_that_cannot_be_read_in_full_has_a_named_problem(entries: object, problem: str) -> None:
	"""What the loader refuses a package for: no list, or an entry or an atom this compiler does not know."""
	from lang.driftc.stage1.ref_origins import origin_summaries_problem
	got = origin_summaries_problem(entries)
	assert got is not None and problem in got, got
