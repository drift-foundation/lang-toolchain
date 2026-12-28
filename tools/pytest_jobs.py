#!/usr/bin/env python3
"""Print the recommended `pytest -n` worker count.

Override order (highest to lowest):
  1. `DRIFT_TEST_JOBS` env var — the unified test-parallelism knob.
     Set this to control concurrency across every test runner the just
     recipes invoke (pytest-managed suites, codegen e2e runner, package
     consumer runner, ownership-matrix package runner, pex e2e runner).
     Accepts a positive integer; anything else is ignored.
  2. Default: the CPUs this process may actually use, i.e. the smallest of
     - the host's physical core count (from /proc/cpuinfo, logical
       `os.cpu_count()` as fallback);
     - the number of CPUs in the process affinity mask (`taskset`, cpusets);
     - the cgroup CPU quota rounded up to whole CPUs (`docker --cpus 2`
       gives 2). The quota is a time limit, not a mask, so it shows in
       neither /proc/cpuinfo nor the affinity mask.
     A limit that is absent or unreadable does not count. The result is at
     least 1.

An explicit `-n` / `--jobs` on a runner wins over both.

This module is the only place the rule is written. The justfile, the Baton
gate (`tools/baton/verify.sh`) and `drift_test_run.py` call it, and so do the
standalone runners `runner.py`, `pkg_consumer_runner.py`, `pex_e2e_runner.py`
and `__ownership_matrix__/pkgb_runner.py` under `lang/tests/codegen/e2e/`.
It ships in the deployed bundle as `lib/tools/drift_pytest_jobs.py`.

Why every usable core, not half: a half-default leaves half the box idle on
every run to hedge against a scenario that proper coordination already
prevents. Concurrency between lanes is bounded by `flocker` (see
https://github.com/drift-foundation/flocker), the host-local slot cap — lanes wrapped under a shared
flocker key run one-at-a-time, so a second lane cannot start while the
first holds the slot. The dev-loop (`just test`) runs lanes sequentially
anyway. The only way two lanes oversubscribe is an orchestrator fanning
them out **without** a shared flocker key; that caller owns the fix —
trim via `DRIFT_TEST_JOBS`, or `flocker`-wrap the lanes under one key.

Memory is not part of the rule. A lane that runs out of memory at this
default (e.g. RAM-heavy valgrind on a small host) is that lane's
responsibility: mark it `mode: serial` in its plan, or set `DRIFT_TEST_JOBS`.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

CGROUP_ROOT = Path("/sys/fs/cgroup")
CPUINFO = Path("/proc/cpuinfo")


def _physical_cpu_count_linux(cpuinfo: Path) -> int | None:
	try:
		text = cpuinfo.read_text(encoding="utf-8", errors="ignore")
	except OSError:
		return None
	blocks = [b for b in text.split("\n\n") if b.strip()]
	cores: set[tuple[str, str]] = set()
	for block in blocks:
		physical_id: str | None = None
		core_id: str | None = None
		for line in block.splitlines():
			if ":" not in line:
				continue
			k, v = line.split(":", 1)
			key = k.strip().lower()
			val = v.strip()
			if key == "physical id":
				physical_id = val
			elif key == "core id":
				core_id = val
		if physical_id is not None and core_id is not None:
			cores.add((physical_id, core_id))
	if cores:
		return len(cores)
	return None


def physical_cpus(cpuinfo: Path = CPUINFO) -> int:
	"""Physical cores; the logical count where cpuinfo is missing, unreadable or silent."""
	return _physical_cpu_count_linux(cpuinfo) or os.cpu_count() or 1


def affinity_cpus() -> int | None:
	"""CPUs in this process's affinity mask; None where the OS has no such call or refuses it."""
	if not hasattr(os, "sched_getaffinity"):
		return None
	try:
		return len(os.sched_getaffinity(0))
	except OSError:
		return None


def cgroup_quota_cpus(root: Path = CGROUP_ROOT) -> int | None:
	"""The cgroup CPU quota in whole CPUs, rounded up; None when there is no limit.

	v2 has one file, `cpu.max`, holding "<quota> <period>" or "max <period>".
	v1 has a file for each number, with quota -1 for no limit.  A file that is
	missing, unreadable or malformed means no limit.
	"""
	for names in (("cpu.max",), ("cpu/cpu.cfs_quota_us", "cpu/cpu.cfs_period_us")):
		try:
			quota, period = (int(field) for field in " ".join((root / name).read_text(encoding="ascii") for name in names).split())
		except (OSError, ValueError):
			continue
		if quota > 0 and period > 0:
			return -(-quota // period)
	return None


def recommended_workers(*, cgroup_root: Path = CGROUP_ROOT, affinity: Callable[[], int | None] = affinity_cpus, physical: Callable[[], int] = physical_cpus) -> int:
	"""The job count to use when the caller gave none.  The parameters are for tests."""
	# 1. Unified env var first — explicit operator override, honored as-is.
	env_jobs = os.environ.get("DRIFT_TEST_JOBS", "").strip()
	if env_jobs:
		try:
			n = int(env_jobs)
			if n > 0:
				return n
		except ValueError:
			pass
	# 2. Default: the CPUs this process may use.  See the module docstring.
	limits = (physical(), affinity(), cgroup_quota_cpus(cgroup_root))
	return max(1, min(n for n in limits if n is not None))


def main() -> int:
	print(recommended_workers())
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
