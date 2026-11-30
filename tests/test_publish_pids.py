"""Unit tests for cgroup pids / ibsrv CPU affinity helpers."""

from __future__ import annotations

import pytest

from core.publish.pids import (
    PidsSnapshot,
    estimate_ibsrv_peak_pids,
    needs_cpu_affinity,
    resolve_ibsrv_cpu_affinity,
)


def test_estimate_scales_with_cpus() -> None:
    low = estimate_ibsrv_peak_pids(cpus=2, current=30)
    high = estimate_ibsrv_peak_pids(cpus=16, current=30)
    assert high > low
    assert high > 400


def test_needs_affinity_docker_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEC_IBSRV_CPUSET", raising=False)
    snap = PidsSnapshot(max=512, current=30, cpus=16)
    assert needs_cpu_affinity(snap) is True


def test_no_affinity_when_pids_unlimited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEC_IBSRV_CPUSET", raising=False)
    snap = PidsSnapshot(max=None, current=30, cpus=16)
    assert needs_cpu_affinity(snap) is False


def test_no_affinity_when_few_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEC_IBSRV_CPUSET", raising=False)
    snap = PidsSnapshot(max=512, current=30, cpus=2)
    assert needs_cpu_affinity(snap) is False


def test_env_forces_affinity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEC_IBSRV_CPUSET", "0-1")
    monkeypatch.setattr("core.publish.pids.shutil.which", lambda _: "/usr/bin/taskset")
    assert resolve_ibsrv_cpu_affinity(PidsSnapshot(max=None, current=0, cpus=1)) == "0-1"


def test_env_disables_affinity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEC_IBSRV_CPUSET", "off")
    snap = PidsSnapshot(max=512, current=30, cpus=16)
    assert needs_cpu_affinity(snap) is False
    assert resolve_ibsrv_cpu_affinity(snap) is None


def test_resolve_returns_default_when_needed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEC_IBSRV_CPUSET", raising=False)
    monkeypatch.setattr("core.publish.pids.shutil.which", lambda _: "/usr/bin/taskset")
    snap = PidsSnapshot(max=512, current=30, cpus=16)
    assert resolve_ibsrv_cpu_affinity(snap) == "0-1"
