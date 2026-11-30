"""Cgroup pids / CPU affinity helpers for ibsrv (Docker pids.max traps)."""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

# ibsrv worker pool scales with visible CPUs; ~16 cores → ~490 threads (pids.max=512).
# With 2 CPUs peak ≈ 183. Conservative estimate for headroom checks.
_THREADS_PER_CPU = 32
_BASE_PIDS_OVERHEAD = 40
_DEFAULT_AFFINITY = "0-1"
_AFFINITY_CPU_COUNT = 2
# Proactively pin when cgroup pids.max is in the Docker-default range.
_PIDS_MAX_PIN_THRESHOLD = 2048

# Override: ONEC_IBSRV_CPUSET=0-1 | off | (unset = auto)
_CPUSET_ENV = "ONEC_IBSRV_CPUSET"

PIDS_SUGGESTION = (
    "в контейнере с низким pids.max ibsrv порождает ~N×ядра потоков и "
    "падает с core dump: перезапустите с `--pids-limit 4096` "
    "или ограничьте CPU (`taskset -c 0-1` / ONEC_IBSRV_CPUSET=0-1)"
)


@dataclass(frozen=True)
class PidsSnapshot:
    """Current cgroup pids accounting (None = unlimited / unavailable)."""

    max: int | None
    current: int | None
    cpus: int


def _read_cgroup_file(*candidates: str) -> str | None:
    for raw in candidates:
        path = Path(raw)
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            return text
    return None


def read_pids_max() -> int | None:
    """Return cgroup pids.max, or None if unlimited / unavailable."""
    if sys.platform == "win32":
        return None
    text = _read_cgroup_file(
        "/sys/fs/cgroup/pids.max",  # cgroup v2
        "/sys/fs/cgroup/pids/pids.max",  # cgroup v1
    )
    if text is None or text.lower() in {"max", "unlimited"}:
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return value if value > 0 else None


def read_pids_current() -> int | None:
    """Return cgroup pids.current, or None if unavailable."""
    if sys.platform == "win32":
        return None
    text = _read_cgroup_file(
        "/sys/fs/cgroup/pids.current",
        "/sys/fs/cgroup/pids/pids.current",
    )
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def cpu_count() -> int:
    return max(1, os.cpu_count() or 1)


def estimate_ibsrv_peak_pids(*, cpus: int, current: int | None = None) -> int:
    """Rough peak thread count for ibsrv on ``cpus`` visible cores."""
    base = current if current is not None else _BASE_PIDS_OVERHEAD
    return base + max(1, cpus) * _THREADS_PER_CPU


def pids_snapshot() -> PidsSnapshot:
    return PidsSnapshot(max=read_pids_max(), current=read_pids_current(), cpus=cpu_count())


def format_pids_human(snap: PidsSnapshot) -> str:
    max_s = "unlimited" if snap.max is None else str(snap.max)
    cur_s = "?" if snap.current is None else str(snap.current)
    return f"pids={cur_s}/{max_s}, cpus={snap.cpus}"


def _env_cpuset() -> str | None:
    """Return forced cpuset, ``\"\"`` for off, or None for auto."""
    if _CPUSET_ENV not in os.environ:
        return None
    raw = os.environ.get(_CPUSET_ENV, "").strip()
    if raw.lower() in {"", "off", "none", "0"}:
        return ""
    return raw


def needs_cpu_affinity(snap: PidsSnapshot | None = None) -> bool:
    """True when ibsrv should be pinned to fewer CPUs to stay under pids.max."""
    forced = _env_cpuset()
    if forced is not None:
        return bool(forced)
    info = snap or pids_snapshot()
    if info.cpus <= _AFFINITY_CPU_COUNT:
        return False
    if info.max is None:
        return False
    peak = estimate_ibsrv_peak_pids(cpus=info.cpus, current=info.current)
    if peak >= int(info.max * 0.85):
        return True
    # Docker-ish low pids.max with many CPUs — pin proactively.
    return info.max <= _PIDS_MAX_PIN_THRESHOLD


def resolve_ibsrv_cpu_affinity(snap: PidsSnapshot | None = None) -> str | None:
    """
    Return taskset ``-c`` list (e.g. ``0-1``) or None if no pin needed / unavailable.

    Honours ``ONEC_IBSRV_CPUSET`` (``0-1`` / ``off``). Requires ``taskset`` on PATH
    when affinity is needed; returns None if binary is missing (caller may warn).
    """
    forced = _env_cpuset()
    if forced is not None:
        if not forced:
            return None
        return forced if shutil.which("taskset") else None
    info = snap or pids_snapshot()
    if not needs_cpu_affinity(info):
        return None
    if not shutil.which("taskset"):
        return None
    return _DEFAULT_AFFINITY


def pids_risk_without_affinity(snap: PidsSnapshot | None = None) -> bool:
    """True when pids headroom is tight and affinity could not be applied."""
    info = snap or pids_snapshot()
    if info.max is None or info.cpus <= _AFFINITY_CPU_COUNT:
        return False
    peak = estimate_ibsrv_peak_pids(cpus=info.cpus, current=info.current)
    return peak >= int(info.max * 0.85)
