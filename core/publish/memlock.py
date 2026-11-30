"""RLIMIT_MEMLOCK preflight for ibsrv / 1C HTTP (Docker default is too low)."""

from __future__ import annotations

import sys
from typing import NamedTuple

# 1C locks shared-memory segments on start; Docker default soft/hard is often
# 64 KiB or 8 MiB — both are below what ibsrv needs (mlock fails ≥16 MiB).
MEMLOCK_MIN_BYTES = 16 * 1024 * 1024

MEMLOCK_SUGGESTION = (
    "контейнер/процесс с memlock-лимитом ниже 16 МБ: перезапустите с "
    "`--ulimit memlock=-1` (или `memlock=268435456:268435456`) — "
    "сервер 1С не может зафиксировать сегменты общей памяти"
)


class MemlockLimits(NamedTuple):
    soft: int
    hard: int


def get_memlock_limits() -> MemlockLimits | None:
    """Return (soft, hard) bytes, or None if unavailable (Windows / no RLIMIT)."""
    if sys.platform == "win32":
        return None
    try:
        import resource
    except ImportError:
        return None
    rlim = getattr(resource, "RLIMIT_MEMLOCK", None)
    if rlim is None:
        return None
    try:
        soft, hard = resource.getrlimit(rlim)
    except (OSError, ValueError):
        return None
    return MemlockLimits(soft=int(soft), hard=int(hard))


def _is_infinity(value: int) -> bool:
    try:
        import resource

        return value < 0 or value == resource.RLIM_INFINITY
    except ImportError:
        return value < 0


def memlock_insufficient(soft: int, hard: int, *, min_bytes: int = MEMLOCK_MIN_BYTES) -> bool:
    """True when the process cannot lock at least ``min_bytes`` of memory."""
    if _is_infinity(soft) or soft >= min_bytes:
        return False
    if _is_infinity(hard):
        # Soft is low but hard allows raising — try_raise_memlock can fix.
        return False
    return hard < min_bytes


def try_raise_memlock(*, min_bytes: int = MEMLOCK_MIN_BYTES) -> tuple[bool, MemlockLimits | None]:
    """
    Ensure soft RLIMIT_MEMLOCK ≥ min_bytes when hard allows.

    Returns ``(ok, limits_after)``. On non-Unix platforms returns ``(True, None)``.
    """
    limits = get_memlock_limits()
    if limits is None:
        return True, None
    soft, hard = limits.soft, limits.hard
    if _is_infinity(soft) or soft >= min_bytes:
        return True, limits
    if not _is_infinity(hard) and hard < min_bytes:
        return False, limits
    try:
        import resource

        target = min_bytes if _is_infinity(hard) else min(min_bytes, hard)
        resource.setrlimit(resource.RLIMIT_MEMLOCK, (target, hard))
        return True, get_memlock_limits()
    except (OSError, ValueError):
        return False, limits


def format_memlock_human(limits: MemlockLimits | None) -> str:
    """Short human-readable soft/hard for diagnostics."""
    if limits is None:
        return "n/a"

    def _fmt(value: int) -> str:
        if _is_infinity(value):
            return "unlimited"
        if value >= 1024 * 1024:
            return f"{value // (1024 * 1024)} МБ"
        if value >= 1024:
            return f"{value // 1024} КБ"
        return f"{value} Б"

    return f"soft={_fmt(limits.soft)}, hard={_fmt(limits.hard)}"
