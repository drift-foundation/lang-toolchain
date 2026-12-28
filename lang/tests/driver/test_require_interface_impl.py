# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""
`require` names traits only (spec §5.5, §5.6, §6.7: "Use in generics" is
"required (`T is Trait`)" for a trait and "invalid (`T is Interface`)" for an
interface).

- `require X is I` with an interface `I` is rejected at the clause, in every
  position a clause can take, whether or not anything calls or instantiates the
  declaration.  The same holds for a trait guard (`if T is I`).
- `Arc<T>.as_interface<type I>()` has no `require` clause.  The compiler
  validates "T implements I" itself at each call (§6.16.1 item 2) and names `T`
  and `I` when it does not hold.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout
from lang.driftc.driftc import main as driftc_main
from lang.driftc.parser import stdlib_root

ROOT = Path(__file__).resolve().parents[3]

NOT_A_TRAIT = "E-REQUIRE-NOT-A-TRAIT"
NOT_IMPLEMENTED = "E_REQUIREMENT_NOT_SATISFIED"


def _write_modules(tmp_path: Path, modules: dict[str, str]) -> list[str]:
	"""Write `{module: source}` under a module root and return the CLI inputs."""
	mod_root = tmp_path / "mods"
	paths = []
	for name, source in modules.items():
		path = mod_root / name / f"{name}.drift"
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(source, encoding="utf-8")
		paths.append(str(path))
	return ["-M", str(mod_root), *paths]


def _stdlib_args() -> list[str]:
	root = stdlib_root()
	return ["--stdlib-root", str(root)] if root else []


def _errors(tmp_path: Path, modules: dict[str, str], capsys: pytest.CaptureFixture[str], *, codegen: bool = False) -> tuple[int, list[dict]]:
	args = _write_modules(tmp_path, modules) + ["--dev", "--json"] + _stdlib_args()
	if codegen:
		# Generic bodies are instantiated on the way to codegen only.
		args += ["-o", str(tmp_path / "out")]
	rc = driftc_main(args)
	out = capsys.readouterr().out
	payload = json.loads(out) if out.strip() else {}
	return rc, [d for d in payload.get("diagnostics", []) if d.get("severity") == "error"]


def _marked(source: str, mark: str = "reject") -> set[tuple[int, str, str]]:
	"""`(line, name1, name2)` of every line marked `// <mark>: name1 name2`."""
	return {(n, m.group(1), m.group(2)) for n, line in enumerate(source.splitlines(), 1) if (m := re.search(rf"// {mark}: (\S+) (\S+)", line))}


_IFACE_MODULE = """
module iface;

export { Remote, RemoteAlias, RemoteFace, Same, Named };

pub interface Remote {
	fn speak(self: &Self) nothrow -> Int;
}

pub type RemoteAlias = Remote;

// The face goes through a generic alias private to this module.
type Identity<X> = X;
pub type RemoteFace = Identity<Remote>;
pub type Same<X> = Identity<X>;

pub trait Named {
	fn name(self: &Self) nothrow -> Int;
}
""".lstrip()


# Every position of a `require` clause.  A marked line carries exactly one atom
# whose right-hand side is an interface; its subject and interface name follow
# the mark.  Nothing here is called or instantiated.
_REJECTED_POSITIONS = """
module main;

import std.core as core;
import iface as other;

pub interface Speaker {
	fn speak(self: &Self) nothrow -> Int;
}

pub interface Sink<T> {
	fn put(self: &Self, v: T) nothrow -> Int;
}

pub trait Show {
	fn show(self: &Self) nothrow -> Int;
}

type LocalAlias = Speaker;
type First<A, B> = A;
type LocalFace = First<Speaker, Int>;

fn free<T>(x: &T) nothrow -> Int
	require T is Speaker // reject: T Speaker
{
	return 1;
}

fn listed<T, U>(x: &T, y: &U) nothrow -> Int
	require T is Show,
	U is Speaker // reject: U Speaker
{
	return 1;
}

fn boolean<T>(x: &T) nothrow -> Int
	require (T is Show or not (
	T is Speaker // reject: T Speaker
	))
{
	return 1;
}

fn imported<T>(x: &T) nothrow -> Int
	require T is other.Remote // reject: T Remote
{
	return 1;
}

fn standard<F>(f: F) nothrow -> Int
	require F is core.Callback1<Int, Int> // reject: F Callback1<Int,
{
	return 1;
}

fn generic_interface<T>(x: &T) nothrow -> Int
	require T is Sink<Int> // reject: T Sink<Int>
{
	return 1;
}

fn local_alias<T>(x: &T) nothrow -> Int
	require T is LocalAlias // reject: T LocalAlias
{
	return 1;
}

fn imported_alias<T>(x: &T) nothrow -> Int
	require T is other.RemoteAlias // reject: T RemoteAlias
{
	return 1;
}

fn local_generic_alias<T>(x: &T) nothrow -> Int
	require T is LocalFace // reject: T LocalFace
{
	return 1;
}

fn imported_generic_alias<T>(x: &T) nothrow -> Int
	require T is other.RemoteFace // reject: T RemoteFace
{
	return 1;
}

// The argument of an imported alias is a name of this module.
fn alias_applied_in_the_clause<T>(x: &T) nothrow -> Int
	require T is other.Same<Speaker> // reject: T Same<Speaker>
{
	return 1;
}

pub struct Holder<T>
	require T is Speaker // reject: T Speaker
{
	pub v: T
}

pub struct SelfHolder
	require Self is Speaker // reject: Self Speaker
{
	pub v: Int
}

pub trait Loud
	require Self is Speaker // reject: Self Speaker
{
	fn loud(self: &Self) nothrow -> Int;
}

pub struct Box<T> {
	pub v: T
}

implement<T> Box<T>
	require T is Speaker // reject: T Speaker
{
}

implement<T> Show for Box<T>
	require T is other.Remote // reject: T Remote
{
	pub fn show(self: &Box<T>) nothrow -> Int {
		return 1;
	}
}

implement<T> Sink<Int> for Box<T>
	require T is Speaker // reject: T Speaker
{
	pub fn put(self: &Box<T>, v: Int) nothrow -> Int {
		return v;
	}
}

implement Box<Int> {
	pub fn method<U>(self: &Box<Int>, x: &U) nothrow -> Int
		require U is Speaker // reject: U Speaker
	{
		return 1;
	}

	pub fn imported_method<U>(self: &Box<Int>, x: &U) nothrow -> Int
		require U is other.Remote // reject: U Remote
	{
		return 1;
	}
}

pub fn main() nothrow -> Int {
	return 0;
}
""".lstrip()


@pytest.mark.parametrize("interface_module", ["iface", "zface"])
def test_require_interface_rejected_at_the_clause_in_every_position(interface_module: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# `zface` is lowered after `main`: its private alias must be known all the same.
	source = _REJECTED_POSITIONS.replace("import iface as other;", f"import {interface_module} as other;")
	rc, errors = _errors(tmp_path, {interface_module: _IFACE_MODULE.replace("module iface;", f"module {interface_module};"), "main": source}, capsys)
	assert rc != 0
	expected = _marked(_REJECTED_POSITIONS)
	assert len(expected) == 19
	# One diagnostic per clause atom, at the atom, and nothing else.
	assert sorted(e["line"] for e in errors) == sorted(line for line, _, _ in expected), errors
	by_line = {e["line"]: e for e in errors}
	lines = _REJECTED_POSITIONS.splitlines()
	for line, subject, name in expected:
		err = by_line[line]
		assert err["code"] == NOT_A_TRAIT, err
		assert err["column"] == lines[line - 1].index(f"{subject} is ") + 1, err
		message = err["message"]
		assert message.startswith(f"`require {subject} is {name}"), message
		assert "is an interface. `require` takes traits; dynamic dispatch goes through `&" in message, message
		assert "/ `Arc<" in message and "(§6.7)" in message, message


_REQUIRE_REPRO = """
module main;

interface Speaker { fn speak(self: &Self) nothrow -> Int; }

struct Dog { pub n: Int }

implement Speaker for Dog {
	pub fn speak(self: &Dog) nothrow -> Int { return self.n; }
}

fn say<T>(x: &T) nothrow -> Int require T is Speaker { return x.speak(); }

pub fn main() nothrow -> Int { val d = Dog(n = 42); return say(d); }
""".lstrip()


def test_require_interface_is_the_only_error_when_the_bound_is_used(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The body relies on the bound and a call satisfies it: still one
	diagnostic, at the clause, not a follow-up at the use."""
	rc, errors = _errors(tmp_path, {"main": _REQUIRE_REPRO}, capsys)
	assert rc != 0
	assert [(e["code"], e["line"]) for e in errors] == [(NOT_A_TRAIT, 11)], errors


_GUARDS = """
module main;

import iface as other;

pub interface Speaker {
	fn speak(self: &Self) nothrow -> Int;
}

pub struct Dog {
	pub n: Int
}

implement Speaker for Dog {
	pub fn speak(self: &Dog) nothrow -> Int {
		return self.n;
	}
}

fn local<T>(x: &T) nothrow -> Int {
	if T is Speaker { return 1; } else { return 2; } // reject: T Speaker
}

fn imported<T>(x: &T) nothrow -> Int {
	if T is other.Remote { return 1; } else { return 2; } // reject: T Remote
}

fn param<T, I>(x: &T) nothrow -> Int {
	if T is I { return 1; } else { return 2; } // reject: T I
}

pub fn main() nothrow -> Int {
	return 0;
}
""".lstrip()


def test_guard_on_interface_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	rc, errors = _errors(tmp_path, {"iface": _IFACE_MODULE, "main": _GUARDS}, capsys)
	assert rc != 0
	expected = _marked(_GUARDS)
	assert sorted((e["line"], e["code"]) for e in errors) == sorted((line, NOT_A_TRAIT) for line, _, _ in expected), errors
	by_line = {e["line"]: e["message"] for e in errors}
	for line, subject, name in expected:
		assert by_line[line].startswith(f"`if {subject} is {name}`: '{name}' is "), by_line[line]
		assert "a trait guard takes traits" in by_line[line]


# `as_interface` calls that must be rejected; the mark names `T` and `I`.
_AS_INTERFACE_REJECTED = """
module main;

import std.concurrent as conc;
import std.core as core;
import iface as other;

pub interface Speaker {
	fn speak(self: &Self) nothrow -> Int;
}

pub interface Listener {
	fn listen(self: &Self) nothrow -> Int;
}

pub interface Sink<T> {
	fn put(self: &Self, v: T) nothrow -> Int;
}

pub struct Cat {
	pub n: Int
}

// Implements Speaker and Sink<Int> only.
pub struct Dog {
	pub n: Int
}

implement Speaker for Dog {
	pub fn speak(self: &Dog) nothrow -> Int {
		return self.n;
	}
}

implement Sink<Int> for Dog {
	pub fn put(self: &Dog, v: Int) nothrow -> Int {
		return v;
	}
}

pub struct Box<T> {
	pub v: T
}

// Box<Int> only: the same head with another argument does not implement it.
implement Speaker for Box<Int> {
	pub fn speak(self: &Box<Int>) nothrow -> Int {
		return self.v;
	}
}

// A conditional implementation: nothing proves its clause for a view.
implement Listener for Box<Int> require Int is core.Copy {
	pub fn listen(self: &Box<Int>) nothrow -> Int {
		return self.v;
	}
}

fn missing_impl() nothrow -> Void {
	val a = conc.arc(Cat(n = 1));
	val _ = a.as_interface<type Speaker>(); // reject: Cat Speaker
}

fn wrong_impl() nothrow -> Void {
	val a = conc.arc(Dog(n = 1));
	val _ = a.as_interface<type Listener>(); // reject: Dog Listener
}

fn imported_interface() nothrow -> Void {
	val a = conc.arc(Dog(n = 1));
	val _ = a.as_interface<type other.Remote>(); // reject: Dog iface.Remote
}

fn other_argument_of_generic_struct() nothrow -> Void {
	val a = conc.arc(Box<type String>(v = "hi"));
	val _ = a.as_interface<type Speaker>(); // reject: Box<String> Speaker
}

fn conditional_impl() nothrow -> Void {
	val a = conc.arc(Box<type Int>(v = 1));
	val _ = a.as_interface<type Listener>(); // reject: Box<Int> Listener
}

fn other_instance_of_generic_interface() nothrow -> Void {
	val a = conc.arc(Dog(n = 1));
	val _ = a.as_interface<type Sink<String>>(); // reject: Dog Sink<String>
}

// An interface may implement another one; an `Arc<Speaker>` still has no
// concrete payload type to build the new view from.
implement Listener for Speaker {
	pub fn listen(self: &Speaker) nothrow -> Int {
		return 1;
	}
}

fn view_of_a_view(a: &conc.Arc<Speaker>) nothrow -> Void {
	val _ = a.as_interface<type Listener>(); // view: Speaker Listener
	val _ = a.as_interface<type Sink<Int>>(); // view: Speaker Sink<Int>
}

fn concrete_call_in_uncalled_generic<T>(x: &T) nothrow -> Void {
	val a = conc.arc(Cat(n = 1));
	val _ = a.as_interface<type Speaker>(); // reject: Cat Speaker
}

fn not_an_interface() nothrow -> Void {
	val a = conc.arc(Dog(n = 1));
	val _ = a.as_interface<type Cat>(); // target: 'Cat' is not an interface
}

fn target_not_inferable() nothrow -> Void {
	val a = conc.arc(Dog(n = 1));
	val _ = a.as_interface(); // target: cannot infer type arguments for method 'as_interface': I
}

pub fn main() nothrow -> Int {
	return 0;
}
""".lstrip()


def test_as_interface_rejected_unless_t_implements_i(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# With codegen requested: a call the checker let through would crash there.
	rc, errors = _errors(tmp_path, {"iface": _IFACE_MODULE, "main": _AS_INTERFACE_REJECTED}, capsys, codegen=True)
	assert rc != 0
	by_line = {e["line"]: e for e in errors}
	not_implemented = _marked(_AS_INTERFACE_REJECTED)
	bad_target = {n: m.group(1) for n, line in enumerate(_AS_INTERFACE_REJECTED.splitlines(), 1) if (m := re.search(r"// target: (.+)$", line))}
	views = _marked(_AS_INTERFACE_REJECTED, "view")
	assert (len(not_implemented), len(views), len(bad_target)) == (7, 2, 2)
	assert sorted(e["line"] for e in errors) == sorted([line for line, _, _ in not_implemented | views] + list(bad_target)), errors
	for line, concrete, interface in not_implemented:
		assert by_line[line]["code"] == NOT_IMPLEMENTED, by_line[line]
		assert by_line[line]["message"].startswith(f"'{concrete}' does not implement interface '{interface}'"), by_line[line]
		assert f"(required by `as_interface<type {interface}>()`)" in by_line[line]["message"]
	for line, source_interface, interface in views:
		assert by_line[line]["code"] == NOT_IMPLEMENTED, by_line[line]
		assert by_line[line]["message"].startswith(f"`Arc<{source_interface}>` is already an interface view: "), by_line[line]
		assert f"(required by `as_interface<type {interface}>()`)" in by_line[line]["message"]
	for line, text in bad_target.items():
		assert text in by_line[line]["message"], by_line[line]


_GENERIC_IMPL = """
module main;

import std.concurrent as conc;

pub interface Speaker {
	fn speak(self: &Self) nothrow -> Int;
}

pub struct Box<T> {
	pub v: T
}

pub struct Cat {
	pub n: Int
}

implement<T> Speaker for Box<T> {
	pub fn speak(self: &Box<T>) nothrow -> Int {
		return 1;
	}
}

pub fn main() nothrow -> Int {
	val b = conc.arc(Box<type Int>(v = 1));
	val _ = b.as_interface<type Speaker>(); // reject: Box<Int> Speaker
	val c = conc.arc(Cat(n = 1));
	val _ = c.as_interface<type Speaker>(); // reject: Cat Speaker
	return 0;
}
""".lstrip()


def test_as_interface_generic_impl_proves_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""A parameterized `implement<T> I for Box<T>` authorizes neither `Box<Int>`
	(no vtable exists for it) nor an unrelated type: each call has its own error."""
	rc, errors = _errors(tmp_path, {"main": _GENERIC_IMPL}, capsys)
	assert rc != 0
	expected = _marked(_GENERIC_IMPL)
	assert sorted(e["line"] for e in errors) == sorted(line for line, _, _ in expected), errors
	by_line = {e["line"]: e for e in errors}
	for line, concrete, interface in expected:
		assert by_line[line]["code"] == NOT_IMPLEMENTED, by_line[line]
		assert by_line[line]["message"].startswith(f"'{concrete}' does not implement interface '{interface}'"), by_line[line]


_GENERIC_CALLER = """
module main;

import std.concurrent as conc;

pub interface Speaker {
	fn speak(self: &Self) nothrow -> Int;
}

pub interface Listener {
	fn listen(self: &Self) nothrow -> Int;
}

implement Listener for Speaker {
	pub fn listen(self: &Speaker) nothrow -> Int {
		return 1;
	}
}

pub struct Cat {
	pub n: Int
}

pub struct Dog {
	pub n: Int
}

implement Speaker for Dog {
	pub fn speak(self: &Dog) nothrow -> Int {
		return self.n;
	}
}

fn face<T, I>(a: &conc.Arc<T>) nothrow -> conc.Arc<I> {
	return a.as_interface<type I>();
}

pub fn main() nothrow -> Int {
	val a = conc.arc(Cat(n = 1));
	val _ = face<type Cat, Speaker>(a);
	val view = face<type Dog, Speaker>(conc.arc(Dog(n = 1)));
	val _ = face<type Speaker, Listener>(view);
	return 0;
}
""".lstrip()


def test_as_interface_validated_for_each_instantiation_of_a_generic_caller(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	rc, errors = _errors(tmp_path, {"main": _GENERIC_CALLER}, capsys, codegen=True)
	assert rc != 0
	line = 1 + _GENERIC_CALLER.splitlines().index("\treturn a.as_interface<type I>();")
	assert [(e["code"], e["line"]) for e in errors] == [(NOT_IMPLEMENTED, line)] * 2, errors
	messages = sorted(e["message"] for e in errors)
	assert messages[0].startswith("'Cat' does not implement interface 'Speaker'"), errors
	assert messages[1].startswith("`Arc<Speaker>` is already an interface view: "), errors


# The clause of a method on a GENERIC receiver, its trait spelled through an
# import alias.  `U` comes from the argument, never from the receiver's `T`.
# Bodies are constant, so only the clause can reject a call.
_METHOD_CLAUSE = """
module main;

import std.core as core;
import iface as other;

pub struct Cat {
	pub n: Int
}

// The only type that is Named.
pub struct Dog {
	pub n: Int
}

implement other.Named for Dog {
	pub fn name(self: &Dog) nothrow -> Int {
		return self.n;
	}
}

pub struct Box<T> {
	pub v: T
}

implement<T> Box<T> {
	pub fn check<U>(self: &Box<T>, x: &U) nothrow -> Int require U is other.Named {
		return 1;
	}

	pub fn copies<U>(self: &Box<T>, x: &U) nothrow -> Int require U is core.Copy {
		return 1;
	}
}

fn calls(dogs: &Box<Dog>, cats: &Box<Cat>, ints: &Box<Int>) nothrow -> Int {
	val dog = Dog(n = 1);
	val cat = Cat(n = 1);
	val n = 1;
	val a = cats.check(dog);
	val b = dogs.check(cat); // reject: Cat Named
	val c = cats.copies(n);
	val d = ints.copies(cat); // reject: Cat Copy
	return a + b + c + d;
}

pub fn main() nothrow -> Int {
	return 0;
}
""".lstrip()


def test_method_clause_on_generic_receiver_is_proved_for_the_argument(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	rc, errors = _errors(tmp_path, {"iface": _IFACE_MODULE, "main": _METHOD_CLAUSE}, capsys)
	assert rc != 0
	expected = _marked(_METHOD_CLAUSE)
	assert len(expected) == 2
	assert sorted((e["line"], e["code"]) for e in errors) == sorted((line, "E_REQUIREMENT_NOT_SATISFIED") for line, _, _ in expected), errors
	by_line = {e["line"]: e["message"] for e in errors}
	for line, subject, trait in expected:
		assert re.search(rf"\b{subject} is \S*\b{trait}\b", by_line[line]), by_line[line]


# Accepted calls, compiled and run: imported interface, generic interface
# instance, `implement` for one instance of a generic struct, target inferred
# from the declared type, and a generic caller that states no bound.
_AS_INTERFACE_RUN = """
module main;

import std.concurrent as conc;
import std.core as core;
import iface as other;
use trait other.Named;

pub interface Sink<T> {
	fn put(self: &Self, v: T) nothrow -> Int;
}

pub struct Dog {
	pub n: Int
}

implement other.Remote for Dog {
	pub fn speak(self: &Dog) nothrow -> Int {
		return self.n;
	}
}

implement other.Named for Dog {
	pub fn name(self: &Dog) nothrow -> Int {
		return self.n * 100;
	}
}

implement Sink<Int> for Dog {
	pub fn put(self: &Dog, v: Int) nothrow -> Int {
		return self.n + v;
	}
}

pub struct Box<T> {
	pub v: T
}

implement other.Remote for Box<Int> {
	pub fn speak(self: &Box<Int>) nothrow -> Int {
		return self.v;
	}
}

implement<T> Box<T> {
	// A method-level clause on a generic receiver, spelled through an import alias.
	pub fn name_of<U>(self: &Box<T>, x: &U) nothrow -> Int require U is other.Named {
		return x.name();
	}
}

fn face<T, I>(a: &conc.Arc<T>) nothrow -> conc.Arc<I> {
	return a.as_interface<type I>();
}

// A callback value satisfies the Fn trait of its shape: a trait bound whose
// subject, not its right-hand side, is an interface type.
fn call_with_1<F>(var f: F) nothrow -> Int require F is core.Fn1<Int, Int> {
	return f.call(1);
}

pub fn main() nothrow -> Int {
	val dog = conc.arc(Dog(n = 1));
	val boxed = conc.arc(Box<type Int>(v = 2));
	val remote = dog.as_interface<type other.Remote>();
	val sink = dog.as_interface<type Sink<Int>>();
	val inferred: conc.Arc<other.Remote> = boxed.as_interface();
	val through = face<type Dog, other.Remote>(dog);
	val cb: core.Callback1<Int, Int> = | x: Int | => { return x + 4; };
	if remote.get().speak() != 1 { return 1; }
	if sink.get().put(2) != 3 { return 2; }
	if inferred.get().speak() != 2 { return 3; }
	if through.get().speak() != 1 { return 4; }
	if boxed.get().name_of(dog.get()) != 100 { return 5; }
	if call_with_1(move cb) != 5 { return 6; }
	return 42;
}
""".lstrip()


def test_as_interface_accepted_calls_compile_and_run(tmp_path: Path) -> None:
	exe = tmp_path / "out"
	args = _write_modules(tmp_path, {"iface": _IFACE_MODULE, "main": _AS_INTERFACE_RUN}) + ["-o", str(exe), "--dev"] + _stdlib_args()
	assert driftc_main(args) == 0, "driftc compile failed; see captured stderr"
	res = subprocess.run([str(exe)], capture_output=True, text=True, timeout=sanitizer_timeout(30))
	assert res.returncode == 42, (res.returncode, res.stdout, res.stderr)


def _package_consumer(stdlib_package, tmp_path: Path, source: str) -> subprocess.CompletedProcess[str]:
	"""Compile against the signed stdlib package instead of its sources."""
	src = tmp_path / "main.drift"
	src.write_text(source, encoding="utf-8")
	empty_stdlib = tmp_path / "_empty_stdlib"
	empty_stdlib.mkdir()
	cmd = [
		sys.executable, "-m", "lang.driftc.driftc", str(src),
		"--stdlib-root", str(empty_stdlib),
		"--target-word-bits", "64",
		"--package-root", str(stdlib_package.pkg_root),
		"--dep", f"std@{stdlib_package.version}",
		"--trust-store", str(stdlib_package.trust_path),
		"--dev", "--dev-core-trust-store", str(stdlib_package.trust_path),
		"--json",
	]
	return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=sanitizer_timeout(120))


_PACKAGE_REQUIRE = """
module m;

import std.log as log;

fn f<T>(x: &T) nothrow -> Int require T is log.ContextResolver {
	return 1;
}

pub fn main() nothrow -> Int {
	return 0;
}
""".lstrip()

_PACKAGE_AS_INTERFACE = """
module m;

import std.concurrent as conc;
import std.log as log;

pub struct Cat {
	pub n: Int
}

pub fn main() nothrow -> Int {
	val resolver = conc.arc(log.NoContextResolver());
	val _ = resolver.as_interface<type log.ContextResolver>();
	val cat = conc.arc(Cat(n = 1));
	val _ = cat.as_interface<type log.ContextResolver>();
	return 0;
}
""".lstrip()


@pytest.mark.parametrize(
	("source", "line", "code", "start"),
	[
		(_PACKAGE_REQUIRE, 5, NOT_A_TRAIT, "`require T is ContextResolver`: 'ContextResolver' is an interface."),
		# Interface and implementation both come from the package on line 12: accepted.
		(_PACKAGE_AS_INTERFACE, 14, NOT_IMPLEMENTED, "'Cat' does not implement interface "),
	],
	ids=["require", "as_interface"],
)
def test_interface_from_a_package(stdlib_package, tmp_path: Path, source: str, line: int, code: str, start: str) -> None:
	res = _package_consumer(stdlib_package, tmp_path, source)
	assert res.returncode != 0, res.stderr
	errors = [d for d in json.loads(res.stdout)["diagnostics"] if d["severity"] == "error"]
	assert [(e["line"], e["code"]) for e in errors] == [(line, code)], errors
	assert errors[0]["message"].startswith(start) and "ContextResolver" in errors[0]["message"], errors


_ALIAS_CONSUMER = """
module main;

import iface as other;

fn f<T>(x: &T) nothrow -> Int
	require T is other.RemoteFace // reject: T RemoteFace
{
	return 1;
}

pub fn main() nothrow -> Int {
	return 0;
}
""".lstrip()


def test_alias_of_an_interface_from_a_package(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	"""The alias body, and the alias private to the package it goes through, are
	known to the consumer although no source of the package is."""
	from lang.tests.driver.pkg_test_helpers import publish_v1_pkg

	lib_dir = tmp_path / "lib"
	lib_dir.mkdir()
	(lib_dir / "iface.drift").write_text(_IFACE_MODULE, encoding="utf-8")
	pkg_root, trust = tmp_path / "pkg_root", tmp_path / "trust.json"
	publish_v1_pkg(lib_dir=lib_dir, src_files=[lib_dir / "iface.drift"], package_id="iface", dest_pkg_root=pkg_root, dest_trust_path=trust, stdlib_root_override=stdlib_root())
	capsys.readouterr()
	args = _write_modules(tmp_path, {"main": _ALIAS_CONSUMER}) + ["--json", "--package-root", str(pkg_root), "--dep", "iface@0.0.0", "--trust-store", str(trust)] + _stdlib_args()
	rc = driftc_main(args)
	errors = [d for d in json.loads(capsys.readouterr().out)["diagnostics"] if d["severity"] == "error"]
	assert rc != 0
	assert [(e["line"], e["code"]) for e in errors] == [(line, NOT_A_TRAIT) for line, _, _ in _marked(_ALIAS_CONSUMER)], errors
	assert errors[0]["message"].startswith("`require T is RemoteFace`: 'RemoteFace' is an interface."), errors
