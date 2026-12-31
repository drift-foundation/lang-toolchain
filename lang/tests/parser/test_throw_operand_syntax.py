# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The operand forms of `throw`: a constructor, `move NAME`, or a name (grammar §3, `ThrowOperand`).

`error` is a keyword that a binding may have as its name, so it is an operand in both named forms.
"""
from __future__ import annotations

import pytest
from lark.exceptions import UnexpectedInput

from lang.driftc.parser import ast
from lang.driftc.parser import parser as p


def _operand(text: str) -> ast.Expr:
	prog = p.parse_program(f"module main;\nfn f() -> Int {{\n\t{text}\n}}\n")
	stmt = prog.functions[0].body.statements[0]
	assert isinstance(stmt, ast.RaiseStmt)
	return stmt.value


@pytest.mark.parametrize("name", ["e", "error"])
def test_moved_name(name: str) -> None:
	value = _operand(f"throw move {name};")
	assert isinstance(value, ast.Move) and isinstance(value.value, ast.Name)
	assert value.value.ident == name
	assert (value.loc.line, value.loc.column) == (3, 8)
	assert (value.value.loc.line, value.value.loc.column) == (3, 13)


@pytest.mark.parametrize("name", ["e", "error"])
def test_bare_name(name: str) -> None:
	value = _operand(f"throw {name};")
	assert isinstance(value, ast.Name) and value.ident == name
	assert (value.loc.line, value.loc.column) == (3, 8)


def test_dotted_path_reaches_the_checker_as_a_projection() -> None:
	value = _operand("throw h.cached;")
	assert isinstance(value, ast.Attr) and value.attr == "cached"


@pytest.mark.parametrize("ctor", ["E()", "E(1)", "E(code = 1)", "mod.E()", "a.b.E(1)", "a.b:E(code = 1)", "move.E()"])
def test_constructor(ctor: str) -> None:
	value = _operand(f"throw {ctor};")
	assert isinstance(value, ast.ExceptionCtor)
	assert value.name == ctor.split("(")[0]


@pytest.mark.parametrize("operand", ["move h.cached", "move E()", "move move e", "copy e", "(e)", "&e", "*e", "xs[0]", "1", "error.x", ""])
def test_no_other_operand(operand: str) -> None:
	with pytest.raises((ValueError, UnexpectedInput)):
		_operand(f"throw {operand};")
