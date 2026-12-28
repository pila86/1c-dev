"""Shared skip helpers for ibsrv publish integration tests."""

from __future__ import annotations

from core.publish.memlock import (
    format_memlock_human,
    get_memlock_limits,
    memlock_insufficient,
)


def ibsrv_memlock_skip_reason() -> str | None:
    """Skip reason when the process cannot lock enough memory for ibsrv."""
    limits = get_memlock_limits()
    if limits is None:
        return None
    if not memlock_insufficient(limits.soft, limits.hard):
        return None
    return (
        f"RLIMIT_MEMLOCK слишком мал для ibsrv ({format_memlock_human(limits)}) "
        "— ibsrv publish skip"
    )
