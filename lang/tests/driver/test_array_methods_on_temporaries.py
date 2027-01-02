# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The built-in Array methods and projections on an array that is not a place: `two().len()`, `two()[0]`, `two().len`.

A method that only reads takes `&Array<T>`; an rvalue receiver is a temporary that the call borrows and that is destroyed
once, at the end of its scope (spec §3.6).  `len`, `cap`, `capacity` and `gen` stopped the compiler with
`NotImplementedError`, `get` and `range` were rejected, and `dup`, `[i]` and the fields `.len`, `.cap`, `.capacity`, `.gen`
never released the array.  A method that changes the array has no temporary form.

The accepted sites share one compile; a site is a function that returns 0.
`lang/tests/memcheck/test_array_methods_on_temporaries_memcheck.py` runs the same program under Valgrind.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.tests.driver.test_package_interface_implementations import _assert_runs, _build_package, _dep_args

ROOT = Path(__file__).resolve().parents[3]

_REPRO = """module main;
fn two() nothrow -> Array<Int> { var out: Array<Int> = [1, 2]; return move out; }
pub fn main() nothrow -> Int { return two().len() - 2; }
"""

_PRE = """module main;
import std.core as core;
import std.sync as sync;
pub error Stop { }
const PRIMES: Array<Int> = [5, 7, 11];
const KEY: String = "abcd";
fn total(a: &Array<Int>) nothrow -> Int { var s = 0; for x in a { s = s + *x; } return s; }
fn value(n: &Int) nothrow -> Int { return *n; }
struct Counted { n: Int, hits: core.Arc<sync.AtomicInt> }
implement core.Destructible for Counted {
	pub fn destroy(self: Counted) nothrow -> Void { val before = self.hits.get().fetch_add(1, sync.MemoryOrder::SeqCst()); }
}
fn counter() nothrow -> core.Arc<sync.AtomicInt> { return core.arc<type sync.AtomicInt>(sync.atomic_int(0)); }
fn hits(c: &core.Arc<sync.AtomicInt>) nothrow -> Int { return c.get().load(sync.MemoryOrder::SeqCst()); }
// Two elements, so two destructor runs for each array.
fn counted(c: &core.Arc<sync.AtomicInt>) nothrow -> Array<Counted> {
	var out: Array<Counted> = [];
	out.push(Counted(n = 1, hits = c.clone()));
	out.push(Counted(n = 2, hits = c.clone()));
	return move out;
}
fn two() nothrow -> Array<Int> { var out: Array<Int> = [1, 2]; return move out; }
fn names() nothrow -> Array<String> { var out: Array<String> = ["ab" + "c", "de" + "fg"]; return move out; }
fn nested() nothrow -> Array<Array<Int>> { var out: Array<Array<Int>> = []; out.push([7]); out.push(two()); return move out; }
fn may(fails: Bool) -> Array<String> { if fails { throw Stop(); } return names(); }
fn maybe() nothrow -> Optional<Array<String>> { return Optional::Some(names()); }
fn yes() nothrow -> Bool { return true; }
struct Box { items: Array<Int>, names: Array<String> }
implement Box { pub fn all(self: &Box) nothrow -> &Array<String> { return &self.names; } }
fn box() nothrow -> Box { return Box(items = two(), names = names()); }
fn single<T>(t: T) nothrow -> Array<T> { var out: Array<T> = []; out.push(move t); return move out; }
fn count<T>(t: T) nothrow -> Int { return single<type T>(move t).len(); }
fn first_or<T>(a: &Array<T>, other: T) nothrow -> T require T is core.Copy { return match a.get(0) { Some(v) => { *v }, default => { other } }; }
"""

_GOT = "{ Some(v) => { *v - 2 }, default => { 9 } }"
_GOT_NAME = "{ Some(v) => { v.byte_length() - 4 }, default => { 9 } }"

_ACCEPTED: dict[str, str] = {
	# The methods that read.
	"len": "return two().len() - 2;",
	"cap": "return two().cap() >= 2 ? 0 : 1;",
	"capacity": "return two().capacity() >= 2 ? 0 : 1;",
	"gen": "return two().gen() >= 0 ? 0 : 1;",
	"get": f"return match two().get(1) {_GOT};",
	"get_string": f"return match names().get(1) {_GOT_NAME};",
	"get_nothing": "return match two().get(5) { Some(v) => { 9 }, default => { 0 } };",
	"get_bound": f"val g = names().get(1); return match g {_GOT_NAME};",
	"range": "val r = two().range(); return 0;",
	"dup": "val a = names().dup(); return a.len() - 2;",
	"dup_len": "return two().dup().len() - 2;",
	"clone": "return names().clone().len() - 2;",
	"clone_with_capacity": "return two().clone_with_capacity(9).cap() >= 9 ? 0 : 1;",
	"statement": "names().len(); names().get(0); return 0;",
	"argument_is_a_temporary_too": f"return match names().get(two().len() - 1) {_GOT_NAME};",
	# The fields, the index, the loop.
	"field_len": "return two().len - 2;",
	"field_cap": "return two().cap >= 2 ? 0 : 1;",
	"field_capacity": "return two().capacity >= 2 ? 0 : 1;",
	"field_gen": "return two().gen >= 0 ? 0 : 1;",
	"index": "return two()[1] - 2;",
	"index_string": "val s = names()[1]; return s.byte_length() - 4;",
	"index_string_len": "return names()[1].len - 4;",
	"index_field": "val c = counter(); return counted(c)[1].n - 2;",
	"element_len": "return nested()[1].len() - 2;",
	"element_field_len": "return nested()[1].len - 2;",
	"element_get": f"return match nested()[1].get(1) {_GOT};",
	"element_of_a_local_field_len": "val a = nested(); return a[1].len - 2 + a.len() - 2;",
	"for_in": "var s = 0; for x in two() { s = s + *x; } return s - 3;",
	"for_in_strings": "var s = 0; for x in names() { s = s + x.len; } return s - 7;",
	# What makes the array.
	"literal": "return [1, 2].len() - 2;",
	"literal_strings": "return [\"a\" + \"b\", \"c\" + \"d\"].len() - 2;",
	"literal_get": f"return match [1, 2].get(1) {_GOT};",
	"literal_dup": "return [1, 2].dup().len() - 2;",
	"literal_field": "return [1, 2].len - 2;",
	"literal_index": "return [1, 2][1] - 2;",
	"ternary": "return (yes() ? names() : [\"x\" + \"y\"]).len() - 2;",
	"ternary_index": "return (yes() ? two() : [1])[1] - 2;",
	"match_value": "return (match yes() { true => { names() }, default => { [\"x\" + \"y\"] } }).len() - 2;",
	"match_value_field": "return (match maybe() { Some(v) => { move v }, default => { [\"x\" + \"y\"] } }).len - 2;",
	"try_value": "return (try may(false) catch { [\"x\" + \"y\"] }).len() - 2;",
	"try_value_caught": "return (try may(true) catch { [\"x\" + \"y\"] }).len() - 1;",
	"function_value": "val f: Fn() nothrow -> Array<Int> = two; return f().len() - 2;",
	"closure": "val f = | | nothrow => { return names(); }; return f().len() - 2;",
	"callback": "val f: core.Callback0<Array<String>> = | | nothrow => { return names(); }; return f.call().len() - 2;",
	"generic": "return count<type Int>(3) + count<type String>(\"a\" + \"b\") - 2;",
	"generic_get": "return first_or<type Int>(two(), 9) - 1;",
	"field_of_a_call": "return box().items.len() - 2;",
	"field_of_a_call_get": f"return match box().names.get(1) {_GOT_NAME};",
	"field_of_a_call_sugar": "return box().names.len - 2;",
	"field_of_a_call_index": "val s = box().names[1]; return s.len - 4;",
	"reference_from_a_call": "val b = box(); return b.all().len() - 2;",
	"reference_from_a_call_get": f"val b = box(); return match b.all().get(1) {_GOT_NAME};",
	"reference_from_a_temporary": f"return match box().all().get(1) {_GOT_NAME};",
	"moved_field": "var a = names(); return (move a).len - 2;",
	"moved_index": "var a = names(); val s = (move a)[1]; return s.len - 4;",
	# A constant array is shared, read-only storage that nothing releases (spec §3.9).
	"constant": "return PRIMES.len() + PRIMES.cap() + PRIMES.capacity() - 9 + (PRIMES.gen() >= 0 ? 0 : 1);",
	"constant_get": "return match PRIMES.get(2) { Some(v) => { *v - 11 }, default => { 9 } };",
	"constant_get_nothing": "return match PRIMES.get(8) { Some(v) => { 9 }, default => { 0 } };",
	"constant_range": "val r = PRIMES.range(); return 0;",
	"constant_dup": "var a = PRIMES.dup(); a.push(1); return a.len() - 4 + PRIMES.clone().len() - 3;",
	"constant_fields": "return PRIMES.len + PRIMES.cap - 6 + PRIMES[1] - 7;",
	"constant_borrowed": "val r = &PRIMES; return total(PRIMES) + r.len() + (*r)[0] - 31;",
	"constant_element_borrowed": "val r = &PRIMES[1]; return *r + value(PRIMES[2]) - 18;",
	"constant_for_in": "var s = 0; for x in PRIMES { s = s + *x; } return s - 23;",
	"constant_in_a_loop": "var s = 0; var i = 0; while i < PRIMES.len() { s = s + total(PRIMES); i = i + 1; } return s - 69;",
	"constant_in_a_lambda": "val f = | | nothrow => PRIMES.len() + total(PRIMES); return f() - 26;",
	"constant_past_a_throw": "try { val n = PRIMES.len() + total(PRIMES); throw Stop(); } catch { return PRIMES.len() - 3; }",
	"constant_string_borrowed": "val r = &KEY; return r.byte_length() + KEY.byte_length() - 8;",
	"block_constant": "const L: Array<Int> = [5, 7]; return L.len() + L.cap() + L.capacity() - 6 + (L.gen() >= 0 ? 0 : 1);",
	"block_constant_get": "const L: Array<Int> = [5, 7]; return match L.get(1) { Some(v) => { *v - 7 }, default => { 9 } };",
	"block_constant_range": "const L: Array<Int> = [5, 7]; val r = L.range(); return 0;",
	"block_constant_dup": "const L: Array<Int> = [5, 7]; return L.dup().len() - 2;",
	"block_constant_fields": "const L: Array<Int> = [5, 7]; return L.len - 2 + L[1] - 7;",
	"block_constant_borrowed": "const L: Array<Int> = [5, 7]; val r = &L; val e = &L[1]; return total(L) + r.len() + *e - 21;",
	"block_constant_for_in": "const L: Array<Int> = [5, 7]; var s = 0; for x in L { s = s + *x; } return s - 12;",
	# Where the temporary is made.
	"loop_body": "var s = 0; var i = 0; while i < 3 { s = s + names().len() + names().len; i = i + 1; } return s - 12;",
	"loop_condition": "var i = 0; while i < names().len() { i = i + 1; } return i - 2;",
	"loop_condition_field": "var i = 0; while i < names().len { i = i + 1; } return i - 2;",
	"loop_continue": "var s = 0; for i in [1, 2] { if names().len() == 2 { continue; } s = 1; } return s;",
	"if_condition": "if names().len() == 2 { return 0; } return 1;",
	"right_of_and": "val a = yes() and names().len() == 2 and names().len == 2; return a ? 0 : 1;",
	"right_of_or_not_evaluated": "val a = yes() or names().len() == 3 or names().len == 3; return a ? 0 : 1;",
	"ternary_branch": "return yes() ? names().len() - 2 : names().len + 1;",
	"lambda_value": "val f = | | nothrow => names().len(); return f() - 2;",
	"lambda_body": "val f = | | nothrow => { return names().len + names()[0].len; }; return f() - 5;",
	"format_string": "val s = f\"{names().len()}\"; return s.len - 1;",
	"argument_of_a_mutating_method": "var a = two(); a.push(names().len()); return a.len() - 3;",
	"call_throws": "try { return may(true).len(); } catch { return 0; }",
	"call_throws_field": "try { return may(true).len; } catch { return 0; }",
	"call_can_throw": "try { return may(false).len() - 2; } catch { return 5; }",
	"throw_after": "try { val n = names().len() + names().len; val m = may(n == 4).len(); return 1; } catch { return 0; }",
	"index_out_of_range": "try { return two()[5]; } catch { return 0; }",
	# One destructor run for each element.
	"destroyed_once": "val c = counter(); { val n = counted(c).len() + counted(c).cap() + counted(c).len + counted(c)[0].n; } return hits(c) - 8;",
	"destroyed_once_get": "val c = counter(); { val n = match counted(c).get(1) { Some(v) => { v.n }, default => { 9 } }; } return hits(c) - 2;",
	"destroyed_at_the_end_of_the_scope": "val c = counter(); val g = counted(c).get(1); val before = hits(c); return before + (match g { Some(v) => { v.n - 2 }, default => { 9 } });",
	"destroyed_in_each_turn": "val c = counter(); for i in [1, 2, 3] { val n = counted(c).len() + counted(c).len; } return hits(c) - 12;",
	"destroyed_when_thrown_past": "val c = counter(); try { val n = counted(c).len() + counted(c).len; throw Stop(); } catch { return hits(c) - 4; }",
	"destroyed_when_made_in_a_branch": "val c = counter(); { val n = yes() ? counted(c).len() : counted(c).len; val b = yes() or counted(c).len() == 0; } return hits(c) - 2;",
}

_TEMPORARY = "requires a mutable Array receiver; this one is a temporary: bind it to a `var` first"
_ENDS = "a temporary does not live as long as 'g'"
# site -> (body, a part of the message)
_REJECTED: dict[str, tuple[str, str]] = {
	# A mutable temporary has no spelling (spec §3.6).
	"push": ("two().push(3); return 0;", f"Array.push() {_TEMPORARY}"),
	"pop": ("two().pop(); return 0;", f"Array.pop() {_TEMPORARY}"),
	"insert": ("two().insert(0, 3); return 0;", f"Array.insert() {_TEMPORARY}"),
	"remove": ("return two().remove(0);", f"Array.remove() {_TEMPORARY}"),
	"swap_remove": ("return two().swap_remove(0);", f"Array.swap_remove() {_TEMPORARY}"),
	"swap": ("two().swap(0, 1); return 0;", f"Array.swap() {_TEMPORARY}"),
	"set": ("two().set(0, 1); return 0;", f"Array.set() {_TEMPORARY}"),
	"clear": ("two().clear(); return 0;", f"Array.clear() {_TEMPORARY}"),
	"reserve": ("two().reserve(9); return 0;", f"Array.reserve() {_TEMPORARY}"),
	"shrink_to_fit": ("two().shrink_to_fit(); return 0;", f"Array.shrink_to_fit() {_TEMPORARY}"),
	"extend": ("two().extend(two()); return 0;", f"Array.extend() {_TEMPORARY}"),
	"truncate": ("two().truncate(1); return 0;", f"Array.truncate() {_TEMPORARY}"),
	"remove_range": ("two().remove_range(0, 1); return 0;", f"Array.remove_range() {_TEMPORARY}"),
	"range_mut": ("val r = two().range_mut(); return 0;", f"Array.range_mut() {_TEMPORARY}"),
	"push_to_a_literal": ("[1, 2].push(3); return 0;", f"Array.push() {_TEMPORARY}"),
	"push_to_a_field_of_a_call": ("box().items.push(3); return 0;", f"Array.push() {_TEMPORARY}"),
	# A place keeps the short message.
	"push_to_a_val": ("val a = two(); a.push(3); return 0;", "Array.push() requires a mutable Array receiver"),
	"push_to_a_constant": ("PRIMES.push(3); return 0;", "Array.push() requires a mutable Array receiver; this one is a constant"),
	"push_to_a_block_constant": ("const L: Array<Int> = [5]; L.push(3); return 0;", "Array.push() requires a mutable Array receiver"),
	"constant_taken_by_value": ("val a = PRIMES; return 0;", "cannot copy 'PRIMES'"),
	# The borrow of a moved value (spec §3.5).
	"len_of_a_moved_array": ("var a = two(); return (move a).len();", "cannot borrow an expression that moves the borrowed value"),
	"len_of_an_array_moved_by_an_arm": ("return (match maybe() { Some(v) => { move v }, default => { names() } }).len();", "cannot borrow an expression that moves the borrowed value"),
	"push_to_a_constant_element": ("PRIMES[0] = 9; return 0;", "assignment target must be an addressable place"),
	# A reference into the temporary does not leave its scope.
	"get_leaves_the_block": ("val a = two(); var g = a.get(0); { g = two().get(0); } return match g { Some(v) => { *v }, default => { 9 } };", _ENDS),
	"get_leaves_the_function": ("return match lost() { Some(v) => { *v }, default => { 9 } };", "reference"),
}
_LOST = "fn lost() nothrow -> Optional<&Int> { return two().get(0); }\n"


def accepted_source() -> str:
	"""The exit code is the number of the first site with a wrong value."""
	sites = "".join(f"fn site_{site}() nothrow -> Int {{ {body} }}\n" for site, body in _ACCEPTED.items())
	return _PRE + sites + "pub fn main() nothrow -> Int { " + " ".join(f"if site_{site}() != 0 {{ return {i}; }}" for i, site in enumerate(_ACCEPTED, 1)) + " return 0; }\n"


def build(tmp_path: Path, source: str) -> tuple[int, list[dict], str]:
	"""Compile `source` to `tmp_path / "bin"`."""
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(tmp_path / "bin"), "--json"],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(400),
	)
	diags = json.loads(cp.stdout)["diagnostics"] if cp.stdout.strip().startswith("{") else []
	return cp.returncode, [d for d in diags if d["severity"] == "error"], cp.stdout + cp.stderr


def _run(tmp_path: Path) -> int:
	return subprocess.run([str(tmp_path / "bin")], capture_output=True, timeout=sanitizer_timeout(30)).returncode


def test_reported_program(tmp_path: Path) -> None:
	rc, _, output = build(tmp_path, _REPRO)
	assert rc == 0, output[-3000:]
	assert _run(tmp_path) == 0


def test_temporaries_are_read_and_destroyed_once(tmp_path: Path) -> None:
	rc, _, output = build(tmp_path, accepted_source())
	assert rc == 0, output[-3000:]
	code = _run(tmp_path)
	assert code == 0, f"wrong value in {list(_ACCEPTED)[code - 1]}" if 0 < code <= len(_ACCEPTED) else f"exit code {code}"


@pytest.fixture(scope="module")
def rejected(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
	"""site -> the messages reported on its line."""
	source = _PRE + _LOST
	lines: dict[int, str] = {source.count("\n"): "get_leaves_the_function"}
	for site, (body, _) in _REJECTED.items():
		lines.setdefault(source.count("\n") + 1, site)
		source += f"fn site_{site}() nothrow -> Int {{ {body} }}\n"
	rc, diags, output = build(tmp_path_factory.mktemp("rejected"), source + "pub fn main() nothrow -> Int { return 0; }\n")
	assert rc == 1 and diags, output[-3000:]
	found: dict[str, list[str]] = {site: [] for site in _REJECTED}
	for d in diags:
		assert d["line"] in lines, d
		found[lines[d["line"]]].append(d["message"])
	return found


@pytest.mark.parametrize("site", [s for s in _REJECTED if not s.startswith("get_leaves")])
def test_rejected_with_a_user_diagnostic(rejected: dict[str, list[str]], site: str) -> None:
	assert rejected[site] and all(_REJECTED[site][1] in m for m in rejected[site]), rejected[site]


@pytest.mark.parametrize("site", [s for s in _REJECTED if s.startswith("get_leaves")])
def test_reference_into_a_temporary_does_not_escape(tmp_path: Path, site: str) -> None:
	body, message = _REJECTED[site]
	rc, diags, output = build(tmp_path, _PRE + _LOST * (site == "get_leaves_the_function") + f"pub fn main() nothrow -> Int {{ {body} }}\n")
	assert rc == 1 and diags, output[-3000:]
	assert any(message in d["message"] for d in diags), diags


def test_element_keeps_what_the_reference_borrows_borrowed(tmp_path: Path) -> None:
	body = "var a = two(); val b = two(); val r = &a; val s = &b; val g = (yes() ? r : s).get(0); a.push(3); return match g { Some(v) => { *v }, default => { 9 } };"
	rc, diags, output = build(tmp_path, _PRE + f"pub fn main() nothrow -> Int {{ {body} }}\n")
	assert rc == 1 and any("borrow" in d["message"] for d in diags), output[-3000:]


_LIBRARY = """module acme.lib;
import std.core as core;
export { count, second };
fn pair<T>(a: T, b: T) nothrow -> Array<T> { var out: Array<T> = []; out.push(move a); out.push(move b); return move out; }
pub fn count<T>(a: T, b: T) nothrow -> Int { return pair<type T>(move a, move b).len(); }
pub fn second<T>(a: T, b: T, other: T) nothrow -> T require T is core.Copy { return match pair<type T>(move a, move b).get(1) { Some(v) => { *v }, default => { other } }; }
"""


def test_generic_function_of_a_package(tmp_path: Path) -> None:
	_build_package(tmp_path, tmp_path / "pkgs", "acme.lib", _LIBRARY)
	source = "module main;\nimport acme.lib as lib;\npub fn main() nothrow -> Int { return lib.count<type String>(\"a\" + \"b\", \"c\" + \"d\") * 20 + lib.second<type Int>(1, 2, 9); }\n"
	_assert_runs(tmp_path, source, _dep_args(tmp_path / "pkgs", "acme.lib"), 42)


_TABLES = """module acme.lib;
export { ODD, sum };
pub const ODD: Array<Int> = [1, 3, 5];
pub fn sum(a: &Array<Int>) nothrow -> Int { var s = 0; for x in a { s = s + *x; } return s + ODD.len() - 3; }
"""
_IMPORTED = """module main;
import acme.lib as lib;
pub fn main() nothrow -> Int {
	val r = &lib.ODD;
	val e = &lib.ODD[2];
	val g = lib.ODD.range();
	var s = lib.ODD.len() + lib.ODD.cap() + lib.ODD.len + lib.ODD[1] + r.len() + *e;		// 20
	for x in lib.ODD { s = s + *x; }		// 29
	s = s + lib.sum(lib.ODD) + lib.ODD.dup().len();		// 41
	return match lib.ODD.get(0) { Some(v) => { s + *v }, default => { 9 } };
}
"""


def build_with_imported_constant(tmp_path: Path) -> tuple[int, str]:
	"""Compile `_IMPORTED` to `tmp_path / "bin"`."""
	main = tmp_path / "main.drift"
	main.write_text(_IMPORTED, encoding="utf-8")
	lib = tmp_path / "acme" / "lib" / "lib.drift"
	lib.parent.mkdir(parents=True)
	lib.write_text(_TABLES, encoding="utf-8")
	cp = subprocess.run(
		[sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), "-M", str(tmp_path), str(main), str(lib), "--entry", "main::main", "-o", str(tmp_path / "bin")],
		cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(400),
	)
	return cp.returncode, cp.stdout + cp.stderr


def test_imported_constant(tmp_path: Path) -> None:
	rc, output = build_with_imported_constant(tmp_path)
	assert rc == 0, output[-3000:]
	assert _run(tmp_path) == 42
