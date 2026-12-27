# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""The default job count follows the CPUs the process may use.

A container started with `docker --cpus 2` sees every host core; only its
cgroup quota says 2.  Every case here passes a fake cgroup root, affinity and
physical core count, so nothing depends on the machine running the test.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tools import pytest_jobs

PHYSICAL = 16


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("DRIFT_TEST_JOBS", raising=False)


def _jobs(cgroup_root: Path, affinity: int | None = 32, physical: int = PHYSICAL) -> int:
	return pytest_jobs.recommended_workers(cgroup_root=cgroup_root, affinity=lambda: affinity, physical=lambda: physical)


def _v2(root: Path, text: str) -> Path:
	(root / "cpu.max").write_text(text, encoding="ascii")
	return root


def _v1(root: Path, quota: str, period: str) -> Path:
	(root / "cpu").mkdir()
	(root / "cpu" / "cpu.cfs_quota_us").write_text(quota, encoding="ascii")
	(root / "cpu" / "cpu.cfs_period_us").write_text(period, encoding="ascii")
	return root


@pytest.mark.parametrize("cpu_max, expected", [
	("200000 100000\n", 2),
	("150000 100000\n", 2),
	("50000 100000\n", 1),
	("3200000 100000\n", PHYSICAL),
	("max 100000\n", PHYSICAL),
	("", PHYSICAL),
	("garbage\n", PHYSICAL),
	("200000 0\n", PHYSICAL),
])
def test_cgroup_v2_quota(tmp_path: Path, cpu_max: str, expected: int) -> None:
	assert _jobs(_v2(tmp_path, cpu_max)) == expected


@pytest.mark.parametrize("quota, expected", [("200000\n", 2), ("150000\n", 2), ("-1\n", PHYSICAL)])
def test_cgroup_v1_quota(tmp_path: Path, quota: str, expected: int) -> None:
	assert _jobs(_v1(tmp_path, quota, "100000\n")) == expected


def test_missing_cgroup_files_mean_no_limit(tmp_path: Path) -> None:
	assert _jobs(tmp_path) == PHYSICAL
	assert _jobs(tmp_path / "absent") == PHYSICAL


def test_unreadable_cgroup_file_means_no_limit(tmp_path: Path) -> None:
	# A directory in the file's place fails to read for every user, root included.
	(tmp_path / "cpu.max").mkdir()
	assert _jobs(tmp_path) == PHYSICAL


def test_affinity_mask_limits_without_quota(tmp_path: Path) -> None:
	assert _jobs(tmp_path, affinity=3) == 3


def test_no_affinity_call_on_this_os_means_no_limit(tmp_path: Path) -> None:
	assert _jobs(tmp_path, affinity=None) == PHYSICAL


def test_smallest_limit_wins(tmp_path: Path) -> None:
	_v2(tmp_path, "800000 100000\n")
	assert _jobs(tmp_path, affinity=2) == 2
	assert _jobs(tmp_path) == 8
	assert _jobs(tmp_path, physical=4) == 4


def test_env_override_wins_over_every_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("DRIFT_TEST_JOBS", "5")
	assert _jobs(_v2(tmp_path, "200000 100000\n"), affinity=3) == 5
	assert _jobs(tmp_path, affinity=1, physical=1) == 5


@pytest.mark.parametrize("value", ["0", "-3", "many", "2.5", " "])
def test_invalid_env_override_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
	monkeypatch.setenv("DRIFT_TEST_JOBS", value)
	assert _jobs(_v2(tmp_path, "200000 100000\n")) == 2


def test_affinity_reads_the_process_mask(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pytest_jobs.os, "sched_getaffinity", lambda pid: {0, 4, 9}, raising=False)
	assert pytest_jobs.affinity_cpus() == 3
	monkeypatch.delattr(pytest_jobs.os, "sched_getaffinity")
	assert pytest_jobs.affinity_cpus() is None


def test_cpuinfo_counts_physical_cores(tmp_path: Path) -> None:
	cpuinfo = tmp_path / "cpuinfo"
	cpuinfo.write_text("".join(f"processor : {i}\nphysical id : 0\ncore id : {i % 2}\n\n" for i in range(4)), encoding="ascii")
	assert pytest_jobs.physical_cpus(cpuinfo) == 2


@pytest.mark.parametrize("unreadable", [False, True], ids=["missing", "unreadable"])
def test_unavailable_cpuinfo_falls_back_to_logical_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unreadable: bool) -> None:
	cpuinfo = tmp_path / "cpuinfo"
	if unreadable:
		cpuinfo.mkdir()
	monkeypatch.setattr(pytest_jobs.os, "cpu_count", lambda: 12)
	physical = lambda: pytest_jobs.physical_cpus(cpuinfo)
	assert pytest_jobs.recommended_workers(cgroup_root=tmp_path, affinity=lambda: None, physical=physical) == 12
	_v2(tmp_path, "200000 100000\n")
	assert pytest_jobs.recommended_workers(cgroup_root=tmp_path, affinity=lambda: None, physical=physical) == 2


def test_refused_affinity_call_means_no_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	def refuse(pid: int) -> set[int]:
		raise PermissionError(1, "Operation not permitted")
	monkeypatch.setattr(pytest_jobs.os, "sched_getaffinity", refuse, raising=False)
	assert pytest_jobs.recommended_workers(cgroup_root=tmp_path, physical=lambda: PHYSICAL) == PHYSICAL
	_v2(tmp_path, "200000 100000\n")
	assert pytest_jobs.recommended_workers(cgroup_root=tmp_path, physical=lambda: PHYSICAL) == 2
