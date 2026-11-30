"""Unit tests for RLIMIT_MEMLOCK helpers (publish ibsrv preflight)."""

from __future__ import annotations

from core.publish.memlock import (
    MEMLOCK_MIN_BYTES,
    format_memlock_human,
    memlock_insufficient,
)


def test_memlock_insufficient_docker_8mb() -> None:
    soft = hard = 8 * 1024 * 1024
    assert memlock_insufficient(soft, hard) is True


def test_memlock_insufficient_docker_64kb() -> None:
    soft = hard = 64 * 1024
    assert memlock_insufficient(soft, hard) is True


def test_memlock_ok_when_soft_enough() -> None:
    soft = hard = MEMLOCK_MIN_BYTES
    assert memlock_insufficient(soft, hard) is False


def test_memlock_ok_when_hard_unlimited() -> None:
    # soft low but hard unlimited → can raise soft; not "insufficient"
    assert memlock_insufficient(8 * 1024 * 1024, -1) is False


def test_format_memlock_human() -> None:
    from core.publish.memlock import MemlockLimits

    text = format_memlock_human(MemlockLimits(soft=8192 * 1024, hard=8192 * 1024))
    assert "8 МБ" in text
