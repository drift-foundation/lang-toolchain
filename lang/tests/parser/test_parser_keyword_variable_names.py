# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
`move`, `copy` and `share` cannot name a variable (spec §9.1).

In an expression the three are prefix operators, so a variable declared with
such a name could not be read: `share.len` parsed as `share` applied to the
leading-dot expression `.len` and crashed the compiler.  The declaration is
rejected, at the name, in every binding position.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from lark.exceptions import UnexpectedInput

from lang.driftc.parser import parse_drift_to_hir
from lang.driftc.parser.parser import parse_program

KEYWORDS = ["move", "copy", "share"]


def _in_fn(body: str) -> str:
	return f"module m;\nfn g() -> Int {{\n\t{body}\n\treturn 0;\n}}\n"


# `@` marks the declared name.
BINDING_POSITIONS = {
	"fn_param": "module m;\nfn f(@: Int) -> Int { return 0; }\n",
	"fn_param_second": "module m;\nfn f(a: Int, @: Int) -> Int { return 0; }\n",
	"fn_param_var": "module m;\nfn f(var @: Int) -> Int { return 0; }\n",
	"method_param": "module m;\nstruct S { n: Int }\nimplement S { fn f(self: &S, @: Int) -> Int { return 0; } }\n",
	"trait_method_param": "module m;\ntrait T { fn f(self: &Self, @: Int) -> Int; }\n",
	"interface_method_param": "module m;\ninterface I { fn f(self: &Self, @: Int) -> Int; }\n",
	"extern_fn_param": "module m;\nextern \"C\" fn f(@: Int) nothrow -> Int;\n",
	"extern_block_param": "module m;\nextern \"C\" { fn f(@: Int) nothrow -> Int; }\n",
	"module_const": "module m;\nconst @: Int = 1;\n",
	"local_const": _in_fn("const @: Int = 1;"),
	"val": _in_fn("val @ = 1;"),
	"val_typed": _in_fn("val @: Int = 1;"),
	"var": _in_fn("var @ = 1;"),
	"val_capture_marker": _in_fn("val ^@ = 1;"),
	"for_in": _in_fn("for @ in xs { }"),
	"for_in_var": _in_fn("for var @ in xs { }"),
	"for_in_typed": _in_fn("for Int @ in xs { }"),
	"for_colon": _in_fn("for @ : xs { }"),
	"for_count": _in_fn("for @ = 0; i < 3; i = i + 1 { }"),
	"for_count_typed": _in_fn("for Int @ = 0; i < 3; i = i + 1 { }"),
	"for_c": _in_fn("for (var @ = 0; i < 3; i = i + 1) { }"),
	"lambda_param": _in_fn("val f = |@: Int| => 1;"),
	"lambda_param_untyped": _in_fn("val f = |a, @| => 1;"),
	"lambda_param_var": _in_fn("val f = |var @: Int| => 1;"),
	"match_stmt": _in_fn("match o { Some(@) => { }, default => { } }"),
	"match_expr": _in_fn("val x = match o { Some(a, @) => { 1 }, default => { 0 } };"),
	"match_var": _in_fn("match o { Some(var @) => { }, default => { } }"),
	"match_named": _in_fn("match o { Some(value = @) => { }, default => { } }"),
	"match_qualified": _in_fn("match o { Optional::Some(@) => { }, default => { } }"),
	"match_qualified_named": _in_fn("match o { Optional::Some(value = @) => { }, default => { } }"),
	"catch_all": _in_fn("try { h(); } catch @ { }"),
	"catch_event": _in_fn("try { h(); } catch m:Boom(@) { }"),
	"catch_event_unqualified": _in_fn("try { h(); } catch Boom(@) { }"),
	"catch_expr": _in_fn("val x = try h() catch @ { 0 };"),
	"catch_expr_event": _in_fn("val x = try h() catch m:Boom(@) { 0 };"),
	"catch_expr_event_unqualified": _in_fn("val x = try h() catch Boom(@) { 0 };"),
}


def _diagnostics(tmp_path: Path, src: str) -> list:
	path = tmp_path / "main.drift"
	path.write_text(src)
	_module, _table, _excs, diagnostics = parse_drift_to_hir(path)
	return diagnostics


def _position(template: str) -> tuple[int, int]:
	before = template[:template.index("@")]
	return before.count("\n") + 1, len(before) - before.rfind("\n")


def _assert_rejected(tmp_path: Path, template: str, kw: str) -> None:
	diags = _diagnostics(tmp_path, template.replace("@", kw))
	assert [(d.code, d.message) for d in diags] == [
		("E_KEYWORD_AS_VARIABLE_NAME", f"`{kw}` is a keyword and cannot name a variable; choose another name")
	]
	assert (diags[0].span.line, diags[0].span.column) == _position(template)


@pytest.mark.parametrize("kw", KEYWORDS)
@pytest.mark.parametrize("position", BINDING_POSITIONS)
def test_keyword_rejected_in_binding_position(tmp_path: Path, position: str, kw: str) -> None:
	_assert_rejected(tmp_path, BINDING_POSITIONS[position], kw)


@pytest.mark.parametrize("position", BINDING_POSITIONS)
def test_ordinary_name_parses_in_binding_position(position: str) -> None:
	# Guards the table above: each template is valid apart from the name, and a
	# name that merely starts with a keyword is ordinary.
	parse_program(BINDING_POSITIONS[position].replace("@", "shared"))


@pytest.mark.parametrize("use", ["@", "@.len", "@.f()", "@[0]", "@.len + 1", "@.@()", "|| captures(copy @) => 1", "f\"{@.len}\""])
@pytest.mark.parametrize("kw", KEYWORDS)
def test_only_the_declaration_is_reported(tmp_path: Path, kw: str, use: str) -> None:
	# Some of these uses are syntax errors of their own; the declaration still wins.
	_assert_rejected(tmp_path, "module m;\nfn f(@: Array<Int>) -> Int {\n\treturn " + use + ";\n}\n", kw)


# The text of an f-string literal; the position reported is that of `@` in the file.
FSTRING_HOLES = {
	"at_start": "{(|@: Int| => 1)(2)}",
	"text_and_hole_before": "n = {n}, {{x}}: {(|@: Int| => 1)(2)}",
	"expression_before": "{n + (|a: Int, @: Int| => 1)(2, 3)}",
	"space_before": "{ \t (|@: Int| => 1)(2) }",
	"escape_in_text_before": "\\\"\\n{(|@: Int| => 1)(2)}",
	"escape_in_hole_before": "{/* \\\\ */ (|@: Int| => 1)(2)}",
	"newline_before": "a\n  {(|@: Int| => 1)(2)}",
	"with_spec": "x{(|@: Int| => 1)(2):03}",
}


@pytest.mark.parametrize("kw", KEYWORDS)
@pytest.mark.parametrize("hole", FSTRING_HOLES)
def test_lambda_param_inside_fstring_hole(tmp_path: Path, hole: str, kw: str) -> None:
	_assert_rejected(tmp_path, _in_fn(f"val s = f\"{FSTRING_HOLES[hole]}\";"), kw)


@pytest.mark.parametrize("use", ["@.len", "@.f()", "@.a[0].b", "f(@.x)", "f\"{@.len}\"", "f\"n: { @.len:03}\""])
@pytest.mark.parametrize("kw", KEYWORDS)
def test_undeclared_keyword_before_dot(tmp_path: Path, kw: str, use: str) -> None:
	# No variable is declared, so there is no declaration to reject.  Also what a
	# call through a module imported as `a.share` looks like.
	template = _in_fn("val n = " + use + ";")
	diags = _diagnostics(tmp_path, template.replace("@", kw))
	assert [d.code for d in diags] == ["E_KEYWORD_BEFORE_DOT"]
	assert f"`{kw}` is a keyword" in diags[0].message
	assert (diags[0].span.line, diags[0].span.column) == _position(template)


@pytest.mark.parametrize("kw", KEYWORDS)
def test_keyword_is_a_member_name_after_dot(kw: str) -> None:
	prog = parse_program(_in_fn(f"val a = x.{kw}(); val b = x.y.{kw}; val c = m.{kw}(x); val d = m.T::{kw}(x);"))
	assert len(prog.functions[0].body.statements) == 5


@pytest.mark.parametrize("kw", KEYWORDS)
def test_keyword_is_a_function_and_method_name(kw: str) -> None:
	parse_program(
		f"module m;\nfn {kw}(a: Int) -> Int {{ return a; }}\ntrait T {{ fn {kw}(self: &Self) -> Int; }}\n"
		f"interface I {{ fn {kw}(self: &Self) -> Int; }}\nstruct S {{ n: Int }}\n"
		f"implement T for S {{ fn {kw}(self: &S) -> Int {{ return self.n; }} }}\n"
	)


def test_operators_and_capture_items_still_parse() -> None:
	parse_program(_in_fn("val a = move x; val b = copy y; val c = share z; val f = || captures(move a, copy b, share c) => 1;"))


def test_error_keyword_binding_positions_unchanged() -> None:
	# `error` is accepted as a parameter name but not as a lambda parameter name.
	parse_program(BINDING_POSITIONS["fn_param"].replace("@", "error"))
	with pytest.raises(UnexpectedInput):
		parse_program(BINDING_POSITIONS["lambda_param"].replace("@", "error"))
