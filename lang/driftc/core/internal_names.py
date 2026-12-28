# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Names the compiler invents for locals, in a form no program can write.

The grammar's identifier rule (`NAME`, `lang/driftc/parser/grammar.lark`)
accepts only `[A-Za-z0-9_]`.  A name with a `.` in it can therefore never be
the name of a source binding, and LLVM accepts the dot in a local name.

A `__` prefix alone does not give that guarantee: the grammar accepts
`val __x = ...`, so an invented name that is a plain identifier can meet a
source binding of the same spelling, and the two then share one MIR slot.

Each invented name below is made here, and recognized here where a pass has
to recognize it, so no other module spells the form.
"""
from __future__ import annotations

_MATCH_BINDER_PREFIX = "__match_binder_."


def match_binder_name(counter: int, source_name: str) -> str:
	"""Function-unique internal name of a `match` arm binder.

	`counter` is unique within the function, `source_name` is kept for
	readable IR dumps and for diagnostics (`match_binder_source_name`).
	"""
	return f"{_MATCH_BINDER_PREFIX}{int(counter)}_{source_name}"


def is_match_binder_name(name: str) -> bool:
	"""True only for a name made by `match_binder_name`.

	A source binding called `__match_binder_e` or `__match_binder_1_e` is
	NOT one: it has no dot.
	"""
	return name.startswith(_MATCH_BINDER_PREFIX)


def match_binder_source_name(name: str) -> str | None:
	"""Source spelling of a `match_binder_name` result, else None."""
	if not name.startswith(_MATCH_BINDER_PREFIX):
		return None
	rest = name[len(_MATCH_BINDER_PREFIX):]
	i = 0
	while i < len(rest) and rest[i].isdigit():
		i += 1
	if i > 0 and i < len(rest) and rest[i] == "_":
		return rest[i + 1:]
	return None


def shadowing_local_name(source_name: str, binding_id: int) -> str:
	"""Slot name of a binding whose source name is already taken in the
	function by another binding (a shadowing local, a sibling catch binder,
	a binder with the name of a parameter)."""
	return f"{source_name}.b{int(binding_id)}"


def immediate_env_local_name(lambda_id: int) -> str:
	"""Caller-side slot that holds the env of an immediately called lambda."""
	return f"__imm_env_.{int(lambda_id)}"


def hidden_env_param_name(lambda_id: int) -> str:
	"""Hidden env parameter of a lambda's lowered function."""
	return f"__env_.{int(lambda_id)}"
