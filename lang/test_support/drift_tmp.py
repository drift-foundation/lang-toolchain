# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Janitor-safe session-scoped scratch root for Drift tooling and tests.

Invariant
---------
Any artifact a Drift process writes under /tmp must live inside
``$DRIFT_TMP_ROOT`` so a janitor can later sweep stale sessions with a
single ``rm -rf`` — regardless of whether the creating process exited
cleanly, was OOM-killed, or was SIGKILLed.

``/tmp`` is memory-backed on most Linux setups (tmpfs), so a bad kill
during a heavy test or agent session can wedge the machine.  Cleanup
hooks (``try/finally``, ``TemporaryDirectory``, shell ``trap``) do not
run on SIGKILL, so the safety net is *namespace*, not graceful cleanup.

Usage
-----
``session_root()`` is the primary entry point.  It returns
``Path("$DRIFT_TMP_ROOT")`` — creating it lazily and writing the chosen
value back into ``os.environ`` so subprocesses inherit it.

``drift_tempdir()`` / ``drift_mkdtemp()`` / ``drift_mkstemp()`` are thin
wrappers that pin ``dir=session_root()`` so the result is guaranteed to
live in the Drift namespace, even if a caller forgets.

``begin_session()`` is what a TEST entrypoint (root ``conftest.py``, the
four standalone e2e runners) calls instead: the same root, plus its
lifecycle (delete after a clean run, keep and name it otherwise, delete
week-old leftovers).  See :class:`TmpSession` for the rules.

Pytest tests should prefer the built-in ``tmp_path`` fixture; the
top-level ``conftest.py`` exports ``PYTEST_DEBUG_TEMPROOT`` so pytest's
own tmp tree lands under the session root automatically.
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import signal
import sys
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path

_ENV = "DRIFT_TMP_ROOT"
_KEEP_ENV = "DRIFT_KEEP_TMP"
_DEFAULT_BASE = Path("/tmp/drift/ttl/1d")  # drift-tmp-root-audit: allow Drift's daily scratch bucket

# A kept session older than this is deleted when a later session starts.
RETENTION_DAYS = 7

# Only prune sessions under a dedicated test base, never a shared TMPDIR.
_SESSION_NAME_RE = re.compile(r"session-(\d+)-(\d+)")


def session_root(base: "str | os.PathLike[str] | None" = None) -> Path:
	"""Return $DRIFT_TMP_ROOT, initializing it if unset.

	If $DRIFT_TMP_ROOT is already set (parent shell, agent harness, or an
	earlier call in this process), reuse it verbatim — a user override
	always wins.  Otherwise create a session and export the choice so
	child processes inherit the same root.

	Repo gates pass a disk-backed ``<repo>/build/tmp`` base for their
	``session-$PID-$timestamp`` directories.  Without a base, use
	``$TMPDIR/drift-session-$PID-$timestamp`` to distinguish Drift scratch
	from other tools in the caller's bucket.  An unset, empty or plain
	/tmp TMPDIR selects Drift's daily bucket with the session- prefix.

	The returned directory exists.  A picked one is always new: a name that
	is already taken (another container sharing ``base`` can have the same
	pid in the same second) is never adopted, the next free stamp is used.
	"""
	root = os.environ.get(_ENV)
	if root:
		p = Path(root)
		p.mkdir(parents=True, exist_ok=True)
		return p
	prefix = "session"
	if base is None:
		tmpdir = os.environ.get("TMPDIR")
		if tmpdir and Path(tmpdir).resolve() != Path("/tmp").resolve():
			base = Path(tmpdir).absolute()
			prefix = "drift-session"
		else:
			base = _DEFAULT_BASE
	Path(base).mkdir(parents=True, exist_ok=True)
	stamp = int(time.time())
	while True:
		p = Path(base) / f"{prefix}-{os.getpid()}-{stamp}"
		try:
			p.mkdir()  # exclusive: fails if the name exists
			break
		except FileExistsError:
			stamp += 1
	os.environ[_ENV] = str(p)
	return p


@contextmanager
def tool_scratch(base: "str | os.PathLike[str] | None" = None):
	"""Give CLI subprocesses that only read TMPDIR the Drift session root.

	Restore the process environment even on failure. Only remove an empty
	root we created here. Caller-owned roots and test sessions retain their
	own lifecycle, and leftover artifacts remain available for inspection.
	"""
	previous = {key: os.environ.get(key) for key in (_ENV, "TMPDIR")}
	root = session_root(base=base).absolute()
	try:
		os.environ["TMPDIR"] = str(root)
		yield root
	finally:
		for key, value in previous.items():
			if value is None:
				os.environ.pop(key, None)
			else:
				os.environ[key] = value
		if not previous[_ENV]:
			with suppress(OSError):
				root.rmdir()


def drift_tempdir(prefix: str = "tmp", suffix: str = "") -> "tempfile.TemporaryDirectory[str]":
	"""``tempfile.TemporaryDirectory`` pinned under :func:`session_root`."""
	return tempfile.TemporaryDirectory(dir=str(session_root()), prefix=prefix, suffix=suffix)


def drift_mkdtemp(prefix: str = "tmp", suffix: str = "") -> str:
	"""``tempfile.mkdtemp`` pinned under :func:`session_root`.

	Caller owns cleanup.  Prefer :func:`drift_tempdir` (context manager).
	"""
	return tempfile.mkdtemp(dir=str(session_root()), prefix=prefix, suffix=suffix)


def drift_mkstemp(prefix: str = "tmp", suffix: str = ""):
	"""``tempfile.mkstemp`` pinned under :func:`session_root`."""
	return tempfile.mkstemp(dir=str(session_root()), prefix=prefix, suffix=suffix)


def _keep_requested() -> bool:
	return os.environ.get(_KEEP_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _pid_alive(pid: int) -> bool:
	if pid <= 0:
		return False  # 0 and negatives address process groups, never a session
	try:
		os.kill(pid, 0)
	except (ProcessLookupError, OverflowError):
		return False
	except PermissionError:
		return True  # exists, owned by another user
	return True


def _remove_tree(path: Path) -> bool:
	"""Delete ``path``; True when nothing is left.  Never raises OSError."""
	shutil.rmtree(path, ignore_errors=True)
	if path.is_dir():
		# A test may leave directories without write/search permission.
		try:
			path.chmod(0o700)
			for parent, subdirs, _files in os.walk(path):
				for name in subdirs:
					sub = Path(parent) / name
					if not sub.is_symlink():
						sub.chmod(0o700)
		except OSError:
			pass
		shutil.rmtree(path, ignore_errors=True)
	return not os.path.lexists(path)


def prune_old_sessions(base: "str | os.PathLike[str]", now: "float | None" = None) -> list[Path]:
	"""Delete the leftover ``session-<pid>-<stamp>`` dirs under ``base`` that
	are older than :data:`RETENTION_DAYS`; return the ones deleted.

	A session is deleted only when BOTH hold:

	* its age is over the limit, counted from the later of the start time in
	  its name and the directory's mtime (last entry added or removed at its
	  top level), so a long run counts from its last visible activity;
	* no process has the pid in its name.  A recycled pid only delays the
	  deletion to a later session start.  The pid says nothing about a
	  session of another container or host sharing ``base``; there the age
	  alone protects it.

	Anything not named like a session, and any symlink, is left alone.
	"""
	limit = (time.time() if now is None else now) - RETENTION_DAYS * 86400
	stale: list[Path] = []
	try:
		entries = sorted(Path(base).iterdir())
	except OSError:
		return []
	for entry in entries:
		m = _SESSION_NAME_RE.fullmatch(entry.name)
		if m is None or entry.is_symlink() or not entry.is_dir():
			continue
		try:
			last_active = max(int(m.group(2)), entry.stat().st_mtime)
		except OSError:
			continue  # a concurrent session start is deleting it
		if last_active < limit and not _pid_alive(int(m.group(1))):
			stale.append(entry)
	if not stale:
		return []
	print(f"[drift-tmp] deleting {len(stale)} session temp root(s) older than {RETENTION_DAYS} days under {base}", file=sys.stderr, flush=True)
	removed: list[Path] = []
	for entry in stale:
		if _remove_tree(entry):
			removed.append(entry)
		else:
			print(f"[drift-tmp] could not delete {entry}", file=sys.stderr, flush=True)
	return removed


class TmpSession:
	"""Lifecycle of one test session's temp root.

	* The session is clean only if :meth:`finish` was told so.  Everything
	  else (a failure, an exception, Ctrl-C, SIGTERM, a crash) leaves it not
	  clean, and its files are kept as evidence.
	* A clean session deletes the root it created, at interpreter exit, after
	  pytest's own exit handlers.  ``DRIFT_KEEP_TMP=1`` keeps it.
	* A kept root's path is printed to stderr at exit.  Only a death Python
	  cannot see (SIGKILL, SIGSEGV) leaves no message.
	* A root that came in through ``$DRIFT_TMP_ROOT`` belongs to the caller
	  and is never deleted.  After a clean run only paths registered with
	  :meth:`own` go; loose files other code put there cannot be told from
	  the caller's and stay.

	Processes that merely inherit the root (xdist workers, pool workers)
	construct a session too, but never :meth:`start` it: it does nothing.
	"""

	def __init__(self, base: "str | os.PathLike[str]") -> None:
		self.base = Path(base)
		# With the variable unset, session_root() makes a directory that did
		# not exist before; only such a root may be deleted.
		self.created = not os.environ.get(_ENV)
		self.root = session_root(base=base)
		self._pid = os.getpid()
		self._started = False
		self._clean = False
		self._owned: list[Path] = []
		self._stderr_fd: "int | None" = None
		atexit.register(self._close)

	def start(self) -> None:
		"""Call once, in the session's main process, with stderr uncaptured.

		Deletes week-old sessions under ``base`` (skipped with a caller's
		root: this session adds nothing to ``base``) and arranges for SIGTERM
		and SIGHUP, e.g. from ``timeout``, to name the kept root.
		"""
		if self._started:
			return
		self._started = True
		if threading.current_thread() is threading.main_thread():
			try:
				# A private copy: pytest redirects fd 2 while a test runs.
				self._stderr_fd = os.dup(2)
			except OSError:
				pass
			for sig in (signal.SIGTERM, signal.SIGHUP):
				if signal.getsignal(sig) is signal.SIG_DFL:
					signal.signal(sig, self._on_signal)
		if self.created:
			prune_old_sessions(self.base)

	def own(self, path: "str | os.PathLike[str]") -> None:
		"""Register a path this session created inside a caller's root."""
		p = Path(path).resolve()
		if self.root.resolve() in p.parents:
			self._owned.append(p)

	def finish(self, *, clean: bool) -> None:
		"""Record the final outcome.  ``clean``: no failure and no error."""
		self._clean = clean

	def _kept_message(self) -> str:
		return f"[drift-tmp] session temp root kept: {self.root}"

	def _on_signal(self, signum: int, _frame: object) -> None:
		# A forked child inherits the handler but is not the session.
		if os.getpid() == self._pid and self._stderr_fd is not None:
			try:
				os.write(self._stderr_fd, f"\n{self._kept_message()}\n".encode())
			except OSError:
				pass
		signal.signal(signum, signal.SIG_DFL)
		os.kill(os.getpid(), signum)

	def _close(self) -> None:
		if os.getpid() != self._pid or not (self.created or self._started):
			return
		if not self._clean or _keep_requested():
			print(self._kept_message(), file=sys.stderr, flush=True)
			return
		for path in [self.root] if self.created else self._owned:
			if not _remove_tree(path):
				print(f"[drift-tmp] could not delete {path}", file=sys.stderr, flush=True)


def begin_session(base: "str | os.PathLike[str]") -> TmpSession:
	"""Resolve the temp root of a test entrypoint and bind its lifecycle.

	Same root as ``session_root(base=base)``.  The entrypoint then calls
	``start()`` when it begins running and ``finish(clean=...)`` once its
	final outcome is known.
	"""
	return TmpSession(base)


__all__ = ("RETENTION_DAYS", "TmpSession", "begin_session", "prune_old_sessions", "session_root", "tool_scratch", "drift_tempdir", "drift_mkdtemp", "drift_mkstemp")
