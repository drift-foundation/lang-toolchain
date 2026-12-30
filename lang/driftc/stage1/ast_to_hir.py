# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
# author: Sławomir Liszniański; created: 2025-12-04
"""
AST → HIR lowering (sugar removal entry point).

Pipeline placement:
  AST (lang/stage0/ast.py) → HIR (lang/stage1/hir_nodes.py) → MIR → SSA → LLVM/obj

This pass takes the parsed AST and produces the sugar-free HIR defined in
`lang/stage1/hir_nodes.py`. It currently lowers expressions/statements:
  - literals, vars, unary/binary ops, field/index
  - let/assign/if/while/for/return/break/continue/expr-stmt
  - plain/method calls, exception ctors, ternary, try/throw
Remaining sugar (raise/rethrow, TryCatchExpr) still fails loudly so it can be
filled in incrementally.

Entry points (stage API):
  - lower_expr: lower a single expression to HIR
  - lower_stmt: lower a single statement to HIR
  - lower_block: lower a list of statements into an HBlock
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace
from typing import Iterator, List, Optional

# Import stage0 AST via package API to keep stage layering explicit.
from lang.driftc.stage0 import ast
from . import hir_nodes as H
from .macro_expander import expand_macro_call
from lang.driftc.core.diagnostics import Diagnostic
from lang.driftc.core.span import Span
from lang.driftc.core.internal_names import match_binder_name


@dataclass
class _ReceiverUse:
	"""The receiver that leading-dot expressions in an argument list or index stand for."""
	used: bool = False

	def __deepcopy__(self, memo: dict) -> "_ReceiverUse":
		return self


@dataclass
class _ReceiverHole(H.HExpr):
	"""
	The receiver in a leading-dot expression, until the arguments are lowered.

	`AstToHIR._fill_holes` replaces it. It exists so that the receiver is not lowered, or renamed for a match arm, among
	names that belong to the argument (`xs.push(match o { Some(xs) => { .len }, .. })`).
	"""
	use: _ReceiverUse
	loc: Span


class AstToHIR:
	"""
	AST → HIR lowering (sugar removal happens here).

	Entry points (stage API):
	  - lower_expr: lower a single expression to HIR
	  - lower_stmt: lower a single statement to HIR
	  - lower_block: lower a list of statements into an HBlock
	Helper visitors are prefixed with an underscore; anything without a leading
	underscore is intended for callers of this stage.
	"""

	def __init__(self):
		# Simple counter for internal temporaries (e.g., for-loop bindings).
		self._temp_counter = 0
		# Binding id allocator and scope stack for locals/params.
		self._next_binding_id = 1
		self._scope_stack: list[dict[str, H.BindingId]] = [dict()]
		# Current module name for building canonical FQNs; set by parser adapter.
		self._module_name: str | None = None
		# Import aliases for resolving exception/catch event FQNs.
		self._module_aliases: dict[str, str] = {}
		# Optional method-body context used for implicit `self` member lookup.
		#
		# The parser adapter sets this when lowering methods declared inside an
		# `implement Type { ... }` block. Free functions leave it disabled.
		#
		# This is a *pure front-end name resolution convenience* (specified in the
		# language spec): unknown identifiers inside a method body may resolve to
		# fields/methods on `self`.
		self._implicit_self_stack: list[dict[str, object]] = []
		# Counter for generating unique, compiler-internal binder names in pattern
		# matches (e.g., `match x { Some(v) => { ... } }`).
		#
		# HIR is a flat namespace (no lexical scopes for locals), while match-arm
		# binders are block-scoped by language semantics. To preserve those
		# semantics in later pipeline stages (SSA/codegen), we alpha-rename match
		# binders to unique internal names during lowering.
		self._match_binder_counter = 0
		# Errors found while lowering; the caller reports them.
		self.diagnostics: list[Diagnostic] = []
		# The receivers a leading-dot expression can refer to, innermost last.  None: not here (`xs[.len - 1]`).
		self._receiver_uses: list[_ReceiverUse | None] = []
		# Temporaries of the expression being lowered, which `lower_expr` puts in front of it.
		self._receiver_temps: list[H.HStmt] = []

	def _push_implicit_self(
		self,
		*,
		self_name: str,
		self_mode: str,
		field_names: set[str],
		method_names: set[str],
		module_function_names: set[str],
	) -> None:
		"""
		Enable implicit `self` member lookup while lowering a method body.

		`self_mode` is the receiver mode spelled in the method signature:
		  - "value"   for `self: T`
		  - "ref"     for `self: &T`
		  - "ref_mut" for `self: &mut T`

		We keep this context in a stack so nested lowering helpers (blocks/arms)
		can consult it without threading parameters everywhere.
		"""
		self._implicit_self_stack.append(
			{
				"self_name": str(self_name),
				"self_mode": self_mode,
				"fields": set(field_names),
				"methods": set(method_names),
				"module_funcs": set(module_function_names),
			}
		)

	def _pop_implicit_self(self) -> None:
		"""Disable implicit `self` member lookup (end of method body lowering)."""
		self._implicit_self_stack.pop()

	def _implicit_self_ctx(self) -> dict[str, object] | None:
		return self._implicit_self_stack[-1] if self._implicit_self_stack else None

	def _fresh_temp(self, prefix: str = "__tmp") -> str:
		"""Allocate a unique temporary name with a given prefix."""
		self._temp_counter += 1
		return f"{prefix}{self._temp_counter}"

	def _push_scope(self) -> None:
		self._scope_stack.append(dict())

	def _pop_scope(self) -> None:
		self._scope_stack.pop()

	def _alloc_binding(self, name: str) -> H.BindingId:
		bid = self._next_binding_id
		self._next_binding_id += 1
		self._scope_stack[-1][name] = bid
		return bid

	def _lookup_binding(self, name: str) -> H.BindingId | None:
		for scope in reversed(self._scope_stack):
			if name in scope:
				return scope[name]
		return None

	@contextmanager
	def _catch_binder_scope(self, binder: str | None) -> Iterator[H.BindingId | None]:
		"""
		The scope of a `catch` arm: its binder, around the handler block.

		The binder gets its id before the handler is lowered, as a `match` binder does, so that a use of it in a nested lambda
		names the binder and is captured, and never an outer variable of the same name.
		"""
		self._push_scope()
		try:
			yield self._alloc_binding(binder) if binder is not None else None
		finally:
			self._pop_scope()

	def lower_expr(self, expr: ast.Expr) -> H.HExpr:
		"""
		Dispatch an AST expression to a per-type visitor.

		Fail-loud behavior is intentional: new AST node types should add
		a visitor rather than being silently ignored.

		Public stage API: callers should use lower_expr/stmt/block; helper
		visitors are private (_visit_*).
		"""
		outer_temps, self._receiver_temps = self._receiver_temps, []
		value = self._lower_head(expr)
		temps, self._receiver_temps = self._receiver_temps, outer_temps
		if temps:
			value = H.HUnsafeExpr(body=H.HBlock(statements=temps), result=value, loc=self._as_span(getattr(expr, "loc", None)), is_unsafe=False)
		return value

	def _lower_head(self, expr: ast.Expr) -> H.HExpr:
		"""
		Lower the operand that its parent evaluates first: a receiver, the subject of a projection or of `&` / `move`.

		Temporaries it needs are left in `_receiver_temps` for the parent, so that a place stays a place.
		"""
		method = getattr(self, f"_visit_expr_{type(expr).__name__}", None)
		if method is None:
			raise NotImplementedError(f"No HIR lowering for expr type {type(expr).__name__}")
		return method(expr)

	def lower_stmt(self, stmt: ast.Stmt) -> H.HStmt:
		"""
		Dispatch an AST statement to a per-type visitor.

		Fail-loud behavior is intentional: new AST node types should add
		a visitor rather than being silently ignored.

		Public stage API: callers should use lower_expr/stmt/block; helper
		visitors are private (_visit_*).
		"""
		method = getattr(self, f"_visit_stmt_{type(stmt).__name__}", None)
		if method is None:
			raise NotImplementedError(f"No HIR lowering for stmt type {type(stmt).__name__}")
		return method(stmt)

	def lower_block(self, stmts: List[ast.Stmt]) -> H.HBlock:
		"""Lower a list of AST statements into an HIR block with scoped bindings."""
		self._push_scope()
		try:
			return H.HBlock(statements=[self.lower_stmt(s) for s in stmts])
		finally:
			self._pop_scope()

	def _lower_value_block(self, stmts: List[ast.Stmt], result: Optional[ast.Expr]) -> tuple[H.HBlock, Optional[H.HExpr]]:
		"""
		Lower a block and the expression that gives its value, `{ stmts; result }`.

		The result is part of the block: it is lowered after the statements and in their scope, so a name in it is the
		block's own local first, before one of the surrounding scope.
		"""
		self._push_scope()
		try:
			block = H.HBlock(statements=[self.lower_stmt(s) for s in stmts])
			return block, self.lower_expr(result) if result is not None else None
		finally:
			self._pop_scope()

	def lower_function_block(self, stmts: List[ast.Stmt], *, param_names: List[str]) -> H.HBlock:
		"""
		Lower a function body block, seeding parameter bindings into scope.

		The HIR `HVar(binding_id=...)` mechanism is used for locals *and* params so
		that later phases (place canonicalization, borrow checking, MIR lowering)
		can reason about addressable storage uniformly.

		This is intentionally a separate entry point from `lower_block`: stage1
		unit tests can keep calling `lower_block` for statement-only snippets,
		while the real compiler pipeline calls `lower_function_block` so parameter
		names are resolvable as bindings (including `self` in methods).
		"""
		self._push_scope()
		try:
			for pname in param_names:
				# Allocate a stable binding id for each parameter name in scope.
				# If a parameter name repeats, keep the first (later stages will
				# diagnose duplicate parameters once signatures are validated).
				if pname and self._lookup_binding(pname) is None:
					self._alloc_binding(pname)
			# The parameters' ids are read HERE, before any statement is
			# lowered: a `val e` directly in the body is declared in this same
			# scope and replaces the entry of a parameter `e`.  Read after the
			# body, the map named that local as the parameter.
			param_binding_ids: dict[str, int] = {}
			for pname in param_names:
				if pname:
					bid = self._lookup_binding(pname)
					if bid is not None:
						param_binding_ids[pname] = bid
			block = H.HBlock(statements=[self.lower_stmt(s) for s in stmts])
			block.param_binding_ids = param_binding_ids
			return block
		finally:
			self._pop_scope()

	# --- receiver placeholder (`.foo`, `.foo(...)`, spec §2.x) ---

	def _visit_expr_Placeholder(self, expr: ast.Placeholder) -> H.HExpr:
		"""The receiver of the innermost enclosing method call or index."""
		loc = self._as_span(getattr(expr, "loc", None))
		use = self._receiver_uses[-1] if self._receiver_uses else None
		if use is None:
			if self._receiver_uses:
				message = "a leading-dot expression in `[...]` must be the whole index (`xs[.len]`); name the receiver instead"
			else:
				message = "a leading-dot expression has no receiver here; it is only valid in the arguments of a method call or as an index"
			self.diagnostics.append(Diagnostic(message=message, severity="error", phase="parser", span=loc, code="E_LEADING_DOT_NO_RECEIVER"))
			use = _ReceiverUse()
		use.used = True
		return _ReceiverHole(use=use, loc=loc)

	@staticmethod
	def _is_leading_dot_form(expr: ast.Expr) -> bool:
		"""True for `.name` and what follows it: `.name(a)`, `.name[i]`, `.name.other`."""
		while not isinstance(expr, ast.Placeholder):
			if isinstance(expr, (ast.Attr, ast.Index)):
				expr = expr.value
			elif isinstance(expr, (ast.Call, ast.TypeApp)):
				expr = expr.func
			else:
				return False
		return True

	def _is_module_name(self, expr: ast.Expr) -> bool:
		"""True if `expr.f(...)` calls a function of an imported module: it has no receiver."""
		return isinstance(expr, ast.Name) and self._lookup_binding(expr.ident) is None and expr.ident in self._module_aliases

	def _bind_receiver_temp(self, prefix: str, value: H.HExpr, *, is_mutable: bool) -> H.HExpr:
		loc = self._as_span(getattr(value, "loc", None))
		name = self._fresh_temp(prefix)
		bid = self._alloc_binding(name)
		self._receiver_temps.append(H.HLet(name=name, value=value, binding_id=bid, is_mutable=is_mutable, loc=loc))
		return H.HVar(name=name, binding_id=bid, loc=loc)

	def _reusable_receiver(self, expr: H.HExpr) -> H.HExpr:
		"""
		Turn a lowered receiver into one that can be repeated and is evaluated once.

		A place stays that place, because a temporary would copy or move it; the indexes in it are evaluated into
		temporaries.  Any other value is bound to a temporary, `var` because a method may change such a receiver.
		"""
		if isinstance(expr, (H.HVar, _ReceiverHole)):
			return expr
		if isinstance(expr, H.HField):
			return replace(expr, subject=self._reusable_receiver(expr.subject))
		if isinstance(expr, H.HUnary) and expr.op is H.UnaryOp.DEREF:
			return replace(expr, expr=self._reusable_receiver(expr.expr))
		if isinstance(expr, H.HIndex):
			subject = self._reusable_receiver(expr.subject)
			index = expr.index
			if not isinstance(index, H.HLiteralInt):
				index = self._bind_receiver_temp("__recv_index", index, is_mutable=False)
			return replace(expr, subject=subject, index=index)
		return self._bind_receiver_temp("__recv", expr, is_mutable=True)

	@staticmethod
	def _place_root(expr: H.HExpr) -> H.HExpr:
		while isinstance(expr, (H.HField, H.HIndex, H.HUnary)):
			expr = expr.expr if isinstance(expr, H.HUnary) else expr.subject
		return expr

	def _rename_shadowing(self, root: object, name: str, binding_id: H.BindingId | None) -> None:
		"""
		Rename the variables declared inside `root` that hide the variable `name` with id `binding_id`.

		Later passes look variables up by name, so the receiver `p` of `p.apply(|p| => p + .n)` would be the parameter there.
		"""
		new_name: str | None = None
		stack: list[object] = [root]
		while stack:
			node = stack.pop()
			if isinstance(node, list):
				stack.extend(node)
				continue
			if not is_dataclass(node) or type(node).__module__ != H.__name__:
				continue
			if new_name is None:
				new_name = f"{self._fresh_temp('__shadowing_')}_{name}"
			if isinstance(node, (H.HTryExprArm, H.HCatchArm)) and node.binder == name:
				node.binder = new_name
			elif isinstance(node, H.HVar):
				if node.name == name and node.module_id is None and node.binding_id != binding_id:
					node.name = new_name
			elif isinstance(node, H.HMatchArm):
				node.binders = [new_name if b == name else b for b in node.binders]
			elif isinstance(node, (H.HLet, H.HLocalConst, H.HParam)):
				if node.name == name:
					node.name = new_name
			elif isinstance(node, H.HExplicitCapture):
				if node.name == name and node.binding_id != binding_id:
					node.name = new_name
			stack.extend(getattr(node, f.name) for f in fields(node))

	def _fill_holes(self, root: object, use: _ReceiverUse, receiver: H.HExpr) -> object:
		"""Put a copy of `receiver` in every place of `root` that stands for it, and return `root`."""
		def _copy(hole: _ReceiverHole) -> H.HExpr:
			copied = deepcopy(receiver)
			self._place_root(copied).loc = hole.loc
			return copied

		var = self._place_root(receiver)
		if isinstance(var, H.HVar):
			self._rename_shadowing(root, var.name, var.binding_id)
		holder = [root]
		stack: list[object] = [holder]
		while stack:
			node = stack.pop()
			slots = list(enumerate(node)) if isinstance(node, list) else [(f.name, getattr(node, f.name)) for f in fields(node)]
			for key, child in slots:
				if isinstance(child, _ReceiverHole):
					if child.use is not use:
						continue
					filled = _copy(child)
					if isinstance(node, list):
						node[key] = filled
					else:
						object.__setattr__(node, key, filled)
				elif isinstance(child, list) or (is_dataclass(child) and type(child).__module__ == H.__name__):
					stack.append(child)
		return holder[0]

	# --- minimal implemented handlers (trivial cases only) ---

	def _visit_expr_Name(self, expr: ast.Name) -> H.HExpr:
		"""
		Lower an identifier reference.

		Resolution policy: local bindings only. Unqualified identifiers never
		resolve to `self` members; callers must use explicit receivers.
		"""
		bid = self._lookup_binding(expr.ident)
		if bid is not None:
			return H.HVar(name=expr.ident, binding_id=bid, loc=self._as_span(getattr(expr, "loc", None)))
		# Fallback: unresolved name remains an HVar. The typed checker is the
		# authority for rejecting unknown variables with a source span.
		return H.HVar(name=expr.ident, binding_id=None, loc=self._as_span(getattr(expr, "loc", None)))

	def _visit_expr_TraitIs(self, expr: ast.TraitIs) -> H.HExpr:
		def _lower_trait_subject(subject: object) -> object:
			if isinstance(subject, ast.SelfRef):
				return H.HSelfRef(loc=self._as_span(getattr(subject, "loc", None)))
			if isinstance(subject, ast.TypeNameRef):
				# Preserve `module_id` so qualified trait subjects
				# (e.g. a future `std.foo::Type is Trait`) round-
				# trip through HIR.  Same shape of bug as the
				# DMIR-decode TypeNameRef collision fixed at
				# 0.31.28; closing it defensively here prevents
				# another package-mode surprise the next time the
				# parser produces a qualified subject.
				return H.HTypeNameRef(
					name=subject.name,
					module_id=getattr(subject, "module_id", None),
					loc=self._as_span(getattr(subject, "loc", None)),
				)
			return subject
		return H.HTraitIs(
			subject=_lower_trait_subject(expr.subject),
			trait=expr.trait,
			loc=self._as_span(getattr(expr, "loc", None)),
		)

	def _visit_expr_TraitAnd(self, expr: ast.TraitAnd) -> H.HExpr:
		return H.HTraitAnd(
			left=self.lower_expr(expr.left),
			right=self.lower_expr(expr.right),
			loc=self._as_span(getattr(expr, "loc", None)),
		)

	def _visit_expr_TraitOr(self, expr: ast.TraitOr) -> H.HExpr:
		return H.HTraitOr(
			left=self.lower_expr(expr.left),
			right=self.lower_expr(expr.right),
			loc=self._as_span(getattr(expr, "loc", None)),
		)

	def _visit_expr_TraitNot(self, expr: ast.TraitNot) -> H.HExpr:
		return H.HTraitNot(
			expr=self.lower_expr(expr.expr),
			loc=self._as_span(getattr(expr, "loc", None)),
		)

	def _visit_expr_Literal(self, expr: ast.Literal) -> H.HExpr:
		"""
		Map a stage0 literal to the appropriate HIR literal node.

		This is intentionally strict for production correctness: if the parser
		starts producing new literal value kinds, we want a loud failure here so
		we don't silently mis-lower the program.
		"""
		loc = self._as_span(getattr(expr, "loc", None))
		if isinstance(expr.value, bool):
			return H.HLiteralBool(value=bool(expr.value), loc=loc)
		if isinstance(expr.value, int):
			return H.HLiteralInt(value=int(expr.value), loc=loc)
		if isinstance(expr.value, float):
			return H.HLiteralFloat(value=float(expr.value), loc=loc)
		if isinstance(expr.value, str):
			return H.HLiteralString(value=str(expr.value), loc=loc)
		raise NotImplementedError(f"Literal of unsupported type: {type(expr.value).__name__}")

	def _visit_expr_UintLiteral(self, expr: ast.UintLiteral) -> H.HExpr:
		loc = self._as_span(getattr(expr, "loc", None))
		return H.HLiteralUint(value=int(expr.value), loc=loc)

	def _visit_expr_Uint64Literal(self, expr: ast.Uint64Literal) -> H.HExpr:
		loc = self._as_span(getattr(expr, "loc", None))
		return H.HLiteralUint64(value=int(expr.value), loc=loc)

	def _as_span(self, loc: object | None) -> Span:
		"""
		Best-effort location normalization for HIR nodes.

		stage0 nodes typically carry a structured `Span`, but some unit tests and
		legacy call sites may still provide `None` or a parser-specific location.
		"""
		if isinstance(loc, Span):
			return loc
		return Span.from_loc(loc)

	def _visit_expr_FString(self, expr: ast.FString) -> H.HExpr:
		"""
		Lower an f-string AST node into an explicit HIR node (`HFString`).

		We keep f-strings as a dedicated HIR node until stage2 so we can use type
		information to format hole expressions (and validate format specs) while
		still guaranteeing left-to-right evaluation order.
		"""
		holes = [
			H.HFStringHole(
				expr=self.lower_expr(h.expr),
				spec=h.spec,
				loc=self._as_span(getattr(h, "loc", None)),
			)
			for h in expr.holes
		]
		return H.HFString(
			parts=list(expr.parts),
			holes=holes,
			loc=self._as_span(getattr(expr, "loc", None)),
		)

	def _visit_expr_Cast(self, expr: ast.Cast) -> H.HExpr:
		return H.HCast(
			target_type_expr=expr.target_type,
			value=self.lower_expr(expr.expr),
			loc=self._as_span(getattr(expr, "loc", None)),
		)

	def _visit_stmt_LetStmt(self, stmt: ast.LetStmt) -> H.HStmt:
		"""
		Binding introduction (`val` / `var`).

		Stage0 preserves whether the binding is mutable so later phases can:
		  - reject `&mut` borrows of immutable bindings, and
		  - lower address-taken locals to real storage when needed.
		"""
		bid = self._alloc_binding(stmt.name)
		return H.HLet(
			name=stmt.name,
			value=self.lower_expr(stmt.value),
			declared_type_expr=getattr(stmt, "type_expr", None),
			binding_id=bid,
			is_mutable=bool(getattr(stmt, "mutable", False)),
			capture=bool(getattr(stmt, "capture", False)),
			capture_alias=getattr(stmt, "capture_alias", None),
			loc=self._as_span(getattr(stmt, "loc", None)),
		)

	def _visit_stmt_LocalConstStmt(self, stmt: ast.LocalConstStmt) -> H.HStmt:
		"""Block-scope constant declaration."""
		bid = self._alloc_binding(stmt.name)
		return H.HLocalConst(
			name=stmt.name,
			declared_type_expr=getattr(stmt, "type_expr", None),
			value=self.lower_expr(stmt.value),
			binding_id=bid,
			loc=self._as_span(getattr(stmt, "loc", None)),
		)

	def _visit_stmt_ReturnStmt(self, stmt: ast.ReturnStmt) -> H.HStmt:
		"""Return with optional value."""
		val = self.lower_expr(stmt.value) if stmt.value is not None else None
		return H.HReturn(value=val, loc=self._as_span(getattr(stmt, "loc", None)))

	def _visit_stmt_AssertStmt(self, stmt: ast.AssertStmt) -> H.HStmt:
		cond = self.lower_expr(stmt.cond)
		msg = self.lower_expr(stmt.msg) if stmt.msg is not None else None
		return H.HAssert(cond=cond, msg=msg, loc=self._as_span(stmt.loc))

	def _lower_expr_stmt(self, stmt: ast.ExprStmt, *, value_context: bool) -> H.HStmt:
		"""The ONE authority for lowering an ExprStmt.  `value_context`
		is the POSITION classification: False for ordinary statement
		position (value discarded), True when the statement is a value
		position — a lambda's trailing statement, whose value is the
		lambda's result.  A `match`/`try` payload inherits the position
		so its arm results land in `HMatchArm.result` /
		`HTryExprArm.result` exactly when the position produces a value;
		every other expression lowers identically in both positions.

		A STATEMENT-FORM match (parsed via `match_stmt` — plain block
		arms, typically exiting via `return`) never becomes value-form,
		even in a value position: its arms carry no trailing value
		expressions, so value-context lowering would misread arm-final
		statements as results (E-MATCH-NO-VALUE regressions).  The
		parser's `statement_form` classification is authoritative.
		Statement-form `try` needs no such guard — it is a distinct
		`TryStmt` node and never reaches this ExprStmt path."""
		if isinstance(stmt.expr, ast.MatchExpr):
			vc = value_context and not stmt.expr.statement_form
			expr = self._lower_match_expr(stmt.expr, value_context=vc)
		elif isinstance(stmt.expr, ast.TryCatchExpr):
			expr = self._lower_try_expr(stmt.expr, value_context=value_context)
		else:
			expr = self.lower_expr(stmt.expr)
		return H.HExprStmt(expr=expr, loc=self._as_span(getattr(stmt, "loc", None)))

	def _visit_stmt_ExprStmt(self, stmt: ast.ExprStmt) -> H.HStmt:
		"""Expression as statement (value discarded)."""
		return self._lower_expr_stmt(stmt, value_context=False)

	# --- stubs for remaining nodes ---

	def _visit_expr_Call(self, expr: ast.Call) -> H.HExpr:
		"""
		Lower calls:
		  - method sugar: Call(func=Attr(receiver, name), args=...) → HMethodCall
		  - otherwise: plain HCall(fn_expr, args)
		DV-specific constructors are handled in _visit_expr_ExceptionCtor.
		"""
		# The receiver that leading-dot arguments refer to; a function call has none and leaves the surrounding one.
		use: _ReceiverUse | None = None
		if isinstance(expr.func, ast.Attr):
			receiver = self._lower_head(expr.func.value)
			if not self._is_module_name(expr.func.value):
				use = _ReceiverUse()
				self._receiver_uses.append(use)
		kw_pairs = getattr(expr, "kwargs", []) or []
		h_kwargs = [
			H.HKwArg(
				name=kw.name,
				value=self.lower_expr(kw.value),
				loc=Span.from_loc(getattr(kw, "loc", None)),
			)
			for kw in kw_pairs
		]
		type_args = getattr(expr, "type_args", None)
		# Method call sugar: receiver.method(args)
		if isinstance(expr.func, ast.Attr):
			args = [self.lower_expr(a) for a in expr.args]
			if use is not None:
				self._receiver_uses.pop()
				if use.used:
					receiver = self._reusable_receiver(receiver)
					self._fill_holes([args, h_kwargs], use, receiver)
			return H.HMethodCall(
				receiver=receiver,
				method_name=expr.func.attr,
				args=args,
				kwargs=h_kwargs,
				type_args=type_args,
				loc=Span.from_loc(getattr(expr, "loc", None)),
			)

		# Plain function call or call through a computed value.
		fn_expr = self.lower_expr(expr.func)
		args = [self.lower_expr(a) for a in expr.args]
		# Keep direct name/qualified/lambda calls as HCall; lower everything else
		# to HInvoke so stage2 can treat value calls uniformly.
		if isinstance(fn_expr, (H.HVar, H.HLambda)) or (
			hasattr(H, "HQualifiedMember") and isinstance(fn_expr, getattr(H, "HQualifiedMember"))
		):
			return H.HCall(fn=fn_expr, args=args, kwargs=h_kwargs, type_args=type_args, loc=Span.from_loc(getattr(expr, "loc", None)))
		return H.HInvoke(callee=fn_expr, args=args, kwargs=h_kwargs, type_args=type_args, loc=Span.from_loc(getattr(expr, "loc", None)))

	def _visit_expr_MacroCall(self, expr: ast.MacroCall) -> H.HExpr:
		"""Expand macro call via centralized stage1 macro dispatcher."""
		expanded = expand_macro_call(expr)
		return self._visit_expr_Call(expanded)

	def _visit_expr_TypeApp(self, expr: ast.TypeApp) -> H.HExpr:
		fn_expr = self.lower_expr(expr.func)
		return H.HTypeApp(fn=fn_expr, type_args=list(expr.type_args))

	def _visit_expr_Attr(self, expr: ast.Attr) -> H.HExpr:
		"""Field access: subject.name (no method/placeholder sugar here)."""
		subject = self._lower_head(expr.value)
		return H.HField(subject=subject, name=expr.attr)

	def _visit_expr_QualifiedMember(self, expr: ast.QualifiedMember) -> H.HExpr:
		"""
		Type-level qualified member reference: `TypeRef::member`.

		This is a general HIR node (not ctor-only). The typed checker resolves the
		member kind and enforces MVP restrictions. MIR lowering handles the
		constructor-call case as pure syntax sugar.
		"""
		return H.HQualifiedMember(
			base_type_expr=expr.base_type_expr,
			member=expr.member,
			loc=getattr(expr, "loc", None) or Span(),
		)

	def _visit_expr_Index(self, expr: ast.Index) -> H.HExpr:
		"""Indexing: subject[index].  In `R[.len]` the index refers to R."""
		subject = self._lower_head(expr.value)
		use = _ReceiverUse() if self._is_leading_dot_form(expr.index) else None
		self._receiver_uses.append(use)
		index = self.lower_expr(expr.index)
		self._receiver_uses.pop()
		if use is not None:
			subject = self._reusable_receiver(subject)
			index = self._fill_holes(index, use, subject)
		return H.HIndex(subject=subject, index=index)

	def _visit_expr_Unary(self, expr: ast.Unary) -> H.HExpr:
		"""
		Unary op lowering. Only maps the simple ops; more exotic ops can be
		added later with explicit enum entries.
		"""
		# Unary plus is a semantic no-op. We lower it by lowering its operand,
		# preserving source locations via the operand node.
		if expr.op == "+":
			return self.lower_expr(expr.operand)
		# Borrowing (& / &mut) lowers to HBorrow (lvalue-only check happens later).
		if expr.op in ("&", "&mut"):
			# loc matters: every downstream borrow diagnostic anchors here.
			# Omitting it produced the location-less `file:None:None`
			# misattribution DriftQuery hit (2026-07-09).
			return H.HBorrow(
				subject=self._lower_head(expr.operand),
				is_mut=expr.op == "&mut",
				loc=self._as_span(getattr(expr, "loc", None)),
				source_written=True,
			)
		op_map = {
			"-": H.UnaryOp.NEG,
			"not": H.UnaryOp.NOT,
			"~": H.UnaryOp.BIT_NOT,
			"*": H.UnaryOp.DEREF,
		}
		try:
			op = op_map[expr.op]
		except KeyError:
			raise NotImplementedError(f"Unsupported unary op: {expr.op}")
		return H.HUnary(op=op, expr=self._lower_head(expr.operand), loc=self._as_span(expr.loc))

	def _visit_expr_Move(self, expr: ast.Move) -> H.HExpr:
		"""
		Lower the `move` expression.

		This introduces an explicit ownership-transfer marker in HIR.
		Addressability and move legality are validated later by:
		  - `normalize_hir` (canonical place conversion),
		  - the typed checker (operand must be a place),
		  - the borrow checker (no move while borrowed; no use-after-move).
		"""
		return H.HMove(subject=self._lower_head(expr.value), loc=getattr(expr, "loc", None) or Span())

	def _visit_expr_Copy(self, expr: ast.Copy) -> H.HExpr:
		"""Lower the `copy` expression to an explicit HIR marker."""
		return H.HCopy(subject=self._lower_head(expr.value), loc=getattr(expr, "loc", None) or Span())

	def _visit_expr_Share(self, expr: ast.Share) -> H.HExpr:
		"""
		Lower the `share x` expression form (0.31.20).

		Symmetric with `captures(share x)` — desugars to the same
		`HCall(HQualifiedMember(Share-trait, "share"), [HBorrow(<local>)])`
		shape the lambda-capture path produces (see lines 644-693
		above).  Reuses the trait-dispatch + borrow-checker + codegen
		pipeline; no new HIR/MIR/codegen plumbing.

		**Diagnostic dispatch via the `origin` field, not a dynamic
		attribute.**  `normalize.py::_rewrite_expr` rebuilds HCall
		and only forwards declared dataclass fields (origin is one;
		dynamic `setattr` flags are dropped).  v1 uses two origin
		values:

		- `origin="share_expr"` — NAME subject; type checker runs the
		  Share-trait pre-check and emits
		  `E-SHARE-EXPR-NOT-SHARE` (Copy or non-Share variant).
		- `origin="share_expr_non_local"` — non-NAME subject (call,
		  projection, etc.); type checker emits
		  `E-SHARE-EXPR-SUBJECT-NOT-LOCAL` ("share x: subject must
		  be a local binding") before borrow-check would complain
		  about borrowing a temporary.  Users bind first:
		  `val a = compute(); share a;`.

		**Span**: the synthesized HCall is built with `loc=span`
		(the `share` keyword's source position), so diagnostics
		report a real file/line/column and tooling can map back to
		the source.

		Borrow-check invariant: lowering does NOT mutate the
		binding.  The synthesized `HBorrow(<local>)` is read-only —
		outstanding borrows into `*x` (e.g.
		`val r = x.get(); ... share x ...`) stay valid through both
		the call and any unwind path.  This is the second ergonomic
		gain over `move x` (the first being that `x` itself stays
		usable after the call).
		"""
		span = Span.from_loc(getattr(expr, "loc", None))
		subject_is_name = isinstance(expr.value, ast.Name)
		share_trait = ast.TypeNameRef(
			name="Share",
			module_id="std.core.shareable",
		)
		if subject_is_name:
			subject_name = expr.value.ident
			orig_bid = self._lookup_binding(subject_name)
			subject_var = H.HVar(
				name=subject_name,
				binding_id=orig_bid,
				loc=span,
			)
			subject_place = H.HPlaceExpr(
				base=subject_var,
				projections=[],
				loc=span,
			)
			borrow_arg = H.HBorrow(subject=subject_place, is_mut=False)
			origin_kind = "share_expr"
		else:
			# Non-NAME subject — synthesize a borrow over the lowered
			# expression so the IR is well-formed, but tag the call
			# with a distinct origin so the type checker emits the
			# clear `E-SHARE-EXPR-SUBJECT-NOT-LOCAL` diagnostic
			# before any borrow-checker complaint about borrowing a
			# temporary.  Using the `origin` field (preserved by
			# `normalize.py`'s HCall rebuild) instead of a dynamic
			# attribute, which `normalize._rewrite_expr` would drop.
			lowered_subject = self.lower_expr(expr.value)
			subject_place = H.HPlaceExpr(
				base=lowered_subject,
				projections=[],
				loc=span,
			)
			borrow_arg = H.HBorrow(subject=subject_place, is_mut=False)
			origin_kind = "share_expr_non_local"
		return H.HCall(
			fn=H.HQualifiedMember(
				base_type_expr=share_trait,
				member="share",
				loc=span,
			),
			args=[borrow_arg],
			origin=origin_kind,
			loc=span,
		)

	def _visit_expr_Binary(self, expr: ast.Binary) -> H.HExpr:
		"""
		Binary op lowering. Short-circuit behavior for &&/|| is NOT lowered
		here; that can be desugared later if needed.
		"""
		# Pipeline operator: `lhs |> stage`.
		#
		# Semantics (MVP):
		# - If `stage` is a call `f(a, b)`, desugar to `f(lhs, a, b)`.
		# - Otherwise desugar to `stage(lhs)` (where `stage` is any callable value).
		#
		# This keeps `|>` out of the core HIR operator set and makes pipelines work
		# without requiring dedicated MIR/LLVM support.
		if expr.op == "|>":
			left = self.lower_expr(expr.left)
			def _call_expr(fn_expr: H.HExpr, args: list[H.HExpr], kwargs: list[H.HKwArg]) -> H.HExpr:
				if isinstance(fn_expr, H.HVar):
					return H.HCall(fn=fn_expr, args=args, kwargs=kwargs, loc=Span.from_loc(getattr(expr, "loc", None)))
				if hasattr(H, "HQualifiedMember") and isinstance(fn_expr, getattr(H, "HQualifiedMember")):
					return H.HCall(fn=fn_expr, args=args, kwargs=kwargs, loc=Span.from_loc(getattr(expr, "loc", None)))
				if isinstance(fn_expr, H.HLambda):
					return H.HCall(fn=fn_expr, args=args, kwargs=kwargs, loc=Span.from_loc(getattr(expr, "loc", None)))
				return H.HInvoke(callee=fn_expr, args=args, kwargs=kwargs, loc=Span.from_loc(getattr(expr, "loc", None)))
			# `lhs |> f(...)` becomes `f(lhs, ...)`.
			if isinstance(expr.right, ast.Call):
				fn = self.lower_expr(expr.right.func)
				args = [left] + [self.lower_expr(a) for a in expr.right.args]
				kw_pairs = getattr(expr.right, "kwargs", []) or []
				kwargs = [
					H.HKwArg(
						name=kw.name,
						value=self.lower_expr(kw.value),
						loc=Span.from_loc(getattr(kw, "loc", None)),
					)
						for kw in kw_pairs
				]
				return _call_expr(fn, args, kwargs)
			# `lhs |> f` becomes `f(lhs)`.
			fn = self.lower_expr(expr.right)
			return _call_expr(fn, [left], [])

		op_map = {
			"+": H.BinaryOp.ADD,
			"-": H.BinaryOp.SUB,
			"*": H.BinaryOp.MUL,
			"/": H.BinaryOp.DIV,
			"%": H.BinaryOp.MOD,
			"&": H.BinaryOp.BIT_AND,
			"|": H.BinaryOp.BIT_OR,
			"^": H.BinaryOp.BIT_XOR,
			"<<": H.BinaryOp.SHL,
			">>": H.BinaryOp.SHR,
			"==": H.BinaryOp.EQ,
			"!=": H.BinaryOp.NE,
			"<": H.BinaryOp.LT,
			"<=": H.BinaryOp.LE,
			">": H.BinaryOp.GT,
			">=": H.BinaryOp.GE,
			"and": H.BinaryOp.AND,
			"or": H.BinaryOp.OR,
		}
		try:
			op = op_map[expr.op]
		except KeyError:
			raise NotImplementedError(f"Unsupported binary op: {expr.op}")
		# Iteratively unroll the left spine. Long chains like `1+1+1+...+1`
		# parse into a deeply left-leaning tree (`((((1+1)+1)+1)...)+1`).
		# A naive `lower_expr(expr.left)` recurses once per chain element and
		# overflows Python's recursion stack at ~400 elements. By collecting
		# the spine iteratively and rebuilding the HIR tree from the
		# leftmost leaf outward, the depth becomes O(1).
		#
		# Right operands are still lowered with the regular recursive
		# `lower_expr` because they are usually leaves; right-leaning
		# chains (`1+(1+(1+...))`) are not exercised by the pinned
		# robustness regression and would need a separate iterative
		# right-spine fix if they ever surface.
		# Seed the spine with the entry expr itself — we know it is an
		# `ast.Binary` with a supported op (we just looked `op` up in
		# `op_map` above), so the first iteration is unconditional. Then
		# walk the left subtree iteratively. The loop guards against the
		# leftmost being a non-Binary or having a special op; in those
		# cases the descent stops and the leftmost is lowered recursively
		# (depth bounded by the leftmost leaf, not by chain length).
		spine_ops: list[H.BinaryOp] = [op]
		spine_rights: list[ast.Expr] = [expr.right]
		spine_locs: list[object] = [expr.loc]
		node: ast.Expr = expr.left
		while (
			isinstance(node, ast.Binary)
			and node.op != "|>"
			and node.op in op_map
		):
			spine_ops.append(op_map[node.op])
			spine_rights.append(node.right)
			spine_locs.append(node.loc)
			node = node.left
		# `node` is now the leftmost non-Binary (or a Binary with an op the
		# iterative path doesn't handle — pipeline `|>`, unsupported ops).
		# Lower it recursively; depth here is bounded by the depth of the
		# leftmost leaf, not by the chain length.
		result: H.HExpr = self.lower_expr(node)
		# Rebuild the chain from the inside out. spine_* are in
		# top-down order (outermost first), so reverse to apply
		# innermost-first.
		for op_b, right_ast, loc in zip(
			reversed(spine_ops), reversed(spine_rights), reversed(spine_locs)
		):
			right = self.lower_expr(right_ast)
			result = H.HBinary(op=op_b, left=result, right=right, loc=self._as_span(loc))
		return result

	def _visit_expr_ArrayLiteral(self, expr: ast.ArrayLiteral) -> H.HExpr:
		"""Lower array literal by lowering each element expression."""
		return H.HArrayLiteral(elements=[self.lower_expr(e) for e in expr.elements], loc=self._as_span(getattr(expr, "loc", None)))

	def _visit_expr_MapLiteral(self, expr: ast.MapLiteral) -> H.HExpr:
		"""Lower map literal by lowering each entry key/value expression."""
		return H.HMapLiteral(
			entries=[
				H.HMapEntry(key=self.lower_expr(entry.key), value=self.lower_expr(entry.value))
				for entry in expr.entries
			],
			loc=self._as_span(getattr(expr, "loc", None)),
		)

	def _visit_expr_Lambda(self, expr: ast.Lambda) -> H.HExpr:
		explicit_captures: list[H.HExplicitCapture] | None = None
		# `captures(share x)` is lowered INLINE at the lambda's
		# env-construction site (NOT pre-hoisted into the enclosing
		# block).  Inline lowering preserves user-visible
		# left-to-right evaluation order: in
		# `foo(side_effect(), || captures(share x) => ...)`,
		# `side_effect()` runs before `Share::share(&x)`, matching
		# the source.  See `share_value` field on `HExplicitCapture`.
		#
		# AST→HIR's only job here is to synthesize the `share_value`
		# expression — a trait-qualified call
		# `HCall(HQualifiedMember(Share-trait, "share"), [HBorrow(<local>)])`.
		# Type-checking happens via the standard expression visitor
		# (driven from the type checker's lambda capture walk) so the
		# call goes through the regular call-resolver →
		# instantiation pipeline; HIR→MIR's SHARE branch then lowers
		# `cap.share_value` directly into the env field.
		#
		# `HQualifiedMember` enforces trait-discipline: resolution
		# routes through `resolve_qualified_member_ufcs` against the
		# `std.core.shareable.Share` trait specifically — an unrelated
		# user `.share()` inherent method on a non-Share type cannot
		# satisfy `captures(share x)`.
		if getattr(expr, "captures", None) is not None:
			explicit_captures = []
			for cap in expr.captures:
				cap_span = Span.from_loc(getattr(cap, "loc", None))
				if cap.kind == "share":
					orig_bid = self._lookup_binding(cap.name)
					if orig_bid is None:
						# Unbound capture name — let the type checker emit
						# the missing-root diagnostic.  No share_value to
						# synthesize without a target binding.
						explicit_captures.append(
							H.HExplicitCapture(
								name=cap.name,
								kind=cap.kind,
								binding_id=None,
								span=cap_span,
							)
						)
						continue
					share_trait = ast.TypeNameRef(
						name="Share",
						module_id="std.core.shareable",
					)
					orig_var = H.HVar(
						name=cap.name,
						binding_id=orig_bid,
						loc=cap_span,
					)
					orig_place = H.HPlaceExpr(
						base=orig_var,
						projections=[],
						loc=cap_span,
					)
					share_call = H.HCall(
						fn=H.HQualifiedMember(
							base_type_expr=share_trait,
							member="share",
							loc=cap_span,
						),
						args=[H.HBorrow(subject=orig_place, is_mut=False)],
						origin="share_capture",
						loc=cap_span,
					)
					explicit_captures.append(
						H.HExplicitCapture(
							name=cap.name,
							kind=cap.kind,
							binding_id=orig_bid,
							span=cap_span,
							share_value=share_call,
						)
					)
				else:
					explicit_captures.append(
						H.HExplicitCapture(
							name=cap.name,
							kind=cap.kind,
							binding_id=self._lookup_binding(cap.name),
							span=cap_span,
						)
					)
		self._push_scope()
		try:
			params: list[H.HParam] = []
			for p in expr.params:
				bid = self._alloc_binding(p.name)
				params.append(
					H.HParam(
						name=p.name,
						type=p.type_expr,
						is_mutable=bool(getattr(p, "mutable", False)),
						binding_id=bid,
						span=Span.from_loc(getattr(p, "loc", None)),
					)
				)
			body_expr = self.lower_expr(expr.body_expr) if expr.body_expr is not None else None
			body_block = None
			if expr.body_block is not None:
				# A lambda's TRAILING ExprStmt is a VALUE position (the
				# lambda's result) — the parser parses it via the
				# EXPRESSION-form productions — so it goes through the
				# ExprStmt authority with value_context=True.  Routing it
				# through ordinary statement position (value_context=False)
				# left match/try arm results inside the arm blocks and
				# ICE'd MIR lowering ("value-producing match arm must yield
				# a value or terminate") for ALL match-tailed lambdas.
				# Void lambdas are unaffected: HIR->MIR's lambda-block tail
				# lowers with want_value=False, which evaluates-and-discards
				# arm results (side effects preserved).
				_body_stmts = list(expr.body_block.statements)
				lowered_stmts: list[H.HStmt] = []
				for _i, _s in enumerate(_body_stmts):
					_is_last = _i == len(_body_stmts) - 1
					if _is_last and isinstance(_s, ast.ExprStmt):
						lowered_stmts.append(self._lower_expr_stmt(_s, value_context=True))
					else:
						lowered_stmts.append(self.lower_stmt(_s))
				body_block = H.HBlock(statements=lowered_stmts)
			return H.HLambda(
				params=params,
				ret_type=getattr(expr, "ret_type", None),
				body_expr=body_expr,
				body_block=body_block,
				explicit_captures=explicit_captures,
				declared_nothrow=bool(getattr(expr, "declared_nothrow", False)),
				span=Span.from_loc(getattr(expr, "loc", None)),
				# `loc` too: diagnostics read `expr.loc` (a spanless lambda
				# diagnostic renders as "<unknown location>" and is easy to
				# miss entirely) — HLambda was the one HExpr not stamping it.
				loc=Span.from_loc(getattr(expr, "loc", None)),
			)
		finally:
			self._pop_scope()

	def _visit_expr_ExceptionCtor(self, expr: ast.ExceptionCtor) -> H.HExpr:
		"""
		Exception constructor → structured exception init node.

		Exception constructors support positional and keyword arguments.

		Mapping arguments to declared exception field names happens later once
		exception schemas are available (checker / MIR lowering).
		"""
		fqn = self._resolve_event_fqn(expr.name)
		pos_args = [self.lower_expr(a) for a in getattr(expr, "args", [])]
		kw_pairs = getattr(expr, "kwargs", []) or []
		return H.HExceptionInit(
			event_fqn=fqn,
			pos_args=pos_args,
			kw_args=[
				H.HKwArg(
					name=kw.name,
					value=self.lower_expr(kw.value),
					loc=Span.from_loc(getattr(kw, "loc", None)),
				)
				for kw in kw_pairs
			],
			loc=Span.from_loc(getattr(expr, "loc", None)),
		)

	def _visit_expr_Ternary(self, expr: ast.Ternary) -> H.HExpr:
		"""Lower ternary expression: cond ? then_expr : else_expr."""
		cond_h = self.lower_expr(expr.cond)
		then_h = self.lower_expr(expr.then_expr)
		else_h = self.lower_expr(expr.else_expr)
		return H.HTernary(cond=cond_h, then_expr=then_h, else_expr=else_h, loc=self._as_span(expr.loc))

	def _visit_expr_YieldExpr(self, expr: ast.YieldExpr) -> H.HExpr:
		# Yield is only valid as an explicit value inside value blocks; here we
		# just lower its inner expression.
		return self.lower_expr(expr.value)

	def _resolve_event_fqn(self, name: str) -> str:
		if ":" in name:
			# Declared-events FQN form `mod.path:Name`.
			mod, event = name.split(":", 1)
			alias = self._module_aliases.get(mod)
			if alias:
				return f"{alias}:{event}"
			return name
		if "." in name:
			# Dotted module-qualified constructor `mod.Type` (or `a.b.Type`):
			# the segment(s) before the last `.` name a module (an import
			# alias or a module path); the final segment is the event/type
			# name.  Resolve the module part through import aliases so a
			# cross-module `other.ModException(...)` maps to the real module's
			# event FQN, and a same-module `repro.MyExc(...)` yields the same
			# FQN as the unqualified `MyExc(...)`.
			mod, _, event = name.rpartition(".")
			alias = self._module_aliases.get(mod)
			resolved_mod = alias if alias else mod
			return f"{resolved_mod}:{event}"
		if not self._module_name:
			raise NotImplementedError("exception/catch lowering requires a module name to build an event FQN")
		return f"{self._module_name}:{name}"

	def _visit_expr_TryCatchExpr(self, expr: ast.TryCatchExpr) -> H.HExpr:
		return self._lower_try_expr(expr, value_context=True)

	def _lower_try_expr(self, expr: ast.TryCatchExpr, *, value_context: bool) -> H.HExpr:
		"""
		Lower expression-form try/catch into HTryExpr.

		Catch arms are lowered to HIR blocks; later phases enforce that they
		produce a value and do not contain control-flow statements.
		"""
		if not expr.catch_arms:
			raise NotImplementedError("try/catch requires at least one catch arm")

		arms: list[H.HTryExprArm] = []
		for arm in expr.catch_arms:
			event_fqn = self._resolve_event_fqn(arm.event) if arm.event is not None else None
			result: Optional[ast.Expr] = None
			stmts = list(arm.block)
			if stmts and isinstance(stmts[-1], ast.ExprStmt):
				last_expr_stmt = stmts[-1]
				last_expr = last_expr_stmt.expr
				last_name = type(last_expr).__name__
				if last_name == "YieldExpr":
					if value_context:
						stmts.pop()
						result = last_expr.value
					else:
						stmts[-1] = ast.ExprStmt(expr=last_expr.value, loc=getattr(last_expr_stmt, "loc", None))
				elif value_context:
					stmts.pop()
					result = last_expr
			with self._catch_binder_scope(arm.binder) as binder_id:
				arm_block, arm_result = self._lower_value_block(stmts, result)
			catch_loc = Span.from_loc(arm.loc)
			arms.append(
				H.HTryExprArm(
					event_fqn=event_fqn,
					binder=arm.binder,
					block=arm_block,
					result=arm_result,
					loc=catch_loc,
					binder_id=binder_id,
				)
			)

		return H.HTryExpr(
			attempt=self.lower_expr(expr.attempt),
			arms=arms,
			loc=Span.from_loc(getattr(expr, "loc", None)),
		)

	def _visit_expr_MatchExpr(self, expr: ast.MatchExpr) -> H.HExpr:
		return self._lower_match_expr(expr, value_context=True)

	def _lower_match_expr(self, expr: ast.MatchExpr, *, value_context: bool) -> H.HExpr:
		"""
		Lower expression-form `match` into HIR (`HMatchExpr`).

		MVP contract (enforced by the typed checker, not here):
		  - `match` is an expression.
		  - Arms are blocks (`{ ... }`) which may contain statements.
		  - A value-producing arm is represented by a trailing `ExprStmt` in the
		    arm block; the block's "result" is the lowered expression from that
		    trailing statement.
		  - `default` is a keyword arm (`ctor=None`) and must be last.
		  - Patterns are positional-only constructor binders (no named fields).

		This lowering is intentionally structural: it preserves the arm block
		statements (minus an optional trailing `ExprStmt`) and stores the trailing
			expression separately as `HMatchArm.result` so later passes can reason
			about "arm yields a value" without re-walking the block.
			"""
		if not expr.arms:
			raise NotImplementedError("match expression requires at least one arm")

		def _rename_expr(e: H.HExpr, mapping: dict[str, str]) -> H.HExpr:
			"""
			Alpha-rename variable references within an expression.

			This is used for match-arm binder scoping. It renames *uses* of variables
			(HVar and place bases) according to `mapping`. It does not rename binding
			sites (e.g., `let` statement names); block-level renaming handles
			shadowing by adjusting the mapping as it walks statements.
			"""
			if isinstance(e, H.HVar) and e.name in mapping:
				return H.HVar(name=mapping[e.name], binding_id=e.binding_id, loc=getattr(e, "loc", Span()))
			if isinstance(e, H.HPlaceExpr):
				base = e.base
				if isinstance(base, H.HVar) and base.name in mapping:
					base = H.HVar(name=mapping[base.name], binding_id=base.binding_id, loc=getattr(base, "loc", Span()))
				return H.HPlaceExpr(base=base, projections=e.projections, loc=e.loc)
			if isinstance(e, H.HCall):
				return H.HCall(
					fn=_rename_expr(e.fn, mapping),
					args=[_rename_expr(a, mapping) for a in e.args],
					kwargs=[H.HKwArg(name=kw.name, value=_rename_expr(kw.value, mapping), loc=kw.loc) for kw in e.kwargs],
					type_args=getattr(e, "type_args", None),
					origin=e.origin,
					loc=getattr(e, "loc", Span()),
				)
			if isinstance(e, getattr(H, "HInvoke", ())):
				return H.HInvoke(
					callee=_rename_expr(e.callee, mapping),
					args=[_rename_expr(a, mapping) for a in e.args],
					kwargs=[H.HKwArg(name=kw.name, value=_rename_expr(kw.value, mapping), loc=kw.loc) for kw in e.kwargs],
					type_args=getattr(e, "type_args", None),
					loc=getattr(e, "loc", Span()),
				)
			if isinstance(e, H.HMethodCall):
				return H.HMethodCall(
					receiver=_rename_expr(e.receiver, mapping),
					method_name=e.method_name,
					args=[_rename_expr(a, mapping) for a in e.args],
					kwargs=[H.HKwArg(name=kw.name, value=_rename_expr(kw.value, mapping), loc=kw.loc) for kw in e.kwargs],
					type_args=getattr(e, "type_args", None),
					loc=getattr(e, "loc", Span()),
				)
			if isinstance(e, H.HField):
				return H.HField(subject=_rename_expr(e.subject, mapping), name=e.name)
			if isinstance(e, H.HIndex):
				return H.HIndex(subject=_rename_expr(e.subject, mapping), index=_rename_expr(e.index, mapping))
			if isinstance(e, H.HBorrow):
				return replace(e, subject=_rename_expr(e.subject, mapping))
			if hasattr(H, "HMove") and isinstance(e, getattr(H, "HMove")):
				return H.HMove(subject=_rename_expr(e.subject, mapping), loc=e.loc)
			if hasattr(H, "HCopy") and isinstance(e, getattr(H, "HCopy")):
				return H.HCopy(subject=_rename_expr(e.subject, mapping), loc=e.loc)
			if isinstance(e, H.HUnary):
				return H.HUnary(op=e.op, expr=_rename_expr(e.expr, mapping), loc=e.loc)
			if isinstance(e, H.HBinary):
				return H.HBinary(op=e.op, left=_rename_expr(e.left, mapping), right=_rename_expr(e.right, mapping), loc=e.loc)
			if isinstance(e, H.HTernary):
				return H.HTernary(
					cond=_rename_expr(e.cond, mapping),
					then_expr=_rename_expr(e.then_expr, mapping),
					else_expr=_rename_expr(e.else_expr, mapping),
					loc=e.loc,
				)
			if isinstance(e, H.HArrayLiteral):
				return H.HArrayLiteral(elements=[_rename_expr(a, mapping) for a in e.elements], loc=e.loc)
			if hasattr(H, "HMapLiteral") and isinstance(e, getattr(H, "HMapLiteral")):
				return H.HMapLiteral(
					entries=[
						H.HMapEntry(
							key=_rename_expr(entry.key, mapping),
							value=_rename_expr(entry.value, mapping),
						)
						for entry in e.entries
					],
					loc=e.loc,
				)
			if isinstance(e, H.HExceptionInit):
				return H.HExceptionInit(
					event_fqn=e.event_fqn,
					pos_args=[_rename_expr(a, mapping) for a in e.pos_args],
					kw_args=[
						H.HKwArg(name=kw.name, value=_rename_expr(kw.value, mapping), loc=kw.loc)
						for kw in e.kw_args
					],
					loc=e.loc,
				)
			if isinstance(e, H.HFString):
				return H.HFString(
					parts=e.parts,
					holes=[H.HFStringHole(expr=_rename_expr(h.expr, mapping), spec=h.spec, loc=h.loc) for h in e.holes],
					loc=e.loc,
				)
			if isinstance(e, H.HTryExpr):
				renamed_arms: list[H.HTryExprArm] = []
				for arm in e.arms:
					# A catch binder that shadows the match-arm binder name takes
					# precedence inside its handler — drop it from the rename map so
					# its uses are NOT rewritten toward the match binder.
					arm_map = mapping
					if arm.binder is not None and arm.binder in mapping:
						arm_map = {k: v for k, v in mapping.items() if k != arm.binder}
					renamed_block, after_map = _rename_block(arm.block, arm_map)
					renamed_result = _rename_expr(arm.result, after_map) if arm.result is not None else None
					renamed_arms.append(
						H.HTryExprArm(
							event_fqn=arm.event_fqn,
							binder=arm.binder,
							block=renamed_block,
							result=renamed_result,
							loc=arm.loc,
							binder_id=arm.binder_id,
						)
					)
				return H.HTryExpr(attempt=_rename_expr(e.attempt, mapping), arms=renamed_arms, loc=e.loc)
			if isinstance(e, H.HUnsafeExpr):
				renamed_body, after_map = _rename_block(e.body, mapping)
				renamed_result = _rename_expr(e.result, after_map)
				return H.HUnsafeExpr(body=renamed_body, result=renamed_result, loc=e.loc, is_unsafe=e.is_unsafe)
			if isinstance(e, H.HMatchExpr):
				renamed_arms: list[H.HMatchArm] = []
				for arm in e.arms:
					renamed_block, after_map = _rename_block(arm.block, mapping)
					renamed_result = _rename_expr(arm.result, after_map) if arm.result is not None else None
					renamed_arms.append(
						H.HMatchArm(
							ctor=arm.ctor,
							ctor_base=getattr(arm, "ctor_base", None),
							pattern_arg_form=getattr(arm, "pattern_arg_form", "positional"),
							binders=arm.binders,
							binder_is_mutable=getattr(arm, "binder_is_mutable", None),
							binder_fields=getattr(arm, "binder_fields", None),
							binder_field_indices=getattr(arm, "binder_field_indices", []),
							binder_ids=list(getattr(arm, "binder_ids", []) or []),
							block=renamed_block,
							result=renamed_result,
							scalar_literal_kind=getattr(arm, "scalar_literal_kind", None),
							scalar_literal_magnitude=getattr(arm, "scalar_literal_magnitude", None),
							scalar_const_qual_base=getattr(arm, "scalar_const_qual_base", None),
							scalar_const_qual_name=getattr(arm, "scalar_const_qual_name", None),
							scalar_value=getattr(arm, "scalar_value", None),
							loc=arm.loc,
						)
					)
				return H.HMatchExpr(scrutinee=_rename_expr(e.scrutinee, mapping), arms=renamed_arms, loc=e.loc, statement_form=getattr(e, "statement_form", False))
			if isinstance(e, H.HLambda):
				# A lambda constructed inside a match arm must follow
				# the arm-binder alpha-rename for cross-arm name
				# uniqueness in function-scoped HIR locals.  Binding
				# IDs are allocated by `lower_match` itself and seeded
				# into the arm lexical scope BEFORE the arm block is
				# lowered, so `HExplicitCapture.binding_id` and
				# `HVar.binding_id` inside the lambda are already
				# correctly set during initial lowering — this branch
				# only renames the names (the IDs persist through
				# rename) so the user-spelled `worker_tx` becomes
				# `__match_binder_.N_worker_tx` in both the captures
				# clause's `name` and the body's HVar references.
				# Lambda parameters shadow the mapping inside the body
				# (a `| x | => x` lambda must not have its parameter
				# rewritten when the arm binder happens to share the
				# name).
				inner_map = dict(mapping)
				for p in (getattr(e, "params", None) or []):
					p_name = getattr(p, "name", None)
					if p_name is not None:
						inner_map.pop(p_name, None)
				new_explicit_caps = None
				if e.explicit_captures is not None:
					rebuilt_caps: list[H.HExplicitCapture] = []
					for cap in e.explicit_captures:
						cap_new_name = mapping.get(cap.name, cap.name)
						cap_share = getattr(cap, "share_value", None)
						cap_new_share = _rename_expr(cap_share, mapping) if cap_share is not None else None
						rebuilt_caps.append(
							H.HExplicitCapture(
								name=cap_new_name,
								kind=cap.kind,
								binding_id=getattr(cap, "binding_id", None),
								span=getattr(cap, "span", Span()),
								share_value=cap_new_share,
							)
						)
					new_explicit_caps = rebuilt_caps
				new_body_expr = _rename_expr(e.body_expr, inner_map) if e.body_expr is not None else None
				new_body_block = None
				if e.body_block is not None:
					new_body_block, _ = _rename_block(e.body_block, inner_map)
				return H.HLambda(
					params=e.params,
					ret_type=e.ret_type,
					body_expr=new_body_expr,
					body_block=new_body_block,
					explicit_captures=new_explicit_caps,
					declared_nothrow=e.declared_nothrow,
					captures=e.captures,
					span=getattr(e, "span", Span()),
					loc=getattr(e, "loc", None) or Span(),
				)
			if isinstance(e, H.HCast):
				return H.HCast(target_type_expr=e.target_type_expr, value=_rename_expr(e.value, mapping), loc=e.loc)
			if hasattr(H, "HQualifiedMember") and isinstance(e, getattr(H, "HQualifiedMember")):
				return e
			return e

		def _rename_stmt(st: H.HStmt, mapping: dict[str, str]) -> tuple[H.HStmt, dict[str, str]]:
			"""
			Rename variable uses within a statement, returning an updated mapping
			for subsequent statements (to model shadowing by `let`).
			"""
			if isinstance(st, H.HLet):
				new_value = _rename_expr(st.value, mapping)
				next_map = mapping
				if st.name in mapping:
					next_map = dict(mapping)
					next_map.pop(st.name, None)
				return (
					H.HLet(
						name=st.name,
						value=new_value,
						binding_id=st.binding_id,
						declared_type_expr=st.declared_type_expr,
						is_mutable=st.is_mutable,
					),
					next_map,
				)
			if isinstance(st, H.HAssign):
				return (H.HAssign(target=_rename_expr(st.target, mapping), value=_rename_expr(st.value, mapping)), mapping)
			if isinstance(st, H.HAugAssign):
				return (
					H.HAugAssign(target=_rename_expr(st.target, mapping), op=st.op, value=_rename_expr(st.value, mapping), loc=st.loc),
					mapping,
				)
			if isinstance(st, H.HReturn):
				return (H.HReturn(value=_rename_expr(st.value, mapping) if st.value is not None else None), mapping)
			if isinstance(st, H.HThrow):
				return (H.HThrow(value=_rename_expr(st.value, mapping) if st.value is not None else None, bare_name=st.bare_name), mapping)
			if isinstance(st, H.HExprStmt):
				return (H.HExprStmt(expr=_rename_expr(st.expr, mapping)), mapping)
			if isinstance(st, H.HIf):
				then_block, _ = _rename_block(st.then_block, mapping)
				else_block = None
				if st.else_block is not None:
					else_block, _ = _rename_block(st.else_block, mapping)
				return (H.HIf(cond=_rename_expr(st.cond, mapping), then_block=then_block, else_block=else_block), mapping)
			if isinstance(st, H.HLoop):
				body_block, _ = _rename_block(st.body, mapping)
				return (H.HLoop(body=body_block), mapping)
			if isinstance(st, H.HTry):
				# Statement-form try/catch introduces nested scopes; rename binder
				# uses in the try body AND each catch handler.  A catch binder that
				# shadows the match-arm binder name takes precedence inside that
				# handler (drop it from the mapping there).  Lets inside do not leak
				# to following siblings, so the outer mapping is returned unchanged.
				new_body, _ = _rename_block(st.body, mapping)
				new_catches = []
				for c in st.catches:
					c_map = mapping
					if c.binder is not None and c.binder in mapping:
						c_map = {k: v for k, v in mapping.items() if k != c.binder}
					new_block, _ = _rename_block(c.block, c_map)
					new_catches.append(replace(c, block=new_block))
				return (replace(st, body=new_body, catches=new_catches), mapping)
			if isinstance(st, H.HBlock):
				# Bare `{ … }` block introduces a nested scope; rename binder uses
				# inside.  Lets inside do not leak to following siblings.
				new_block, _ = _rename_block(st, mapping)
				return (new_block, mapping)
			if hasattr(H, "HUnsafeBlock") and isinstance(st, getattr(H, "HUnsafeBlock")):
				new_inner, _ = _rename_block(st.block, mapping)
				return (replace(st, block=new_inner), mapping)
			if isinstance(st, H.HAssert):
				# `assert(cond, msg)` — both operands are expressions that may
				# reference the arm binder.
				return (
					replace(
						st,
						cond=_rename_expr(st.cond, mapping),
						msg=_rename_expr(st.msg, mapping) if st.msg is not None else None,
					),
					mapping,
				)
			return (st, mapping)

		def _rename_block(block: H.HBlock, mapping: dict[str, str]) -> tuple[H.HBlock, dict[str, str]]:
			cur = dict(mapping)
			out: list[H.HStmt] = []
			for st in block.statements:
				new_st, cur = _rename_stmt(st, cur)
				out.append(new_st)
			return H.HBlock(statements=out), cur

		arms: list[H.HMatchArm] = []
		for arm in expr.arms:
			# Allocate unique internal names for binders to preserve binder scoping
			# even though HIR locals are function-scoped.
			rename_map: dict[str, str] = {}
			new_binders: list[str] = []
			new_binder_is_mutable: list[bool] = []
			binder_ids: list[H.BindingId] = []
			for b in list(getattr(arm, "binders", []) or []):
				self._match_binder_counter += 1
				internal = match_binder_name(self._match_binder_counter, b)
				rename_map[b] = internal
				new_binders.append(internal)
			binder_is_mutable = list(getattr(arm, "binder_is_mutable", []) or [])
			if binder_is_mutable:
				new_binder_is_mutable = binder_is_mutable

			self._push_scope()
			try:
				for src_name in list(getattr(arm, "binders", []) or []):
					bid = self._alloc_binding(src_name)
					binder_ids.append(bid)

				arm_result: Optional[H.HExpr] = None
				stmts = list(arm.block)
				if stmts and isinstance(stmts[-1], ast.ExprStmt):
					last_expr_stmt = stmts[-1]
					last_expr = last_expr_stmt.expr
					last_name = type(last_expr).__name__
					if last_name == "YieldExpr":
						if value_context:
							stmts.pop()
							arm_result = self.lower_expr(last_expr.value)
						else:
							stmts[-1] = ast.ExprStmt(expr=last_expr.value, loc=getattr(last_expr_stmt, "loc", None))
					elif value_context:
						stmts.pop()
						arm_result = self.lower_expr(last_expr)
				arm_block = self.lower_block(stmts)
			finally:
				self._pop_scope()
			if rename_map:
				arm_block, after_map = _rename_block(arm_block, rename_map)
				if arm_result is not None:
					arm_result = _rename_expr(arm_result, after_map)
			arms.append(
				H.HMatchArm(
					ctor=arm.ctor,
					ctor_base=getattr(arm, "ctor_base", None),
					pattern_arg_form=getattr(arm, "pattern_arg_form", "positional"),
					binders=new_binders,
					binder_is_mutable=new_binder_is_mutable if new_binder_is_mutable else None,
					binder_fields=getattr(arm, "binder_fields", None),
					# Seed positional binder indices structurally so stage2 lowering has a
					# stable mapping even in pipelines that don't run the typed checker.
					#
					# Named binders require schema-aware mapping and are normalized by the
					# typed checker; we leave `binder_field_indices` empty for that form.
					binder_field_indices=(
						list(range(len(new_binders)))
						if new_binders
						and getattr(arm, "pattern_arg_form", "positional") not in ("bare", "paren", "named")
						else []
					),
					binder_ids=binder_ids,
					block=arm_block,
					result=arm_result,
					# Raw scalar-literal pattern data flows through verbatim; the
					# checker validates it and sets `scalar_value`.
					scalar_literal_kind=getattr(arm, "scalar_literal_kind", None),
					scalar_literal_magnitude=getattr(arm, "scalar_literal_magnitude", None),
					# Raw qualified-scalar-const pattern data (`tokens.X`); the checker
					# resolves it through the module path and sets `scalar_value`.
					scalar_const_qual_base=getattr(arm, "scalar_const_qual_base", None),
					scalar_const_qual_name=getattr(arm, "scalar_const_qual_name", None),
					loc=Span.from_loc(arm.loc),
				)
			)

		return H.HMatchExpr(
			scrutinee=self.lower_expr(expr.scrutinee),
			arms=arms,
			loc=Span.from_loc(getattr(expr, "loc", None)),
			statement_form=bool(getattr(expr, "statement_form", False)),
		)

	def _lower_target(self, expr: ast.Expr) -> tuple[H.HExpr, list[H.HStmt]]:
		"""Lower a place that must stay a place, and the temporaries to put in front of its statement."""
		outer_temps, self._receiver_temps = self._receiver_temps, []
		target = self._lower_head(expr)
		temps, self._receiver_temps = self._receiver_temps, outer_temps
		return target, temps

	def _visit_stmt_AssignStmt(self, stmt: ast.AssignStmt) -> H.HStmt:
		target, temps = self._lower_target(stmt.target)
		value = self.lower_expr(stmt.value)
		assign = H.HAssign(target=target, value=value, loc=self._as_span(getattr(stmt, "loc", None)))
		return H.HBlock(statements=[*temps, assign]) if temps else assign

	def _visit_stmt_AugAssignStmt(self, stmt: ast.AugAssignStmt) -> H.HStmt:
		"""
		Lower augmented assignment (`+=`) into a dedicated HIR statement.

		We intentionally *do not* desugar to `x = x + y` here because that would
		duplicate evaluation of the target expression (incorrect for `arr[i]`).
		Stage2 lowering emits a correct read-modify-write sequence for the
		canonicalized place target.
		"""
		target, temps = self._lower_target(stmt.target)
		value = self.lower_expr(stmt.value)
		assign = H.HAugAssign(target=target, op=str(getattr(stmt, "op", "+=")), value=value, loc=Span.from_loc(getattr(stmt, "loc", None)))
		return H.HBlock(statements=[*temps, assign]) if temps else assign

	def _visit_stmt_IfStmt(self, stmt: ast.IfStmt) -> H.HStmt:
		# Iteratively flatten else-if chains. The recursive shape was
		# `_visit_stmt_IfStmt → lower_block(else_block) → lower_stmt →
		# _visit_stmt_IfStmt → ...`, ~4 frames per source `else if`
		# level.  Long chains blow Python's recursion stack at ~2000
		# levels even with the earlier recursion-limit bump (8192).
		#
		# An else-if chain is detected as: an `else_block` list whose only
		# statement is another `IfStmt`. The pure-else terminating block
		# (multi-statement, or a single non-IfStmt) is converted normally
		# via `lower_block` and gets its own scope as before.
		#
		# Scoping note: the recursive version pushed a new scope for each
		# in-chain `else_block` via `lower_block`. Those scopes were always
		# empty (the else_block contains exactly the inner IfStmt and
		# nothing else), so binding-id allocation is identical whether we
		# push them or skip them. The terminating else block IS still
		# lowered via `lower_block` so its scope discipline is preserved.
		chain: list[tuple[ast.Expr, list[ast.Stmt], object]] = []
		tail_else: list[ast.Stmt] | None = None
		current = stmt
		while True:
			chain.append((current.cond, current.then_block, getattr(current, "loc", None)))
			eb = current.else_block
			if not eb:
				tail_else = None
				break
			if len(eb) == 1 and isinstance(eb[0], ast.IfStmt):
				current = eb[0]
				continue
			tail_else = eb
			break

		# Lower each chain level in *forward* (outer-first) order so that
		# `lower_expr(cond)` and `lower_block(then_block)` allocate bindings
		# in the same order the original recursive visitor did. The
		# previous draft lowered innermost-first, which silently reversed
		# binding-id allocation across chain arms — a determinism shift
		# that broke shape parity with the recursive form. The HIf-tree
		# construction below is pure (no binding allocation) so doing it
		# innermost-out after all lowering is complete is safe.
		lowered: list[tuple[H.HExpr, H.HBlock, object]] = []
		for cond_ast, then_ast, loc in chain:
			cond = self.lower_expr(cond_ast)
			then_h = self.lower_block(then_ast)
			lowered.append((cond, then_h, loc))

		# Tail else block comes last in the recursive lowering order too:
		# the recursive form descended into each chain level's else_block
		# (which held the next inner IfStmt) before reaching the
		# terminating block at the bottom of the chain.
		if tail_else is None:
			else_h: H.HBlock | None = None
		else:
			else_h = self.lower_block(tail_else)

		# Construction phase: build HIf nodes innermost out using the
		# already-lowered components. No binding allocation happens here.
		result: H.HIf | None = None
		for cond, then_h, loc in reversed(lowered):
			result = H.HIf(
				cond=cond,
				then_block=then_h,
				else_block=else_h,
				loc=self._as_span(loc),
			)
			# The just-built HIf becomes the (single statement of the) else
			# block for the next outer level. Wrap it in an HBlock so the
			# HIR shape matches what the recursive version produced for an
			# else-if chain.
			else_h = H.HBlock(statements=[result])
		assert result is not None  # chain is non-empty by construction
		return result

	def _visit_stmt_BlockStmt(self, stmt: ast.BlockStmt) -> H.HStmt:
		body = getattr(stmt, "body", None)
		return self.lower_block(body if body is not None else stmt.block)

	def _visit_stmt_UnsafeBlockStmt(self, stmt: ast.UnsafeBlockStmt) -> H.HStmt:
		return H.HUnsafeBlock(block=self.lower_block(stmt.body))

	def _visit_expr_UnsafeExpr(self, expr: ast.UnsafeExpr) -> H.HExpr:
		stmts = list(expr.body)
		result = stmts.pop().expr if stmts and isinstance(stmts[-1], ast.ExprStmt) else None
		body, result_expr = self._lower_value_block(stmts, result)
		if result_expr is None:
			result_expr = H.HLiteralInt(value=0, loc=Span())
		return H.HUnsafeExpr(body=body, result=result_expr, loc=self._as_span(getattr(expr, "loc", None)))

	def _visit_stmt_TryStmt(self, stmt: ast.TryStmt) -> H.HStmt:
		"""
		Lower statement-form try/catch with multiple arms into HTry + HCatchArm.

		  try { body }
		  catch EventName(e) { handler }
		  catch (e) { handler }
		  catch { handler }

		Arms are preserved in source order.
		"""
		body_block = self.lower_block(stmt.body)
		catch_arms: list[H.HCatchArm] = []
		for arm in stmt.catches:
			event_name = arm.event
			event_fqn = self._resolve_event_fqn(event_name) if event_name is not None else None
			with self._catch_binder_scope(arm.binder) as binder_id:
				handler_block = self.lower_block(arm.block)
			catch_loc = Span.from_loc(arm.loc)
			catch_arms.append(H.HCatchArm(event_fqn=event_fqn, binder=arm.binder, block=handler_block, loc=catch_loc, binder_id=binder_id))

		return H.HTry(body=body_block, catches=catch_arms)

	def _lower_trycatch_expr_stmt(self, expr: ast.TryCatchExpr) -> H.HStmt:
		"""
		Lower expression-form try/catch used as a statement into HTry.

		The attempt expression is lowered as an expression statement inside the
		try body; catch arms are lowered identically to statement-form try.
		"""
		body_block = H.HBlock(statements=[H.HExprStmt(expr=self.lower_expr(expr.attempt))])
		if not expr.catch_arms:
			raise NotImplementedError("try/catch requires at least one catch arm")

		catch_arms: list[H.HCatchArm] = []
		for arm in expr.catch_arms:
			event_fqn = self._resolve_event_fqn(arm.event) if arm.event is not None else None
			with self._catch_binder_scope(arm.binder) as binder_id:
				handler_block = self.lower_block(arm.block)
			catch_loc = Span.from_loc(arm.loc)
			catch_arms.append(H.HCatchArm(event_fqn=event_fqn, binder=arm.binder, block=handler_block, loc=catch_loc, binder_id=binder_id))

		return H.HTry(body=body_block, catches=catch_arms)

	def _visit_stmt_WhileStmt(self, stmt: ast.WhileStmt) -> H.HStmt:
		"""
		Desugar:
		  while cond { body }

		into:
		  loop {
		    if cond { body } else { break }
		  }
		so HIR only needs HLoop/HIf/HBreak, and MIR reuses existing lowering.
		"""
		cond_hir = self.lower_expr(stmt.cond)
		then_block = self.lower_block(stmt.body)
		else_block = H.HBlock(statements=[H.HBreak()])
		if_stmt = H.HIf(cond=cond_hir, then_block=then_block, else_block=else_block)
		loop_body = H.HBlock(statements=[if_stmt])
		return H.HLoop(body=loop_body)

	@staticmethod
	def _is_projected_place(expr: H.HExpr) -> bool:
		"""True for a field / index chain rooted at a binding (`h.items`, `rows[i].cells`)."""
		if not isinstance(expr, (H.HField, H.HIndex)):
			return False
		while isinstance(expr, (H.HField, H.HIndex)):
			expr = expr.subject
		return isinstance(expr, H.HVar)

	def _visit_stmt_ForStmt(self, stmt: ast.ForStmt) -> H.HStmt:
		"""
		Desugar:
		  for iter_var in iterable { body }

		into the iterator protocol using `match` + `Optional<T>`:
		  let __for_iterable = iterable
		  var __for_iter = __for_iterable.iter()
		  loop {
		    match __for_iter.next() {
		      Some(iter_var) => { body }
		      default => { break }
		    }
		  }

		Notes:
		  - iter_var is currently an identifier (pattern support can be added later).
		  - iterable expression is evaluated exactly once.
		"""
		# 1) Evaluate iterable once and bind if needed. Default is borrow-iteration; move is explicit.
		iterable_expr, receiver_temps = self._lower_target(stmt.iterable)
		iterable_is_move = bool(hasattr(H, "HMove") and isinstance(iterable_expr, getattr(H, "HMove")))
		iterable_is_borrow = isinstance(iterable_expr, H.HBorrow)
		iterable_borrow_mut = iterable_expr.is_mut if iterable_is_borrow else False
		base_expr = iterable_expr
		if iterable_is_move and hasattr(H, "HMove"):
			base_expr = iterable_expr.subject
		elif iterable_is_borrow:
			base_expr = iterable_expr.subject
		iterable_name: str | None = None
		iterable_bid: int | None = None
		iterable_let: H.HLet | None = None
		if isinstance(base_expr, H.HVar):
			iterable_name = base_expr.name
			iterable_bid = base_expr.binding_id
		elif not iterable_is_move and self._is_projected_place(base_expr):
			# `for x in h.items` borrows the field in place, like `for x in v` on
			# a local.  A temp would bind the field by value instead.
			pass
		else:
			iterable_name = self._fresh_temp("__for_iterable")
			iterable_bid = self._alloc_binding(iterable_name)
			# Mutable so the for_iter resolver may move this compiler-owned temp
			# into `iter()` for a non-Copy by-value `Iterable` (the borrow path
			# ignores mutability).
			iterable_let = H.HLet(name=iterable_name, value=base_expr, binding_id=iterable_bid, is_mutable=True)

		# 2) Build iterator: __for_iter = std.iter.Iterable.iter(__for_iterable)
		iter_name = self._fresh_temp("__for_iter")
		iter_bid = self._alloc_binding(iter_name)
		iter_trait = ast.TypeNameRef(name="Iterable", module_id="std.iter")
		iter_arg = base_expr if iterable_name is None else H.HVar(iterable_name, binding_id=iterable_bid)
		if iterable_is_move and hasattr(H, "HMove"):
			iter_arg = H.HMove(
				subject=iter_arg,
				loc=getattr(stmt, "loc", None) or Span(),
				is_implicit=True,
			)
		elif iterable_is_borrow:
			iter_arg = H.HBorrow(subject=iter_arg, is_mut=iterable_borrow_mut)
		else:
			# Default: shared IMPLICIT borrow (`for x in v`).  Correct for
			# borrow-iteration (`Iterable for &Src`); `for_iter_implicit_borrow`
			# authorizes central receiver selection to convert it to by-value by
			# reading the underlying binding (Copy -> bare fresh read, ConstShare ->
			# implicit const_share on that read) when only a by-value `Iterable for
			# Src` matches.  `for_iter_owned_temp` (set only
			# for a freshly-bound rvalue source) additionally authorizes a MOVE for a
			# NON-Copy by-value `Iterable` — never consuming a user's bound local.
			# A projected place (`h.items`) has no temp and is never moved from.
			# A source-written `for x in &v` takes the `iterable_is_borrow` branch
			# above and carries NEITHER flag, so it stays borrow-mode.
			iter_arg = H.HBorrow(subject=iter_arg, is_mut=False, for_iter_owned_temp=(iterable_let is not None), for_iter_implicit_borrow=True)
		iter_call = H.HCall(
			fn=H.HQualifiedMember(base_type_expr=iter_trait, member="iter"),
			args=[iter_arg],
			origin="for_iter",
		)
		iter_let = H.HLet(name=iter_name, value=iter_call, binding_id=iter_bid, is_mutable=True)

		# 3) In loop: match std.iter.SinglePassIterator.next(__for_iter) { ... }
		next_trait = ast.TypeNameRef(name="SinglePassIterator", module_id="std.iter")
		iter_arg = H.HVar(iter_name, binding_id=iter_bid)
		iter_arg = H.HBorrow(subject=iter_arg, is_mut=True)
		next_call = H.HCall(
			fn=H.HQualifiedMember(base_type_expr=next_trait, member="next"),
			args=[iter_arg],
			origin="for_next",
		)
		# Decide the binder shape BEFORE lowering the body so the binder
		# binding ID is in scope for any nested lambda capture-list /
		# body reference inside `stmt.body`.  Mirrors the
		# `lower_match` discipline: push a fresh scope, allocate the
		# arm binder IDs, THEN lower the arm block.  Without this,
		# `for item in xs { val cb = callback0(| | captures(move item)
		# ... => item); ... }` would lower with `item` invisible to
		# the lambda, repeating the match-arm capture LANGUAGE_BUG in
		# desugared-loop shape.
		binder_name = stmt.iter_var
		typed_iter = getattr(stmt, "iter_var_type", None) is not None
		binder_mut_flags: list[bool] | None = None
		if bool(getattr(stmt, "iter_var_mutable", False)) and not typed_iter:
			binder_mut_flags = [True]
		decl_let: H.HLet | None = None
		if typed_iter:
			binder_name = self._fresh_temp("__for_item")
			binder_mut_flags = [False]
		binder_ids: list[H.BindingId] = []
		self._push_scope()
		try:
			binder_bid = self._alloc_binding(binder_name)
			binder_ids.append(binder_bid)
			if typed_iter:
				decl_bid = self._alloc_binding(stmt.iter_var)
				decl_let = H.HLet(
					name=stmt.iter_var,
					value=H.HVar(binder_name, binding_id=binder_bid),
					declared_type_expr=getattr(stmt, "iter_var_type", None),
					binding_id=decl_bid,
					is_mutable=bool(getattr(stmt, "iter_var_mutable", False)),
					loc=self._as_span(getattr(stmt, "loc", None)),
				)
			body_block = self.lower_block(stmt.body)
			if decl_let is not None:
				body_block = H.HBlock(statements=[decl_let, *body_block.statements])
		finally:
			self._pop_scope()
		arms: list[H.HMatchArm] = [
			# `for` desugaring matches `Optional<T>::Some(value: T)` positionally,
			# so the single binder always maps to field index 0.
			H.HMatchArm(ctor="Some", ctor_base=None, binders=[binder_name], binder_ids=binder_ids, binder_field_indices=[0], block=body_block, result=None, binder_is_mutable=binder_mut_flags),
			H.HMatchArm(ctor=None, ctor_base=None, binders=[], block=H.HBlock(statements=[H.HBreak()]), result=None),
		]
		# for-loop desugaring: the synthetic match drives iteration by side effect —
		# its arms bind/break, they never yield a value.  It is statement-form, so it
		# must not be value-typed (would raise a spurious E-MATCH-NO-VALUE).
		match_expr = H.HMatchExpr(scrutinee=next_call, arms=arms, statement_form=True)
		loop_body = H.HBlock(statements=[H.HExprStmt(expr=match_expr)])
		loop_stmt = H.HLoop(body=loop_body)

		# 7) Wrap iterable/iter bindings in a block to scope them.
		stmts: list[H.HStmt] = receiver_temps
		if iterable_let is not None:
			stmts.append(iterable_let)
		stmts.extend([iter_let, loop_stmt])
		return H.HBlock(statements=stmts)

	def _visit_stmt_ForCountStmt(self, stmt: ast.ForCountStmt) -> H.HStmt:
		"""
		Desugar counted loop:
		  for init; cond; step { body }
		  for (init?; cond?; step?) { body }      // C-style, all optional

		As:
		  {
		    init?
		    var __for_first = true
		    loop {
		      if __for_first { __for_first = false } else { step? }
		      if cond? { body } else { break }    // cond default = true
		    }
		  }

		Continue: jumps to loop header, runs step before next cond check.
		Break: exits loop immediately, skipping step.
		Init binding is scoped to the desugared block (visible in cond/step/body
		but not after the loop).
		"""
		has_init = stmt.init_name is not None and stmt.init_value is not None
		has_step = stmt.step is not None
		has_cond = stmt.cond is not None
		cond_expr_node = stmt.cond
		self._push_scope()
		try:
			block_stmts: list[H.HStmt] = []
			if has_init:
				init_bid = self._alloc_binding(stmt.init_name)
				init_let = H.HLet(
					name=stmt.init_name,
					value=self.lower_expr(stmt.init_value),
					declared_type_expr=getattr(stmt, "init_type", None),
					binding_id=init_bid,
					is_mutable=bool(getattr(stmt, "init_mutable", False)),
					loc=self._as_span(getattr(stmt, "loc", None)),
				)
				block_stmts.append(init_let)
			loop_body_stmts: list[H.HStmt] = []
			if has_step:
				first_name = self._fresh_temp("__for_first")
				first_bid = self._alloc_binding(first_name)
				first_let = H.HLet(
					name=first_name,
					value=H.HLiteralBool(True),
					declared_type_expr=None,
					binding_id=first_bid,
					is_mutable=True,
					loc=self._as_span(getattr(stmt, "loc", None)),
				)
				block_stmts.append(first_let)
				first_cond = H.HVar(first_name, binding_id=first_bid)
				clear_first = H.HAssign(target=H.HVar(first_name, binding_id=first_bid), value=H.HLiteralBool(False))
				step_stmt = self.lower_stmt(stmt.step)
				step_gate = H.HIf(
					cond=first_cond,
					then_block=H.HBlock(statements=[clear_first]),
					else_block=H.HBlock(statements=[step_stmt]),
				)
				loop_body_stmts.append(step_gate)
			body_block = self.lower_block(stmt.body)
			if has_cond:
				cond_lowered = self.lower_expr(cond_expr_node)
				cond_gate = H.HIf(
					cond=cond_lowered,
					then_block=body_block,
					else_block=H.HBlock(statements=[H.HBreak()]),
				)
				loop_body_stmts.append(cond_gate)
			else:
				# No condition: body always runs (until break).
				loop_body_stmts.extend(body_block.statements)
			loop_stmt = H.HLoop(body=H.HBlock(statements=loop_body_stmts))
			block_stmts.append(loop_stmt)
			return H.HBlock(statements=block_stmts)
		finally:
			self._pop_scope()

	def _visit_stmt_BreakStmt(self, stmt: ast.BreakStmt) -> H.HStmt:
		return H.HBreak()

	def _visit_stmt_ContinueStmt(self, stmt: ast.ContinueStmt) -> H.HStmt:
		return H.HContinue()

	def _visit_stmt_ThrowStmt(self, stmt: ast.ThrowStmt) -> H.HStmt:
		"""Lower throw statement to HThrow; semantics are implemented in later stages."""
		value_h = self.lower_expr(stmt.value)
		# `throw e` consumes the thrown value.  A bare local read is an
		# IMPLICIT MOVE (matching `return e` / by-value-argument consume
		# semantics), so the user does not have to write `throw move e`.
		# Wrapping in HMove makes the move real in the HIR — value-position
		# Copy checks see a move (not a copy), the borrow checker marks the
		# local consumed, and lowering emits a move-out (zero-back) so the
		# value is dropped exactly once.  Inline constructors (HExceptionInit)
		# and other rvalues are already owned and need no wrapper.
		#
		# Types are not known here.  `bare_name` lets the type checker undo the
		# wrap for a Copy error, whose bare read duplicates instead (spec §4.1).
		bare_name = isinstance(value_h, H.HVar)
		if bare_name:
			value_h = H.HMove(subject=value_h, loc=getattr(stmt, "loc", None) or Span())
		return H.HThrow(value=value_h, bare_name=bare_name)

	def _visit_stmt_RaiseStmt(self, stmt: ast.RaiseStmt) -> H.HStmt:
		raise NotImplementedError("Raise lowering not implemented yet")

	def _visit_stmt_RethrowStmt(self, stmt: ast.RethrowStmt) -> H.HStmt:
		return H.HRethrow(loc=getattr(stmt, "loc", Span()))


__all__ = ["AstToHIR"]
