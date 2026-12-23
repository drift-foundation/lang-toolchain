# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The Python floor (lang/versions.py PYTHON_FLOOR, 3.15) is enforced by
`just venv`, `just deps-check` (tools/deps_check.py) and the deploy.

The deployed driftc/drift scies bundle the deploy interpreter's major.minor,
so a `.venv` made from an older Python would build, test and ship that older
CPython.  Each check is tested against a stand-in interpreter: a wrapper that
runs the interpreter running these tests with a `sitecustomize` that makes
`sys.version_info` report a chosen version.  No real old Python is needed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lang.versions import PYTHON_FLOOR

ROOT = Path(__file__).resolve().parents[2]

_SITECUSTOMIZE = """import collections, sys
_V = collections.namedtuple("version_info", "major minor micro releaselevel serial")
sys.version_info = _V({major}, {minor}, 0, "final", 0)
"""

# Records every invocation.  `-m venv` and `-m pip` are recorded and refused
# (exit 3 and 4) before anything runs: a test sees that the recipe got as far as
# making the venv or installing into it, without making a venv or letting pip
# touch the environment running these tests (the stand-in execs sys.executable).
_WRAPPER = """#!/bin/sh
printf '%s\\n' "$*" >> {log}
if [ "$1" = -m ] && [ "$2" = venv ]; then
	exit 3
fi
if [ "$1" = -m ] && [ "$2" = pip ]; then
	exit 4
fi
PYTHONPATH={site}${{PYTHONPATH:+:$PYTHONPATH}} exec {python} "$@"
"""


def _stand_in(where: Path, major: int, minor: int) -> tuple[Path, Path]:
	"""A python3 at where/bin/python3 that reports major.minor; returns (interpreter, invocation log)."""
	site = where / "site"
	site.mkdir(parents=True)
	(site / "sitecustomize.py").write_text(_SITECUSTOMIZE.format(major=major, minor=minor))
	log = where / "invocations.log"
	bindir = where / "bin"
	bindir.mkdir()
	py = bindir / "python3"
	py.write_text(_WRAPPER.format(log=str(log), site=str(site), python=sys.executable))
	py.chmod(0o755)
	return py, log


def _calls(log: Path) -> list[str]:
	"""Recorded invocations, minus the justfile's parse-time PYTEST_AUTO_JOBS probe (`.venv/bin/python3 tools/pytest_jobs.py`)."""
	return [line for line in log.read_text().splitlines() if line != "tools/pytest_jobs.py"]


def _env(**extra: str) -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if k not in ("DRIFT_SIGN_KEY_FILE", "DRIFT_STDLIB_AUTHOR_CLAIM", "DRIFT_STDLIB_AUTHOR_PUBKEY_B64")}
	env.update(extra)
	return env


def _checkout(tmp_path: Path) -> Path:
	"""A checkout with this justfile and the real lang/ and tools/ (symlinked), and no .venv."""
	checkout = tmp_path / "checkout"
	checkout.mkdir()
	shutil.copy2(ROOT / "justfile", checkout / "justfile")
	(checkout / "lang").symlink_to(ROOT / "lang", target_is_directory=True)
	(checkout / "tools").symlink_to(ROOT / "tools", target_is_directory=True)
	return checkout


def _just() -> str:
	just = shutil.which("just")
	assert just is not None, "just is required (tools/baton/verify.sh prerequisite)"
	return just


def test_python_floor_is_3_15() -> None:
	assert PYTHON_FLOOR == (3, 15)


def test_stand_in_reports_the_chosen_version(tmp_path: Path) -> None:
	py, _ = _stand_in(tmp_path, 3, 13)
	res = subprocess.run([str(py), "-c", "import sys; print(sys.version_info[:2])"], text=True, capture_output=True, timeout=60)
	assert res.returncode == 0, res.stderr
	assert res.stdout.strip() == "(3, 13)"


@pytest.mark.parametrize(("module", "rc"), [("venv", 3), ("pip", 4)])
def test_stand_in_refuses_venv_and_pip(tmp_path: Path, module: str, rc: int) -> None:
	py, log = _stand_in(tmp_path, 3, 13)
	res = subprocess.run([str(py), "-m", module, "--version"], text=True, capture_output=True, timeout=60)
	assert res.returncode == rc, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert res.stdout == "" and res.stderr == ""
	assert _calls(log) == [f"-m {module} --version"]


# ── just deps-check (tools/deps_check.py) ──────────────────────────────


@pytest.mark.parametrize("minor", [13, 14])
def test_deps_check_refuses_python_below_floor(tmp_path: Path, minor: int) -> None:
	py, _ = _stand_in(tmp_path, 3, minor)
	res = subprocess.run([str(py), str(ROOT / "tools" / "deps_check.py")], cwd=ROOT, env=_env(PYTHONPATH=str(ROOT)), text=True, capture_output=True, timeout=120)
	assert res.returncode == 1, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert f"Python 3.{minor} " in res.stderr
	assert "below the toolchain floor 3.15" in res.stderr
	assert "python-build-standalone" in res.stderr
	# The floor is checked first: no clang / pkg-config / compile step ran.
	assert res.stderr.count("deps-check:") == 1, res.stderr
	assert "deps-check: ok" not in res.stdout


def test_deps_check_python_only_refuses_python_below_floor(tmp_path: Path) -> None:
	py, _ = _stand_in(tmp_path, 3, 13)
	res = subprocess.run([str(py), str(ROOT / "tools" / "deps_check.py"), "--python-only"], cwd=ROOT, env=_env(PYTHONPATH=str(ROOT)), text=True, capture_output=True, timeout=120)
	assert res.returncode == 1, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert "below the toolchain floor 3.15" in res.stderr


@pytest.mark.parametrize("version", [(3, 15), (3, 16), (4, 0)])
def test_deps_check_python_only_accepts_floor_and_newer(tmp_path: Path, version: tuple[int, int]) -> None:
	py, _ = _stand_in(tmp_path, *version)
	res = subprocess.run([str(py), str(ROOT / "tools" / "deps_check.py"), "--python-only"], cwd=ROOT, env=_env(PYTHONPATH=str(ROOT)), text=True, capture_output=True, timeout=120)
	assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert res.stdout.strip() == "deps-check: python ok"


# ── the deploy ─────────────────────────────────────────────────────────


def test_deploy_refuses_python_below_floor_before_building(tmp_path: Path) -> None:
	py, _ = _stand_in(tmp_path / "py", 3, 13)
	dest = tmp_path / "out" / "dest"
	claim = tmp_path / "std.author-claim"
	claim.write_text("{}")
	key = tmp_path / "certifier.seed"
	key.write_text("AAAA")
	cmd = [str(py), str(ROOT / "tools" / "deploy" / "deploy.py"), "--dest", str(dest), "--stdlib-author-claim", str(claim), "--stdlib-author-pubkey-b64", "AAAA", "--certifier-key-file", str(key)]
	res = subprocess.run(cmd, cwd=ROOT, env=_env(PYTHONPATH=str(ROOT)), text=True, capture_output=True, timeout=120)
	assert res.returncode == 1, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert "is 3.13, below the toolchain floor 3.15" in res.stderr
	assert "python-build-standalone" in res.stderr
	# Refused before the metadata, runtime-archive or PEX steps.
	assert "[deploy]" not in res.stdout
	assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("step", ["build_driftc_pex", "build_drift_pex"])
def test_pex_steps_refuse_python_below_floor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], step: str) -> None:
	from tools.deploy.steps import pex as pex_step

	def _no_build(*args: object, **kwargs: object) -> None:
		raise AssertionError("pex was run below the Python floor")

	monkeypatch.setattr(pex_step.subprocess, "run", _no_build)
	monkeypatch.setattr(pex_step.sys, "version_info", (3, 13, 7, "final", 0))
	dist = tmp_path / "dist"
	with pytest.raises(SystemExit) as exc:
		getattr(pex_step, step)(ROOT, dist)
	assert exc.value.code == 1
	assert "is 3.13, below the toolchain floor 3.15" in capsys.readouterr().err
	assert not dist.exists()


@pytest.mark.parametrize("version", [(3, 15, 3, "final", 0), (3, 16, 0, "final", 0)])
def test_require_python_floor_accepts_floor_and_newer(monkeypatch: pytest.MonkeyPatch, version: tuple) -> None:
	from tools.deploy.steps import pex as pex_step

	monkeypatch.setattr(pex_step.sys, "version_info", version)
	pex_step.require_python_floor()


def test_just_deploy_refuses_venv_below_floor(tmp_path: Path) -> None:
	checkout = _checkout(tmp_path)
	_, log = _stand_in(checkout / ".venv", 3, 13)
	res = subprocess.run([_just(), "deploy", "--dest", str(tmp_path / "dest")], cwd=checkout, env=_env(), text=True, capture_output=True, timeout=120)
	assert res.returncode != 0, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert "below the toolchain floor 3.15" in res.stderr
	# Refused before the author prepublish step (which would ask for a key) and before deploy.py.
	assert "DRIFT_SIGN_KEY_FILE" not in res.stderr
	assert not (checkout / "build").exists()
	assert _calls(log) == ["tools/deps_check.py --python-only --quiet"]


# ── just venv ──────────────────────────────────────────────────────────


def test_venv_python_defaults_to_python3_15() -> None:
	res = subprocess.run([_just(), "--justfile", str(ROOT / "justfile"), "--evaluate", "VENV_PYTHON"], cwd=ROOT, text=True, capture_output=True, timeout=60)
	assert res.returncode == 0, res.stderr
	assert res.stdout == "python3.15"


def test_venv_refuses_venv_python_below_floor(tmp_path: Path) -> None:
	checkout = _checkout(tmp_path)
	py, log = _stand_in(tmp_path / "py", 3, 13)
	res = subprocess.run([_just(), f"VENV_PYTHON={py}", "venv"], cwd=checkout, env=_env(), text=True, capture_output=True, timeout=120)
	assert res.returncode != 0, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert "below the toolchain floor 3.15" in res.stderr
	assert "[venv] error: refusing to make ./.venv" in res.stderr
	assert not (checkout / ".venv").exists()
	assert _calls(log) == ["tools/deps_check.py --python-only --quiet"]


def test_venv_makes_venv_from_venv_python_at_floor(tmp_path: Path) -> None:
	checkout = _checkout(tmp_path)
	py, log = _stand_in(tmp_path / "py", 3, 15)
	res = subprocess.run([_just(), f"VENV_PYTHON={py}", "venv"], cwd=checkout, env=_env(), text=True, capture_output=True, timeout=120)
	# The stand-in records `-m venv .venv` and fails it (exit 3), so no venv is made.
	assert res.returncode != 0, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert f"[venv] creating ./.venv from {py}" in res.stdout
	assert _calls(log) == ["tools/deps_check.py --python-only --quiet", "-m venv .venv"]


def test_venv_refuses_missing_venv_python(tmp_path: Path) -> None:
	checkout = _checkout(tmp_path)
	missing = tmp_path / "no-such-python3.15"
	res = subprocess.run([_just(), f"VENV_PYTHON={missing}", "venv"], cwd=checkout, env=_env(), text=True, capture_output=True, timeout=120)
	assert res.returncode != 0, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert f"VENV_PYTHON '{missing}' not found" in res.stderr
	assert not (checkout / ".venv").exists()


def test_venv_refuses_existing_venv_below_floor(tmp_path: Path) -> None:
	checkout = _checkout(tmp_path)
	_, log = _stand_in(checkout / ".venv", 3, 13)
	marker = checkout / ".venv" / "pyvenv.cfg"
	marker.write_text("version = 3.13.7\n")
	res = subprocess.run([_just(), "venv"], cwd=checkout, env=_env(), text=True, capture_output=True, timeout=120)
	assert res.returncode != 0, f"stdout={res.stdout}\nstderr={res.stderr}"
	assert "below the toolchain floor 3.15" in res.stderr
	assert "[venv] error: ./.venv failed the Python floor check; remove it" in res.stderr
	# Left in place, and nothing was (re)installed into it.
	assert marker.read_text() == "version = 3.13.7\n"
	assert _calls(log) == ["tools/deps_check.py --python-only --quiet"]
