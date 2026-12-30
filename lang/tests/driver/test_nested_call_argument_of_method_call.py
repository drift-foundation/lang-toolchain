# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A call that is an argument of a method call (`xs.push(f(| | => ..))`).

LANGUAGE_BUG: such a call was typed "later, against the parameter type" when it
could not be tried out (it contains a lambda, a match, a block, or a variable
bound to a lambda).  Built-in array methods never typed it again, so the raw
lambda reached MIR lowering (`No MIR lowering for expr HLambda`), and the last
typing of a method argument used the type of the parameter BEFORE its own: the
receiver type for the first argument.

The rule pinned here: a call is typed as an argument of a method exactly as it
is typed as an argument of a free function.  In particular the parameter type
does not supply type arguments (`test_type_arguments_do_not_come_from_*`).  What
it does supply is the type of an unqualified variant constructor (spec 10.3) and
of an empty literal; if it cannot, that is reported before lowering.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]

PRELUDE = """module main;

import std.core as core;
import std.concurrent as conc;
import std.containers as containers;
import std.sync as sync;

struct Box<T> { v: T }
struct H { n: Int }
interface Sink { fn put(self: &Self, x: Int) nothrow -> Int; }

fn call0<T>(var f: core.Callback0<T>) nothrow -> T { return f.call(); }
fn call1<U>(x: Int, var f: core.Callback1<Int, U>) nothrow -> U { return f.call(x); }
fn plain(var f: core.Callback0<Int>) nothrow -> Int { return f.call(); }
fn bounded<F>(f: F) nothrow -> Int require F is core.Fn0<Int> { return f.call(); }
fn ident<T>(var x: T) nothrow -> T { return move x; }
fn empty<T>() nothrow -> Optional<T> { return Optional::None(); }
fn from_cb<T>(var f: core.Callback0<Int>) nothrow -> Optional<T> { return Optional::None(); }
fn seven() nothrow -> Int { return 7; }
fn same(x: Int) nothrow -> Int { return x; }
fn take(x: Optional<Int>) nothrow -> Int { return 0; }
fn get(x: Optional<Int>) nothrow -> Int { return match x { Some(v) => { v }, None() => { 0 - 1 } }; }

implement Sink for H { fn put(self: &H, x: Int) nothrow -> Int { return self.n + x; } }
implement H {
	pub fn add(self: &H, x: Int) nothrow -> Int { return self.n + x; }
	pub fn two(self: &H, a: Int, b: String) nothrow -> Int { return a + b.byte_length(); }
	pub fn addg<T>(self: &H, var x: T) nothrow -> T { return move x; }
	pub fn take(self: &H, x: Optional<Int>) nothrow -> Int { return 0; }
	pub fn pair(self: &H, a: Optional<Int>, b: Optional<Int>) nothrow -> Int { return get(a) * 10 + get(b); }
	pub fn mix(self: &H, a: Int, b: Optional<Int>) nothrow -> Int { return a * 10 + get(b); }
}
implement<T> Box<T> {
	pub fn put(self: &mut Box<T>, var x: T) nothrow -> Void { self.v = move x; }
}
"""


def _compile(tmp_path: Path, body: str) -> tuple[subprocess.CompletedProcess, Path]:
	src = tmp_path / "main.drift"
	src.write_text(PRELUDE + body, encoding="utf-8")
	out = tmp_path / "bin"
	res = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out)], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	return res, out


def _run_cases(tmp_path: Path, cases: list[str], functions: str = "") -> None:
	"""Each case is the body of a function that returns 0 on success; the
	program returns the number of the first case that does not."""
	fns = "".join(f"fn case{i}() nothrow -> Int {{\n\t{body}\n}}\n" for i, body in enumerate(cases, 1))
	calls = "".join(f"\tif case{i}() != 0 {{ return {i}; }}\n" for i in range(1, len(cases) + 1))
	res, out = _compile(tmp_path, f"{functions}{fns}pub fn main() nothrow -> Int {{\n{calls}\treturn 0;\n}}\n")
	assert res.returncode == 0, (res.stdout + res.stderr)[-3000:]
	run = subprocess.run([str(out)], capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert run.returncode == 0, f"failing case or crash: {run.returncode}: {cases[run.returncode - 1] if 0 < run.returncode <= len(cases) else ''}\n{run.stderr[:800]}"


def test_spawned_lambda_pushed_into_array(tmp_path: Path) -> None:
	"""The reported program."""
	_run_cases(tmp_path, ["""var vts: Array<conc.VirtualThread<Int> > = [];
	vts.push(conc.spawn(| | nothrow => {
		return 7;
	}));
	match vts[0].join() {
		core.Result::Ok(v) => { return v - 7; },
		core.Result::Err(_) => { return 1; }
	}"""])


def test_builtin_array_methods(tmp_path: Path) -> None:
	_run_cases(tmp_path, [
		"var xs: Array<Int> = []; xs.push(call0(| | nothrow => { return 7; })); return xs[0] - 7;",
		"var xs: Array<Int> = []; xs.push(plain(| | nothrow => { return 7; })); return xs[0] - 7;",
		"var xs: Array<Int> = []; val k = 7; xs.push(bounded(| | captures(&k) nothrow => { return *k; })); return xs[0] - 7;",
		"var xs: Array<Int> = []; xs.push(call1(6, |x: Int| nothrow => { return x + 1; })); return xs[0] - 7;",
		"var xs = [1, 2]; xs.insert(call0(| | nothrow => { return 1; }), call0(| | nothrow => { return 7; })); return xs[1] - 7;",
		"var xs = [1, 2]; xs.set(call0(| | nothrow => { return 1; }), call0(| | nothrow => { return 7; })); return xs[1] - 7;",
		"var xs = [1, 7]; return xs.remove(call0(| | nothrow => { return 1; })) - 7;",
		'val s = "abc" + "d"; var xs: Array<String> = []; xs.push(call0(| | captures(copy s) nothrow => { return copy s; })); return xs[0].byte_length() - 4;',
		"var xs: Array<Box<Int> > = []; xs.push(Box(v = call0(| | nothrow => { return 7; }))); return xs[0].v - 7;",
		"var xs: Array<Optional<Int> > = []; xs.push(Optional::Some(call0(| | nothrow => { return 7; }))); match xs[0] { Some(v) => { return v - 7; }, None() => { return 1; } }",
		# Not a lambda, but not tried out either.
		"var xs: Array<Int> = []; xs.push(ident(match 1 { 1 => { 7 }, default => { 8 } })); return xs[0] - 7;",
		# The immediate lambda is typed against the element, not the array.
		"var xs = [1, 2, 3]; xs.push((| | nothrow => { return 4; })()); xs.push((| | nothrow -> Int => { return 5; })()); return xs[3] + xs[4] - 9;",
		# An argument that does take its type from the parameter.
		"var xs: Array<Array<Int> > = []; xs.push([]); xs.insert(0, []); xs.set(0, []); return xs.len - 2;",
		"var xs: Array<containers.HashMap<Int, Int> > = []; xs.push({:}); xs.insert(0, {:}); xs.set(0, {:}); return xs.len - 2;",
	])


def test_other_method_calls(tmp_path: Path) -> None:
	_run_cases(tmp_path, [
		"val h = H(n = 0); return h.add(call0(| | nothrow => { return 7; })) - 7;",
		"val h = H(n = 0); return h.add(plain(| | nothrow => { return 7; })) - 7;",
		'val h = H(n = 0); return h.two(call0(| | nothrow => { return 7; }), call0(| | nothrow => { return "ab"; })) - 9;',
		"val h = H(n = 0); return h.add(h.add(call0(| | nothrow => { return 7; }))) - 7;",
		"val h = H(n = 0); return h.addg(ident(call0(| | nothrow => { return 7; }))) - 7;",
		"val h = H(n = 0); return h.add(call0(| | nothrow => { val k = H(n = 1); return k.add(call0(| | nothrow => { return 6; })); })) - 7;",
		"val k = 7; val h = H(n = 0); return h.add(bounded(| | captures(&k) nothrow => { return *k; })) - 7;",
		"var b = Box(v = 1); b.put(call0(| | nothrow => { return 7; })); return b.v - 7;",
		"var m = containers.hash_map<type Int, Int>(); m.insert(1, call0(| | nothrow => { return 7; })); return m.len() - 1;",
		"val s: Sink = H(n = 0); return s.put(call0(| | nothrow => { return 7; })) - 7;",
		"val f = same; return f.call(call0(| | nothrow => { return 7; })) - 7;",
		"val c: core.Callback1<Int, Int> = |x: Int| nothrow => { return x; }; return c.call(call0(| | nothrow => { return 7; })) - 7;",
	])


def test_unqualified_constructor_takes_its_type_from_the_parameter(tmp_path: Path) -> None:
	_run_cases(tmp_path, [
		"val h = H(n = 0); val x: Optional<Int> = Some(1); return h.pair(x, Some(7)) - 17;",
		"val h = H(n = 0); val x: Optional<Int> = Some(1); return h.pair(x, Some(call0(| | nothrow => { return 7; }))) - 17;",
		"val h = H(n = 0); return h.pair(Some(call0(| | nothrow => { return 1; })), Some(7)) - 17;",
		"val h = H(n = 0); return h.pair(None(), Some(7)) + 3;",
		# The two parameter types differ.
		"val h = H(n = 0); return h.mix(1, Some(7)) - 17;",
		"val h = H(n = 0); return h.mix(call0(| | nothrow => { return 1; }), Some(call0(| | nothrow => { return 7; }))) - 17;",
		"var xs: Array<Optional<Int> > = []; xs.push(Some(7)); return get(xs[0]) - 7;",
		"var xs: Array<Optional<Int> > = []; xs.push(Some(call0(| | nothrow => { return 7; }))); return get(xs[0]) - 7;",
		"var xs: Array<Optional<Int> > = []; xs.push(None()); xs.insert(0, Some(call0(| | nothrow => { return 7; }))); xs.set(1, Some(call0(seven))); return get(xs[0]) + get(xs[1]) - 14;",
		"var xs: Array<Optional<Int> > = []; push_some(xs, 7); return get(xs[0]) - 7;",
	], "fn push_some<T>(xs: &mut Array<Optional<T> >, var x: T) nothrow -> Void { xs.push(Some(move x)); }\n")


def test_unqualified_constructor_without_a_variant_parameter_is_reported(tmp_path: Path) -> None:
	args = ["Some(7)", "None()", "Some(call0(| | nothrow => { return 7; }))"]
	body = "".join(f"\txs.push({a});\n\txs.insert(0, {a});\n\txs.set(0, {a});\n" for a in args)
	res, _ = _compile(tmp_path, f"pub fn main() nothrow -> Int {{\n\tvar xs: Array<Int> = [];\n{body}\treturn 0;\n}}\n")
	text = res.stdout + res.stderr
	assert res.returncode != 0
	assert "Traceback" not in text and "MIR" not in text, text[-3000:]
	assert text.count("E-CTOR-EXPECTED-TYPE: constructor calls require an expected variant type") == 9, text[-3000:]


def test_lambda_as_constructor_payload_is_reported(tmp_path: Path) -> None:
	"""A payload is not converted to a callback, so a lambda there has the wrong
	type.  A capturing one has no type at all; it went on to lowering as it was."""
	capturing = "| | captures(copy k) nothrow => { return k; }"
	plain = "| | nothrow => { return 7; }"
	calls = [
		f"xs.push(Some({capturing}));", f"xs.insert(0, Some({capturing}));", f"xs.set(0, Some(value = {capturing}));", f"h.take(Some({capturing}));",
		f"xs.push(Optional::Some({capturing}));", f"val a: Optional<Int> = Some({capturing});", f"val b: Optional<Int> = Optional<Int>::Some({capturing});",
		f"cs.push(Some({capturing}));", f"xs.push(Some({plain}));", f"cs.push(Some({plain}));", "cs.push(Some(seven));",
	]
	lines = ["val k = 7;", "val h = H(n = 0);", "var xs: Array<Optional<Int> > = [];", "var cs: Array<Optional<core.Callback0<Int> > > = [];"] + calls
	res, _ = _compile(tmp_path, "pub fn main() nothrow -> Int {\n" + "".join(f"\t{l}\n" for l in lines) + "\treturn 0;\n}\n")
	text = res.stdout + res.stderr
	assert res.returncode != 0
	assert "Traceback" not in text and "MIR" not in text and "LLVM" not in text, text[-3000:]
	source = (tmp_path / "main.drift").read_text(encoding="utf-8").splitlines()
	for call in calls:
		line = next(i for i, l in enumerate(source, 1) if l.strip() == call)
		# A qualified constructor also reports that nothing gives it its `T`.
		assert text.count(f"main.drift:{line}:") == (2 if "push(Optional::" in call else 1), (call, text[-3000:])
	assert text.count("payload type mismatch (have capturing lambda, expected ") == 8, text[-3000:]


def test_callback_as_constructor_payload(tmp_path: Path) -> None:
	_run_cases(tmp_path, ["""val k = 7; var cs: Array<Optional<core.Callback0<Int> > > = [];
	cs.push(Some(core.callback0(| | captures(copy k) nothrow => { return k; })));
	match cs.pop() { Some(o) => { match o { Some(f) => { return f.call() - 7; }, None() => { return 1; } } }, None() => { return 2; } }"""])


def test_function_named_like_a_constructor_is_called(tmp_path: Path) -> None:
	"""Typing the call again against the parameter does not turn it into the
	constructor: 8, not 7."""
	_run_cases(tmp_path, [
		"var xs: Array<Optional<Int> > = []; xs.push(Some(7)); return get(xs[0]) - 8;",
		"var xs: Array<Optional<Int> > = []; xs.push(Optional<Int>::None()); xs.insert(0, Some(7)); xs.set(1, Some(7)); return get(xs[0]) + get(xs[1]) - 16;",
		"val h = H(n = 0); return h.mix(1, Some(7)) - 18;",
		"val h = H(n = 0); return h.pair(Some(7), Some(7)) - 88;",
		"val h = H(n = 0); return h.pair(Some(call0(| | nothrow => { return 7; })), Some(call0(seven))) - 88;",
		"return get(Some(7)) - 8;",
		# The payload of a constructor that does take its type from the parameter.
		"var xs: Array<Outer> = []; xs.push(Wrap(Some(7))); match xs.pop() { Some(o) => { match o { Wrap(v) => { return get(v) - 8; }, Nothing() => { return 1; } } }, None() => { return 2; } }",
	], "variant Outer { Wrap(v: Optional<Int>), Nothing }\nfn Some(x: Int) nothrow -> Optional<Int> { return Optional::Some(x + 1); }\n")


NAMED_FIELDS = """variant Pair { P(x: Int, y: Int), Nothing }
struct S { a: Int, b: Int }
struct G<T> { a: T, b: T }
fn next(n: &sync.AtomicInt) nothrow -> Int { return n.fetch_add(1, sync.MemoryOrder::AcqRel()) + 1; }
fn read(p: Pair) nothrow -> Int { return match p { P(x, y) => { x * 10 + y }, Nothing() => { 0 } }; }
fn read_s(s: S) nothrow -> Int { return s.a * 10 + s.b; }
fn swap<T>(var a: T, var b: T) nothrow -> G<T> { return G(b = move b, a = move a); }
implement H {
	pub fn read(self: &H, p: Pair) nothrow -> Int { return read(p); }
	pub fn read_s(self: &H, s: S) nothrow -> Int { return s.a * 10 + s.b; }
	pub fn read_g(self: &H, var g: G<Int>) nothrow -> Int { return g.a * 10 + g.b; }
}
"""


def test_named_fields_out_of_order(tmp_path: Path) -> None:
	"""Typing a constructor again keeps the names: x = 1, y = 7 is 17, not 71.
	The values are evaluated in the order they are written."""
	_run_cases(tmp_path, [
		"val h = H(n = 0); return h.read(P(y = 7, x = 1)) - 17;",
		"val h = H(n = 0); return h.read(P(y = call0(| | nothrow => { return 7; }), x = 1)) - 17;",
		"val h = H(n = 0); return h.read(P(y = 7, x = call0(| | nothrow => { return 1; }))) - 17;",
		"val h = H(n = 0); return h.read(Pair::P(y = 7, x = 1)) - 17;",
		"val h = H(n = 0); var n = sync.atomic_int(0); return h.read(P(y = next(n), x = next(n))) - 21;",
		"var ps: Array<Pair> = []; ps.push(P(y = 7, x = 1)); ps.insert(0, P(y = 8, x = 2)); ps.set(1, P(y = 9, x = 3)); match ps.pop() { Some(p) => { return read(p) - 39; }, None() => { return 1; } }",
		"return read(Pair::P(y = 7, x = 1)) - 17;",
		"val p: Pair = P(y = 7, x = 1); return read(p) - 17;",
		# A struct lost the names in the same way.
		"val h = H(n = 0); return h.read_s(S(b = 7, a = 1)) - 17;",
		"return read_s(S(b = 7, a = 1)) - 17;",
		"val h = H(n = 0); return h.read_g(G(b = 7, a = 1)) - 17;",
		"var ss: Array<S> = []; ss.push(S(b = call0(| | nothrow => { return 7; }), a = 1)); return ss[0].a * 10 + ss[0].b - 17;",
		"val g = swap(1, 7); return g.a * 10 + g.b - 17;",
	], NAMED_FIELDS)


@pytest.mark.parametrize("payload", [
	"flag ? (| | captures(copy k) nothrow => { return k; }) : 0",
	"flag ? 0 : (| | captures(copy k) nothrow => { return k; })",
	"flag ? (flag ? (| | captures(copy k) nothrow => { return k; }) : 0) : 0",
	"flag ? (| | captures(copy k) nothrow => { return k; }) : (| | captures(copy k) nothrow => { return k; })",
	"match k { 7 => { (| | captures(copy k) nothrow => { return k; }) }, default => { 0 } }",
])
@pytest.mark.parametrize("call", ["xs.push(Some({}));", "h.take(Some({}));", "xs.push(Optional<Int>::Some({}));", "val a: Optional<Int> = Some({});"])
def test_untyped_payload_is_reported(tmp_path: Path, payload: str, call: str) -> None:
	"""One program for each: nothing else stops it before lowering."""
	res, _ = _compile(tmp_path, f"fn run(flag: Bool) nothrow -> Int {{\n\tval k = 7;\n\tval h = H(n = 0);\n\tvar xs: Array<Optional<Int> > = [];\n\t{call.format(payload)}\n\treturn 0;\n}}\npub fn main() nothrow -> Int {{ return run(true); }}\n")
	text = res.stdout + res.stderr
	assert res.returncode != 0
	assert "Traceback" not in text and "MIR" not in text and "LLVM" not in text, text[-3000:]
	source = (tmp_path / "main.drift").read_text(encoding="utf-8").splitlines()
	line = next(i for i, l in enumerate(source, 1) if l.strip() == call.format(payload))
	assert f"main.drift:{line}:" in text, text[-3000:]


def test_conditional_payload(tmp_path: Path) -> None:
	_run_cases(tmp_path, [
		"val k = 7; var xs: Array<Optional<Int> > = []; xs.push(Some(k == 7 ? call0(| | nothrow => { return 7; }) : 0)); return get(xs[0]) - 7;",
		"val k = 7; val h = H(n = 0); return h.take(Some(k == 7 ? 1 : 0));",
	])


@pytest.mark.parametrize("literal,message", [("[]", "cannot infer element type for array literal"), ("{:}", "cannot infer target type for empty map literal")])
def test_empty_literal_that_is_no_element_is_reported(tmp_path: Path, literal: str, message: str) -> None:
	"""One source diagnostic for each call; nothing untyped reaches lowering.
	The accepted uses are in `test_builtin_array_methods`."""
	calls = [f"xs.push({literal});", f"xs.insert(0, {literal});", f"xs.set(0, {literal});", "put_literal(xs);"]
	res, _ = _compile(tmp_path, f"fn put_literal<T>(xs: &mut Array<T>) nothrow -> Void {{ xs.push({literal}); }}\npub fn main() nothrow -> Int {{\n\tvar xs: Array<Int> = [];\n" + "".join(f"\t{c}\n" for c in calls) + "\treturn 0;\n}\n")
	text = res.stdout + res.stderr
	assert res.returncode != 0
	assert "Traceback" not in text and "MIR" not in text, text[-3000:]
	lines = (tmp_path / "main.drift").read_text(encoding="utf-8").splitlines()
	for call in calls[:3]:
		line = next(i for i, l in enumerate(lines, 1) if l.strip() == call)
		column = lines[line - 1].index(literal) + 1
		assert text.count(f"main.drift:{line}:{column}: error: {message}") == 1, text[-3000:]


def test_call_of_a_computed_function_next_to_a_lambda(tmp_path: Path) -> None:
	"""`make()(6)` has no function name.  Resolving the nested call at once must
	be able to type it as an argument."""
	inc = "|x: Int| nothrow => { return x + 1; }"
	_run_cases(tmp_path, [
		f"val s: Sink = H(n = 0); return s.put(call1(make()(6), {inc})) - 7;",
		f"var xs: Array<Int> = []; xs.push(call1(make()(6), {inc})); return xs[0] - 7;",
		f"val h = H(n = 0); return h.add(call1(make()(6), {inc})) - 7;",
		f"val f = same; return f.call(call1(make()(6), {inc})) - 7;",
		f"return same(call1(make()(6), {inc})) - 7;",
		# Without a lambda: tried out first, or an argument of a constructor.
		"var xs: Array<Int> = []; xs.push(ident(make()(6))); return xs[0] - 6;",
		"var xs: Array<Int> = []; xs.push(make()(6)); return xs[0] - 6;",
		"val h = H(n = 0); return h.take(Some(make()(6)));",
		"return get(Optional::Some(make()(6))) - 6;",
		"var xs: Array<Optional<Int> > = []; xs.push(Optional::Some(make()(6))); xs.push(Some(make()(6))); return get(xs[0]) + get(xs[1]) - 12;",
	], "fn made(x: Int) nothrow -> Int { return x; }\nfn make() nothrow -> Fn(Int) nothrow -> Int { return made; }\n")


def test_function_values_and_variables(tmp_path: Path) -> None:
	"""A function, a variable bound to a function and a variable bound to a
	lambda, instead of a lambda literal."""
	_run_cases(tmp_path, [
		"var xs: Array<Int> = []; xs.push(call0(seven)); return xs[0] - 7;",
		"val f = seven; val h = H(n = 0); var xs: Array<Int> = []; xs.push(call0(f)); return xs[0] + h.add(call0(f)) - 14;",
		"val g = | | nothrow => { return 7; }; var xs: Array<Int> = []; xs.push(call0(g)); return xs[0] - 7;",
		"val h = H(n = 0); return h.add(call0(seven)) - 7;",
		"val g = | | nothrow => { return 7; }; val h = H(n = 0); return h.add(call0(g)) - 7;",
	])


@pytest.mark.parametrize("call", ["take({})", "h.take({})", "xs.push({})", "xs.insert(0, {})"])
def test_type_arguments_do_not_come_from_the_parameter(tmp_path: Path, call: str) -> None:
	"""`T` does not follow from the arguments of the nested call.  A free
	function call reports that; a method call must report it too, once each,
	whatever the callback is, and never infer `T` from the parameter."""
	args = [("", "empty()"), ("", "from_cb(seven)"), ("val f = seven; ", "from_cb(f)"), ("val g = | | nothrow => { return 7; }; ", "from_cb(g)"), ("", "from_cb(| | nothrow => { return 7; })")]
	body = "".join(f"fn case{i}() nothrow -> Void {{ val h = H(n = 0); var xs: Array<Optional<Int> > = []; {pre}{call.format(arg)}; }}\n" for i, (pre, arg) in enumerate(args))
	res, _ = _compile(tmp_path, body + "pub fn main() nothrow -> Int { return 0; }\n")
	text = res.stdout + res.stderr
	assert res.returncode != 0
	assert "Traceback" not in text, text[-3000:]
	assert text.count("cannot infer type arguments for 'empty': T") == 1, text[-3000:]
	assert text.count("cannot infer type arguments for 'from_cb': T") == 4, text[-3000:]


def test_error_in_the_lambda_is_reported_as_in_a_free_call(tmp_path: Path) -> None:
	res, _ = _compile(tmp_path, """pub fn main() nothrow -> Int {
	val a = same(call0(| | nothrow => { return missing_free; }));
	var xs: Array<Int> = [];
	xs.push(call0(| | nothrow => { return missing_push; }));
	val h = H(n = 0);
	return h.add(call0(| | nothrow => { return missing_method; }));
}
""")
	text = res.stdout + res.stderr
	assert res.returncode != 0
	assert "Traceback" not in text, text[-3000:]
	assert text.count("missing_free") > 0, text[-3000:]
	assert text.count("missing_push") == text.count("missing_free"), text[-3000:]
	assert text.count("missing_method") == text.count("missing_free"), text[-3000:]


def test_wrong_result_type_is_reported(tmp_path: Path) -> None:
	res, _ = _compile(tmp_path, """pub fn main() nothrow -> Int {
	var xs: Array<Int> = [];
	xs.push(call0(| | nothrow => { return "text"; }));
	return 0;
}
""")
	text = res.stdout + res.stderr
	assert res.returncode != 0
	assert "Traceback" not in text, text[-3000:]
	assert "Array element type mismatch (have String, expected Int)" in text, text[-3000:]
