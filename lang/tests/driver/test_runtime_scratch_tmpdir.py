# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""A compiled program's temp location is $TMPDIR when set and non-empty, else /tmp.

Two run-time defaults are covered by one program: the path returned by
`std.env.drift_tmp_path` and the place where a SIGUSR2 liveness dump lands.
An explicit DRIFT_TMP_ROOT or DRIFT_LIVENESS_* setting still wins.

A runtime that breaks the rule must fail here without touching the shared /tmp:
the program creates the helper's file only at the exact path the test expects,
and every dump runs with a preloaded library that confines file creation.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from lang.codegen.llvm.test_utils import sanitizer_timeout

ROOT = Path(__file__).resolve().parents[3]
_VARS = ("TMPDIR", "DRIFT_TMP_ROOT", "DRIFT_LIVENESS_JSON_PATH", "DRIFT_LIVENESS_DUMP_DIR", "DRIFT_LIVENESS_TEXT")

# Preloaded into every program that dumps. A file it would create outside
# $CONFINE_TO is created under the same name in $CONFINE_STRAY instead.
_CONFINE_SOURCE = """\
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int open(const char *path, int flags, ...) {
	int (*real)(const char *, int, ...) = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open");
	const char *to = getenv("CONFINE_TO");
	char moved[4096];
	va_list ap;
	va_start(ap, flags);
	int mode = (flags & O_CREAT) ? va_arg(ap, int) : 0;
	va_end(ap);
	if ((flags & O_CREAT) && (strncmp(path, to, strlen(to)) != 0 || path[strlen(to)] != '/')) {
		const char *slash = strrchr(path, '/');
		snprintf(moved, sizeof(moved), "%s/%s", getenv("CONFINE_STRAY"), slash ? slash + 1 : path);
		path = moved;
	}
	return real(path, flags, mode);
}
"""

# Prints the helper's path, after creating a file there if it is the path that
# $PROBE_WRITE names, then stays alive if asked.
_SOURCE = """\
module main;
import std.concurrent as conc;
import std.console as cons;
import std.env as env;
import std.io as io;

pub fn main() nothrow -> Int {
	val path = env.drift_tmp_path("probe.bin");
	match env.get("PROBE_WRITE") {
		Optional::Some(expected) => {
			if path == expected {
				match io.file_builder(path).read(false).write(true).create(true).truncate(true).timeout(conc.Duration(millis = 5000)).build() {
					default => { }
				}
			}
		},
		default => { }
	}
	cons.println(path);
	if env.has("PROBE_STAY") {
		match conc.sleep(conc.Duration(millis = 600000)) { default => { } }
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def probe(tmp_path_factory) -> Path:
	work = tmp_path_factory.mktemp("runtime_scratch")
	src = work / "main.drift"
	src.write_text(_SOURCE)
	out = work / "probe"
	res = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", str(ROOT / "stdlib"), str(src), "--entry", "main::main", "-o", str(out)], cwd=ROOT, capture_output=True, text=True, timeout=sanitizer_timeout(180))
	assert res.returncode == 0, res.stderr[:2000]
	return out


@pytest.fixture(scope="module")
def confine_lib(tmp_path_factory) -> Path:
	work = tmp_path_factory.mktemp("confine")
	src = work / "confine.c"
	src.write_text(_CONFINE_SOURCE)
	out = work / "confine.so"
	res = subprocess.run(["clang", "-shared", "-fPIC", str(src), "-o", str(out), "-ldl"], env={**os.environ, "TMPDIR": str(work)}, capture_output=True, text=True, timeout=sanitizer_timeout(60))
	assert res.returncode == 0, res.stderr[:2000]
	return out


def _env(**settings) -> dict[str, str]:
	env = {key: value for key, value in os.environ.items() if key not in _VARS and not key.startswith(("PROBE_", "CONFINE_"))}
	env.update({key: str(value) for key, value in settings.items()})
	return env


def _helper_path(probe: Path, **settings) -> str:
	res = subprocess.run([str(probe)], env=_env(**settings), capture_output=True, text=True, timeout=sanitizer_timeout(20))
	assert res.returncode == 0, res.stderr[:2000]
	return res.stdout.removesuffix("\n")


def _wait_for(proc: subprocess.Popen, what: str, found: Callable, seconds: int):
	deadline = time.monotonic() + sanitizer_timeout(seconds)
	while not (result := found()):
		assert proc.poll() is None, f"program exited with {proc.returncode} before {what}"
		assert time.monotonic() < deadline, f"timed out waiting for {what}"
		time.sleep(0.05)
	return result


@pytest.fixture
def dump(probe, confine_lib, tmp_path) -> Callable:
	"""Signal a running program and check where its dump goes.

	`expected` is the path the program must report (%p = pid). With `stray` the
	path is outside the test's directory, so the file must be the confined one.
	"""
	def run(expected: "str | Path", stray: bool = False, **settings) -> None:
		stray_dir = tmp_path / "stray"
		stray_dir.mkdir(exist_ok=True)
		out, err = tmp_path / "stdout", tmp_path / "stderr"
		with out.open("w") as out_file, err.open("w") as err_file:
			proc = subprocess.Popen([str(probe)], env=_env(PROBE_STAY=1, LD_PRELOAD=confine_lib, CONFINE_TO=tmp_path, CONFINE_STRAY=stray_dir, **settings), stdout=out_file, stderr=err_file)
		try:
			_wait_for(proc, "the program to start", lambda: out.read_text().endswith("probe.bin\n"), 20)
			os.kill(proc.pid, signal.SIGUSR2)
			# The runtime writes this line after it has closed the JSON file.
			line = _wait_for(proc, "the json= line", lambda: re.search(r"^\[drift:liveness\] json=(.*)\n", err.read_text(), re.M), 20)
		finally:
			proc.kill()
			proc.wait(timeout=10)
		assert line[1].replace(str(proc.pid), "%p") == str(expected).replace(str(proc.pid), "%p")
		landed = stray_dir / Path(line[1]).name if stray else Path(line[1])
		snap = json.loads(landed.read_text())
		assert snap["schema"] == "drift.liveness.v1" and snap["pid"] == proc.pid
		assert list(stray_dir.iterdir()) == ([landed] if stray else [])
	return run


def test_env_helper_follows_tmpdir(probe, tmp_path):
	team = tmp_path / "team" / "ttl" / "4h"
	team.mkdir(parents=True)
	assert _helper_path(probe, TMPDIR=team, PROBE_WRITE=team / "probe.bin") == f"{team}/probe.bin"
	assert (team / "probe.bin").is_file()


@pytest.mark.parametrize("setting", ["/tmp", "/tmp/team", "/srv/tmp", "tmp"])  # drift-tmp-root-audit: allow paths only printed, never written
def test_env_helper_takes_tmpdir_as_it_is(probe, setting):
	assert _helper_path(probe, TMPDIR=setting) == f"{setting}/probe.bin"


@pytest.mark.parametrize("settings", [{}, {"TMPDIR": ""}], ids=["unset", "empty"])
def test_env_helper_falls_back_to_tmp(probe, settings):
	assert _helper_path(probe, **settings) == "/tmp/probe.bin"  # drift-tmp-root-audit: allow path only printed, never written


def test_env_helper_drift_tmp_root_wins(probe, tmp_path):
	assert _helper_path(probe, TMPDIR=tmp_path / "team", DRIFT_TMP_ROOT=tmp_path / "root") == f"{tmp_path}/root/probe.bin"


@pytest.mark.parametrize("name", ["team", "team%p"])
def test_liveness_dump_follows_tmpdir(dump, tmp_path, name):
	"""TMPDIR is a directory name, not a template: a `%p` in it stays as it is."""
	team = tmp_path / name
	team.mkdir()
	dump(team / "drift-runtime.%p.liveness.json", TMPDIR=team)
	assert len(list(team.iterdir())) == 1


@pytest.mark.parametrize("settings", [{}, {"TMPDIR": ""}, {"TMPDIR": "/tmp"}], ids=["unset", "empty", "tmp"])  # drift-tmp-root-audit: allow the preloaded library redirects the write
def test_liveness_dump_falls_back_to_tmp(dump, settings):
	dump("/tmp/drift-runtime.%p.liveness.json", stray=True, **settings)  # drift-tmp-root-audit: allow the preloaded library redirects the write


def test_liveness_explicit_settings_win(dump, tmp_path):
	team, dumps = tmp_path / "team", tmp_path / "dumps"
	team.mkdir()
	dumps.mkdir()
	dump(dumps / "drift-runtime.%p.liveness.json", TMPDIR=team, DRIFT_LIVENESS_DUMP_DIR=dumps)
	dump(dumps / "own-%p.json", TMPDIR=team, DRIFT_LIVENESS_DUMP_DIR=team, DRIFT_LIVENESS_JSON_PATH=dumps / "own-%p.json")
	assert not list(team.iterdir())
